#!/usr/bin/env python3
"""Загружает карточки ставок мастеров в медиатеку GetMyBot и пишет cards_media.json.

Берёт PNG из docs/master_rates_2026_cards/po_masteram/<Фамилия Имя>/ (Панасюк пропускает — её нет в боте),
одинаковые файлы грузит один раз (GetMyBot и так дедуплицирует по sha256).
Ключ — заголовок Authorization MCP-сервера mybot из ~/.claude.json; в вывод не попадает.

После перезагрузки картинок поправить media_id в реакциях «Гонорар: ставки — карточки …» (см. getmybot.md).
"""
import glob
import hashlib
import json
import os
import urllib.error
import urllib.request
import uuid

BOT = '2da013fc-ccd1-496f-a92d-8589c5a5a5e8'
BASE = 'https://ru.getmybot.dev'
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, '..', '..', 'docs', 'master_rates_2026_cards', 'po_masteram')
SKIP = ('Панасюк',)


def auth():
    cfg = json.load(open(os.path.expanduser('~/.claude.json')))

    def walk(o):
        if isinstance(o, dict):
            for k, v in o.items():
                if k == 'mcpServers' and isinstance(v, dict) and 'mybot' in v:
                    return v['mybot']['headers']['Authorization']
                r = walk(v)
                if r:
                    return r
    return walk(cfg)


def upload(path, token):
    b = '----gmb' + uuid.uuid4().hex
    body = (f'--{b}\r\nContent-Disposition: form-data; name="file"; filename="{os.path.basename(path)}"\r\n'
            f'Content-Type: image/png\r\n\r\n').encode() + open(path, 'rb').read() + f'\r\n--{b}--\r\n'.encode()
    req = urllib.request.Request(f'{BASE}/api/bots/{BOT}/media', data=body, method='POST',
                                 headers={'Authorization': token, 'Content-Type': f'multipart/form-data; boundary={b}'})
    return json.load(urllib.request.urlopen(req, timeout=60))


def main():
    token = auth()
    out, cache = {}, {}
    for d in sorted(os.listdir(ROOT)):
        if d.startswith(SKIP) or not os.path.isdir(os.path.join(ROOT, d)):
            continue
        out[d] = []
        for f in sorted(glob.glob(os.path.join(ROOT, d, '*.png'))):
            h = hashlib.sha256(open(f, 'rb').read()).hexdigest()
            if h not in cache:
                j = upload(f, token)
                assert j['sha256'] == h, f
                cache[h] = j['media_id']
            out[d].append({'file': os.path.basename(f), 'media_id': cache[h]})
    json.dump(out, open(os.path.join(HERE, 'cards_media.json'), 'w'), ensure_ascii=False, indent=1)
    print(f'мастеров {len(out)}, файлов {sum(len(v) for v in out.values())}, уникальных {len(cache)}')


if __name__ == '__main__':
    main()
