"""Customers, vehicles and free NHTSA VIN / recall lookups."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import date

from .context import Shop
from .util import ShopError, normalize_phone, require_text

VIN_PATTERN = re.compile(r"^[A-HJ-NPR-Z0-9]{17}$")


def upsert_customer(shop: Shop, name: str, phone: str = "", email: str = "",
                    sms_consent: bool | None = None, email_consent: bool | None = None,
                    notes: str | None = None, customer_id: int | None = None) -> dict:
    """Create a customer, or update the one matching the id or phone number.

    Consent is only ever changed when explicitly provided.
    """
    phone_value = normalize_phone(phone) if phone else None
    if email and not re.match(r"^[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+$", email):
        raise ShopError("email address is not valid")
    with shop.tx():
        existing = None
        if customer_id is not None:
            existing = shop.one("customers", customer_id)
        elif phone_value:
            existing = shop.conn.execute("SELECT * FROM customers WHERE phone=?", (phone_value,)).fetchone()
        changes = {"name": require_text(name, "name", 120)}
        if phone_value:
            changes["phone"] = phone_value
        if email:
            changes["email"] = email
        if sms_consent is not None:
            changes["sms_consent"] = int(bool(sms_consent))
        if email_consent is not None:
            changes["email_consent"] = int(bool(email_consent))
        if notes is not None:
            changes["notes"] = notes[:2000]
        if existing is None:
            row_id = shop.insert("customers", created_at=shop.stamp(), **changes)
        else:
            row_id = existing["id"]
            assignments = ",".join(f"{column}=?" for column in changes)
            shop.conn.execute(f"UPDATE customers SET {assignments} WHERE id=?", (*changes.values(), row_id))
        shop.audit("customer.save", {"id": row_id, **changes})
    return shop.one("customers", row_id)


def find_customers(shop: Shop, query: str) -> list[dict]:
    text = require_text(query, "query", 120)
    like = f"%{text}%"
    digits = re.sub(r"\D", "", text)
    phone_like = f"%{digits}%" if len(digits) >= 4 else None
    found = shop.rows(
        "SELECT DISTINCT c.* FROM customers c LEFT JOIN vehicles v ON v.customer_id=c.id "
        "WHERE c.name LIKE ? OR c.email LIKE ? OR c.phone LIKE ? OR v.plate LIKE ? OR v.vin LIKE ? "
        "ORDER BY c.name LIMIT 25", (like, like, phone_like, like, like))
    for customer in found:
        customer["vehicles"] = shop.rows("SELECT * FROM vehicles WHERE customer_id=?", (customer["id"],))
    return found


def add_vehicle(shop: Shop, customer_id: int, year: int | None = None, make: str = "", model: str = "",
                engine: str = "", vin: str = "", plate: str = "", mileage: int | None = None,
                next_service_on: str | None = None) -> dict:
    shop.one("customers", customer_id)
    vin = vin.strip().upper()
    if vin and not VIN_PATTERN.match(vin):
        raise ShopError("VIN must be 17 characters and cannot contain I, O or Q")
    with shop.tx():
        if vin and shop.conn.execute("SELECT 1 FROM vehicles WHERE vin=?", (vin,)).fetchone():
            raise ShopError(f"a vehicle with VIN {vin} is already on file")
        row_id = shop.insert("vehicles", customer_id=customer_id, year=year, make=make, model=model,
                             engine=engine, vin=vin or None, plate=plate.upper(), mileage=mileage,
                             next_service_on=_iso_date(next_service_on))
        shop.audit("vehicle.add", {"id": row_id, "customer_id": customer_id})
    return shop.one("vehicles", row_id)


def _iso_date(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError as exc:
        raise ShopError("next_service_on must look like 2027-01-15") from exc


def update_vehicle(shop: Shop, vehicle_id: int, mileage: int | None = None, plate: str = "",
                   next_service_on: str = "") -> dict:
    changes: dict = {}
    if mileage is not None:
        changes["mileage"] = mileage
    if plate:
        changes["plate"] = plate.upper()
    if next_service_on:
        changes["next_service_on"] = _iso_date(next_service_on)
    if not changes:
        raise ShopError("nothing to update")
    with shop.tx():
        shop.one("vehicles", vehicle_id)
        assignments = ",".join(f"{column}=?" for column in changes)
        shop.conn.execute(f"UPDATE vehicles SET {assignments} WHERE id=?", (*changes.values(), vehicle_id))
        shop.audit("vehicle.update", {"id": vehicle_id, **changes})
    return shop.one("vehicles", vehicle_id)


def _get_json(url: str) -> dict:
    request = urllib.request.Request(url, headers={"User-Agent": "autoshop-office"})
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return json.load(response)
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        raise ShopError(f"NHTSA lookup failed: {exc}") from exc


def decode_vin(vin: str) -> dict:
    """Decode a VIN with the free NHTSA vPIC service."""
    vin = vin.strip().upper()
    if not VIN_PATTERN.match(vin):
        raise ShopError("VIN must be 17 characters and cannot contain I, O or Q")
    data = _get_json(f"https://vpic.nhtsa.dot.gov/api/vehicles/DecodeVinValues/{vin}?format=json")
    row = (data.get("Results") or [{}])[0]
    return {"vin": vin, "year": row.get("ModelYear"), "make": row.get("Make"), "model": row.get("Model"),
            "trim": row.get("Trim"), "engine_liters": row.get("DisplacementL"),
            "cylinders": row.get("EngineCylinders"), "drive": row.get("DriveType"),
            "note": row.get("ErrorText")}


def recalls(year: int, make: str, model: str) -> list[dict]:
    """Open recall campaigns for a model (not VIN-specific completion status)."""
    query = urllib.parse.urlencode({"make": make, "model": model, "modelYear": int(year)})
    data = _get_json(f"https://api.nhtsa.gov/recalls/recallsByVehicle?{query}")
    return [{"campaign": r.get("NHTSACampaignNumber"), "component": r.get("Component"),
             "summary": r.get("Summary"), "consequence": r.get("Consequence"),
             "remedy": r.get("Remedy"), "park_it": r.get("parkIt")} for r in data.get("results", [])]
