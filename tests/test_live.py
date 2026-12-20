"""Offline Live protocol and voice permission tests. No hardware or credentials."""

import asyncio
import json
import os
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx
from hebbian_rua.client.llm.tool_catalog import all_robot_tool_capabilities, create_robot_tool_catalog

from labagent.bench import Bench
from labagent.live import LiveSession, _configuration, _Conversation, _job_matches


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

    async def test_cylinder_request_is_distinct_from_a_lift_or_a_pour(self):
        for i, phrase in enumerate(
            [
                "Don't grab the measuring cylinder.",
                "Pour the vinegar.",
                "Are you holding the measuring cylinder?",
                "Grab the measuring cylinder.",
            ]
        ):
            await self.say(phrase)
            self.call.updated -= 1
            await self.call.handle(proposal("pick_cylinder", f"pick-{i}"))
            await asyncio.gather(*self.call.pending)
        self.dispatch.assert_awaited_once_with("pick_cylinder", {})
        await self.call.handle(proposal("pick_cylinder", "repeat"))
        await asyncio.gather(*self.call.pending)
        self.dispatch.assert_awaited_once_with("pick_cylinder", {})

    async def test_natural_cylinder_request_still_requires_one_clear_target(self):
        for i, phrase in enumerate(
            [
                "Could you describe the measuring cylinder in front of you?",
                "Go grab the measuring cylinder in front of you if it looks empty.",
                "Go grab the measuring cylinder in front of you and pour it.",
                "Go grab the measuring cylinder or the flask.",
                "Go grab the measuring cylinder in front of you.",
            ]
        ):
            await self.say(phrase)
            self.call.updated -= 1
            await self.call.handle(proposal("pick_cylinder", f"pickup-{i}"))
            await asyncio.gather(*self.call.pending)
        self.dispatch.assert_awaited_once_with("pick_cylinder", {})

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
        await self.call.handle(proposal("pour"))
        await self.call.handle(proposal("pour"))
        await asyncio.gather(*self.call.pending)
        self.dispatch.assert_awaited_once_with("pour", {})
        self.emit.assert_awaited_once_with("user", "Neutralise the acid.")
        self.assertEqual(
            [event["type"] for event in self.ws.sent], ["response.item.create", "response.create"]
        )
        self.assertEqual(self.ws.sent[0]["item"]["call_id"], "c1")
        await self.call.handle(proposal("pour", "different"))
        await asyncio.gather(*self.call.pending)
        self.assertEqual(self.dispatch.await_count, 1)

    async def test_lift_is_exposed_in_both_prompts_and_has_no_arguments(self):
        config = _configuration()
        backend = config["delegation"]["responses"]
        for prompt in [config["instructions"], backend["instructions"]]:
            for phrase in ["SO-101", "lift", "pour", "status", "20 mm", "hands-free"]:
                self.assertIn(phrase, prompt)
            self.assertNotIn("approve", prompt.lower())
        tools = {tool["name"]: tool for tool in backend["tools"]}
        self.assertEqual(
            set(tools),
            {
                "status",
                "pick_cylinder",
                "move_relative",
                "inspect_camera",
                "lift",
                "pour",
                "stop",
                "observe",
                "record_note",
                "record_measurements",
                "report",
                "finish",
                "observe_robot",
                "preview_pose",
                "run_job",
                "rehome",
            },
        )
        for name in ("lift", "move_relative", "record_note", "record_measurements"):
            self.assertTrue(tools[name]["strict"])
            self.assertEqual(
                tools[name]["parameters"],
                {"type": "object", "properties": {}, "additionalProperties": False},
            )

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
            for name in ("record_note", "record_measurements", "pour"):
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
            entries = [tool for tool in tools if tool["name"] == spec.name]
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0]["parameters"], spec.parameters_schema)
            self.assertEqual(entries[0]["strict"], spec.name == "stop")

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
        job = {"purpose": "Open the gripper", "steps": [{"gripper_opening": 0.8}]}
        await self.say("Open the gripper to eighty percent.")
        self.call.updated -= 1
        await self.call.handle(proposal("run_job", "job", json.dumps(job)))
        await asyncio.wait_for(waiting.wait(), timeout=1)
        self.dispatch.assert_awaited_with("run_job", job)
        self.assertFalse(self.ws.sent)
        await self.say("Stop!")
        await asyncio.wait_for(asyncio.gather(*self.call.pending), timeout=1)
        self.dispatch.assert_awaited_with("stop", {})
        self.assertEqual(json.loads(self.ws.sent[0]["item"]["output"]), {"error": "Job stopped"})
        await self.call.handle(proposal("run_job", "retry", json.dumps(job)))
        await asyncio.gather(*self.call.pending)
        self.assertEqual(self.dispatch.await_count, 3)

    async def test_job_callback_forwards_verified_spoken_request(self):
        bench = Mock(spec=Bench)
        bench.native = Mock(read=AsyncMock(return_value={"opening": 0.75}))
        bench.fresh = False
        bench.book = Mock()
        bench._request_motion = AsyncMock(return_value={"message": "Complete."})
        self.call.dispatch = Bench.voice.__get__(bench, Bench)
        job = {"purpose": "Open the gripper", "steps": [{"gripper_opening": 0.8}]}
        await self.say("Open the gripper to eighty percent.")
        self.call.updated -= 1
        await self.call.handle(proposal("run_job", "job", json.dumps(job)))
        await asyncio.gather(*self.call.pending)
        bench._request_motion.assert_awaited_once_with("run_job", job)
        bench.start.assert_not_called()
        self.assertEqual(json.loads(self.ws.sent[0]["item"]["output"]), {"message": "Complete."})

    async def test_home_requires_explicit_empty_jaws(self):
        for number, phrase in enumerate(
            [
                "Raise the arm 20 mm.",
                "Don't rehome.",
                "What if we return home?",
                "Move the gripper up 10 mm.",
                "Go home?",
                "What is your arm position?",
                "Go home.",
                "Rehome, the jaws are not empty.",
                "Rehome if the gripper is empty.",
                "Don't rehome, the gripper is empty.",
                "Rehome, are the jaws empty?",
            ]
        ):
            await self.say(phrase)
            self.call.updated -= 1
            await self.call.handle(proposal("rehome", f"home-{number}"))
            await asyncio.gather(*self.call.pending)
        self.dispatch.assert_not_awaited()
        for number, phrase in enumerate(
            [
                "Rehome, the gripper is empty.",
                "Return the arm to the saved home pose with empty jaws.",
                "The jaws are empty. Go home.",
                "Rehome, gripper is empty.",
            ]
        ):
            await self.say(phrase)
            self.call.updated -= 1
            await self.call.handle(proposal("rehome", f"return-{number}"))
            await asyncio.gather(*self.call.pending)
            self.dispatch.assert_awaited_with("rehome", {})
            self.assertEqual(self.dispatch.await_count, number + 1)

    async def test_command_targets_must_match_words(self):
        state = {
            "xyz_mm": [100, 20, 55],
            "quaternion": [0, 0, 0, 1],
            "opening": 0.75,
            "joints_degrees": [0, 0, 0, 0, 0],
        }
        jaw = [{"gripper_opening": 0.8}]
        pose = [{"goal": {"position_mm": [110, 20, 55], "orientation": {"quaternion": [0, 0, 0, 1]}}}]
        joints = [{"goal": {"joints_degrees": [0, 2, 0, 0, 0]}}]
        for phrase, steps in [
            ("open the gripper by five percent.", jaw),
            ("set the gripper to 80%", jaw),
            ("move the arm forward 10 millimetres.", pose),
            ("move 1 cm forward", pose),
            ("rotate joint two by 2 degrees", joints),
        ]:
            self.assertTrue(_job_matches(phrase, steps, state), phrase)
        for phrase, steps in [
            ("move left 10 mm", pose),
            ("move forward a little", pose),
            ("move forward 20 mm", pose),
            ("open the gripper by 10 percent", jaw),
            ("close the gripper by 5%", jaw),
            ("open the gripper by 5% if it is clear", jaw),
            ("move joint 1 by 2 degrees", joints),
            ("move forward 10 mm then stop", pose),
        ]:
            self.assertFalse(_job_matches(phrase, steps, state), phrase)

    async def test_correction_during_read_blocks_job(self):
        async def read(name, args):
            await self.say(" Actually don't do it.")
            return {"opening": 0.75}

        self.dispatch.side_effect = read
        await self.say("Open the gripper by five percent.")
        self.call.updated -= 1
        job = {"purpose": "Open jaws", "steps": [{"gripper_opening": 0.8}]}
        await self.call.handle(proposal("run_job", "jaw", json.dumps(job)))
        await asyncio.gather(*self.call.pending)
        self.dispatch.assert_awaited_once_with("observe_robot", {"source": "current"})

    async def test_invalid_and_incomplete_arguments_never_dispatch(self):
        await self.say("Raise the arm 2 cm.")
        self.call.updated -= 1
        for number, args in enumerate(
            [
                '{"steps":[{"gripper_opening":0.3}]}',
                '{"purpose":"more","steps":[{"gripper_opening":NaN}]}',
                '{"purpose":"more","steps":[],"approval":true}',
                '{"purpose":"more","steps":[{"gripper_opening":0.3}]}',
            ]
        ):
            await self.call.handle(proposal("run_job", f"job-{number}", args))
        partial = proposal("lift", "unfinished")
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
        await self.call.handle({**proposal("lift", "old-lift"), "delegation_id": "old"})
        await asyncio.gather(*self.call.pending)
        self.dispatch.assert_not_awaited()
        await self.call.handle({**proposal("lift", "new-lift"), "delegation_id": "new"})
        await asyncio.gather(*self.call.pending)
        self.dispatch.assert_awaited_once_with("lift", {})

    async def test_punctuation_during_settle_is_not_another_command(self):
        await self.say("Pour the vinegar")
        observed_at = self.call.updated
        await self.call.handle(proposal("pour", "initial"))
        await asyncio.sleep(0)
        await self.say(".")
        self.assertEqual(self.call.updated, observed_at)
        await asyncio.gather(*self.call.pending)
        self.dispatch.assert_awaited_once_with("pour", {})
        await self.say("!")
        await self.call.handle(proposal("pour", "duplicate"))
        await asyncio.gather(*self.call.pending)
        self.assertEqual(self.dispatch.await_count, 1)

    async def test_correction_or_question_during_settle_blocks_motion(self):
        for index, suffix in enumerate(["?", " no, don't do that", " into a different cup"]):
            await self.say("Pour the vinegar")
            self.call.updated -= 1
            await self.call.handle(proposal("pour", f"pour-{index}"))
            await self.say(suffix)
            await asyncio.gather(*self.call.pending)
            self.assertIn("changed", json.loads(self.ws.sent[-2]["item"]["output"])["error"])
            self.call.updated -= 1
        self.dispatch.assert_not_awaited()

    async def test_polite_imperative_with_exact_pose_still_requires_matching_coordinates(self):
        state = {"xyz_mm": [100, 20, 55], "quaternion": [0, 0, 0, 1]}
        job = {
            "purpose": "Raise the gripper 10 mm",
            "steps": [
                {"goal": {"position_mm": [100, 20, 65], "orientation": {"quaternion": [0, 0, 0, 1]}}}
            ],
        }
        self.dispatch.return_value = state
        await self.say("Could you please move the arm up by 10 millimeters")
        self.call.updated -= 1
        await self.call.handle(proposal("run_job", "direct", json.dumps(job)))
        await self.say("?")
        await asyncio.gather(*self.call.pending)
        self.dispatch.assert_awaited_with("run_job", job)
        self.dispatch.reset_mock()
        for index, phrase in enumerate(
            [
                "Could you please not move the arm up by 10 millimeters?",
                "Could you tell me whether the arm can go up by 10 millimeters?",
                "Could you please move the arm up by 10 millimeters if I asked?",
                "Would you please move the arm up by 15 millimeters?",
                "What if you could move the arm up by 10 millimeters?",
            ]
        ):
            await self.say(phrase)
            self.call.updated -= 1
            await self.call.handle(proposal("run_job", f"deny-{index}", json.dumps(job)))
            await asyncio.gather(*self.call.pending)
        self.assertTrue(all(call.args[0] == "observe_robot" for call in self.dispatch.await_args_list))

    async def test_late_period_does_not_refresh_expired_motion(self):
        await self.say("Move up 20 mm")
        self.call.updated -= 11
        await self.say(".")
        await self.call.handle(proposal("lift"))
        await asyncio.gather(*self.call.pending)
        self.dispatch.assert_not_awaited()
        self.assertIn("10 seconds", json.loads(self.ws.sent[0]["item"]["output"])["error"])

    async def test_lift_equivalent_phrases_reach_controller_once_each(self):
        for number, phrase in enumerate(
            [
                "Move up 20 millimeters.",
                "Raise the arm 2 centimeters.",
                "Move the arm up two centimetre",
                "Move up like 20 millimeter",
                "Can you move the arm up two centimetres?",
                "Can you raise the arm 2 centimeters?",
                "Could you raise the arm up by exactly two centimetres?",
                "Would you move the arm 2 cm upwards for me?",
                "Please lift the gripper by two centimetres.",
                "LabAgent, move your arm up by twenty millimetres.",
                "Raise arm 20mm!",
                "Up 2 cm",
                "Move the arm 2 cm up.",
            ],
            1,
        ):
            await self.say(phrase)
            self.call.updated -= 1
            await self.call.handle(proposal("lift", f"lift-{number}"))
            await asyncio.gather(*self.call.pending)
            self.dispatch.assert_awaited_with("lift", {})
            self.assertEqual(self.dispatch.await_count, number, phrase)

    async def test_no_lift_from_ambiguous_stale_wrong_or_repeated_command(self):
        for number, phrase in enumerate(
            [
                "Are you able to raise the arm 2 centimeters?",
                "How would you raise the arm 2 centimeters?",
                "Can you raise the arm two centimetres if I ask?",
                "Can you move up two centimetres or two millimetres?",
                "Raise the arm two millimeter",
                "Move up 2 cm, actually 2 mm.",
                "Move up 2 cm vs 2 mm.",
                "Raise the arm down 2 cm.",
                "Move up minus 20 mm.",
                "Move up like a bit.",
                "Do not move up 20 millimeters.",
                "Raise the arm.",
                "Move down 20 mm.",
                "Move up 20 cm.",
                "Lift the cup by 20 mm.",
                "Move up 20 mm then pour the vinegar.",
                "Pour the vinegar.",
            ]
        ):
            await self.say(phrase)
            self.call.updated -= 1
            await self.call.handle(proposal("lift", f"deny-{number}"))
            await asyncio.gather(*self.call.pending)
        await self.say("Raise the arm 2 cm.")
        self.call.updated -= 11
        await self.call.handle(proposal("lift", "stale"))
        await self.call.handle(proposal("lift", "parameters", '{"distance":20}'))
        await asyncio.gather(*self.call.pending)
        self.dispatch.assert_not_awaited()

    async def test_two_millimetres_is_a_small_translation_never_the_lift_shortcut(self):
        self.dispatch.return_value = {"xyz_mm": [100, 20, 55], "quaternion": [0, 0, 0, 1]}
        for index, (phrase, rise) in enumerate(
            [
                ("Raise the arm two millimeter", 20),
                ("Move up two centimetres", 2),
                ("Move up two centimetres", 20),
                ("Move up two centimetres or two millimetres", 2),
                ("Raise the arm two millimeter", 2),
                ("Could you move the arm up by 10 millimeters?", 10),
            ]
        ):
            job = {
                "purpose": "Raise the gripper",
                "steps": [
                    {
                        "goal": {
                            "position_mm": [100, 20, 55 + rise],
                            "orientation": {"quaternion": [0, 0, 0, 1]},
                        }
                    }
                ],
            }
            await self.say(phrase)
            self.call.updated -= 1
            await self.call.handle(proposal("run_job", f"translate-{index}", json.dumps(job)))
            await asyncio.gather(*self.call.pending)
            if index < 4:
                self.assertTrue(
                    all(call.args[0] == "observe_robot" for call in self.dispatch.await_args_list)
                )
            else:
                self.dispatch.assert_awaited_with("run_job", job)
            self.dispatch.reset_mock()

    async def test_relative_command_dispatches_once_without_model_pose_roundtrips(self):
        for i, (words, axis, delta) in enumerate(
            [
                ("Raise the arm two millimeter", 2, 2),
                ("Left five millimetres", 1, 5),
                ("Up 2 mm", 2, 2),
                ("Backwards 1 cm", 0, -10),
                ("Can you move the gripper right 2 cm?", 1, -20),
                ("Go forward one centimetre.", 0, 10),
                ("Lower the arm by 3.5 mm.", 2, -3.5),
            ]
        ):
            await self.say(words)
            self.call.updated -= 1
            await self.call.handle(proposal("move_relative", f"move-{i}"))
            await asyncio.gather(*self.call.pending)
            self.dispatch.assert_awaited_once_with("move_relative", {"axis": axis, "delta_mm": delta})
            self.dispatch.reset_mock()
            await self.call.handle(proposal("move_relative", f"again-{i}"))
            await asyncio.gather(*self.call.pending)
            self.dispatch.assert_not_awaited()

    async def test_relative_move_cannot_override_transcript_or_lift(self):
        for i, words in enumerate(
            [
                "Go up 2 cm.",
                "Move up 4 cm",
                "Move down a bit",
                "Move right 2 cm or left 3 cm",
                "Don't move right 1 cm",
                "Move forward 1 cm if clear",
                "Move forward 1 cm then back 5 mm",
            ]
        ):
            await self.say(words)
            self.call.updated -= 1
            await self.call.handle(proposal("move_relative", f"bad-{i}"))
            await asyncio.gather(*self.call.pending)
        await self.say("Move up 2 mm.")
        self.call.updated -= 1
        await self.call.handle(proposal("move_relative", "override", '{"axis":2,"delta_mm":20}'))
        await asyncio.gather(*self.call.pending)
        self.dispatch.assert_not_awaited()

    async def test_status_then_lift_refusal_is_returned_without_retry(self):
        self.dispatch.side_effect = [{"latched": True}, {"error": "The arm is stopped."}]
        for words in [" Raise", " the arm", " two", " centimetres", "."]:
            await self.say(words)
        self.call.updated -= 1
        for tool, call_id in [("status", "check"), ("lift", "start"), ("lift", "again")]:
            await self.call.handle(proposal(tool, call_id))
            await asyncio.gather(*self.call.pending)
        self.assertEqual(
            [call.args for call in self.dispatch.await_args_list], [("status", {}), ("lift", {})]
        )
        result = self.ws.sent[2]["item"]
        self.assertEqual(result["call_id"], "start")
        self.assertEqual(json.loads(result["output"]), {"error": "The arm is stopped."})
        self.assertIn("No fresh", json.loads(self.ws.sent[4]["item"]["output"])["error"])

    async def test_voice_lift_routes_to_the_correct_bench_action(self):
        # Exercise the actual application callback without constructing any hardware.
        bench = Mock(spec=Bench)
        bench.live = Mock(connected=True)
        self.call.dispatch = Bench.voice.__get__(bench, Bench)
        await self.say("Raise the arm 2 centimetres.")
        self.call.updated -= 1
        await self.call.handle(proposal("lift"))
        await asyncio.gather(*self.call.pending)
        bench.approve.assert_awaited_once_with("voice", "lift")
        bench.start.assert_called_once_with("voice", "lift")
        result = json.loads(self.ws.sent[0]["item"]["output"])
        self.assertIn("lift", result["message"])

    async def test_no_permission_from_images_assistant_negation_or_stale_speech(self):
        await self.call.handle({"type": "session.output_transcript.delta", "delta": "Pour the vinegar."})
        self.assertFalse(self.call.timers)
        await self.call.handle(proposal("pour"))
        await asyncio.gather(*self.call.pending)
        for phrase, age in [
            ("Don't pour the vinegar.", 1),
            ("Pour the vinegar?", 1),
            ("Neutralize the acid.", 11),
            ("Pour the vinegar into my hand.", 1),
        ]:
            await self.say(phrase)
            self.call.updated -= age
            await self.call._tool({"name": "pour", "arguments": "{}", "call_id": "a"})
        await self.call.handle(proposal("pour", "c2", '{"target":"arbitrary"}'))
        await self.call.handle(proposal("move", "c3"))
        await asyncio.gather(*self.call.pending)
        self.dispatch.assert_not_awaited()

    async def test_stop_overrides_a_pending_instruction(self):
        await self.say("Pour the vinegar")
        await self.call.handle(proposal("pour"))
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
