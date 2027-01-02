# Reviewed POS modifier combinations (owner review only)

This source change does not activate, approve or infer any actual mapping. It is disabled by default. POS identity is distinct from Inventory recipe keys.

To prepare an authorized mapping, the owner must review the exact Inventory SKU, its complete approved modifier-combination recipe route, and the original POS catalog item/group/option typed identities. Configure the private JSON in `INVENTORY_MODIFIER_MAPPING_JSON`, and pin its exact UTF-8 SHA-256 via `INVENTORY_MODIFIER_MAPPING_SHA256`. Only after independent review and cross-application verification should an owner consider `INVENTORY_MODIFIER_MAPPING_ENABLED=true`. Existing `INVENTORY_INTEGRATION_ENABLED` remains a separate switch. Never enter actual data in this document.

Fictional shape (not an approved route):
```json
{"revision":"fictional-review-v1","rows":[{"catalog_item_id":123,"external_product_id":"fictional-sku","pos_choices":[{"group_id":7,"option_id":"fictional-option"}],"inventory_modifier_keys":["fictional-recipe-key"],"state":"pending","review_reference":"fictional-review"}]}
```

Rows match the exact full selection, not a partial per-option match. Group and option IDs preserve integer/string distinction. Every selected option must have its original typed ID; labels and prices are never mapped. Duplicate combinations, malformed configuration, missing/incorrect pins, pending/revoked rows, unreviewed selections, and label-only evidence hold the entire Inventory event without affecting POS payment. Keys are sorted, unique, nonblank and contain no pipe.

Only explicit empty captured POS choices can be sent as an explicit empty vector while mapping is enabled; unknown historical evidence stays absent. Existing accepted events never re-resolve their mapping from current configuration. Original outbox captures the approved row, its revision/pin and the exact key vector; transport sends only the supported Inventory fields. Void and authorized waste returns use the original key vector, and a money-only refund does not return stock. Inventory independently validates the exact configured approved recipe route.

Do not re-create a sale merely to repair a held handoff. Review its original event and decide the correction through an approved reconciliation workflow. This source does not reopen historical held events, create mappings, authorize stock adjustments or change existing production flags.
