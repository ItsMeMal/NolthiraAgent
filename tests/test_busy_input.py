import asyncio
import contextlib
import io
import re
import unittest

from prompt_toolkit.formatted_text import to_formatted_text
from rich.console import Console

from nolthira.cli import build_bottom_toolbar, build_busy_placeholder, build_prompt_fragments
from nolthira.core.agent import NolthiraAgent
from nolthira.core.runtime import BusyInputRuntime
from nolthira.ui.controller import AgentUIController


class _FakeMemory:
    def __init__(self):
        self.messages = []

    def create_session(self, session_id, title=""):
        self.session_id = session_id
        return session_id

    def get_session_history(self, session_id):
        return list(self.messages)

    def save_message(self, session_id, role, content, tool_calls=None, tool_call_id=None):
        msg = {"role": role, "content": content}
        if tool_calls:
            msg["tool_calls"] = tool_calls
        if tool_call_id:
            msg["tool_call_id"] = tool_call_id
        self.messages.append(msg)

    def get_all_memories(self, limit=20):
        return []


class _FakeSkills:
    def get_skills_summary(self, compact=True):
        return "No skills."


class _FakeRegistry:
    def __init__(self, tool_delay: float = 0.0):
        self.tool_delay = tool_delay
        self.executed = []

    def get(self, name):
        return None

    def to_openai_schemas(self):
        return [
            {
                "type": "function",
                "function": {
                    "name": "list_dir",
                    "description": "List directory",
                    "parameters": {"type": "object", "properties": {}},
                },
            }
        ]

    async def execute_tool(self, name, args):
        self.executed.append((name, args))
        if self.tool_delay:
            await asyncio.sleep(self.tool_delay)
        return "dir_ok"


class BusyInputTests(unittest.IsolatedAsyncioTestCase):
    async def test_agent_steer_injects_safely_after_tool_batch(self):
        mem = _FakeMemory()
        reg = _FakeRegistry(tool_delay=0.05)

        class SteerLLM:
            def __init__(self):
                self.temperature = 0.2
                self.turns = 0
                self.seen_messages = []

            async def chat_completion(self, messages, tools=None, on_token=None):
                self.turns += 1
                self.seen_messages.append(list(messages))
                if self.turns == 1:
                    return {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "id": "tc_steer_1",
                                "type": "function",
                                "function": {"name": "list_dir", "arguments": "{}"},
                            }
                        ],
                    }
                return {"role": "assistant", "content": "Followed steer."}

        llm = SteerLLM()
        agent = NolthiraAgent(
            llm_client=llm,
            memory=mem,
            skill_manager=_FakeSkills(),
            registry=reg,
            session_id="steer-sess",
        )

        task = asyncio.create_task(agent.run("Check workspace"))
        await asyncio.sleep(0.02)
        self.assertTrue(agent.steer("Also focus on auth module"))
        out = await task
        self.assertEqual(out, "Followed steer.")

        # Verify tool answer preceded the live steer message in SQLite history
        roles = [m["role"] for m in mem.messages]
        tool_idx = roles.index("tool")
        steer_indices = [
            i for i, m in enumerate(mem.messages)
            if m["role"] == "user" and "[Live User Steer]: Also focus on auth module" in (m.get("content") or "")
        ]
        self.assertEqual(len(steer_indices), 1)
        self.assertGreater(steer_indices[0], tool_idx)

    async def test_busy_runtime_queue_runs_fifo_without_blocking(self):
        mem = _FakeMemory()
        prompts_ran = []

        class SlowLLM:
            def __init__(self):
                self.temperature = 0.2

            async def chat_completion(self, messages, tools=None, on_token=None):
                last_user = next(
                    (m["content"] for m in reversed(messages) if m["role"] == "user"),
                    "",
                )
                prompts_ran.append(last_user)
                await asyncio.sleep(0.05)
                return {"role": "assistant", "content": f"Done: {last_user}"}

        agent = NolthiraAgent(
            llm_client=SlowLLM(),
            memory=mem,
            skill_manager=_FakeSkills(),
            registry=_FakeRegistry(),
            session_id="queue-sess",
        )
        ui_updates = []
        runtime = BusyInputRuntime(
            agent=agent,
            on_ui_update=lambda: ui_updates.append(True),
        )

        runtime.start_turn("first task")
        await asyncio.sleep(0.01)
        self.assertTrue(runtime.is_busy)
        self.assertEqual(runtime.enqueue("second queued task"), 1)
        self.assertEqual(runtime.enqueue("third queued task"), 2)
        self.assertEqual(runtime.queue_snapshot(), ["second queued task", "third queued task"])

        await runtime.wait_idle()
        self.assertFalse(runtime.is_busy)
        self.assertEqual(runtime.queue_count, 0)
        self.assertEqual(prompts_ran, ["first task", "second queued task", "third queued task"])
        self.assertGreaterEqual(len(ui_updates), 2)

    async def test_busy_runtime_redirect_cancels_cleanly_and_starts_new_turn(self):
        mem = _FakeMemory()
        started_event = asyncio.Event()

        class RedirectLLM:
            def __init__(self):
                self.temperature = 0.2
                self.calls = 0

            async def chat_completion(self, messages, tools=None, on_token=None):
                self.calls += 1
                last_user = next(
                    (m["content"] for m in reversed(messages) if m["role"] == "user"),
                    "",
                )
                if last_user == "slow original":
                    started_event.set()
                    await asyncio.sleep(5.0)
                    return {"role": "assistant", "content": "unreachable"}
                return {"role": "assistant", "content": f"Redirected OK: {last_user}"}

        agent = NolthiraAgent(
            llm_client=RedirectLLM(),
            memory=mem,
            skill_manager=_FakeSkills(),
            registry=_FakeRegistry(),
            session_id="redirect-sess",
        )
        runtime = BusyInputRuntime(agent=agent)

        runtime.start_turn("slow original")
        await asyncio.wait_for(started_event.wait(), timeout=1.0)
        self.assertTrue(runtime.is_busy)

        await runtime.redirect("new redirected task")
        await runtime.wait_idle()
        self.assertFalse(runtime.is_busy)
        assistant_texts = [m["content"] for m in mem.messages if m["role"] == "assistant"]
        self.assertTrue(any("Redirected OK: new redirected task" in t for t in assistant_texts))

    async def test_composer_mode_ui_avoids_rich_live_and_renders_busy_hud(self):
        invalidations = []
        buf = io.StringIO()
        ctrl = AgentUIController(
            model_name="openrouter/deepai-cyber",
            console_instance=Console(file=buf, width=96, legacy_windows=False),
            mode_id="auto",
            composer_mode=True,
            on_state_change=lambda: invalidations.append(True),
        )
        ctrl.on_usage({"input_tokens": 1200, "output_tokens": 300, "total_tokens": 1500, "context_window": 10000, "source": "provider"})
        ctrl.start_thinking("Executing write_file...")
        await asyncio.sleep(0.15)
        self.assertIsNone(ctrl.live)
        self.assertGreaterEqual(len(invalidations), 1)

        ansi_banner = ctrl.render_busy_banner_ansi(width=92, queued_count=2)
        plain_banner = re.sub(r"\x1b\[[0-9;]*m", "", ansi_banner)  # title shimmer splits styled runs
        self.assertIn("nolthira", plain_banner)
        self.assertIn("2 queued", plain_banner)

        ctx = ctrl.context_summary()
        self.assertEqual(ctx["pct"], 15)
        self.assertEqual(ctx["label"], "ctx 15%")

        written_lines = []
        class _LineCapture(io.StringIO):
            def write(self, s):
                if s:
                    written_lines.append(s)
                return super().write(s)

        cap_buf = _LineCapture()
        cap_ctrl = AgentUIController(
            model_name="openrouter/deepai-cyber",
            console_instance=Console(file=cap_buf, width=96, legacy_windows=False),
            mode_id="auto",
            composer_mode=True,
        )
        with contextlib.redirect_stdout(cap_buf):
            cap_ctrl.on_token("Hello ")
            cap_ctrl.on_token("from ")
            cap_ctrl.on_token("Nolthira.\nSecond ")
            cap_ctrl.on_token("line.")
            cap_ctrl.finish_stream()
        cap_text = cap_buf.getvalue()
        self.assertIn("Hello from Nolthira.", cap_text)
        self.assertIn("Second line.", cap_text)
        for chunk in written_lines:
            self.assertTrue(chunk.endswith("\n"), f"Composer mode wrote partial non-newline chunk: {chunk!r}")

        # Verify prompt fragments, placeholder, and toolbar HUD helper output
        ph = build_busy_placeholder(True, queue_count=2)
        self.assertIn("type to redirect this turn", ph[0][1])
        self.assertIn("2 queued", ph[0][1])

        frags = to_formatted_text(
            build_prompt_fragments(
                "deepai-cyber",
                "code",
                "NolthiraAgent",
                "main",
                busy=True,
                busy_ansi=ansi_banner,
                queue_count=2,
                queue_preview=["build tests", "run lint"],
                term_width=92,
            )
        )
        frag_txt = "".join(t for _, t in frags)
        self.assertIn("Queued (2)", frag_txt)
        self.assertIn("╭", frag_txt)
        self.assertIn("│ ❯ ", frag_txt)

        bar = build_bottom_toolbar(
            "code",
            "Mallss",
            "sess1234",
            busy=True,
            model_name="deepai-cyber",
            ctx_summary=ctx,
            elapsed=2.3,
            workspace_name="NolthiraAgent",
            git_branch="main",
            queue_count=2,
        )
        bar_txt = "".join(t for _, t in bar)
        self.assertIn("ctx 15%", bar_txt)
        self.assertIn("2 queued", bar_txt)
        self.assertIn("╰", bar_txt)
        self.assertNotIn("2.3s", bar_txt)
        self.assertNotIn("ctrl+s", bar_txt)


if __name__ == "__main__":
    unittest.main()
