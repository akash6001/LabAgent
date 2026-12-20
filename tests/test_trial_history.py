"""All history responses are in memory. No robot or live viewer required."""

import json

import httpx
import pytest

from labagent.arm import ArmError
from labagent.trial_history import fetch_jobs, grade_pick, viewer_attempt

SESSION = {"id": "session", "robot_id": "robot"}


def match(run_id, at=11, **fields):
    return {
        "session_id": SESSION["id"],
        "robot_id": SESSION["robot_id"],
        "run_id": run_id,
        "submitted_unix_nano": str(at),
        **fields,
    }


def trace(job, *, state="completed", kind="move", accepted=12):
    record = {
        "command_id": "command",
        "command": {"kind": kind},
        "accepted_unix_nano": str(accepted),
        "phase": {
            "kind": "finished",
            "completion": {"outcome": "completed", "detail": "private"},
            "achieved": {"position": [0.112, -0.05, 0.09], "joints": [0, 0, 0, 0, -0.4]},
        },
    }
    return {
        "run_id": job["run_id"],
        "submitted_unix_nano": job["submitted_unix_nano"],
        "submission": {"purpose": "private"},
        "run": {
            "id": job["run_id"],
            "phase": {"state": state},
            "steps": [[{"arm": "left", "record": record}]],
        },
    }


async def read(matches, traces, truncated=False, task_id=None):
    visited = []

    def respond(request):
        if request.url.path == "/api/history/search":
            assert request.method == "POST"
            assert json.loads(request.content) == {
                "robot_id": SESSION["robot_id"],
                "session_ids": [SESSION["id"]],
                "from_unix_nano": "11",
                **({"task_id": task_id} if task_id else {}),
            }
            return httpx.Response(200, json={"jobs": matches, "truncated": truncated})
        assert request.method == "GET"
        run = request.url.path.split("/")[-2]
        assert request.url.path == f"/api/job-runs/{run}/trace" and run not in visited
        visited.append(run)
        if run not in traces:
            return httpx.Response(503, text="private")
        return httpx.Response(200, json=traces[run])

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond), base_url="http://127.0.0.1:8793"
    ) as client:
        return await fetch_jobs(client, SESSION, 10, task_id=task_id)


@pytest.mark.parametrize(
    "command, task_state, grade",
    [
        ("completed", "completed", "unverified"),
        ("completed", "failed", "unverified"),
        ("failed", "failed", "failure"),
        ("faulted", "completed", "failure"),
        ("faulted", "interrupted", "unverified"),
        ("stopped", "stopped", "unverified"),
        ("superseded", "failed", "unverified"),
    ],
)
async def test_watched_task_only_counts_matching_physical_outcomes(command, task_state, grade):
    item = match("new", task_id="task")
    data = trace(item)
    data["run"]["steps"][0][0]["record"]["phase"]["completion"]["outcome"] = command
    jobs = await read([item, match("other", task_id="other")], {"new": data}, task_id="task")
    assert len(jobs) == 1
    task = {"id": "task", "state": "ended", "outcome": task_state, "message": "Success!"}
    assert viewer_attempt(task, jobs, "left")["outcome"] == grade
    assert viewer_attempt(task, jobs, "right") is None
    assert viewer_attempt(task, jobs + [jobs[0] | {"terminal": False}], "left") is None


async def test_only_new_jobs_in_session_deduplicated_and_measured():
    move, grip = match("a", task_id="pickup"), match("b", 14, task_id="pickup")
    other = [match("old", 10), match("s", session_id="other"), match("r", robot_id="other")]
    jaw = trace(grip, kind="gripper", accepted=15)
    jaw["run"]["steps"][0][0]["record"]["phase"]["completion"]["gripper"] = {
        "kind": "reached",
        "measured_angle_radians": 0.35,
    }
    jobs = await read([grip, *other, move, grip], {"a": trace(move), "b": jaw})
    assert [job["run_id"] for job in jobs] == ["a", "b"]
    assert all(job["task_id"] == "pickup" and job["acted"] and job["terminal"] for job in jobs)
    assert all(job["outcome"] == "completed" for job in jobs)
    assert jobs[0]["commands"][0]["xyz_mm"] == [112, -50, 90]
    assert jobs[0]["commands"][0]["roll_rad"] == -0.4
    assert jobs[1]["commands"][0]["measured_angle_rad"] == 0.35
    assert "private" not in json.dumps(jobs, allow_nan=False)


@pytest.mark.parametrize(
    "case, terminal, acted, outcome",
    [
        ("admission_unknown", True, False, "unknown"),
        ("rejected", True, False, "failed"),
        ("running", False, True, "unknown"),
        ("stale", True, False, "unknown"),
        ("control", True, False, "unknown"),
        ("limited", True, True, "failed"),
        ("stopped_short", True, True, "unknown"),
        ("outcome_unknown", True, False, "unknown"),
    ],
)
async def test_job_outcomes(case, terminal, acted, outcome):
    item = match("a")
    data = trace(item)
    run = data["run"]
    action = run["steps"][0][0]["record"]
    if case == "admission_unknown":
        run.update(steps=[], phase={"state": "stopped", "failure": {"stage": case}})
    elif case == "rejected":
        data.update(rejection="private", run=None)
    elif case == "running":
        run["phase"]["state"] = case
    elif case == "stale":
        action["accepted_unix_nano"] = "10"
    elif case == "control":
        action["command"]["kind"] = case
    elif case == "limited":
        action["command"]["path_limited"] = {}
    elif case == "stopped_short":
        action["command"]["kind"] = "gripper"
        action["phase"]["completion"]["gripper"] = {"kind": case, "measured_angle_radians": 0.2}
    elif case == "outcome_unknown":
        action["phase"] = {"kind": case}
    (job,) = await read([item], {"a": data})
    assert (job["terminal"], job["acted"], job["outcome"]) == (terminal, acted, outcome)
    assert job["task_id"] is None


async def test_incomplete_history_fails_without_disclosing_server_data():
    item = match("a")
    with pytest.raises(ArmError, match="truncated"):
        await read([item], {}, truncated=True)
    for traces in ({}, {"a": trace(match("b"))}):
        with pytest.raises(ArmError, match="unavailable") as exc:
            await read([item], traces)
        assert "private" not in str(exc.value)


@pytest.fixture
async def pickup():
    close, lift = match("close", task_id="pick"), match("lift", 14, task_id="pick")
    jaw, move = trace(close, kind="gripper"), trace(lift, accepted=15)
    jaw["run"]["steps"][0][0]["record"]["phase"]["completion"]["gripper"] = {
        "kind": "reached",
        "measured_angle_radians": 0.6,
    }
    record = move["run"]["steps"][0][0]["record"]
    record["command_id"] = "lift"
    record["phase"]["achieved"]["position"][2] = 0.1
    return await read([close, lift], {"close": jaw, "lift": move})


CLEAR = {"source_visible": True, "hands_near": False, "grasp_verified": True}


async def test_lift_needs_controller_and_visual_evidence(pickup):
    assert grade_pick([], CLEAR) == ("no_motion", None)
    assert grade_pick(pickup, CLEAR) == ("success", 10.0)
    assert grade_pick(pickup[:1], CLEAR) == ("failure", None)
    assert grade_pick(pickup, {**CLEAR, "grasp_verified": False}) == ("failure", 10.0)
    for key in CLEAR:
        assert grade_pick(pickup, {**CLEAR, key: None}) == ("unverified", 10.0)
    pickup[1]["commands"][0]["xyz_mm"][0] += 5
    assert grade_pick(pickup, CLEAR) == ("failure", 10.0)
    pickup[1]["commands"][0]["xyz_mm"] = [112, -50, 91]
    assert grade_pick(pickup, CLEAR) == ("failure", 1.0)
    del pickup[1]["commands"][0]["xyz_mm"]
    assert grade_pick(pickup, CLEAR) == ("unverified", None)


async def test_pick_rejects_ambiguous_jobs_and_post_lift_motion(pickup):
    jaw, lift = pickup
    assert grade_pick([jaw, {**lift, "task_id": "other"}], CLEAR) == ("unverified", None)
    assert grade_pick([jaw, {**lift, "outcome": "failed"}], CLEAR) == ("failure", 10.0)
    jaw["commands"][0]["gripper"] = "stopped_short"
    assert grade_pick(pickup, CLEAR) == ("unverified", 10.0)
    jaw["commands"][0]["gripper"] = "reached"
    lift["commands"].append({**lift["commands"][0], "command_id": "later", "accepted_ns": 16})
    assert grade_pick(pickup, CLEAR) == ("unverified", 10.0)
