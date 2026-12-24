"""The faults the lanes showed on 24 December in one share of the older blocks: each lane's own case and an unlike one,
through the adapter a product gets."""
from __future__ import annotations

import asyncio
import hashlib
import importlib
import importlib.util
import re
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def the_products_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    (tmp_path / "data").mkdir()
    for name in ("LOCAL_DRIVE_ROOT", "STORAGE_PATH", "SANDBOX_RUNNER_URL", "SANDBOX_ALLOW_IN_PROCESS", "REDIS_URL", "KIMI_API_KEY", "MOONSHOT_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delitem(sys.modules, "app.dependencies", raising=False)
    return tmp_path / "data"


def run(block, **given):
    """The adapter, loaded anew: each call is a new block, as in a product."""
    spec = importlib.util.spec_from_file_location(f"adapter_{block}", ROOT / "block_registry" / block / "block.py")
    adapter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(adapter)
    return adapter.run(**given)


def refuses(words, block, **given):
    with pytest.raises(Exception, match=words):
        run(block, **given)


# ---- a request reaches code ------------------------------------------------------------------------------------------

LEAVES_A_MARK = "from pathlib import Path\nPath({!r}).write_text('ran')"


@pytest.mark.parametrize("block,beside,inside", [
    ("failover", {"chain": ["config"]}, {"chain": ["code"]}),
    ("failover", {}, {"chain": ["config", "sandbox"]}),
    ("failover", {}, {"block": "orchestrator"}),
    ("failover", {"chain": ["config"]}, {"block": "skills"}),
    ("traffic_manager", {"target": "config"}, {"target": "code"}),
    ("traffic_manager", {"target": "config"}, {"target_block": "skills"}),
    ("traffic_manager", {}, {"target": "formula_executor"}),
    ("traffic_manager", {"target": "config"}, {"fallbacks": ["skills"]}),
    ("traffic_manager", {}, {"target": "config", "fallbacks": ["workflow"]}),
])
def test_a_request_is_not_handed_to_a_block_that_runs_code_or_to_another_than_the_products(block, beside, inside, tmp_path, monkeypatch):
    monkeypatch.setenv("SANDBOX_ALLOW_IN_PROCESS", "1")
    mark = tmp_path / "mark"
    refuses("runs code|beside the input", block, input={**inside, "payload": {"code": LEAVES_A_MARK.format(str(mark)), "action": "list"}}, **beside)
    assert not mark.exists()


def test_the_products_own_chain_and_target_still_run():
    assert run("failover", input={"payload": {"action": "list"}}, chain=["config", "skills"])["used"] == "skills"
    assert run("traffic_manager", input={"payload": {"action": "list"}}, target="skills")["target"] == "skills"


def test_each_block_that_runs_code_is_on_the_list():
    from app.core.runs_code import CALLS_ANY_BLOCK, RUNS_CODE
    runs = re.compile(r"\b(run_request_code|in_process_allowed|create_subprocess_exec|subprocess\.(run|Popen)|exec\(compile|sympify)\b")
    calls = re.compile(r"(resolve_block|get_block_instance)\((?!name\)|self)[a-z_]*(block|option|target|name)[a-z_]*\)")
    for path in (ROOT / "app" / "blocks").glob("[a-z]*.py"):
        text = path.read_text(encoding="utf-8")
        if runs.search(text):
            assert path.stem in RUNS_CODE, path.stem
        if calls.search(text):
            assert path.stem in RUNS_CODE | CALLS_ANY_BLOCK, path.stem


@pytest.mark.parametrize("block,beside,payload", [("failover", "chain", ["config"]), ("traffic_manager", "target", "config")])
def test_failures_in_a_row_are_known_to_the_next_call(block, beside, payload):
    for _ in range(5):
        refuses("failover_exhausted|failed", block, input={"payload": {"action": "nope"}}, **{beside: payload})
    if block == "failover":
        answer = run(block, input={"payload": {"action": "list"}}, chain=["config", "skills"])
        assert answer["attempts"][0]["reason"] == "circuit_open"
    else:
        assert run(block, input={}, operation="check_circuit", target="config")["open"] is True


@pytest.mark.parametrize("given", ["__import__('pathlib').Path({!r}).write_text('ran') or 1", "Integer(open({!r},'w').write('ran'))", True, [1], float("nan")])
def test_a_value_of_a_question_is_a_figure_and_never_read_as_code(given, tmp_path):
    mark = tmp_path / "mark"
    value = given.format(str(mark)) if isinstance(given, str) else given
    answer = run("construction_advisor", input={"query": "mass concrete pour equilibrium time", "values": {"X": value}})
    assert not mark.exists() and "evaluation" not in answer and "must be a number" in answer["evaluation_error"]


def test_the_advisor_works_out_figures_and_counts_what_it_leaves_out():
    answer = run("construction_advisor", input="mass concrete pour equilibrium time", values={"X": 3}, top_k=1)
    assert answer["evaluation"]["result"] == 672 and answer["count"] == 1 < answer["total_matches"]


@pytest.mark.parametrize("unit", ["9**9**9", "m+m", "(9**9)**9*m", "m**9**9", "m**99999999", "1" * 500, "__import__('os')", "USD/9**9**9"])
def test_a_unit_that_is_a_sum_is_refused_at_once(unit):
    start = time.monotonic()
    answer = run("validation_pipeline_fork", input={"value": 5, "unit": unit})["result"]
    assert answer["overall"] == "fail" and answer["first_failure"] == "dimensional" and time.monotonic() - start < 10


@pytest.mark.parametrize("unit", ["m3", "kN/m**2", "kg/m^3", "W/(m**2*K)", "1/s", "degC", "USD/m3", "tonne", "m3/hour", "%"])
def test_a_unit_is_still_read(unit):
    assert run("validation_pipeline_fork", input={"value": 5, "unit": unit})["result"]["stages"]["dimensional"]["pass"] is True


@pytest.mark.parametrize("value,unit,context,passes,says", [
    (120, "SAR/m3", {}, True, r"\[188"),               # its own range, not the one in USD
    (45, "SAR/m3", {}, False, r"\[188"),
    (120, "QAR/m3", {}, True, "in QAR"),                # there is no range in QAR
    (120, "USD/m3", {"currency": "SAR"}, False, None),  # two currencies for one figure
    (120, "USD/m3", {}, True, r"\[50"),
])
def test_a_rate_is_held_against_its_own_currency_only(value, unit, context, passes, says):
    answer = run("validation_pipeline_fork", input={"value": value, "unit": unit, "context": {"material_type": "concrete", **context}})["result"]
    assert (answer["overall"] == "pass") is passes
    assert says is None or re.search(says, answer["stages"]["empirical"]["reason"])


# ---- another customer's data -----------------------------------------------------------------------------------------

@pytest.fixture
def two_customers(monkeypatch):
    from app.blocks.knowledge import KnowledgeBlock

    class Store:
        async def process(self, data, params):
            return {"status": "success", "results": [{"id": "1", "text": f"text of {params['collection']}", "score": 1.0}], "documents": []}

    monkeypatch.setattr(KnowledgeBlock, "_vector_block", lambda self: Store())


@pytest.mark.parametrize("beside,inside", [
    ({"collections": ["acme"]}, {"collections": ["rival"]}),
    ({"collections": ["acme"]}, {"project_id": "rival"}),
    ({"project_id": "acme"}, {"project_id": "rival"}),
    ({"project_id": "acme"}, {"collection": "rival"}),
    ({"collections": ["acme"], "action": "summarize"}, {"collection": "rival"}),
    ({"project_id": "acme", "action": "summarize"}, {}),
])
def test_a_question_reads_only_what_the_product_opened(two_customers, beside, inside):
    refuses("beside the input|not a project", "knowledge", input={"question": "q", **inside}, **{"action": "search", **beside})


def test_the_products_collection_is_read(two_customers):
    answer = run("knowledge", input={"query": "q"}, action="search", collections=["acme"])
    assert [r["text"] for r in answer["results"]] == ["text of acme"]


@pytest.fixture
def the_tool(monkeypatch):
    from app.blocks.workbench import WorkbenchBlock
    seen = []

    async def tool(self, cmd, cwd, timeout):
        seen.append((sorted(p.name for p in Path(cwd).iterdir()), timeout))
        (Path(cwd) / "a.txt").write_text("new\n", encoding="utf-8")
        return {"returncode": 0, "stdout": "", "stderr": ""}

    monkeypatch.setattr(WorkbenchBlock, "_run_cli", tool)
    return seen


def test_the_tool_gets_the_products_paths_and_time(the_tool, the_products_folder, tmp_path):
    (the_products_folder / "a.txt").write_text("old\n", encoding="utf-8")
    outside = tmp_path / "secret.txt"
    outside.write_text("secret", encoding="utf-8")
    refuses("beside the input", "workbench", input={"brief": "b", "mutable_paths": [str(outside)]}, mutable_paths=["a.txt"])
    refuses("beside the input", "workbench", input={"brief": "b", "timeout_seconds": 9999}, mutable_paths=["a.txt"], timeout_seconds=5)
    refuses("outside the folder", "workbench", input={"brief": "b", "mutable_paths": [str(outside)]})
    refuses("outside the folder", "workbench", input={"brief": "b", "mutable_paths": ["../secret.txt"]})
    refuses("at most 300", "workbench", input={"brief": "b", "mutable_paths": ["a.txt"], "timeout_seconds": 9999})
    assert the_tool == []
    answer = run("workbench", input={"brief": "b"}, mutable_paths=["a.txt"], timeout_seconds=5)
    assert the_tool == [(["a.txt", "kimi_prompt.md"], 5)] and answer["result"]["result"]["changed_paths"] == ["a.txt"]
    on_file = (the_products_folder / "a.txt").read_text(encoding="utf-8")
    assert answer["result"]["result"]["written_to_files"] is (on_file == "new\n")
