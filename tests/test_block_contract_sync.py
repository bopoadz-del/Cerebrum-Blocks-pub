"""The Store manifest of every published block says exactly what its code does.

``scripts/sync_block_contract.py`` derives each ``block_registry/<id>/block.json``
contract (version, layer, inputs with required flags, outputs, permissions,
credential reads, ui widgets) from the block's code. These tests fail the
moment a manifest drifts from that derivation -- a hand edit, a code change
without re-running the generator, or a reverted manifest -- and check the
facts the derivation rests on: the runtime envelope's ``metadata.version``
is the manifest version, required schema fields are declared required, and
the static scan sees network, file and secret-env access.
"""

from __future__ import annotations

import asyncio
import copy
import importlib.util
import json
import logging
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _generator():
    spec = importlib.util.spec_from_file_location(
        "sync_block_contract", ROOT / "scripts" / "sync_block_contract.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


GEN = _generator()
BLOCKS = list(GEN.STORE_BLOCKS)


def _manifest(block_id: str) -> dict:
    return json.loads(GEN.manifest_path(block_id).read_text(encoding="utf-8"))


@pytest.mark.parametrize("block_id", BLOCKS)
def test_manifest_matches_what_the_code_derives(block_id):
    current = _manifest(block_id)
    derived = GEN.derive(block_id, current)
    assert GEN.dump(derived) == GEN.dump(current), (
        f"block_registry/{block_id}/block.json drifted from its code; run "
        f"scripts/sync_block_contract.py --write {block_id}"
    )


def test_check_mode_reports_no_drift(capsys):
    assert GEN.main(["--check"]) == 0, capsys.readouterr().out


@pytest.mark.parametrize("block_id", BLOCKS)
def test_manifest_version_is_the_code_and_envelope_version(block_id):
    manifest = _manifest(block_id)
    cls = GEN._load_class(block_id)
    assert manifest["version"] == str(cls.version)
    logging.disable(logging.WARNING)
    try:
        block = cls()
        # A caller param named "version" must not overwrite the block's own.
        envelope = asyncio.run(block.execute({}, {"version": "caller-supplied"}))
    finally:
        logging.disable(logging.NOTSET)
    assert envelope["metadata"]["version"] == manifest["version"]


@pytest.mark.parametrize("block_id", BLOCKS)
def test_required_schema_fields_are_declared_required(block_id):
    cls = GEN._load_class(block_id)
    manifest = _manifest(block_id)
    inputs = {i["name"]: i for i in manifest["inputs"]}
    outputs = {o["name"]: o for o in manifest["outputs"]}
    for name, required, _ in GEN.schema_fields(getattr(cls, "input_schema", None)):
        if not required and name not in inputs:
            continue  # an optional schema field the code never reads
        assert name in inputs, f"{block_id}: input {name} undeclared"
        assert inputs[name]["required"] is required, f"{block_id}: input {name}"
    for name, required, _ in GEN.schema_fields(getattr(cls, "output_schema", None)):
        assert name in outputs, f"{block_id}: output {name} undeclared"
        assert outputs[name]["required"] is required, f"{block_id}: output {name}"
    if not GEN.schema_fields(getattr(cls, "output_schema", None)):
        assert outputs, f"{block_id}: no outputs declared"


@pytest.mark.parametrize("block_id", BLOCKS)
def test_every_input_has_one_ui_widget(block_id):
    manifest = _manifest(block_id)
    assert [w["name"] for w in manifest["ui_schema"]] == [i["name"] for i in manifest["inputs"]]


# -- a reverted or hand-edited manifest goes red --------------------------


@pytest.mark.parametrize("block_id", BLOCKS)
def test_tampered_manifest_is_detected(block_id):
    current = _manifest(block_id)
    tampered = [
        {**current, "version": "0.0.0-stale"},
        {**current, "permissions": {**current["permissions"],
                                    "network": not current["permissions"]["network"]}},
        {**current, "outputs": current["outputs"] + [
            {"name": "never_produced_xyz", "type": "json", "required": False,
             "description": "phantom"}]},
        {**current, "inputs": current["inputs"] + [
            {"name": "never_read_xyz", "type": "string", "required": False,
             "description": "decorative"}]},
    ]
    required_inputs = [i for i in current["inputs"] if i.get("required")]
    typed = getattr(GEN._load_class(block_id), "input_schema", None) is not None
    if required_inputs and typed:
        # The schema is the code source of a required flag; an untyped
        # block's flag is checked behaviourally below.
        flipped = copy.deepcopy(current)
        for entry in flipped["inputs"]:
            if entry["name"] == required_inputs[0]["name"]:
                entry["required"] = False
        tampered.append(flipped)
    for bad in tampered:
        assert GEN.dump(GEN.derive(block_id, bad)) != GEN.dump(bad)
        assert GEN.dump(GEN.derive(block_id, bad)) == GEN.dump(current)


@pytest.mark.parametrize("block_id", BLOCKS)
def test_untyped_required_inputs_are_enforced_by_the_code(block_id):
    """A block without an input schema that declares a required input
    refuses a call that leaves every input out."""
    cls = GEN._load_class(block_id)
    if getattr(cls, "input_schema", None) is not None:
        pytest.skip("required flags come from the input schema")
    required = [i["name"] for i in _manifest(block_id)["inputs"] if i.get("required")]
    if not required:
        pytest.skip("no required input declared")
    logging.disable(logging.WARNING)
    try:
        envelope = asyncio.run(cls().execute({}, {}))
    finally:
        logging.disable(logging.NOTSET)
    assert envelope["status"] == "error", envelope


# -- the static scan is structural, not a list of block names --------------


def test_scan_sees_network_files_and_secret_env():
    facts = GEN.scan_module(
        "import httpx\n"
        "import os\n"
        "def f(p):\n"
        "    t = os.getenv('ACME_API_KEY')\n"
        "    host = os.getenv('ACME_HOST')\n"
        "    return open(p).read()\n"
    )
    assert facts["network"] is True
    assert facts["filesystem"] is True
    assert {"ACME_API_KEY", "ACME_HOST"} <= facts["env"]
    assert GEN.SECRET_ENV.search("ACME_API_KEY")
    assert not GEN.SECRET_ENV.search("ACME_HOST")


def test_scan_of_pure_code_claims_nothing():
    facts = GEN.scan_module("def f(x):\n    return {'y': x.get('z')}\n")
    assert facts["network"] is False
    assert facts["filesystem"] is False
    assert facts["env"] == set()
    assert "z" in facts["data_keys"] and "y" in facts["produced"]


def _is_dict_key(tree, const) -> bool:
    import ast

    return any(isinstance(n, ast.Dict) and any(k is const for k in n.keys)
               for n in ast.walk(tree))


def test_generator_names_no_block_specific_values():
    """Only the list of Store blocks names blocks; nothing else keys off one.

    ``config`` is also a receiver name (``config.get``) in the scan
    vocabulary and ``image`` a manifest field (``execution.image``), so
    string constants are compared outside that vocabulary and dict keys.
    """
    import ast

    tree = ast.parse((ROOT / "scripts" / "sync_block_contract.py").read_text(encoding="utf-8"))
    vocabulary = set(GEN._CONFIG_RECEIVERS)
    field_names = {k.value for n in ast.walk(tree) if isinstance(n, ast.Dict)
                   for k in n.keys if isinstance(k, ast.Constant)}
    hits = []
    for node in tree.body:
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", "") == "STORE_BLOCKS":
            continue
        for sub in ast.walk(node):
            if (isinstance(sub, ast.Constant) and isinstance(sub.value, str)
                    and sub.value in BLOCKS and sub.value not in vocabulary
                    and not (sub.value in field_names and isinstance(sub, ast.Constant)
                             and _is_dict_key(tree, sub))):
                hits.append((sub.lineno, sub.value))
    assert not hits, f"block-specific literals in the generator: {hits}"


def test_scan_finds_the_literal_a_dispatch_key_falls_back_to():
    direct = GEN.scan_module("def f(params):\n    return params.get('mode') or 'fast'\n")
    assert direct["fallbacks"] == {"mode": "fast"}
    carried = GEN.scan_module(
        "def f(params):\n"
        "    op = params.get('operation') or params.get('action')\n"
        "    op = op or 'scan'\n"
        "    return op\n"
    )
    assert carried["fallbacks"]["operation"] == "scan"


@pytest.mark.parametrize("block_id", BLOCKS)
def test_dispatch_default_is_what_the_code_falls_back_to(block_id):
    cls = GEN._load_class(block_id)
    key, options = GEN.dispatch(cls)
    if not key:
        pytest.skip("no dispatch key")
    source, _ = GEN._module_source(cls)
    expected = GEN.default_dispatch(cls, key, GEN.scan_module(source))
    entry = next(i for i in _manifest(block_id)["inputs"] if i["name"] == key)
    if expected in options:
        assert entry.get("default") == expected
    else:
        assert "default" not in entry


# -- fields of the input object (ui_schema['input_fields']) -------------------


def _probe_class(tmp_path, monkeypatch, body: str):
    import importlib.util
    import sys as _sys

    path = tmp_path / "probe_block_mod.py"
    path.write_text(
        "from app.core.universal_base import UniversalBlock\n"
        "class Probe(UniversalBlock):\n"
        "    name = 'probe'\n"
        "    version = '1.2.3'\n"
        "    ui_schema = {'input': {'type': 'json'}, 'input_fields': [\n"
        "        {'name': 'alpha', 'type': 'string', 'required': True, 'label': 'Alpha'},\n"
        "        {'name': 'beta', 'type': 'array', 'label': 'Beta', 'actions': ['x']},\n"
        "        {'name': 'gamma', 'type': 'number', 'label': 'Never read'},\n"
        "    ]}\n"
        + body,
        encoding="utf-8",
    )
    monkeypatch.setattr(_sys, "dont_write_bytecode", True)
    spec = importlib.util.spec_from_file_location("probe_block_mod", path)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(_sys.modules, "probe_block_mod", module)
    spec.loader.exec_module(module)
    monkeypatch.setattr(GEN, "_load_class", lambda block_id: module.Probe)
    return module.Probe


def test_input_fields_are_declared_only_when_the_code_reads_them(tmp_path, monkeypatch):
    _probe_class(tmp_path, monkeypatch,
                 "    async def process(self, input_data, params=None):\n"
                 "        return {'a': input_data.get('alpha'), 'b': input_data['beta']}\n")
    derived = GEN.derive("probe", {"inputs": [], "outputs": []})
    inputs = {i["name"]: i for i in derived["inputs"]}
    assert inputs["alpha"]["required"] is True and inputs["alpha"]["type"] == "string"
    assert inputs["beta"]["actions"] == ["x"] and inputs["beta"]["type"] == "array"
    assert "gamma" not in inputs  # documented but never read: not a contract
    assert [w["name"] for w in derived["ui_schema"]] == [i["name"] for i in derived["inputs"]]


V2_DOMAIN = ("finance_v2", "hotel_v2", "retail_v2", "legal_v2", "medical_v2",
             "pharma_v2", "aviation_v2", "education_v2")


@pytest.mark.parametrize("block_id", V2_DOMAIN)
def test_v2_manifest_declares_no_schema_field_the_code_never_reads(block_id):
    """TextContent lists 'source' and 'metadata'; no v2 block reads either
    from its input, so neither is a declared input. 'text' is."""
    inputs = {i["name"]: i for i in _manifest(block_id)["inputs"]}
    assert "source" not in inputs and "metadata" not in inputs
    assert inputs["text"]["required"] is True


def test_optional_schema_fields_follow_the_codes_reads(tmp_path, monkeypatch):
    import importlib.util
    import sys as _sys

    path = tmp_path / "typed_probe_mod.py"
    path.write_text(
        "from app.core.typed_block import TypedBlock\n"
        "class TypedProbe(TypedBlock):\n"
        "    name = 'typed_probe'\n"
        "    version = '1.0.0'\n"
        "    input_schema = {'type': 'object', 'required': ['body'], 'properties': {\n"
        "        'body': {'type': 'string'}, 'lang': {'type': 'string'},\n"
        "        'origin': {'type': 'string'}, 'via_alias': {'type': 'string'}}}\n"
        "    async def process(self, input_data, params=None):\n"
        "        data = input_data or {}\n"
        "        self._helper(data)\n"
        "        return {'b': input_data['body'], 'l': data.get('lang')}\n"
        "    def _helper(self, payload):\n"
        "        return 'via_alias' in payload\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(_sys, "dont_write_bytecode", True)
    spec = importlib.util.spec_from_file_location("typed_probe_mod", path)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(_sys.modules, "typed_probe_mod", module)
    spec.loader.exec_module(module)
    monkeypatch.setattr(GEN, "_load_class", lambda block_id: module.TypedProbe)
    derived = GEN.derive("typed_probe", {"inputs": [], "outputs": []})
    names = [i["name"] for i in derived["inputs"]]
    assert {"body", "lang", "via_alias"} <= set(names)
    assert "origin" not in names  # in the schema, read by nothing
