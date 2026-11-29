import json
import tempfile
import unittest
from pathlib import Path

from nolthira.memory import SQLiteMemory
from nolthira.skills import SkillManager
from nolthira.team import BUILTIN_ROLES_BY_ID, PRESET_TEAMS, TeamBoard, TeamManager


class CollaborativeTeamTests(unittest.IsolatedAsyncioTestCase):
    async def test_shared_workspace_peer_consultation_and_review_revision_loop(self):
        """
        Verify true collaborative cycle:
        1. Lead plans tasks with dependencies & requires_review
        2. Researcher publishes Shared Workspace finding
        3. Frontend asks Backend live via team_ask_teammate
        4. Reviewer rejects Coder's deliverable -> auto-revision -> Coder fixes -> Re-reviewer approves
        5. Final integration finishes cleanly
        """
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "mem.db"
            mem = SQLiteMemory(db_path)
            skills_dir = root / ".skills"
            skills_dir.mkdir()
            skill_mgr = SkillManager(skills_dir)

            state = {
                "coder_round": 0,
                "reviewer_round": 0,
                "frontend_asked": False,
            }

            class CollabMockLLM:
                model = "mock-collab"

                async def chat_completion(self, messages, tools=None, on_token=None):
                    sys_txt = messages[0].get("content", "")
                    user_txt = "\n".join(str(m.get("content") or "") for m in messages[1:] if m.get("role") == "user")
                    last_role = messages[-1].get("role")

                    # 1. Lead initial planning
                    if "Team Lead" in sys_txt and "Plan this mission" in user_txt:
                        if last_role == "user":
                            return {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [
                                    {
                                        "id": "p_1",
                                        "type": "function",
                                        "function": {
                                            "name": "team_create_task",
                                            "arguments": json.dumps({
                                                "title": "Research API & constraints",
                                                "description": "Investigate project requirements and publish notes",
                                                "assigned_to": "researcher",
                                                "depends_on": [],
                                                "priority": 1,
                                            }),
                                        },
                                    },
                                    {
                                        "id": "p_2",
                                        "type": "function",
                                        "function": {
                                            "name": "team_create_task",
                                            "arguments": json.dumps({
                                                "title": "Implement core API handler",
                                                "description": "Write app.py handler",
                                                "assigned_to": "coder",
                                                "depends_on": ["T1"],
                                                "priority": 1,
                                                "requires_review": True,
                                            }),
                                        },
                                    },
                                    {
                                        "id": "p_3",
                                        "type": "function",
                                        "function": {
                                            "name": "team_create_task",
                                            "arguments": json.dumps({
                                                "title": "Build UI client",
                                                "description": "Consult backend and write client.js",
                                                "assigned_to": "frontend",
                                                "depends_on": ["T2"],
                                                "priority": 2,
                                            }),
                                        },
                                    },
                                ],
                            }
                        return {"role": "assistant", "content": "Mission planned."}

                    # 2. Researcher publishes Shared Workspace note
                    if "Researcher" in sys_txt:
                        if last_role == "user":
                            return {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [{
                                    "id": "res_1",
                                    "type": "function",
                                    "function": {
                                        "name": "team_publish_note",
                                        "arguments": json.dumps({
                                            "category": "architecture",
                                            "title": "Validation required on /orders",
                                            "content": "All handlers must validate non-empty payload and return status JSON.",
                                            "signal": "info",
                                        }),
                                    },
                                }],
                            }
                        return {"role": "assistant", "content": "Published architecture findings."}

                    # 3. Code Writer writes app.py (round 1 buggy, round 2 fixed after review critique)
                    if "Code Writer" in sys_txt:
                        if last_role == "user":
                            state["coder_round"] += 1
                            content_py = (
                                "def handle(x):\n    return {'ok': True}\n"
                                if state["coder_round"] == 1
                                else "def handle(x):\n    if not x:\n        raise ValueError('empty')\n    return {'ok': True, 'x': x}\n"
                            )
                            return {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [{
                                    "id": f"code_{state['coder_round']}",
                                    "type": "function",
                                    "function": {
                                        "name": "write_file",
                                        "arguments": json.dumps({"path": "app.py", "content": content_py}),
                                    },
                                }],
                            }
                        return {"role": "assistant", "content": f"Implemented app.py round {state['coder_round']}."}

                    # 4. Code Reviewer rejects round 1 -> triggers auto-revision -> approves round 2
                    if "Code Reviewer" in sys_txt:
                        if last_role == "user":
                            state["reviewer_round"] += 1
                            if state["reviewer_round"] == 1:
                                return {
                                    "role": "assistant",
                                    "content": "",
                                    "tool_calls": [{
                                        "id": "rev_reject",
                                        "type": "function",
                                        "function": {
                                            "name": "team_submit_review",
                                            "arguments": json.dumps({
                                                "task_id": "T2",
                                                "verdict": "changes_requested",
                                                "feedback": "Missing ValueError check for empty input in app.py",
                                            }),
                                        },
                                    }],
                                }
                            return {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [{
                                    "id": "rev_approve",
                                    "type": "function",
                                    "function": {
                                        "name": "team_submit_review",
                                        "arguments": json.dumps({
                                            "task_id": "T2",
                                            "verdict": "approved",
                                            "feedback": "Verified ValueError validation in app.py.",
                                        }),
                                    },
                                }],
                            }
                        return {"role": "assistant", "content": f"Review round {state['reviewer_round']} submitted."}

                    # 5. Frontend Developer asks Backend live via team_ask_teammate then writes client.js
                    if "Frontend Developer" in sys_txt:
                        if last_role == "user" and not state["frontend_asked"]:
                            state["frontend_asked"] = True
                            return {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [{
                                    "id": "fe_ask",
                                    "type": "function",
                                    "function": {
                                        "name": "team_ask_teammate",
                                        "arguments": json.dumps({
                                            "recipient": "backend",
                                            "question": "Which endpoint path and status field does order creation return?",
                                        }),
                                    },
                                }],
                            }
                        if last_role == "tool" and "Response from @backend" in str(messages[-1].get("content", "")):
                            return {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [{
                                    "id": "fe_write",
                                    "type": "function",
                                    "function": {
                                        "name": "write_file",
                                        "arguments": json.dumps({
                                            "path": "client.js",
                                            "content": "// uses POST /api/orders\nexport const endpoint = '/api/orders';\n",
                                        }),
                                    },
                                }],
                            }
                        return {"role": "assistant", "content": "Frontend client wired cleanly after consulting backend."}

                    # 6. Backend Developer answers Frontend's live question
                    if "Backend Developer" in sys_txt:
                        return {
                            "role": "assistant",
                            "content": "Use POST /api/orders returning { ok: true, orderId }.",
                        }

                    return {"role": "assistant", "content": "Integration verified: all tasks approved."}

            mgr = TeamManager(
                llm_client=CollabMockLLM(),
                memory=mem,
                skill_manager=skill_mgr,
                root_dir=root,
            )
            run = await mgr.run_team(
                task="Build validated order handler and frontend client",
                roles=["researcher", "coder", "backend", "frontend", "reviewer"],
                mode="team",
            )

            board = run.board
            self.assertIsNotNone(board)
            self.assertEqual(board.status, "completed")
            # Shared Workspace note recorded
            self.assertTrue(any(n.category == "architecture" and n.author == "researcher" for n in board.shared_notes))
            # Live peer Q&A happened & was threaded in mailbox
            self.assertTrue(any(m.kind == "question" and m.sender == "frontend" and m.recipient == "backend" for m in board.messages))
            self.assertTrue(any(m.kind == "answer" and m.sender == "backend" and m.recipient == "frontend" for m in board.messages))
            # Revision loop executed cleanly: Coder ran twice (initial + revision) and T2 is approved
            self.assertEqual(state["coder_round"], 2)
            t2 = board.get_task("T2")
            self.assertIsNotNone(t2)
            self.assertEqual(t2.status, "completed")
            self.assertEqual(t2.review_status, "approved")
            self.assertEqual(t2.revision_round, 1)
            self.assertIn("ValueError", (root / "app.py").read_text(encoding="utf-8"))
            self.assertIn("/api/orders", (root / "client.js").read_text(encoding="utf-8"))

    async def test_adaptive_replanning_when_task_fails(self):
        """When a specialist fails, Team Leader wakes up to reassign & recover."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mem = SQLiteMemory(root / "mem2.db")
            skills_dir = root / ".skills"
            skills_dir.mkdir()
            skill_mgr = SkillManager(skills_dir)

            flags = {"reassigned": False}

            class ReplanMockLLM:
                model = "mock-replan"

                async def chat_completion(self, messages, tools=None, on_token=None):
                    sys_txt = messages[0].get("content", "")
                    user_txt = "\n".join(str(m.get("content") or "") for m in messages[1:] if m.get("role") == "user")
                    last_role = messages[-1].get("role")

                    if "Team Lead" in sys_txt and "Plan this mission" in user_txt:
                        if last_role == "user":
                            return {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [{
                                    "id": "rp_1",
                                    "type": "function",
                                    "function": {
                                        "name": "team_create_task",
                                        "arguments": json.dumps({
                                            "title": "Build config module",
                                            "description": "Write config.json",
                                            "assigned_to": "devops",
                                            "depends_on": [],
                                        }),
                                    },
                                }],
                            }
                        return {"role": "assistant", "content": "Planned T1 for devops."}

                    if "Team Lead" in sys_txt and "ADAPTIVE REPLANNING CHECKPOINT" in user_txt:
                        if last_role == "user":
                            flags["reassigned"] = True
                            return {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [{
                                    "id": "rp_reassign",
                                    "type": "function",
                                    "function": {
                                        "name": "team_reassign_task",
                                        "arguments": json.dumps({
                                            "task_id": "T1",
                                            "new_assignee": "coder",
                                            "reason": "DevOps failed; reassigning to Code Writer",
                                        }),
                                    },
                                }],
                            }
                        return {"role": "assistant", "content": "Reassigned T1 to coder."}

                    if "DevOps Engineer" in sys_txt:
                        if last_role == "user":
                            return {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [{
                                    "id": "dev_fail",
                                    "type": "function",
                                    "function": {
                                        "name": "team_update_task",
                                        "arguments": json.dumps({
                                            "task_id": "T1",
                                            "status": "failed",
                                            "result": "Missing docker daemon; cannot finish.",
                                        }),
                                    },
                                }],
                            }
                        return {"role": "assistant", "content": "Failed."}

                    if "Code Writer" in sys_txt:
                        if last_role == "user":
                            return {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [{
                                    "id": "cw_ok",
                                    "type": "function",
                                    "function": {
                                        "name": "write_file",
                                        "arguments": json.dumps({"path": "config.json", "content": '{"ok": true}'}),
                                    },
                                }],
                            }
                        return {"role": "assistant", "content": "Recovered and wrote config.json."}

                    return {"role": "assistant", "content": "Mission complete after adaptive replan."}

            mgr = TeamManager(
                llm_client=ReplanMockLLM(),
                memory=mem,
                skill_manager=skill_mgr,
                root_dir=root,
            )
            run = await mgr.run_team(
                task="Create config.json",
                roles=["devops", "coder"],
                mode="team",
            )
            self.assertTrue(flags["reassigned"])
            self.assertGreaterEqual(run.board.replan_count, 1)
            self.assertEqual(run.board.status, "completed")
            self.assertEqual(run.board.get_task("T1").assigned_to, "coder")
            self.assertTrue((root / "config.json").exists())

    async def test_dependency_failure_propagates_blocks_without_erasing_deps(self):
        board = TeamBoard(run_id="b1", goal="Test", preset="dev", mode="team", roles=["coder", "tester"])
        t1 = await board.create_task("Step 1", "Build", "coder")
        t2 = await board.create_task("Step 2", "Test", "tester", depends_on=[t1.id])
        await board.update_task(t1.id, status="failed", result="Compilation error")

        blocked = await board.propagate_dependency_blocks()
        self.assertEqual([b.id for b in blocked], [t2.id])
        self.assertEqual(board.get_task(t2.id).status, "blocked")
        self.assertEqual(board.get_task(t2.id).depends_on, [t1.id])

    def test_collaborative_roles_and_presets_registered(self):
        for role_id in ("researcher", "designer", "backend", "frontend", "planner", "coder", "reviewer", "tester", "security"):
            self.assertIn(role_id, BUILTIN_ROLES_BY_ID)
        self.assertIn("webapp", PRESET_TEAMS)
        self.assertIn("product", PRESET_TEAMS)


if __name__ == "__main__":
    unittest.main()
