"""Supervised dry trials. Only the explicit one-shot pick command can request movement."""

import asyncio
import json
import time
from contextlib import suppress

import cv2
import httpx
import numpy as np

from .arm import ArmError
from .notebook import now
from .runner import current_task
from .trial_camera import TrialCamera, _source
from .trial_history import fetch_jobs, grade_pick, viewer_attempt
from .trial_vision import assess
from .vision import _frame


def signature(wrist, phone):
    # Downsample for change detection only. Astra always receives both complete JPEGs.
    return tuple(
        cv2.resize(_frame(jpeg), (96, 96), interpolation=cv2.INTER_AREA) for jpeg in (wrist, phone)
    )


def changed(old, new):
    return old is None or any(
        np.count_nonzero(cv2.absdiff(a, b) > 24) >= 75 for a, b in zip(old, new, strict=True)
    )


def blocker(view, link):
    if link["mode"] != "holding" or not link["can_control"]:
        return "The assigned arm must be enabled, stationary and available."
    if not 0.98 <= link["opening"] <= 1.02:
        return f"Jaws at {link['opening']:.0%} opening. Cannot start a pickup with a possible existing grip."
    if view["hands_near"] is not False:
        return "Hand clearance is unconfirmed."
    if view["source_visible"] is not True or view["receiver_visible"] is not True:
        return "The two graduated cylinders are not clearly identified."
    if view["grasp_verified"] is not False:
        return "Cannot rule out an existing grasp."
    return ""


class TrialSupervisor:
    def __init__(self, bench, telemetry):
        self.bench = bench
        self.telemetry = telemetry
        self.viewer = httpx.AsyncClient(base_url="http://127.0.0.1:8793", timeout=2, trust_env=False)
        self.camera = TrialCamera(self.viewer, bench, telemetry)
        self.watcher = None
        self.active = False
        self._load_trial()

    def _load_trial(self):
        book = self.bench.book
        self.trial = book.trial
        self.previous = None
        self.previous_source = None
        self.watch_since = 0
        self.counted = set()
        self.last_check = -float("inf")
        self._state = {
            "enabled": False,
            "checks": 0,
            "attempts": 0,
            "successes": 0,
            "failures": 0,
            "unverified": 0,
            "outcome": None,
            "status": "Off",
            "observation": "",
            "reason": "",
            "captured_at": None,
        }
        # Keep the score across restarts. Never replay a pending job.
        for row in book.db.execute(
            "SELECT kind,details FROM entries WHERE trial=? AND kind IN ('dry_check','dry_result')",
            (self.trial,),
        ):
            if row["kind"] == "dry_check":
                self._state["checks"] += 1
            else:
                result = json.loads(row["details"])
                self._count(result["outcome"], result.get("task_id"))

    @property
    def state(self):
        # The dashboard reads state even when the CLI and watcher are idle.
        if (
            self.trial != self.bench.book.trial
            and not self.active
            and (not self.watcher or self.watcher.done())
        ):
            self._load_trial()
        return self._state

    def _count(self, outcome, task_id):
        field = {"success": "successes", "failure": "failures", "unverified": "unverified"}.get(outcome)
        if field and task_id not in self.counted:
            if task_id:
                self.counted.add(task_id)
            self._state["attempts"] += 1
            self._state[field] += 1

    async def close(self):
        await self._pause()
        await self.viewer.aclose()

    async def _pause(self):
        if self.watcher:
            self.watcher.cancel()
            with suppress(asyncio.CancelledError):
                await self.watcher
            self.watcher = None

    async def _diagnostic(self):
        # A just-paused watcher may have consumed the current pair. Never retry motion.
        try:
            async with asyncio.timeout(1):
                while True:
                    try:
                        return await self.camera.sample()
                    except ArmError as exc:
                        if str(exc) != "Wait for newer frames from both cameras.":
                            raise
                    await asyncio.sleep(0.12)
        except TimeoutError:
            raise ArmError("No new trial camera pair arrived within one second.") from None

    async def _observe(self, pair):
        wrist, phone, session, link = pair
        captured = now()
        self.last_check = time.monotonic()
        self.state.update(status="Astra reviewing both cameras")
        view = await assess(wrist, phone)
        hold = blocker(view, link)
        ref = self.bench.book.add(
            "reference", "Full phone view for dry trial.", {"at": captured}, phone, trial=self.trial
        )
        self.bench.book.add(
            "dry_check",
            "Astra · " + view["description"] + " " + view["reason"],
            dict(
                view,
                captured=captured,
                phone_entry=ref,
                opening=link["opening"],
                xyz_mm=link["xyz_mm"],
                session=session["id"],
                blocker=hold,
                physical_attempt=False,
            ),
            wrist,
            trial=self.trial,
        )
        self.previous = signature(wrist, phone)
        self.previous_source = _source(session, link)
        self.state.update(
            enabled=True,
            checks=self.state["checks"] + 1,
            captured_at=captured,
            status="Watching · no movement" if not hold else "Pickup blocked",
            observation=view["description"],
            reason=" ".join(filter(None, (hold, view["reason"]))),
        )
        return view

    async def _watch(self):
        # Physical receipts must not depend on scene changes, camera freshness or
        # the speed of a vision request. Both watchers stop on pause or trial change.
        accounting = asyncio.create_task(self._watch_jobs(self.trial, self.watch_since))
        try:
            await self._watch_images()
        finally:
            accounting.cancel()
            with suppress(asyncio.CancelledError):
                await accounting

    async def _watch_jobs(self, trial, since):
        # Current viewer timestamps are Unix milliseconds on this same host.
        # Ignore a task already underway when watch started, even if it moves later.
        empty_reads = {}
        while trial == self.bench.book.trial:
            await asyncio.sleep(1)
            task = await current_task()
            if task["state"] != "ended" or (task.get("started_at_ms") or 0) * 1_000_000 <= since:
                continue
            task_id = task["id"]
            if task_id in self.counted or empty_reads.get(task_id, 0) >= 3:
                continue
            try:
                _, session, link = await self.camera._session()
                jobs = await fetch_jobs(self.viewer, session, since, task_id=task_id)
                result = viewer_attempt(task, jobs, link["arm"])
            except ArmError, httpx.HTTPError, KeyError, TypeError, ValueError:
                continue
            if self.active or trial != self.trial or trial != self.bench.book.trial:
                return
            if not result:
                # Allow delayed receipts without polling a refused task forever.
                if all(j["terminal"] for j in jobs):
                    empty_reads[task_id] = empty_reads.get(task_id, 0) + 1
                continue
            outcome = result["outcome"]
            message = (
                "Viewer task recorded a controller failure."
                if outcome == "failure"
                else "Viewer motion recorded. Physical result unverified."
            )
            self.bench.book.add("dry_result", message, result, trial=trial)
            self._count(outcome, task_id)
            self._state["outcome"] = outcome

    async def _watch_images(self):
        prior = source = None
        stable = 0
        while True:
            try:
                await asyncio.sleep(0.55)
                if self.active or self.bench.busy:
                    prior = None
                    continue
                if self.bench.book.trial != self.trial:
                    self._load_trial()
                    self.state.update(enabled=False, status="Notebook trial changed")
                    return
                pair = await self.camera.sample()
                if self.active:
                    continue
                current = _source(*pair[2:])
                if current != source:
                    prior, source = None, current
                sig = signature(*pair[:2])
                stable = 0 if changed(prior, sig) else stable + 1
                prior = sig
                if stable < 2:
                    self.state.update(status="Waiting for a steady view")
                    continue
                if (
                    source != self.previous_source or changed(self.previous, sig)
                ) and time.monotonic() - self.last_check >= 15:
                    await self._observe(pair)
                else:
                    self.state.update(status="Watching · no movement")
            except (ArmError, ValueError, httpx.HTTPError) as exc:
                prior = None
                self.state.update(
                    status=str(exc) if isinstance(exc, ArmError) else "Waiting for both cameras"
                )
                await asyncio.sleep(1)

    async def command(self, verb):
        if verb == "stop":
            return await self.bench.stop("Local supervisor requested stop.")
        if verb == "status":
            return dict(self.state)
        if self.active:
            raise ArmError("A supervised check or pickup is in progress.")
        if verb not in {"watch", "pause", "check", "pick"}:
            raise ArmError("Unknown trial command.")
        self.active = True
        try:
            watching = bool(self.watcher and not self.watcher.done())
            await self._pause()
            if self.trial != self.bench.book.trial:
                self._load_trial()
                watching = False
            if verb == "pause":
                self.state.update(enabled=False, status="Paused")
                return dict(self.state)
            if verb == "watch" and not watching:
                self.watch_since = time.time_ns()
            self.state.update(enabled=True, status="Waiting for both cameras", reason="", outcome=None)
            try:
                if verb == "pick":
                    await self._pick()
                elif verb == "check":
                    await self._observe(await self._diagnostic())
            except (ArmError, ValueError) as exc:
                self.state.update(status=str(exc), reason=str(exc), outcome="blocked")
                self.bench.book.add("dry_blocked", str(exc), trial=self.trial)
                raise
            finally:
                if watching or verb == "watch":
                    self.watcher = asyncio.create_task(self._watch())
            return dict(self.state)
        finally:
            self.active = False

    def _exclusive(self, generation, prior_usb):
        b = self.bench
        if b.generation != generation or b.book.trial != self.trial:
            raise ArmError("Pickup interrupted before submission.")
        b.idle()
        usb = b.input == "usb" and (b.fresh or b.sighted != prior_usb)
        if b.latched or b.live.connected or b.camera or usb:
            raise ArmError("Pickup requires exclusive wrist control and a cleared bench stop.")

    async def _pick(self):
        b = self.bench
        generation = b.generation
        prior_usb = b.sighted if b.input == "usb" else None
        self._exclusive(generation, prior_usb)
        pair = await self._diagnostic()
        self._exclusive(generation, prior_usb)
        session = pair[2]
        source = _source(*pair[2:])
        view = await self._observe(pair)
        self._exclusive(generation, prior_usb)
        if hold := blocker(view, pair[3]):
            self.state.update(outcome="blocked")
            b.book.add("dry_blocked", hold, trial=self.trial)
            return
        fresh = await self.camera.sample()
        self._exclusive(generation, prior_usb)
        if (
            source != _source(*fresh[2:])
            or changed(self.previous, signature(*fresh[:2]))
            or blocker(view, fresh[3])
            or time.monotonic() - self.last_check > 10
        ):
            raise ArmError("The scene changed or the inspection expired. No pickup submitted.")
        await b.ingest(fresh[0], "wrist")
        self._exclusive(generation, prior_usb)
        since = time.time_ns()
        self.state.update(status="Supervised pickup in progress", outcome="pending")
        pump = asyncio.create_task(self._pump(source))
        try:
            result = await b._request_motion("pick_cylinder", {}, source="trial")
        finally:
            pump.cancel()
            with suppress(asyncio.CancelledError):
                await pump
        if result.get("submitted") is False:
            raise ArmError(result["error"])
        # A completed agent message alone proves neither movement nor a lift.
        task_id = result.get("run_id")
        outcome, rise, jobs = "pending", None, []
        reason = "Controller evidence is unavailable. Inspect the arm before any further requests."
        if task_id:
            try:
                await asyncio.sleep(0.6)
                jobs = [
                    j for j in await fetch_jobs(self.viewer, session, since) if j["task_id"] == task_id
                ]
                commands = [c for j in jobs for c in j["commands"]]
                if not commands:
                    if result.get("outcome") == "completed" and all(
                        j["terminal"] and j["outcome"] != "unknown" for j in jobs
                    ):
                        outcome, reason = "no_motion", "No matching hardware motion recorded."
                elif all(c["arm"] == pair[3]["arm"] for c in commands):
                    outcome, reason = "unverified", "Could not verify a pickup from both views."
                    after = await self.camera.sample()
                    if source == _source(*after[2:]):
                        outcome, rise = grade_pick(jobs, await self._observe(after))
                        reason = ""
            except ArmError:
                pass
        details = {
            "outcome": outcome,
            "rise_mm": rise,
            "task_id": task_id,
            "jobs": jobs,
            "reason": reason,
        }
        message = {
            "pending": "Pickup evidence pending. Inspect the arm.",
            "no_motion": "No matching hardware motion recorded.",
        }.get(outcome, f"Pickup {outcome}.")
        if rise is not None:
            message += f" Measured rise {rise:g} mm."
        kind = "dry_result" if outcome not in {"pending", "no_motion"} else "dry_" + outcome
        if task_id not in self.counted:
            b.book.add(kind, message, details, trial=self.trial)
            self._count(outcome, task_id)
        self.state.update(status=message, outcome=outcome, reason=reason)

    async def _pump(self, source):
        while True:
            await asyncio.sleep(0.38)
            try:
                pair = await self.camera.sample()
                if (
                    source != _source(*pair[2:])
                    or self.bench.input != "wrist"
                    or self.bench.live.connected
                    or self.bench.book.trial != self.trial
                ):
                    raise ArmError("Trial source changed during pickup.")
                await self.bench.ingest(pair[0], "wrist")
            except ArmError, ValueError, httpx.HTTPError:
                if self.bench.source == "trial":
                    await self.bench.interrupt("The supervised pickup lost the paired camera feed.")
                return
