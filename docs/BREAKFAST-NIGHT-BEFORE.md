# Breakfast preparation (review candidate)
Default disabled. This change requires the paired Accounting plan service, additive database revisions, verified catalogue, and explicitly owner-approved beverage station before activation:
- `POS_BREAKFAST_PRESELECTION_ENABLED=true` and `POS_BREAKFAST_DRINK_STATION=cafe` or `bar` in protected backend/worker configuration only. Do not infer a station.
- The current dedicated Accounting service credential and loopback connection are unchanged.
- Planned guest choices are read-only preparation data. They do not create POS orders or payment/stock events. Actual breakfast order still requires confirmed same-day booking and guest reservation.
- Brewed coffee or Sikwate is one included preparation-only drink per guest, not a retail catalog item, no invented price/cost/SKU, recipe, or inventory mapping. Additional commercial beverages remain regular paid add-ons.
- Kitchen sees meal counts and notes; beverage role sees drinks; owner/manager can see both. Planned screen is separate from actual drink tickets. Actual tickets appear only when the verified breakfast order is created. Void is blocked after drink preparation starts, and unstarted drink tasks are cancelled with an authorized void. A refund does not release breakfast entitlement or undo physical consumption.
- Existing normal POS, tender, room-charge, financial and inventory contracts are unchanged. No automatic deductions are enabled. Existing reservations with no drink evidence replay unchanged while new orders in enabled mode require one choice.
- Do not activate against real orders for testing. Use synthetic role/HTTP fixtures and protected code-only release + verified owner station activation.
