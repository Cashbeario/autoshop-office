"""Parts catalog, stock, consumables and the shop's labor guide."""

from __future__ import annotations

import csv
from pathlib import Path

from . import books
from .context import Shop
from .util import ShopError, cents, extend, milli, percent_of, require_text

MAX_IMPORT_ROWS = 100_000


def get_part(shop: Shop, sku: str) -> dict:
    row = shop.conn.execute("SELECT * FROM parts WHERE sku=?", (str(sku).strip().upper(),)).fetchone()
    if row is None:
        raise ShopError(f"no part with SKU {sku}")
    return dict(row)


def sell_price(shop: Shop, part: dict) -> int:
    """Fixed price if set, otherwise cost plus the shop markup."""
    if part["price"] is not None:
        return part["price"]
    return part["unit_cost"] + percent_of(part["unit_cost"], shop.config["parts_markup_percent"])


def save_part(shop: Shop, sku: str, name: str, unit_cost: str | None = None, price: str | None = None,
              brand: str | None = None, fitment: str | None = None, supplier: str | None = None,
              reorder_point: str | None = None, reorder_qty: str | None = None,
              kind: str | None = None, unit: str | None = None) -> dict:
    sku = require_text(sku, "sku", 60).upper()
    if kind not in (None, "", "part", "consumable"):
        raise ShopError("kind must be part or consumable")
    changes: dict = {"name": require_text(name, "name", 200)}
    for column, value in (("brand", brand), ("fitment", fitment), ("supplier", supplier),
                          ("kind", kind), ("unit", unit)):
        if value:
            changes[column] = value
    for column, value, convert in (("unit_cost", unit_cost, cents), ("price", price, cents),
                                   ("reorder_point", reorder_point, milli), ("reorder_qty", reorder_qty, milli)):
        if value not in (None, ""):
            number = convert(value, column)
            if number < 0:
                raise ShopError(f"{column} cannot be negative")
            changes[column] = number
    with shop.tx():
        row = shop.conn.execute("SELECT id FROM parts WHERE sku=?", (sku,)).fetchone()
        if row is None:
            shop.insert("parts", sku=sku, **changes)
        else:
            assignments = ",".join(f"{column}=?" for column in changes)
            shop.conn.execute(f"UPDATE parts SET {assignments} WHERE id=?", (*changes.values(), row["id"]))
        shop.audit("part.save", {"sku": sku})
    return get_part(shop, sku)


def search_parts(shop: Shop, query: str, fitment: str = "") -> list[dict]:
    words = require_text(query, "query", 200).split() + fitment.split()
    clause = " AND ".join(["(sku || ' ' || name || ' ' || brand || ' ' || fitment) LIKE ?"] * len(words))
    found = shop.rows(f"SELECT * FROM parts WHERE {clause} ORDER BY on_hand > 0 DESC, name LIMIT 50",
                      tuple(f"%{w}%" for w in words))
    for part in found:
        part["sell_price"] = sell_price(shop, part)
    return found


def move_stock(shop: Shop, part: dict, delta: int, unit_cost: int, reason: str, reference: str = "") -> None:
    """Adjust on-hand quantity. Callers post the matching ledger entry."""
    with shop.tx():
        updated = shop.conn.execute("UPDATE parts SET on_hand=on_hand+? WHERE id=? AND on_hand+?>=0",
                                    (delta, part["id"], delta))
        if updated.rowcount != 1:
            raise ShopError(f"not enough stock of {part['sku']}")
        shop.insert("stock_moves", part_id=part["id"], qty=delta, unit_cost=unit_cost, reason=reason,
                    reference=reference, created_at=shop.stamp())


def _inventory_account(part: dict) -> str:
    return "1210" if part["kind"] == "consumable" else "1200"


FUNDING = {"credit": "2000", "cash": "1000", "opening": "3000"}


def receive(shop: Shop, sku: str, quantity: str, unit_cost: str, paid_from: str = "credit",
            reference: str = "") -> dict:
    """Receive stock at weighted average cost. 'opening' records stock already on the shelf."""
    if paid_from not in FUNDING:
        raise ShopError("paid_from must be credit, cash or opening")
    amount, cost = milli(quantity), cents(unit_cost, "unit_cost")
    if amount <= 0 or cost < 0:
        raise ShopError("quantity must be positive and cost cannot be negative")
    with shop.tx():
        part = get_part(shop, sku)
        total_qty = part["on_hand"] + amount
        average = (part["on_hand"] * part["unit_cost"] + amount * cost + total_qty // 2) // total_qty
        move_stock(shop, part, amount, cost, "receive", reference)
        shop.conn.execute("UPDATE parts SET unit_cost=? WHERE id=?", (average, part["id"]))
        value = extend(amount, cost)
        if value:
            books.post(shop, f"Received {sku}", [(_inventory_account(part), value, 0),
                                                 (FUNDING[paid_from], 0, value)], reference)
    return get_part(shop, sku)


def use_consumable(shop: Shop, sku: str, quantity: str, note: str = "") -> dict:
    """Record shop consumption (brake cleaner, gloves, fluids from bulk)."""
    amount = milli(quantity)
    if amount <= 0:
        raise ShopError("quantity must be positive")
    with shop.tx():
        part = get_part(shop, sku)
        if part["kind"] != "consumable":
            raise ShopError(f"{sku} is not a consumable; add parts to a job instead")
        move_stock(shop, part, -amount, part["unit_cost"], "consume", note)
        value = extend(amount, part["unit_cost"])
        if value:
            books.post(shop, f"Used {sku}", [("5100", value, 0), ("1210", 0, value)], note)
    return get_part(shop, sku)


def reorder_report(shop: Shop) -> list[dict]:
    return shop.rows("SELECT sku, name, kind, supplier, on_hand, reorder_point, reorder_qty, unit_cost, unit "
                     "FROM parts WHERE reorder_point>0 AND on_hand<=reorder_point ORDER BY supplier, sku")


def _read_csv(path: str, required: set[str]) -> list[dict]:
    source = Path(path).expanduser()
    if source.suffix.lower() != ".csv" or not source.is_file():
        raise ShopError("path must point to an existing .csv file")
    with source.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        missing = required - set(reader.fieldnames or [])
        if missing:
            raise ShopError(f"CSV is missing columns: {', '.join(sorted(missing))}")
        rows = list(reader)
    if len(rows) > MAX_IMPORT_ROWS:
        raise ShopError(f"CSV has more than {MAX_IMPORT_ROWS} rows")
    return rows


def import_parts(shop: Shop, path: str) -> dict:
    """Load a supplier price file. All rows apply or none do."""
    rows = _read_csv(path, {"sku", "name"})
    columns = ("unit_cost", "price", "brand", "fitment", "supplier", "reorder_point",
               "reorder_qty", "kind", "unit")
    with shop.tx():
        for number, row in enumerate(rows, start=2):
            try:
                save_part(shop, row["sku"], row["name"], **{c: row.get(c) for c in columns})
            except ShopError as exc:
                raise ShopError(f"row {number}: {exc}") from exc
    return {"imported": len(rows)}


def import_labor(shop: Shop, path: str) -> dict:
    rows = _read_csv(path, {"code", "description", "hours", "source"})
    with shop.tx():
        for row in rows:
            save_labor(shop, row["code"], row["description"], row["hours"],
                       row.get("applies_to") or "", row["source"])
    return {"imported": len(rows)}


def save_labor(shop: Shop, code: str, description: str, hours: str, applies_to: str = "",
               source: str = "shop") -> dict:
    code = require_text(code, "code", 40).upper()
    value = milli(hours, "hours")
    if not 0 < value <= 200_000:
        raise ShopError("hours must be between 0 and 200")
    with shop.tx():
        shop.conn.execute(
            "INSERT INTO labor_guide(code,description,hours,applies_to,source) VALUES(?,?,?,?,?) "
            "ON CONFLICT(code) DO UPDATE SET description=excluded.description, hours=excluded.hours, "
            "applies_to=excluded.applies_to, source=excluded.source",
            (code, require_text(description, "description"), value, applies_to, require_text(source, "source")))
        shop.audit("labor.save", {"code": code, "hours": hours})
    return dict(shop.conn.execute("SELECT * FROM labor_guide WHERE code=?", (code,)).fetchone())


def search_labor(shop: Shop, query: str) -> list[dict]:
    words = require_text(query, "query", 200).split()
    clause = " AND ".join(["(code || ' ' || description || ' ' || applies_to) LIKE ?"] * len(words))
    return shop.rows(f"SELECT * FROM labor_guide WHERE {clause} ORDER BY code LIMIT 50",
                     tuple(f"%{w}%" for w in words))
