# Software Design Document — AutoShop Office 1.0.0

## 1. Layout

| Path | Contents |
|---|---|
| `.claude-plugin/` | Plugin and marketplace manifests |
| `.mcp.json`, `server/mcp_server.py` | MCP server registration and entry point |
| `skills/`, `agents/`, `hooks/` | Claude-facing procedures and guard |
| `server/autoshop/util.py` | `ShopError`, money, quantity, time, phone parsing |
| `config.py` | Settings defaults, validation, atomic save |
| `db.py`, `context.py` | Schema, migrations, transactions, audit, `Shop` wiring |
| `customers.py` | Customers, vehicles, NHTSA |
| `schedule.py` | Hours, capacity, appointments |
| `inventory.py` | Parts, stock, consumables, labor guide, CSV import |
| `jobs.py` | Estimate to payment |
| `books.py` | Chart of accounts, posting, reports |
| `notify.py` | Outbox, transports, alert generation |
| `phone.py` | Voice and SMS webhooks |
| `reports.py`, `tools.py`, `mcp.py`, `cli.py` | Briefing, tool registry, protocol, command line |

Dependency direction: entry points → `tools` → domain modules → `context` → `db`, `config`, `util`.

## 2. Data model

```mermaid
erDiagram
  customers ||--o{ vehicles : owns
  customers ||--o{ appointments : books
  customers ||--o{ jobs : requests
  customers ||--o{ outbox : receives
  vehicles ||--o{ appointments : for
  vehicles ||--o{ jobs : for
  jobs ||--|{ job_lines : contains
  parts ||--o{ job_lines : sold_as
  parts ||--o{ stock_moves : tracked_by
  journal ||--|{ journal_lines : balances
```

Standalone tables: `labor_guide`, `messages`, `call_sessions`, `audit`. Money columns are integer cents;
`parts.on_hand`, `reorder_*`, `job_lines.qty`, `stock_moves.qty` and `labor_guide.hours` are integer
thousandths. Timestamps are ISO-8601 shop-local time without offset.

## 3. State machines

```mermaid
stateDiagram-v2
  [*] --> draft
  draft --> sent
  draft --> approved
  draft --> declined
  sent --> approved
  sent --> declined
  declined --> sent
  declined --> approved
  approved --> in_progress
  approved --> declined
  in_progress --> ready
  in_progress --> approved: re-authorize
  ready --> in_progress
  ready --> approved: re-authorize
  ready --> invoiced
  invoiced --> [*]
```

Appointments: `booked → arrived → completed`; `booked → cancelled | no_show`; `arrived → cancelled`.
Outbox: `queued → sending → sent | dry_run | failed | cancelled`; `queued → cancelled`.

## 4. Core rules

**Transactions.** `db.transaction` issues `BEGIN IMMEDIATE` and is re-entrant. Booking checks and inserts in one
transaction, so concurrent processes cannot double-book. A failure anywhere in invoicing rolls back stock,
ledger and status together.

**Totals.** line = round_half_up(qty × unit / 1000). Shop supplies = percent of labor, capped when a cap is set.
Taxable = parts (+ labor if `tax_labor`). Fees and shop supplies are not taxed; confirm this matches local law.

**Weighted average cost.** On receipt: (on_hand × cost + received × new_cost) ÷ total, rounded to the cent.
Rounding can leave the inventory account a few cents from on_hand × cost; the accountant adjusts at period end.

**Postings.**

| Event | Debit | Credit |
|---|---|---|
| Stock received | 1200 / 1210 | 2000, 1000 or 3000 |
| Consumable used | 5100 | 1210 |
| Invoice | 1100 | 4000, 4100, 4200, 2100 |
| Invoice cost | 5000 | 1200 / 1210 |
| Payment | 1000 | 1100 |
| Expense | 5xxx / 6xxx / 1500 | 1000 or 2000 |
| Pay liability | 2000 / 2100 / 2500 | 1000 |
| Owner contribution / draw | 1000 / 3100 | 3000 / 1000 |

Corrections: there is no invoice void, refund or credit memo in 1.0.0. An invoice is final. Ask the accountant
to correct in their books.

**Alerts.** Dedupe keys: `reminder:{appointment}:{start}`, `ready:{job}`, `service:{vehicle}:{date}`,
`balance:{job}:{year}:{fortnight}` (first sent at 7 days past invoice). Queueing and sending both check consent.
Each row is claimed (`sending`) before network I/O: delivery is at most once. A crash mid-send leaves it in
`sending`, shown under `delivery_problems`; it is not retried automatically. Failed rows are not retried.

**Phone dialogue.**

```mermaid
stateDiagram-v2
  [*] --> intent
  intent --> name: book
  intent --> message: other, or status not found
  intent --> [*]: status found
  name --> vehicle
  vehicle --> reason
  reason --> day
  day --> slot
  slot --> day: other day
  slot --> consent: booked
  consent --> [*]
  message --> [*]
```

At every turn: emergency words record an urgent message and transfer; "person" or 0 records a message and
transfers; three silent turns record a callback message. Stale sessions are purged after 2 days by `run-jobs`.

## 5. Interfaces

**MCP.** JSON-RPC 2.0, newline-delimited over stdio: `initialize`, `ping`, `tools/list`, `tools/call`.
Arguments are checked for unknown, missing and wrong-typed fields; nested settings values are validated on save.
Business errors return `isError: true` with a readable message; unexpected errors return only the class name.
The tool list is in `blueprint.json`.

**HTTP.** `POST /voice`, `POST /voice/step`, `POST /sms`; form-encoded, 16 KiB limit, 15 s socket timeout,
`X-Twilio-Signature` required. Handler errors return a spoken apology.

**CLI.** `init`, `serve-phone`, `run-jobs [--send]`, `briefing`, `backup`, `import-parts`, `import-labor`.

**CSV.** Parts: `sku,name` required. Labor: `code,description,hours,source` required. Imports are all-or-nothing,
100,000 rows maximum.

## 6. Configuration
`config.json` in the data directory; keys and defaults are in `config.DEFAULTS`. Environment:
`AUTOSHOP_DATA_DIR`, `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `SMTP_PASSWORD`.

## 7. Testing
`tests/test_autoshop.py` covers capacity and hours, the full job cycle and ledger balance, authorization and
rollback, consumables and import, consent/quiet hours/opt-out, the phone booking dialogue, webhook signatures,
tool validation and backup.

**Not covered:** live Twilio, SMTP or carrier speech recognition; NHTSA calls (checked by hand only);
reschedule and owner transfer paths; concurrency under load; Windows and macOS.
