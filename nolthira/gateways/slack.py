"""
nolthira/gateways/slack.py
Slack Web API Gateway adapter (zero external SDK required).
Polls configured channel IDs via conversations.history and posts replies via chat.postMessage.
"""

import asyncio
import datetime
import os
from typing import Any, Dict, List, Optional

import httpx

from .base import BaseGateway, GatewayMessage, MAX_ATTACHMENT_BYTES, chunk_text, parse_allow_list, save_attachment_bytes


def parse_slack_api_response(data: Any, status_code: int, operation: str) -> Optional[str]:
    """Return an actionable error for Slack's HTTP-200 {ok:false} API responses."""
    if status_code != 200:
        return f"{operation} returned HTTP {status_code}"
    if not isinstance(data, dict):
        return f"{operation} returned a malformed JSON response"
    if data.get("ok") is not True:
        return f"{operation} failed: {data.get('error') or 'Slack API returned ok=false'}"
    return None


class SlackGateway(BaseGateway):
    platform_name = "slack"

    @property
    def token(self) -> str:
        return os.getenv("SLACK_BOT_TOKEN", "").strip()

    @property
    def channels(self) -> List[str]:
        return [c.strip() for c in os.getenv("SLACK_CHANNEL_IDS", "").split(",") if c.strip()]

    def is_configured(self) -> bool:
        t = self.token
        return bool(t and t.startswith("xoxb-"))

    def get_allowed_users(self) -> List[str]:
        return parse_allow_list(os.getenv("SLACK_ALLOWED_USERS", ""))

    async def send_text(self, chat_id: str, text: str) -> bool:
        if not self.is_configured() or not text:
            return False
        ok = True
        headers = {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"}
        async with httpx.AsyncClient(timeout=15.0) as client:
            for chunk in chunk_text(text, max_length=3500):
                try:
                    resp = await client.post(
                        "https://slack.com/api/chat.postMessage",
                        headers=headers,
                        json={"channel": chat_id, "text": chunk},
                    )
                    try:
                        data = resp.json()
                    except ValueError:
                        data = None
                    error = parse_slack_api_response(data, resp.status_code, "chat.postMessage")
                    if error:
                        self.last_error = error
                        ok = False
                    else:
                        self.last_error = ""
                except Exception as exc:
                    self.last_error = str(exc)
                    ok = False
        return ok

    async def start(self):
        await self.run_forever()

    async def stop(self):
        self.running = False

    async def run_forever(self):
        if not self.is_configured():
            self.last_error = "SLACK_BOT_TOKEN missing or invalid (expected xoxb-...)."
            return

        self.running = True
        self.mode = "Web API Polling"
        self.started_at = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        headers = {"Authorization": f"Bearer {self.token}"}
        seen_ts: Dict[str, str] = {}
        bot_user_id = ""

        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                auth_r = await client.get("https://slack.com/api/auth.test", headers=headers)
                try:
                    auth_data = auth_r.json()
                except ValueError:
                    auth_data = None
                auth_error = parse_slack_api_response(auth_data, auth_r.status_code, "auth.test")
                if auth_error or not auth_data.get("user_id"):
                    self.last_error = auth_error or "auth.test did not return a bot user ID"
                    self.running = False
                    self.log("ERROR", self.last_error)
                    return
                bot_user_id = str(auth_data["user_id"])
                self.identity = f"@{auth_data.get('user', 'nolthira')}"

                while self.running:
                    target_channels = self.channels
                    if not target_channels:
                        # Auto-discover channels bot is member of
                        try:
                            ch_r = await client.get(
                                "https://slack.com/api/conversations.list",
                                headers=headers,
                                params={"types": "public_channel,private_channel,im", "limit": 20},
                            )
                            try:
                                ch_data = ch_r.json()
                            except ValueError:
                                ch_data = None
                            ch_error = parse_slack_api_response(ch_data, ch_r.status_code, "conversations.list")
                            if ch_error:
                                self.last_error = ch_error
                                self.log("ERROR", ch_error)
                                await asyncio.sleep(8.0)
                                continue
                            target_channels = [
                                c["id"] for c in ch_data.get("channels", [])
                                if c.get("id") and (c.get("is_member") or c.get("is_im"))
                            ]
                        except asyncio.CancelledError:
                            raise
                        except Exception as exc:
                            self.last_error = f"conversations.list failed: {exc}"
                            self.log("ERROR", self.last_error)
                            await asyncio.sleep(8.0)
                            continue

                    for ch_id in target_channels:
                        try:
                            params: Dict[str, Any] = {"channel": ch_id, "limit": 5}
                            if ch_id in seen_ts:
                                params["oldest"] = seen_ts[ch_id]
                            r = await client.get("https://slack.com/api/conversations.history", headers=headers, params=params)
                            try:
                                data = r.json()
                            except ValueError:
                                data = None
                            history_error = parse_slack_api_response(data, r.status_code, "conversations.history")
                            if history_error:
                                self.last_error = history_error
                                self.log("ERROR", f"{history_error} (channel={ch_id})")
                                continue
                            self.last_error = ""
                            msgs = list(reversed(data.get("messages", [])))
                            for m in msgs:
                                ts = str(m.get("ts", ""))
                                if not ts or ts == seen_ts.get(ch_id):
                                    continue
                                seen_ts[ch_id] = ts
                                uid = str(m.get("user", ""))
                                if not uid or uid == bot_user_id or m.get("bot_id"):
                                    continue
                                txt = (m.get("text") or "").strip()
                                attachments = []
                                for f in m.get("files") or []:
                                    furl = f.get("url_private_download") or f.get("url_private")
                                    if not furl or int(f.get("size") or 0) > MAX_ATTACHMENT_BYTES:
                                        continue
                                    try:
                                        fr = await client.get(furl, headers=headers, follow_redirects=True, timeout=60.0)
                                        if fr.status_code == 200 and not fr.headers.get("content-type", "").startswith("text/html"):
                                            rec = save_attachment_bytes(fr.content, f.get("name") or "file", "slack", ch_id, f.get("mimetype", ""))
                                            if rec:
                                                attachments.append(rec)
                                        else:
                                            self.log("WARN", "Slack file download refused — the bot needs the files:read scope")
                                    except Exception as exc:
                                        self.log("WARN", f"Slack file download failed: {exc}")
                                if not txt and not attachments:
                                    continue
                                gmsg = GatewayMessage(
                                    platform="slack",
                                    user_id=uid,
                                    chat_id=ch_id,
                                    text=txt,
                                    message_id=ts,
                                    attachments=attachments,
                                )
                                reply = await self.process_message(gmsg)
                                if reply:
                                    await self.send_text(ch_id, reply)
                        except asyncio.CancelledError:
                            raise
                        except Exception as exc:
                            self.last_error = f"Polling channel {ch_id} failed: {exc}"
                            self.log("ERROR", self.last_error)

                    await asyncio.sleep(3.5)
        except asyncio.CancelledError:
            raise
        finally:
            self.running = False
