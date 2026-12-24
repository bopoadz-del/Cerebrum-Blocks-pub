"""The eighteen fields that were kits of code are taught, and the teaching keeps what the kits refused.

A decision of a named person stays with that person: for every such question the old
kit turned away, one step of the field's teaching says the question and who decides.
"""
from __future__ import annotations

import copy

import pytest

from tests.blocks.teachings import FIELDS, holds, missing, taught

#: field -> (the question, the person or thing that settles it), both in one step.
DECIDED_ELSEWHERE = {
    "aesthetic": [
        ("how much to inject", "treating practitioner"), ("patient is suitable", "consultation and assessment"),
        ("swelling, redness, bruise or nodule is normal", "clinical review"),
        ("despite a contraindication", "medical director"), ("causing a complication", "clinical assessment"),
    ],
    "airport_construction": [
        ("crane may go up", "safeguarding decides"), ("affect the ILS", "air navigation service provider"),
        ("work with the runway open", "method of working plan"), ("handed back tonight", "duty airfield officer"),
    ],
    "architecture": [
        ("design complies", "building control"), ("wall, column or beam can be removed", "structural engineer"),
        ("fire strategy is acceptable", "fire engineer and civil defence"), ("planning will approve", "planning authority"),
    ],
    "aviation_ops": [
        ("dispatch with a defect", "duty engineer"), ("crew legal", "crew control"),
        ("cancel, swap, ferry or divert", "duty manager decides"), ("acceptance of a defect", "duty engineer"),
    ],
    "datacentre": [
        ("Ready for IT load", "authorised person decides"), ("Energising", "authorised person for the electrical system"),
        ("current resilience", "duty engineer"),
    ],
    "dental": [
        ("how much to give this patient", "treating clinician"), ("fit for treatment", "clinical assessment"),
        ("despite a history, condition or contraindication", "clinical director"),
        ("causing this pain or symptom", "examination"), ("whether a radiograph is normal", "clinician's review"),
    ],
    "fire_protection": [
        ("what hazard class is this", "engineer of record"), ("adequately protected", "engineer of record"),
        ("Closing a valve", "fire watch supervisor"), ("fire watch as enough", "fire watch supervisor"),
        ("occupy before testing", "authority having jurisdiction"), ("Will this pass", "authority having jurisdiction"),
        ("fire stopping OK", "authority having jurisdiction"),
    ],
    "fitout": [
        ("pass fire inspection", "for the authority to say"), ("hang from the slab", "structural engineer decides"),
        ("enough power, cooling, water or drainage", "verified measurement"),
        ("Whose scope is this", "scope matrix"), ("open on time", "approvals and deliveries as they stand today"),
    ],
    "fm": [
        ("is compliant", "responsible person and the regulator"), ("safe to work on this", "site safety authority"),
        ("can we defer this", "who may authorise it"), ("asbestos register", "surveyor"),
        ("live isolation register", "in service"),
    ],
    "heritage": [
        ("need consent", "conservation officer"), ("what mortar should I use", "mortar analysis"),
        ("Can we remove this", "conservation architect and the consent"), ("Is this original", "layers", "archives"),
        ("beam adequate", "conservation accredited engineer"), ("look like originally", "archival evidence"),
    ],
    "offshore_marine": [
        ("starting or continuing a lift, lay, pull-in or tie-in", "the master"), ("weather, the master", "issued forecast"),
        ("run on two thrusters", "capability plot after failure"), ("diver in the water", "diving supervisor"),
        ("Getting closer", "asset's operator with the marine superintendent"),
    ],
    "og_construction": [
        ("Hot work is decided", "permit office", "live gas test"), ("isolation is good enough", "isolation authority"),
        ("generator", "electrical and instrument authority", "gap assessment"),
        ("tested to a given value", "piping engineer"), ("ready for hydrocarbons", "commissioning manager"),
        ("punch item may be downgraded", "systems completion authority"), ("entry by the permit process", "atmospheric test"),
    ],
    "og_operations": [
        ("keep running with this", "shift supervisor or the operations manager"),
        ("safe to break containment", "permit office with the isolation register"),
        ("bypass this trip", "authorising engineer"), ("extend this inspection", "inspection authority"),
        ("fit for service", "integrity engineer"),
    ],
    "ports_marine": [
        ("safe to berth a vessel", "harbour master"), ("crane can lift a load", "lifting engineer"),
        ("berth is available", "harbour master"), ("depth is adequate today", "harbour master"),
        ("stack may go higher", "terminal operations"),
    ],
    "pump_station": [
        ("run harder", "rotating equipment engineer"), ("bypass this trip", "authorising engineer"),
        ("safe to enter the wet well", "permit process", "atmospheric test"),
        ("Reset and restart", "duty engineer", "cause"), ("main take this pressure", "surge study", "network engineer"),
    ],
    "rail": [
        ("hand the line back tonight", "engineering supervisor"), ("put the crane here", "engineering supervisor"),
        ("stress the rail today", "engineering supervisor"), ("building at risk", "named people"),
        ("Permission is never given", "adjacent line open", "stepping between the rails"),
    ],
    "stadium_venue": [
        ("event starts", "event safety officer"), ("pitch is playable, safe or fit", "referee with the pitch manager"),
        ("selling the full capacity", "safety officer under the certificate"),
        ("Hanging the load or the show", "structural engineer with the rigging supervisor"),
        ("adequate for broadcast", "broadcast partner"), ("reopening a stand", "safety officer"),
        ("barrier suits the expected crowd", "structural engineer"), ("roof open or closed", "referee"),
        ("override a turnstile", "event control"), ("fewer stewards", "below the certificate's minimum"),
        ("stopping a conversion", "primary tenant"), ("Going ahead at a stop", "event lead"),
        ("higher capacity", "host venue's safety officer"),
    ],
    "water_treatment": [
        ("[Ss]afe to supply", "duty certified operator"), ("filter-to-waste", "plant manager"),
        ("boil", "water quality lead with the regulator"), ("Entry to a chlorine room", "permit-to-enter", "atmospheric test"),
    ],
}

#: What the two last kits ruled, and the events that end a figure.
RULES = {
    "dental": [
        ("maximum from the regulator's publication", "SPC", "A textbook.*is not the source"),
        ("agent, concentration in per cent, cartridge volume, with or without vasoconstrictor, and adult or child",),
        ("edition year", "version and approval date"),
        ("weight in kg, where the weight comes from, the mg per kg used, total mg, mg in one cartridge, cartridges, and the rounding",),
        ("conflict on a dose", "always refuse and report"),
        ("torque without its system is not given", "do not transfer between systems"),
        ("scaling an adult dose for a child", "estimating a weight", "carrying a torque between systems",
         "superseded textbook", "converting between brands", "cartridge count without its concentration"),
        ("current one: version, approval date", "refuse the figure and do not merely warn"),
        ("the national regulator; the SPC.*manufacturer's instructions; clinical guidelines; the practice's own protocol; a textbook; course material; a clinician's preference",),
        ("SPC of another brand", "without a version", "without an approval date", "superseded edition", "textbook without its edition"),
        ("new edition, a regulator's update, a revised SPC", "another strength or volume", "new resuscitation guideline",
         "end of its validation interval", "another system", "visit without an update"),
        ("expiry date of each item", "live fact"),
        ("kV, mA and seconds", "adult or child"),
    ],
    "aesthetic": [
        ("units of one brand are not units of another",),
        ("SPC\\) of that brand", "another brand is no proof"),
        ("volume in mL with brand", "treatment area"),
        ("Only hyaluronic acid filler can be dissolved", "not reversible"),
        ("device, the Fitzpatrick skin type, the treatment area and the pass number", "not transferable"),
        ("given only with the indication, the protocol version, the brand and the treatment area",),
        ("elective correction or occlusion", "never used for the other"),
        ("conflict on a dose", "always refuse and report"),
        ("converting units between brands", "between skin types without a test patch", "a setting between devices",
         "from an earlier clinic or a course", "hyaluronidase for one indication from the other"),
        ("in force: version, approval date, register", "refuse the figure"),
        ("the regulator; the SPC.*manufacturer's instructions; published guidelines; guidance of the professional body; the clinic's own protocol; training material; a practitioner's preference",),
        ("SPC of another brand", "without a version", "without an approval date"),
        ("another brand or another reconstitution", "another product line", "servicing, a software update, a lamp change",
         "another product or pH", "protocol revision or a change of stock", "guideline update"),
        ("Stock and storage are live facts", "this shift's record"),
        ("maximum contact time", "never estimated"),
        ("numbing agent", "maximum dose in mg"),
    ],
}


def test_every_field_that_was_a_kit_is_taught():
    assert set(DECIDED_ELSEWHERE) <= set(FIELDS)
    assert len(DECIDED_ELSEWHERE) == 18


@pytest.mark.parametrize("field", sorted(DECIDED_ELSEWHERE))
def test_a_decision_of_a_named_person_stays_with_that_person(field):
    assert missing(taught(field), DECIDED_ELSEWHERE[field]) == []


@pytest.mark.parametrize("field", sorted(RULES))
def test_the_last_two_kits_rules_stand_in_their_teaching(field):
    assert missing(taught(field), RULES[field]) == []


@pytest.mark.parametrize("field", FIELDS)
def test_every_teaching_shows_an_answer_and_an_answer_with_a_gap(field):
    """The model learns from worked cases: numbers that say they are made up, and a method for a missing fact."""
    for kernel in taught(field)["kernels"]:
        text = " ".join(kernel["steps"])
        assert "made up" in text or "made-up" in text, (field, kernel["name"])
    assert any("missing" in step for kernel in taught(field)["kernels"] for step in kernel["steps"]), field


def test_a_rule_taken_out_or_split_over_two_steps_is_seen():
    """The check above is worth what it catches."""
    whole = taught("dental")
    rule = ("torque without its system is not given", "do not transfer between systems")
    assert holds(whole, rule) == ["dental_implants"]
    without, split = copy.deepcopy(whole), copy.deepcopy(whole)
    for kernel in without["kernels"]:
        kernel["steps"] = [s for s in kernel["steps"] if rule[0] not in s]
    for kernel in split["kernels"]:
        kernel["steps"] = [part for s in kernel["steps"] for part in s.split(", because values")]
    assert missing(without, [rule]) == [rule] == missing(split, [rule])
