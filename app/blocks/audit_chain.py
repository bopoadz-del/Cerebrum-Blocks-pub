"""Audit chain for the Store: evidence of what an action was given and gave back, as hashes, and a log beside it.

The code and the chain are the audit block's (block_registry/audit/audit_trail_core): one chain for each customer, in
the same database. The entries of both blocks stand on it and either block's verify_chain walks all of them.
"""

from __future__ import annotations

from app.blocks.audit import TrailBlock
from block_registry.audit.audit_trail_core import EVIDENCE_ACTIONS
from block_registry.audit.audit_trail_core import hash_of as _hash_blob  # noqa: F401 - what a payload's hash must be


class AuditChainBlock(TrailBlock):
    name = "audit_chain"
    version = "2.0.0"
    description = (
        "Tamper-evident evidence chain: every record links to its predecessor, and verify_chain walks the whole "
        "chain and names each violation. Saved in a database, one chain for each customer."
    )
    layer = 1
    tags = ["security", "audit", "evidence", "enterprise"]
    requires = ["audit"]
    actions = EVIDENCE_ACTIONS
