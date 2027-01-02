"""Payload-asserting tests for the dispatch_matching block.

Assertions target matching payloads (candidate ranking, component scores,
capacity guards, exclusive assignment, timeout lifecycle) so a control-
delete gut of process() turns them red.
"""

import pytest

from app.blocks.dispatch_matching import DispatchMatchingBlock


def make_block():
    return DispatchMatchingBlock()


async def _register(block):
    await block.process(
        {"worker_id": "w1", "skills": ["driving", "heavy"], "capacity": 2, "reputation": 0.9, "location": {"lat": 1, "lng": 1}},
        params={"operation": "register_worker"},
    )
    await block.process(
        {"worker_id": "w2", "skills": ["walking"], "capacity": 1, "reputation": 0.3, "location": {"lat": 1, "lng": 1}},
        params={"operation": "register_worker"},
    )
    await block.process(
        {"job_id": "j1", "required_skills": ["driving"], "distance_km": 2.0},
        params={"operation": "register_job"},
    )


async def test_match_ranks_by_skill_distance_load_reputation():
    block = make_block()
    await _register(block)
    result = await block.process({"job_id": "j1"}, params={"operation": "match"})
    assert result["status"] == "success"
    assert result["count"] == 2
    assert result["candidates"][0]["worker_id"] == "w1"
    assert result["candidates"][0]["score"] > result["candidates"][1]["score"]
    comp = result["candidates"][0]["components"]
    assert comp["skills"] == 1.0  # w1 has the required skill
    assert comp["distance"] > 0.9  # 2 km of 30 km max
    assert comp["load"] == 1.0  # no load yet
    assert comp["reputation"] == 0.9


async def test_assign_accept_and_reject_lifecycle():
    block = make_block()
    await _register(block)
    assigned = await block.process(
        {"job_id": "j1", "worker_id": "w1", "step": 10},
        params={"operation": "assign"},
    )
    assert assigned["status"] == "success"
    assert assigned["state"] == "assigned"

    accepted = await block.process(
        {"job_id": "j1", "worker_id": "w1", "step": 20},
        params={"operation": "accept"},
    )
    assert accepted["status"] == "success"
    assert accepted["state"] == "accepted"

    # Second job assignment respects capacity guard on load (capacity 2, load 1 -> ok)
    await block.process(
        {"job_id": "j2", "required_skills": ["driving"]},
        params={"operation": "register_job"},
    )
    ok = await block.process(
        {"job_id": "j2", "worker_id": "w1", "step": 5},
        params={"operation": "assign"},
    )
    assert ok["status"] == "success"


async def test_accept_timeout_reopens_job():
    block = make_block()
    await _register(block)
    await block.process(
        {"job_id": "j1", "worker_id": "w1", "step": 0},
        params={"operation": "assign"},
    )
    late = await block.process(
        {"job_id": "j1", "worker_id": "w1", "step": 99},  # > 50-step timeout
        params={"operation": "accept"},
    )
    assert late["status"] == "error"
    assert late["error"] == "accept_timeout_expired"
    assert late["state"] == "open"


async def test_wrong_worker_cannot_respond():
    block = make_block()
    await _register(block)
    await block.process(
        {"job_id": "j1", "worker_id": "w1", "step": 0},
        params={"operation": "assign"},
    )
    intruder = await block.process(
        {"job_id": "j1", "worker_id": "w2", "step": 1},
        params={"operation": "accept"},
    )
    assert intruder["status"] == "error"
    assert intruder["error"] == "job_assigned_to_other_worker"


async def test_capacity_saturation_is_refused():
    block = make_block()
    await block.process(
        {"worker_id": "w3", "skills": ["driving"], "capacity": 1, "reputation": 0.5},
        params={"operation": "register_worker"},
    )
    await block.process(
        {"job_id": "j3", "required_skills": ["driving"]},
        params={"operation": "register_job"},
    )
    await block.process(
        {"job_id": "j4", "required_skills": ["driving"]},
        params={"operation": "register_job"},
    )
    first = await block.process({"job_id": "j3", "worker_id": "w3"}, params={"operation": "assign"})
    assert first["status"] == "success"
    second = await block.process({"job_id": "j4", "worker_id": "w3"}, params={"operation": "assign"})
    assert second["status"] == "error"
    assert second["error"] == "worker_at_capacity"


async def test_inactive_worker_never_matches():
    block = make_block()
    await block.process(
        {"worker_id": "w4", "skills": ["driving"], "active": False},
        params={"operation": "register_worker"},
    )
    await block.process(
        {"job_id": "j5", "required_skills": ["driving"]},
        params={"operation": "register_job"},
    )
    result = await block.process({"job_id": "j5"}, params={"operation": "match"})
    assert result["count"] == 0


async def test_missing_ids_and_unknown_operation():
    block = make_block()
    ghost_job = await block.process({"job_id": "ghost"}, params={"operation": "match"})
    assert ghost_job["status"] == "error"
    assert ghost_job["error"] == "job_not_found"

    missing = await block.process({}, params={"operation": "assign"})
    assert missing["status"] == "error"
    assert "missing_required_input" in missing["error"]

    unknown = await block.process({}, params={"operation": "teleport"})
    assert unknown["status"] == "error"
    assert "match" in unknown["available_operations"]


WORLDS = [
    {"near": "rider-n", "far": "rider-f", "job": "parcel-1", "next": "parcel-2", "skill": "bike",
     "at": {"lat": 25.2048, "lng": 55.2708}, "near_at": {"lat": 25.2100, "lng": 55.2750}, "far_at": {"lat": 25.3000, "lng": 55.4000}},
    {"near": "fitter-a", "far": "fitter-b", "job": "boiler-9", "next": "boiler-10", "skill": "gas",
     "at": {"lat": 51.5074, "lng": -0.1278}, "near_at": {"lat": 51.5000, "lng": -0.1200}, "far_at": {"lat": 51.6500, "lng": -0.3000}},
]


async def _world(block, world, **job):
    for worker in ("near", "far"):
        await block.process({"worker_id": world[worker], "skills": [world["skill"]], "capacity": 1, "reputation": 0.5,
                             "location": world[f"{worker}_at"]}, params={"operation": "register_worker"})
    for job_id in (world["job"], world["next"]):
        await block.process({"job_id": job_id, "required_skills": [world["skill"]], "location": world["at"], **job},
                            params={"operation": "register_job"})


@pytest.mark.parametrize("world", WORLDS)
async def test_a_nearer_worker_scores_higher(world):
    block = make_block()
    await _world(block, world)
    found = await block.process({"job_id": world["job"]}, params={"operation": "match"})
    near, far = found["candidates"]
    assert (near["worker_id"], far["worker_id"]) == (world["near"], world["far"]), found
    assert near["score"] > far["score"] and near["components"]["distance"] > far["components"]["distance"]
    assert 0 < near["distance_km"] < far["distance_km"] and near["distance_from"] == "the worker's and the job's locations"


@pytest.mark.parametrize("world", WORLDS)
async def test_a_distance_nobody_gave_is_not_next_door(world):
    block = make_block()
    for worker in ("near", "far"):
        await block.process({"worker_id": world[worker], "skills": [world["skill"]]}, params={"operation": "register_worker"})
    await block.process({"job_id": world["job"], "required_skills": [world["skill"]]}, params={"operation": "register_job"})
    found = await block.process({"job_id": world["job"]}, params={"operation": "match"})
    assert [(c["components"]["distance"], c["distance_km"]) for c in found["candidates"]] == [(0.0, None), (0.0, None)]
    assert found["candidates"][0]["distance_from"].startswith("not given")


@pytest.mark.parametrize("world", WORLDS)
@pytest.mark.parametrize("where", [{"lat": 91, "lng": 0}, {"lat": "north", "lng": 0}, {"lat": True, "lng": 0}])
async def test_a_location_that_is_no_place_is_refused(world, where):
    block = make_block()
    refused = await block.process({"worker_id": world["near"], "location": where}, params={"operation": "register_worker"})
    assert refused["status"] == "error" and "lat from -90 to 90" in refused["error"], refused
    refused = await block.process({"job_id": world["job"], "location": where}, params={"operation": "register_job"})
    assert refused["status"] == "error" and "lat from -90 to 90" in refused["error"], refused


async def _accepted(block, world):
    await _world(block, world)
    await block.process({"job_id": world["job"], "worker_id": world["near"], "step": 1}, params={"operation": "assign"})
    await block.process({"job_id": world["job"], "worker_id": world["near"], "step": 2}, params={"operation": "accept"})
    full = await block.process({"job_id": world["next"], "worker_id": world["near"]}, params={"operation": "assign"})
    assert full["error"] == "worker_at_capacity", full


@pytest.mark.parametrize("world", WORLDS)
async def test_a_worker_of_capacity_one_gets_a_second_job_after_completing_the_first(world):
    block = make_block()
    await _accepted(block, world)
    done = await block.process({"job_id": world["job"], "worker_id": world["near"]}, params={"operation": "complete"})
    assert (done["status"], done["state"], done["worker_id"]) == ("success", "completed", world["near"]), done
    second = await block.process({"job_id": world["next"], "worker_id": world["near"]}, params={"operation": "assign"})
    assert second["state"] == "assigned", second
    again = await block.process({"job_id": world["job"], "worker_id": world["near"]}, params={"operation": "complete"})
    assert again["error"] == "job_already_completed"


@pytest.mark.parametrize("world", WORLDS)
async def test_a_cancelled_job_frees_its_worker(world):
    block = make_block()
    await _accepted(block, world)
    cancelled = await block.process({"job_id": world["job"]}, params={"operation": "cancel"})
    assert cancelled["state"] == "cancelled", cancelled
    found = await block.process({"job_id": world["next"]}, params={"operation": "match"})
    assert world["near"] in [c["worker_id"] for c in found["candidates"]]
    assert (await block.process({"job_id": world["job"]}, params={"operation": "release"}))["error"] == "job_already_cancelled"


@pytest.mark.parametrize("world", WORLDS)
async def test_only_the_worker_who_accepted_completes_and_only_once_accepted(world):
    block = make_block()
    await _world(block, world)
    await block.process({"job_id": world["job"], "worker_id": world["near"], "step": 1}, params={"operation": "assign"})
    early = await block.process({"job_id": world["job"], "worker_id": world["near"]}, params={"operation": "complete"})
    assert early["error"] == "job_not_accepted: assigned", early
    await block.process({"job_id": world["job"], "worker_id": world["near"], "step": 2}, params={"operation": "accept"})
    other = await block.process({"job_id": world["job"], "worker_id": world["far"]}, params={"operation": "complete"})
    assert other["error"] == "job_assigned_to_other_worker", other


# What a certifier found taken as good (2 Jan): each is refused, or said as it stands.
@pytest.mark.parametrize("world", WORLDS)
@pytest.mark.parametrize("where", [{"lat": 40.4168, "lon": -3.7038}, "Calle Mayor 1", [40.4168, -3.7038], {"lat": 40.4168}, 7])
async def test_a_location_in_another_form_is_refused_for_a_worker_and_for_a_job(world, where):
    block = make_block()
    worker = await block.process({"worker_id": world["near"], "location": where}, params={"operation": "register_worker"})
    job = await block.process({"job_id": world["job"], "location": where}, params={"operation": "register_job"})
    for refused, whose in ((worker, "the worker's"), (job, "the job's")):
        assert refused["status"] == "error" and refused["error"] == f'{whose} location must be given as {{"lat": ..., "lng": ...}}'
    assert block.workers == {} and block.jobs == {}


@pytest.mark.parametrize("world", WORLDS)
@pytest.mark.parametrize("step", ["tomorrow", {"a": 1}, 1.5, True, -1])
async def test_a_step_that_is_no_whole_number_is_refused_and_holds_no_slot(world, step):
    block = make_block()
    await _world(block, world)
    refused = await block.process({"job_id": world["job"], "worker_id": world["near"], "step": step}, params={"operation": "assign"})
    assert refused["status"] == "error" and refused["error"] == "step must be a whole number, 0 or more"
    assert block.jobs[world["job"]]["state"] == "open" and block.jobs[world["job"]]["worker_id"] is None
    # The job is still there to be assigned, and answered, with steps that are numbers.
    assert (await block.process({"job_id": world["job"], "worker_id": world["near"], "step": 4}, params={"operation": "assign"}))["status"] == "success"
    again = await block.process({"job_id": world["job"], "worker_id": world["near"], "step": step}, params={"operation": "accept"})
    assert again["status"] == "error" and again["error"] == "step must be a whole number, 0 or more"
    early = await block.process({"job_id": world["job"], "worker_id": world["near"], "step": 3}, params={"operation": "accept"})
    assert early["status"] == "error" and early["error"] == "step 3 is before step 4, at which the job was assigned"
    assert (await block.process({"job_id": world["job"], "worker_id": world["near"], "step": 5}, params={"operation": "accept"}))["state"] == "accepted"


@pytest.mark.parametrize("world", WORLDS)
@pytest.mark.parametrize("end", ["complete", "cancel"])
async def test_a_job_registered_again_after_it_ended_says_how_it_stands(world, end):
    block = make_block()
    await _world(block, world)
    for operation in ("assign", "accept", end):
        assert (await block.process({"job_id": world["job"], "worker_id": world["near"]}, params={"operation": operation}))["status"] == "success"
    again = await block.process({"job_id": world["job"], "required_skills": [world["skill"]], "location": world["at"]}, params={"operation": "register_job"})
    state = (await block.process({"job_id": world["job"]}, params={"operation": "status"}))["state"]
    assert again["idempotent"] is True and again["state"] == state and state in ("completed", "cancelled")


@pytest.mark.parametrize("name, operation", [("worker_id", "register_worker"), ("job_id", "register_job")])
@pytest.mark.parametrize("given", [["w"], {"id": 1}, True, 2.5])
async def test_an_id_that_cannot_be_kept_is_refused_in_words(name, operation, given):
    block = make_block()
    refused = await block.process({name: given}, params={"operation": operation})
    assert refused["status"] == "error" and refused["error"] == f"{name} must be a text or a whole number"
    assert block.workers == {} and block.jobs == {}


@pytest.mark.parametrize("world", WORLDS)
async def test_a_capacity_too_large_to_hold_is_refused_in_words(world):
    block = make_block()
    refused = await block.process({"worker_id": world["near"], "capacity": 10 ** 400}, params={"operation": "register_worker"})
    assert refused["status"] == "error" and refused["error"] == "capacity must be a number, 1 or more"


def test_the_card_offers_every_operation_the_block_takes():
    import json
    from pathlib import Path

    card = json.loads((Path(__file__).resolve().parents[2] / "block_registry" / "dispatch_matching" / "block.json").read_text(encoding="utf-8"))
    lists = [entry["options"] for part in ("inputs", "ui_schema") for entry in card.get(part, []) if isinstance(entry, dict) and entry.get("name") == "operation" and "options" in entry]
    assert len(lists) == 2 and all({"complete", "cancel"} <= set(one) for one in lists) and lists[0] == lists[1]


@pytest.mark.parametrize("world", WORLDS)
@pytest.mark.parametrize("where", [{"lat": 10 ** 400, "lng": 1}, {"lat": 1, "lng": 10 ** 400}, {"lat": "24.7", "lng": "46.6"}, {"lat": 24.7, "lng": "46.6"}])
async def test_a_place_too_large_to_hold_or_given_as_text_is_refused_in_words(world, where):
    block = make_block()
    for given, operation, whose in (({"worker_id": world["near"]}, "register_worker", "the worker's"), ({"job_id": world["job"]}, "register_job", "the job's")):
        refused = await block.process({**given, "location": where}, params={"operation": operation})
        assert refused["status"] == "error" and refused["error"] == f"{whose} location must give lat from -90 to 90 and lng from -180 to 180"
    assert block.workers == {} and block.jobs == {}


@pytest.mark.parametrize("name, operation, given, said", [
    ("capacity", "register_worker", "3", "capacity must be a number, 1 or more"),
    ("capacity", "register_worker", " 4 ", "capacity must be a number, 1 or more"),
    ("reputation", "register_worker", "0.9", "reputation must be a number, 0 or more, up to 1"),
    ("distance_km", "register_job", "5", "distance_km must be a number, 0 or more"),
])
async def test_a_text_that_looks_like_a_number_is_not_taken_for_one(name, operation, given, said):
    block = make_block()
    refused = await block.process({"worker_id": "w", "job_id": "j", name: given}, params={"operation": operation})
    assert refused["status"] == "error" and refused["error"] == said and block.workers == {} and block.jobs == {}


@pytest.mark.parametrize("world", WORLDS)
@pytest.mark.parametrize("distance", [0, 0.0, 7.5])
async def test_a_distance_said_later_for_a_job_registered_without_one_is_refused_not_dropped(world, distance):
    block = make_block()
    assert (await block.process({"job_id": world["job"]}, params={"operation": "register_job"}))["status"] == "success"
    again = await block.process({"job_id": world["job"], "distance_km": distance}, params={"operation": "register_job"})
    assert again["status"] == "error" and "registered already with another distance_km; nothing was changed" in again["error"]
    # Said the first time, a distance of 0 is a distance, and saying it again changes nothing.
    assert (await block.process({"job_id": world["next"], "distance_km": 0}, params={"operation": "register_job"}))["status"] == "success"
    same = await block.process({"job_id": world["next"], "distance_km": 0}, params={"operation": "register_job"})
    assert same["status"] == "success" and same["idempotent"] is True


@pytest.mark.parametrize("world", WORLDS)
@pytest.mark.parametrize("operation, said", [("accept", "job_not_assigned: open"), ("reject", "job_not_assigned: open"), ("complete", "job_not_accepted: open")])
async def test_an_answer_for_a_job_nobody_was_given_says_so(world, operation, said):
    block = make_block()
    await _world(block, world)
    refused = await block.process({"job_id": world["job"], "worker_id": world["near"]}, params={"operation": operation})
    assert refused["status"] == "error" and refused["error"] == said
