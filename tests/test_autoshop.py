"""End-to-end tests of the business rules. Run: python3 -m unittest discover -s tests"""

import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from autoshop import books, cli, config, customers, inventory, jobs, mcp, notify, phone, schedule, tools  # noqa: E402
from autoshop.context import Shop  # noqa: E402
from autoshop.util import ShopError  # noqa: E402

MONDAY = datetime(2027, 1, 4, 10, 0)


class Base(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        config.save({"bays": 1, "tax_percent": "8", "shop_supplies_percent": "5",
                     "shop_supplies_cap": "25"}, self.dir)
        self.clock = MONDAY
        self.shop = Shop(self.dir, clock=lambda: self.clock)
        self.addCleanup(self.shop.close)
        self.customer = customers.upsert_customer(self.shop, "Pat Doe", "555-201-3000", sms_consent=True)


class SchedulingTests(Base):
    def test_capacity_hours_and_past_are_enforced(self):
        schedule.book(self.shop, self.customer["id"], "2027-01-05T09:00", "brakes")
        for start in ("2027-01-05T09:30", "2027-01-09T09:00", "2027-01-04T08:00", "2027-01-05T16:30"):
            with self.assertRaises(ShopError):
                schedule.book(self.shop, self.customer["id"], start, "x")
        self.assertNotIn("2027-01-05T09:00", schedule.open_slots(self.shop, "2027-01-05"))
        self.assertIn("2027-01-05T10:00", schedule.open_slots(self.shop, "2027-01-05"))

    def test_back_to_back_bookings_do_not_count_as_overlap(self):
        config.save({"bays": 2}, self.dir)
        self.shop.config = config.load(self.dir)
        for start in ("2027-01-05T09:00", "2027-01-05T10:00", "2027-01-05T09:00"):
            schedule.book(self.shop, self.customer["id"], start, "x")


class JobAndBooksTests(Base):
    def setUp(self):
        super().setUp()
        inventory.save_part(self.shop, "pad", "Pads", unit_cost="30", price="50")
        inventory.receive(self.shop, "PAD", "4", "30")
        self.job = jobs.create(self.shop, self.customer["id"], "squeal")["id"]
        jobs.add_line(self.shop, self.job, "labor", "2")
        jobs.add_line(self.shop, self.job, "part", "1", sku="pad")

    def test_full_cycle_balances(self):
        jobs.set_status(self.shop, self.job, "approved", "Pat by phone")
        jobs.set_status(self.shop, self.job, "in_progress")
        jobs.set_status(self.shop, self.job, "ready")
        total = jobs.invoice(self.shop, self.job)["total"]
        self.assertEqual(total, 25000 + 5000 + 1250 + 400)
        jobs.record_payment(self.shop, self.job, "100", "card")
        with self.assertRaises(ShopError):
            jobs.record_payment(self.shop, self.job, "1000", "cash")
        self.assertEqual(books.balance(self.shop, "1100"), total - 10000)
        self.assertEqual(books.balance(self.shop, "1200"), 9000)
        self.assertTrue(books.balance_sheet(self.shop)["balanced"])
        self.assertEqual(books.profit_and_loss(self.shop, "2027-01-01", "2027-01-31")["net_income"],
                         25000 + 5000 + 1250 - 3000)

    def test_unauthorized_extra_work_is_blocked(self):
        with self.assertRaises(ShopError):
            jobs.set_status(self.shop, self.job, "in_progress")
        jobs.set_status(self.shop, self.job, "approved", "Pat in person")
        jobs.add_line(self.shop, self.job, "labor", "1")
        with self.assertRaises(ShopError):
            jobs.set_status(self.shop, self.job, "in_progress")

    def test_failed_invoice_rolls_back_completely(self):
        jobs.add_line(self.shop, self.job, "part", "99", sku="pad")
        jobs.set_status(self.shop, self.job, "approved", "Pat")
        jobs.set_status(self.shop, self.job, "in_progress")
        jobs.set_status(self.shop, self.job, "ready")
        with self.assertRaises(ShopError):
            jobs.invoice(self.shop, self.job)
        self.assertEqual(inventory.get_part(self.shop, "PAD")["on_hand"], 4000)
        self.assertEqual(books.balance(self.shop, "4000"), 0)

    def test_unbalanced_entry_rejected(self):
        with self.assertRaises(ShopError):
            books.post(self.shop, "bad", [("1000", 5, 0), ("4000", 0, 4)])


class InventoryTests(Base):
    def test_consumable_use_reorder_and_import(self):
        inventory.import_parts(self.shop, str(ROOT / "examples/sample_parts.csv"))
        inventory.import_labor(self.shop, str(ROOT / "examples/sample_labor.csv"))
        inventory.receive(self.shop, "SAMPLE-CLEAN", "8", "3.50", paid_from="cash")
        inventory.use_consumable(self.shop, "SAMPLE-CLEAN", "3")
        self.assertIn("SAMPLE-CLEAN", [r["sku"] for r in inventory.reorder_report(self.shop)])
        self.assertEqual(books.balance(self.shop, "5100"), 1050)


class AlertTests(Base):
    def test_consent_dedupe_quiet_hours_and_opt_out(self):
        schedule.book(self.shop, self.customer["id"], "2027-01-05T09:00", "oil")
        self.assertEqual(notify.generate_alerts(self.shop)["queued"], 1)
        self.assertEqual(notify.generate_alerts(self.shop)["queued"], 0)
        self.clock = datetime(2027, 1, 4, 22, 0)
        self.assertEqual(notify.send_pending(self.shop)["held"], 1)
        self.clock = MONDAY
        phone.handle_sms(self.shop, self.customer["phone"], "stop")
        self.assertEqual(notify.send_pending(self.shop)["cancelled"], 1)
        with self.assertRaises(ShopError):
            notify.queue(self.shop, self.customer["id"], "hi")


class PhoneTests(Base):
    def test_booking_conversation(self):
        flow = phone.CallFlow(self.shop)
        flow.start("CA1", "+15559990000")
        for words in ("I want to book an appointment", "Sam Roe", "2015 Honda Civic", "grinding", "tomorrow"):
            flow.step("CA1", words)
        self.assertIn("You are booked", flow.step("CA1", "", "1"))
        flow.step("CA1", "", "1")
        self.assertEqual(customers.find_customers(self.shop, "Sam Roe")[0]["sms_consent"], 1)
        self.assertEqual(schedule.day_view(self.shop, "2027-01-05")[0]["customer"], "Sam Roe")

    def test_emergency_is_flagged_and_xml_is_escaped(self):
        flow = phone.CallFlow(self.shop)
        flow.start("CA2", "")
        self.assertIn("9 1 1", flow.step("CA2", "my car has smoke coming out"))
        self.assertEqual(self.shop.rows("SELECT urgent FROM messages")[0]["urgent"], 1)
        self.assertIn("&lt;x&gt;", phone.say("<x>"))

    def test_day_parsing(self):
        today = date(2027, 1, 4)
        self.assertEqual(phone.parse_day("next monday", today), date(2027, 1, 11))
        self.assertEqual(phone.parse_day("March 3rd", today), date(2027, 3, 3))
        self.assertIsNone(phone.parse_day("whenever", today))

    def test_webhook_requires_valid_signature(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), phone.make_handler(self.dir, "secret", "https://shop.example"))
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        params = {"CallSid": "CA3", "From": "+15559990000"}
        url = f"http://127.0.0.1:{server.server_address[1]}/voice"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def post(signed):
            request = urllib.request.Request(url, urllib.parse.urlencode(params).encode(),
                                             {"X-Twilio-Signature": signed})
            return opener.open(request, timeout=5).read().decode()

        with self.assertRaises(urllib.error.HTTPError) as caught:
            post("forged")
        self.assertEqual(caught.exception.code, 403)
        caught.exception.close()
        self.assertIn("<Gather", post(phone.signature("secret", "https://shop.example/voice", params)))

    def test_serving_refuses_insecure_setups(self):
        with self.assertRaises(ShopError):
            phone.serve(self.dir, "0.0.0.0", 0, insecure=True)


class InterfaceTests(Base):
    def test_every_tool_has_a_schema_and_validates_types(self):
        listed = mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
        self.assertEqual(len(listed), len(tools.TOOLS))
        with self.assertRaises(ShopError):
            tools.call(self.shop, "job_get", {"job_id": "1"})
        with self.assertRaises(ShopError):
            tools.call(self.shop, "schedule_book", {"customer_id": 1, "start": "x", "reason": "y", "source": "z"})
        json.dumps(tools.call(self.shop, "shop_briefing", {}))

    def test_backup(self):
        self.assertTrue(cli.backup(self.shop).is_file())


if __name__ == "__main__":
    unittest.main()
