"""Phone and text answering over Twilio-compatible voice/SMS webhooks.

The dialogue is a deterministic state machine: predictable, free to run, and
unable to quote prices, promise work or disclose account details.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import sys
import urllib.parse
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

from . import customers, schedule
from .context import Shop
from .util import ShopError, normalize_phone, parse_datetime

MAX_BODY = 16_384
MAX_RETRIES = 2
MAX_OPEN_PHONE_BOOKINGS = 3
EMERGENCY = re.compile(r"\b(fire|smoke|smoking|accident|crash|injur\w*|hurt|no brakes|brakes? fail\w*|gas leak)\b", re.I)
PERSON = re.compile(r"\b(person|human|someone|representative|manager|operator|speak to|talk to)\b", re.I)
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def say(text: str) -> str:
    return f"<Say>{escape(text)}</Say>"


def response(*parts: str) -> str:
    return '<?xml version="1.0" encoding="UTF-8"?><Response>' + "".join(parts) + "</Response>"


def ask(prompt: str) -> str:
    gather = ('<Gather input="speech dtmf" speechTimeout="auto" timeout="6" numDigits="1" '
              f'action="/voice/step" method="POST">{say(prompt)}</Gather>')
    return response(gather, '<Redirect method="POST">/voice/step</Redirect>')


def hang_up(text: str) -> str:
    return response(say(text), "<Hangup/>")


def parse_day(text: str, today: date) -> date | None:
    """Understand 'today', 'tomorrow', weekday names and 'March 3'."""
    lowered = text.lower()
    if "today" in lowered:
        return today
    if "tomorrow" in lowered:
        return today + timedelta(days=1)
    for index, name in enumerate(WEEKDAYS):
        if name in lowered:
            return today + timedelta(days=(index - today.weekday()) % 7 or 7)
    match = re.search(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.? (\d{1,2})", lowered)
    if match:
        month = "jan feb mar apr may jun jul aug sep oct nov dec".split().index(match[1]) + 1
        for year in (today.year, today.year + 1):
            try:
                candidate = date(year, month, int(match[2]))
            except ValueError:
                continue
            if candidate >= today:
                return candidate
    return None


class CallFlow:
    """One turn of a phone call. State is persisted between webhooks."""

    def __init__(self, shop: Shop):
        self.shop = shop

    def start(self, call_id: str, caller: str) -> str:
        state = {"step": "intent", "caller": caller, "retries": 0}
        self._save(call_id, state)
        return ask(f"Thank you for calling {self.shop.config['shop_name']}. You are talking with an automated "
                   "assistant. Say book an appointment, check on my car, leave a message, or speak to a person.")

    def step(self, call_id: str, speech: str, digit: str = "") -> str:
        row = self.shop.conn.execute("SELECT state FROM call_sessions WHERE call_id=?", (call_id,)).fetchone()
        if row is None:
            return hang_up("Sorry, something went wrong. Please call again.")
        state = json.loads(row["state"])
        heard = (speech or "").strip()[:500]
        if EMERGENCY.search(heard):
            self._message(state, f"URGENT: {heard}", urgent=True)
            return self._transfer("If anyone is in danger, hang up and dial 9 1 1.")
        if PERSON.search(heard) or digit == "0":
            return self._transfer("Connecting you now.", state)
        if not heard and not digit:
            state["retries"] += 1
            if state["retries"] > MAX_RETRIES:
                self._message(state, "Caller could not be understood; please call back.")
                return hang_up("I could not hear you. Someone will call you back. Goodbye.")
            self._save(call_id, state)
            return ask("Sorry, I did not catch that. Please say it again, or press zero for a person.")
        state["retries"] = 0
        reply = getattr(self, f"_on_{state['step']}")(state, heard, digit)
        self._save(call_id, state)
        return reply

    # -- dialogue steps -------------------------------------------------

    def _on_intent(self, state: dict, heard: str, digit: str) -> str:
        lowered = heard.lower()
        if re.search(r"book|appoint|schedul|bring|drop", lowered) or digit == "1":
            state["step"] = "name"
            return ask("Happy to help. What is your first and last name?")
        if re.search(r"status|ready|check|my car|pick ?up", lowered) or digit == "2":
            return self._status(state)
        state["step"] = "message"
        return ask("Please tell me your message.")

    def _on_message(self, state: dict, heard: str, digit: str) -> str:
        self._message(state, heard)
        return hang_up("Got it. We will get back to you. Goodbye.")

    def _on_name(self, state: dict, heard: str, digit: str) -> str:
        state["name"] = heard.rstrip(". ")[:120]
        state["step"] = "vehicle"
        return ask("What year, make and model is the vehicle?")

    def _on_vehicle(self, state: dict, heard: str, digit: str) -> str:
        state["vehicle"] = heard[:120]
        state["step"] = "reason"
        return ask("Briefly, what is going on with it?")

    def _on_reason(self, state: dict, heard: str, digit: str) -> str:
        state["reason"] = heard[:300]
        state["step"] = "day"
        return ask("What day would you like to come in?")

    def _on_day(self, state: dict, heard: str, digit: str) -> str:
        day = parse_day(heard, self.shop.now().date())
        slots = schedule.open_slots(self.shop, day.isoformat()) if day else []
        if not slots:
            return ask("I have nothing open then. Please say another day, like Tuesday or tomorrow.")
        morning = next((s for s in slots if s[11:13] < "12"), slots[0])
        afternoon = next((s for s in slots if s[11:13] >= "12"), slots[-1])
        state["slots"] = list(dict.fromkeys([morning, afternoon]))
        state["step"] = "slot"
        choices = " or ".join(f"press {i} for {self._spoken(s)}" for i, s in enumerate(state["slots"], 1))
        return ask(f"Please {choices}.")

    def _on_slot(self, state: dict, heard: str, digit: str) -> str:
        words = heard.lower()
        choice = digit or ("1" if re.search(r"\b(one|1|first)\b", words)
                           else "2" if re.search(r"\b(two|2|second)\b", words) else "")
        if not choice.isdigit() or not 1 <= int(choice) <= len(state["slots"]):
            state["step"] = "day"
            return ask("No problem. What other day would you like?")
        slot = state["slots"][int(choice) - 1]
        if self._too_many_bookings(state["caller"]):
            self._message(state, f"Caller already has several bookings and asked for {slot}; please call back.")
            return hang_up("You already have appointments with us, so we will call you to confirm. Goodbye.")
        try:
            self._book(state, slot)
        except ShopError:
            state["step"] = "day"
            return ask("Sorry, that time was just taken. What other day works?")
        booked = f"You are booked for {self._spoken(slot)}."
        if not state["caller"]:
            return hang_up(f"{booked} We will see you then. Goodbye.")
        state["step"] = "consent"
        return ask(f"{booked} May we text reminders and updates about your vehicle to this number? "
                   "Press 1 for yes, or 2 for no. Message rates may apply, and you can reply STOP at any time.")

    def _on_consent(self, state: dict, heard: str, digit: str) -> str:
        if digit == "1" or re.search(r"\b(yes|yeah|sure|okay|ok)\b", heard, re.I):
            with self.shop.tx():
                self.shop.conn.execute("UPDATE customers SET sms_consent=1 WHERE phone=?", (state["caller"],))
                self.shop.audit("consent.sms.granted", {"phone": state["caller"], "via": "call"})
        return hang_up("Thank you. We will see you then. Goodbye.")

    def _too_many_bookings(self, phone_number: str) -> bool:
        row = self.shop.conn.execute(
            "SELECT COUNT(*) AS n FROM appointments a JOIN customers c ON c.id=a.customer_id WHERE c.phone=? "
            "AND a.status='booked' AND a.starts_at>=?", (phone_number or None, self.shop.stamp())).fetchone()
        return row["n"] >= MAX_OPEN_PHONE_BOOKINGS

    # -- actions ----------------------------------------------------------

    def _book(self, state: dict, slot: str) -> None:
        phone = state["caller"]
        known = self.shop.conn.execute("SELECT id FROM customers WHERE phone=?", (phone or None,)).fetchone()
        with self.shop.tx():
            if known:
                # Never rename an existing record from an unverified call.
                customer_id = known["id"]
            else:
                customer_id = customers.upsert_customer(self.shop, state["name"], phone)["id"]
            reason = f"{state['vehicle']}: {state['reason']} (caller gave name: {state['name']})"
            schedule.book(self.shop, customer_id, slot, reason, source="phone")
        if not phone:
            self._message(state, f"Booked {slot} with no caller ID; confirm a callback number.")

    def _status(self, state: dict) -> str:
        # Caller ID can be spoofed, so only a coarse status is disclosed.
        row = self.shop.conn.execute(
            "SELECT j.status FROM jobs j JOIN customers c ON c.id=j.customer_id WHERE c.phone=? "
            "AND j.status IN ('approved','in_progress','ready') ORDER BY j.id DESC", (state["caller"],)).fetchone()
        if row is None:
            state["step"] = "message"
            return ask("I could not find open work for this number. Please leave your name and question.")
        if row["status"] == "ready":
            return hang_up("Good news, your vehicle is ready for pickup. Goodbye.")
        return hang_up("Your vehicle is still being worked on. We will contact you when it is ready. Goodbye.")

    def _transfer(self, lead: str, state: dict | None = None) -> str:
        if state:
            self._message(state, "Caller asked for a person; call back if the transfer was missed.")
        target = self.shop.config["transfer_number"]
        if target:
            return response(say(lead), f"<Dial timeout={quoteattr('25')}>{escape(target)}</Dial>",
                            say("Nobody was able to pick up. We will call you back."))
        return hang_up(f"{lead} Someone will call you back as soon as possible.")

    def _message(self, state: dict, body: str, urgent: bool = False) -> None:
        with self.shop.tx():
            self.shop.insert("messages", phone=state.get("caller") or "unknown", body=body[:1000],
                             source="phone", urgent=int(urgent), created_at=self.shop.stamp())

    def _save(self, call_id: str, state: dict) -> None:
        with self.shop.tx():
            self.shop.conn.execute(
                "INSERT INTO call_sessions(call_id,state,updated_at) VALUES(?,?,?) ON CONFLICT(call_id) "
                "DO UPDATE SET state=excluded.state, updated_at=excluded.updated_at",
                (call_id, json.dumps(state), self.shop.stamp()))

    @staticmethod
    def _spoken(slot: str) -> str:
        return parse_datetime(slot).strftime("%A, %B %d at %I:%M %p").replace(" 0", " ")


def handle_sms(shop: Shop, sender: str, body: str) -> str:
    """Honor opt-out / opt-in keywords; everything else goes to the inbox."""
    keyword = body.strip().upper()
    with shop.tx():
        if keyword in ("STOP", "STOPALL", "UNSUBSCRIBE", "CANCEL", "END", "QUIT"):
            shop.conn.execute("UPDATE customers SET sms_consent=0 WHERE phone=?", (sender,))
            shop.audit("consent.sms.revoked", {"phone": sender})
        elif keyword in ("START", "UNSTOP"):
            shop.conn.execute("UPDATE customers SET sms_consent=1 WHERE phone=?", (sender,))
            shop.audit("consent.sms.granted", {"phone": sender})
        elif keyword:
            shop.insert("messages", phone=sender, body=body[:1000], source="sms",
                        urgent=int(bool(EMERGENCY.search(body))), created_at=shop.stamp())
    return response()


def signature(token: str, url: str, params: dict[str, str]) -> str:
    """Twilio request signature (HMAC-SHA1 over URL and sorted parameters)."""
    payload = url + "".join(key + params[key] for key in sorted(params))
    return base64.b64encode(hmac.new(token.encode(), payload.encode(), hashlib.sha1).digest()).decode()


def make_handler(directory: Path, token: str, public_url: str):
    class Handler(BaseHTTPRequestHandler):
        timeout = 15

        def do_POST(self) -> None:  # noqa: N802 (stdlib naming)
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                return self._reply(400, "bad request")
            if not 0 < length <= MAX_BODY:
                return self._reply(413, "bad body size")
            raw = self.rfile.read(length).decode("utf-8", "replace")
            params = dict(urllib.parse.parse_qsl(raw, keep_blank_values=True))
            if token:
                expected = signature(token, public_url.rstrip("/") + self.path, params)
                if not hmac.compare_digest(expected.encode(), self.headers.get("X-Twilio-Signature", "").encode()):
                    return self._reply(403, "invalid signature")
            shop = Shop(directory, actor="phone")
            try:
                try:
                    caller = normalize_phone(params.get("From", ""))
                except ShopError:
                    caller = ""
                call_id = params.get("CallSid", "")
                if self.path == "/voice" and call_id:
                    body = CallFlow(shop).start(call_id, caller)
                elif self.path == "/voice/step" and call_id:
                    body = CallFlow(shop).step(call_id, params.get("SpeechResult", ""), params.get("Digits", ""))
                elif self.path == "/sms" and caller:
                    body = handle_sms(shop, caller, params.get("Body", ""))
                else:
                    return self._reply(404, "not found")
                self._reply(200, body, "text/xml")
            except Exception as exc:  # the caller must always hear something
                print(f"phone error: {type(exc).__name__}: {exc}", file=sys.stderr)
                self._reply(200, hang_up("Sorry, we had a problem. Please call back shortly."), "text/xml")
            finally:
                shop.close()

        def _reply(self, status: int, body: str, kind: str = "text/plain") -> None:
            data = body.encode()
            self.send_response(status)
            self.send_header("Content-Type", f"{kind}; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args) -> None:  # no caller data in logs
            return

    return Handler


def serve(directory: Path, host: str = "127.0.0.1", port: int = 8787, insecure: bool = False) -> None:
    shop = Shop(directory)
    public_url = shop.config["public_url"]
    shop.close()
    token = os.environ.get("TWILIO_AUTH_TOKEN", "")
    if insecure:
        if host not in ("127.0.0.1", "localhost"):
            raise ShopError("--insecure-dev only works on localhost")
        token = ""
    elif not (token and public_url.startswith("https://")):
        raise ShopError("set TWILIO_AUTH_TOKEN and an https public_url setting before serving calls")
    server = ThreadingHTTPServer((host, port), make_handler(directory, token, public_url))
    print(f"phone agent listening on http://{host}:{port}", file=sys.stderr)
    server.serve_forever()
