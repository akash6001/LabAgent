"""Read controller receipts from the local RUA viewer without issuing commands."""

import math
import re
from itertools import pairwise

import httpx

from .arm import WRIST_ROLL, ArmError

_MOTION = {"move", "gripper", "joint_stream", "pose_stream", "policy_reach"}
_TERMINAL = {"completed", "stopped", "canceled"}


def _measurement(value: float, scale=1) -> float:
    if type(value) not in (int, float) or not math.isfinite(value * scale):
        raise ValueError
    return round(value * scale, 6)


def _command(action: dict) -> dict:
    record = action["record"]
    phase, command = record["phase"], record["command"]
    completion = phase["completion"]
    result = {
        "arm": action["arm"],
        "command_id": record["command_id"],
        "kind": command["kind"],
        "accepted_ns": int(record["accepted_unix_nano"]),
        "outcome": completion["outcome"],
        "limited": any(command.get(k) is not None for k in ("path_limited", "pose_limited")),
    }
    measured = phase.get("achieved") or {}
    if (xyz := measured.get("position")) is not None and len(xyz) == 3:
        result["xyz_mm"] = [_measurement(v, 1000) for v in xyz]
    if len(joints := measured.get("joints", [])) == 5:
        result["roll_rad"] = _measurement(joints[WRIST_ROLL])
    if jaw := completion.get("gripper"):
        result["gripper"] = jaw["kind"]
        result["measured_angle_rad"] = _measurement(jaw["measured_angle_radians"])
    return result


def _summarize(match: dict, trace: dict, since_ns: int) -> dict:
    run = trace.get("run")
    run_id = match["run_id"]
    if (
        trace["run_id"] != run_id
        or (run is not None and run["id"] != run_id)
        or trace["submitted_unix_nano"] != match["submitted_unix_nano"]
    ):
        raise ValueError
    phase = run["phase"] if run else {}
    rejected = trace.get("rejection") is not None
    state = phase.get("state")
    terminal = rejected or state in _TERMINAL
    uncertain = (phase.get("failure") or {}).get("stage") == "admission_unknown"
    commands = []
    short_jaw = False
    for step in run["steps"] if run else ():
        for action in step:
            record = action["record"]
            if record["command"]["kind"] not in _MOTION:
                continue
            kind = record["phase"]["kind"]
            if kind == "finished" and int(record["accepted_unix_nano"]) > since_ns:
                command = _command(action)
                commands.append(command)
                if command["kind"] == "gripper" and (
                    command.get("gripper") == "stopped_short" or command["outcome"] == "stopped_short"
                ):
                    short_jaw = True
            else:
                uncertain |= kind != "not_started"
    outcome = "unknown"
    if terminal and not uncertain and not short_jaw:
        if state != "completed" or any(c["outcome"] != "completed" or c["limited"] for c in commands):
            outcome = "failed"
        elif commands and all(c["kind"] != "gripper" or c.get("gripper") == "reached" for c in commands):
            outcome = "completed"
    return {
        "run_id": run_id,
        "task_id": match.get("task_id"),
        "submitted_ns": int(match["submitted_unix_nano"]),
        "terminal": terminal,
        "acted": bool(commands),
        "outcome": outcome,
        "commands": commands,
    }


async def fetch_jobs(
    client: httpx.AsyncClient, session: dict, since_ns: int, *, task_id: str | None = None
) -> list[dict]:
    """One entry per job, oldest first. A finished command does not prove object movement."""
    try:
        robot, sid = session["robot_id"], session["id"]
        if not robot or not sid or type(since_ns) is not int or since_ns < 0:
            raise ValueError
        query = {"robot_id": robot, "session_ids": [sid], "from_unix_nano": str(since_ns + 1)}
        if task_id is not None:
            query["task_id"] = task_id
        response = await client.post("/api/history/search", json=query, follow_redirects=False)
        history = response.raise_for_status().json()
        if history["truncated"] is not False:
            raise ArmError("RUA history truncated. Use a shorter trial interval.")
        jobs = {}
        for match in history["jobs"]:
            if (
                match.get("robot_id") != robot
                or match.get("session_id") != sid
                or (task_id is not None and match.get("task_id") != task_id)
                or int(match["submitted_unix_nano"]) <= since_ns
            ):
                continue
            run_id = match["run_id"]
            if not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", run_id):
                raise ValueError
            if run_id not in jobs:
                reply = await client.get(f"/api/job-runs/{run_id}/trace", follow_redirects=False)
                jobs[run_id] = _summarize(match, reply.raise_for_status().json(), since_ns)
        return sorted(jobs.values(), key=lambda job: (job["submitted_ns"], job["run_id"]))
    except httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError, OverflowError:
        raise ArmError("RUA trial history unavailable or inconsistent. Check the viewer.") from None


def viewer_attempt(task: dict, jobs: list[dict], arm: str) -> dict | None:
    """Count controller evidence once per finished task. Never grade from viewer prose."""
    matching = [j for j in jobs if j["task_id"] == task["id"]]
    if task["state"] != "ended" or any(not j["terminal"] for j in matching):
        return None
    acted = [j for j in matching if j["acted"] and j["commands"]]
    records = [c for j in acted for c in j["commands"]]
    commands = [c for c in records if c["arm"] == arm]
    if not commands:
        return None
    # A stop, ownership change or uncertain jaw contact is not proof of a failed pickup.
    faults = {"failed", "faulted", "tripped", "timed_out"}
    uncertain = (
        task.get("outcome") in {"stopped", "interrupted"}
        or len(commands) != len(records)
        or any(j["outcome"] == "unknown" for j in matching)
        or any(
            c["outcome"] not in faults | {"completed"} or c.get("gripper") == "stopped_short"
            for c in commands
        )
    )
    failed = not uncertain and any(c["outcome"] in faults for c in commands)
    return {
        "task_id": task["id"],
        "source": "viewer",
        "outcome": "failure" if failed else "unverified",
        "run_ids": [j["run_id"] for j in acted],
        "commands": len(commands),
    }


def grade_pick(jobs: list[dict], after: dict) -> tuple[str, float | None]:
    """Grade one supervised dry test lift. This never establishes grip security."""
    commands = [c for job in jobs for c in job["commands"]]
    if not commands:
        return ("unverified" if any(j["outcome"] == "unknown" for j in jobs) else "no_motion"), None
    if (
        len({j["task_id"] for j in jobs}) != 1
        or not jobs[0]["task_id"]
        or len({c["arm"] for c in commands}) != 1
        or len({c["command_id"] for c in commands}) != len(commands)
        or any(a["accepted_ns"] >= b["accepted_ns"] for a, b in pairwise(commands))
    ):
        return "unverified", None

    closures = [i for i, c in enumerate(commands) if c["kind"] == "gripper"]
    rise = None
    if len(closures) == 1:
        jaw = commands[closures[0]]
        following = commands[closures[0] + 1 :]
        if following and following[0]["kind"] == "move":
            lift = following[0]
            start, end = jaw.get("xyz_mm"), lift.get("xyz_mm")
            if start and end:
                rise = round(end[2] - start[2], 3)

    if any(not j["terminal"] or j["outcome"] == "unknown" for j in jobs):
        return "unverified", rise
    if any(j["acted"] and j["outcome"] == "failed" for j in jobs):
        return "failure", rise
    if len(closures) > 1 or any(c["kind"] not in {"move", "gripper"} for c in commands):
        return "unverified", rise
    if not closures or not following or after.get("grasp_verified") is False:
        return "failure", rise
    if len(following) != 1 or rise is None:
        return "unverified", rise
    # The viewer starts fully open. The pinned SO-101 profile is 0–1.5 rad
    # with a 0.03 rad tolerance. Neither travel nor a short stop proves contact.
    angle = jaw.get("measured_angle_rad")
    if jaw.get("gripper") != "reached" or angle is None or not 0.03 < angle < 1.44:
        return "unverified", rise
    if not 8 <= rise <= 12 or math.dist(start[:2], end[:2]) > 3:
        return "failure", rise
    if (
        after.get("source_visible") is not True
        or after.get("hands_near") is not False
        or after.get("grasp_verified") is not True
        or ("roll_rad" in jaw and "roll_rad" in lift and abs(lift["roll_rad"] - jaw["roll_rad"]) > 0.08)
    ):
        return "unverified", rise
    return "success", rise
