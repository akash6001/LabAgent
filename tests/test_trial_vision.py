"""Dry trial observer tests using only in-memory HTTP responses."""

import base64
import json

import httpx
import pytest

from labagent import trial_vision
from labagent.arm import ArmError

WRIST = b"\xff\xd8wrist\xff\xd9"
PHONE = b"\xff\xd8phone\xff\xd9"
KEY = "private-observer-key"
OBSERVATION = {
    "source_visible": True,
    "receiver_visible": None,
    "hands_near": None,
    "grasp_verified": False,
    "tilt_right": False,
    "aligned_over_receiver": None,
    "description": "The cylinder is upright beside the open jaws.",
    "reason": "The phone view may show the same cylinder. The work area is partly obscured.",
}


def reply(text, *, status="completed"):
    message = {
        "type": "message",
        "role": "assistant",
        "content": [{"type": "output_text", "text": text}],
    }
    return httpx.Response(200, json={"status": status, "output": [{"type": "reasoning"}, message]})


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    monkeypatch.delenv("LABAGENT_REASONING_MODEL", raising=False)
    calls = []
    client = httpx.AsyncClient

    def install(response):
        def handle(request):
            calls.append(request)
            if isinstance(response, Exception):
                raise response
            return response

        monkeypatch.setattr(
            trial_vision.httpx,
            "AsyncClient",
            lambda **kwargs: client(transport=httpx.MockTransport(handle), **kwargs),
        )
        return calls

    return install


async def test_one_structured_request_preserves_unknowns_and_camera_order(api):
    calls = api(reply(json.dumps(OBSERVATION)))
    assert await trial_vision.assess(WRIST, PHONE) == OBSERVATION
    (request,) = calls
    assert str(request.url) == "https://api.openai.com/v1/responses"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    body = json.loads(request.content)
    assert body["model"] == "gpt-6.3-astra" and body["service_tier"] == "fast"
    assert body["store"] is False and "tools" not in body and KEY not in request.content.decode()
    (user,) = body["input"]
    assert user["role"] == "user"
    wrist_label, wrist, phone_label, phone = user["content"]
    assert wrist_label == {"type": "input_text", "text": "RUA wrist"}
    assert phone_label == {"type": "input_text", "text": "External phone"}
    for part, frame in ((wrist, WRIST), (phone, PHONE)):
        assert part["type"] == "input_image"
        assert part["image_url"] == "data:image/jpeg;base64," + base64.b64encode(frame).decode()
    fmt = body["text"]["format"]
    assert fmt["type"] == "json_schema" and fmt["strict"] is True
    schema = fmt["schema"]
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == schema["properties"].keys() == OBSERVATION.keys()
    for field in OBSERVATION.keys() - {"description", "reason"}:
        assert set(schema["properties"][field]["type"]) == {"boolean", "null"}
    for phrase in ("physically distinct", "same object", "cup", "wrist toward fingertips", "empty"):
        assert phrase in body["instructions"]


async def test_configured_model_and_visible_hand_blocker(api, monkeypatch):
    monkeypatch.setenv("LABAGENT_REASONING_MODEL", "configured-astra")
    assessment = OBSERVATION | {
        "receiver_visible": False,
        "hands_near": True,
        "reason": "A hand is near the wrist and the second vessel is a cup.",
    }
    calls = api(reply(json.dumps(assessment)))
    assert await trial_vision.assess(WRIST, PHONE) == assessment
    assert json.loads(calls[0].content)["model"] == "configured-astra"


@pytest.mark.parametrize(
    "patch",
    [
        {"source_visible": "true"},
        {"hands_near": 0},
        {"hands_near": []},
        {"grasp_verified": 1},
        {"source_visible": False, "grasp_verified": True},
        {"source_visible": None, "tilt_right": True},
        {"receiver_visible": False, "aligned_over_receiver": True},
        {"receiver_visible": None, "aligned_over_receiver": True},
        {"description": "  "},
        {"description": "x" * 321},
        {"reason": "x" * 241},
        {"reason": None},
        {"description": KEY},
        {"reason": "data:image/jpeg;base64," + base64.b64encode(PHONE).decode()},
        {"move_arm": True},
    ],
)
async def test_refuse_invalid_types_inconsistent_claims_and_private_echoes(api, patch):
    calls = api(reply(json.dumps(OBSERVATION | patch)))
    with pytest.raises(ArmError, match="no usable assessment") as error:
        await trial_vision.assess(WRIST, PHONE)
    assert len(calls) == 1 and KEY not in str(error.value)


@pytest.mark.parametrize(
    "response",
    [
        reply("not json"),
        reply("{}"),
        reply(json.dumps(OBSERVATION)[:-1] + ', "hands_near": false}'),
        reply(json.dumps(OBSERVATION), status="incomplete"),
        httpx.Response(200, json={"status": "completed", "output": [{"type": "function_call"}]}),
        httpx.Response(403, text=KEY),
        httpx.ReadTimeout(KEY),
    ],
)
async def test_no_retries_or_error_disclosure(api, response):
    calls = api(response)
    with pytest.raises(ArmError) as error:
        await trial_vision.assess(WRIST, PHONE)
    assert len(calls) == 1 and KEY not in str(error.value)


async def test_require_two_distinct_images_and_credentials_before_submission(api, monkeypatch):
    calls = api(httpx.Response(500))
    for pair in [(b"", PHONE), (WRIST, None), (WRIST, WRIST), (WRIST, PHONE[:-2])]:
        with pytest.raises(ArmError):
            await trial_vision.assess(*pair)
    monkeypatch.delenv("OPENAI_API_KEY")
    with pytest.raises(ArmError, match="OPENAI_API_KEY"):
        await trial_vision.assess(WRIST, PHONE)
    assert not calls
