"""Read-only guided capture of an operator-demonstrated SO-101 path."""

import argparse
import asyncio
from pathlib import Path

from dotenv import load_dotenv
from pydantic import ValidationError

from .arm import (
    DEFAULT_PATH,
    POSES,
    RIGHT_TILT,
    TOLERANCE,
    ArmError,
    Profile,
    _check_wrist_joint,
    _distance,
    _right_tilt,
    check_state,
    connection,
)


async def _sample(arm):
    async with asyncio.timeout(4):
        a = await arm.state()
        check_state(a)
        await asyncio.sleep(0.35)
        b = await arm.state()
        check_state(b)
    if (
        a.mode not in {"disabled", "holding"}
        or b.mode != a.mode
        or a.active_command
        or b.active_command
        or a.revision != b.revision
        or a.sampled_unix_nano == b.sampled_unix_nano
        or _distance(a.measured_joints, b.measured_joints) > 0.015
        or abs(a.gripper_opening - b.gripper_opening) > 0.015
    ):
        raise ArmError("No stable pair of fresh samples. Inspect the pose and retry.")
    return b


class Teacher:
    """Accept only ordered, measured poses. No user-supplied joint targets."""

    def __init__(self, path: str | Path = DEFAULT_PATH):
        self.path = Path(path)
        self._reading = False
        self.reset()

    def _check_idle(self):
        if self._reading:
            raise ArmError("A sample is already in progress.")

    def reset(self) -> None:
        self._check_idle()
        self._identity = None
        self._samples = {}

    def status(self) -> dict:
        remaining = (*POSES, "return")[len(self._samples) :]
        return {
            "next": remaining[0] if remaining else None,
            "poses": list(self._samples),
            "openings": {name: s.gripper_opening for name, s in self._samples.items()},
            "saved": self.path.exists(),
        }

    async def record(self, pose: str) -> dict:
        self._check_idle()
        if self.path.exists():
            raise ArmError("Profile already exists. Back it up before reteaching.")
        if not pose or self.status()["next"] != pose:
            raise ArmError("Follow the teaching poses in order.")
        self._reading = True
        try:
            async with connection() as (client, arm, identity, _):
                if self._identity and self._identity != identity:
                    raise ArmError("Hardware assignment changed. Start teaching again.")
                if pose in {"above", "tilt"}:
                    await _check_wrist_joint(client)
                sample = await _sample(arm)
            opening = sample.gripper_opening
            if not 0 <= opening <= 1:
                raise ArmError("Gripper reading outside the calibrated range.")
            if self._samples:
                home = self._samples["home"]
                if pose in {"approach", "grasp", "return"}:
                    if abs(home.gripper_opening - opening) > 0.05:
                        raise ArmError("Expected the same open jaw position as home.")
                elif opening >= home.gripper_opening - 0.05:
                    raise ArmError("Expected a secure grip on the empty tube.")
                if pose == "tilt" and not _right_tilt(
                    self._samples["above"].measured_joints, sample.measured_joints
                ):
                    raise ArmError(RIGHT_TILT)
                if (
                    pose == "return"
                    and _distance(sample.measured_joints, home.measured_joints) > TOLERANCE
                ):
                    raise ArmError("Return did not match the taught home pose.")
            self._identity = identity
            self._samples[pose] = sample
            return self.status()
        finally:
            self._reading = False

    def save(self, close: float, held_min: float, held_max: float) -> None:
        self._check_idle()
        if self.status()["next"]:
            raise ArmError("Complete the empty pickup, tip and return before saving.")
        try:
            profile = Profile(
                **self._identity,
                poses={key: self._samples[key].measured_joints for key in POSES},
                opened=self._samples["home"].gripper_opening,
                close=close,
                held_min=held_min,
                held_max=held_max,
            )
        except ValidationError as exc:
            raise ArmError(
                "Check poses and gripper values. Require 0 ≤ close < min < max < open − 0.05."
            ) from exc
        for key in ("lift", "above", "tilt"):
            if not profile.held_min <= self._samples[key].gripper_opening <= profile.held_max:
                raise ArmError(f"Measured grip at {key} falls outside the specified range.")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("x", encoding="utf-8") as out:
                out.write(profile.model_dump_json(indent=2) + "\n")
        except FileExistsError as exc:
            raise ArmError("Profile already exists. Back it up before reteaching.") from exc
        except OSError as exc:
            raise ArmError("Cannot save the local arm profile. Check file permissions.") from exc


async def capture(teacher):
    print("Read-only capture. Supervise locally. Use an EMPTY tube and open cup.")
    print("Only use the operator's calibrated RUA controls. Keep clear of powered motion.")
    for name, prompt in [
        ("home", "Home with jaws open."),
        ("approach", "Clear approach to the tube stand."),
        ("grasp", "Open jaws in pickup position around the tube."),
        ("lift", "Grasp the tube, then lift clear of the stand."),
        ("above", "Carry upright to the pouring position over the open cup."),
        ("tilt", f"{RIGHT_TILT} Keep the lip over the cup and check clearance."),
        ("return", "Retrace above, lift, grasp. Release into the stand, then approach and home."),
    ]:
        input(f"{prompt} Press Enter when stationary. ")
        await teacher.record(name)
        sample = teacher._samples[name]
        print(f"{name}: joints {sample.measured_joints}, jaw {sample.gripper_opening:.4f}")
    print("Use calibrated values from repeated supervised dry grips, normalized from 0 to 1.")
    close = float(input("Tested closing command for this tube: "))
    held_min = float(input("Minimum observed secure grip opening (above the close command): "))
    held_max = float(input("Maximum observed secure grip opening: "))
    if input("Type SAVE to store this reviewed path: ") == "SAVE":
        teacher.save(close, held_min, held_max)
        print(f"Saved {teacher.path}. This command did not actuate the robot.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--path", type=Path, default=DEFAULT_PATH)
    path = parser.parse_args().path
    load_dotenv(".env")
    load_dotenv(".labagent/robot.env")
    if path.exists():
        parser.error("Profile exists. Back it up or choose a new --path.")
    try:
        asyncio.run(capture(Teacher(path)))
    except (ArmError, OSError, ValidationError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
