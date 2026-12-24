"""Rail AC4 and the data centre's chiller incident, as the two teachings hold them.

AC4: a tunnel face pressure applies only inside the chainage band of its own schedule. The
incident: a test result from before the pump sequence was changed was still being quoted.
Both were rules in code; the model now reads them as methods, and code only does the sums.
"""
from __future__ import annotations

import pytest

from tests.blocks.teachings import evaluate, holds, loaded, taught


@pytest.fixture(scope="module")
def made(tmp_path_factory):
    return loaded(tmp_path_factory.mktemp("rail"), "rail", "datacentre")


def test_a_face_pressure_holds_only_inside_its_own_chainage_band():
    rule = ("both ends of its chainage band", "lies between the two ends, ends included", "says nothing about the next")
    assert holds(taught("rail"), rule) == ["rail_tunnelling_and_ground_movement"]


@pytest.mark.parametrize("rule", [
    ("installation temperature record is not that proof", "Never infer one from the other"),
    ("Never take a clearance by scaling a drawing",),
    ("Do not carry a pressure over from a similar drive",),
    ("twist with no base is not usable at all",),
], ids=["stress-free temperature", "clearance", "face pressure", "twist"])
def test_the_four_inferences_that_are_never_made(rule):
    assert holds(taught("rail"), rule)


def test_a_test_result_ends_with_a_change_of_the_sequence_until_the_retest():
    datacentre = taught("datacentre")
    assert holds(datacentre, ("control sequence", "ends the result for current use", "later retest is what may be cited"))
    assert holds(datacentre, ("pump start sequence", "only the retest after the correction"))


def test_the_model_can_look_both_rules_up(made):
    """They are in the list of contents every turn is given, not only in a file."""
    names = {k["name"] for k in made.harness.kernels.index("anyone")}
    assert {"rail_tunnelling_and_ground_movement", "datacentre_what_was_tested", "datacentre_ride_through"} <= names


@pytest.mark.parametrize("possession, lost, expected", [(8, 2, 75), (8, 8, 0), (10, 1, 90)])
def test_the_share_of_a_possession_that_is_left_for_work(made, possession, lost, expected):
    assert evaluate(made, "rail_effective_possession_pct", {"possession_h": possession, "time_lost_h": lost}) == pytest.approx(expected)


@pytest.mark.parametrize("installed, reserved, load, expected", [(1500, 500, 700, 300), (1000, 500, 700, -200)])
def test_a_unit_taken_out_shows_in_what_is_left_after_redundancy(made, installed, reserved, load, expected):
    given = {"installed_capacity": installed, "redundancy_reserved": reserved, "measured_load": load}
    assert evaluate(made, "datacentre_available_after_redundancy", given) == pytest.approx(expected)
