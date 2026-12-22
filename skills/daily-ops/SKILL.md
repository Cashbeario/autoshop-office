---
name: daily-ops
description: Morning open and evening close routine for the shop. Use for 'run the office', daily briefing or end of day.
---

# Daily operations

Morning: `shop_briefing`. Report urgent messages, today's schedule, cars ready, stock to reorder and money owed.

Evening: `alert_generate`, then `alert_pending`. Show the queued messages to the owner and call `alert_send`
only after they approve. Finish with unpaid invoices from `job_board`.
