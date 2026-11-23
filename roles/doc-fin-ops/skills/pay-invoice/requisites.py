"""Bank requisites checks shared by the Tochka MCP server and the local 1C
payment generator (make_1c.py). Pure functions, standard library only.

Keep the two copies of this file byte-identical.
"""

BUDGET_PREFIXES = ("031", "032")


def inn_ok(inn: str) -> bool:
    """INN control digits: 10 digits (legal entity) or 12 digits (individual)."""
    if not inn or not inn.isascii() or not inn.isdigit():
        return False
    d = [int(c) for c in inn]

    def ctrl(w):
        return sum(a * b for a, b in zip(w, d)) % 11 % 10

    if len(inn) == 10:
        return ctrl([2, 4, 10, 3, 5, 9, 4, 6, 8]) == d[9]
    if len(inn) == 12:
        return (ctrl([7, 2, 4, 10, 3, 5, 9, 4, 6, 8]) == d[10]
                and ctrl([3, 7, 2, 4, 10, 3, 5, 9, 4, 6, 8]) == d[11])
    return False


def account_is_20_digits(account: str) -> bool:
    """A current account is exactly 20 ASCII digits: no spaces, no letters, no 19 or 21."""
    return len(account or "") == 20 and account.isascii() and account.isdigit()


def account_key_ok(account: str, bic: str) -> bool:
    """Account key: last 3 digits of BIC + 20-digit account, weights 7-1-3, sum divisible by 10."""
    if not account_is_20_digits(account):
        return False
    if not (len(bic) == 9 and bic.isascii() and bic.isdigit()):
        return False
    s = bic[-3:] + account
    return sum(int(c) * (7, 1, 3)[i % 3] for i, c in enumerate(s)) % 10 == 0


def is_budget_account(account: str) -> bool:
    """Treasury (budget) account: a payment to the budget, with its own fields."""
    return account.startswith(BUDGET_PREFIXES)


def problems(recipient_name: str, recipient_inn: str | None,
             recipient_account: str, recipient_bic: str) -> list[str]:
    """Human-readable (Russian) list of requisite problems; empty if all is consistent.

    The INN is optional (an individual can be paid without it); if given it is checked.
    Order is fixed: name, INN, account shape or key, budget account.

    A malformed account and a mistyped digit are different problems: 19 digits or a stray space get
    their own message, so nobody is sent to re-check requisites that are in fact correct.
    """
    out = []
    if not (recipient_name or "").strip():
        out.append("не указано имя получателя")
    if recipient_inn and not inn_ok(recipient_inn):
        out.append("ИНН не проходит проверку контрольных цифр")
    budget = is_budget_account(recipient_account)
    if not budget and not account_is_20_digits(recipient_account):
        out.append("счёт получателя должен быть 20 цифр без пробелов и букв")
    elif not budget and not account_key_ok(recipient_account, recipient_bic):
        out.append("ключ счёта не сходится с БИК")
    if budget:
        out.append("счёт получателя бюджетный (031…/032…): такому платежу нужны КБК и ОКТМО, "
                   "он оформляется отдельно")
    return out
