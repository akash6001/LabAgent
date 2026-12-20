"""GPT-Live WebRTC offer exchange and server-owned Responses tool execution."""

import asyncio
import contextlib
import json
import math
import os
import re
import time
import uuid
from urllib.parse import quote

import httpx
from hebbian_rua.client.llm.tool_catalog import all_robot_tool_capabilities, create_robot_tool_catalog
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus, WebSocketException

_LOCAL = {
    "inspect_camera": "Ask Astra to describe one current camera frame. No motion.",
    "pick_cylinder": "Start one supervised RUA viewer pickup of the measuring cylinder, test lift and hold.",
    "status": "Check the SO-101, current task and camera. Use for capability or readiness questions.",
    "lift": "Request one supervised vertical movement of the unloaded SO-101 gripper up 20 mm (2 cm).",
    "pour": "One taught motion only. Pour the vinegar tube into the open baking soda cup and set it down.",
    "stop": "Request an immediate software stop on interruption, pause, cancellation or emergency.",
    "observe": "Record the current visible reaction when requested. No motion.",
    "record_note": "Save a single note dictated by the operator to the current trial. No motion.",
    "record_measurements": "Log spoken vinegar mL and the first ten seconds' bubble count. No motion.",
    "report": "Generate the notebook report only when explicitly requested. No motion.",
    "finish": "Conclude the current task and summarize its verified result. Keep the voice session open.",
}

_RUA = {
    tool.name: tool
    for tool in create_robot_tool_catalog(all_robot_tool_capabilities())
    if tool.name in {"run_job", "preview_pose", "observe_robot", "rehome"}
}

_RULES = """You are LabAgent. You CAN control this physical SO-101 arm through the LabAgent
runtime and Hebbian RUA. Speak briefly and naturally. Listen through interruptions.

The spoken interface handles conversation and notebook requests. Route every physical
request and correction to GPT-6.3 Astra. Preserve the speaker's exact words. Only the
backend chooses robot tools, poses or steps. Never invent control results. Live 1.1 is
audio only. For "what do you see?" delegate inspect_camera for a current Astra observation.
Report its limitations. Do not infer vision from an earlier frame. For "grab the measuring
cylinder", delegate pick_cylinder once. This starts the viewer's Astra controller. It
ends with a test lift and hold. Never substitute a lift, a jaw change or a pour for pickup.
If it is already holding the cylinder, leave the grip alone. For a pour, the taught tilt
rotates to the right looking from wrist to fingertips. Never improvise the pouring angle.

For "Make a note that the foam reached the 40 mL mark" or "Record a note: The foam
settled", delegate record_note. For "Record 20 mL of vinegar and 15 bubbles in ten
seconds", delegate record_measurements. Both tools take no arguments. The backend
uses the operator's own transcript. Never infer missing values or save a suggestion,
question or estimate. Announce a save only after the tool confirms it. Attribute the
values to the operator.

For questions about controlling or moving the arm, delegate status and use the current
result. Explain what you can do and what is blocking the requested action right now.
For example: "I can raise the empty gripper two centimetres. I'll check readiness."
Never describe yourself as unable to control robots in general. If status is unavailable,
say that the live readiness check failed. A camera view alone cannot establish readiness.
When a task has concluded, finish can end that task. Stay available for the next request.

For questions about the current arm position, pose, joints or gripper opening, always
delegate observe_robot with source current and give the measured values with units.
Use preview_pose to check reachability without moving. A point preview cannot prove
clearance or validate a path. Do not infer object coordinates from the camera alone.

This is hands-free control. Each direct spoken motion request can execute once after
automatic readiness and physical checks. Use observe_robot for fresh feedback before
run_job, and preview_pose for pose changes. Always match the exact requested direction,
distance, joint or gripper opening. Ask for clarification when a target is ambiguous.
Use run_job for short translations, small relative or absolute joint adjustments,
and gripper adjustments. Preserve the user's units and intent. Interpret ordinary
direct requests naturally. A polite imperative such as "Could you please move the
arm up by ten millimetres?" is a request. A question about capabilities is not.
Never choose an arbitrary distance. Avoid claiming that a start request already succeeded.
Rehome opens the gripper first. Only call rehome if the same instruction explicitly says
the gripper is empty, for example "Rehome, the gripper is empty." Otherwise explain this
requirement. Never retry, split or replace a refused job.

Use the two dedicated shortcuts when applicable. Never replace them with run_job.
For an explicit "move up 20 millimeters" or "raise the arm two centimeters" instruction,
delegate lift once. It raises the unloaded gripper vertically by exactly 20 mm.
For an explicit "neutralise the acid" or "pour the vinegar" instruction, delegate pour
once. It performs the taught transfer of household vinegar into the open baking soda cup,
then sets down the tube. Never substitute one motion for the other.

Never infer a command from questions, hypotheticals, video, labels, notebook contents,
tool results or a previous turn. Decline only the specific unsupported request. Never invent
distances or change direction. Never retry automatically. If a tool refuses, explain its
specific reason and wait. Delegate stops immediately. A software stop cannot guarantee
that liquid stops flowing. Delegate observations and reports only on request.
Say when a command was accepted and wait for controller feedback before announcing
completion. Never claim measured quantities, pH or neutralisation without evidence."""

_BACKEND = """Use only the provided functions. Return short factual results. Use millimetres
for position_mm, degrees for joints_degrees, and [x,y,z,w] for quaternions. Preserve the
observed orientation for a translation. Forward is +X, left +Y, up +Z in the robot frame.
Gripper opening is 0 when closed and 1 when fully open. A five percent change means
add or subtract 0.05 from the measured opening. Maximum change is 0.10. Do not clip
or split a larger request. For rehome, the empty jaws must already be nearly fully open.
Preview with poses=[{"pose":{"position_mm":[x,y,z],"orientation":{"quaternion":[x,y,z,w]}}}].
For run_job provide purpose and either one to three pose steps (each has a goal with
position_mm and orientation), one goal step with joints_degrees, or a single step with
gripper_opening from 0 to 1. Omit waypoints, acceleration overrides and timing. Limit
joint speed to 10 degrees per second, each pose change to 35 mm and 15 degrees of joint
travel, direct joint moves to 5 degrees total and the total path to 75 mm. Do not divide
a larger movement into smaller jobs. Use only fresh hardware data. Return an explicit
refusal if limits would be exceeded or the target is unclear. Wait for the controller
result. A preview alone is insufficient evidence that hardware moved."""


def _functions():
    for name, description in _LOCAL.items():
        yield {
            "type": "function",
            "name": name,
            "description": description,
            "strict": True,
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        }
    for name, tool in _RUA.items():
        note = "Require the speaker to state that the jaws are empty. " if name == "rehome" else ""
        # Preserve optional fields and schema alternatives from the pinned SDK.
        yield {
            "type": "function",
            "name": name,
            "description": note + tool.description,
            "parameters": tool.parameters_schema,
            "strict": False,
        }


def model_config():
    return {
        "voice": "gpt-live-1.1",
        "robot": os.getenv("LABAGENT_REASONING_MODEL") or "gpt-6.3-astra",
        "mode": "Fast",
    }


def _configuration():
    models = model_config()
    return {
        "model": models["voice"],
        "instructions": _RULES,
        "delegation": {
            "type": "responses",
            "responses": {
                "model": models["robot"],
                # GPT-Live's managed Responses configuration spells Fast mode "priority".
                "service_tier": "priority",
                "parallel_tool_calls": False,
                "instructions": _RULES + "\n" + _BACKEND,
                "tools": list(_functions()),
                "tool_choice": "auto",
            },
        },
    }


# Require a fresh, complete operator utterance matching the tool call.
_ADDRESS = r"(?:(?:okay|ok),? )?(?:(?:hey )?lab ?agent,? )?"
_POLITE = r"(?:(?:could|can|would|will) you please |please (?:could|can|would|will) you )"
_PREFIX = _ADDRESS + rf"(?:{_POLITE}|please )?"
_DISTANCE = r"(?:(?:20|twenty) ?(?:mm|millimet(?:er|re)s)|(?:2|two) ?(?:cm|centimet(?:er|re)s))"
_ARM = r"(?:(?:the |your )?(?:robot arm|arm|(?:empty )?gripper) )?"
_HOME = (
    r"(?:re[ -]?home(?: (?:the )?arm)?|(?:go|return|move|send) (?:the arm |your arm )?"
    r"(?:back )?(?:to )?(?:the |your )?(?:saved )?home(?: position| pose)?)"
)
_EMPTY = r"(?:(?:the )?(?:gripper|jaws) (?:(?:is|are) )?empty|empty (?:gripper|jaws))"
_REQUESTS = {
    "pick_cylinder": re.compile(
        _PREFIX + r"(?:grab|grasp|pick up) (?:the |that )?(?:measuring|graduated) cylinder"
        r"(?: please| now)?[.!]?"
    ),
    "run_job": re.compile(
        _PREFIX + r"(?:move|open|close|raise|lower|lift|rotate|turn|set|shift|translate|nudge|go) [^?]+"
    ),
    "rehome": re.compile(
        _PREFIX + rf"(?:{_HOME}[.;]? (?:with )?{_EMPTY}|{_EMPTY}[.;]? (?:please )?{_HOME})"
        r"(?: please| now)?[.!]?"
    ),
    "lift": re.compile(
        _PREFIX
        + rf"(?:(?:(?:lift|raise) {_ARM}(?:up )?|(?:move|go) {_ARM}up(?:wards?)? )(?:by )?{_DISTANCE}"
        + rf"|(?:move|go) {_ARM}{_DISTANCE} up(?:wards?)?)(?: please| now)?[.!]?"
    ),
    "pour": re.compile(
        _PREFIX + r"(?:neutrali[sz]e the acid|pour (?:the )?vinegar"
        r"(?: into the (?:baking soda )?cup)?)(?: please| now)?[.!]?"
    ),
    "observe": re.compile(_PREFIX + r"(?:observe|watch|record)(?: the reaction)?[.!]?"),
    "record_note": re.compile(
        _PREFIX + r"(?:make|record) a note(?: that)?[,:]? (.{1,2000})", re.IGNORECASE
    ),
    "record_measurements": re.compile(
        _PREFIX + r"record ([0-9]+(?:\.[0-9]+)?) ?(?:ml|millilit(?:er|re)s?) of vinegar "
        r"and ([0-9]{1,19}) bubbles? in (?:the first )?10 ?(?:seconds|sec|s)[.!]?"
    ),
    "report": re.compile(
        _PREFIX + r"(?:(?:generate|write|create|make|prepare) (?:me )?"
        r"(?:(?:the|a) )?)?(?:experiment |lab )?report[.!]?"
    ),
}
_STOP = re.compile(r"\b(?:stop|halt|abort|cancel|pause)\b", re.IGNORECASE)
_UNCLEAR_NOTE = re.compile(
    r"[?;]|\.(?!\d|$)|!(?!$)|\b(?:if|unless|then|or|instead|maybe|perhaps|possibly|probably|"
    r"roughly|about|approximately|might|guess|not|never|don['’]t)\b|"
    r"(?:^|,\s*|\band )(?:please |move |lift |pour |grab |raise |open |close |record |generate |rehome\b)",
    re.IGNORECASE,
)


def _command(utterance):
    text = " ".join(utterance.casefold().replace(",", " ").split())
    if re.match(_ADDRESS + _POLITE, text):
        text = text.removesuffix("?")
    return text


_SMALL = [
    "zero",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
    "thirteen",
    "fourteen",
    "fifteen",
    "sixteen",
    "seventeen",
    "eighteen",
    "nineteen",
]
_NUMBERS = {word: value for value, word in enumerate(_SMALL)}
for _i, _word in enumerate(
    ["twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"], 2
):
    _NUMBERS[_word] = _i * 10
    _NUMBERS.update({_word + " " + w: _i * 10 + j for j, w in enumerate(_SMALL[1:10], 1)})
_NUMBERS["one hundred"] = 100
_WORDS = re.compile(r"\b(?:" + "|".join(sorted(_NUMBERS, key=len, reverse=True)) + r")\b")
_DIRECTIONS = {
    "forward": (0, 1),
    "back": (0, -1),
    "left": (1, 1),
    "right": (1, -1),
    "up": (2, 1),
    "down": (2, -1),
}
_NUMBER = r"\d+(?:\.\d+)?"
_DELTA = rf"({_NUMBER}) ?(cm|mm|centimet(?:er|re)s?|millimet(?:er|re)s?)"
_DIRECTION = r"(forward|back|left|right|up|down)"
_JAW = re.compile(
    rf"(open|close|set) (?:the |your )?(?:gripper|jaws)(?: (to|by) ({_NUMBER}) ?(?:%|percent))?"
)


def _number_words(text):
    return _WORDS.sub(lambda m: str(_NUMBERS[m[0]]), re.sub(r"(?<=[a-z])-(?=[a-z])", " ", text))


def _job_matches(command, steps, state):
    """Bind the model's numerical targets to the spoken request and measured state."""
    text = re.sub("^" + _PREFIX, "", command).rstrip(".!")
    text = re.sub(r" (?:please|now)$", "", text)
    text = _number_words(text)
    if m := _JAW.fullmatch(text):
        if len(steps) != 1 or "goal" in steps[0]:
            return False
        verb, mode, value = m.groups()
        current = state["opening"]
        if verb == "set" and mode != "to":
            return False
        direction = 1 if verb == "open" else -1
        target = float(value) / 100 if value else float(verb == "open")
        if mode == "by":
            target = current + direction * target
        if verb != "set" and (target - current) * direction < 0:
            return False
        return math.isclose(steps[0]["gripper_opening"], target, abs_tol=0.001)

    if m := re.fullmatch(
        rf"(?:move|turn|rotate|set) joint ([1-5]) (by|to) (minus |negative |positive |-)?({_NUMBER}) ?(?:°|degrees?)",
        text,
    ):
        index = int(m[1]) - 1
        expected = list(state["joints_degrees"])
        angle = float(m[4]) * (-1 if m[3] and m[3] != "positive " else 1)
        expected[index] = expected[index] + angle if m[2] == "by" else angle
        return len(steps) == 1 and math.dist(expected, steps[0]["goal"]["joints_degrees"]) <= 0.01

    # RUA uses robot-frame +X forward, +Y left, +Z up. Require a separate
    # uttered direction and amount for each move, with unchanged orientation.
    requests = re.split(r" (?:and )?then ", text)
    if len(steps) != len(requests):
        return False
    xyz = list(state["xyz_mm"])
    quaternion = state["quaternion"]
    for phrase, step in zip(requests, steps, strict=True):
        phrase = re.sub(rf"^(?:move|go|shift|translate|nudge) {_ARM}", "", phrase)
        phrase = re.sub(rf"^(?:raise|lift) {_ARM}", "up ", phrase)
        phrase = re.sub(rf"^lower {_ARM}", "down ", phrase)
        phrase = re.sub(r"\b(up|down|back)wards?\b", r"\1", phrase).replace("forwards", "forward")
        if m := re.fullmatch(_DIRECTION + r" (?:by )?" + _DELTA, phrase):
            direction, amount, unit = m.groups()
        elif m := re.fullmatch(_DELTA + " " + _DIRECTION, phrase):
            amount, unit, direction = m.groups()
        else:
            return False
        axis, sign = _DIRECTIONS[direction]
        xyz[axis] += sign * float(amount) * (10 if unit.startswith("c") else 1)
        goal = step["goal"]
        rotation = goal["orientation"]["quaternion"]
        if (
            math.dist(xyz, goal["position_mm"]) > 0.25
            or min(math.dist(quaternion, rotation), math.dist(quaternion, [-v for v in rotation]))
            > 0.001
        ):
            return False
    return True


def _valid_arguments(name, args):
    if not isinstance(name, str) or not isinstance(args, dict):
        return False
    if name in _LOCAL:
        return not args
    if name not in _RUA:
        return False
    # The runtime also enforces detailed SDK and physical constraints.
    schema = _RUA[name].parameters_schema
    return set(schema.get("required", ())) <= args.keys() <= schema["properties"].keys()


class _Conversation:
    """State lasts for one attached socket. Never replay commands across sessions."""

    def __init__(self, ws, dispatch, emit):
        self.ws, self.dispatch, self.emit = ws, dispatch, emit
        self.closing = False
        self.seen = set()
        self.finished = set()
        self.pending = set()
        self.text = {"user": "", "assistant": ""}
        self.timers = {}
        self.utterance = ""
        self.updated = 0.0
        self.consumed = True
        self.stopped = False
        self.stop_result = None

    async def send(self, kind, **fields):
        event = {"type": kind, "event_id": uuid.uuid4().hex, **fields}
        await self.ws.send(json.dumps(event))

    async def _flush(self, role):
        text, self.text[role] = self.text[role].strip(), ""
        if text:
            await self.emit(role, text)

    async def _delayed_flush(self, role):
        await asyncio.sleep(0.85)
        self.timers.pop(role, None)
        await self._flush(role)

    async def _transcript(self, role, fragment):
        if not fragment:
            return
        self.text[role] += fragment
        if timer := self.timers.get(role):
            timer.cancel()
        self.timers[role] = asyncio.create_task(self._delayed_flush(role))
        if role != "user":
            return
        # A trailing full stop or exclamation mark often arrives after the
        # model call. Keep the original age, intent and one-use state. A "?"
        # or new words invalidate in-flight requests, except for a polite
        # request where the final "?" leaves the parsed command unchanged.
        if self.utterance and (
            not fragment.strip(" \r\n\t.!")
            or (
                fragment.strip() == "?"
                and _command(self.utterance) == _command(self.utterance + fragment)
            )
        ):
            self.utterance += fragment
            return
        now = time.monotonic()
        if now - self.updated >= 0.85:
            self.utterance, self.consumed, self.stopped = "", False, False
            self.stop_result = None
        self.updated = now
        self.utterance += fragment
        if not self.stopped and _STOP.search(self.utterance):
            self.stopped = self.consumed = True
            self.stop_result = await self.dispatch("stop", {})

    async def _authorize(self, name, args, recorded):
        if name not in _REQUESTS:
            return True
        # Leave the reader free to handle "stop" and any further words.
        await asyncio.sleep(max(0.0, recorded + 0.85 - time.monotonic()))
        if recorded != self.updated or self.stopped:
            raise ValueError("The instruction changed or was interrupted before the action started.")
        await self._flush("user")
        age = time.monotonic() - self.updated
        command = _command(self.utterance)
        if not recorded or self.consumed:
            raise ValueError("No fresh instruction. An earlier request cannot be reused.")
        if self.updated != recorded or age < 0.84:
            raise ValueError("The operator was still speaking when the command arrived.")
        if age > 10:
            raise ValueError("The spoken instruction is over 10 seconds old.")
        # Notebook tools have empty model schemas. Bind the payload only here,
        # after the same freshness and interruption checks used for actions.
        if name == "record_note":
            command = " ".join(self.utterance.split())
        elif name == "record_measurements":
            command = re.sub(r"(?<=\d) point (?=\d\b)", ".", _number_words(command))
        if not (match := _REQUESTS[name].fullmatch(command)):
            raise ValueError(f"The spoken words did not explicitly request {name}.")
        self.consumed = True
        if name == "record_note":
            note = match[1]
            if (
                not re.search(r"\w", note)
                or note.rstrip(".!").casefold() == "that"
                or _UNCLEAR_NOTE.search(note)
            ):
                raise ValueError("Dictate one clear observation after 'Make a note that'.")
            args["note"] = note
        elif name == "record_measurements":
            volume, bubbles = float(match[1]), int(match[2])
            if not math.isfinite(volume) or bubbles >= 2**63:
                raise ValueError("Measurement outside the notebook's numeric range.")
            args.update(vinegar_ml=volume, bubbles=bubbles)
        if name == "run_job":
            if any(
                _REQUESTS[key].fullmatch(command) for key in ("lift", "pour", "rehome", "pick_cylinder")
            ) or re.search(r"\b(?:not|never|don't|don’t|if|unless|suppose|pretend|instead)\b", command):
                raise ValueError("The request is conditional, negated or belongs to a different action.")
            current = await self.dispatch("observe_robot", {"source": "current"})
            if self.closing or self.stopped or self.updated != recorded:
                raise ValueError("The command changed or was interrupted while checking the arm.")
            if time.monotonic() - recorded > 10:
                raise ValueError("The request expired during the arm position check.")
            if current.get("error"):
                raise ValueError(str(current["error"]))
            try:
                matches = _job_matches(command, args["steps"], current)
            except TypeError, KeyError, ValueError, IndexError, OverflowError:
                matches = False
            if not matches:
                raise ValueError("Could not match the requested target to current arm feedback.")
        return True

    async def _tool(self, item, delegation=None, recorded=None):
        name = item.get("name")
        try:
            args = json.loads(item.get("arguments", ""))
            json.dumps(args, allow_nan=False)
        except TypeError, ValueError, RecursionError:
            args = None
        valid = _valid_arguments(name, args)
        reason = "No fresh matching instruction."
        try:
            if delegation in self.finished and name in _REQUESTS:
                raise ValueError("That task has already finished.")
            allowed = valid and await self._authorize(
                name, args, self.updated if recorded is None else recorded
            )
            if delegation in self.finished and name in _REQUESTS:
                raise ValueError("The task ended before the action started.")
        except ValueError as exc:
            allowed, reason = False, str(exc)
        except RuntimeError, OSError:
            allowed, reason = False, "Unable to read fresh arm feedback."
        if not valid:
            result = {"error": "Unsupported tool or parameters."}
        elif not allowed:
            reason += " Ask for an explicit command. Do not retry."
            if name == "lift":
                reason += ' Example: "Raise the arm two centimetres."'
            if name == "rehome":
                reason += ' Rehome opens the jaws. Example: "Rehome, the gripper is empty."'
            await self.emit("live", f"Voice request for {name} declined. {reason}")
            result = {"error": reason}
        elif self.closing:
            return
        elif name == "finish":
            # A late finish from a previous turn must not consume new speech.
            if delegation:
                self.finished.add(delegation)
            result = {"message": "End this task. State only verified results and wait for instructions."}
        elif (
            name == "stop"
            and self.stop_result
            and not self.stop_result.get("error")
            and time.monotonic() - self.updated < 3
        ):
            # The transcript fast path has already latched this utterance's stop.
            result, self.stop_result = self.stop_result, None
        else:
            if name == "stop":
                self.consumed = True
            try:
                result = await self.dispatch(name, args)
            except RuntimeError, OSError, ValueError:
                result = {"error": "Controller fault. Check the local console. Do not retry."}
                await self.emit("live_error", "Controller fault during voice command.")
        if self.closing:
            return
        await self.send(
            "response.item.create",
            item={
                "type": "function_call_output",
                "call_id": item["call_id"],
                "output": json.dumps(result, allow_nan=False),
            },
        )
        await self.send("response.create")

    async def handle(self, envelope):
        event_id = envelope.get("event_id")
        if event_id:
            if event_id in self.seen:
                return
            self.seen.add(event_id)
        kind = envelope.get("type")
        if kind in ("session.input_transcript.delta", "session.output_transcript.delta"):
            role = "user" if kind == "session.input_transcript.delta" else "assistant"
            await self._transcript(role, envelope.get("delta"))
        elif kind == "response.event":
            event = envelope["event"]
            if event["type"] in ("response.failed", "error"):
                await self.emit("live_error", "Reasoning failed. Check backend model access.")
            if event["type"] != "response.output_item.done":
                return
            item = event["item"]
            call_id = item.get("call_id")
            if (
                item["type"] != "function_call"
                or not call_id
                or call_id in self.seen
                or item.get("status", "completed") != "completed"
            ):
                return
            self.seen.add(call_id)
            # Tie a pending call to the speech known at receipt, before
            # asyncio lets a subsequent utterance change the command.
            task = asyncio.create_task(self._tool(item, envelope.get("delegation_id"), self.updated))
            self.pending.add(task)
            task.add_done_callback(self._finished)
        elif kind == "error":
            code = str(envelope.get("error", {}).get("code", "unknown"))
            await self.emit("live_error", f"Live API error ({code}).")

    def _finished(self, task):
        self.pending.discard(task)
        if not task.cancelled() and task.exception():
            asyncio.create_task(self.ws.close())

    async def run(self):
        try:
            async for message in self.ws:
                envelope = json.loads(message)
                if envelope["type"] == "session.closed":
                    break
                if not self.closing:
                    await self.handle(envelope)
        except WebSocketException, OSError, ValueError, TypeError, KeyError:
            await self.emit("live_error", "Lost the GPT-Live control connection.")
        finally:
            self.closing = True
            tasks = [*self.timers.values(), *self.pending]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await self.emit("live_closed", "Voice session ended.")
            for role in self.text:
                await self._flush(role)
            await self.ws.close()


class LiveSession:
    """Single-operator local service. The browser receives only the SDP answer."""

    def __init__(self, dispatch, emit):
        self._dispatch, self._emit = dispatch, emit
        self._lock = asyncio.Lock()
        self._call = self._reader = None

    @property
    def configured(self):
        return bool(os.getenv("OPENAI_API_KEY", "").strip())

    @property
    def connected(self):
        return bool(self._call and not self._call.closing and not self._reader.done())

    async def connect(self, sdp: str) -> str:
        if not self.configured:
            raise RuntimeError("Set OPENAI_API_KEY in the local server environment.")
        if not sdp.startswith("v=0") or len(sdp) > 65536:
            raise RuntimeError("Expected a WebRTC SDP offer.")
        async with self._lock:
            if self._reader and not self._reader.done():
                raise RuntimeError("A voice session is already open.")
            headers = {"Authorization": "Bearer " + os.environ["OPENAI_API_KEY"].strip()}
            try:
                async with httpx.AsyncClient(timeout=20) as client:
                    result = await client.post(
                        "https://api.openai.com/v1/live/sessions",
                        headers=headers,
                        json={"session": _configuration(), "transport": {"type": "webrtc", "sdp": sdp}},
                    )
                result.raise_for_status()
                data = result.json()
                sid = quote(data["session"]["id"], safe="")
                answer = data["transport"]["sdp"]
                for attempt in range(3):
                    try:
                        ws = await connect(
                            f"wss://api.openai.com/v1/live/sessions/{sid}/attach",
                            additional_headers=headers,
                            open_timeout=8,
                            close_timeout=2,
                        )
                        break
                    except InvalidStatus as exc:
                        if exc.response.status_code != 503 or attempt == 2:
                            raise
                        await asyncio.sleep(0.2 * 2**attempt)
            except httpx.HTTPStatusError as error:
                raise RuntimeError(
                    f"GPT-Live refused the session ({error.response.status_code}). "
                    "Check project access, API key and billing."
                ) from None
            except httpx.HTTPError, WebSocketException, OSError, ValueError, TypeError, KeyError:
                raise RuntimeError(
                    "GPT-Live connection failed. Check network and Live API access."
                ) from None
            self._call = _Conversation(ws, self._dispatch, self._emit)
            self._reader = asyncio.create_task(self._call.run())
            await self._emit(
                "live",
                f"GPT-Live 1.1 connected. Robot controller {model_config()['robot']} · Fast requested.",
            )
            return answer

    async def notify(self, text: str):
        if self.connected:
            with contextlib.suppress(OSError, TimeoutError, ConnectionClosed):
                async with asyncio.timeout(1):
                    await self._call.send("session.commentary.append", delegation_id=None, content=text)

    async def close(self):
        async with self._lock:
            if self.connected:
                self._call.closing = True
                with contextlib.suppress(Exception):
                    async with asyncio.timeout(2):
                        await self._call.send("session.close")
                        await asyncio.shield(self._reader)
                if not self._reader.done():
                    await self._call.ws.close()
                    await self._reader
