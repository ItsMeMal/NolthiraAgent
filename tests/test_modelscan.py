import asyncio
import io
import re
import unittest

from rich.console import Console

from nolthira.providers.manager import ProviderManager, PROVIDERS
from nolthira.ui.modelscan import ModelScanView, ScanRow, fail_reason, scan_models


def _plain(text) -> str:
    return text.plain


class ModelScanTests(unittest.TestCase):
    def test_view_shows_each_state_and_summary(self):
        rows = [ScanRow("A"), ScanRow("B"), ScanRow("C"), ScanRow("D")]
        rows[0].state, rows[0].models, rows[0].active = "ok", 12, 9
        rows[1].state, rows[1].phase, rows[1].done, rows[1].total = "scan", "probe", 2, 8
        rows[2].state, rows[2].note = "fail", "401 key ditolak"
        view = ModelScanView(rows, 120)
        lines = _plain(view.build(1.0, 5)).split("\n")
        self.assertEqual(len({len(line) for line in lines}), 1)  # frame stays rectangular
        body = "\n".join(lines)
        for expected in ("12 model", "9 aktif", "probe 2/8", "401 key ditolak", "antre...", "2/4 selesai", "1 gagal"):
            self.assertIn(expected, body)
        view.finished = True
        self.assertIn("Beres!", _plain(view.build(2.0, 9)))

    def test_fail_reason_messages(self):
        self.assertEqual(fail_reason({"error": "HTTP 401"}, False), "401 key ditolak")
        self.assertIn("500 error", fail_reason({"error": "HTTP 500"}, True))
        self.assertIn("pakai daftar bawaan", fail_reason({"error": "ConnectError"}, True))
        self.assertEqual(fail_reason({}, False), "tidak ada daftar model")

    def test_scan_models_falls_back_to_plain_status_without_terminal(self):
        console = Console(file=io.StringIO(), force_terminal=False, width=120)
        provider = PROVIDERS["groq"]
        targets = [{"provider": provider}, {"provider": provider}]

        async def load(target, on_progress):
            on_progress("list")
            return target, [], {"active_count": 0, "live": True}

        results = asyncio.run(scan_models(console, targets, load))
        self.assertEqual(len(results), 2)
        self.assertTrue(all(not isinstance(r, Exception) for r in results))

    def test_progress_callback_reports_list_phase(self):
        events = []
        provider = PROVIDERS["custom"]  # empty base URL: no network access

        async def run():
            return await ProviderManager.get_models_with_health(
                provider, api_key="", api_base="", check_health=False, on_progress=lambda *a: events.append(a)
            )

        asyncio.run(run())
        self.assertEqual(events[0][0], "list")


if __name__ == "__main__":
    unittest.main()
