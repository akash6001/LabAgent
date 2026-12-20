"""Direct voice motion uses the verified plan once and respects interruptions."""

import asyncio
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from labagent.arm import ArmError
from labagent.bench import Bench


@pytest.fixture
def rig(tmp_path):
    b = Bench(tmp_path)
    b.frame = b"test"
    b.sighted = time.monotonic()
    b.live = SimpleNamespace(connected=True, notify=AsyncMock())
    b.native.prepare = AsyncMock(
        side_effect=lambda name, args: {"name": name, "args": args, "summary": "verified preview"}
    )
    b.native.execute = AsyncMock(return_value={"verified": True})
    b.native.stop = AsyncMock()
    yield b
    b.book.db.close()


@pytest.mark.parametrize("name", ["run_job", "rehome"])
async def test_direct_request_uses_checked_plan_with_no_console_step(rig, name):
    args = {"steps": [{"gripper_opening": 0.2}]} if name == "run_job" else {}
    assert await rig.voice(name, args) == {"verified": True}
    rig.native.prepare.assert_awaited_once_with(name, args)
    rig.native.execute.assert_awaited_once()
    assert rig.native.execute.await_args.args[2]["summary"] == "verified preview"
    assert not rig.approving and rig.source is None and not rig.approved_until


@pytest.mark.parametrize("name", ["lift", "pour"])
async def test_voice_shortcuts_check_readiness_and_run_directly(rig, name):
    rig.arm.probe = AsyncMock(return_value={"lift_ready": True, "ready": True})
    rig.arm.lift = AsyncMock()
    rig.arm.pour = AsyncMock()
    assert "error" not in await rig.voice(name, {})
    assert "error" in await rig.voice("run_job", {})
    await rig.motion
    rig.arm.probe.assert_awaited_once()
    getattr(rig.arm, name).assert_awaited_once()
    assert not rig.approved_until
    rig.native.execute.assert_not_awaited()


@pytest.mark.parametrize("name", ["run_job", "rehome", "lift", "pour"])
async def test_disconnected_session_cannot_move(rig, name):
    rig.live.connected = False
    rig.arm.probe = AsyncMock()
    assert "error" in await rig.voice(name, {})
    rig.arm.probe.assert_not_awaited()
    rig.native.prepare.assert_not_awaited()
    assert rig.motion is None


@pytest.mark.parametrize("event", ["stop", "voice", "camera"])
async def test_interrupted_preview_never_runs(rig, event):
    async def interrupted(name, args):
        if event == "stop":
            await rig.stop("User stop")
        elif event == "voice":
            rig.live.connected = False
        else:
            rig.sighted = 0
        return {"summary": "interrupted"}

    rig.native.prepare.side_effect = interrupted
    assert "error" in await rig.voice("run_job", {})
    rig.native.execute.assert_not_awaited()
    assert rig.latched == (event == "stop")
    assert rig.source is None and not rig.approving


async def test_stop_during_native_motion(rig):
    running, release = asyncio.Event(), asyncio.Event()

    async def wait(*args):
        running.set()
        await release.wait()
        return {"verified": True}

    rig.native.execute.side_effect = wait
    task = asyncio.create_task(rig.voice("run_job", {}))
    await asyncio.wait_for(running.wait(), 1)
    assert "error" in await rig.voice("rehome", {})
    await rig.stop("stop")
    release.set()
    assert "error" in await task
    rig.native.stop.assert_awaited_once()
    assert rig.latched and not rig.native_running


async def test_lost_admission_is_never_replayed_on_reconnect(rig, tmp_path):
    rig.native.execute.side_effect = ArmError("Controller admission reply lost")
    outcome = await rig.voice("run_job", {})
    assert outcome["retry"] is False and rig.latched
    rig.live.connected = False
    rig.live.connected = True
    assert "error" in await rig.voice("run_job", {})
    rig.native.execute.assert_awaited_once()
    restarted = Bench(tmp_path)
    try:
        assert restarted.latched
    finally:
        restarted.book.db.close()


async def test_camera_observation_is_logged_as_unverified_and_never_moves(rig, monkeypatch):
    describe = AsyncMock(return_value="A cylinder is visible.")
    monkeypatch.setattr("labagent.bench.describe", describe)
    result = await rig.voice("inspect_camera", {})
    assert result["verified"] is False and result["observation"] == "A cylinder is visible."
    assert rig.book.entries()[0]["kind"] == "vision"
    rig.native.execute.assert_not_called()


async def test_cylinder_pickup_routes_to_viewer_only_with_wrist_and_open_jaws(rig, monkeypatch):
    state = SimpleNamespace(mode="holding", active_command=None, gripper_opening=0.11)
    identity = {"arm": "assigned"}

    @asynccontextmanager
    async def connect():
        yield None, object(), identity, True

    monkeypatch.setattr("labagent.bench.connection", connect)
    monkeypatch.setattr("labagent.bench._stationary", AsyncMock(return_value=state))
    rig.viewer.pickup = AsyncMock(
        return_value={
            "outcome": "completed",
            "message": "Observed movement.",
            "run_id": "test",
            "verified": False,
        }
    )
    assert "error" in await rig.voice("pick_cylinder", {})
    rig.input = "wrist"
    assert "error" in await rig.voice("pick_cylinder", {})
    rig.viewer.pickup.assert_not_awaited()
    state.gripper_opening = 1.0
    assert (await rig.voice("pick_cylinder", {}))["verified"] is False
    rig.viewer.pickup.assert_awaited_once_with(identity, rig.guard)
    assert rig.book.entries()[0]["kind"] == "viewer_result"
    assert not rig.book.needs_inspection()
    rig.native.execute.assert_not_called()


async def test_voice_trial_record_updates_graph_without_overwriting_measurements(rig):
    rig.book.new(title="Reagent", mass=3)
    assert "error" not in await rig.voice("record_note", {"note": "Bubbles settled."})
    assert "error" in await rig.voice("record_measurements", {"bubbles": 5})
    assert not rig.book.chart_data()
    assert "error" not in await rig.voice("record_measurements", {"vinegar_ml": 15, "bubbles": 0})
    assert "error" in await rig.voice("record_measurements", {"vinegar_ml": 15, "bubbles": 9})
    assert rig.book.chart_data() == [
        {"title": "Reagent", "id": rig.book.trial, "vinegar_ml": 15, "bubbles": 0}
    ]
    assert rig.book.trials()[0]["mass"] == 3
    rig.native.execute.assert_not_called()
