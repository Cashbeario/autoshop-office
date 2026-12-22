"""Bay-capacity scheduling."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from .context import Shop
from .util import ShopError, parse_datetime, require_text

ACTIVE = "('booked','arrived')"


def business_window(shop: Shop, day: date) -> tuple[datetime, datetime] | None:
    hours = shop.config["hours"].get(str(day.weekday()))
    if not hours or day.isoformat() in shop.config["closed_dates"]:
        return None
    opening, closing = (time.fromisoformat(value) for value in hours)
    return datetime.combine(day, opening), datetime.combine(day, closing)


def _peak_load(shop: Shop, start: datetime, end: datetime, ignore_id: int | None = None) -> int:
    """Largest number of appointments occupying bays at any instant in [start, end)."""
    overlapping = shop.rows(
        f"SELECT starts_at, ends_at FROM appointments WHERE status IN {ACTIVE} "
        "AND starts_at < ? AND ends_at > ? AND id IS NOT ?", (end.isoformat(), start.isoformat(), ignore_id))
    events = sorted([(max(a["starts_at"], start.isoformat()), 1) for a in overlapping]
                    + [(a["ends_at"], -1) for a in overlapping])
    load = peak = 0
    for _, delta in events:
        load += delta
        peak = max(peak, load)
    return peak


def _check(shop: Shop, start: datetime, minutes: int, technician: str, ignore_id: int | None = None) -> datetime:
    if not 15 <= minutes <= 600:
        raise ShopError("duration must be between 15 and 600 minutes")
    end = start + timedelta(minutes=minutes)
    window = business_window(shop, start.date())
    if window is None or start < window[0] or end > window[1]:
        raise ShopError("that time is outside business hours")
    if start < shop.now():
        raise ShopError("that time is in the past")
    if _peak_load(shop, start, end, ignore_id) >= shop.config["bays"]:
        raise ShopError("all bays are booked for that time")
    if technician and shop.conn.execute(
            f"SELECT 1 FROM appointments WHERE status IN {ACTIVE} AND technician=? "
            "AND starts_at < ? AND ends_at > ? AND id IS NOT ?",
            (technician, end.isoformat(), start.isoformat(), ignore_id)).fetchone():
        raise ShopError(f"{technician} is already booked for that time")
    return end


def open_slots(shop: Shop, day: str, minutes: int = 60, limit: int = 50) -> list[str]:
    try:
        target = date.fromisoformat(day)
    except ValueError as exc:
        raise ShopError("day must look like 2027-01-15") from exc
    window = business_window(shop, target)
    if window is None:
        return []
    slot, end = window
    step = timedelta(minutes=shop.config["slot_minutes"])
    duration = timedelta(minutes=minutes)
    found: list[str] = []
    while slot + duration <= end and len(found) < limit:
        if slot >= shop.now() and _peak_load(shop, slot, slot + duration) < shop.config["bays"]:
            found.append(slot.isoformat(timespec="minutes"))
        slot += step
    return found


def book(shop: Shop, customer_id: int, start: str, reason: str, minutes: int = 60,
         vehicle_id: int | None = None, technician: str = "", source: str = "staff") -> dict:
    begins = parse_datetime(start)
    shop.one("customers", customer_id)
    if vehicle_id is not None and shop.one("vehicles", vehicle_id)["customer_id"] != customer_id:
        raise ShopError("that vehicle belongs to a different customer")
    with shop.tx():  # capacity check and insert are atomic
        ends = _check(shop, begins, minutes, technician)
        row_id = shop.insert("appointments", customer_id=customer_id, vehicle_id=vehicle_id,
                             starts_at=begins.isoformat(), ends_at=ends.isoformat(),
                             reason=require_text(reason, "reason"), technician=technician or None,
                             source=source, created_at=shop.stamp())
        shop.audit("appointment.book", {"id": row_id, "start": start, "source": source})
    return shop.one("appointments", row_id)


def reschedule(shop: Shop, appointment_id: int, start: str) -> dict:
    begins = parse_datetime(start)
    with shop.tx():
        current = shop.one("appointments", appointment_id)
        if current["status"] != "booked":
            raise ShopError("only booked appointments can be rescheduled")
        length = parse_datetime(current["ends_at"]) - parse_datetime(current["starts_at"])
        ends = _check(shop, begins, int(length.total_seconds() // 60), current["technician"] or "", appointment_id)
        shop.conn.execute("UPDATE appointments SET starts_at=?, ends_at=? WHERE id=?",
                          (begins.isoformat(), ends.isoformat(), appointment_id))
        shop.audit("appointment.reschedule", {"id": appointment_id, "start": start})
    return shop.one("appointments", appointment_id)


def set_status(shop: Shop, appointment_id: int, status: str) -> dict:
    allowed = {"booked": {"arrived", "cancelled", "no_show"}, "arrived": {"completed", "cancelled"}}
    with shop.tx():
        current = shop.one("appointments", appointment_id)
        if status not in allowed.get(current["status"], set()):
            raise ShopError(f"cannot change appointment from {current['status']} to {status}")
        shop.conn.execute("UPDATE appointments SET status=? WHERE id=?", (status, appointment_id))
        shop.audit("appointment.status", {"id": appointment_id, "status": status})
    return shop.one("appointments", appointment_id)


def day_view(shop: Shop, day: str = "") -> list[dict]:
    target = day or shop.now().date().isoformat()
    return shop.rows(
        "SELECT a.*, c.name AS customer, c.phone, v.year, v.make, v.model FROM appointments a "
        "JOIN customers c ON c.id=a.customer_id LEFT JOIN vehicles v ON v.id=a.vehicle_id "
        "WHERE substr(a.starts_at,1,10)=? AND a.status<>'cancelled' ORDER BY a.starts_at", (target,))
