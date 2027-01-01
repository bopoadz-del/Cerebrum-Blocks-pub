# Store Inventory — verified enumeration

**Verified on 2026-09-23** by a programmatic scan of the Cerebrum-Blocks
checkout (`block_registry/`, `block_store/`, `block_store/kits/`),
`scripts/census_registry.py`, a manifest sweep, and an author
sweep. Every claim below is from the files themselves, not from memory.

## Trust summary

- **Registry blocks advertised** (census). Manifest sweep:
  `block.json` manifests (2026-09-23). Each `block.json` carries a
  `signature` field, but block signing is parked until the publisher registry
  ships: `data/publishers.json` is not in this tree, so no signature here can
  be verified and no block counts as signed (see README, Security). Author sweep: each block
  declares `Cerebrum Team` or no author.
- **Zero stub-like blocks in the Store registry.** The echo-stub pattern
  (`run()` returning `{"status": "ok", "result": <input>}` unconditionally)
  appears nowhere in `block_registry/` (pattern sweep ships in CI). The
  universal_kernel security wave (audit_evidence, provenance_verification)
  contains real SHA-256 chain verification with tamper tests.
- **The five estate blocks are real and registered in the Store**
  (`estate_registry`, `estate_maintenance`, `evidence_verifier`,
  `readiness_engine`, `portfolio_rollup`). The always-ok stubs they
  replaced are gone — Store `main` `9b8d781f`. There is no factory vendor
  mirror of store blocks; the factory consumes this inventory like any
  other client.

### The harness as a pack

`block_store/packs/kernel_harness_server`: the harness as its own server, for a company that runs the assistant by itself.
The harness builds it of itself; `scripts/copy_from_harness.py` copies the block and builds the pack from one commit,
and `tests/packs/test_kernel_harness_server_pack.py` holds the pack to the block's version and files. Its image runs the
pack's release gate while it is built, and the shelf check builds it whenever the pack changes.
`scripts/pack_level_from_ci.py` writes the pack's level from such a run: `pilot` when a run built the image of the pack
as it stands, with the run's id, and `prototype` when none did.

### Teaching packs — 23

`block_store/packs/teaching_<field>`: what an assistant for a field has to know, as teaching.
The `kernel_harness` block loads a pack; the model reads the methods and reasons with them,
and code only checks the figures. A pack holds which source governs, what must travel with a
figure, what ends it, what is never derived, and which decisions belong to a named person,
with worked cases on made-up numbers. It holds no site's figures and no list of questions.

They replace the declarative reasoning kits of 2026-09-24 (`<field>_kit`, their rules in YAML
and the shared engine), which were taken out on 2026-12-24 so that no field stands twice, once

On the same day blocks that judged by keywords, points and bands went the same way: the readers of
fourteen kinds of papers (`<field>_v2`), `channel_router`, `attrition_scorer`, `incentive_targeting`,
`hkia_gn16_rules` and `evidence_classifier`. Their method is in the four packs marked with a star;
code there works out sums and nothing else. `answer_quality_scorer`, `rule_intent_router` and
`discovery` were taken out without a pack: judging an answer, a message or a choice of blocks is
the model's own work, and `kernel_harness` checks what can be checked. `smart_orchestrator` and
`skills`, which guessed actions and deliverables by keywords, went after them with the `construction` container,
`boq_processor` and `document_engine`; `vector`, `video_anomaly_trigger` and `medical_ehr_connector` too. Documents are
read by `pdf` (PDF, Word and Excel), and what they mean is read by the model.

A field with no pack here gets its own, written in the shape of `teaching_pattern`; the pattern itself is not loaded.

Whether a pack was tested and graded is its own `certificate.json`'s to say.

| Pack | Field | Methods | Formulas |
|---|---|---|---|
| `teaching_aesthetic` | cosmetic and aesthetic clinics | 9 | 8 |
| `teaching_airport_construction` | airport construction | 7 | 6 |
| `teaching_architecture` | architecture practice | 8 | 6 |
| `teaching_aviation_ops` | airline and airport operations | 8 | 6 |
| `teaching_datacentre` | data centres | 8 | 6 |
| `teaching_business_documents` * | reading contracts, policies, accounts, leases, reports | 13 | 12 |
| `teaching_dental` | dental clinics | 9 | 9 |
| `teaching_evidence_against_a_rule` * | holding evidence against a written rule | 4 | 4 |
| `teaching_fire_protection` | fire protection | 7 | 6 |
| `teaching_fitout` | interior fit-out | 8 | 6 |
| `teaching_fm` | facilities management | 8 | 6 |
| `teaching_heritage` | historic buildings | 7 | 6 |
| `teaching_money_month` * | closing one month of money | 5 | 6 |
| `teaching_offshore_marine` | offshore marine works | 8 | 6 |
| `teaching_og_construction` | oil and gas construction | 7 | 6 |
| `teaching_og_operations` | oil and gas operations | 8 | 6 |
| `teaching_pattern` | no field: the shape to write a new field's teaching in | 4 | 4 |
| `teaching_ports_marine` | ports and marine terminals | 6 | 6 |
| `teaching_pump_station` | pumping stations | 8 | 6 |
| `teaching_rail` | railway and metro construction | 8 | 6 |
| `teaching_selling_through_agents` * | selling through agents, brokers and partners | 6 | 6 |
| `teaching_stadium_venue` | stadiums and venues | 8 | 6 |
| `teaching_water_treatment` | water treatment | 8 | 6 |

## Vertical readiness

### Ready — build and test these six

| Vertical | Kit | Domain blocks (beyond the generic core) |
|---|---|---|
| insurance | insurance | agency_hierarchy, producer_record, agency_commission_engine, distribution_analytics |
| construction | construction | construction_v2, spec_analyzer, sympy_reasoning, drawing_qto, primavera_parser, jetson_gateway, bim_extractor, bim, learning_engine, recommendation_template, project_reasoner |
| finance | none | money_records, money_compare, budget_control, code_tree_check |
| real estate | real_estate | estate_registry, estate_maintenance, evidence_verifier, readiness_engine, portfolio_rollup (real since `main` `9b8d781f`) |
| mep coordination | mep_coordination | geometry_engine, clearance_rules, clash_triage, clash_resolver, bcf_export, version_diff, model_clone (registered 2026-09-19; signing parked) |
| marketplaces | marketplace_ops (domain pack) | transaction_state_machine, payment_escrow, task_listing, offer_bidding, review_reputation, task_messaging, dispatch_matching, geolocation_tracking, pricing_surge, dispute_resolution, cover_check, loyalty_referrals, vendor_catalog (certified; signing parked; pack domain-approved 2026-09-23) |

Hotels, retail and legal have no kit any more: theirs held nothing but a
reader that matched words. An assistant for them is built from the general
blocks and the teaching packs.

mep_coordination carries a measured acceptance run in the kit
(schependomlaan IFC 49.3MB: 1,437 elements, 14 hard clashes, 399
clearance violations, 287 false positives eliminated, original file
byte-identical after).

The generic core shared by domain kits: `pdf, ocr, chat, image,
formula_executor, formula_executor_v2`. A capability that resolves only to
these (or to cross-cutting plumbing) is flagged as a domain gap at plan
time (2b).

### Excluded — no testing (declared)

medical, veterinary, pharma. The Store holds no kit, no reader and no
connector for them.

### Unverified — kit exists, not on the ready list

automotive (a list of official sources, schemas and a prompt; nothing
harvested). Depth is not guaranteed until it is declared ready.

## Full kit list (8)

_template (empty) · automotive · construction · insurance · mep_coordination (geometry_engine,
clearance_rules, clash_triage, clash_resolver, bcf_export, version_diff,
model_clone) · private_estate_operations · real_estate · universal_kernel (identity, authorization_policy, scope_guard,
rate_limit_guard, audit_evidence, provenance_verification,
secure_ingestion, document_parsing, durable_jobs, embedding_provider,
vector_store, hybrid_retrieval, llm_provider, grounded_answer, xlsx_export,
pdf_export, json_audit_export, health, monitoring, structured_outcomes,
billing_entitlement, notification_mailer, approval_action, block_runner)

6 domain kits + `universal_kernel` + `_template`. The previously listed
`universal_business` kit does not exist in `block_store/kits/` and is
removed from this inventory.

## Registry blocks (174) — categories

- **Registered `*_v2` blocks (4)**: construction_v2, formula_executor_v2, ocr_v2, pdf_v2.
- **Unregistered modules (2, by design)**: the library helpers
  `ifc_loader` and `_knowledge` — helpers, not blocks; the registry
  counts blocks.
- **Generic core**: pdf, ocr, chat, image, formula_executor(_v2).
- **Cross-cutting plumbing**: database, storage, queue, workflow,
  notification, team, validation, audit, dashboard, analytics, event_bus,
  file_hasher, capture, knowledge, memory, search, web,
  email, auth, rate_limiter, cache_manager, monitoring, secrets,
  review, sandbox, orchestrator.
- **Governance & security** (universal_kernel): identity,
  authorization_policy, scope_guard, rate_limit_guard, audit_evidence
  (SHA-256 chain — REAL), provenance_verification (digest/root-hash — REAL).
- **Capture/parsing**: drawing_qto, bim_extractor,
  primavera_parser, spec_analyzer, ocr(_v2), pdf(_v2), image,
  video_metadata_ingest.
- **Estate (real)**: estate_registry, estate_maintenance,
  evidence_verifier, readiness_engine, portfolio_rollup.
- **Wave-2 clones (from The_Fork / Steward / FinanceOps / <private-repo>
  donors)**: vdc_clash_detection, vdc_bcf_export, estate_bearer_auth,
  user_auth, multi_tenant_rbac, procore_cde_client.
- **Specialist**: jetson_gateway, sympy_reasoning, learning_engine,
  producer_record, recommendation_template, project_reasoner, distribution_analytics,
  agency_commission_engine, mep_coordination clash stack.
- **Money**: money_records (rows of money kept and traced to their source),
  money_compare (two sets compared, differences open until a person closes them),
  budget_control, code_tree_check; cover_check for insurance, licences and permits.

## Known defects (tracked, not hidden)

1. `block_store/admin_block.py::_preflight` — the database check reports
   `not_configured` when no database block is bound (honest), but reports
   `ok` without an actual probe when one is injected (PARTIAL — Store
   side, one-line fix queued).

## Consumers of this file

- The factory inventory declaration (`app.factory.inventory`) — ready
  verticals and kit domain sets are mirrored there and enforced at draft
  and plan time.
- Build/test planning: only the ready verticals are tested until
  more kits are declared ready.
