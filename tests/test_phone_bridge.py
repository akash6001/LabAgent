"""Offline relay checks. No camera, real certificate, socket or server is used."""

import io
import json
import ssl
from concurrent.futures import Future
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from rua_web import bridge

JPEG = b"\xff\xd8sample\xff\xd9"


def part(jpeg):
    length = str(len(jpeg)).encode()
    return (
        b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
        + length
        + b"\r\n\r\n"
        + jpeg
        + b"\r\n"
    )


def test_one_loopback_post_and_no_forwarded_credentials(monkeypatch):
    transport = MagicMock()
    monkeypatch.setattr(bridge, "HTTPConnection", transport)
    conn = transport.return_value
    conn.getresponse.return_value.__enter__.return_value.status = 204
    assert bridge.send_frame(JPEG)
    transport.assert_called_once_with("127.0.0.1", 8810, timeout=0.5)
    conn.request.assert_called_once_with(
        "POST",
        "/api/phone-frame",
        body=JPEG,
        headers={"X-LabAgent": "1", "Content-Type": "image/jpeg"},
    )
    conn.close.assert_called_once()
    conn.request.side_effect = OSError
    assert not bridge.send_frame(JPEG)
    assert not bridge.send_frame(b"not jpeg")
    assert conn.request.call_count == 2


def test_certificate_pin_is_checked_before_any_request(monkeypatch):
    transport = MagicMock()
    monkeypatch.setattr(bridge, "HTTPSConnection", transport)
    conn = transport.return_value
    conn.sock.getpeercert.return_value = b"another certificate"
    with pytest.raises(ssl.SSLError), bridge._get((object(), b"expected"), "/api/state"):
        pytest.fail("Unexpected certificate")
    conn.request.assert_not_called()
    conn.close.assert_called_once()


@pytest.mark.parametrize(
    "sender,source,status", [(False, "browser", "ok"), (True, "file", "ok"), (True, "browser", "error")]
)
def test_disconnected_or_non_browser_source_is_not_forwarded(monkeypatch, sender, source, status):
    state = {"sender": {"connected": sender}, "cams": {"main": {"spec": source, "status": status}}}
    get = Mock(return_value=io.BytesIO(json.dumps(state).encode()))
    monkeypatch.setattr(bridge, "_get", get)
    send = Mock()
    monkeypatch.setattr(bridge, "send_frame", send)
    with pytest.raises(ConnectionError):
        bridge._relay(None)
    get.assert_called_once_with(None, "/api/state")
    send.assert_not_called()


def test_delayed_and_truncated_frames_are_dropped(monkeypatch):
    monkeypatch.setattr(bridge, "_check_sender", Mock())
    send = Mock()
    monkeypatch.setattr(bridge, "send_frame", send)
    with pytest.raises(ConnectionError):
        bridge._forward(None, bridge.time.monotonic() - 0.5, JPEG)
    with pytest.raises(ValueError):
        bridge._read_frame(io.BytesIO(part(JPEG)[:-4]))
    send.assert_not_called()


def test_standalone_yields_to_embedded_sender(monkeypatch):
    get = Mock(return_value=io.BytesIO(b'{"phone_relay":"embedded"}'))
    monkeypatch.setattr(bridge, "_get", get)
    monkeypatch.setattr(bridge, "_certificate", lambda: None)
    bridge.main()
    get.assert_called_once_with(None, "/api/state")


def test_embedded_relay_skips_busy_late_repeated_and_excess_frames(monkeypatch):
    now = SimpleNamespace(value=1.0)
    monkeypatch.setattr(bridge, "time", SimpleNamespace(monotonic=lambda: now.value))
    worker = Mock()
    monkeypatch.setattr(bridge, "ThreadPoolExecutor", lambda **_: worker)
    send = Mock(return_value=True)
    monkeypatch.setattr(bridge, "send_frame", send)
    relay = bridge.RawRelay()
    relay.offer(JPEG, 0.1)  # slow upload
    worker.submit.assert_not_called()
    relay.offer(JPEG, 1.0)
    run, jpeg, received = worker.submit.call_args.args
    run(jpeg, received)
    send.assert_called_once_with(JPEG)
    other = JPEG.replace(b"sample", b"other")
    now.value = 1.1
    relay.offer(other, now.value)
    worker.submit.return_value.done.return_value = False
    now.value = 1.3
    relay.offer(other, now.value)
    worker.submit.return_value.done.return_value = True
    now.value = 1.4
    relay.offer(JPEG, now.value)
    worker.submit.assert_called_once()
    now.value = 1.5
    relay.offer(other, now.value)
    run, jpeg, received = worker.submit.call_args.args
    now.value = 2
    run(jpeg, received)  # expired before worker scheduling
    send.assert_called_once()


def test_relay_discards_first_duplicates_busy_and_excess_frames(monkeypatch):
    images = [JPEG.replace(b"sample", str(i).encode()) for i in (0, 0, 1, 2, 3, 4)]
    stream = io.BytesIO(b"".join(part(img) for img in images))
    stream.getheader = lambda _: "multipart/x-mixed-replace; boundary=frame"
    clock = iter([0, 0, 0.1, 0.2, 0.21, 0.24, 0.3, 0.6, 0.61])
    monkeypatch.setattr(bridge, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    monkeypatch.setattr(bridge, "_get", lambda *_: stream)
    monkeypatch.setattr(bridge, "_check_sender", Mock())
    send = Mock(return_value=True)
    monkeypatch.setattr(bridge, "send_frame", send)

    def submit(function, *args):
        result = Future()
        result.set_result(function(*args))
        if send.call_count == 1:
            result.done = Mock(side_effect=[False, True])
        return result

    worker = SimpleNamespace(submit=submit)
    monkeypatch.setattr(bridge, "ThreadPoolExecutor", lambda **_: nullcontext(worker))
    with pytest.raises(ValueError, match="ended"):
        bridge._relay(None)
    assert [call.args[0] for call in send.call_args_list] == [images[2], images[5]]
