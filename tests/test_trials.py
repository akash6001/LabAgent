"""Dry trial supervision. All camera, model, history and motion calls stay offline."""

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import cv2
import numpy as np
import pytest

from labagent import trials
from labagent.arm import ArmError
from labagent.bench import Bench
from labagent.notebook import Notebook


def jpeg(value):
    return cv2.imencode(".jpg", np.full((240, 320), value, np.uint8))[1].tobytes()


@pytest.fixture
async def rig(tmp_path, monkeypatch):
    monkeypatch.delenv("RUA_CAMERA", raising=False)
    b = Bench(tmp_path)
    b.live = SimpleNamespace(connected=False)
    b._request_motion = AsyncMock(return_value={"run_id": "task", "outcome": "completed"})
    supervisor = trials.TrialSupervisor(b, None)
    link = {
        "mode": "holding",
        "can_control": True,
        "opening": 1,
        "xyz_mm": [10, 20, 30],
        "arm": "left",
        "robot": "robot",
        "online": True,
        "age_ms": 10,
        "clock_offset_ms": 0,
    }
    session = {
        "id": "s1",
        "robot_id": "robot",
        "recording": "r1",
        "phase": {"state": "active"},
        "devices": [{"kind": "arm", "name": "left"}, {"kind": "camera", "name": "wrist_cam"}],
    }
    pair = (jpeg(60), jpeg(130), session, link)
    supervisor.camera.sample = AsyncMock(return_value=pair)
    supervisor.camera._session = AsyncMock(return_value=(None, session, link))
    view = {
        "hands_near": False,
        "source_visible": True,
        "receiver_visible": True,
        "grasp_verified": False,
        "description": "Two cylinders.",
        "reason": "",
    }
    monkeypatch.setattr(trials, "assess", AsyncMock(return_value=view))
    monkeypatch.setattr(trials, "current_task", AsyncMock(return_value={"state": "idle"}))
    monkeypatch.setattr(trials, "fetch_jobs", AsyncMock(return_value=[]))
    # Keep real task scheduling, skip only the watch and history polling intervals.
    monkeypatch.setattr(
        trials,
        "asyncio",
        SimpleNamespace(
            create_task=asyncio.create_task,
            timeout=asyncio.timeout,
            CancelledError=asyncio.CancelledError,
            sleep=lambda _: asyncio.sleep(0.001),
        ),
    )
    try:
        yield SimpleNamespace(s=supervisor, b=b, pair=pair, view=view, link=link)
    finally:
        await supervisor.close()
        b.book.db.close()


async def test_watch_saves_both_complete_images_without_dispatch(rig):
    await rig.s.command("watch")
    async with asyncio.timeout(1):
        while not rig.s.state["checks"]:
            await asyncio.sleep(0.005)
    await rig.s.command("pause")
    trials.assess.assert_awaited_once_with(*rig.pair[:2])
    book = rig.b.book
    check, phone = book.entries()[:2]
    assert check["kind"] == "dry_check" and check["details"]["phone_entry"] == phone["id"]
    assert (book.media / check["image"]).read_bytes() == rig.pair[0]
    assert (book.media / phone["image"]).read_bytes() == rig.pair[1]
    assert not check["details"]["physical_attempt"] and not rig.s.state["attempts"]
    rig.b._request_motion.assert_not_awaited()


def watched_task(task_id="external"):
    return {
        "state": "ended",
        "started_at_ms": time.time_ns() // 1_000_000 + 1,
        "id": task_id,
        "outcome": "completed",
        "message": "private viewer response",
    }


def receipt(task_id="external", run_id="job-a"):
    return {
        "task_id": task_id,
        "run_id": run_id,
        "terminal": True,
        "acted": True,
        "outcome": "completed",
        "purpose": "private operator instruction",
        "commands": [
            {
                "arm": "left",
                "kind": "move",
                "command_id": run_id,
                "accepted_ns": 1,
                "outcome": "completed",
            }
        ],
    }


async def wait_for_poll(count):
    async with asyncio.timeout(1):
        while trials.current_task.await_count < count:
            await asyncio.sleep(0.002)


async def test_watch_groups_physical_jobs_without_waiting_for_vision(rig):
    rig.s.camera.sample.side_effect = ArmError("Waiting for the phone.")
    await rig.s.command("watch")
    trials.current_task.return_value = watched_task()
    jobs = [receipt(), receipt(run_id="job-b"), receipt("other")]
    trials.fetch_jobs.side_effect = [ArmError("History unavailable"), [], jobs]
    await wait_for_poll(7)
    status = await rig.s.command("pause")
    assert status["attempts"] == status["unverified"] == 1
    assert status["successes"] == status["failures"] == status["checks"] == 0
    (entry,) = [e for e in rig.b.book.entries() if e["kind"] == "dry_result"]
    assert entry["kind"] == "dry_result"
    assert entry["details"]["run_ids"] == ["job-a", "job-b"]
    assert "private" not in str(entry)
    trials.fetch_jobs.assert_awaited_with(
        rig.s.viewer, rig.pair[2], rig.s.watch_since, task_id="external"
    )
    rig.b._request_motion.assert_not_awaited()
    trials.assess.assert_not_awaited()


async def test_watch_rejects_inflight_preexisting_refused_and_pre_pause_tasks(rig):
    old = watched_task() | {"started_at_ms": 1}
    trials.current_task.return_value = old
    await rig.s.command("watch")
    await wait_for_poll(3)
    trials.fetch_jobs.assert_not_awaited()
    trials.current_task.return_value = watched_task() | {"state": "running"}
    await wait_for_poll(trials.current_task.await_count + 3)
    trials.fetch_jobs.assert_not_awaited()
    trials.current_task.return_value = watched_task()
    trials.fetch_jobs.return_value = [receipt() | {"acted": False, "commands": [], "outcome": "failed"}]
    await wait_for_poll(trials.current_task.await_count + 5)
    await rig.s.command("pause")
    assert trials.fetch_jobs.await_count == 3
    trials.fetch_jobs.reset_mock()
    await rig.s.command("watch")
    await wait_for_poll(trials.current_task.await_count + 3)
    await rig.s.command("pause")
    trials.fetch_jobs.assert_not_awaited()
    assert not rig.s.state["attempts"]
    assert not any(e["kind"] == "dry_result" for e in rig.b.book.entries())
    rig.b._request_motion.assert_not_awaited()


async def test_watch_resumes_after_cli_pick_without_counting_it_twice(rig):
    await rig.s.command("watch")
    trials.fetch_jobs.return_value = [receipt("task")]
    result = await rig.s.command("pick")
    assert result["attempts"] == 1
    trials.current_task.return_value = watched_task("task")
    await wait_for_poll(5)
    await rig.s.command("pause")
    assert rig.s.state["attempts"] == 1
    assert len([e for e in rig.b.book.entries() if e["kind"] == "dry_result"]) == 1
    rig.b._request_motion.assert_awaited_once()


@pytest.mark.parametrize("case", ["closed", "hands", "unknown", "existing_grasp", "disabled"])
async def test_uncertain_pickup_is_never_submitted(rig, case):
    if case == "closed":
        rig.link["opening"] = 0.5
    elif case == "disabled":
        rig.link["mode"] = "disabled"
    elif case == "existing_grasp":
        rig.view["grasp_verified"] = True
    else:
        rig.view["hands_near"] = True if case == "hands" else None
    result = await rig.s.command("pick")
    assert result["reason"] and result["attempts"] == 0 and result["outcome"] == "blocked"
    assert rig.b.book.entries()[0]["kind"] == "dry_blocked"
    rig.b._request_motion.assert_not_awaited()


@pytest.mark.parametrize(
    "case", ["wrist", "phone", "session", "jaws", "robot", "recording", "arm", "camera"]
)
async def test_recheck_refuses_change_before_motion(rig, case):
    wrist, phone, session, link = rig.pair
    if case == "session":
        session = session | {"id": "other"}
    elif case == "robot":
        session, link = session | {"robot_id": "other"}, link | {"robot": "other"}
    elif case == "recording":
        session = session | {"recording": "other"}
    elif case in {"arm", "camera"}:
        key = "adapter_serial" if case == "arm" else "camera_id"
        devices = [d | {key: "changed"} if d["kind"] == case else d for d in session["devices"]]
        session = session | {"devices": devices}
    elif case == "jaws":
        link = link | {"opening": 0.1}
    elif case == "wrist":
        wrist = jpeg(220)
    else:
        phone = jpeg(220)
    rig.s.camera.sample.side_effect = [rig.pair, (wrist, phone, session, link)]
    with pytest.raises(ArmError):
        await rig.s.command("pick")
    rig.b._request_motion.assert_not_awaited()


@pytest.mark.parametrize("case", ["stop", "generation", "trial", "voice", "usb", "expired_usb"])
async def test_interrupt_while_awaiting_assessment(rig, case):
    entered, resume = asyncio.Event(), asyncio.Event()

    async def review(*images):
        entered.set()
        await resume.wait()
        return rig.view

    trials.assess.side_effect = review
    pending = asyncio.create_task(rig.s.command("pick"))
    await asyncio.wait_for(entered.wait(), 1)
    if case == "stop":
        await rig.s.command("stop")
        assert rig.b.latched
    elif case == "trial":
        rig.b.book.new()
    elif case == "voice":
        rig.b.live.connected = True
    elif case in {"usb", "expired_usb"}:
        await rig.b.ingest(jpeg(15), "usb")
        if case == "expired_usb":
            rig.b.sighted -= 3
    else:
        await rig.b.interrupt("Cancelled")
    resume.set()
    with pytest.raises(ArmError):
        await pending
    if case in {"usb", "expired_usb"}:
        assert rig.b.input == "usb"
    rig.b._request_motion.assert_not_awaited()


@pytest.mark.parametrize("case", ["voice", "usb", "calibrated", "latched"])
async def test_pick_requires_exclusive_control(rig, case):
    if case == "voice":
        rig.b.live.connected = True
    elif case == "usb":
        rig.b.input, rig.b.frame, rig.b.sighted = "usb", jpeg(1), time.monotonic()
    elif case == "calibrated":
        rig.b.camera = object()
    else:
        rig.b.latched = True
    with pytest.raises(ArmError):
        await rig.s.command("pick")
    rig.s.camera.sample.assert_not_awaited()
    rig.b._request_motion.assert_not_awaited()


@pytest.mark.parametrize("loss", ["voice", "phone"])
async def test_active_trial_guard_requires_exclusive_paired_feed(rig, loss):
    b = rig.b
    await b.ingest(rig.pair[0], "wrist")
    await b.ingest_phone(rig.pair[1])
    b.source = "trial"
    b.guard()
    if loss == "voice":
        b.live.connected = True
    else:
        b.phone_time -= 2
    with pytest.raises(ArmError):
        b.guard()


async def test_no_matched_job_cannot_establish_success_or_trigger_retry(rig):
    trials.fetch_jobs.return_value = [{"task_id": "another-task"}]
    state = await rig.s.command("pick")
    rig.b._request_motion.assert_awaited_once()
    assert not state["attempts"] and state["outcome"] == "no_motion"
    assert rig.b.book.entries()[0]["details"]["jobs"] == []


@pytest.mark.parametrize("verb", ["pick", "check"])
async def test_duplicate_from_watcher_waits_for_a_new_pair_only_before_review(rig, verb):
    rig.link["opening"] = 0
    rig.s.camera.sample.side_effect = [ArmError("Wait for newer frames from both cameras."), rig.pair]
    state = await rig.s.command(verb)
    assert state["checks"] == 1 and rig.s.camera.sample.await_count == 2
    trials.assess.assert_awaited_once()
    rig.b._request_motion.assert_not_awaited()


async def test_duplicate_wait_is_bounded_and_other_camera_errors_fail_immediately(rig):
    rig.s.camera.sample.side_effect = ArmError("Camera switched.")
    with pytest.raises(ArmError, match="switched"):
        await rig.s.command("pick")
    rig.s.camera.sample.assert_awaited_once()
    rig.s.camera.sample.side_effect = ArmError("Wait for newer frames from both cameras.")
    with pytest.raises(ArmError, match="within one second"):
        await asyncio.wait_for(rig.s.command("pick"), 2)
    trials.assess.assert_not_awaited()
    rig.b._request_motion.assert_not_awaited()


async def test_known_unsent_request_is_blocked_not_pending(rig):
    rig.b._request_motion.return_value = {"submitted": False, "error": "Clock unavailable"}
    with pytest.raises(ArmError, match="Clock unavailable"):
        await rig.s.command("pick")
    assert rig.s.state["outcome"] == "blocked" and not rig.s.state["attempts"]
    assert rig.b.book.entries()[0]["kind"] == "dry_blocked"


async def test_unavailable_history_is_pending_and_no_submission_is_replayed(rig):
    trials.fetch_jobs.side_effect = ArmError("History unavailable")
    state = await rig.s.command("pick")
    assert state["outcome"] == "pending" and not state["attempts"]
    assert rig.b.book.entries()[0]["details"]["outcome"] == "pending"
    rig.b._request_motion.assert_awaited_once()


async def test_watch_score_restores_on_returning_to_previous_trial(rig):
    book = rig.b.book
    await rig.s.command("check")
    book.add("dry_result", "Pickup failure.", {"outcome": "failure"})
    book.add("dry_result", "Pending evidence.", {"outcome": "pending"})
    second = book.new()
    assert rig.s.state["checks"] == rig.s.state["attempts"] == 0
    book.archive(second)
    restored = await rig.s.command("status")
    assert restored["checks"] == restored["attempts"] == restored["failures"] == 1
    rig.b._request_motion.assert_not_awaited()


async def test_camera_change_interrupts_active_feed(rig):
    new = rig.pair[2] | {"recording": "other"}
    rig.s.camera.sample.side_effect = [rig.pair, rig.pair, (*rig.pair[:2], new, rig.link)]
    interrupted = asyncio.Event()

    async def motion(*args, **kwargs):
        rig.b.source = "trial"
        await asyncio.wait_for(interrupted.wait(), 1)
        return {"error": "cancelled"}

    rig.b.interrupt = AsyncMock(side_effect=lambda _: interrupted.set())
    rig.b._request_motion.side_effect = motion
    result = await rig.s.command("pick")
    rig.b.interrupt.assert_awaited_once()
    assert result["outcome"] == "pending"
    rig.b._request_motion.assert_awaited_once()


@pytest.mark.parametrize(
    "grasp, score",
    [(True, "successes"), (False, "failures"), (None, "unverified"), ("changed", "unverified")],
)
async def test_one_request_scored_only_from_matching_jobs_and_restored(rig, grasp, score):
    if grasp == "changed":
        session = rig.pair[2] | {"recording": "other"}
        rig.s.camera.sample.side_effect = [rig.pair, rig.pair, (*rig.pair[:2], session, rig.link)]
    checks = 1 if grasp == "changed" else 2
    trials.assess.side_effect = [rig.view, rig.view | {"grasp_verified": grasp}]
    commands = [
        {
            "arm": "left",
            "command_id": "close",
            "accepted_ns": 1,
            "kind": "gripper",
            "gripper": "reached",
            "measured_angle_rad": 0.8,
            "xyz_mm": [10, 20, 30],
        },
        {"arm": "left", "command_id": "lift", "accepted_ns": 2, "kind": "move", "xyz_mm": [10, 20, 40]},
    ]
    job = {
        "task_id": "task",
        "terminal": True,
        "outcome": "completed",
        "acted": True,
        "commands": commands,
    }
    trials.fetch_jobs.return_value = [job | {"task_id": "unrelated"}, job]
    result = await rig.s.command("pick")
    rig.b._request_motion.assert_awaited_once_with("pick_cylinder", {}, source="trial")
    assert result["attempts"] == result[score] == 1 and result["checks"] == checks
    record = rig.b.book.entries()[0]
    assert record["kind"] == "dry_result"
    assert record["details"]["jobs"] == [job]
    assert record["details"]["rise_mm"] == (None if grasp == "changed" else 10)
    rig.b.book.db.close()
    rig.b.book = Notebook(rig.b.root)
    restarted = trials.TrialSupervisor(rig.b, None)
    try:
        saved = await restarted.command("status")
        assert (
            not saved["enabled"] and saved["attempts"] == saved[score] == 1 and saved["checks"] == checks
        )
        rig.b._request_motion.assert_awaited_once()
    finally:
        await restarted.close()
