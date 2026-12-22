# Architecture Design Document — AutoShop Office 1.0.0

## 1. Purpose
Give a small independent repair shop (roughly 1–10 bays, one location) a single system for front-desk and
back-office work, operated in plain language through Claude Code, with phone answering and alerts that keep
running when no Claude session is open.

## 2. Scope
**In:** call and text intake, scheduling, customer and vehicle records, parts catalog, consumables, labor guide,
estimates, authorization, invoicing, payments, double-entry books, alerts, briefing, backup.
**Out:** card processing, payroll, tax filing, bank reconciliation, depreciation, licensed labor/parts data,
supplier ordering, multi-location, web UI, call recording, free-form voice conversation.

## 3. Quality goals, in priority order
1. **Financial integrity** — no float money, balanced entries, atomic invoicing.
2. **No unauthorized side effects** — customers are not contacted and money is not moved without rules and review.
3. **Privacy** — local storage, minimum disclosure over the phone, no card data.
4. **Low cost to run** — no third-party packages; paid carrier only if real calls/texts are wanted.
5. **Maintainability** — small single-purpose modules, one tool registry.

## 4. Context

```mermaid
flowchart LR
  Owner([Shop staff]) --> CC[Claude Code]
  CC -- MCP stdio --> MCP[MCP server]
  Caller([Customer]) -- call / SMS --> Carrier[Twilio-compatible carrier]
  Carrier -- signed HTTPS --> Proxy[TLS proxy or tunnel] --> Phone[Phone webhook server]
  Cron[cron] --> CLI[CLI jobs]
  MCP --> Core[Domain modules]
  Phone --> Core
  CLI --> Core
  Core --> DB[(SQLite, WAL)]
  Core -- optional --> Carrier
  Core -- optional --> SMTP[SMTP server]
  Core -- read only --> NHTSA[NHTSA vPIC and recalls]
```

## 5. Containers

| Container | Lifetime | Responsibility |
|---|---|---|
| Plugin (skills, agent, hook) | Claude session | Procedures, review agent, confirmation prompts |
| MCP server | Claude session | Exposes domain operations as typed tools |
| Phone server | Long-running service | Voice and SMS webhooks |
| CLI | Per invocation | Alerts, delivery, backup, imports, init |
| SQLite database | Persistent | Single source of truth |

All three processes link the same domain code, so a rule is enforced once regardless of entry point.

## 6. Decisions

| # | Decision | Why | Consequence |
|---|---|---|---|
| D1 | Python standard library only | Nothing to buy, install or patch | Hand-written MCP and HTTP handling |
| D2 | SQLite in WAL mode | Zero administration, transactional, one-file backup | One machine; not for multi-location |
| D3 | Integer cents and thousandths | Exact money | Tool results are in cents; skills format them |
| D4 | Deterministic phone state machine, no LLM | Free, predictable, cannot quote or promise, no prompt injection on the line | Limited understanding; falls back to a person |
| D5 | Outbox for all messages | Review, consent re-check, de-duplication, audit | Delivery needs cron or an explicit send |
| D6 | Messaging defaults to dry-run | Safe first install | Owner must opt in |
| D7 | Capacity = bays, computed as peak concurrency | Back-to-back jobs are not false conflicts | Does not model lifts or skills |
| D8 | Catalog and labor guide are imported | Accurate data is licensed; inventing it is unsafe | Owner must load data before estimating |
| D9 | PreToolUse hook asks before sending, invoicing, payments, settings, imports | A person approves consequential actions | Extra clicks; the hook is a guard, not access control |

## 7. Security and trust boundaries

| Threat | Control | Residual risk |
|---|---|---|
| Forged webhooks | HMAC-SHA1 signature over public URL and parameters; server refuses to start without token and HTTPS URL | Replay of a captured valid request |
| Caller ID spoofing | Only coarse job status spoken; existing records never renamed by a call | Spoofed caller learns whether a car is ready, or books under another number |
| Booking spam | 3 open phone bookings per number; carrier and proxy rate limits | Many spoofed numbers can still fill the calendar |
| Prompt injection via texts or names | Skills and agent treat them as data; hook confirms consequential tools | Model behavior is not a guarantee |
| SQL injection | Parameterized values; identifiers come only from code | — |
| XML injection in TwiML | All spoken text escaped | — |
| Secret leakage | Secrets only in environment variables; request logging disabled | Host compromise |
| Data theft | Directory 0700, files 0600 | No encryption at rest; rely on disk encryption |
| Over-billing | Invoice blocked if total exceeds recorded authorization | Swapping lines at the same or lower total is not re-checked |

The hook and the recorded authorization are process controls. There are no user accounts or roles: anyone with
access to the computer account has full access.

## 8. Availability and operations
The phone server should run under a service manager (systemd, launchd) with restart. If it is down, configure
the carrier's fallback URL to forward calls to a person. Back up daily and copy off-site. Restore by stopping
all processes and replacing `shop.db` with a backup (remove stale `shop.db-wal` and `shop.db-shm`).

## 9. Evolution
Likely next steps: supplier catalog API adapters, technician time clock, bank CSV reconciliation, a day-view
web page, per-user roles. Schema changes are appended to `db.MIGRATIONS`.
