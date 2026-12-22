"""Customer alerts: consent-aware outbox with quiet hours and de-duplication."""

from __future__ import annotations

import base64
import os
import smtplib
import sqlite3
import ssl
import urllib.error
import urllib.parse
import urllib.request
from datetime import time, timedelta
from email.message import EmailMessage

from . import jobs
from .context import Shop
from .util import ShopError, money, parse_datetime, require_text


def queue(shop: Shop, customer_id: int, body: str, channel: str = "sms", subject: str = "",
          dedupe_key: str | None = None) -> dict | None:
    """Queue a message. Returns None when the dedupe key was already used."""
    customer = shop.one("customers", customer_id)
    if channel not in ("sms", "email"):
        raise ShopError("channel must be sms or email")
    recipient = customer["phone"] if channel == "sms" else customer["email"]
    if not recipient:
        raise ShopError(f"{customer['name']} has no {channel} contact on file")
    if not customer[f"{channel}_consent"]:
        raise ShopError(f"{customer['name']} has not consented to {channel} messages")
    text = require_text(body, "body", 1200)
    if channel == "sms" and "STOP" not in text:
        text += " Reply STOP to opt out."
    try:
        with shop.tx():
            row_id = shop.insert("outbox", customer_id=customer_id, channel=channel, recipient=recipient,
                                 subject=subject[:150].replace("\n", " "), body=text,
                                 dedupe_key=dedupe_key, created_at=shop.stamp())
            shop.audit("notify.queue", {"id": row_id, "channel": channel})
    except sqlite3.IntegrityError:
        if dedupe_key:
            return None
        raise
    return shop.one("outbox", row_id)


def in_quiet_hours(shop: Shop) -> bool:
    start = time.fromisoformat(shop.config["quiet_hours"]["start"])
    end = time.fromisoformat(shop.config["quiet_hours"]["end"])
    current = shop.now().time()
    if start <= end:
        return start <= current < end
    return current >= start or current < end


def pending(shop: Shop) -> list[dict]:
    return shop.rows("SELECT * FROM outbox WHERE status='queued' ORDER BY id")


def cancel(shop: Shop, message_id: int) -> dict:
    with shop.tx():
        shop.conn.execute("UPDATE outbox SET status='cancelled' WHERE id=? AND status='queued'", (message_id,))
        shop.audit("notify.cancel", {"id": message_id})
    return shop.one("outbox", message_id)


def _send_twilio(shop: Shop, message: dict) -> None:
    sid, token = os.environ.get("TWILIO_ACCOUNT_SID", ""), os.environ.get("TWILIO_AUTH_TOKEN", "")
    if not (sid.startswith("AC") and sid.isalnum() and token and shop.config["sms_from"]):
        raise ShopError("set TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN and the sms_from setting")
    data = urllib.parse.urlencode(
        {"To": message["recipient"], "From": shop.config["sms_from"], "Body": message["body"]}).encode()
    request = urllib.request.Request(f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json", data=data)
    request.add_header("Authorization", "Basic " + base64.b64encode(f"{sid}:{token}".encode()).decode())
    with urllib.request.urlopen(request, timeout=20):
        pass


def _send_smtp(shop: Shop, message: dict) -> None:
    if not (shop.config["smtp_host"] and shop.config["email_from"]):
        raise ShopError("set the smtp_host and email_from settings")
    email = EmailMessage()
    email["From"], email["To"] = shop.config["email_from"], message["recipient"]
    email["Subject"] = message["subject"] or f"Message from {shop.config['shop_name']}"
    email.set_content(message["body"])
    with smtplib.SMTP(shop.config["smtp_host"], int(shop.config["smtp_port"]), timeout=20) as server:
        server.starttls(context=ssl.create_default_context())
        if shop.config["smtp_user"]:
            server.login(shop.config["smtp_user"], os.environ.get("SMTP_PASSWORD", ""))
        server.send_message(email)


def send_pending(shop: Shop) -> dict:
    """Deliver queued messages, at most once each."""
    if in_quiet_hours(shop):
        return {"sent": 0, "held": len(pending(shop)), "reason": "quiet hours"}
    counts = {"sent": 0, "dry_run": 0, "failed": 0, "cancelled": 0}
    for message in pending(shop):
        with shop.tx():  # claim the row so concurrent senders cannot double-send
            claimed = shop.conn.execute("UPDATE outbox SET status='sending' WHERE id=? AND status='queued'",
                                        (message["id"],)).rowcount
        if not claimed:
            continue
        error = ""
        transport = shop.config[f"{message['channel']}_transport"]
        if not shop.one("customers", message["customer_id"])[f"{message['channel']}_consent"]:
            status = "cancelled"
        elif transport == "dry-run":
            status = "dry_run"
        else:
            try:
                (_send_twilio if transport == "twilio" else _send_smtp)(shop, message)
                status = "sent"
            except (ShopError, OSError, urllib.error.URLError, smtplib.SMTPException) as exc:
                status, error = "failed", str(exc)[:300]
        with shop.tx():
            shop.conn.execute("UPDATE outbox SET status=?, error=?, sent_at=? WHERE id=?",
                              (status, error, shop.stamp(), message["id"]))
            shop.audit("notify.result", {"id": message["id"], "status": status})
        counts[status] += 1
    return counts


def generate_alerts(shop: Shop) -> dict:
    """Queue reminders, ready notices, service-due and balance messages (idempotent)."""
    today = shop.now().date()
    name = shop.config["shop_name"]
    candidates: list[tuple[int, str, str]] = []
    for a in shop.rows("SELECT * FROM appointments WHERE status='booked' AND substr(starts_at,1,10)=?",
                       ((today + timedelta(days=1)).isoformat(),)):
        when = parse_datetime(a["starts_at"]).strftime("%A at %I:%M %p")
        candidates.append((a["customer_id"], f"{name}: reminder, your appointment is {when}.",
                           f"reminder:{a['id']}:{a['starts_at']}"))
    for j in shop.rows("SELECT * FROM jobs WHERE status='ready'"):
        total = money(jobs.detail(shop, j["id"])["totals"]["total"])
        candidates.append((j["customer_id"], f"{name}: your vehicle is ready. Total {total}.", f"ready:{j['id']}"))
    for v in shop.rows("SELECT * FROM vehicles WHERE next_service_on IS NOT NULL AND next_service_on<=?",
                       ((today + timedelta(days=7)).isoformat(),)):
        candidates.append((v["customer_id"],
                           f"{name}: your {v['make']} {v['model']} is due for service. Call {shop.config['shop_phone']}.",
                           f"service:{v['id']}:{v['next_service_on']}"))
    for row in jobs.board(shop):
        if row["status"] == "invoiced":
            job = shop.one("jobs", row["id"])
            if job["invoiced_at"][:10] <= (today - timedelta(days=7)).isoformat():
                candidates.append((job["customer_id"],
                                   f"{name}: a balance of {money(row['balance'])} remains on invoice {row['id']}.",
                                   f"balance:{row['id']}:{today.year}:{today.isocalendar()[1] // 2}"))
    queued, skipped = 0, 0
    for customer_id, body, key in candidates:
        customer = shop.one("customers", customer_id)
        channel = "sms" if customer["sms_consent"] and customer["phone"] else "email"
        try:
            queued += queue(shop, customer_id, body, channel, dedupe_key=key) is not None
        except ShopError:
            skipped += 1  # no consent or no contact details
    return {"queued": queued, "skipped_no_consent": skipped}
