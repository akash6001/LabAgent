"""Check the local authorisation boundary without opening devices or network connections."""

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, create_autospec

import pytest

from labagent.arm import Arm, ArmError
from labagent.bench import FRESH_SECONDS, Bench
from labagent.notebook import Notebook


@pytest.fixture
def bench(tmp_path):
    b = Bench(tmp_path)
    b.arm = create_autospec(Arm, instance=True)
    b.arm.probe.return_value = {"ready": True}
    b.live = SimpleNamespace(connected=False, configured=False, notify=AsyncMock())
    b.frame = b"evidence"
    b.sighted = time.monotonic()
    b.camera = object()
    b.analysis = {"vessels": {"vinegar": {"ok": True}, "beaker": {"ok": True}}}
    try:
        yield b
    finally:
        b.book.db.close()


async def test_approval_needs_fresh_view_ready_arm_and_correct_link(bench):
    bench.sighted -= FRESH_SECONDS
    with pytest.raises(ArmError):
        await bench.approve("panel")
    bench.arm.probe.assert_not_awaited()
    bench.sighted = time.monotonic()
    with pytest.raises(ArmError):
        await bench.approve("voice")
    bench.arm.probe.side_effect = ArmError("Feedback lost")
    with pytest.raises(ArmError):
        await bench.approve("panel")
    assert not bench.approved_until
    bench.arm.pour.assert_not_awaited()


async def test_approval_cannot_survive_racing_stop(bench):
    async def during_probe():
        await bench.stop("Operator cancelled")
        return {"ready": True}

    bench.arm.probe.side_effect = during_probe
    with pytest.raises(ArmError):
        await bench.approve("panel")
    assert bench.latched and not bench.approved_until
    with pytest.raises(ArmError):
        await bench.approve("panel")
    bench.arm.pour.assert_not_awaited()


async def test_recheck_before_start_and_reject_expiry(bench):
    await bench.approve("panel")
    bench.approved_until = time.monotonic() - 1
    with pytest.raises(ArmError):
        bench.start("panel")
    await bench.approve("panel")
    del bench.analysis["vessels"]["beaker"]
    with pytest.raises(ArmError):
        bench.start("panel")
    assert not bench.approved_until
    assert bench.source is None
    bench.arm.pour.assert_not_awaited()


async def test_source_leaves_stand_during_lift_but_beaker_must_remain_visible(bench):
    await bench._progress("close")
    del bench.analysis["vessels"]["vinegar"]
    await bench._progress("lift")
    await bench._progress("grasp")
    del bench.analysis["vessels"]["beaker"]
    with pytest.raises(ArmError):
        bench.guard()


async def test_only_one_explicit_pour_for_selected_source(bench):
    assert "error" in await bench.voice("pour", {})
    await bench.approve("panel")
    assert "error" in await bench.voice("pour", {})
    bench.start("panel")
    with pytest.raises(ArmError):
        bench.start("panel")
    await bench.motion
    assert bench.phase == "Complete"
    with pytest.raises(ArmError):
        bench.start("panel")
    bench.arm.pour.assert_awaited_once()
    assert not bench.device["ready"]


async def test_voice_loss_requests_brake_and_blocks_retry(bench):
    entered, released = asyncio.Event(), asyncio.Event()

    async def pending(*args, **kwargs):
        entered.set()
        await released.wait()

    bench.arm.pour.side_effect = pending
    bench.live.connected = True
    assert "error" in await bench.voice("pour", {"dose": 1})
    await bench.voice("pour", {})
    async with asyncio.timeout(2):
        await entered.wait()
        bench.live.connected = False
        await bench.emit("live_closed", "Closed")
        released.set()
        await bench.motion
    bench.arm.stop.assert_awaited_once()
    assert bench.latched and not bench.busy
    assert "error" in await bench.voice("pour", {})
    bench.arm.pour.assert_awaited_once()
    assert "complete" not in [entry["kind"] for entry in bench.book.entries()]


async def test_controller_fault_is_latched_and_recorded(bench):
    bench.arm.pour.side_effect = ArmError("Grip outside range")
    await bench.approve("panel")
    bench.start("panel")
    await bench.motion
    assert bench.latched and bench.phase == "Stopped"
    fault = bench.book.entries()[0]
    assert fault["kind"] == "fault" and "Grip" in fault["message"]
    assert (bench.book.media / fault["image"]).read_bytes() == bench.frame


async def test_watchdog_cancels_unused_permission_on_camera_loss(bench):
    await bench.approve("panel")
    bench.frame = None
    watch = asyncio.create_task(bench.monitor())
    try:
        async with asyncio.timeout(2):
            while bench.approved_until:
                await asyncio.sleep(0.02)
    finally:
        watch.cancel()
        await asyncio.gather(watch, return_exceptions=True)
    assert not bench.approved_until
    assert not bench.latched and bench.book.entries()[0]["kind"] == "cancelled"
    bench.arm.pour.assert_not_awaited()


async def test_evidence_and_report_are_persistent_and_trial_specific(bench, tmp_path):
    bench.observe()
    assert not any(e["kind"] in {"level", "reaction", "report"} for e in bench.book.entries())
    assert "mass unknown" in bench.book.get_report(bench.book.report())
    bench.book.new(mass=3)
    bench.analysis["level"] = {"ok": True, "ml": 17, "uncertainty_ml": 0.4}
    bench.analysis["reaction"] = {"ok": True, "changed_pct": 12.5}
    await bench.voice("observe", {})
    level = next(e for e in bench.book.entries() if e["kind"] == "level")
    assert level["details"]["ml"] == 17
    assert (bench.book.media / level["image"]).read_bytes() == bench.frame
    rid = (await bench.voice("report", {}))["report_id"]
    reopened = Notebook(tmp_path)
    try:
        report = reopened.get_report(rid)
        for fragment in (
            "3 g",
            "operator supplied",
            "17.00 mL",
            "12.5%",
            level["image"],
            "## Conclusions",
        ):
            assert fragment in report
        assert "mass unknown" not in report
        assert reopened.trial == bench.book.trial
        current = reopened.entries()
        reopened.report(1)
        assert reopened.entries() == current
        assert reopened.entries(1)[0]["kind"] == "report"
        with pytest.raises(ValueError):
            reopened.report(-1)
    finally:
        reopened.db.close()


async def test_closed_voice_cancels_pending_preflight_without_latching(bench):
    bench.live.connected = True

    async def interrupted():
        await bench.emit("live_closed", "Voice call closed.")
        return {"lift_ready": True}

    bench.arm.probe.side_effect = interrupted
    assert "error" in await bench.voice("lift", {})
    assert not bench.approved_until and not bench.latched and not bench.book.needs_inspection()
    bench.arm.stop.assert_not_awaited()
    bench.arm.lift.assert_not_awaited()
    assert bench.phase == "Idle"
    await bench.stop("Operator stop")
    await bench.interrupt("Voice interrupted.")
    assert bench.latched and bench.book.needs_inspection()
