"""Console Floor pack: the screen in every language it names, and what it shows for a figure that was not sent.

The page's own script runs in Node on a small stand-in for the page (elements, texts, storage, answers of the server), so what is
asserted is what a reader would see. Without Node those tests are skipped; the tests of the texts always run.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

PAGE = (Path(__file__).resolve().parents[2] / "block_store" / "packs" / "console_floor" / "console" / "index.html").read_text(encoding="utf-8")
TEXTS = json.loads(re.search(r'<script type="application/json" id="texts">(.*?)</script>', PAGE, re.S).group(1))
SCRIPT = re.search(r"<script>(.*?)</script>", PAGE, re.S).group(1)
LANGUAGES = TEXTS["languages"]
NODE = shutil.which("node")

STAND_IN = """
const attributes = (tag) => Object.fromEntries([...tag.matchAll(/([\\w-]+)="([^"]*)"/g)].map((m) => [m[1], m[2]]));
class Element {
  constructor(tag, given = {}) {
    this.tag = tag; this.children = []; this.own = ""; this.value = "";
    this.dataset = { text: given["data-text"], placeholder: given["data-placeholder"] };
  }
  set textContent(text) { this.own = String(text); this.children = []; }
  get textContent() { return this.own + this.children.map((c) => c.textContent).join(" "); }
  set innerHTML(_) { throw new Error("an answer is never put on the page as markup"); }
  append(...more) { this.children.push(...more); }
  replaceChildren(...all) { this.own = ""; this.children = all; }
  find(tag) { return [...(this.tag === tag ? [this] : []), ...this.children.flatMap((c) => c.find(tag))]; }
}
const all = [...PAGE.matchAll(/<(\\w+)([^>]*)>/g)].map((m) => ({ given: attributes(m[2]), el: new Element(m[1], attributes(m[2])) }));
const byIdThere = Object.fromEntries(all.filter((a) => a.given.id).map((a) => [a.given.id, a.el]));
byIdThere.texts.textContent = JSON.stringify(TEXTS);
globalThis.document = {
  documentElement: {}, title: "",
  getElementById: (id) => byIdThere[id],
  createElement: (tag) => new Element(tag),
  querySelectorAll: (what) => all.map((a) => a.el).filter((el) => el.dataset[what === "[data-text]" ? "text" : "placeholder"]),
};
Object.defineProperty(globalThis, "navigator", { value: { languages: GIVEN.browser }, configurable: true });
const store = GIVEN.stored ? { "console.language": GIVEN.stored } : {};
globalThis.localStorage = GIVEN.no_storage
  ? { getItem() { throw new Error("off"); }, setItem() { throw new Error("off"); } }
  : { getItem: (k) => store[k] ?? null, setItem: (k, v) => { store[k] = v; } };
globalThis.fetch = async (url) => {
  if (GIVEN.down) throw new Error("no line");
  const body = url === "/v1/capabilities" ? { capabilities: GIVEN.capabilities } : GIVEN.answer;
  return { ok: true, status: 200, json: async () => body };
};
const soon = () => new Promise((done) => setTimeout(done, 5));
"""
DO = """
(async () => {
  await soon();
  if (GIVEN.press !== undefined) { byIdThere.caps.find("button")[GIVEN.press].onclick(); await soon(); }
  if (GIVEN.choose) { byIdThere.language.value = GIVEN.choose; byIdThere.language.onchange(); await soon(); }
  const page = document.documentElement;
  console.log(JSON.stringify({
    lang: page.lang, dir: page.dir, title: document.title, kept: store["console.language"] ?? null, token: byIdThere.token.placeholder,
    texts: all.map((a) => a.el).filter((el) => el.dataset.text).map((el) => el.textContent),
    caps: byIdThere.caps.textContent, out: byIdThere.out.textContent, figures: byIdThere.out.find("dd").map((d) => d.textContent),
    choices: byIdThere.language.find("option").map((o) => o.textContent), figure: GIVEN.figures.map((f) => figure(f)), raw: byIdThere.out.find("pre").map((p) => p.textContent),
  }));
})();
"""
TWO = [{"id": "formulas", "name": "Formulas", "kind": "pack"}, {"id": "chat", "name": "chat", "kind": "block"}, {"id": "x", "name": "x", "kind": "block"}]


def see(tmp_path, texts=TEXTS, **given):
    if NODE is None:
        pytest.skip("Node is not here to run the page's script")
    given = {"browser": [], "capabilities": TWO, "answer": {}, "figures": [], **given}
    # each part in its own scope, as in a browser: the page declares names of its own
    script = f"const PAGE = {json.dumps(PAGE)}, TEXTS = {json.dumps(texts)}, GIVEN = {json.dumps(given)};{STAND_IN}\n{{{SCRIPT}\n{DO}}}"
    (tmp_path / "page.js").write_text(script, encoding="utf-8")
    ran = subprocess.run([NODE, str(tmp_path / "page.js")], capture_output=True, encoding="utf-8", timeout=60)
    assert ran.returncode == 0, ran.stderr
    return json.loads(ran.stdout)


# -- the texts ----------------------------------------------------------------

def test_every_text_is_there_in_every_language():
    assert TEXTS["default"] in LANGUAGES and len(LANGUAGES) >= 2
    wanted = set(LANGUAGES[TEXTS["default"]]["texts"])
    for lang, one in LANGUAGES.items():
        assert one["direction"] in ("ltr", "rtl") and one["name"].strip(), lang
        assert set(one["texts"]) == wanted, f"{lang}: missing or beyond the default's: {sorted(set(one['texts']) ^ wanted)}"
        assert all(text.strip() for text in one["texts"].values()), lang


def test_a_text_has_the_same_fields_in_every_language():
    fields = {lang: {key: sorted(re.findall(r"\{(\w+)\}", text)) for key, text in one["texts"].items()} for lang, one in LANGUAGES.items()}
    assert all(said == fields[TEXTS["default"]] for said in fields.values())


def test_every_text_the_page_asks_for_exists_and_none_is_left_over():
    texts = set(LANGUAGES[TEXTS["default"]]["texts"])
    asked = set(re.findall(r'data-(?:text|placeholder)="([^"]+)"', PAGE)) | set(re.findall(r'\bt\("([^"]+)"[,)]', SCRIPT)) | set(re.findall(r'\["(figure\.\w+)"', SCRIPT))
    built = {key for key in texts if key.startswith(("kind.", "verdict."))}
    assert asked <= texts, sorted(asked - texts)
    assert asked | built == texts, sorted(texts - asked - built)


def test_no_words_stand_in_the_page_beside_the_texts():
    body = re.sub(r"<script.*?</script>|<!--.*?-->|<code.*?</code>", "", PAGE[PAGE.index("<body>"):], flags=re.S)
    assert re.sub(r"<[^>]+>", "", body).split() == []
    assert "placeholder=\"" not in body.replace("data-placeholder", "")


def test_the_page_turns_with_the_language():
    style = re.search(r"<style>(.*?)</style>", PAGE, re.S).group(1)
    assert not re.search(r"\b(left|right)\b", style)
    assert not re.search(r"(margin|padding):(\s+[^\s;]+){4}\s*;", style)  # four sides name left and right


def test_no_figure_stands_in_for_one_that_was_not_sent():
    assert re.findall(r"(?:\|\||\?\?)\s*-?\d[^\n]*", SCRIPT) == []


# -- the language of a reader --------------------------------------------------

def test_arabic_turns_the_page_and_is_remembered(tmp_path):
    seen = see(tmp_path, choose="ar")
    arabic = LANGUAGES["ar"]["texts"]
    assert (seen["lang"], seen["dir"], seen["kept"]) == ("ar", "rtl", "ar")
    assert seen["title"] == arabic["title"] and seen["token"] == arabic["token"] and seen["texts"] == [arabic["title"], arabic["language"], arabic["intro"]]
    assert "Formulas (حزمة)" in seen["caps"] and "1" in seen["caps"] and seen["out"] == arabic["hint"]
    assert seen["choices"] == ["English", "العربية"]
    again = see(tmp_path, stored="ar", browser=["en-GB"])
    assert (again["lang"], again["dir"]) == ("ar", "rtl")
    back = see(tmp_path, stored="ar", choose="en")
    assert (back["lang"], back["dir"], back["kept"]) == ("en", "ltr", "en")


@pytest.mark.parametrize("given,lang", [
    ({"browser": ["ar-SA", "en"]}, "ar"), ({"browser": ["xx", "ar"]}, "ar"), ({"browser": ["xx-YY"]}, "en"), ({"browser": []}, "en"),
    ({"stored": "xx", "browser": ["ar"]}, "ar"), ({"stored": "constructor"}, "en"), ({"stored": "xx", "choose": "yy"}, "en"),
    ({"no_storage": True, "browser": ["ar"]}, "ar"), ({"no_storage": True, "choose": "ar"}, "ar"),
])
def test_a_language_that_is_not_here_falls_back(tmp_path, given, lang):
    seen = see(tmp_path, **given)
    assert (seen["lang"], seen["dir"]) == (lang, LANGUAGES[lang]["direction"])
    assert seen["title"] == LANGUAGES[lang]["texts"]["title"]


def test_a_third_language_needs_no_code_and_a_text_it_lacks_is_the_defaults(tmp_path):
    texts = json.loads(json.dumps(TEXTS))
    texts["languages"]["fa"] = {"name": "فارسی", "direction": "rtl", "texts": {"title": "کنسول"}}
    seen = see(tmp_path, texts=texts, choose="fa")
    assert (seen["lang"], seen["dir"], seen["title"]) == ("fa", "rtl", "کنسول")
    assert seen["out"] == LANGUAGES["en"]["texts"]["hint"]


# -- figures -------------------------------------------------------------------

def test_a_figure_not_sent_is_a_dash_and_zero_is_zero(tmp_path):
    seen = see(tmp_path, figures=[None, "", "  ", {}, [], "NaN", 0, "0", 0.0, -1, 50, False])
    assert seen["figure"] == ["—"] * 6 + ["0", "0", "0", "-1", "50", "false"]


@pytest.mark.parametrize("answer,figures", [
    ({"status": "success", "value": 20.5, "authority": {"verdict": "grounded"}}, ["20.5", "—", "—"]),
    ({"value": 0, "confidence": 0, "processing_time_ms": 0}, ["0", "0", "0"]),
    ({"result": {"value": 0}, "confidence": 0.95}, ["0", "0.95", "—"]),
    ({"value": None, "result": {"error": "no"}}, ["—", "—", "—"]),
    ({}, ["—", "—", "—"]), (None, ["—", "—", "—"]), ([], ["—", "—", "—"]),
])
@pytest.mark.parametrize("lang", sorted(LANGUAGES))
def test_an_answer_shows_what_was_sent_and_nothing_else(tmp_path, lang, answer, figures):
    seen = see(tmp_path, press=0, answer=answer, stored=lang)
    assert seen["figures"] == figures and json.loads(seen["raw"][0]) == answer
    label = "grounded" if isinstance(answer, dict) and answer.get("authority") else "unlabelled"
    assert seen["out"].startswith(LANGUAGES[lang]["texts"][f"verdict.{label}"])


def test_the_answer_stays_when_the_language_changes(tmp_path):
    seen = see(tmp_path, press=1, answer={"value": 7, "authority": {"verdict": "own-word"}}, choose="ar")
    assert seen["figures"] == ["7", "—", "—"] and "القيمة" in seen["out"] and seen["out"].startswith("own-word")


def test_without_a_line_it_says_so_in_the_readers_language(tmp_path):
    assert see(tmp_path, down=True, stored="ar")["caps"] == LANGUAGES["ar"]["texts"]["not_loaded"].replace("{error}", "Error: no line")
    assert see(tmp_path, capabilities=TWO[:1])["caps"] == LANGUAGES["en"]["texts"]["too_few"]
