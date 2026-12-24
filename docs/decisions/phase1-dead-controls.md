# Phase 1 — Dead-control dispositions (Cerebrum-Blocks)

Rule applied: a control that exists but is not on the live path is either
WIRED into the live path or DELETED along with every claim about it.
There is no third state.

| Control | Location | Decision | Live path now |
| --- | --- | --- | --- |
| `validate_shelf` (the three shelves) | `block_store/shelves` | **DELETED** | Wired in Phase 1. The shelves held the edition of the `construction` container alone, and went with it and their loaders on 24 Dec 2026. |
| `validate_transition` | `app/blocks/_knowledge.py` | **WIRED** | Exposed as the `validate_transition` action on the `construction_advisor` block, reachable via `/v1/execute`. The three procurement workflow entries in the construction KB are now callable. Tests: `tests/blocks/test_construction_advisor_transitions.py`. |
| `verify_kit` | `block_store/kits/universal_kernel/wave1/provenance_verification` | **WIRED** | `install_kit` (the store's live install path, `POST /containers/{kit_id}/install`) verifies `provenance.json` when present and refuses tampered kits; a kit without a provenance manifest installs with `provenance: "absent — unverified"` in the response — nothing is silently assumed verified. Populating manifests for all kits is Phase 5 (block signing). Tests: `tests/core/test_container_kit_provenance.py`. |
| `verify_token` | `block_store/kits/universal_kernel/wave1/identity` | **INVENTORY — not a platform control** | The Wave-1 brief defines these kits as "versioned libraries consumed via the Store, not deployed services"; no platform doc claims identity guards platform traffic (checked README, API.md, REPO_STATUS.md, PARKED_BLOCKERS.md), so there is no false claim to delete. The platform's own live auth is the API-key manager. The kit stays as store inventory exercised by its certification test (`tests/universal_kernel/test_trust_chain.py`). If the owner rules this a third state, the alternative is deleting the identity kit from the store — a product decision not taken unilaterally here. |
| schema_registry validators | `app/core/schema_registry.py` | **DELETED** | The four exported convenience validators (`validate_text_content`, `validate_image_content`, `validate_pdf_content`, `validate_chat_message`) had no callers outside tests and were removed. The registry's *type schemas* stay: they are the block `input_schema`/`output_schema` dicts enforced live (and now fail-closed) by `TypedBlock.execute`. |

<private-repo> dispositions (`assert_host_allowed`, `validate_dna_document`,
`assert_not_executable`, `validate_index`) are recorded in the same file name
in that repository.
