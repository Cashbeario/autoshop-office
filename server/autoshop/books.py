"""Double-entry bookkeeping. Every posting balances or is rejected."""

from __future__ import annotations

from datetime import date

from .context import Shop
from .util import ShopError, cents, require_text

ACCOUNTS: dict[str, tuple[str, str]] = {
    "1000": ("Cash and bank", "asset"),
    "1100": ("Accounts receivable", "asset"),
    "1200": ("Parts inventory", "asset"),
    "1210": ("Consumables inventory", "asset"),
    "1500": ("Equipment", "asset"),
    "2000": ("Accounts payable", "liability"),
    "2100": ("Sales tax payable", "liability"),
    "2500": ("Loans payable", "liability"),
    "3000": ("Owner equity", "equity"),
    "3100": ("Owner draws", "equity"),
    "4000": ("Labor revenue", "revenue"),
    "4100": ("Parts revenue", "revenue"),
    "4200": ("Shop supplies and fee revenue", "revenue"),
    "5000": ("Cost of parts sold", "expense"),
    "5100": ("Shop supplies used", "expense"),
    "6000": ("Payroll", "expense"),
    "6100": ("Rent", "expense"),
    "6200": ("Utilities", "expense"),
    "6300": ("Tools and equipment expense", "expense"),
    "6400": ("Insurance", "expense"),
    "6500": ("Marketing", "expense"),
    "6600": ("Software, phone and fees", "expense"),
    "6900": ("Other expense", "expense"),
}


def post(shop: Shop, memo: str, lines: list[tuple[str, int, int]], reference: str = "",
         posted_on: str = "") -> int:
    """Post a journal entry of (account, debit_cents, credit_cents) lines."""
    entries = [line for line in lines if line[1] or line[2]]
    if not entries:
        raise ShopError("journal entry has no amounts")
    for account, debit, credit in entries:
        if account not in ACCOUNTS:
            raise ShopError(f"unknown account {account}")
        if debit < 0 or credit < 0:
            raise ShopError("debits and credits cannot be negative")
    if sum(e[1] for e in entries) != sum(e[2] for e in entries):
        raise ShopError("journal entry does not balance")
    when = posted_on or shop.now().date().isoformat()
    try:
        date.fromisoformat(when)
    except ValueError as exc:
        raise ShopError("date must look like 2027-01-15") from exc
    with shop.tx():
        journal_id = shop.insert("journal", posted_on=when, memo=require_text(memo, "memo"),
                                 reference=reference, created_at=shop.stamp())
        for account, debit, credit in entries:
            shop.insert("journal_lines", journal_id=journal_id, account=account, debit=debit, credit=credit)
        shop.audit("journal.post", {"id": journal_id, "memo": memo})
    return journal_id


def record_expense(shop: Shop, account: str, amount: str, memo: str, on_credit: bool = False,
                   posted_on: str = "") -> dict:
    if ACCOUNTS.get(account, ("", ""))[1] != "expense" and account != "1500":
        raise ShopError("account must be an expense account (5xxx/6xxx) or 1500 equipment")
    value = cents(amount)
    if value <= 0:
        raise ShopError("amount must be positive")
    offset = "2000" if on_credit else "1000"
    return {"journal_id": post(shop, memo, [(account, value, 0), (offset, 0, value)], "expense", posted_on)}


def pay_liability(shop: Shop, account: str, amount: str, memo: str) -> dict:
    """Pay down accounts payable, sales tax or a loan from cash."""
    if account not in ("2000", "2100", "2500"):
        raise ShopError("account must be 2000, 2100 or 2500")
    value = cents(amount)
    if not 0 < value <= balance(shop, account):
        raise ShopError("payment must be positive and no more than the amount owed")
    return {"journal_id": post(shop, memo, [(account, value, 0), ("1000", 0, value)], "payment-out")}


def owner_transfer(shop: Shop, direction: str, amount: str, memo: str) -> dict:
    """Owner puts money in ('contribution', also for opening cash) or takes it out ('draw')."""
    value = cents(amount)
    if direction not in ("contribution", "draw") or value <= 0:
        raise ShopError("direction must be contribution or draw and amount must be positive")
    lines = ([("1000", value, 0), ("3000", 0, value)] if direction == "contribution"
             else [("3100", value, 0), ("1000", 0, value)])
    return {"journal_id": post(shop, memo, lines, f"owner-{direction}")}


def balance(shop: Shop, account: str, start: str = "0000-00-00", end: str = "9999-99-99") -> int:
    """Balance in the account's normal direction."""
    row = shop.conn.execute(
        "SELECT COALESCE(SUM(l.debit),0) AS d, COALESCE(SUM(l.credit),0) AS c FROM journal_lines l "
        "JOIN journal j ON j.id=l.journal_id WHERE l.account=? AND j.posted_on BETWEEN ? AND ?",
        (account, start, end)).fetchone()
    net = row["d"] - row["c"]
    return net if ACCOUNTS[account][1] in ("asset", "expense") else -net


def profit_and_loss(shop: Shop, start: str, end: str) -> dict:
    revenue = {name: balance(shop, a, start, end) for a, (name, kind) in ACCOUNTS.items() if kind == "revenue"}
    expense = {name: balance(shop, a, start, end) for a, (name, kind) in ACCOUNTS.items() if kind == "expense"}
    return {"from": start, "to": end, "revenue": revenue,
            "expenses": {k: v for k, v in expense.items() if v},
            "total_revenue": sum(revenue.values()), "total_expenses": sum(expense.values()),
            "net_income": sum(revenue.values()) - sum(expense.values()), "units": "cents"}


def balance_sheet(shop: Shop, as_of: str = "") -> dict:
    end = as_of or shop.now().date().isoformat()
    totals: dict[str, dict[str, int]] = {"asset": {}, "liability": {}, "equity": {}}
    earnings = 0
    for account, (name, kind) in ACCOUNTS.items():
        value = balance(shop, account, end=end)
        if kind in totals:
            if value:
                # Draws are a debit-balance equity account, so they reduce equity.
                totals[kind][name] = value
        else:
            earnings += value if kind == "revenue" else -value
    totals["equity"]["Current earnings"] = earnings
    assets = sum(totals["asset"].values())
    claims = sum(totals["liability"].values()) + sum(totals["equity"].values())
    return {"as_of": end, **totals, "total_assets": assets, "liabilities_plus_equity": claims,
            "balanced": assets == claims, "units": "cents"}


def export_rows(shop: Shop, start: str, end: str) -> list[dict]:
    rows = shop.rows(
        "SELECT j.posted_on, j.id AS entry, j.memo, j.reference, l.account, l.debit, l.credit FROM journal j "
        "JOIN journal_lines l ON l.journal_id=j.id WHERE j.posted_on BETWEEN ? AND ? ORDER BY j.posted_on, j.id, l.id",
        (start, end))
    for row in rows:
        row["account_name"] = ACCOUNTS[row["account"]][0]
    return rows
