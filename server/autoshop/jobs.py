"""Estimate -> approval -> work -> invoice -> payment."""

from __future__ import annotations

from . import books, inventory
from .context import Shop
from .util import ShopError, cents, extend, milli, money, percent_of, qty, require_text

EDITABLE = ("draft", "sent", "approved", "declined", "in_progress")


def create(shop: Shop, customer_id: int, concern: str, vehicle_id: int | None = None) -> dict:
    shop.one("customers", customer_id)
    if vehicle_id is not None and shop.one("vehicles", vehicle_id)["customer_id"] != customer_id:
        raise ShopError("that vehicle belongs to a different customer")
    with shop.tx():
        job_id = shop.insert("jobs", customer_id=customer_id, vehicle_id=vehicle_id,
                             concern=require_text(concern, "concern", 2000), created_at=shop.stamp())
        shop.audit("job.create", {"id": job_id})
    return detail(shop, job_id)


def add_line(shop: Shop, job_id: int, kind: str, quantity: str = "1", description: str = "",
             sku: str = "", labor_code: str = "", unit_price: str | None = None) -> dict:
    """Add labor (hours), a part (by SKU) or a flat fee to a job."""
    if kind not in ("labor", "part", "fee"):
        raise ShopError("kind must be labor, part or fee")
    with shop.tx():
        job = shop.one("jobs", job_id)
        if job["status"] not in EDITABLE:
            raise ShopError(f"a {job['status']} job cannot be edited")
        amount = milli(quantity)
        part_id = None
        price = None if unit_price in (None, "") else cents(unit_price, "unit_price")
        if kind == "labor":
            if labor_code:
                entry = shop.conn.execute("SELECT * FROM labor_guide WHERE code=?",
                                          (labor_code.upper(),)).fetchone()
                if entry is None:
                    raise ShopError(f"labor code {labor_code} is not in the guide")
                amount = entry["hours"] * amount // 1000
                description = description or entry["description"]
            description = description or "Labor"
            price = cents(shop.config["labor_rate"]) if price is None else price
        elif kind == "part":
            part = inventory.get_part(shop, sku)
            part_id = part["id"]
            description = description or f"{part['name']} ({part['sku']})"
            price = inventory.sell_price(shop, part) if price is None else price
        elif price is None:
            raise ShopError("unit_price is required for a fee")
        if amount <= 0 or price < 0:
            raise ShopError("quantity must be positive and price cannot be negative")
        shop.insert("job_lines", job_id=job_id, kind=kind, part_id=part_id,
                    description=require_text(description, "description"), qty=amount, unit_price=price)
        shop.audit("job.line.add", {"job_id": job_id, "kind": kind})
    return detail(shop, job_id)


def remove_line(shop: Shop, job_id: int, line_id: int) -> dict:
    with shop.tx():
        if shop.one("jobs", job_id)["status"] not in EDITABLE:
            raise ShopError("this job can no longer be edited")
        removed = shop.conn.execute("DELETE FROM job_lines WHERE id=? AND job_id=?", (line_id, job_id))
        if removed.rowcount != 1:
            raise ShopError("that line is not on this job")
        shop.audit("job.line.remove", {"job_id": job_id, "line_id": line_id})
    return detail(shop, job_id)


def totals(shop: Shop, lines: list[dict]) -> dict:
    by_kind = {"labor": 0, "part": 0, "fee": 0}
    for line in lines:
        by_kind[line["kind"]] += extend(line["qty"], line["unit_price"])
    supplies = percent_of(by_kind["labor"], shop.config["shop_supplies_percent"])
    cap = cents(shop.config["shop_supplies_cap"])
    if cap:
        supplies = min(supplies, cap)
    taxable = by_kind["part"] + (by_kind["labor"] if shop.config["tax_labor"] else 0)
    tax = percent_of(taxable, shop.config["tax_percent"])
    subtotal = sum(by_kind.values()) + supplies
    return {"labor": by_kind["labor"], "parts": by_kind["part"], "fees": by_kind["fee"],
            "shop_supplies": supplies, "tax": tax, "total": subtotal + tax}


def detail(shop: Shop, job_id: int) -> dict:
    job = shop.one("jobs", job_id)
    job["lines"] = shop.rows("SELECT * FROM job_lines WHERE job_id=? ORDER BY id", (job_id,))
    job["totals"] = totals(shop, job["lines"])
    job["paid"] = paid(shop, job_id)
    return job


def render(shop: Shop, job_id: int) -> str:
    """Plain-text estimate or invoice for the customer."""
    job = detail(shop, job_id)
    customer = shop.one("customers", job["customer_id"])
    title = "INVOICE" if job["status"] == "invoiced" else "ESTIMATE"
    out = [f"{shop.config['shop_name']}  {shop.config['shop_phone']}".rstrip(),
           f"{title} #{job_id}  {job['created_at'][:10]}", f"Customer: {customer['name']}"]
    if job["vehicle_id"]:
        v = shop.one("vehicles", job["vehicle_id"])
        out.append(f"Vehicle: {v['year'] or ''} {v['make']} {v['model']}  VIN {v['vin'] or 'n/a'}")
    out += [f"Concern: {job['concern']}", ""]
    out += [f"{qty(l['qty']):>7} x {money(l['unit_price']):>10}  {money(extend(l['qty'], l['unit_price'])):>11}  "
            f"{l['description']}" for l in job["lines"]]
    t = job["totals"]
    out.append("")
    out += [f"{label:<14}{money(t[key]):>12}" for label, key in
            (("Labor", "labor"), ("Parts", "parts"), ("Fees", "fees"), ("Shop supplies", "shop_supplies"),
             ("Tax", "tax"), ("TOTAL", "total"))]
    if title == "INVOICE":
        out.append(f"{'Balance due':<14}{money(t['total'] - job['paid']):>12}")
    else:
        out.append(f"\nValid {shop.config['estimate_valid_days']} days. "
                   "No work beyond this estimate without your authorization.")
    return "\n".join(out)


def set_status(shop: Shop, job_id: int, status: str, approved_by: str = "") -> dict:
    allowed = {"draft": {"sent", "approved", "declined"}, "sent": {"approved", "declined"},
               "declined": {"sent", "approved"}, "approved": {"in_progress", "declined", "approved"},
               "in_progress": {"ready", "approved"}, "ready": {"in_progress", "approved"}}
    with shop.tx():
        job = detail(shop, job_id)
        if status not in allowed.get(job["status"], set()):
            raise ShopError(f"cannot change job from {job['status']} to {status}")
        if status == "approved":
            if not job["lines"]:
                raise ShopError("cannot approve an empty estimate")
            shop.conn.execute("UPDATE jobs SET approved_by=?, approved_total=?, approved_at=? WHERE id=?",
                              (require_text(approved_by, "approved_by (who authorized, and how)", 200),
                               job["totals"]["total"], shop.stamp(), job_id))
        if status in ("in_progress", "ready"):
            _require_authorized(shop.one("jobs", job_id), job["totals"]["total"])
        shop.conn.execute("UPDATE jobs SET status=? WHERE id=?", (status, job_id))
        shop.audit("job.status", {"id": job_id, "status": status, "by": approved_by})
    return detail(shop, job_id)


def _require_authorized(job: dict, total: int) -> None:
    if job["approved_total"] is None:
        raise ShopError("the customer has not authorized this job")
    if total > job["approved_total"]:
        raise ShopError(f"total {money(total)} exceeds the authorized {money(job['approved_total'])}; "
                        "get a new approval first")


def invoice(shop: Shop, job_id: int) -> dict:
    """Finalize a ready job: consume stock and post revenue, tax and cost of goods."""
    with shop.tx():
        job = detail(shop, job_id)
        if job["status"] != "ready":
            raise ShopError("only a ready job can be invoiced")
        t = job["totals"]
        _require_authorized(job, t["total"])
        cogs = {"1200": 0, "1210": 0}
        for line in job["lines"]:
            if line["kind"] != "part":
                continue
            part = shop.one("parts", line["part_id"])
            inventory.move_stock(shop, part, -line["qty"], part["unit_cost"], "sale", f"job:{job_id}")
            cogs["1210" if part["kind"] == "consumable" else "1200"] += extend(line["qty"], part["unit_cost"])
        if t["total"]:
            books.post(shop, f"Invoice for job {job_id}", [
                ("1100", t["total"], 0), ("4000", 0, t["labor"]), ("4100", 0, t["parts"]),
                ("4200", 0, t["fees"] + t["shop_supplies"]), ("2100", 0, t["tax"])], f"job:{job_id}")
        if sum(cogs.values()):
            books.post(shop, f"Parts cost for job {job_id}",
                       [("5000", sum(cogs.values()), 0), ("1200", 0, cogs["1200"]), ("1210", 0, cogs["1210"])],
                       f"job:{job_id}")
        shop.conn.execute("UPDATE jobs SET status='invoiced', invoiced_at=?, total=?, tax=? WHERE id=?",
                          (shop.stamp(), t["total"], t["tax"], job_id))
        shop.audit("job.invoice", {"id": job_id, "total": t["total"]})
    return detail(shop, job_id)


def paid(shop: Shop, job_id: int) -> int:
    row = shop.conn.execute(
        "SELECT COALESCE(SUM(l.debit),0) AS v FROM journal j JOIN journal_lines l ON l.journal_id=j.id "
        "WHERE j.reference=? AND l.account='1000'", (f"job:{job_id}",)).fetchone()
    return row["v"]


def record_payment(shop: Shop, job_id: int, amount: str, method: str) -> dict:
    """Record money already collected. Card data is never accepted or stored."""
    if method not in ("cash", "check", "card", "transfer"):
        raise ShopError("method must be cash, check, card or transfer")
    value = cents(amount)
    with shop.tx():
        job = detail(shop, job_id)
        if job["status"] != "invoiced":
            raise ShopError("only invoiced jobs can take a payment")
        if not 0 < value <= job["total"] - job["paid"]:
            raise ShopError(f"payment must be between $0.01 and the balance {money(job['total'] - job['paid'])}")
        books.post(shop, f"Payment ({method}) for job {job_id}",
                   [("1000", value, 0), ("1100", 0, value)], f"job:{job_id}")
    return detail(shop, job_id)


def board(shop: Shop) -> list[dict]:
    """Open work and unpaid invoices."""
    found = []
    for row in shop.rows("SELECT j.id, c.name AS customer, j.status, j.concern, j.total, j.created_at "
                         "FROM jobs j JOIN customers c ON c.id=j.customer_id WHERE j.status<>'declined' "
                         "ORDER BY j.id"):
        if row["status"] == "invoiced":
            row["balance"] = row["total"] - paid(shop, row["id"])
            if not row["balance"]:
                continue
        found.append(row)
    return found
