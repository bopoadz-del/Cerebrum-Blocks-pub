"""A block whose declared input is a JSON object refuses input of another type.

A caller knows only block.json. When it declares the ``input`` as an object
(type ``json``), a bare string, list or number is the wrong type: the block
answers with a refusal, never with a success built by guessing which field
the string was meant to be. Blocks whose declared input is text (type
``string``) or a file are not held to this; neither is a block that declares
that its main field may be given as the input text.
"""

import asyncio
import importlib.util
import json
from pathlib import Path

import pytest

from app.blocks import get_block
from app.core.universal_base import UniversalBlock, construct_block

_ROOT = Path(__file__).resolve().parents[2]

GOLDEN_BATCH = (
    "auth", "aviation_v2", "chat", "config", "context_broker", "education_v2",
    "event_bus", "failover", "finance_v2", "formula_executor_v2", "hotel_v2",
    "image", "knowledge", "legal_v2", "medical_ehr_connector", "medical_v2",
    "monitoring", "notification", "ocr", "orchestrator", "pdf", "pharma_v2",
    "queue", "retail_v2", "skills", "storage", "traffic_manager", "vector",
    "vector_search", "workflow",
)


def _manifest(block_id):
    return json.loads((_ROOT / "block_registry" / block_id / "block.json").read_text())


def _declared_input(manifest):
    return next(i for i in manifest["inputs"] if i["name"] == "input")


def _declares_text_form(manifest):
    return any("input text" in (i.get("description") or "").lower()
               for i in manifest["inputs"])


def _object_only(block_id):
    manifest = _manifest(block_id)
    return (_declared_input(manifest)["type"] in ("json", "object")
            and not _declares_text_form(manifest))


def _adapter(block_id):
    path = _ROOT / "block_registry" / block_id / "block.py"
    spec = importlib.util.spec_from_file_location(f"_store_adapter_{block_id}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


OBJECT_INPUT_BLOCKS = [b for b in GOLDEN_BATCH if _object_only(b)]


def test_the_object_input_blocks_include_the_ones_that_took_strings():
    assert {"vector", "storage"} <= set(OBJECT_INPUT_BLOCKS)


@pytest.mark.parametrize("block_id", OBJECT_INPUT_BLOCKS)
@pytest.mark.parametrize("payload", ["plain words, not an object", ["a", "list"]])
def test_object_input_block_refuses_a_bare_value_through_the_store_adapter(block_id, payload):
    with pytest.raises(RuntimeError):
        _adapter(block_id).run(input=payload)


@pytest.mark.parametrize("block_id", OBJECT_INPUT_BLOCKS)
def test_object_input_block_refuses_a_bare_string_in_the_envelope(block_id):
    block = construct_block(get_block(block_id))
    env = asyncio.run(block.execute("plain words, not an object", {}))
    assert env["status"] == "error", (block_id, env)


V2_DOMAIN = ("finance_v2", "hotel_v2", "retail_v2", "legal_v2", "medical_v2",
             "pharma_v2", "aviation_v2", "education_v2")


@pytest.mark.parametrize("block_id", V2_DOMAIN)
def test_domain_blocks_declare_the_document_text_they_accept(block_id):
    # A v2 domain block analyses a document's text; a bare string is its
    # declared input, so the manifest says so.
    declared = _declared_input(_manifest(block_id))
    assert declared["type"] == "string"
    out = _adapter(block_id).run(input="Report prepared 1 March 2026. Total revenue: $1,200.")
    assert isinstance(out, dict) and "entities" in out


@pytest.mark.parametrize("value,expected", [
    (None, {}),
    ({"a": 1}, {"a": 1}),
    ('{"a": 1}', {"a": 1}),
    (b'{"a": 1}', {"a": 1}),
])
def test_input_object_accepts_objects(value, expected):
    obj, problem = UniversalBlock.input_object(value)
    assert problem is None and obj == expected


@pytest.mark.parametrize("value", ["text", "[1, 2]", "42", [1, 2], (1,), 3, 2.5, b"\xff"])
def test_input_object_refuses_other_types(value):
    obj, problem = UniversalBlock.input_object(value, "pass an object")
    assert obj is None and problem.startswith("input must be an object")
    assert problem.endswith("pass an object")
