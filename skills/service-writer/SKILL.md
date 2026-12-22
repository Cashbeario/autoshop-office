---
name: service-writer
description: Build estimates for labor and parts, record approval, and invoice. Use for estimates, quotes, work orders and invoices.
---

# Estimates to invoices

1. Identify customer and vehicle (`vin_decode`, `recall_lookup` when a VIN or model is known).
2. `job_create`, then `labor_search` and `job_add_line` using the shop's labor codes. If no code exists,
   ask the technician for hours. Never invent labor times, part numbers, fitment or prices.
3. Parts: `part_search` with the vehicle as `fitment`. Confirm fitment with the supplier when unsure.
4. Show `job_print` to the user. `job_status` approved needs who authorized it and how.
5. in_progress, ready, then `job_invoice`, then `job_payment` when money is received.
6. If extra work pushes the total above the approval, get a new approval first.

Money in tool results is integer cents; show dollars.
