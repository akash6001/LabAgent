"""Offline Live protocol and voice permission tests. No hardware or credentials."""

import asyncio
import json
import os
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from hebbian_rua.client.llm.tool_catalog import all_robot_tool_capabilities, create_robot_tool_catalog

from labagent.live import LiveSession, _configuration, _Conversation


def proposal(name, call_id="c1", arguments="{}"):
    return {
        "type": "response.event",
        "event": {
            "type": "response.output_item.done",
            "item": {"type": "function_call", "name": name, "arguments": arguments, "call_id": call_id},
        },
    }


class Socket:
    def __init__(self):
        self.sent = []
        self.closed = asyncio.Event()

    async def send(self, message):
        self.sent.append(json.loads(message))
        if self.sent[-1]["type"] == "session.close":
            self.closed.set()

    async def close(self):
        self.closed.set()

    async def __aiter__(self):
        await self.closed.wait()
        yield '{"type": "session.closed"}'


class LiveTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.ws = Socket()
        self.dispatch = AsyncMock(return_value={"state": "accepted"})
        self.emit = AsyncMock()
        self.call = _Conversation(self.ws, self.dispatch, self.emit)
        self.session = LiveSession(self.dispatch, self.emit)

    async def asyncTearDown(self):
        for task in self.call.timers.values():
            task.cancel()
        await self.session.close()

    async def say(self, words):
        await self.call.handle({"type": "session.input_transcript.delta", "delta": words})

    async def test_auth_and_transport(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY": ""}):
            self.assertFalse(self.session.configured)
            with self.assertRaisesRegex(RuntimeError, "OPENAI_API_KEY"):
                await self.session.connect("v=0")

        accepted = httpx.Response(
            201,
            json={"session": {"id": "sess_1"}, "transport": {"sdp": "answer"}},
            request=httpx.Request("POST", "https://api.openai.com"),
        )
        with (
            patch.dict(os.environ, {"OPENAI_API_KEY": "private"}),
            patch("httpx.AsyncClient.post", return_value=accepted) as post,
            patch("labagent.live.connect", AsyncMock(return_value=self.ws)) as attach,
        ):
            self.assertEqual(await self.session.connect("v=0"), "answer")
            self.assertTrue(self.session.connected)
            request = post.await_args.kwargs["json"]
            self.assertEqual(request["session"]["model"], "gpt-live-1.2")
            backend = request["session"]["delegation"]["responses"]
            self.assertEqual(backend["model"], "gpt-6.3-astra")
            self.assertEqual(backend["service_tier"], "priority")
            self.assertIs(backend["parallel_tool_calls"], False)
            self.assertNotIn("private", json.dumps(request))
            self.assertEqual(request["transport"], {"type": "webrtc", "sdp": "v=0"})
            self.assertTrue(attach.await_args.args[0].endswith("/sess_1/attach"))
            with self.assertRaisesRegex(RuntimeError, "already open"):
                await self.session.connect("v=0")
            await self.session.close()
            self.assertFalse(self.session.connected)
            self.assertEqual([event["type"] for event in self.ws.sent], ["session.close"])

    async def test_call_dedupe_transcript_and_continuation(self):
        await self.say("Neutralise")
        await self.say(" the acid.")
        await self.call.handle(proposal("viewer_task"))
        await self.call.handle(proposal("viewer_task"))
        await asyncio.gather(*self.call.pending)
        self.dispatch.assert_awaited_once_with("pour", {})
        self.emit.assert_awaited_once_with("user", "Neutralise the acid.")
        self.assertEqual(
            [event["type"] for event in self.ws.sent], ["response.item.create", "response.create"]
        )
        self.assertEqual(self.ws.sent[0]["item"]["call_id"], "c1")
        await self.call.handle(proposal("viewer_task", "different"))
        await asyncio.gather(*self.call.pending)
        self.assertEqual(self.dispatch.await_count, 1)

    async def test_dictation_preserves_words_and_logs_only_spoken_measurements(self):
        for number, (words, expected) in enumerate(
            [
                (
                    "Make a note that the foam reached the 40 mL mark.",
                    {"note": "the foam reached the 40 mL mark."},
                ),
                ("Record a note: The foam settled.", {"note": "The foam settled."}),
                ("LabAgent, record a note: Foam rose, briefly.", {"note": "Foam rose, briefly."}),
                (
                    "Record 20 mL of vinegar and 15 bubbles in ten seconds.",
                    {"vinegar_ml": 20.0, "bubbles": 15},
                ),
                (
                    "Record 12.5 ml of vinegar and one bubble in the first 10 seconds.",
                    {"vinegar_ml": 12.5, "bubbles": 1},
                ),
                (
                    "Record zero millilitres of vinegar and zero bubbles in ten seconds.",
                    {"vinegar_ml": 0.0, "bubbles": 0},
                ),
                (
                    "Record ten point five milliliters of vinegar and twenty-two bubbles in 10s.",
                    {"vinegar_ml": 10.5, "bubbles": 22},
                ),
            ],
            1,
        ):
            name = "record_note" if "note" in expected else "record_measurements"
            await self.say(words[:8])
            await self.say(words[8:])
            self.call.updated -= 1
            await self.call.handle(proposal(name, f"record-{number}"))
            await asyncio.gather(*self.call.pending)
            await self.call.handle(proposal(name, f"replay-{number}"))
            await asyncio.gather(*self.call.pending)
            self.dispatch.assert_awaited_with(name, expected)
            self.assertEqual(self.dispatch.await_count, number)

    async def test_notebook_requires_whole_unambiguous_utterance_and_empty_model_arguments(self):
        for number, words in enumerate(
            [
                "Make a note that.",
                "Record a note if the foam rises.",
                "Make a note that maybe the foam reached 40 mL.",
                "Record a note: The foam settled, then pour the vinegar.",
                "Do not record 20 mL of vinegar and 15 bubbles in ten seconds.",
                "Record about 20 mL of vinegar and 15 bubbles in ten seconds.",
                "Record -20 mL of vinegar and 15 bubbles in ten seconds.",
                "Record 20 mL of vinegar and 1.5 bubbles in ten seconds.",
                "Record 20 mL of vinegar and 15 bubbles.",
                "Record 20 mL of vinegar and 15 bubbles in 30 seconds.",
                "Record 20 mL of vinegar and 15 bubbles in ten seconds?",
                "Record 20 mL of vinegar and 15 bubbles in ten seconds and raise the arm.",
            ]
        ):
            await self.say(words)
            self.call.updated -= 1
            for name in ("record_note", "record_measurements", "viewer_task"):
                await self.call.handle(proposal(name, f"{name}-{number}"))
            await asyncio.gather(*self.call.pending)
        for name, words, forged in [
            ("record_note", "Make a note that foam rose.", {"note": "invented"}),
            (
                "record_measurements",
                "Record 20 mL of vinegar and 15 bubbles in ten seconds.",
                {"vinegar_ml": 99, "bubbles": 999},
            ),
        ]:
            await self.say(words)
            self.call.updated -= 1
            await self.call.handle(proposal(name, f"forged-{name}", json.dumps(forged)))
            await asyncio.gather(*self.call.pending)
            self.call.updated -= 11
            await self.call.handle(proposal(name, f"stale-{name}"))
            await asyncio.gather(*self.call.pending)
        self.dispatch.assert_not_awaited()

    async def test_stop_interrupts_pending_dictation(self):
        await self.say("Make a note that foam appeared")
        await self.call.handle(proposal("record_note"))
        await asyncio.sleep(0)
        await self.say(" stop!")
        self.dispatch.assert_awaited_once_with("stop", {})
        await asyncio.gather(*self.call.pending)
        self.dispatch.assert_awaited_once_with("stop", {})

    async def test_rua_parameters_preserve_the_installed_sdk(self):
        tools = _configuration()["delegation"]["responses"]["tools"]
        for spec in create_robot_tool_catalog(all_robot_tool_capabilities()):
            if spec.name not in {"observe_robot", "preview_pose"}:
                continue
            entries = [tool for tool in tools if tool["name"] == spec.name]
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0]["parameters"], spec.parameters_schema)
            self.assertFalse(entries[0]["strict"])

    async def test_position_question_then_preview_is_read_only(self):
        await self.say("What is your arm position?")
        self.call.updated -= 1
        self.dispatch.return_value = {"xyz_mm": [120, 35, 143]}
        await self.call.handle(proposal("observe_robot", "arm", '{"source":"current"}'))
        await asyncio.gather(*self.call.pending)
        self.dispatch.assert_awaited_once_with("observe_robot", {"source": "current"})
        self.assertEqual(json.loads(self.ws.sent[0]["item"]["output"])["xyz_mm"], [120, 35, 143])
        target = {"poses": [{"pose": {"position_mm": [120, 35, 151]}}]}
        await self.call.handle(proposal("preview_pose", "preview", json.dumps(target)))
        await asyncio.gather(*self.call.pending)
        self.dispatch.assert_awaited_with("preview_pose", target)
        await self.call.handle(proposal("run_job", "bad", '{"purpose":"unsafe","steps":[]}'))
        await asyncio.gather(*self.call.pending)
        self.assertEqual(self.dispatch.await_count, 2)

    async def test_stop_gets_through_during_an_active_command(self):
        waiting = asyncio.Event()
        stopped = asyncio.Event()

        async def pending(name, args):
            if name == "observe_robot":
                return {"opening": 0.75}
            if name == "stop":
                stopped.set()
                return {"stopped": True}
            waiting.set()
            await stopped.wait()
            return {"error": "Job stopped"}

        self.dispatch.side_effect = pending
        await self.say("Open the gripper to eighty percent.")
        self.call.updated -= 1
        await self.call.handle(proposal("viewer_task", "job"))
        await asyncio.wait_for(waiting.wait(), timeout=1)
        self.dispatch.assert_awaited_with(
            "viewer_task", {"instruction": "Open the gripper to eighty percent."}
        )
        self.assertFalse(self.ws.sent)
        await self.say("Stop!")
        await asyncio.wait_for(asyncio.gather(*self.call.pending), timeout=1)
        self.dispatch.assert_awaited_with("stop", {})
        self.assertEqual(json.loads(self.ws.sent[0]["item"]["output"]), {"error": "Job stopped"})
        await self.call.handle(proposal("viewer_task", "retry"))
        await asyncio.gather(*self.call.pending)
        self.assertEqual(self.dispatch.await_count, 2)

    async def test_invalid_and_incomplete_arguments_never_dispatch(self):
        await self.say("Raise the arm 2 cm.")
        self.call.updated -= 1
        for number, args in enumerate(
            [
                '{"instruction":"Turn the arm around."}',
                '{"purpose":"more","steps":[{"gripper_opening":NaN}]}',
                '{"purpose":"more","steps":[],"approval":true}',
                "[]",
            ]
        ):
            await self.call.handle(proposal("viewer_task", f"job-{number}", args))
        partial = proposal("viewer_task", "unfinished")
        partial["event"]["item"]["status"] = "incomplete"
        await self.call.handle(partial)
        await asyncio.gather(*self.call.pending)
        self.dispatch.assert_not_awaited()

    async def test_finish_leaves_conversation_open_and_does_not_touch_hardware(self):
        await self.call.handle(proposal("finish"))
        await asyncio.gather(*self.call.pending)
        self.dispatch.assert_not_awaited()
        self.assertFalse(self.call.closing)
        self.assertEqual(self.ws.sent[-1]["type"], "response.create")

    async def test_late_finish_cannot_consume_current_voice_request(self):
        await self.say("Raise the arm 2 cm.")
        self.call.updated -= 1
        for call_id in ("conclude", "repeat", "repeat"):
            await self.call.handle({**proposal("finish", call_id), "delegation_id": "old"})
            await asyncio.gather(*self.call.pending)
        await self.call.handle({**proposal("viewer_task", "old-lift"), "delegation_id": "old"})
        await asyncio.gather(*self.call.pending)
        self.dispatch.assert_not_awaited()
        await self.call.handle({**proposal("viewer_task", "new-lift"), "delegation_id": "new"})
        await asyncio.gather(*self.call.pending)
        self.dispatch.assert_awaited_once_with("viewer_task", {"instruction": "Raise the arm 2 cm."})

    async def test_punctuation_during_settle_is_not_another_command(self):
        await self.say("Pour the vinegar")
        observed_at = self.call.updated
        await self.call.handle(proposal("viewer_task", "initial"))
        await asyncio.sleep(0)
        await self.say(".")
        self.assertEqual(self.call.updated, observed_at)
        await asyncio.gather(*self.call.pending)
        self.dispatch.assert_awaited_once_with("pour", {})
        await self.say("!")
        await self.call.handle(proposal("viewer_task", "duplicate"))
        await asyncio.gather(*self.call.pending)
        self.assertEqual(self.dispatch.await_count, 1)

    async def test_correction_or_question_during_settle_blocks_motion(self):
        for index, suffix in enumerate(["?", " no, don't do that", " into a different cup"]):
            await self.say("Pour the vinegar")
            self.call.updated -= 1
            await self.call.handle(proposal("viewer_task", f"pour-{index}"))
            await self.say(suffix)
            await asyncio.gather(*self.call.pending)
            self.assertIn("changed", json.loads(self.ws.sent[-2]["item"]["output"])["error"])
            self.call.updated -= 1
        self.dispatch.assert_not_awaited()

    async def test_late_period_does_not_refresh_expired_motion(self):
        await self.say("Move up 20 mm")
        self.call.updated -= 11
        await self.say(".")
        await self.call.handle(proposal("viewer_task"))
        await asyncio.gather(*self.call.pending)
        self.dispatch.assert_not_awaited()
        self.assertIn("10 seconds", json.loads(self.ws.sent[0]["item"]["output"])["error"])

    async def test_no_permission_from_images_assistant_negation_or_stale_speech(self):
        await self.call.handle({"type": "session.output_transcript.delta", "delta": "Pour the vinegar."})
        self.assertFalse(self.call.utterance)
        self.assertEqual(self.call.text["assistant"], "Pour the vinegar.")
        self.assertFalse(self.call.updated)
        await self.call.handle(proposal("viewer_task"))
        await asyncio.gather(*self.call.pending)
        for phrase, age in [
            ("Don't pour the vinegar.", 1),
            ("Pour the vinegar?", 1),
            ("Neutralize the acid.", 11),
            ("Pour the vinegar into my hand.", 1),
        ]:
            await self.say(phrase)
            self.call.updated -= age
            await self.call._tool({"name": "viewer_task", "arguments": "{}", "call_id": "a"})
        await self.call.handle(proposal("viewer_task", "c2", '{"target":"arbitrary"}'))
        await self.call.handle(proposal("move", "c3"))
        await asyncio.gather(*self.call.pending)
        self.dispatch.assert_not_awaited()

    async def test_stop_overrides_a_pending_instruction(self):
        await self.say("Pour the vinegar")
        await self.call.handle(proposal("viewer_task"))
        await asyncio.sleep(0)
        await self.say(" stop!")
        self.dispatch.assert_awaited_once_with("stop", {})
        await self.call.handle(proposal("stop", "c2"))
        await asyncio.gather(*self.call.pending)
        self.assertEqual(self.dispatch.await_count, 1)

    async def test_report_is_a_separate_instruction(self):
        await self.say("Generate a report.")
        self.call.updated -= 1
        await self.call.handle(proposal("report"))
        await asyncio.gather(*self.call.pending)
        self.dispatch.assert_awaited_once_with("report", {})

    async def test_spoken_report_event_order(self):
        # The real sideband emitted separate punctuation, reasoning and message
        # events. Only a completed function call should reach the controller.
        for delta in [" Generate", " a", " report", "."]:
            await self.say(delta)
        await self.call.handle({"type": "session.delegation.created"})
        for event in [
            {"type": "response.created"},
            {"type": "response.output_item.done", "item": {"type": "reasoning"}},
            {"type": "response.function_call_arguments.done", "arguments": "{}"},
        ]:
            await self.call.handle({"type": "response.event", "event": event})
        self.dispatch.assert_not_awaited()
        await self.call.handle(proposal("report"))
        await asyncio.gather(*self.call.pending)
        await self.call.handle(
            {
                "type": "response.event",
                "event": {
                    "type": "response.output_item.done",
                    "item": {"type": "message"},
                },
            }
        )
        self.dispatch.assert_awaited_once_with("report", {})
        self.emit.assert_awaited_once_with("user", "Generate a report.")
        self.assertEqual(self.ws.sent[0]["item"]["type"], "function_call_output")
        self.assertEqual(self.ws.sent[1]["type"], "response.create")

    async def test_viewer_task_is_the_only_exposed_motion_route(self):
        config = _configuration()
        backend = config["delegation"]["responses"]
        tools = {tool["name"]: tool for tool in backend["tools"]}
        self.assertEqual(
            set(tools),
            {
                "viewer_task",
                "stop",
                "observe_robot",
                "preview_pose",
                "inspect_camera",
                "status",
                "observe",
                "record_note",
                "record_measurements",
                "report",
                "finish",
            },
        )
        self.assertTrue(tools["viewer_task"]["strict"])
        self.assertEqual(
            tools["viewer_task"]["parameters"],
            {"type": "object", "properties": {}, "additionalProperties": False},
        )
        for prompt in (config["instructions"], backend["instructions"]):
            self.assertIn("viewer_task", prompt)
            self.assertIn("Never ask how far", prompt)
            for obsolete in (
                "run_job",
                "move_relative",
                "pick_cylinder",
                "dry_transfer",
                "20 mm",
                "75 mm",
            ):
                self.assertNotIn(obsolete, prompt)

    async def test_viewer_receives_original_complete_speech_once(self):
        for index, instruction in enumerate(
            (
                "Move the arm upward.",
                "Could you move it up a little?",
                "Hello, can you lift it up? Lift the robot arm up",
                "Can you lift it 2 mm? Please lift it 2 mm.",
                "Hello, can you lift it up?",
                "Lift the measuring cylinder up.",
                "Move the arm up two centimetre",
                "Lift 2 mm.",
                "Move up 20 mm.",
                "Lift it up move, try route and pouring it.",
                "Lift it up and check the receiver, tilt right only if aligned.",
                "Raise the cylinder and report how far it moved.",
                "把量筒抬高一点。",
                "Raise it, line up with the other cylinder, and tilt right for a dry pour.",
            ),
            1,
        ):
            await self.say(instruction[:5])
            await self.say(instruction[5:])
            self.call.updated -= 1
            for suffix in ("a", "b"):
                await self.call.handle(proposal("viewer_task", f"{index}-{suffix}"))
            await asyncio.gather(*self.call.pending)
            self.dispatch.assert_awaited_with("viewer_task", {"instruction": instruction})
            self.assertEqual(self.dispatch.await_count, index)

    async def test_obsolete_calls_cannot_override_speech(self):
        await self.say("Lift the measuring cylinder.")
        self.call.updated -= 1
        for name in (
            "run_job",
            "rehome",
            "move_relative",
            "lift",
            "pour",
            "pick_cylinder",
            "dry_transfer",
        ):
            await self.call.handle(proposal(name, name))
        await asyncio.gather(*self.call.pending)
        self.dispatch.assert_not_awaited()
        await self.call.handle(proposal("viewer_task"))
        await asyncio.gather(*self.call.pending)
        self.dispatch.assert_awaited_once_with(
            "viewer_task", {"instruction": "Lift the measuring cylinder."}
        )

    async def test_negatives_read_only_and_conditional_speech_cannot_move(self):
        for i, instruction in enumerate(
            (
                "Don't lift it.",
                "Do not raise the arm.",
                "If the cylinder is empty, grab it.",
                "Maybe lift the arm",
                "Preview moving up",
                "Record a note: Lift the measuring cylinder.",
                "What would happen if you tilt it?",
                "Hello, can you preview a lift? Preview the lift.",
                "Hello, can you lift it up? Lift the arm up?",
                "Hello, can you lift it up? Do not move.",
                "Can you lift it 2 mm? Lift it 20 cm.",
                "Can you lift it up? Lift it down.",
                "Can you lift the cup? Lift the measuring cylinder.",
                "Can you lift it up? Lift the measuring cylinder up.",
                "Can you lift it up? Lift it up or not?",
                "Can you lift it up? Lower it.",
                "Inspect the camera",
                "Do not pour the vinegar.",
            )
        ):
            await self.say(instruction)
            self.call.updated -= 1
            await self.call.handle(proposal("viewer_task", str(i)))
            await asyncio.gather(*self.call.pending)
        self.dispatch.assert_not_awaited()

    async def test_status_then_viewer_blocker_returns_once_without_replay(self):
        await self.say("Move it up.")
        self.call.updated -= 1
        self.dispatch.side_effect = [{"state": "ready"}, {"error": "No clear view"}]
        await self.call.handle(proposal("status", "read"))
        await asyncio.gather(*self.call.pending)
        await self.call.handle(proposal("viewer_task", "first"))
        await asyncio.gather(*self.call.pending)
        self.assertEqual(json.loads(self.ws.sent[-2]["item"]["output"]), {"error": "No clear view"})
        await self.call.handle(proposal("viewer_task", "again"))
        await asyncio.gather(*self.call.pending)
        self.assertEqual(self.dispatch.await_count, 2)
        self.dispatch.assert_awaited_with("viewer_task", {"instruction": "Move it up."})

    async def test_old_delegation_cannot_replay_against_next_utterance(self):
        self.dispatch.return_value = {"error": "Lost feedback"}
        await self.say("Move up.")
        self.call.updated -= 1
        await self.call.handle({**proposal("viewer_task", "first"), "delegation_id": "original"})
        await asyncio.gather(*self.call.pending)
        await self.say("Move to the left.")
        self.call.updated -= 1
        await self.call.handle({**proposal("viewer_task", "retry"), "delegation_id": "original"})
        await asyncio.gather(*self.call.pending)
        self.dispatch.assert_awaited_once_with("viewer_task", {"instruction": "Move up."})
        await self.call.handle({**proposal("viewer_task", "second"), "delegation_id": "new"})
        await asyncio.gather(*self.call.pending)
        self.dispatch.assert_awaited_with("viewer_task", {"instruction": "Move to the left."})
        self.assertEqual(self.dispatch.await_count, 2)
