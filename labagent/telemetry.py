"""A single read-only subscription for the console. Never used to authorize motion."""

import asyncio
import math
import time
from contextlib import asynccontextmanager

from .arm import ArmError, _clock_scope, _StaleFeedback, check_state, connection
from .timebase import correction_ns

STREAM_TIMEOUT = 4.0
RETRY_SECONDS = (1, 2, 4, 8, 15)


@asynccontextmanager
async def _subscription():
    async with connection() as (client, arm, identity, control):
        with _clock_scope(identity, monitor=True) as clock:
            yield client, arm, identity, control, clock


class Telemetry:
    def __init__(self):
        self._status = "connecting"
        self._reason = "Waiting for RUA feedback."
        self._identity = {}
        self._can_control = False
        self._state = None
        self._joint_names = []
        self._sampled_ns = None
        self._clock = None
        self._retry_at = 0
        self._running = False

    def snapshot(self) -> dict:
        """Age the RUA server's acquisition timestamp even while the stream is silent."""
        status, reason = self._status, self._reason
        state = self._state
        age = None
        offset = self._clock.offset_ns if self._clock else 0
        try:
            offset += correction_ns()
        except ArmError as exc:
            status, reason = "stale", str(exc)
        if self._sampled_ns is not None:
            age = max(0, (time.time_ns() + offset - self._sampled_ns) // 1_000_000)
        if status == "live":
            try:
                check_state(state, clock=self._clock)
                if state.mode not in {"holding", "moving", "disabled"}:
                    raise ArmError("RUA reports an unavailable arm. Check the controller.")
            except _StaleFeedback as exc:
                status, reason = "stale", str(exc)
            except ArmError as exc:
                status, reason = "fault", str(exc)
        online = status == "live"
        xyz = None
        if online and state.tool and all(map(math.isfinite, state.tool.position)):
            xyz = [round(n * 1000, 1) for n in state.tool.position]
        return {
            "online": online,
            "can_control": online and self._can_control,
            "streaming": self._status == "live",
            "status": status,
            "age_ms": age,
            "clock_offset_ms": round(offset / 1_000_000, 1),
            "arm": self._identity.get("arm", ""),
            "robot": self._identity.get("robot", ""),
            "mode": str(state.mode) if state else "unknown",
            "revision": state.revision if state else None,
            "xyz_mm": xyz,
            "opening": state.gripper_opening if online else None,
            "reason": reason,
            "retry_in_s": max(0, math.ceil(self._retry_at - time.monotonic())),
        }

    def scene(self) -> dict:
        """One measured pose, with no target, credentials or command history."""
        snap = self.snapshot()
        state = self._state if snap["online"] else None
        base = state.base_pose if state else None
        return {
            "online": snap["online"],
            "mode": snap["mode"],
            "arm": snap["arm"],
            "age_ms": snap["age_ms"],
            "jointNames": self._joint_names if state else [],
            "measuredJoints": list(state.measured_joints) if state else [],
            "gripperOpening": snap["opening"],
            "basePose": base.model_dump(mode="json") if base else None,
        }

    async def run(self) -> None:
        """Keep a single SDK event stream. Recreate the client to renew its credentials."""
        if self._running:
            raise RuntimeError("The RUA subscription is already running.")
        self._running = True
        failures = 0
        try:
            while True:
                self._status = "connecting"
                try:
                    async with _subscription() as (client, arm, identity, control, clock):
                        self._can_control = control
                        generation = client.change_stamp()[1]
                        async with asyncio.timeout(STREAM_TIMEOUT):
                            self._joint_names = list((await client.state()).joint_names)
                        if self._identity != identity:
                            self._sampled_ns = None
                        self._identity = identity
                        gap_since = None
                        while True:
                            # Capture the cursor first to avoid losing an event during state().
                            cursor = client.change_stamp()
                            async with asyncio.timeout(STREAM_TIMEOUT):
                                state = await arm.state()
                            if client.change_stamp()[1] != generation:
                                # The SDK may recover a transient disconnect internally.
                                # Resolve the assignment again before publishing another sample.
                                raise ArmError("RUA reconnected. Refreshing the assigned arm.")
                            if state.arm != identity["arm"]:
                                raise ArmError("RUA arm assignment changed. Refreshing feedback.")
                            self._clock = clock
                            clock.observe(state)
                            clock.latest = state
                            self._state = state
                            self._sampled_ns = (
                                int(state.sampled_unix_nano.root) if state.sampled_unix_nano else None
                            )
                            self._status, self._reason = "live", ""
                            current = self.snapshot()
                            if current["online"]:
                                gap_since = None
                                failures = 0
                            elif current["status"] == "stale" or state.mode == "disconnected":
                                if gap_since is None:
                                    gap_since = time.monotonic()
                                if time.monotonic() - gap_since >= STREAM_TIMEOUT:
                                    raise ArmError(current["reason"])
                            else:
                                # Keep listening for operator recovery from a real fault.
                                gap_since = None
                            async with asyncio.timeout(STREAM_TIMEOUT):
                                await client.wait_for_change(cursor)
                except Exception as exc:  # noqa: BLE001 - isolate SDK failures, allow cancellation through
                    # Third-party connection exceptions can contain request and auth details.
                    self._reason = str(exc) if isinstance(exc, ArmError) else "RUA stream interrupted."
                    self._status, self._state = "reconnecting", None
                    delay = RETRY_SECONDS[min(failures, len(RETRY_SECONDS) - 1)]
                    failures += 1
                    self._retry_at = time.monotonic() + delay
                    await asyncio.sleep(delay)
        finally:
            self._running = False
            self._status, self._reason = "stopped", "RUA monitoring stopped."
            self._state, self._retry_at = None, 0
