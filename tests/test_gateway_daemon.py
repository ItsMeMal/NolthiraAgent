import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nolthira.gateways.daemon import (
    GATEWAY_PLATFORMS,
    GatewayDaemonManager,
    configured_gateway_targets,
)


class GatewayDaemonConfigurationTests(unittest.TestCase):
    def test_platforms_are_detected_using_adapter_credential_rules(self):
        env = {
            "TELEGRAM_BOT_TOKEN": "12345:telegram-token",
            "DISCORD_BOT_TOKEN": "d" * 30,
            "WHATSAPP_API_TOKEN": "wa-token",
            "WHATSAPP_PHONE_NUMBER_ID": "123456",
            "SLACK_BOT_TOKEN": "xoxb-test-token",
            "EMAIL_USER": "bot@example.com",
            "EMAIL_PASS": "secret",
            "EMAIL_IMAP_HOST": "imap.example.com",
            "EMAIL_SMTP_HOST": "smtp.example.com",
        }
        self.assertEqual(configured_gateway_targets(env), list(GATEWAY_PLATFORMS))

    def test_disabled_whatsapp_is_not_reported_as_configured(self):
        env = {
            "WHATSAPP_ENABLED": "false",
            "WHATSAPP_API_TOKEN": "wa-token",
            "WHATSAPP_PHONE_NUMBER_ID": "123456",
        }
        self.assertEqual(configured_gateway_targets(env), [])

    def test_whatsapp_bridge_is_supported_without_cloud_api_credentials(self):
        env = {"WHATSAPP_BRIDGE_URL": "http://127.0.0.1:8090"}
        self.assertEqual(configured_gateway_targets(env), ["whatsapp"])


class GatewayDaemonProcessTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.manager = GatewayDaemonManager(Path(self.temp_dir.name))

    def test_start_spawns_a_detached_worker_and_writes_private_pid_state(self):
        env = {"TELEGRAM_BOT_TOKEN": "12345:telegram-token"}
        with patch.dict(os.environ, env, clear=True), patch(
            "nolthira.gateways.daemon.subprocess.Popen"
        ) as popen:
            popen.return_value.pid = 43210
            result = self.manager.start("telegram")

        self.assertEqual(result, {"telegram": "started"})
        args, kwargs = popen.call_args
        self.assertIn("--gateway-worker", args[0])
        self.assertIn("telegram", args[0])
        if os.name == "nt":
            self.assertTrue(kwargs["creationflags"])
        else:
            self.assertTrue(kwargs["start_new_session"])
        self.assertEqual(kwargs["stdin"], -3)  # subprocess.DEVNULL
        state_path = self.manager._state_path("telegram")
        state = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertEqual(state["pid"], 43210)
        self.assertEqual(state["target"], "telegram")
        self.assertTrue(state["instance_id"])
        self.assertTrue(Path(state["log_file"]).parent.is_dir())
        if os.name != "nt":
            self.assertEqual(state_path.stat().st_mode & 0o777, 0o600)

    def test_unconfigured_targets_are_not_spawned(self):
        with patch.dict(os.environ, {}, clear=True), patch(
            "nolthira.gateways.daemon.subprocess.Popen"
        ) as popen:
            result = self.manager.start("all")
        self.assertTrue(all(value == "not_configured" for value in result.values()))
        popen.assert_not_called()

    def test_status_removes_stale_pid_record(self):
        with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "12345:telegram-token"}, clear=True):
            self.manager._write_state("telegram", {
                "pid": 2147483647,
                "target": "telegram",
                "instance_id": "stale",
            })
            result = self.manager.status("telegram")
        self.assertEqual(result, {"telegram": "stopped"})
        self.assertFalse(self.manager._state_path("telegram").exists())

    def test_stop_sends_sigterm_and_removes_its_state(self):
        self.manager._write_state("telegram", {
            "pid": 43210,
            "target": "telegram",
            "instance_id": "instance-1",
        })
        with patch.object(self.manager, "_is_running", return_value=True), patch.object(
            self.manager, "_pid_exists", side_effect=[True, False, False]
        ), patch("nolthira.gateways.daemon.os.kill") as kill:
            result = self.manager.stop("telegram", timeout=0.1)

        self.assertEqual(result, {"telegram": "stopped"})
        kill.assert_called_once()
        self.assertFalse(self.manager._state_path("telegram").exists())

    def test_restart_stops_then_starts(self):
        with patch.object(self.manager, "stop", return_value={"telegram": "stopped"}) as stop, patch.object(
            self.manager, "start", return_value={"telegram": "started"}
        ) as start:
            result = self.manager.restart("telegram")
        stop.assert_called_once_with("telegram")
        start.assert_called_once_with("telegram")
        self.assertEqual(result, {"telegram": "started"})


class GatewaySupervisorTests(unittest.IsolatedAsyncioTestCase):
    async def test_supervisor_restarts_a_gateway_task_that_crashes(self):
        from nolthira.gateways.manager import GatewayManager
        from nolthira.tools.base import ToolRegistry

        class CrashOnceGateway:
            def __init__(self):
                self.running = False
                self.last_error = ""
                self.starts = 0
                self.release = __import__("asyncio").Event()

            def is_configured(self):
                return True

            async def start(self):
                self.starts += 1
                if self.starts == 1:
                    raise RuntimeError("simulated first-start crash")
                self.running = True
                try:
                    await self.release.wait()
                finally:
                    self.running = False

            async def stop(self):
                self.running = False
                self.release.set()

        manager = GatewayManager(
            llm_client=object(),
            memory=object(),
            skill_manager=object(),
            registry=ToolRegistry(),
        )
        fake_gateway = CrashOnceGateway()
        manager.gateways = {"telegram": fake_gateway}
        stop_event = __import__("asyncio").Event()

        worker = __import__("asyncio").create_task(
            manager.run_supervised("telegram", stop_event=stop_event)
        )
        try:
            for _ in range(40):
                if fake_gateway.starts >= 2 and fake_gateway.running:
                    break
                await __import__("asyncio").sleep(0.1)
            self.assertGreaterEqual(fake_gateway.starts, 2)
            self.assertTrue(fake_gateway.running)
        finally:
            stop_event.set()
            await __import__("asyncio").wait_for(worker, timeout=5.0)

if __name__ == "__main__":
    unittest.main()
