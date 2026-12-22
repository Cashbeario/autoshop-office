# AutoShop Office

A Claude Code plugin that runs the office of an independent auto repair shop. Python standard library only;
data stays in a local SQLite database.

## What it does

| Area | Capability |
|---|---|
| Phone and text | Scripted automated answering: booking, car status, messages, transfer to a person, STOP/START |
| Scheduling | Bay-capacity and technician conflict checks, business hours, holidays |
| Customer alerts | Appointment reminder, car ready, service due, unpaid balance; consent and quiet hours enforced |
| Parts | Your catalog, supplier CSV import, markup pricing, VIN decode and recalls (NHTSA) |
| Estimates | Labor and parts, recorded authorization, over-approval blocking, invoices, payments |
| Bookkeeping | Double-entry ledger, P&L, balance sheet, journal for your accountant |
| Consumables | Usage tracking, average cost, reorder list |

## What it does not do

- It has no parts-supplier live pricing and no licensed labor-time guide. You import your own.
- It does not process cards, run payroll, file taxes or reconcile bank statements.
- The phone agent follows a fixed script. It is not a free-form conversational AI.
- Twilio, SMTP sending and the phone line have **not** been tested against live services.

## Requirements

Python 3.10+ and Claude Code. On Windows also run `pip install tzdata`, and make sure `python3` is on PATH.

## Install

Unzip, then from the folder that contains `autoshop-office`:

```bash
claude plugin marketplace add ./autoshop-office
```

```bash
claude plugin install autoshop-office@autoshop-tools
```

Then in Claude Code say: **set up my shop**. Daily use: "run the morning briefing", "book Sam for brakes
Tuesday", "write an estimate for the Accord", "what did we make this month".

Data lives in `~/.autoshop-office` (override with `AUTOSHOP_DATA_DIR`; use the same value everywhere).

## Phone line and texting (optional, not free)

Real phone calls need a carrier. The webhooks are Twilio-compatible; Twilio charges per number, minute
and message, and US business texting requires A2P 10DLC registration.

1. Put an HTTPS reverse proxy or tunnel in front of port 8787 and rate-limit it.
2. Set the `public_url` (exactly as the carrier calls it) and `transfer_number` settings.
3. Start the server:

```bash
TWILIO_AUTH_TOKEN=your-token ./autoshop-office/scripts/autoshop serve-phone
```

4. Point the number's voice webhook to `https://YOUR-HOST/voice` and messaging to `https://YOUR-HOST/sms` (POST).

To send texts set `sms_transport` to `twilio`, set `sms_from`, and export `TWILIO_ACCOUNT_SID` and
`TWILIO_AUTH_TOKEN`. For email set `email_transport` to `smtp`, the `smtp_*` and `email_from` settings,
and export `SMTP_PASSWORD`. Both default to `dry-run`, which records messages without sending.

## Unattended jobs (cron)

```bash
*/15 * * * * /path/to/autoshop-office/scripts/autoshop run-jobs --send
```

```bash
30 18 * * * /path/to/autoshop-office/scripts/autoshop backup
```

`run-jobs --send` sends without review. Leave off `--send` to approve messages in Claude first.

## Privacy and legal

- What Claude reads through the tools (names, phones, vehicles, messages) is sent to your Claude provider.
- Get consent before texting or emailing. Check your state's rules on written estimates, authorization,
  invoices, texting and automated phone systems. The wording here is not legal advice.
- Encrypt the disk and copy backups off the machine.

## Test

```bash
python3 -m unittest discover -s tests
```
