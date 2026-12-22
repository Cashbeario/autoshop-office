"""Daily briefing and the message inbox."""

from __future__ import annotations

from . import books, inventory, jobs, notify, schedule
from .context import Shop


def briefing(shop: Shop) -> dict:
    today = shop.now().date().isoformat()
    return {
        "date": today,
        "appointments": schedule.day_view(shop, today),
        "messages": shop.rows("SELECT * FROM messages WHERE handled=0 ORDER BY urgent DESC, id LIMIT 50"),
        "jobs": jobs.board(shop),
        "reorder": inventory.reorder_report(shop),
        "unsent_alerts": len(notify.pending(shop)),
        "delivery_problems": shop.rows("SELECT id, recipient, status, error FROM outbox "
                                       "WHERE status IN ('failed','sending') ORDER BY id DESC LIMIT 20"),
        "cash": books.balance(shop, "1000"),
        "receivables": books.balance(shop, "1100"),
        "payables": books.balance(shop, "2000"),
        "sales_tax_owed": books.balance(shop, "2100"),
        "money_units": "cents; quantities are thousandths",
    }


def resolve_message(shop: Shop, message_id: int) -> dict:
    with shop.tx():
        shop.one("messages", message_id)
        shop.conn.execute("UPDATE messages SET handled=1 WHERE id=?", (message_id,))
        shop.audit("message.handled", {"id": message_id})
    return shop.one("messages", message_id)
