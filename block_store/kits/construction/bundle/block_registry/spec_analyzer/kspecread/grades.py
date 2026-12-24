"""What a grade or a standard means, for the ones that are known here; the rest stay as written.

A label is only answered with the strength its own standard gives it. "C30" and "M30" alone do not say all: C30 is the
cylinder strength of C30/37 in EN 206 and was the cube strength in older British use, and an M grade is a cube strength.
Standard library only.
"""

from __future__ import annotations

import re
from typing import Any

# Concrete grades — characteristic compressive strength in MPa.
# Sources: EN 206 (C-classes), BS 8500 (UK), ACI 318 (US f'c values).
# Format: grade label → {"fck_mpa": <cylinder>, "fcu_mpa": <cube>, "system": "EN|US|UK"}
# For EN classes "C25/30", fck=25 (cylinder), fcu=30 (cube).
CONCRETE_GRADES: dict[str, dict[str, Any]] = {
    # EN 206 cylinder/cube classes
    "C12/15": {"fck_mpa": 12, "fcu_mpa": 15, "system": "EN"},
    "C16/20": {"fck_mpa": 16, "fcu_mpa": 20, "system": "EN"},
    "C20/25": {"fck_mpa": 20, "fcu_mpa": 25, "system": "EN"},
    "C25/30": {"fck_mpa": 25, "fcu_mpa": 30, "system": "EN"},
    "C30/37": {"fck_mpa": 30, "fcu_mpa": 37, "system": "EN"},
    "C35/45": {"fck_mpa": 35, "fcu_mpa": 45, "system": "EN"},
    "C40/50": {"fck_mpa": 40, "fcu_mpa": 50, "system": "EN"},
    "C45/55": {"fck_mpa": 45, "fcu_mpa": 55, "system": "EN"},
    "C50/60": {"fck_mpa": 50, "fcu_mpa": 60, "system": "EN"},
    "C55/67": {"fck_mpa": 55, "fcu_mpa": 67, "system": "EN"},
    "C60/75": {"fck_mpa": 60, "fcu_mpa": 75, "system": "EN"},
    "C70/85": {"fck_mpa": 70, "fcu_mpa": 85, "system": "EN"},
    "C80/95": {"fck_mpa": 80, "fcu_mpa": 95, "system": "EN"},
    # ACI / US: f'c in psi commonly stated as 3000, 4000, 5000 etc.
    "3000PSI": {"fck_mpa": 20.7, "fcu_mpa": None, "system": "US"},
    "4000PSI": {"fck_mpa": 27.6, "fcu_mpa": None, "system": "US"},
    "5000PSI": {"fck_mpa": 34.5, "fcu_mpa": None, "system": "US"},
    "6000PSI": {"fck_mpa": 41.4, "fcu_mpa": None, "system": "US"},
    "8000PSI": {"fck_mpa": 55.2, "fcu_mpa": None, "system": "US"},
}


# Rebar grades — characteristic yield strength in MPa.
REBAR_GRADES: dict[str, dict[str, Any]] = {
    # US (ASTM A615)
    "Grade 40":  {"fy_mpa": 280, "system": "US",  "standard": "ASTM A615"},
    "Grade 60":  {"fy_mpa": 420, "system": "US",  "standard": "ASTM A615"},
    "Grade 75":  {"fy_mpa": 520, "system": "US",  "standard": "ASTM A615"},
    "Grade 80":  {"fy_mpa": 550, "system": "US",  "standard": "ASTM A615"},
    "Grade 100": {"fy_mpa": 690, "system": "US",  "standard": "ASTM A1035"},
    # UK / EN (BS 4449)
    "B500A":     {"fy_mpa": 500, "system": "EN",  "standard": "BS 4449"},
    "B500B":     {"fy_mpa": 500, "system": "EN",  "standard": "BS 4449"},
    "B500C":     {"fy_mpa": 500, "system": "EN",  "standard": "BS 4449"},
    # India (IS 1786)
    "Fe415":     {"fy_mpa": 415, "system": "IS",  "standard": "IS 1786"},
    "Fe500":     {"fy_mpa": 500, "system": "IS",  "standard": "IS 1786"},
    "Fe550":     {"fy_mpa": 550, "system": "IS",  "standard": "IS 1786"},
}


# Structural steel grades — yield strength MPa.
STRUCTURAL_STEEL_GRADES: dict[str, dict[str, Any]] = {
    # ASTM
    "A36":     {"fy_mpa": 250, "fu_mpa": 400, "system": "US",  "standard": "ASTM A36"},
    "A572-50": {"fy_mpa": 345, "fu_mpa": 450, "system": "US",  "standard": "ASTM A572"},
    "A992":    {"fy_mpa": 345, "fu_mpa": 450, "system": "US",  "standard": "ASTM A992"},
    "A500-B":  {"fy_mpa": 290, "fu_mpa": 400, "system": "US",  "standard": "ASTM A500"},
    # EN 10025
    "S235":    {"fy_mpa": 235, "fu_mpa": 360, "system": "EN",  "standard": "EN 10025"},
    "S275":    {"fy_mpa": 275, "fu_mpa": 410, "system": "EN",  "standard": "EN 10025"},
    "S355":    {"fy_mpa": 355, "fu_mpa": 470, "system": "EN",  "standard": "EN 10025"},
    "S420":    {"fy_mpa": 420, "fu_mpa": 520, "system": "EN",  "standard": "EN 10025"},
    "S460":    {"fy_mpa": 460, "fu_mpa": 540, "system": "EN",  "standard": "EN 10025"},
}


# ─────────────────────────────────────────────────────────────────────────
# STANDARD → PURPOSE LOOKUP
# ─────────────────────────────────────────────────────────────────────────

# What each named standard actually covers. Used by spec_analyzer to give
# context beyond "we found a reference to ASTM A615".
STANDARDS_PURPOSE: dict[str, dict[str, Any]] = {
    # ASTM
    "ASTM A36":   {"covers": "Carbon structural steel", "system": "US", "category": "structural_steel"},
    "ASTM A615": {"covers": "Deformed and plain carbon-steel bars for concrete reinforcement", "system": "US", "category": "rebar"},
    "ASTM A706": {"covers": "Low-alloy steel deformed bars for concrete reinforcement (weldable)", "system": "US", "category": "rebar"},
    "ASTM A992": {"covers": "Structural steel shapes (wide-flange / W-shapes)", "system": "US", "category": "structural_steel"},
    "ASTM A325": {"covers": "Structural bolts, heat-treated", "system": "US", "category": "fasteners"},
    "ASTM A490": {"covers": "Structural bolts, high-strength heat-treated", "system": "US", "category": "fasteners"},
    "ASTM A500": {"covers": "Cold-formed welded structural tubing", "system": "US", "category": "structural_steel"},
    "ASTM C150": {"covers": "Portland cement", "system": "US", "category": "cement"},
    "ASTM C33":  {"covers": "Concrete aggregates", "system": "US", "category": "aggregates"},
    "ASTM C94":  {"covers": "Ready-mixed concrete", "system": "US", "category": "concrete"},
    # ACI
    "ACI 318":   {"covers": "Building code requirements for structural concrete", "system": "US", "category": "concrete_design"},
    "ACI 301":   {"covers": "Specifications for structural concrete", "system": "US", "category": "concrete"},
    "ACI 350":   {"covers": "Concrete environmental engineering structures (water-retaining)", "system": "US", "category": "concrete_design"},
    # BS / EN
    "BS 8500":   {"covers": "Concrete (complementary to BS EN 206)", "system": "UK", "category": "concrete"},
    "BS 4449":   {"covers": "Steel for the reinforcement of concrete (weldable)", "system": "UK", "category": "rebar"},
    "BS EN 206": {"covers": "Concrete specification, performance, production and conformity", "system": "EN", "category": "concrete"},
    "BS EN 1992": {"covers": "Eurocode 2 — Design of concrete structures", "system": "EN", "category": "concrete_design"},
    "BS EN 1993": {"covers": "Eurocode 3 — Design of steel structures", "system": "EN", "category": "structural_steel_design"},
    "BS EN 10025": {"covers": "Hot-rolled products of structural steels", "system": "EN", "category": "structural_steel"},
    # Indian Standards
    "IS 456":    {"covers": "Plain and reinforced concrete code of practice", "system": "IS", "category": "concrete_design"},
    "IS 1786":   {"covers": "High-strength deformed steel bars and wires for concrete reinforcement", "system": "IS", "category": "rebar"},
    "IS 800":    {"covers": "General construction in steel code of practice", "system": "IS", "category": "structural_steel_design"},
    # International / Other
    "IBC":       {"covers": "International Building Code", "system": "INTL", "category": "building_code"},
    "FIDIC":     {"covers": "Standard contract conditions for construction", "system": "INTL", "category": "contract"},
    "NEC":       {"covers": "New Engineering Contract suite", "system": "UK", "category": "contract"},
}


def lookup_grade(label: str) -> dict[str, Any] | None:
    """What the label means, with its kind (concrete, rebar, structural_steel); None when it is not known here."""
    key = re.sub(r"\s+", "", label or "").upper()
    for table, kind in ((CONCRETE_GRADES, "concrete"), (REBAR_GRADES, "rebar"), (STRUCTURAL_STEEL_GRADES, "structural_steel")):
        for name, info in table.items():
            if re.sub(r"\s+", "", name).upper() in (key, re.sub(r"(?<=^S\d{3})[A-Z].*$", "", key)):
                thick = {"note": "The yield strength of the thinnest plate; the standard gives less for thicker ones."} if name.startswith("S") else {}
                return {**info, "label": name, "kind": kind, **thick}
    short = re.fullmatch(r"C(\d{2,3})", key)
    if short:
        for name, info in CONCRETE_GRADES.items():
            if name.startswith(f"C{short.group(1)}/"):
                return {**info, "label": key, "kind": "concrete", "certain": False,
                        "note": f"Read as {name}. In older British use {key} is the cube strength: the project's own standard says which."}
    cube = re.fullmatch(r"M(\d{2,3})", key)
    if cube:
        return {"fcu_mpa": int(cube.group(1)), "fck_mpa": None, "system": "IS", "label": key, "kind": "concrete",
                "note": "The cube strength; the standard gives no cylinder strength for it."}
    return None


def lookup_standard(reference: str) -> dict[str, Any] | None:
    """What the standard covers, by its name without year and part ("BS EN 1992-1-1:2004" is BS EN 1992); None when it is
    not known here."""
    key = re.sub(r"\s+", " ", reference or "").strip().upper()
    key = re.sub(r"^(ASTM [A-Z]\d+)M?(?:/.*)?(?:-\d.*)?$", r"\1", key)
    while key:
        for name in (key, f"BS {key}" if key.startswith("EN ") else key):
            if name in STANDARDS_PURPOSE:
                return {**STANDARDS_PURPOSE[name], "reference": name}
        shorter = re.sub(r"(?:\s*\+.*|\(\d{4}\)|[-:\u2013]\d+[A-Z]*|(?<=^IBC)\s\d{4}|(?<=\d)[MR])$", "", key).strip()
        if shorter == key:
            return None
        key = shorter
    return None
