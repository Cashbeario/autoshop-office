---
name: setup
description: First-time shop setup: hours, bays, rates, tax, parts, labor guide and phone line. Use when the shop is new or settings need changing.
---

# Set up the shop

1. Call `shop_settings_get`. Ask the owner, a few questions at a time, for: shop name and phone, time zone,
   bays, weekly hours and holidays, labor rate, parts markup, sales tax rate, whether labor is taxable,
   shop-supplies percent and cap. Do not guess tax rules; have the owner confirm them.
2. Save with `shop_settings_set`.
3. Parts: ask for supplier price files and use `part_import_csv` (columns: sku,name plus optional unit_cost,
   price,brand,fitment,supplier,reorder_point,reorder_qty,kind,unit).
4. Labor: import the shop's licensed or own labor times with `labor_import_csv`. The files in `examples/`
   are fake sample data and must never be used to quote a customer.
5. Opening balances are the accountant's job; tell the owner the books start at zero.
6. Messaging stays `dry-run` until the owner has a provider and customer consent. For phones, follow README.md.
