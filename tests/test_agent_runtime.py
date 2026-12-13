import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from nolthira.core.agent import NolthiraAgent


class FakeMemory:
    def __init__(self):
        self.messages = []
        self.sessions = {}

    def create_session(self, session_id, title=""):
        self.session_id = session_id
        self.sessions.setdefault(session_id, {"summary": None, "summary_msg_count": 0})
        return session_id

    def get_session(self, session_id):
        return dict(self.sessions.get(session_id, {"summary": None, "summary_msg_count": 0}))

    def set_session_summary(self, session_id, summary, msg_count):
        self.sessions.setdefault(session_id, {})
        self.sessions[session_id]["summary"] = summary
        self.sessions[session_id]["summary_msg_count"] = int(msg_count)

    def get_session_history(self, session_id):
        return list(self.messages)

    def save_message(self, session_id, role, content, tool_calls=None, tool_call_id=None):
        message = {"role": role, "content": content}
        if tool_calls:
            message["tool_calls"] = tool_calls
        if tool_call_id:
            message["tool_call_id"] = tool_call_id
        self.messages.append(message)

    def get_all_memories(self, limit=20):
        return []


class FakeSkills:
    def get_skills_summary(self, compact=True):
        return "No skills."


class FakeRegistry:
    def __init__(self):
        self.calls = []

    def get(self, name):
        return None

    def to_openai_schemas(self):
        return [{
            "type": "function",
            "function": {
                "name": "fake_tool",
                "description": "A test tool.",
                "parameters": {
                    "type": "object",
                    "properties": {"value": {"type": "string"}},
                    "required": ["value"],
                },
            },
        }]

    async def execute_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return "Tool completed: " + arguments.get("value", "")


class ScriptedLLM:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.context_window = 0

    async def chat_completion(self, messages, tools=None, on_token=None):
        self.calls.append({"messages": list(messages), "tools": tools})
        if not self.responses:
            raise AssertionError("Unexpected extra LLM call")
        return self.responses.pop(0)


class AutoCompactingScriptedLLM(ScriptedLLM):
    def __init__(self, responses):
        super().__init__(responses)
        self.compaction_calls = []

    async def chat_completion(self, messages, tools=None, on_token=None):
        first = str((messages[0] or {}).get("content") or "") if messages else ""
        if "compressing an autonomous coding agent's execution history" in first.lower():
            self.compaction_calls.append({"messages": list(messages), "tools": tools})
            return {
                "role": "assistant",
                "content": (
                    "Goal: inspect the requested operation.\n"
                    "Tool evidence: BUILD_ERROR_MARKER_XYZZY was present in the command output.\n"
                    "State: tool execution finished; continue from the captured result."
                ),
            }
        return await super().chat_completion(messages, tools=tools, on_token=on_token)


class LargeDiagnosticRegistry(FakeRegistry):
    async def execute_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return (
            "Exit Code: 1\nSTDERR: "
            + ("large-build-log-" * 1600)
            + "\nBUILD_ERROR_MARKER_XYZZY"
        )


def tool_call(call_id="call-1", value="ok", content=None):
    return {
        "role": "assistant",
        "content": content,
        "tool_calls": [{
            "id": call_id,
            "type": "function",
            "function": {
                "name": "fake_tool",
                "arguments": '{"value":"' + value + '"}',
            },
        }],
    }


class AgentRuntimeContinuationTests(unittest.IsolatedAsyncioTestCase):
    def make_agent(self, llm, max_steps=6):
        memory = FakeMemory()
        registry = FakeRegistry()
        agent = NolthiraAgent(
            llm_client=llm,
            memory=memory,
            skill_manager=FakeSkills(),
            registry=registry,
            soul_path=Path(tempfile.gettempdir()) / "nexus-test-soul-does-not-exist.md",
            max_steps=max_steps,
            mode="auto",
        )
        return agent, memory, registry

    async def test_malformed_tool_call_is_not_saved_and_gets_one_automatic_retry(self):
        malformed = tool_call(call_id="bad-call")
        malformed["tool_calls"][0]["function"]["arguments"] = '{"value":'
        llm = ScriptedLLM([
            malformed,
            tool_call(call_id="good-call", value="recovered"),
            {"role": "assistant", "content": "The tool call was corrected and the task completed."},
        ])
        agent, memory, registry = self.make_agent(llm)

        result = await agent.run("Run the requested tool.")

        self.assertEqual(result, "The tool call was corrected and the task completed.")
        self.assertEqual(registry.calls, [("fake_tool", {"value": "recovered"})])
        self.assertEqual(len(llm.calls), 3)
        retry_history = llm.calls[1]["messages"]
        self.assertIn("Regenerate the tool call from scratch", retry_history[-1]["content"])
        self.assertFalse(any(
            call.get("id") == "bad-call"
            for message in retry_history
            for call in (message.get("tool_calls") or [])
        ))
        self.assertFalse(any(
            call.get("id") == "bad-call"
            for message in memory.messages
            for call in (message.get("tool_calls") or [])
        ))

    async def test_heal_history_removes_malformed_calls_and_their_orphan_tool_results(self):
        llm = ScriptedLLM([{"role": "assistant", "content": "History cleaned."}])
        agent, memory, _ = self.make_agent(llm)
        memory.messages = [
            {
                "role": "assistant",
                "content": "[calling tools]",
                "tool_calls": [{
                    "id": "poisoned-call",
                    "type": "function",
                    "function": {"name": "fake_tool", "arguments": '{"value":'},
                }],
            },
            {
                "role": "tool",
                "tool_call_id": "poisoned-call",
                "content": "Invalid-arguments error",
            },
        ]

        healed = agent._heal_history(memory.messages)

        self.assertEqual(len(healed), 1)
        self.assertEqual(healed[0]["role"], "assistant")
        self.assertNotIn("tool_calls", healed[0])
        self.assertIn("malformed tool call", healed[0]["content"].lower())


    async def test_manual_compact_persists_summary_and_reuses_it_on_next_turn(self):
        llm = ScriptedLLM([
            {"role": "assistant", "content": "- User is building a website.\n- The project uses a custom stack."},
            {"role": "assistant", "content": "The previous context was restored and the follow-up is complete."},
        ])
        agent, memory, _ = self.make_agent(llm)
        for index in range(8):
            memory.messages.append({"role": "user", "content": f"Earlier user request {index}"})
            memory.messages.append({"role": "assistant", "content": f"Earlier assistant result {index}"})
        original_message_count = len(memory.messages)

        result = await agent.compact_history()

        self.assertEqual(result["status"], "compacted")
        self.assertLess(result["after_context_messages"], result["before_context_messages"])
        self.assertEqual(len(memory.messages), original_message_count)
        session = memory.get_session(agent.session_id)
        self.assertGreater(session["summary_msg_count"], 0)
        self.assertIn("building a website", session["summary"])

        reply = await agent.run("Continue with the next task.")

        self.assertEqual(reply, "The previous context was restored and the follow-up is complete.")
        next_request_messages = llm.calls[1]["messages"]
        self.assertTrue(any(
            "Compacted Earlier Session Context" in str(message.get("content") or "")
            for message in next_request_messages
        ))
        self.assertFalse(any(
            "Earlier user request 0" in str(message.get("content") or "")
            for message in next_request_messages
        ))

    async def test_manual_compact_reports_insufficient_history_without_changing_session(self):
        llm = ScriptedLLM([])
        agent, memory, _ = self.make_agent(llm)
        memory.messages = [
            {"role": "user", "content": "A short question."},
            {"role": "assistant", "content": "A short answer."},
        ]

        result = await agent.compact_history()

        self.assertEqual(result["status"], "insufficient_history")
        self.assertEqual(memory.get_session(agent.session_id)["summary_msg_count"], 0)
        self.assertEqual(len(llm.calls), 0)

        memory.messages = [{"role": "user", "content": "Only one message exists."}]
        single_message_result = await agent.compact_history()
        self.assertEqual(single_message_result["status"], "insufficient_history")
        self.assertEqual(len(llm.calls), 0)

    async def test_long_current_turn_tool_results_are_not_compacted_mid_turn(self):
        response = tool_call(call_id="large-diagnostic", value="collect")
        signature = "active-gemini-thought-signature"
        response["tool_calls"][0]["extra_content"] = {
            "google": {"thought_signature": signature}
        }
        llm = AutoCompactingScriptedLLM([
            response,
            {"role": "assistant", "content": "The tool result was inspected and the task is complete."},
        ])
        llm.context_window = 10000
        memory = FakeMemory()
        registry = LargeDiagnosticRegistry()
        agent = NolthiraAgent(
            llm_client=llm,
            memory=memory,
            skill_manager=FakeSkills(),
            registry=registry,
            soul_path=Path(tempfile.gettempdir()) / "nexus-test-soul-does-not-exist.md",
            max_steps=4,
            mode="auto",
        )

        result = await agent.run("Run the diagnostic tool and inspect its result.")

        self.assertEqual(result, "The tool result was inspected and the task is complete.")
        self.assertEqual(len(registry.calls), 1)
        self.assertEqual(len(llm.compaction_calls), 0)
        self.assertTrue(any(
            call.get("extra_content", {}).get("google", {}).get("thought_signature") == signature
            for message in memory.messages
            for call in (message.get("tool_calls") or [])
        ))
        self.assertTrue(any(
            message.get("role") == "tool"
            and "BUILD_ERROR_MARKER_XYZZY" in str(message.get("content") or "")
            for message in memory.messages
        ))

    async def test_compacted_context_is_reapplied_by_a_new_agent_instance(self):
        llm = ScriptedLLM([
            {"role": "assistant", "content": "Earlier decisions and file changes were summarized."},
        ])
        agent, memory, _ = self.make_agent(llm)
        for index in range(12):
            memory.messages.append({"role": "user", "content": f"Historical task {index}"})
            memory.messages.append({"role": "assistant", "content": f"Historical result {index}"})

        compact_result = await agent.compact_history(keep_recent=6)
        self.assertEqual(compact_result["status"], "compacted")

        restored_agent = NolthiraAgent(
            llm_client=ScriptedLLM([]),
            memory=memory,
            skill_manager=FakeSkills(),
            registry=FakeRegistry(),
            soul_path=Path(tempfile.gettempdir()) / "nexus-test-soul-does-not-exist.md",
            session_id=agent.session_id,
            mode="auto",
        )
        restored = await restored_agent._compact_history(
            memory.get_session_history(restored_agent.session_id),
        )
        self.assertTrue(any(
            "Compacted Earlier Session Context" in str(message.get("content") or "")
            for message in restored
        ))
        self.assertFalse(any(
            "Historical task 0" in str(message.get("content") or "")
            for message in restored
        ))

    async def test_auto_compaction_preserves_current_turn_tool_call_signature(self):
        llm = AutoCompactingScriptedLLM([])
        agent, memory, _ = self.make_agent(llm)
        for index in range(10):
            memory.messages.append({"role": "user", "content": f"Historical task {index}: " + ("x" * 220)})
            memory.messages.append({"role": "assistant", "content": f"Historical result {index}: " + ("y" * 220)})

        # A complete prior tool step may be summarized as part of its old turn.
        memory.messages.extend([
            {
                "role": "assistant",
                "content": "[calling tools]",
                "tool_calls": [{
                    "id": "old-gemini-call",
                    "type": "function",
                    "extra_content": {"google": {"thought_signature": "old-turn-signature"}},
                    "function": {"name": "list_dir", "arguments": '{"path":"old"}'},
                }],
            },
            {"role": "tool", "tool_call_id": "old-gemini-call", "content": "BUILD_ERROR_MARKER_XYZZY"},
        ])

        preserve_from = len(memory.messages)
        signature = "current-turn-signature-must-remain-opaque"
        memory.messages.extend([
            {"role": "user", "content": "Read all project docs."},
            {
                "role": "assistant",
                "content": "[calling tools]",
                "tool_calls": [{
                    "id": "gemini-call-current",
                    "type": "function",
                    "extra_content": {"google": {"thought_signature": signature}},
                    "function": {"name": "list_dir", "arguments": '{"path":"."}'},
                }],
            },
            {"role": "tool", "tool_call_id": "gemini-call-current", "content": "Current directory listing"},
        ])

        compacted = await agent._compact_history(
            memory.get_session_history(agent.session_id),
            preserve_from=preserve_from,
            context_window=4096,
            trigger_ratio=0.10,
            target_ratio=0.10,
        )

        self.assertEqual(len(llm.compaction_calls), 1)
        compact_transcript = llm.compaction_calls[0]["messages"][1]["content"]
        self.assertIn("TOOL CALLS", compact_transcript)
        self.assertIn("TOOL RESULT", compact_transcript)
        self.assertIn("BUILD_ERROR_MARKER_XYZZY", compact_transcript)
        self.assertTrue(any(
            call.get("extra_content", {}).get("google", {}).get("thought_signature") == signature
            for message in compacted
            for call in (message.get("tool_calls") or [])
        ))
        self.assertTrue(any(
            message.get("role") == "tool"
            and message.get("tool_call_id") == "gemini-call-current"
            for message in compacted
        ))
        self.assertGreater(memory.get_session(agent.session_id)["summary_msg_count"], 0)
        self.assertLessEqual(memory.get_session(agent.session_id)["summary_msg_count"], preserve_from)

    async def test_legacy_xml_tool_invocation_is_dispatched_instead_of_shown_as_text(self):
        legacy_tool_text = (
            "fake_tool\n</invoke>\n"
            "<fake_tool><argkey>value</argkey><argvalue>called from XML</argvalue></fake_tool>"
        )
        llm = ScriptedLLM([
            {"role": "assistant", "content": legacy_tool_text},
            {"role": "assistant", "content": "The tool executed successfully."},
        ])
        agent, memory, registry = self.make_agent(llm)

        result = await agent.run("Read the requested files.")

        self.assertEqual(result, "The tool executed successfully.")
        self.assertEqual(registry.calls, [("fake_tool", {"value": "called from XML"})])
        self.assertFalse(any("<argkey>" in str(msg.get("content", "")) for msg in memory.messages))

    async def test_tool_call_narration_is_not_mistaken_for_final_answer(self):
        llm = ScriptedLLM([
            tool_call(content="I found the issue. I am checking the file now."),
            {"role": "assistant", "content": "The file is correct and the check passed."},
        ])
        agent, memory, registry = self.make_agent(llm)

        result = await agent.run("Inspect and verify the file.")

        self.assertEqual(result, "The file is correct and the check passed.")
        self.assertEqual(len(registry.calls), 1)
        self.assertEqual(len(llm.calls), 2)
        self.assertEqual(llm.calls[1]["messages"][-1]["role"], "tool")
        self.assertEqual(memory.messages[-1]["content"], result)

    async def test_empty_assistant_turn_after_tool_gets_one_continuation_retry(self):
        llm = ScriptedLLM([
            tool_call(content="I am applying the requested change."),
            {"role": "assistant", "content": ""},
            {"role": "assistant", "content": "The change is complete and verified."},
        ])
        agent, _, registry = self.make_agent(llm)

        result = await agent.run("Apply and verify the change.")

        self.assertEqual(result, "The change is complete and verified.")
        self.assertEqual(len(registry.calls), 1)
        self.assertEqual(len(llm.calls), 3)
        self.assertIn(
            "Continue the existing task",
            llm.calls[2]["messages"][-1]["content"],
        )

    async def test_step_budget_after_tool_call_still_generates_a_truthful_summary(self):
        llm = ScriptedLLM([
            tool_call(content="I am creating the file."),
            {"role": "assistant", "content": "A file was created, but verification has not run yet."},
        ])
        agent, memory, registry = self.make_agent(llm, max_steps=1)

        result = await agent.run("Create a file and verify it.")

        self.assertEqual(result, "A file was created, but verification has not run yet.")
        self.assertEqual(len(registry.calls), 1)
        self.assertEqual(len(llm.calls), 2)
        self.assertIsNone(llm.calls[1]["tools"])
        self.assertEqual(memory.messages[-1]["content"], result)


class FakeCommandRegistry:
    def __init__(self, results):
        self.results = list(results)
        self.calls = []

    def get(self, name):
        return None

    def to_openai_schemas(self):
        return [{
            "type": "function",
            "function": {
                "name": "run_command",
                "description": "Run a shell command.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "command": {"type": "string"},
                        "timeout": {"type": "integer"},
                    },
                    "required": ["command"],
                },
            },
        }]

    async def execute_tool(self, name, arguments):
        self.calls.append(dict(arguments))
        return self.results.pop(0)


def command_tool_call(call_id, command, timeout=120):
    return {
        "role": "assistant",
        "content": "[calling tools]",
        "tool_calls": [{
            "id": call_id,
            "type": "function",
            "function": {
                "name": "run_command",
                "arguments": json.dumps({"command": command, "timeout": timeout}),
            },
        }],
    }


class FakeEnvRecoveryRegistry:
    def __init__(self, command_results):
        self.command_results = list(command_results)
        self.calls = []

    def get(self, name):
        return None

    def to_openai_schemas(self):
        return [
            {
                "type": "function",
                "function": {
                    "name": "run_command",
                    "description": "Run a shell command.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "command": {"type": "string"},
                            "timeout": {"type": "integer"},
                        },
                        "required": ["command"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "update_env",
                    "description": "Safely update selected environment variables.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string"},
                            "updates": {"type": "object"},
                        },
                        "required": ["updates"],
                    },
                },
            },
        ]

    async def execute_tool(self, name, arguments):
        self.calls.append((name, dict(arguments)))
        if name == "update_env":
            return "Successfully updated 1 environment variable(s) in '.env': DATABASE_URL. Existing values were not read or returned."
        if name == "run_command":
            return self.command_results.pop(0)
        raise AssertionError(f"Unexpected tool: {name}")


def env_update_tool_call(call_id, updates):
    return {
        "role": "assistant",
        "content": "[calling tools]",
        "tool_calls": [{
            "id": call_id,
            "type": "function",
            "function": {
                "name": "update_env",
                "arguments": json.dumps({"path": ".env", "updates": updates}),
            },
        }],
    }


class AgentCommandRecoveryTests(unittest.IsolatedAsyncioTestCase):
    def make_agent(self, llm, registry, max_steps=8):
        memory = FakeMemory()
        agent = NolthiraAgent(
            llm_client=llm,
            memory=memory,
            skill_manager=FakeSkills(),
            registry=registry,
            soul_path=Path(tempfile.gettempdir()) / "nexus-test-soul-does-not-exist.md",
            max_steps=max_steps,
            mode="auto",
        )
        return agent, memory

    async def test_failed_command_cannot_bypass_loop_guard_by_changing_timeout(self):
        deploy = "npx prisma migrate deploy"
        status = "npx prisma migrate status"
        llm = ScriptedLLM([
            command_tool_call("cmd-1", deploy, timeout=300),
            command_tool_call("cmd-2", deploy, timeout=300),
            command_tool_call("cmd-3", deploy, timeout=180),
            command_tool_call("cmd-4", status, timeout=60),
            {"role": "assistant", "content": "Migration status was inspected; the failed deploy still needs its specific error repaired."},
        ])
        registry = FakeCommandRegistry([
            "Exit Code: 0\nSTDOUT:\nInitial deployment completed.",
            "[COMMAND FAILED: exit code 1]\nSTDERR:\nP3009: a previous migration failed.",
            "Exit Code: 0\nSTDOUT:\nNo pending migrations.",
        ])
        agent, _ = self.make_agent(llm, registry)

        result = await agent.run("Deploy database migrations and verify their status.")

        self.assertIn("Migration status was inspected", result)
        self.assertEqual(
            [call["command"] for call in registry.calls],
            [deploy, deploy, status],
        )
        guarded_turn = llm.calls[3]["messages"]
        self.assertTrue(any(
            "was NOT executed" in str(message.get("content", ""))
            and "Changing only its timeout does not fix that failure" in str(message.get("content", ""))
            for message in guarded_turn
        ))

    async def test_same_command_can_retry_after_successful_environment_remediation(self):
        command = "npx prisma migrate deploy"
        llm = ScriptedLLM([
            command_tool_call("cmd-fail", command, timeout=300),
            env_update_tool_call("env-fix", {"DATABASE_URL": "postgresql://mock/db"}),
            command_tool_call("cmd-retry", command, timeout=300),
            {"role": "assistant", "content": "Database URL was updated securely and the migration then completed."},
        ])
        registry = FakeEnvRecoveryRegistry([
            "[COMMAND FAILED: exit code 1]\nSTDERR:\nP1001: database server is unreachable.",
            "Exit Code: 0\nSTDOUT:\nMigrations applied.",
        ])
        agent, _ = self.make_agent(llm, registry)

        result = await agent.run("Configure the database connection and deploy migrations.")

        self.assertIn("migration then completed", result)
        self.assertEqual([name for name, _ in registry.calls], ["run_command", "update_env", "run_command"])
        self.assertEqual(registry.calls[0][1]["command"], command)
        self.assertEqual(registry.calls[2][1]["command"], command)
        self.assertTrue(any(
            "Successfully updated 1 environment variable" in str(message.get("content", ""))
            for message in llm.calls[2]["messages"]
        ))

    async def test_explicit_timeout_allows_one_retry_with_a_longer_timeout(self):
        command = "npx prisma generate"
        llm = ScriptedLLM([
            command_tool_call("timeout-1", command, timeout=120),
            command_tool_call("timeout-2", command, timeout=360),
            {"role": "assistant", "content": "Prisma generation completed after one longer-timeout retry."},
        ])
        registry = FakeCommandRegistry([
            "Error: Command timed out after 300 seconds (process tree terminated cleanly).",
            "Exit Code: 0\nSTDOUT:\nPrisma Client generated.",
        ])
        agent, _ = self.make_agent(llm, registry)

        result = await agent.run("Generate the Prisma client.")

        self.assertIn("completed after one longer-timeout retry", result)
        self.assertEqual(len(registry.calls), 2)
        self.assertEqual(registry.calls[1]["timeout"], 360)


class FakeRepeatableProcessRegistry:
    def __init__(self):
        self.calls = []

    def to_openai_schemas(self):
        return [{
            "type": "function",
            "function": {
                "name": "process",
                "description": "Read process output.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "action": {"type": "string"},
                        "session_id": {"type": "string"},
                    },
                    "required": ["action", "session_id"],
                },
            },
        }]

    def get(self, name):
        return None

    async def execute_tool(self, name, arguments):
        self.calls.append(dict(arguments))
        return "Process log: still running; fresh output available."


def repeatable_log_call(call_id):
    return {
        "role": "assistant",
        "content": "[calling tools]",
        "tool_calls": [{
            "id": call_id,
            "type": "function",
            "function": {
                "name": "process",
                "arguments": json.dumps({"action": "log", "session_id": "proc_test"}),
            },
        }],
    }


class RepeatableProcessReadTests(unittest.IsolatedAsyncioTestCase):
    async def test_identical_process_log_reads_are_allowed(self):
        llm = ScriptedLLM([
            repeatable_log_call("log-1"),
            repeatable_log_call("log-2"),
            repeatable_log_call("log-3"),
            {"role": "assistant", "content": "The background process is still running."},
        ])
        memory = FakeMemory()
        registry = FakeRepeatableProcessRegistry()
        agent = NolthiraAgent(
            llm_client=llm,
            memory=memory,
            skill_manager=FakeSkills(),
            registry=registry,
            soul_path=Path(tempfile.gettempdir()) / "nexus-test-soul-does-not-exist.md",
            max_steps=6,
            mode="auto",
        )
        result = await agent.run("Check the running background process logs.")
        self.assertEqual(result, "The background process is still running.")
        self.assertEqual(len(registry.calls), 3)
        self.assertTrue(all(
            call == {"action": "log", "session_id": "proc_test"}
            for call in registry.calls
        ))


if __name__ == "__main__":
    unittest.main()
