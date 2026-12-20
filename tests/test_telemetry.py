"""Read-only event stream tests. Test doubles have no control/session API."""

import asyncio
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from labagent import telemetry
from labagent.arm import ArmError, _clock_scope, _feedback, _StaleFeedback, check_state
from labagent.telemetry import Telemetry


def frame(mode="holding", age_ms=10, fault=None):
    return SimpleNamespace(
        arm="one",
        controller="ik",
        base_pose=None,
        mode=mode,
        active_command=None,
        fault=fault,
        sampled_unix_nano=SimpleNamespace(root=str(time.time_ns() - age_ms * 1_000_000)),
        revision=3,
        interlocks=[],
        recovery_issue=None,
        active_trip=None,
        measured_joints=[0.0] * 5,
        gripper_opening=0.32,
        tool=SimpleNamespace(position=[0.120, 0.110, 0.100]),
    )


class Stream:
    def __init__(self):
        self.sample = frame()
        self.changed = asyncio.Event()
        self.seen = asyncio.Event()
        self.connections = 0
        self.closed = 0
        self.reads = 0
        self.generation = 0

    @asynccontextmanager
    async def connect(self):
        self.connections += 1
        try:
            client = SimpleNamespace(
                state=AsyncMock(return_value=SimpleNamespace(joint_names=["a", "b", "c", "d", "e"])),
                change_stamp=self.change_stamp,
                wait_for_change=self.wait_for_change,
            )
            yield client, self, {"arm": "one", "robot": "assigned"}, False
        finally:
            self.closed += 1

    def change_stamp(self):
        return self.reads, self.generation

    async def state(self):
        self.reads += 1
        return self.sample

    async def wait_for_change(self, cursor):
        assert self.reads == cursor[0] + 1
        self.seen.set()
        await self.changed.wait()
        self.changed.clear()

    async def publish(self, sample):
        self.sample = sample
        self.seen.clear()
        self.changed.set()
        await asyncio.wait_for(self.seen.wait(), 1)


@pytest.fixture
async def listening(monkeypatch):
    stream = Stream()
    monkeypatch.setattr(telemetry, "connection", stream.connect)
    service = Telemetry()
    task = asyncio.create_task(service.run())
    try:
        await asyncio.wait_for(stream.seen.wait(), 1)
        yield service, stream
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert stream.closed == stream.connections
        assert service.snapshot()["status"] == "stopped"


async def test_subscription_is_cached_and_reads_only_on_events(listening):
    service, stream = listening
    assert service.snapshot()["xyz_mm"] == [120.0, 110.0, 100.0]
    assert service.snapshot()["online"]
    assert stream.reads == 1
    await stream.publish(frame(mode="disabled"))
    assert service.snapshot()["mode"] == "disabled"
    assert service.snapshot()["online"]
    assert stream.connections == 1 and stream.reads == 2


async def test_scene_only_displays_current_measured_joints(listening):
    service, stream = listening
    data = service.scene()
    assert data["jointNames"] == list("abcde")
    assert data["measuredJoints"] == [0.0] * 5 and data["gripperOpening"] == 0.32
    assert "robot" not in data and stream.reads == 1
    await stream.publish(frame(age_ms=950))
    data = service.scene()
    assert not data["online"] and not data["measuredJoints"] and data["gripperOpening"] is None


async def test_expired_local_sample_can_use_same_assignment_only_while_monitoring(listening):
    _, stream = listening
    old = frame("moving", 900)
    arm = SimpleNamespace(state=AsyncMock(return_value=old))
    with _clock_scope({"arm": "one", "robot": "different"}), pytest.raises(_StaleFeedback):
        await _feedback(arm, monitoring=True)
    with _clock_scope({"arm": "one", "robot": "assigned"}):
        assert await _feedback(arm, monitoring=True) is stream.sample
        with pytest.raises(_StaleFeedback):
            await _feedback(arm)
        for field, wrong in (("revision", 9), ("arm", "other"), ("controller", "changed")):
            original = getattr(old, field)
            setattr(old, field, wrong)
            with pytest.raises(_StaleFeedback):
                await _feedback(arm, monitoring=True)
            setattr(old, field, original)
        old.fault = "overload"
        with pytest.raises(ArmError, match="reports a fault"):
            await _feedback(arm, monitoring=True)
        old.fault = None
        await stream.publish(frame(age_ms=800))
        with pytest.raises(_StaleFeedback):
            await _feedback(arm, monitoring=True)
        await stream.publish(frame(mode="faulted", fault="power"))
        with pytest.raises(ArmError, match="reports a fault"):
            await _feedback(arm, monitoring=True)


async def test_transient_feedback_loss_keeps_stream_and_recovers(listening):
    service, stream = listening
    await stream.publish(frame("faulted", 1700, "No feedback for 1.7 s; the arm's state is not live"))
    snap = service.snapshot()
    assert snap["streaming"] and not snap["online"] and snap["status"] == "stale"
    assert snap["age_ms"] >= 1700 and snap["opening"] is None and snap["xyz_mm"] is None
    await stream.publish(frame("holding"))
    assert service.snapshot()["online"] and stream.connections == 1


async def test_expired_monitor_read_uses_already_runnable_update(listening):
    _, stream = listening
    old = frame(age_ms=950)
    await stream.publish(old)
    arm = SimpleNamespace(state=AsyncMock(return_value=old))
    with _clock_scope({"arm": "one", "robot": "assigned"}):
        stream.sample = frame()
        stream.changed.set()
        assert await _feedback(arm, monitoring=True) is stream.sample
        with pytest.raises(_StaleFeedback):
            await _feedback(arm)


async def test_silent_stream_ages_and_hides_coordinates(listening, monkeypatch):
    service, stream = listening
    now = time.time()
    monkeypatch.setattr(telemetry.time, "time", lambda: now + 1)
    monkeypatch.setattr(telemetry.time, "time_ns", lambda: int((now + 1) * 1e9))
    snap = service.snapshot()
    assert snap["status"] == "stale" and snap["age_ms"] >= 1000
    assert snap["opening"] is None and snap["xyz_mm"] is None
    assert stream.reads == 1


async def test_disconnected_subscription_reauthenticates_and_never_leaks_details(monkeypatch):
    stream = Stream()
    attempts = 0
    failed = asyncio.Event()

    @asynccontextmanager
    async def connect():
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            failed.set()
            raise RuntimeError("secret credentials")
        async with stream.connect() as values:
            yield values

    monkeypatch.setattr(telemetry, "connection", connect)
    monkeypatch.setattr(telemetry, "RETRY_SECONDS", (0.05,))
    service = Telemetry()
    task = asyncio.create_task(service.run())
    try:
        await asyncio.wait_for(failed.wait(), 1)
        assert service.snapshot()["status"] == "reconnecting"
        assert "secret" not in service.snapshot()["reason"]
        await asyncio.wait_for(stream.seen.wait(), 1)
        assert attempts == 2 and service.snapshot()["online"]
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_sdk_reconnect_rechecks_assignment(listening, monkeypatch):
    service, stream = listening
    monkeypatch.setattr(telemetry, "RETRY_SECONDS", (0.01,))
    assert service.snapshot()["online"] and not service.snapshot()["can_control"]
    stream.generation += 1
    await stream.publish(frame("disabled"))
    assert stream.connections == 2
    assert service.snapshot()["mode"] == "disabled"


@pytest.fixture
def advance(monkeypatch):
    now = time.time_ns()
    monkeypatch.setattr(time, "time_ns", lambda: now)

    def tick(milliseconds=100):
        nonlocal now
        now += milliseconds * 1_000_000

    return tick


async def calibrate(stream, advance):
    for lead in (270, 275, 268, 281, 265):
        advance()
        await stream.publish(frame(age_ms=-lead))


async def test_ntp_replaces_earlier_learned_offset(listening, advance, monkeypatch):
    service, stream = listening
    await calibrate(stream, advance)
    monkeypatch.setenv("LABAGENT_WSL_CHRONY", "1")
    monkeypatch.setattr("labagent.timebase.correction_ns", lambda: 610_000_000)
    await stream.publish(frame(age_ms=140))
    snap = service.snapshot()
    assert snap["online"] and snap["age_ms"] == 750 and snap["clock_offset_ms"] == 610
    advance(1)
    assert service.snapshot()["status"] == "stale"


async def test_clock_correction_is_shared_with_exact_assignment_only(listening, advance):
    service, stream = listening
    await calibrate(stream, advance)
    snap = service.snapshot()
    assert snap["online"] and snap["clock_offset_ms"] == 275 and snap["age_ms"] == 10
    with _clock_scope({"arm": "one", "robot": "assigned"}):
        check_state(frame(age_ms=-310))
        with pytest.raises(_StaleFeedback, match="future"):
            check_state(frame(age_ms=-390))
        # The offset strictly increases age. The corrected stale limit is still 750 ms.
        check_state(frame(age_ms=475))
        with pytest.raises(_StaleFeedback, match="Stale"):
            check_state(frame(age_ms=476))
        with pytest.raises(_StaleFeedback, match="Stale"):
            check_state(frame(age_ms=751))
    with (
        _clock_scope({"arm": "one", "robot": "different"}),
        pytest.raises(_StaleFeedback, match="future"),
    ):
        check_state(frame(age_ms=-310))
    advance(741)
    assert service.snapshot()["age_ms"] == 751 and service.snapshot()["status"] == "stale"


async def test_calibrated_clock_near_maximum_rejects_jumps_and_old_frames(listening, advance):
    service, stream = listening
    for lead in (394, 396, 395, 399, 397):
        advance()
        await stream.publish(frame(age_ms=-lead))
    assert service.snapshot()["clock_offset_ms"] == 397
    with _clock_scope({"arm": "one", "robot": "assigned"}):
        check_state(frame(age_ms=-409))
        with pytest.raises(_StaleFeedback, match="future"):
            check_state(frame(age_ms=-458))
        with pytest.raises(_StaleFeedback, match="Stale"):
            check_state(frame(age_ms=354))
    with pytest.raises(_StaleFeedback, match="future"):
        check_state(frame(age_ms=-409))


async def test_clock_rejects_duplicates_outliers_and_unstable_samples(listening, advance):
    service, stream = listening
    sample = frame(age_ms=-300)
    for _ in range(6):
        await stream.publish(sample)
        advance(20)
    assert service.snapshot()["clock_offset_ms"] == 0
    for i in range(8):
        advance()
        sample = frame(age_ms=-300)
        sample.measured_joints[0] = 0.1 * (i % 2)
        await stream.publish(sample)
    for mode in ("moving", "faulted"):
        for _ in range(6):
            advance()
            await stream.publish(frame(mode=mode, age_ms=-300))
    for _ in range(6):
        advance()
        await stream.publish(frame(age_ms=-600))
    assert not service.snapshot()["online"] and service.snapshot()["clock_offset_ms"] == 0
    for lead in (270, 275, 390, 285, 280):
        advance(150)
        await stream.publish(frame(age_ms=-lead))
    assert service.snapshot()["clock_offset_ms"] == 0
    advance()
    await stream.publish(frame(age_ms=-278))
    assert service.snapshot()["clock_offset_ms"] == 280
    advance()
    await stream.publish(frame(age_ms=-500))
    assert not service.snapshot()["online"]


async def test_clock_does_not_learn_during_motion_or_survive_reconnect(listening, advance, monkeypatch):
    service, stream = listening
    await calibrate(stream, advance)
    for _ in range(8):
        advance()
        await stream.publish(frame(mode="moving", age_ms=-305))
    assert service.snapshot()["clock_offset_ms"] == 275
    monkeypatch.setattr(telemetry, "RETRY_SECONDS", (0.01,))
    stream.generation += 1
    advance()
    await stream.publish(frame(age_ms=-305))
    assert stream.connections == 2 and service.snapshot()["clock_offset_ms"] == 0
    assert not service.snapshot()["online"]
    await calibrate(stream, advance)
    assert service.snapshot()["online"]
