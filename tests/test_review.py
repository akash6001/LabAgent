"""Direct voice motion uses the verified plan once and respects interruptions."""

import asyncio
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from labagent.arm import ArmError
from labagent.bench import PAIR_SECONDS, PHONE_SECONDS, Bench

LIFT = {"start_z_mm": 101.125, "end_z_mm": 120.75, "rise_mm": 19.625, "run_id": "lift-42"}


@pytest.fixture
def rig(tmp_path):
    b = Bench(tmp_path)
    b.frame = b"test"
    b.sighted = time.monotonic()
    b.live = SimpleNamespace(connected=True, configured=True, notify=AsyncMock())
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


async def test_translation_submits_only_the_prepared_native_job(rig):
    plan = {"summary": "2 mm up", "args": {"purpose": "2 mm up", "steps": [{"goal": {}}]}}
    rig.native.prepare_translation = AsyncMock(return_value=plan)
    assert await rig.voice("move_relative", {"axis": 2, "delta_mm": 2}) == {"verified": True}
    rig.native.prepare_translation.assert_awaited_once_with(axis=2, delta_mm=2)
    rig.native.prepare.assert_not_awaited()
    rig.native.execute.assert_awaited_once_with("run_job", plan["args"], plan, rig.guard)


@pytest.mark.parametrize("name", ["lift", "pour"])
async def test_voice_shortcuts_check_readiness_and_run_directly(rig, name):
    rig.arm.probe = AsyncMock(return_value={"lift_ready": True, "ready": True})
    rig.arm.lift = AsyncMock(return_value=LIFT)
    rig.arm.pour = AsyncMock()
    assert "error" not in await rig.voice(name, {})
    assert "error" in await rig.voice("run_job", {})
    await rig.motion
    rig.arm.probe.assert_awaited_once()
    getattr(rig.arm, name).assert_awaited_once()
    assert not rig.approved_until
    rig.native.execute.assert_not_awaited()


async def test_lift_acknowledges_before_completion_then_reports_measured_rise(rig):
    release = asyncio.Event()
    entered = asyncio.Event()
    rig.arm.probe = AsyncMock(return_value={"lift_ready": True})

    async def lift(progress, *, guard):
        guard()
        entered.set()
        await release.wait()
        await progress("raised")
        return LIFT

    rig.arm.lift = lift
    ack = await asyncio.wait_for(rig.voice("lift", {}), timeout=1)
    assert ack == {"message": "Checking the lift.", "pending": True}
    await asyncio.wait_for(entered.wait(), timeout=1)
    assert rig.busy and rig.status()["last_lift"] is None
    rig.live.notify.assert_not_called()
    assert rig.book.entries()[0]["kind"] == "start"
    release.set()
    assert await rig.motion == LIFT
    rig.live.notify.assert_not_called()
    assert rig.status()["last_lift"] == LIFT
    assert (await rig.voice("status", {}))["last_lift"] == LIFT
    entry = rig.book.entries()[0]
    assert entry["kind"] == "complete" and entry["details"] == LIFT
    report = rig.book.get_report(rig.book.report())
    for part in ("19.625 mm", "101.125 mm", "120.75 mm", "lift-42"):
        assert part in report
    rig.book.new()
    assert rig.status()["last_lift"] is None


@pytest.mark.parametrize("bad", [None, {}, LIFT | {"rise_mm": float("nan")}, LIFT | {"rise_mm": 20}])
async def test_lift_does_not_report_missing_or_inconsistent_measurements(rig, bad):
    rig.arm.probe = AsyncMock(return_value={"lift_ready": True})
    rig.arm.lift = AsyncMock(return_value=bad)
    assert (await rig.voice("lift", {}))["pending"]
    await rig.motion
    assert rig.latched and rig.status()["last_lift"] is None
    assert rig.book.entries()[0]["kind"] == "fault"
    assert not any(e["kind"] == "complete" for e in rig.book.entries())
    assert "unconfirmed" in rig.book.get_report(rig.book.report())


async def test_lift_fault_preserves_measured_values_without_spoken_success(rig):
    rig.arm.probe = AsyncMock(return_value={"lift_ready": True})
    reason = "Lift unconfirmed. Start Z 101.125 mm. End Z 101.125 mm."
    rig.arm.lift = AsyncMock(side_effect=ArmError(reason))
    assert (await rig.voice("lift", {}))["pending"]
    await rig.motion
    rig.live.notify.assert_not_called()
    assert rig.latched and rig.status()["last_lift"] is None
    assert reason in rig.book.get_report(rig.book.report())
    rig.arm.lift.assert_awaited_once()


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
    assert rig.latched and rig._controller is None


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


async def test_voice_inspection_uses_only_a_paired_phone_and_keeps_original_evidence(rig, monkeypatch):
    rig.input = "wrist"
    rig._phone, rig.phone_time = b"phone", rig.sighted
    original = rig.book.trial

    async def describe(wrist, *, phone):
        assert wrist == b"test" and phone == b"phone"
        rig.frame, rig._phone = b"new wrist", b"new phone"
        rig.book.new()
        return "Both cameras show the cylinder."

    monkeypatch.setattr("labagent.bench.describe", describe)
    result = await rig.voice("inspect_camera", {})
    assert result["views"] == ["wrist", "phone"] and result["verified"] is False
    vision, reference = rig.book.entries(original, limit=2)
    assert vision["details"]["views"] == result["views"]
    assert (rig.book.media / vision["image"]).read_bytes() == b"test"
    assert (rig.book.media / reference["image"]).read_bytes() == b"phone"
    assert not any(entry["image"] for entry in rig.book.entries())

    rig.phone_time = rig.sighted - PAIR_SECONDS - 0.05
    single = AsyncMock(return_value="Only the wrist view is available.")
    monkeypatch.setattr("labagent.bench.describe", single)
    assert (await rig.voice("inspect_camera", {}))["views"] == ["wrist"]
    single.assert_awaited_once_with(b"new wrist", phone=None)
    rig.native.execute.assert_not_awaited()


@pytest.mark.parametrize("phone", ["absent", "connected", "expired"])
async def test_cylinder_pickup_routes_to_viewer_only_with_wrist_and_open_jaws(rig, monkeypatch, phone):
    state = SimpleNamespace(mode="holding", active_command=None, gripper_opening=0.11)
    identity = {"arm": "assigned"}

    @asynccontextmanager
    async def connect():
        yield None, object(), identity, True

    monkeypatch.setattr("labagent.bench.connection", connect)
    monkeypatch.setattr("labagent.bench._stationary", AsyncMock(return_value=state))
    if phone != "absent":
        rig._phone, rig.phone_time = b"phone", rig.sighted
        if phone == "expired":
            rig.phone_time -= PHONE_SECONDS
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
    if phone == "connected":
        rig.viewer.pickup.assert_awaited_once_with(identity, rig.guard, phone_frame=rig.paired_phone)
        callback = rig.viewer.pickup.await_args.kwargs["phone_frame"]
        assert callback() == b"phone"
        rig._phone = b"latest phone"
        assert callback() == b"latest phone"
        rig.phone_time -= PAIR_SECONDS + 0.05
        assert callback() is None
    else:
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
