"""Regression checks for the insurance kit's manifest."""

from __future__ import annotations

import json
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]
KIT_DIR = PROJECT_ROOT / "block_store" / "kits" / "insurance"
MANIFEST_PATH = KIT_DIR / "manifest.json"
BUNDLE_DIR = KIT_DIR / "bundle"

REQUIRED_BLOCKS = {
    "pdf",
    "ocr",
    "chat",
    "image",
    "formula_executor_v2",
    "agency_hierarchy",
    "producer_record",
    "agency_commission_engine",
    "distribution_analytics",
}

# Platform support blocks belong to the host runtime, not this kit's virgin-boot specs.
UNSUPPORTED_PLATFORM_BLOCKS = {
    "workflow",
    "database",
    "audit",
    "notification",
    "recommendation_template",
    "validation_pipeline",
    "webhook",
    "storage",
    "dashboard",
}

REQUIRED_PLAYBOOKS = {
    "app/playbooks/compensation.json",
    "app/playbooks/analytics.json",
}


def _manifest() -> dict:
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


def test_insurance_manifest_is_the_available_suite():
    manifest = _manifest()

    assert manifest["id"] == "insurance"
    assert manifest["version"] == "3.0.0"
    assert manifest["name"] == "Insurance Distribution & Agency Suite"
    assert manifest["status"] == "available"
    assert manifest["source"]["publish_script"] == "scripts/publish_insurance_kit.py"


def test_insurance_manifest_has_the_blocks_that_hold_facts():
    manifest = _manifest()
    advertised = set(manifest["blocks"])

    assert REQUIRED_BLOCKS.issubset(advertised)
    assert advertised.isdisjoint(UNSUPPORTED_PLATFORM_BLOCKS)
    assert "container" not in manifest


def test_insurance_manifest_playbooks_exist_with_triads():
    manifest = _manifest()
    manifest_playbooks = set(manifest.get("playbooks", []))

    assert REQUIRED_PLAYBOOKS.issubset(manifest_playbooks)
    for rel_path in REQUIRED_PLAYBOOKS:
        playbook_path = BUNDLE_DIR / rel_path
        assert playbook_path.exists()
        playbook = json.loads(playbook_path.read_text(encoding="utf-8"))
        assert {"sop", "escalation", "memory_policy"}.issubset(playbook)


def test_the_kit_stands_on_its_blocks_without_a_container():
    """The container only passed calls on; the blocks are reached by name."""
    from app.blocks import get_block
    from app.core.domain_kit_loader import kit_spec_map

    manifest = _manifest()
    assert "container" not in manifest
    assert not [a["src"] for a in manifest["artifacts"] if a["src"].startswith("app/containers/")]
    assert get_block("insurance") is None
    loaded = {name for name, _module, _cls in kit_spec_map()["insurance"]}
    assert "insurance" not in loaded and "producer_record" in loaded
