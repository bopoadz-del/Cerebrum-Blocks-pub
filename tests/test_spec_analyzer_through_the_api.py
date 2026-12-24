"""POST /execute: a request that names a file by its path gets nothing of it, in the input, in the params or in both."""

from __future__ import annotations

import fitz
import pytest
from fastapi.testclient import TestClient

from app.dependencies import auth_manager
from app.main import app


@pytest.mark.parametrize("where", ["input", "params", "both", "bare"])
def test_a_request_names_no_file(tmp_path, monkeypatch, where):
    path = tmp_path / "another_customers.pdf"
    doc = fitz.open()
    doc.new_page().insert_text((50, 60), "The secret strength is 77 MPa to ACI 318.")
    doc.save(path)
    given = {"input": ({"file_path": str(path)}, {}), "params": ({}, {"file_path": str(path)}), "both": ({"file_path": str(path)},) * 2, "bare": (str(path), {})}[where]
    monkeypatch.setenv("CEREBRUM_API_KEY_YARD", "yard-key-0001")
    auth_manager.reload()
    client = TestClient(app, headers={"Authorization": "Bearer yard-key-0001"})
    body = client.post("/execute", json={"block": "spec_analyzer", "input": given[0], "params": given[1]})
    assert body.status_code == 200 if where == "bare" else body.status_code == 403 and "the program's to say" in body.text, body.text  # bare, it is read as a text
    body = body.text
    assert "77" not in body.replace(str(path), "") and "secret strength" not in body and "ACI 318" not in body


def test_a_request_gives_the_text_and_gets_its_facts():
    client = TestClient(app, headers={"Authorization": "Bearer cb_dev_key"})
    out = client.post("/execute", json={"block": "spec_analyzer", "input": {"text": "Grade 40 bars are not to be used."}}).json()["result"]
    assert (out["facts"][0]["value"], out["facts"][0]["sentence"], out["facts"][0]["words_that_decide"]) == ("40", "Grade 40 bars are not to be used.", ["are not"])
