# Action Contract Runtime

Generic, domain-neutral runtime for registering, discovering, and executing
*actions* (deliverable/analysis operations) exposed by domain kits.

Status (checked on 1 January 2027): a library, not a block; it has no entry in
`block_registry/`. `app/core/trust_scope.py` uses its list of reserved context
keys, and `tests/test_action_contract.py` tests the rest. No kit in this
repository exposes actions, so nothing here is discovered at run time.

## Modules

- `models` — Pydantic v2 models for `ActionContext`, `ActionSpec`, `ActionOutcome`,
  `ActionResult`, `ActionStatus`, etc.
- `runtime` — `execute_action()`, the single entry point that enforces trust scope,
  validates inputs/outputs, runs async handlers, and returns `ActionResult`.
- `registry` — `ActionRegistry` for discovery and exact-id resolution of `ActionSpec`
  objects from domain packages.
- `schema_validation` — minimal JSON-Schema validator for action input/output
  declarations.
- `audit` — minimal structured audit-record helper.
- `config` — env-driven, product-neutral kernel configuration.

## Usage

The names in this example (`app.blocks.domains`, `analytics.summarize`) are
illustrations. That package is not in this repository; with it missing,
`discover()` registers nothing and `resolve()` finds no action.

```python
from app.blocks.core.action_contract import ActionRegistry, execute_action, ActionContext

registry = ActionRegistry()
registry.discover(package="app.blocks.domains")

spec = registry.resolve("analytics.summarize")
context = ActionContext(
    user_id="u-1",
    tenant_id="t-1",
    organisation_id="org-1",
    project_id="p-1",
    permissions=["read"],
    allowed_domains=["analytics"],
)
result = await execute_action(spec, context, {"query": "..."})
```

## Design principles

- **Trust scope is never sourced from model/caller arguments.** Reserved context
  keys (`tenant_id`, `permissions`, `domain`, etc.) are stripped from action args.
- **Exact-id resolution.** The registry never silently falls back to another action.
- **Deterministic serialization.** Audit records and API responses are byte-stable
  for a given logical value.
- **Product-neutral.** No brand, trade, or vertical-specific labels.
