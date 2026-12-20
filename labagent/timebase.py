"""Optional local NTP comparison for WSL hosts where chronyd cannot set the clock."""

import asyncio
import math
import os
import subprocess
import time

from .arm import ArmError

MAX_OFFSET_MS = 1000
_correction = None


class ClockUnavailable(ArmError):
    """Network time could not be established independently of the arm."""


def _offset(line: str, now: float) -> int:
    fields = line.strip().split(",")
    if len(fields) != 14 or fields[-1] != "Normal":
        raise ValueError("Clock is not synchronized.")
    stratum, reference, correction, last, rms = map(float, fields[2:7])
    delay, dispersion, update = map(float, fields[10:13])
    # Positive means system time is behind NTP. Never make an old receipt younger.
    if not (
        2 <= stratum <= 10
        and 0 < update <= 4096
        and -1 <= now - reference <= min(4096, 2 * update + 30)
        and 0 <= correction <= MAX_OFFSET_MS / 1000
        and abs(last) < 0.05
        and 0 <= rms < 0.05
        and delay >= 0
        and dispersion >= 0
        and delay / 2 + dispersion <= 0.125
    ):
        raise ValueError("Unreliable clock reference.")
    return math.ceil(correction * 1e9)


def _tracking():
    return subprocess.run(
        ["/usr/bin/chronyc", "-h", "::1", "-n", "-c", "tracking"],
        capture_output=True,
        text=True,
        check=True,
        timeout=2,
    ).stdout


def _read():
    # WSL's host clock and Ubuntu's NTP daemon can share UDP 323 with SO_REUSEPORT.
    # A new client port can reach either. PHC0 only repeats the host's wall time.
    for _ in range(12):
        line = _tracking()
        if not line.startswith("50484330,PHC0,1,"):
            return _offset(line, time.time())
    raise ValueError("Only the host hardware clock answered.")


async def maintain():
    global _correction
    while True:
        try:
            value = await asyncio.to_thread(_read)
            _correction = value, time.monotonic(), time.time()
        except ValueError, OSError, subprocess.SubprocessError:
            _correction = None
        await asyncio.sleep(15)


def correction_ns():
    if os.getenv("LABAGENT_WSL_CHRONY") != "1":
        return 0
    if _correction is not None:
        value, stamp, wall = _correction
        age = time.monotonic() - stamp
        if 0 <= age <= 30 and abs(time.time() - wall - age) < 0.05:
            return value
    raise ClockUnavailable("Waiting for a reliable WSL network time reference.")
