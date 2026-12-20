"""Read-only, time-matched trial photographs from the RUA viewer and phone."""

import asyncio
import os
import re
import time
from typing import TYPE_CHECKING

import httpx

from .arm import ArmError
from .timebase import MAX_OFFSET_MS
from .vision import _frame

if TYPE_CHECKING:
    from .bench import Bench
    from .telemetry import Telemetry


def _source(session, link):
    if (
        link["online"] is not True
        or not isinstance(link["arm"], str)
        or not link["arm"].strip()
        or not isinstance(link["robot"], str)
        or not link["robot"].strip()
        or type(link["age_ms"]) not in (int, float)
        or type(link["clock_offset_ms"]) not in (int, float)
        or not 0 <= link["age_ms"] <= 750
        or not 0 <= link["clock_offset_ms"] <= MAX_OFFSET_MS
    ):
        raise ArmError("Live RUA feedback is required to pair trial images.")
    if (
        not session
        or not isinstance(session["id"], str)
        or not session["id"].strip()
        or not isinstance(session["recording"], str)
        or not session["recording"].strip()
        or session["phase"]["state"] != "active"
        or session["robot_id"] != link["robot"]
    ):
        raise ArmError("Use an active recorded viewer session on the assigned robot.")
    configured = os.getenv("RUA_CAMERA")
    devices = session["devices"]
    arms = [d for d in devices if d["kind"] == "arm" and d["name"] == link["arm"]]
    cameras = [
        d
        for d in devices
        if d["kind"] == "camera"
        and (d["name"] == configured if configured else "wrist" in d["name"].lower())
    ]
    if len(arms) != 1 or len(cameras) != 1 or not re.fullmatch(r"[a-z0-9_]{1,40}", cameras[0]["name"]):
        raise ArmError("Check the assigned arm and select one recorded wrist camera.")
    return session["id"], session["robot_id"], session["recording"], arms[0], cameras[0]


def _validate_images(wrist, phone):
    if not phone or wrist == phone:
        raise ArmError("Two distinct camera views are required.")
    for frame in (wrist, phone):
        if (
            not isinstance(frame, bytes)
            or len(frame) > 4_000_000
            or not frame.startswith(b"\xff\xd8\xff")
            or not frame.endswith(b"\xff\xd9")
        ):
            raise ArmError("Expected a complete JPEG from each trial camera.")
        _frame(frame)


class TrialCamera:
    def __init__(self, viewer: httpx.AsyncClient, bench: Bench, telemetry: Telemetry):
        self.viewer = viewer
        self.bench = bench
        self.telemetry = telemetry
        self._wrist_ns = self._phone_time = 0

    async def _session(self):
        reply = await self.viewer.get("/api/session", follow_redirects=False)
        session = reply.raise_for_status().json()
        link = self.telemetry.snapshot()
        return _source(session, link), session, link

    async def refresh_wrist(self):
        """Bridge a browser upload gap using the same recorded RUA wrist camera."""
        bench = self.bench
        # Keep viewing available during inspection, even before browser upload
        # resumes after restart. This path never authorizes or resumes motion.
        if bench.input not in (None, "wrist") or bench.camera:
            return False
        previous = bench.sighted
        try:
            async with asyncio.timeout(0.75):
                source, _, _ = await self._session()
                reply = await self.viewer.get(
                    "/api/cameras/" + source[-1]["name"], follow_redirects=False
                )
                reply.raise_for_status()
                stamp = int(reply.headers["x-captured-at-unix-ns"])
                if (
                    reply.headers.get("content-type", "").split(";")[0].strip() != "image/jpeg"
                    or not 4 <= len(reply.content) <= 4_000_000
                    or not reply.content.startswith(b"\xff\xd8\xff")
                    or not reply.content.endswith(b"\xff\xd9")
                ):
                    return False
                current, _, link = await self._session()
                age = (time.time_ns() - stamp) / 1e9 + link["clock_offset_ms"] / 1000
                acquired = time.monotonic() - age
                if (
                    source != current
                    or not 0 <= age < 0.75
                    or acquired <= previous
                    or bench.sighted != previous
                    or bench.input not in (None, "wrist")
                    or bench.camera
                ):
                    return False
                await bench.ingest(reply.content, "wrist", captured=acquired)
                return True
        except ArmError, httpx.HTTPError, TimeoutError, ValueError, KeyError, TypeError, OverflowError:
            return False

    async def sample(self) -> tuple[bytes, bytes, dict, dict]:
        """Pair a remote capture timestamp with the phone's local receipt time."""
        try:
            async with asyncio.timeout(4):
                source, _, _ = await self._session()
                name = source[-1]["name"]
                reply = await self.viewer.get(f"/api/cameras/{name}", follow_redirects=False)
                reply.raise_for_status()
                stamp = reply.headers.get("x-captured-at-unix-ns", "")
                if reply.headers.get("content-type", "").split(";")[
                    0
                ].strip().lower() != "image/jpeg" or not re.fullmatch(r"[0-9]{1,20}", stamp):
                    raise ArmError("The wrist camera did not provide a timestamped JPEG.")
                wrist_ns = int(stamp)
                wrist = reply.content
                phone, phone_time = self.bench.phone_frame(), self.bench.phone_time
                if not phone:
                    raise ArmError("A fresh phone camera frame is required.")
                await asyncio.to_thread(_validate_images, wrist, phone)
                current, session, link = await self._session()
                if current != source:
                    raise ArmError("The recorded session or camera changed during capture.")
                corrected_ns = time.time_ns() + round(link["clock_offset_ms"] * 1_000_000)
                wrist_age = (corrected_ns - wrist_ns) / 1e9
                phone_age = time.monotonic() - phone_time
                if not (0 <= wrist_age < 1.5 and 0 <= phone_age < 1.5):
                    raise ArmError("A camera timestamp is stale or in the future.")
                if abs(wrist_age - phone_age) > 0.65:
                    raise ArmError("The wrist and phone frames are too far apart in time.")
                if wrist_ns <= self._wrist_ns or phone_time <= self._phone_time:
                    raise ArmError("Wait for newer frames from both cameras.")
                self._wrist_ns, self._phone_time = wrist_ns, phone_time
                return wrist, phone, session, link
        except ArmError:
            raise
        except (
            httpx.HTTPError,
            TimeoutError,
            KeyError,
            AttributeError,
            TypeError,
            ValueError,
            OverflowError,
        ):
            raise ArmError("Unable to verify both trial cameras and the recorded RUA session.") from None
