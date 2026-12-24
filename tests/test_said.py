"""What a request says when it says nothing (``app.core.said``)."""

from __future__ import annotations

import asyncio

import pytest

from app.core.said import only_what_is_said
from app.core.universal_base import UniversalBlock


class Orders(UniversalBlock):
    name = "said_probe"

    @only_what_is_said(keep=("value",))
    async def process(self, input_data, params=None):
        return {"status": "success", "saw": input_data, "beside": params}


class Notes(UniversalBlock):
    name = "said_probe_bare"

    @only_what_is_said(bare="text")
    async def process(self, input_data, params=None):
        return {"status": "success", "saw": input_data}


def ask(block, *said, **beside):
    return asyncio.run(block.process(*said, beside))


@pytest.mark.parametrize("said,saw", [
    ({"id": None, "name": "  ", "note": "", "n": 0, "ok": False}, {"n": 0, "ok": False}),
    ({"evidence": ["", None, " ", "a"], "who": [None]}, {"evidence": ["a"], "who": []}),
    ({"place": {"lat": 1, "lng": None}}, {"place": {"lat": 1}}),
    ({"value": None, "deep": {"value": ""}}, {"value": None, "deep": {"value": ""}}),
    ({"text": " as it is "}, {"text": " as it is "}), (None, {}), ("  ", {}), ({}, {}),
])
def test_nothing_is_not_there_and_the_rest_is_as_it_was_said(said, saw):
    assert ask(Orders(), said)["saw"] == saw


@pytest.mark.parametrize("said,word", [
    ({"price": float("nan")}, "price"), ({"rows": [{"q": 1}, {"q": float("inf")}]}, "rows[1].q"), (5, "int"), ([1], "list"), ("sofa", "str"), (True, "bool")])
def test_what_cannot_be_heard_is_refused_by_its_name(said, word):
    out = ask(Orders(), said)
    assert out["status"] == "error" and out["code"] == 400 and word in out["error"]


def test_a_bare_text_is_the_field_that_takes_it():
    assert ask(Notes(), "hello")["saw"] == {"text": "hello"} and ask(Notes(), 5)["status"] == "error"


def test_the_programs_word_is_not_touched_and_a_null_does_not_blank_it():
    out = ask(Orders(), {"customer": None, "amount": 5}, customer="C1", note="")
    assert out["beside"] == {"customer": "C1", "note": ""} and "customer" not in out["saw"]
    refused = ask(Orders(), {"customer": "C2"}, customer="C1")
    assert refused["status"] == "error" and "customer" in refused["error"]
