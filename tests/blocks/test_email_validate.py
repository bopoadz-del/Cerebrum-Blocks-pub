"""Email block — validate_address bad-input guard + real validation."""
from __future__ import annotations

import asyncio
import os

os.environ.setdefault("ENV", "test")

from app.blocks.email import EmailBlock


def _b():
    return EmailBlock(hal_block=None, config={})


def _run(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------------------
# Bad input: validate_address called re.match(pattern, email) with no guard,
# so a missing field (None) or a non-string raised TypeError.
# ---------------------------------------------------------------------------

def test_missing_email_refused_not_crash():
    r = _run(_b().process({"action": "validate_address"}))
    assert r.get("valid") is False and "error" in r


def test_non_string_email_refused_not_crash():
    r = _run(_b().process({"action": "validate_address", "email": 123}))
    assert r.get("valid") is False and "error" in r


def test_blank_email_refused():
    r = _run(_b().process({"action": "validate_address", "email": "   "}))
    assert r.get("valid") is False and "error" in r


def test_valid_address_accepted():
    r = _run(_b().process({"action": "validate_address", "email": "a@b.com"}))
    assert r["valid"] is True and r["normalized"] == "a@b.com"


def test_malformed_address_is_invalid_not_error():
    r = _run(_b().process({"action": "validate_address", "email": "not-an-email"}))
    assert r["valid"] is False and "error" not in r
