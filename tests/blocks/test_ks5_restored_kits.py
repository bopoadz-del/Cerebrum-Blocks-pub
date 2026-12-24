"""Six fields whose hand-written gates were first made kits (K-S5) and are now taught.

What those gates enforced must not be lost a second time: each rule below was a record of
the field's kit, and stands in one step of its teaching.
"""
from __future__ import annotations

import pytest

from tests.blocks.teachings import missing, taught

RULES = {
    "datacentre": [
        ("building management system", "manual log", "two live sources are needed together"),
        ("one hour", "unknown", "do not offer the design figure"),
        ("control sequence", "ends the result for current use"),
        ("sister hall", "not evidence here"),
        ("design, installed, available, or available after redundancy",),
        ("below 1 is impossible",),
    ],
    "fire_protection": [
        ("hazard class", "who determined that class", "code edition", "design area basis"),
        ("Most remote and most demanding are different things",),
        ("older than 15 minutes is out of date",),
        ("rating belongs to a tested assembly",),
        ("current flow test for this building",),
        ("Do not carry the answer to another building",),
        ("0.02 to 1.5 gpm/ft2", "not a design limit"),
        ("above 4 hours", "not a limit"),
    ],
    "offshore_marine": [
        ("Look for a band, not a limit", "same analysis and revision"),
        ("static or dynamic", "overbend, sagbend, touchdown"),
        ("S-lay limit is not a J-lay limit",),
        ("kips", "do not use it"),
        ("Never carry a figure from another spread, from a sister vessel",),
        ("stinger", "out of date"),
    ],
    "og_operations": [
        ("which pressure: design, maximum allowable working", "test, or operating"),
        ("certified design dossier", "not proof of it"),
        ("in service now, from the override and isolation registers",),
        ("averaging time always", "TWA", "STEL", "ceiling"),
        ("sister asset",),
        ("Do not stretch a remaining life beyond the last inspection",),
    ],
    "rail": [
        ("usable only with its tier and its line speed",),
        ("the route, the date it was verified, the method used, and whether the track was disturbed since",),
        ("What applies now is also a live fact", "manual log"),
        ("Do not blend limits",),
        ("read the column heading|Read the column heading",),
    ],
    "water_treatment": [
        ("regulation, the permit and the averaging basis",),
        ("different limits, do not choose", "Report both"),
        ("theoretical detention, T10 from a baffling factor, or T10 from a tracer study",),
        ("as product or as active ingredient",),
        ("analyser was working and in calibration", "unknown"),
        ("another plant or train is not used",),
    ],
}


@pytest.mark.parametrize("field", sorted(RULES))
def test_the_fields_rules_stand_in_its_teaching(field):
    assert missing(taught(field), RULES[field]) == []


@pytest.mark.parametrize("field", sorted(RULES))
def test_a_live_state_that_cannot_be_read_is_unknown_and_not_the_design_figure(field):
    """The fault all six gates were built for: yesterday's paper given as today's state."""
    steps = [s for k in taught(field)["kernels"] for s in k["steps"]]
    assert any(word in s for s in steps for word in ("unknown", "not known", "out of date", "you do not know"))
