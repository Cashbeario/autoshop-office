"""The tool catalog exposed to Claude. One entry per capability."""

from __future__ import annotations

from typing import Any, Callable

from . import books, config, customers, inventory, jobs, notify, reports, schedule
from .context import Shop
from .util import ShopError

S, I, B, O = "string", "integer", "boolean", "object"
TOOLS: dict[str, tuple[str, dict[str, str], tuple[str, ...], Callable[..., Any]]] = {}


def tool(name: str, description: str, fields: str, handler: Callable[..., Any]) -> None:
    """Register a tool. fields is 'name:type name:type!' where ! marks required."""
    types, required = {}, []
    for item in fields.split():
        key, kind = item.split(":")
        if kind.endswith("!"):
            required.append(key)
        types[key] = {"s": S, "i": I, "b": B, "o": O}[kind[0]]
    TOOLS[name] = (description, types, tuple(required), handler)


def schema(name: str) -> dict:
    description, types, required, _ = TOOLS[name]
    return {"name": name, "description": description,
            "inputSchema": {"type": "object", "additionalProperties": False, "required": list(required),
                            "properties": {k: {"type": v} for k, v in types.items()}}}


_PYTYPES = {S: str, I: int, B: bool, O: dict}


def call(shop: Shop, name: str, arguments: dict) -> Any:
    if name not in TOOLS:
        raise ShopError(f"unknown tool {name}")
    _, types, required, handler = TOOLS[name]
    unknown = sorted(set(arguments) - set(types))
    missing = sorted(set(required) - set(arguments))
    if unknown or missing:
        raise ShopError(f"bad arguments; unknown: {unknown}, missing: {missing}")
    for key, value in arguments.items():
        expected = _PYTYPES[types[key]]
        if not isinstance(value, expected) or (expected is int and isinstance(value, bool)):
            raise ShopError(f"{key} must be a {types[key]}")
    return handler(shop, **arguments)


tool("shop_briefing", "Today's appointments, messages, open jobs, reorders and cash position.", "",
     reports.briefing)
tool("shop_settings_get", "Read shop settings.", "", lambda s: s.config)
tool("shop_settings_set", "Change shop settings (hours, rates, tax, bays, transports).", "changes:o!",
     lambda s, changes: config.save(changes, s.directory))
tool("message_resolve", "Mark a phone/SMS message as handled.", "message_id:i!", reports.resolve_message)

tool("customer_save", "Create or update a customer. Set consent only when the customer actually gave it.",
     "name:s! phone:s email:s sms_consent:b email_consent:b notes:s customer_id:i", customers.upsert_customer)
tool("customer_find", "Search by name, phone, email, plate or VIN.", "query:s!", customers.find_customers)
tool("vehicle_add", "Add a vehicle to a customer.",
     "customer_id:i! year:i make:s model:s engine:s vin:s plate:s mileage:i next_service_on:s", customers.add_vehicle)
tool("vehicle_update", "Update mileage, plate or next service date.",
     "vehicle_id:i! mileage:i plate:s next_service_on:s", customers.update_vehicle)
tool("vin_decode", "Decode a VIN using NHTSA (free; needs internet).", "vin:s!",
     lambda s, vin: customers.decode_vin(vin))
tool("recall_lookup", "NHTSA recall campaigns for a model year (free; needs internet).", "year:i! make:s! model:s!",
     lambda s, year, make, model: customers.recalls(year, make, model))

tool("schedule_open_slots", "Open appointment start times for a day.", "day:s! minutes:i", schedule.open_slots)
tool("schedule_book", "Book an appointment (checks hours, bays, technician).",
     "customer_id:i! start:s! reason:s! minutes:i vehicle_id:i technician:s", schedule.book)
tool("schedule_reschedule", "Move a booked appointment.", "appointment_id:i! start:s!", schedule.reschedule)
tool("schedule_status", "Set arrived, completed, cancelled or no_show.", "appointment_id:i! status:s!",
     schedule.set_status)
tool("schedule_day", "Appointments for a day (default today).", "day:s", schedule.day_view)

tool("part_search", "Search the shop's parts catalog and stock.", "query:s! fitment:s", inventory.search_parts)
tool("part_save", "Create or update a catalog part or consumable. Amounts are dollar strings.",
     "sku:s! name:s! unit_cost:s price:s brand:s fitment:s supplier:s reorder_point:s reorder_qty:s kind:s unit:s",
     inventory.save_part)
tool("part_import_csv", "Import a supplier price file (CSV).", "path:s!", inventory.import_parts)
tool("stock_receive", "Receive purchased stock and post it to the books.",
     "sku:s! quantity:s! unit_cost:s! paid_from:s reference:s", inventory.receive)
tool("consumable_use", "Record consumables used in the shop.", "sku:s! quantity:s! note:s",
     inventory.use_consumable)
tool("reorder_report", "Items at or below their reorder point.", "", inventory.reorder_report)
tool("labor_search", "Search the shop labor guide.", "query:s!", inventory.search_labor)
tool("labor_save", "Add or update a labor operation. source says where the hours came from.",
     "code:s! description:s! hours:s! source:s! applies_to:s", inventory.save_labor)
tool("labor_import_csv", "Import a labor guide CSV (code,description,hours,source,applies_to).", "path:s!",
     inventory.import_labor)

tool("job_create", "Open a new estimate.", "customer_id:i! concern:s! vehicle_id:i", jobs.create)
tool("job_add_line", "Add labor, part or fee. Labor quantity is hours, or a multiplier with labor_code.",
     "job_id:i! kind:s! quantity:s description:s sku:s labor_code:s unit_price:s", jobs.add_line)
tool("job_remove_line", "Remove an estimate line.", "job_id:i! line_id:i!", jobs.remove_line)
tool("job_get", "Job detail with totals in cents.", "job_id:i!", jobs.detail)
tool("job_print", "Customer-ready estimate or invoice text.", "job_id:i!", jobs.render)
tool("job_status", "Move a job: sent, approved, declined, in_progress, ready. approved needs approved_by.",
     "job_id:i! status:s! approved_by:s", jobs.set_status)
tool("job_invoice", "Invoice a ready job (consumes stock, posts to the books; irreversible).", "job_id:i!",
     jobs.invoice)
tool("job_payment", "Record a payment already collected.", "job_id:i! amount:s! method:s!", jobs.record_payment)
tool("job_board", "Open jobs and unpaid invoices.", "", jobs.board)

tool("books_expense", "Record an expense or equipment purchase.",
     "account:s! amount:s! memo:s! on_credit:b posted_on:s", books.record_expense)
tool("books_pay", "Pay accounts payable (2000), sales tax (2100) or a loan (2500).", "account:s! amount:s! memo:s!",
     books.pay_liability)
tool("books_owner", "Owner contribution (including opening cash) or draw.",
     "direction:s! amount:s! memo:s!", books.owner_transfer)
tool("books_profit_loss", "Profit and loss for a date range.", "start:s! end:s!", books.profit_and_loss)
tool("books_balance_sheet", "Balance sheet as of a date.", "as_of:s", books.balance_sheet)
tool("books_journal", "Journal lines for a date range, for the accountant.", "start:s! end:s!", books.export_rows)
tool("books_accounts", "Chart of accounts.", "", lambda s: books.ACCOUNTS)

tool("alert_queue", "Queue a text or email to a consenting customer (does not send).",
     "customer_id:i! body:s! channel:s subject:s", notify.queue)
tool("alert_generate", "Queue reminders, ready, service-due and balance notices.", "", notify.generate_alerts)
tool("alert_pending", "Review queued messages.", "", notify.pending)
tool("alert_cancel", "Cancel a queued message.", "message_id:i!", notify.cancel)
tool("alert_send", "Send all queued messages now (contacts real customers).", "", notify.send_pending)
