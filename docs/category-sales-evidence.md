# POS category evidence review

Blueprint 1.7, 2.6 and 3.5. Read only. There is no public endpoint, posting or parent feed.

`read_pos_day` accepts a fresh isolated POS session and a business date. The default is off. Review would require `POS_CATEGORY_EVIDENCE_ENABLED`, an exact `POS_CATEGORY_MAP_JSON` and its separately reviewed UTF-8 SHA-256 pin `POS_CATEGORY_MAP_SHA256`. No mappings are supplied. The mapping schema requires a revision, inclusive first and last dates, and one exact item binding per catalog ID. Bind the original SKU, menu ID, station and item snapshot, including explicit nulls, to chiller, ice_cream or other. Review any historical mapping change before using a different revision.

The result covers POS orders by original sale day, including refunds recorded later. It cannot measure cash movement on the refund day. Each paid order needs complete payment and item totals. A linked refund needs approval, matching payments, line quantities and amounts. Any unresolved paid order, room charge, unsupported adjustment, missing mapping or unallocated refund holds both figures. Inspect the returned internal order IDs in POS Orders. Empty categories have no reported amount. The reader caps each day at 1,000 orders.

Only provisional POS net amounts can be returned. Verification requires immutable category allocations tied to the canonical Accounting settlement and refund events, including cash movements. Order-finalized sync is reference evidence. Its sync status cannot prove financial posting. Require an exclusive source decision for manual Ice Cream versus POS and an exact duplicate check before combining records. Never allocate split tender by ratio or infer a category from display text. Do not publish these results to parents. Recheck performance, source completeness and permissions before any integration.

## Owner receipt check

The optional **Sync Queue → Check today’s receipts** action requires both the existing evidence switch and `POS_CATEGORY_OWNER_CHECK_ENABLED=true`. Leave both off until review. Only an active owner with sync.view and completed password setup may read the check. It runs on demand in an isolated session for the current Manila business date. The result clears after one minute or when leaving the tab. The timestamp measures the local POS read only.

Counts describe single-category, single-tender POS orders. An order with a refund remains one receipt and is also flagged in the refund subset. Cash needs matching drawer movement evidence for sale and refund, including source order, session, register, direction, amount, account and reference. GCash needs a tender reference and destination. A refund must match the original method and account. Duplicate normalized references within the sale day, ambiguous or mixed orders, missing evidence and unmatched movements hold counts for both categories. No matches means unknown revenue. Mapping expiry or a read limit makes the check unavailable.

**Parent reporting remains held.** This check does not validate the destination against Accounting or cover other sale dates. Chiller is POS-owned. Check any POS Ice Cream evidence against the owner’s approved non-integrated Ice Cream taxonomy and effective dates before any manual reporting. Ice Cream is a classification, never another physical till.

Before publishing, bind each approved SKU and category to its source period. Reconcile cash_movement.created and payment.collected / payment.refunded to distinct posted Accounting records, including the exact wallet, reversals, late refunds and explicit line allocations for split receipts. Require fresh full-day coverage on both sides and exclude any overlap with manual entries. Neither a sync acknowledgement nor these counts prove settlement.
