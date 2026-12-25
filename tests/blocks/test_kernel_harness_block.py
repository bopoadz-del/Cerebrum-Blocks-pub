"""The kernel_harness block as a product uses it: people, files, formulas and questions, with a stand-in for the model."""

from __future__ import annotations

import importlib.util
import json
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SALES = b"region,month,revenue,cost\nNorth,2026-10,1200000,900000\nSouth,2026-10,800000,500000\n"
RAIN = b"station,litres\npier-9,412.5\npier-4,88\n"
MARGIN = {"name": "net_margin", "quantity": "net_margin", "unit": "ratio", "expression": "(revenue - cost) / revenue",
          "inputs": [{"name": "revenue", "unit": "USD", "min": 0}, {"name": "cost", "unit": "USD", "min": 0}],
          "tests": [{"inputs": {"revenue": 100, "cost": 75}, "expected": 0.25}], "source": "Finance policy"}
KEYS = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "DEEPSEEK_API_KEY")


@pytest.fixture(scope="module")
def block(tmp_path_factory):
    """The block as a product gets it: a copy of its folder, away from the Store."""
    here = tmp_path_factory.mktemp("product") / "vendor" / "blocks" / "kernel_harness"
    shutil.copytree(ROOT / "block_registry" / "kernel_harness", here, ignore=shutil.ignore_patterns("__pycache__"))
    spec = importlib.util.spec_from_file_location("kernel_harness_block", here / "block.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    import kharness

    assert Path(kharness.__file__).is_relative_to(here), "the code that runs is the block's own"
    return module


@pytest.fixture(autouse=True)
def no_key(monkeypatch):
    for name in KEYS:
        monkeypatch.delenv(name, raising=False)


class Stand:
    """Answers as the model would, from what the harness showed it."""

    def __init__(self, *steps):
        self.steps, self.seen = list(steps), []

    def available(self):
        return True

    def complete(self, model, messages, tools=None, max_tokens=4096, timeout=None):
        from kharness.types import ModelResponse, ToolCall, Usage

        self.seen.append(json.dumps([m.content for m in messages]))
        step = self.steps.pop(0)
        step = step(messages) if callable(step) else step
        calls = [] if isinstance(step, str) else [ToolCall(id=f"c{i}", name=n, arguments=a) for i, (n, a) in enumerate(step)]
        return ModelResponse(text=step if isinstance(step, str) else "", tool_calls=calls, usage=Usage(1, 1), model=model, provider="stand")


def _with_model(assistant, *steps):
    stand = Stand('{"in_scope": true, "reason": "work"}', *steps)
    router = assistant.harness.router
    router.adapters = dict.fromkeys(router.adapters, stand)
    return stand


def _told(messages, tool):
    return [json.loads(m.content) for m in messages if m.role == "tool" and m.tool_name == tool][-1]


def _assistant(block, folder, company="Harbour Works"):
    made = block.Assistant(folder / "assistant", company)
    assert made.person("7", "Ana", ["finance"])["status"] == "ok"
    assert made.person("8", "Bo", ["yard"])["status"] == "ok"
    return made


@pytest.mark.parametrize("name,data,where,field,wrong", [
    ("sales.csv", SALES, {"region": "South"}, "revenue", "812,000"), ("rain.csv", RAIN, {"station": "pier-9"}, "litres", "499"),
])
def test_a_figure_from_a_file_is_cited_and_a_made_up_one_is_taken_out(block, tmp_path, name, data, where, field, wrong):
    made = _assistant(block, tmp_path)
    kept = made.add_file("7", name, data, share_with=["finance"])
    assert kept["status"] == "ok" and made.files("7") == [kept["path"]]

    def answer(messages):
        cell = _told(messages, "read_rows")["rows"][0][field]
        return f"The {field} is {cell['value']} [[src:{cell['pointer']}]]. Next year it will be {wrong}."

    _with_model(made, [("read_rows", {"file_id": kept["file_id"], "where": where})], answer, answer)
    out = made.ask("7", f"What is the {field}?", "chat-1")
    assert out["status"] == "ok" and not out["declined"]
    assert len(out["sources"]) == 1 and out["removed"] and wrong not in out["answer"]


def test_a_formula_the_product_loads_does_the_arithmetic(block, tmp_path):
    made = _assistant(block, tmp_path)
    file_id = made.add_file("7", "sales.csv", SALES)["file_id"]
    assert made.load_knowledge([("f.json", json.dumps({"formulas": [MARGIN]}).encode())], publish=True)["status"] == "ok"

    def call(messages):
        row = _told(messages, "read_rows")["rows"][0]
        return [("call_formula", {"name": "enterprise.net_margin", "inputs": {
            k: {"value": row[k]["value"], "unit": "USD"} for k in ("revenue", "cost")}})]

    _with_model(made, [("read_rows", {"file_id": file_id, "where": {"region": "South"}})], call,
                lambda m: f"The margin is 37.5% [[calc:{_told(m, 'call_formula')['call_id']}]].")
    out = made.ask("7", "What is the margin of South?")
    assert out["status"] == "ok" and "37.5%" in out["answer"] and out["removed"] == []


@pytest.mark.parametrize("name,data,where,field,divide,assumed,wrong", [
    ("sales.csv", SALES, {"region": "South"}, "revenue", 1000, 5, "812,000"), ("rain.csv", RAIN, {"station": "pier-9"}, "litres", 2, 12, "499"),
])
def test_own_working_and_an_assumption_come_back_marked_and_an_untagged_figure_does_not(
        block, tmp_path, name, data, where, field, divide, assumed, wrong):
    made = _assistant(block, tmp_path)
    file_id = made.add_file("7", name, data)["file_id"]

    def call(messages):
        cell = _told(messages, "read_rows")["rows"][0][field]
        inputs = {"a": {"value": cell["value"], "unit": "x", "source": f"src:{cell['pointer']}"}, "b": {"value": divide, "unit": ""}}
        return [("work_out", {"expression": "a / b", "inputs": inputs, "unit": "x"}),
                ("assume", {"what": "usual loss", "value": assumed, "unit": "%", "reason": "common practice"})]

    def answer(messages):
        own, loss = _told(messages, "work_out"), _told(messages, "assume")
        return f"It is {own['output']} [[own:{own['id']}]], less {assumed}% [[assume:{loss['id']}]]. Next year {wrong}."

    _with_model(made, [("read_rows", {"file_id": file_id, "where": where})], call, answer, answer)
    out = made.ask("7", f"What is the {field} divided by {divide}?")
    assert "[1] (own working)" in out["answer"] and f"{assumed}% [2] (assumed)" in out["answer"]
    assert [s["kind"] for s in out["sources"]] == ["own_working", "assumption"]
    assert [r["figure"] for r in out["removed"]] == [wrong] and "[figure removed]" in out["answer"]


def test_a_wrong_formula_is_not_published(block, tmp_path):
    made = _assistant(block, tmp_path)
    bad = {**MARGIN, "tests": [{"inputs": {"revenue": 100, "cost": 75}, "expected": 0.5}]}
    out = made.load_knowledge([("f.json", json.dumps({"formulas": [MARGIN | {"name": "good"}, bad]}).encode())], publish=True)
    assert out["status"] == "refused" and out["errors"]
    good = [("f.json", json.dumps({"formulas": [MARGIN]}).encode())]
    assert made.harness.registry.index("assistant-keeper") == []
    assert made.load_knowledge(good)["status"] == "ok" and made.harness.registry.index("assistant-keeper") == []
    assert made.load_knowledge(good, publish=True)["status"] == "ok" and len(made.harness.registry.index("assistant-keeper")) == 1


def test_a_person_reads_what_is_theirs_or_shared_and_another_customer_nothing(block, tmp_path):
    ours, theirs = _assistant(block, tmp_path / "a"), _assistant(block, tmp_path / "b", "Tasman Freight")
    kept = ours.add_file("7", "sales.csv", SALES, share_with=["finance"])
    assert ours.files("7") and ours.files("8") == [] and theirs.files("7") == []
    ours.person("8", "Bo", ["finance"])
    assert ours.files("8") == [kept["path"]]
    ours.person("8", "Bo", ["yard"])
    stand = _with_model(ours, [("read_rows", {"file_id": kept["file_id"]})], "It is 1200000.", "It is 1200000.")
    out = ours.ask("8", "What is the revenue of North?")
    assert "1200000" not in out["answer"] and not any("900000" in seen for seen in stand.seen)


def test_without_a_key_it_says_so_and_the_rest_works(block, tmp_path):
    made = _assistant(block, tmp_path)
    assert made.add_file("7", "sales.csv", SALES)["status"] == "ok"
    out = made.ask("7", "What is the revenue?")
    assert out["status"] == "unavailable" and "no AI model is connected" in out["reason"] and "answer" not in out


def test_people_and_files_are_there_after_a_restart_and_a_person_who_left_is_not(block, tmp_path):
    made = _assistant(block, tmp_path)
    path = made.add_file("7", "sales.csv", SALES)["path"]
    assert made.remove_person("8") == {"status": "ok"}
    again = block.Assistant(tmp_path / "assistant", "Harbour Works")
    assert again.files("7") == [path]
    assert again.ask("8", "Anything?")["status"] == "refused"
    assert again.person("8", "Bo", ["yard"])["status"] == "ok" and again.ask("8", "Anything?")["status"] == "unavailable"


@pytest.mark.parametrize("ask", [
    lambda a: a.ask("7", "   "), lambda a: a.ask("7", None), lambda a: a.ask("nobody", "What?"), lambda a: a.ask("7", "x" * 5000),
    lambda a: a.add_file("nobody", "a.csv", SALES), lambda a: a.add_file("7", "../../.x", SALES), lambda a: a.add_file("7", "a.csv", b""),
    lambda a: a.add_file("7", "a.exe", b"MZ"), lambda a: a.add_file("7", "a.csv", SALES, data_class="mine"),
    lambda a: a.add_file("7", "a.csv", SALES, share_with=["yard"]), lambda a: a.person("assistant-keeper", "Me", admin=True),
    lambda a: a.person("", "No one"), lambda a: a.remove_person("nobody"),
])
def test_what_cannot_be_done_is_refused_with_a_reason(block, tmp_path, ask):
    made = _assistant(block, tmp_path)
    _with_model(made)
    out = ask(made)
    assert out["status"] == "refused" and out["reason"]


@pytest.mark.parametrize("given", [{}, {"input": 5}, {"input": {"folder": " ", "company": "A", "user": "7", "question": "What?"}}])
def test_one_call_with_nothing_in_it_is_refused(block, given):
    assert block.run(**given)["status"] == "refused"


def test_one_call_answers_for_a_person(block, tmp_path):
    out = block.run(folder=str(tmp_path / "one"), company="Harbour Works", user="7", question="What is the revenue?")
    assert out["status"] == "unavailable"


def test_people_told_of_by_several_calls_at_once_are_all_kept(block, tmp_path):
    several = [block.Assistant(tmp_path / "one", "Harbour Works") for _ in range(4)]
    with ThreadPoolExecutor(4) as pool:
        told = list(pool.map(lambda n: several[n % 4].person(f"u{n}", groups=["yard"]), range(8)))
        same = list(pool.map(lambda a: a.person("same", groups=["yard"]), several))
    assert all(out["status"] == "ok" for out in told + same)
    there = block.Assistant(tmp_path / "one", "Harbour Works").harness.settings.users
    assert {*(f"u{n}" for n in range(8)), "same"} <= set(there)


@pytest.mark.parametrize("groups", [5, "finance", ["finance", None]])
def test_groups_that_are_no_list_of_names_are_refused(block, tmp_path, groups):
    made = _assistant(block, tmp_path)
    assert "groups" in made.person("9", groups=groups)["reason"]


def test_a_folder_of_something_else_is_refused(block, tmp_path):
    (tmp_path / "notes.txt").write_text("x")
    out = block.run(folder=str(tmp_path), company="Harbour Works", user="7", question="What is the revenue?")
    assert out["status"] == "refused" and "not an empty folder" in out["reason"]


# two calculators of a company's own: the file, the function, what it takes, one result, and a worked case
CALCULATORS = [
    {"file": "calculators/surface.py", "function": "measure", "result": "border", "unit": "m",
     "code": "def measure(width, height):\n    return {'area': width * height, 'border': 2 * (width + height)}\n",
     "inputs": [{"name": "width", "unit": "m", "min": 0}, {"name": "height", "unit": "m", "min": 0}],
     "at": {"width": 3, "height": 4}, "gives": 14, "asked": {"width": 2.5, "height": 8}, "answer": "21"},
    {"file": "calculators/yearly/growth.py", "function": "project", "result": "gain", "unit": "units",
     "code": "import math\n\n\ndef project(start, rate, periods):\n    end = start * math.pow(1 + rate, periods)\n    return {'end': end, 'gain': end - start}\n",
     "inputs": [{"name": "start", "unit": "units", "min": 0}, {"name": "rate", "unit": "ratio", "min": -1, "max": 1},
                {"name": "periods", "unit": "count", "min": 0, "max": 40}],
     "at": {"start": 200, "rate": 0.5, "periods": 2}, "gives": 250, "asked": {"start": 1000, "rate": 0.1, "periods": 1}, "answer": "100"},
]


def _locked(block, folder, case, company="Harbour Works"):
    """A customer's folder with one calculator file put on its disk and locked, as `kharness lock-calculators` does."""
    from kharness.calculators import write_lock

    made = _assistant(block, folder, company)
    file = made.harness.data_dir / case["file"]
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(case["code"], encoding="utf-8")
    write_lock(made.harness.data_dir)
    return file


def _calculator_formula(case):
    return {"name": case["result"], "quantity": case["result"], "unit": case["unit"], "inputs": case["inputs"],
            "calculator": {k: case[k] for k in ("file", "function", "result")},
            "tests": [{"inputs": case["at"], "expected": case["gives"], "tolerance": 0.005}], "source": "the company's own method"}


@pytest.mark.parametrize("case", CALCULATORS, ids=lambda c: c["function"])
def test_a_calculator_formula_loads_from_a_locked_file_and_answers(block, tmp_path, case):
    _locked(block, tmp_path, case)
    made = block.Assistant(tmp_path / "assistant", "Harbour Works")
    loaded = made.load_knowledge([("f.json", json.dumps({"formulas": [_calculator_formula(case)]}).encode())], publish=True)
    assert loaded["status"] == "ok", loaded
    inputs = {i["name"]: {"value": case["asked"][i["name"]], "unit": i["unit"]} for i in case["inputs"]}
    _with_model(made, [("call_formula", {"name": f"enterprise.{case['result']}", "inputs": inputs})],
                lambda m: f"It is {case['answer']} {case['unit']} [[calc:{_told(m, 'call_formula')['call_id']}]].")
    question = "What is the {} for {}?".format(case["result"], ", ".join(f"{k} {v}" for k, v in case["asked"].items()))
    out = made.ask("7", question)
    assert out["status"] == "ok" and case["answer"] in out["answer"] and out["removed"] == []
    assert [s["kind"] for s in out["sources"]] == ["formula"]


@pytest.mark.parametrize("case", CALCULATORS, ids=lambda c: c["function"])
def test_a_formula_may_not_name_a_file_that_was_not_locked(block, tmp_path, case):
    made = _assistant(block, tmp_path)
    out = made.load_knowledge([("f.json", json.dumps({"formulas": [_calculator_formula(case)]}).encode())], publish=True)
    assert out["status"] == "refused" and "not a locked file" in json.dumps(out)
    assert made.harness.registry.index("assistant-keeper") == []


@pytest.mark.parametrize("change", [
    lambda file: file.write_text(file.read_text() + "\n# changed\n"), lambda file: file.unlink(),
    lambda file: file.with_name("added.py").write_text("def more():\n    return {'x': 1}\n"),
], ids=["changed", "gone", "added"])
@pytest.mark.parametrize("case", CALCULATORS, ids=lambda c: c["function"])
def test_a_changed_calculator_file_is_refused_at_the_start(block, tmp_path, case, change):
    from kharness.config import ConfigError

    file = _locked(block, tmp_path, case)
    assert block.Assistant(tmp_path / "assistant", "Harbour Works").harness.calculators.locked
    change(file)
    with pytest.raises(ConfigError) as refused:
        block.Assistant(tmp_path / "assistant", "Harbour Works")
    named = "added.py" if file.with_name("added.py").exists() else file.name
    assert named in str(refused.value)
    out = block.run(folder=str(tmp_path / "assistant"), company="Harbour Works", user="7", question="What is it?")
    assert out["status"] == "refused" and named in out["reason"]
