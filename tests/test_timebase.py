import time
from types import SimpleNamespace

import pytest

from labagent import timebase
from labagent.arm import ArmError, _ExpiredSample, check_state


def tracking(offset=0.55):
    return f"DEADBEEF,192.0.2.1,3,{time.time() - 10},{offset},0.002,0.001,0,0,0,0.12,0.002,64,Normal"


def test_network_reference_skips_host_clock(monkeypatch):
    replies = iter(["50484330,PHC0,1,0", tracking(0.5)])
    monkeypatch.setattr(timebase, "_tracking", lambda: next(replies))
    assert timebase._read() == 500_000_000


@pytest.mark.parametrize(
    "sample",
    [
        tracking(-0.1),
        tracking(2),
        tracking(float("nan")),
        tracking().replace("Normal", "Not synchronised"),
        "bad",
    ],
)
def test_unusable_time_reference(sample):
    with pytest.raises(ValueError):
        timebase._offset(sample, time.time())


def test_missing_or_expired_reference_fails_closed(monkeypatch):
    monkeypatch.setenv("LABAGENT_WSL_CHRONY", "1")
    for reference in (
        None,
        (500_000_000, time.monotonic() - 31, time.time() - 31),
        (500_000_000, time.monotonic(), time.time() - 2),
    ):
        monkeypatch.setattr(timebase, "_correction", reference)
        with pytest.raises(ArmError):
            timebase.correction_ns()


def test_network_time_correction_only_ages_samples(monkeypatch):
    monkeypatch.setenv("LABAGENT_WSL_CHRONY", "1")
    monkeypatch.setattr(timebase, "_correction", (550_000_000, time.monotonic(), time.time()))
    sample = SimpleNamespace(
        interlocks=[],
        active_trip=None,
        recovery_issue=None,
        fault=None,
        measured_joints=[0] * 5,
        gripper_opening=0.5,
        sampled_unix_nano=SimpleNamespace(root=time.time_ns() + 480_000_000),
    )
    check_state(sample)
    sample.sampled_unix_nano.root = time.time_ns() - 210_000_000
    with pytest.raises(_ExpiredSample):
        check_state(sample)
