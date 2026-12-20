"""Offline tests for the one-image observation request."""

import base64
import json

import httpx
import pytest

from labagent import sight
from labagent.arm import ArmError

FRAME = b"\xff\xd8private-image\xff\xd9"
DATA_URL = "data:image/jpeg;base64," + base64.b64encode(FRAME).decode()


@pytest.fixture
def calls(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "private-test-key")
    requests = []
    original = httpx.AsyncClient

    def install(reply):
        def respond(request):
            requests.append(request)
            if isinstance(reply, Exception):
                raise reply
            return reply

        monkeypatch.setattr(
            sight.httpx,
            "AsyncClient",
            lambda **kw: original(transport=httpx.MockTransport(respond), **kw),
        )
        return requests

    return install


async def test_one_image_no_tools_or_storage(calls):
    message = {
        "type": "message",
        "role": "assistant",
        "content": [{"type": "output_text", "text": " The open cup is visible. "}],
    }
    requests = calls(
        httpx.Response(200, json={"status": "completed", "output": [{"type": "reasoning"}, message]})
    )
    assert await sight.describe(FRAME) == "The open cup is visible."
    (request,) = requests
    assert str(request.url) == "https://api.openai.com/v1/responses"
    assert request.headers["authorization"] == "Bearer private-test-key"
    body = json.loads(request.content)
    assert body["model"] == "gpt-6.3-astra" and body["service_tier"] == "fast"
    assert body["store"] is False and "tools" not in body
    assert body["input"] == [
        {"role": "user", "content": [{"type": "input_image", "image_url": DATA_URL}]}
    ]


@pytest.mark.parametrize(
    "reply",
    [
        httpx.ReadTimeout("private-test-key " + DATA_URL),
        httpx.Response(403, text="private-test-key " + DATA_URL),
        httpx.Response(200, text="private-test-key " + DATA_URL),
        httpx.Response(200, json={"status": "incomplete"}),
        httpx.Response(200, json={"status": "completed", "output": [{"type": "function_call"}]}),
    ],
)
async def test_no_retry_or_disclosure(calls, reply):
    requests = calls(reply)
    with pytest.raises(ArmError) as error:
        await sight.describe(FRAME)
    assert len(requests) == 1
    assert "private-test-key" not in str(error.value) and DATA_URL not in str(error.value)


async def test_require_frame_and_credentials_before_request(calls, monkeypatch):
    requests = calls(httpx.Response(500))
    with pytest.raises(ArmError):
        await sight.describe(b"")
    monkeypatch.delenv("OPENAI_API_KEY")
    with pytest.raises(ArmError):
        await sight.describe(FRAME)
    assert not requests
