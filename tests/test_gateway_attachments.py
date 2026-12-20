import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nolthira.gateways import base as gbase
from nolthira.gateways.base import GatewayMessage, describe_attachments, safe_filename, save_attachment_bytes
from nolthira.gateways.telegram import TelegramGateway
from nolthira.gateways.whatsapp import WhatsAppGateway
from nolthira.memory import SQLiteMemory
from nolthira.skills import SkillManager
from nolthira.tools.base import ToolRegistry
from tests.test_gateway_isolation import CapturingLLM, TestGateway


class FakeResp:
    def __init__(self, status=200, js=None, content=b""):
        self.status_code = status
        self._js = js or {}
        self.content = content

    def json(self):
        return self._js


class FakeTelegramClient:
    def __init__(self):
        self.calls = []

    async def get(self, url, params=None, timeout=None):
        self.calls.append(url)
        if url.endswith("/getFile"):
            return FakeResp(js={"ok": True, "result": {"file_path": f"docs/{params['file_id']}.txt"}})
        return FakeResp(content=b"isi file")


def _gateway(cls, root):
    return cls(
        llm_client=CapturingLLM(),
        memory=SQLiteMemory(root / "memory.db"),
        skill_manager=SkillManager(root / ".skills", extra_dirs=[]),
        registry=ToolRegistry(),
        soul_path=root / "missing-SOUL.md",
    )


class AttachmentHelpersTests(unittest.TestCase):
    def test_safe_filename_strips_paths(self):
        self.assertEqual(safe_filename("../../etc/passwd"), "passwd")
        self.assertEqual(safe_filename("C:\\x\\laporan akhir.pdf"), "laporan akhir.pdf")
        self.assertEqual(safe_filename(""), "file")

    def test_save_and_describe(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(gbase.config, "ROOT_DIR", Path(tmp)):
            rec = save_attachment_bytes(b"halo", "../a.txt", "telegram", "1")
            self.assertTrue((Path(tmp) / rec["path"]).read_bytes() == b"halo")
            self.assertTrue(rec["path"].startswith("inbox/telegram/"))
            self.assertIn(rec["path"], describe_attachments([rec]))
            self.assertIsNone(save_attachment_bytes(b"", "a.txt", "telegram", "1"))
            with patch.object(gbase, "MAX_ATTACHMENT_BYTES", 2):
                self.assertIsNone(save_attachment_bytes(b"abc", "a.txt", "telegram", "1"))


class AttachmentFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_file_only_message_reaches_agent(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(gbase.config, "ROOT_DIR", Path(tmp)):
            gw = _gateway(TestGateway, Path(tmp))
            rec = save_attachment_bytes(b"x", "data.csv", "test", "c1")
            reply = await gw.process_message(GatewayMessage(
                platform="test", user_id="u", chat_id="c1", text="", attachments=[rec]))
            self.assertEqual(reply, "Gateway response.")
            sent = str(gw.llm.messages[-1])
            self.assertIn(rec["path"], sent)

    async def test_empty_message_without_files_is_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            gw = _gateway(TestGateway, Path(tmp))
            self.assertIsNone(await gw.process_message(GatewayMessage(
                platform="test", user_id="u", chat_id="c1", text="")))

    async def test_telegram_downloads_document_and_photo(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(gbase.config, "ROOT_DIR", Path(tmp)):
            gw = _gateway(TelegramGateway, Path(tmp))
            msg = {"document": {"file_id": "D1", "file_name": "laporan.txt", "mime_type": "text/plain"},
                   "photo": [{"file_id": "P_small"}, {"file_id": "P_big"}]}
            atts = await gw._collect_attachments(FakeTelegramClient(), msg, "42")
            self.assertEqual([a["name"] for a in atts], ["laporan.txt", "photo.jpg"])
            for a in atts:
                self.assertEqual((Path(tmp) / a["path"]).read_bytes(), b"isi file")


class WhatsAppMediaTests(unittest.TestCase):
    def test_meta_cloud_media_only_message_is_extracted(self):
        with tempfile.TemporaryDirectory() as tmp:
            gw = _gateway(WhatsAppGateway, Path(tmp))
            payload = {"entry": [{"changes": [{"value": {"messages": [
                {"from": "628123", "id": "m1", "type": "document",
                 "document": {"id": "MEDIA1", "filename": "a.pdf", "mime_type": "application/pdf", "caption": "cek"}}]}}]}]}
            msgs = gw.extract_incoming_messages(payload)
            self.assertEqual(len(msgs), 1)
            self.assertEqual(msgs[0].text, "cek")
            self.assertEqual(msgs[0].metadata["media"][0]["id"], "MEDIA1")

    def test_bridge_base64_attachment_is_extracted(self):
        with tempfile.TemporaryDirectory() as tmp:
            gw = _gateway(WhatsAppGateway, Path(tmp))
            msgs = gw.extract_incoming_messages({"chatId": "628@s.whatsapp.net", "sender": "628",
                                                 "attachments": [{"base64": "aGFsbw==", "filename": "h.txt"}]})
            self.assertEqual(len(msgs), 1)
            self.assertEqual(msgs[0].metadata["media"][0]["name"], "h.txt")


class WhatsAppResolveTests(unittest.IsolatedAsyncioTestCase):
    async def test_resolve_base64_media_saves_file(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(gbase.config, "ROOT_DIR", Path(tmp)):
            gw = _gateway(WhatsAppGateway, Path(tmp))
            msg = GatewayMessage(platform="whatsapp", user_id="1", chat_id="1", text="",
                                 metadata={"media": [{"kind": "bridge", "base64": "aGFsbw==", "name": "h.txt", "mime": "text/plain"}]})
            await gw._resolve_media(msg)
            self.assertEqual(len(msg.attachments), 1)
            self.assertEqual((Path(tmp) / msg.attachments[0]["path"]).read_bytes(), b"halo")


if __name__ == "__main__":
    unittest.main()
