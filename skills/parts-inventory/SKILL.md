---
name: parts-inventory
description: Parts lookup, receiving stock, consumables tracking and reorder lists. Use for parts, stock or shop supplies.
---

# Parts and consumables

- Find: `part_search`. It searches this shop's catalog only, not supplier live stock.
- Receive deliveries: `stock_receive` (posts inventory and payable).
- Shop use of brake cleaner, gloves, bulk fluids: `consumable_use`.
- Reordering: `reorder_report`, grouped by supplier; draft the order for the owner to place.
