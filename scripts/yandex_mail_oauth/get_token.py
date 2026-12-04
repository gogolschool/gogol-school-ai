#!/usr/bin/env python3
"""Получить OAuth-токен Яндекс ID для REST API Почты Яндекс 360 и положить его в .env ящика.

Зачем: метки в Яндекс.Почте нельзя поставить по IMAP (Яндекс не отдаёт их ни флагами,
ни папками) — только через REST API Почты, а он требует OAuth-токен ящика.
Инструменты поверх этого API живут в YandexMailMCP (api.py).

Запуск (по одному разу на каждый ящик):

    python3 scripts/yandex_mail_oauth/get_token.py --mailbox bella
    python3 scripts/yandex_mail_oauth/get_token.py --mailbox romanova

Скрипт:
  1) печатает ссылку — её надо открыть, залогинившись ПОД НУЖНЫМ ящиком;
  2) принимает код подтверждения, который Яндекс покажет на странице;
  3) меняет код на access_token + refresh_token и пишет их в .env ящика (chmod 600);
  4) проверяет токен: показывает папки и пользовательские метки с их id.

Сами токены никуда не печатаются. Зависимостей нет — только стандартная библиотека.

Код подтверждения живёт недолго (минуты) и одноразовый: если скрипт упал после
вставки кода, ссылку надо открыть заново.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

OAUTH_AUTHORIZE = "https://oauth.yandex.ru/authorize"
OAUTH_TOKEN = "https://oauth.yandex.ru/token"
API_BASE = "https://cloud-api.yandex.net/v1/mail"
# «Проверочный код» — штатный redirect-uri Яндекса для приложений без своего сайта:
# после разрешения доступа код показывается на странице, его надо скопировать.
REDIRECT_URI = "https://oauth.yandex.ru/verification_code"

SCOPES = [
    "mail:labels.read",
    "mail:messages.read",
    "mail:messages.write",
    "mail:folders.read",
]

APP_ENV = Path.home() / ".config" / "yandex-mail-oauth" / ".env"
MAILBOXES = {
    "bella": Path.home() / ".config" / "yandex-mail-bella" / ".env",
    "romanova": Path.home() / ".config" / "yandex-mail-romanova" / ".env",
    "refund": Path.home() / "YandexMailMCP" / ".env",
}

TOKEN_KEY = "YANDEX_MAIL_OAUTH_TOKEN"
REFRESH_KEY = "YANDEX_MAIL_OAUTH_REFRESH_TOKEN"
EXPIRES_KEY = "YANDEX_MAIL_OAUTH_EXPIRES_AT"


def read_env(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.is_file():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        out[key.strip()] = val.strip()
    return out


def write_env(path: Path, values: dict[str, str], comment: str) -> None:
    """Обновить или добавить ключи в .env, не тронув остальные строки."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    seen: set[str] = set()
    for i, line in enumerate(lines):
        for key, val in values.items():
            if line.lstrip().startswith(f"{key}="):
                lines[i] = f"{key}={val}"
                seen.add(key)
    missing = [k for k in values if k not in seen]
    if missing:
        if lines and lines[-1].strip():
            lines.append("")
        lines.append(comment)
        lines += [f"{k}={values[k]}" for k in missing]

    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".env-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines).rstrip("\n") + "\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def post_form(url: str, data: dict[str, str]) -> dict:
    body = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:500]
        raise SystemExit(f"Яндекс ответил HTTP {exc.code}: {detail}") from exc


def api_get(path: str, token: str) -> dict:
    req = urllib.request.Request(f"{API_BASE}{path}")
    req.add_header("Authorization", f"OAuth {token}")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:500]
        raise SystemExit(
            f"Проверка токена не прошла: GET {path} вернул HTTP {exc.code}: {detail}\n"
            "Если 403 — проверьте, что у приложения выданы все четыре права: "
            + ", ".join(SCOPES)
        ) from exc


def resolve_app_creds(args: argparse.Namespace) -> tuple[str, str]:
    app_env = read_env(APP_ENV)
    client_id = args.client_id or app_env.get("YANDEX_MAIL_OAUTH_CLIENT_ID", "")
    client_secret = args.client_secret or app_env.get("YANDEX_MAIL_OAUTH_CLIENT_SECRET", "")
    if not client_id:
        print(
            "ClientID приложения не найден. Заведите приложение на https://oauth.yandex.ru/client/new:\n"
            "  • «Веб-сервисы» → Redirect URI: " + REDIRECT_URI + "\n"
            "  • права (вкладка «Доступ к данным», раздел Яндекс 360 / Почта): "
            + ", ".join(SCOPES)
            + "\nПотом скопируйте со страницы приложения ClientID и Client secret.\n"
        )
        client_id = input("ClientID: ").strip()
    if not client_secret:
        client_secret = getpass.getpass("Client secret (ввод не отображается): ").strip()
    if not client_id or not client_secret:
        raise SystemExit("Нужны и ClientID, и Client secret.")
    if not read_env(APP_ENV).get("YANDEX_MAIL_OAUTH_CLIENT_SECRET"):
        write_env(
            APP_ENV,
            {
                "YANDEX_MAIL_OAUTH_CLIENT_ID": client_id,
                "YANDEX_MAIL_OAUTH_CLIENT_SECRET": client_secret,
            },
            "# OAuth-приложение для REST API Почты Яндекс 360 (общее на все ящики).",
        )
        print(f"Креды приложения сохранены в {APP_ENV} (chmod 600).")
    return client_id, client_secret


def save_tokens(env_path: Path, data: dict) -> None:
    access = data.get("access_token")
    if not access:
        raise SystemExit(f"В ответе Яндекса нет access_token: {json.dumps(data)[:300]}")
    values = {TOKEN_KEY: access}
    if data.get("refresh_token"):
        values[REFRESH_KEY] = data["refresh_token"]
    if data.get("expires_in"):
        values[EXPIRES_KEY] = (
            (datetime.now(timezone.utc) + timedelta(seconds=int(data["expires_in"])))
            .replace(microsecond=0)
            .isoformat()
        )
    write_env(
        env_path,
        values,
        "# OAuth-токен REST API Почты Яндекс 360 (метки). Обновляется автоматически при 401.",
    )
    print(f"\nТокен записан в {env_path} (chmod 600).")
    if REFRESH_KEY in values:
        print("refresh_token тоже сохранён — MCP обновит токен сам, когда тот протухнет.")
    else:
        print(
            "ВНИМАНИЕ: refresh_token Яндекс не вернул — когда токен протухнет, "
            "скрипт придётся запустить заново."
        )
    if EXPIRES_KEY in values:
        print(f"Срок жизни access_token: до {values[EXPIRES_KEY]}.")


def verify(token: str, mailbox_hint: str) -> None:
    folders = api_get("/folders", token).get("items") or []
    labels = (api_get("/labels", token).get("items") or {}).items()
    user_labels = sorted(
        (lid, lab.get("name")) for lid, lab in labels if lab.get("is_user")
    )
    print(f"\nПроверка прошла. Ящик: {mailbox_hint or '—'}")
    print(f"Папок: {len(folders)}; меток всего: {len(list(labels))}")
    print("Пользовательские метки (id = имя):")
    for lid, name in user_labels:
        print(f"  {lid} = {name}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mailbox", choices=sorted(MAILBOXES), help="какой ящик настраиваем")
    ap.add_argument("--env-file", help="путь к .env ящика (вместо --mailbox)")
    ap.add_argument("--client-id", help="ClientID приложения (иначе спросит / возьмёт из общего .env)")
    ap.add_argument("--client-secret", help="Client secret (лучше не передавать в командной строке)")
    ap.add_argument(
        "--refresh",
        action="store_true",
        help="не ходить за кодом, а обменять сохранённый refresh_token на новый access_token",
    )
    args = ap.parse_args()

    if not args.mailbox and not args.env_file:
        ap.error("укажите --mailbox или --env-file")
    env_path = Path(args.env_file) if args.env_file else MAILBOXES[args.mailbox]
    mailbox_env = read_env(env_path)
    mailbox_hint = mailbox_env.get("YANDEX_MAIL_USER", "")

    client_id, client_secret = resolve_app_creds(args)

    if args.refresh:
        refresh_token = mailbox_env.get(REFRESH_KEY, "")
        if not refresh_token:
            raise SystemExit(f"В {env_path} нет {REFRESH_KEY} — получите токен заново, без --refresh.")
        data = post_form(
            OAUTH_TOKEN,
            {
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": client_id,
                "client_secret": client_secret,
            },
        )
    else:
        params = {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": REDIRECT_URI,
            "force_confirm": "yes",
        }
        if mailbox_hint:
            params["login_hint"] = mailbox_hint
        url = f"{OAUTH_AUTHORIZE}?{urllib.parse.urlencode(params)}"
        print(f"\nЯщик: {mailbox_hint or env_path}")
        print("1. Открой ссылку в браузере, залогинившись ИМЕННО под этим ящиком:\n")
        print(f"   {url}\n")
        print("2. Нажми «Войти как …» / «Разрешить». Яндекс покажет короткий код подтверждения.")
        print("3. Скопируй этот код и вставь сюда.\n")
        code = input("Код подтверждения: ").strip()
        if not code:
            raise SystemExit("Код не введён.")
        data = post_form(
            OAUTH_TOKEN,
            {
                "grant_type": "authorization_code",
                "code": code,
                "client_id": client_id,
                "client_secret": client_secret,
            },
        )

    save_tokens(env_path, data)
    verify(data["access_token"], mailbox_hint)
    print(
        "\nГотово. Перезапустите Claude Code (или сессию), чтобы MCP-сервер ящика "
        "подхватил токен из .env."
    )


if __name__ == "__main__":
    sys.exit(main())
