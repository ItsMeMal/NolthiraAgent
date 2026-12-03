import os
import re
import unittest
from unittest.mock import patch

from nolthira.gateways.telegram import (
    TELEGRAM_BOT_COMMANDS,
    TELEGRAM_COMMAND_SCOPES,
    TelegramGateway,
)


class _FakeTelegramResponse:
    status_code = 200
    text = ""

    def __init__(self, ok=True):
        self._ok = ok

    def json(self):
        return {"ok": self._ok, "result": True, **({} if self._ok else {"description": "scope rejected"})}


class _FakeTelegramClient:
    def __init__(self, fail_scope=None):
        self.calls = []
        self.fail_scope = fail_scope

    async def post(self, url, json=None, timeout=None):
        self.calls.append({"url": url, "json": json, "timeout": timeout})
        scope = (json or {}).get("scope", {}).get("type")
        return _FakeTelegramResponse(ok=scope != self.fail_scope)


class TelegramBotCommandMenuTests(unittest.IsolatedAsyncioTestCase):
    def _gateway(self):
        gateway = TelegramGateway.__new__(TelegramGateway)
        gateway.on_log = None
        gateway.last_error = ""
        gateway.command_menu_registered = False
        return gateway

    def test_command_catalog_obeys_telegram_limits(self):
        self.assertLessEqual(len(TELEGRAM_BOT_COMMANDS), 100)
        names = [item["command"] for item in TELEGRAM_BOT_COMMANDS]
        self.assertEqual(len(names), len(set(names)))
        for item in TELEGRAM_BOT_COMMANDS:
            self.assertRegex(item["command"], re.compile(r"^[a-z0-9_]{1,32}$"))
            self.assertGreaterEqual(len(item["description"]), 1)
            self.assertLessEqual(len(item["description"]), 256)

    async def test_registers_commands_in_default_private_group_and_admin_scopes(self):
        gateway = self._gateway()
        client = _FakeTelegramClient()
        with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "123456:test-token"}):
            registered = await gateway._register_bot_commands(client)

        self.assertTrue(registered)
        self.assertTrue(gateway.command_menu_registered)
        self.assertEqual(len(client.calls), len(TELEGRAM_COMMAND_SCOPES))
        for call, scope in zip(client.calls, TELEGRAM_COMMAND_SCOPES):
            self.assertTrue(call["url"].endswith("/setMyCommands"))
            self.assertEqual(call["json"]["scope"], scope)
            self.assertEqual(call["json"]["commands"], TELEGRAM_BOT_COMMANDS)
            self.assertEqual(call["timeout"], 10.0)

    async def test_registration_failure_does_not_raise_or_mark_menu_registered(self):
        gateway = self._gateway()
        client = _FakeTelegramClient(fail_scope="all_group_chats")
        with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "123456:test-token"}):
            registered = await gateway._register_bot_commands(client)

        self.assertFalse(registered)
        self.assertFalse(gateway.command_menu_registered)
        self.assertEqual(len(client.calls), len(TELEGRAM_COMMAND_SCOPES))


if __name__ == "__main__":
    unittest.main()
