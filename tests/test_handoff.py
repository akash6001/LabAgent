"""Offline bench-to-viewer handoff using in-memory feedback and images."""

import time
from contextlib import asynccontextmanager
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import cv2
import numpy as np
import pytest

from labagent.arm import ArmError
from labagent.bench import Bench
from labagent.viewer import ViewerRefused

WORDS = "lift it up move, try route and pouring it"
MISSION = {"instruction": WORDS}
RESULT = {"run_id": "one", "message": "Holding.", "outcome": "completed", "verified": False}


def jpeg(value):
    return cv2.imencode(".jpg", np.full((100, 120), value, np.uint8))[1].tobytes()


@pytest.fixture
def rig(tmp_path, monkeypatch):
    b = Bench(tmp_path)
    b.input, b.frame, b.sighted = "wrist", jpeg(40), time.monotonic()
    b.live = NS(connected=True)
    b.native.execute = AsyncMock()
    b.viewer.task = AsyncMock(return_value=RESULT)
    b.viewer.pickup = AsyncMock(return_value=RESULT)
    b.viewer.dry_transfer = AsyncMock(return_value=RESULT)
    rig = NS(
        b=b,
        identity={"arm": "left"},
        opening=0.55,
        view={
            "hands_near": False,
            "receiver_visible": True,
            "source_visible": True,
            "grasp_verified": True,
            "description": "Raised source and receiver.",
            "reason": "",
        },
    )

    async def read():
        return NS(
            mode="holding",
            controller="ik",
            active_command=None,
            revision=1,
            interlocks=[],
            active_trip=None,
            recovery_issue=None,
            fault=None,
            sampled_unix_nano=NS(root=time.time_ns()),
            measured_joints=[0.0] * 5,
            gripper_opening=rig.opening,
            tool=NS(position=[0.1, 0, 0.2], quaternion=[1, 0, 0, 0]),
        )

    @asynccontextmanager
    async def connect():
        yield None, NS(state=read), rig.identity, True

    rig.assess = AsyncMock(return_value=rig.view)
    monkeypatch.setattr("labagent.trial_vision.assess", rig.assess)
    monkeypatch.setattr("labagent.bench.connection", connect)
    yield rig
    b.book.db.close()


@pytest.mark.parametrize("voice", [True, False])
@pytest.mark.parametrize("phone", [True, False])
async def test_one_unchanged_mission_handoff_for_typed_or_spoken_requests(rig, voice, phone):
    b = rig.b
    b.live.connected = voice
    if phone:
        await b.ingest_phone(jpeg(140))
    if voice:
        result = await b.voice("viewer_task", MISSION)
    else:
        result = await b._request_motion("viewer_task", MISSION, source="terminal")
    assert result == RESULT and not b.busy
    views = {"phone_frame": b.phone_reference} if phone else {}
    b.viewer.task.assert_awaited_once_with(rig.identity, b.guard, instruction=WORDS, **views)
    b.viewer.pickup.assert_not_awaited()
    b.viewer.dry_transfer.assert_not_awaited()
    b.native.execute.assert_not_awaited()
    rig.assess.assert_not_awaited()
    assert b.book.entries()[0]["kind"] == "viewer_result"


@pytest.mark.parametrize("change", ["opening", "phone", "wrist", "receiver", "none"])
async def test_paired_dry_transfer_rechecks_opening_and_scene_after_assessment(rig, change):
    b = rig.b
    await b.ingest_phone(jpeg(140))

    async def inspect(wrist, phone):
        if change == "opening":
            rig.opening = 1
        elif change == "phone":
            b.phone_time -= 3
        elif change == "wrist":
            b.frame = jpeg(230)
        elif change == "receiver":
            rig.view["receiver_visible"] = None
        return rig.view

    rig.assess.side_effect = inspect
    result = await b.voice("dry_transfer", MISSION)
    if change == "none":
        assert result == RESULT
        b.viewer.dry_transfer.assert_awaited_once_with(
            rig.identity, b.guard, phone_frame=b.paired_phone, instruction=WORDS
        )
    else:
        assert "error" in result and not b.busy and not b.require_pair
        b.viewer.dry_transfer.assert_not_awaited()
    b.viewer.task.assert_not_awaited()


@pytest.mark.parametrize("cause", ["refusal", "unknown", "fault", "interrupted"])
async def test_local_viewer_refusal_only_closes_its_own_start_even_after_restart(rig, cause):
    b = rig.b
    if cause == "refusal":
        b.viewer.task.side_effect = ViewerRefused("Missing timestamp.")
    elif cause == "interrupted":
        b.viewer.task.return_value = RESULT | {"outcome": "interrupted"}
    else:
        b.viewer.task.side_effect = ArmError("Arm fault." if cause == "fault" else "Admission unknown.")
    result = await b.voice("viewer_task", MISSION)
    assert "error" in result and result["retry"] is False
    b.viewer.task.assert_awaited_once()
    event, start = b.book.entries()[:2]
    assert start["kind"] == "start"
    if cause == "refusal":
        assert not result["submitted"] and event["kind"] == "refused"
        assert event["details"] == {"submitted": False, "viewer_start": start["id"]}
        assert "0 of 0" in b.book.get_report(b.book.report())
    else:
        assert event["kind"] == "fault" and "submitted" not in result
    restarted = Bench(b.root)
    try:
        assert b.latched == restarted.latched == (cause != "refusal")
    finally:
        restarted.book.db.close()


@pytest.mark.parametrize("earlier", ["stop", "fault", "start"])
async def test_unsent_request_cannot_clear_earlier_inspection_requirement(rig, earlier):
    book = rig.b.book
    book.add(earlier, "Inspect first.")
    start = book.add("start", "Viewer request.")
    book.add("refused", "No frame.", {"submitted": False, "viewer_start": start})
    assert book.needs_inspection()


async def test_late_local_refusal_preserves_an_explicit_stop(rig):
    async def refuse(*args, **kwargs):
        await rig.b.stop("Operator stopped.")
        raise ViewerRefused("No frame.")

    rig.b.viewer.task.side_effect = refuse
    await rig.b.voice("viewer_task", MISSION)
    assert rig.b.latched and rig.b.phase == "Stopped" and rig.b.book.needs_inspection()
