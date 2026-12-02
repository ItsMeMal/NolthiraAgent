"""Mallss Nexus Route OAuth 2.0 Authorization Code + PKCE client."""
from __future__ import annotations

import asyncio
import base64
import errno
import hashlib
import json
import os
import secrets
import shutil
import subprocess
import tempfile
import time
import urllib.parse
import webbrowser
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Dict, Optional

import httpx

from ..config import NOLTHIRA_HOME

DEFAULT_BASE_URL = "https://ai-router.mallss-nexus.sbs"
CLIENT_ID = "nexusagent"
SCOPE = "models:read inference"


def _b64url(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _error_message(payload: Any) -> str:
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            return str(error.get("message") or error.get("code") or "OAuth request failed")
        if isinstance(error, str):
            return error
        return str(payload.get("message") or "OAuth request failed")
    return "OAuth request failed"


class OAuthHTTPError(RuntimeError):
    """HTTP error returned by the OAuth token endpoint."""

    def __init__(self, status_code: int, message: str, error_code: str = ""):
        self.status_code = int(status_code)
        self.error_code = str(error_code or "")
        super().__init__(f"{message} (HTTP {self.status_code})")


class OAuthSessionExpired(RuntimeError):
    """The authorization server no longer accepts this refresh-token family."""


IS_TERMUX = bool(os.environ.get("TERMUX_VERSION")) or "/com.termux/" in os.environ.get("PREFIX", "")


def _print_authorization_instructions(url: str, callback_port: int) -> None:
    """Always show a usable manual OAuth URL and remote-browser callback guidance."""
    print()
    print("Mallss Nexus Route account login")
    print("Open this fresh, one-time URL in a browser:")
    print(url)
    print("Keep Nolthira running until the browser returns to its local callback.")
    print("For a remote Linux/VPS over SSH, run this on your local computer first:")
    print(f"  ssh -L {callback_port}:127.0.0.1:{callback_port} <user>@<server>")
    print("Then open the URL above in your local browser. Keep the SSH tunnel and Nolthira running.")
    print("If this URL expires, run /auth reconnect to generate a new one.")
    print()


def _open_authorization_url(url: str) -> bool:
    """Open the OAuth page only when a browser-launch mechanism is available."""
    if IS_TERMUX:
        opener = shutil.which("termux-open-url")
        if opener:
            try:
                result = subprocess.run(
                    [opener, url],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=10,
                    check=False,
                )
                return result.returncode == 0
            except (OSError, subprocess.SubprocessError):
                return False
        return False
    # webbrowser.open() can return True in headless Linux after spawning xdg-open,
    # even though the user has no accessible browser window.
    if os.name != "nt" and not (
        os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
    ):
        return False
    try:
        return bool(webbrowser.open(url, 2))
    except Exception:
        return False


class NexusRouteOAuth:
    """Browser login client for the first-party Mallss Nexus Route gateway."""

    def __init__(self, store_path: Optional[Path] = None, base_url: str = DEFAULT_BASE_URL):
        self.base_url = base_url.rstrip("/")
        self.store_path = store_path or (NOLTHIRA_HOME / "oauth" / "mallss_nexus_route.json")
        self.lock_path = self.store_path.with_name(self.store_path.name + ".lock")
        self._refresh_lock = asyncio.Lock()

    @asynccontextmanager
    async def _store_lock(self, timeout: float = 45.0) -> AsyncIterator[None]:
        """Acquire an OS-level lock shared by every Nolthira gateway process."""
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        handle = self.lock_path.open("a+b")
        acquired = False
        deadline = time.monotonic() + timeout
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0, os.SEEK_END)
                if handle.tell() == 0:
                    handle.write(b"\\0")
                    handle.flush()
                while not acquired:
                    try:
                        handle.seek(0)
                        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                        acquired = True
                    except OSError as exc:
                        if time.monotonic() >= deadline:
                            raise TimeoutError("Timed out waiting for the Mallss OAuth token lock.") from exc
                        await asyncio.sleep(0.05)
            else:
                import fcntl

                while not acquired:
                    try:
                        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                        acquired = True
                    except OSError as exc:
                        if exc.errno not in (errno.EACCES, errno.EAGAIN):
                            raise
                        if time.monotonic() >= deadline:
                            raise TimeoutError("Timed out waiting for the Mallss OAuth token lock.") from exc
                        await asyncio.sleep(0.05)
            yield
        finally:
            if acquired:
                try:
                    if os.name == "nt":
                        import msvcrt
                        handle.seek(0)
                        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
            handle.close()
        
    def _load(self) -> Dict[str, Any]:
        try:
            value = json.loads(self.store_path.read_text(encoding="utf-8"))
            if isinstance(value, dict) and value.get("refresh_token"):
                return value
        except (OSError, ValueError, TypeError):
            pass
        return {}

    def has_session(self) -> bool:
        saved = self._load()
        return bool(saved.get("refresh_token") and not saved.get("needs_reauth"))

    def needs_reauth(self) -> bool:
        return bool(self._load().get("needs_reauth"))

    def _save(self, value: Dict[str, Any]) -> None:
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(prefix=".mallss-oauth-", suffix=".tmp", dir=str(self.store_path.parent))
        temp_path = Path(temp_name)
        try:
            if os.name != "nt":
                os.chmod(temp_path, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(value, handle)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, self.store_path)
            if os.name != "nt":
                os.chmod(self.store_path, 0o600)
        except Exception:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    async def _post_form(self, path: str, data: Dict[str, str]) -> Dict[str, Any]:
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=False) as client:
            response = await client.post(self.base_url + path, data=data, headers={"Accept": "application/json"})
        try:
            payload = response.json()
        except ValueError:
            payload = {}
        if response.status_code < 200 or response.status_code >= 300:
            error_obj = payload.get("error") if isinstance(payload, dict) else None
            error_code = ""
            if isinstance(error_obj, dict):
                error_code = str(error_obj.get("code") or error_obj.get("error") or "")
            elif isinstance(error_obj, str):
                error_code = error_obj
            raise OAuthHTTPError(response.status_code, _error_message(payload), error_code)
        if not isinstance(payload, dict):
            raise RuntimeError("OAuth server returned an invalid token response.")
        return payload

    async def login(self, timeout: int = 240) -> Dict[str, Any]:
        """Open the first-party authorization page and complete a loopback PKCE exchange."""
        state = _b64url(secrets.token_bytes(32))
        verifier = _b64url(secrets.token_bytes(48))
        challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
        callback_result: asyncio.Future[Dict[str, str]] = asyncio.get_running_loop().create_future()

        async def handle_callback(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            try:
                request_line = (await asyncio.wait_for(reader.readline(), timeout=10)).decode("latin-1").strip()
                parts = request_line.split()
                target = parts[1] if len(parts) >= 2 else "/"
                while True:
                    header = await asyncio.wait_for(reader.readline(), timeout=5)
                    if header in (b"\r\n", b"\n", b""):
                        break
                parsed = urllib.parse.urlsplit(target)
                query = urllib.parse.parse_qs(parsed.query)
                result = {
                    "path": parsed.path,
                    "state": (query.get("state") or [""])[0],
                    "code": (query.get("code") or [""])[0],
                    "error": (query.get("error") or [""])[0],
                }
                if parsed.path != "/oauth/callback":
                    body, status = b"Invalid OAuth callback. Close this tab.", "404 Not Found"
                elif result["state"] != state:
                    body, status = b"OAuth state validation failed. Return to Nolthira Agent.", "400 Bad Request"
                    if not callback_result.done():
                        callback_result.set_exception(RuntimeError("OAuth state validation failed."))
                elif result["error"]:
                    body, status = b"Authorization was not completed. Return to Nolthira Agent.", "400 Bad Request"
                    if not callback_result.done():
                        callback_result.set_exception(RuntimeError("Authorization was denied or cancelled: " + result["error"]))
                elif result["code"]:
                    body, status = b"Account connected. You can close this browser tab.", "200 OK"
                    if not callback_result.done():
                        callback_result.set_result(result)
                else:
                    body, status = b"OAuth callback did not include an authorization code.", "400 Bad Request"
                    if not callback_result.done():
                        callback_result.set_exception(RuntimeError("OAuth callback did not include an authorization code."))
                writer.write(
                    f"HTTP/1.1 {status}\r\nContent-Type: text/plain; charset=utf-8\r\n"
                    f"Content-Length: {len(body)}\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n".encode("ascii") + body
                )
                await writer.drain()
            except Exception as exc:
                if not callback_result.done():
                    callback_result.set_exception(exc)
            finally:
                writer.close()
                try:
                    await writer.wait_closed()
                except Exception:
                    pass

        server = await asyncio.start_server(handle_callback, host="127.0.0.1", port=0)
        port = int(server.sockets[0].getsockname()[1])
        redirect_uri = f"http://127.0.0.1:{port}/oauth/callback"
        query = urllib.parse.urlencode({
            "client_id": CLIENT_ID,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": SCOPE,
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        })
        authorize_url = self.base_url + "/auth/oauth/authorize?" + query
        try:
            # Always expose the current one-time URL. webbrowser.open() may report
            # success while opening an inaccessible/headless browser on Linux.
            _print_authorization_instructions(authorize_url, port)
            opened = await asyncio.to_thread(_open_authorization_url, authorize_url)
            if opened:
                print("A browser launch was requested. Use the URL printed above if that window is unavailable.")
            else:
                print("No browser was auto-detected. Copy the URL above into a browser on this machine.")
            try:
                callback = await asyncio.wait_for(
                    callback_result,
                    timeout=max(30, min(int(timeout), 600)),
                )
            except asyncio.TimeoutError as exc:
                raise RuntimeError(
                    "OAuth login timed out before the browser returned to Nolthira. "
                    "Run /auth reconnect to generate a fresh authorization link."
                ) from exc
        finally:
            server.close()
            await server.wait_closed()

        payload = await self._post_form("/auth/oauth/token", {
            "grant_type": "authorization_code",
            "client_id": CLIENT_ID,
            "code": callback["code"],
            "redirect_uri": redirect_uri,
            "code_verifier": verifier,
        })
        access_token = str(payload.get("access_token") or "")
        refresh_token = str(payload.get("refresh_token") or "")
        if not access_token or not refresh_token:
            raise RuntimeError("OAuth server did not return both access and refresh tokens.")
        now = time.time()
        saved = {
            "access_token": access_token,
            "refresh_token": refresh_token,
            "expires_at": now + int(payload.get("expires_in") or 3600),
            "refresh_expires_at": now + int(payload.get("refresh_expires_in") or 2592000),
            "user": payload.get("user") if isinstance(payload.get("user"), dict) else {},
        }
        async with self._refresh_lock:
            async with self._store_lock():
                self._save(saved)
        return saved

    async def get_access_token(
        self,
        force_refresh: bool = False,
        rejected_token: str = "",
    ) -> str:
        """Return a usable access token with serialized, cross-process refresh rotation."""
        async with self._refresh_lock:
            async with self._store_lock():
                saved = self._load()
                if not saved:
                    raise OAuthSessionExpired(
                        "No Mallss Nexus Route account session. Sign in again with /provider."
                    )
                if saved.get("needs_reauth"):
                    raise OAuthSessionExpired(
                        "Mallss Nexus Route session was rejected by the authorization server. "
                        "Sign in again with /provider."
                    )

                now = time.time()
                access_token = str(saved.get("access_token") or "")
                access_expiry = float(saved.get("expires_at") or 0)

                # Another worker may have refreshed while this request was waiting for the lock.
                if rejected_token and access_token and access_token != rejected_token and access_expiry > now + 15:
                    return access_token
                if not force_refresh and access_token and access_expiry > now + 90:
                    return access_token

                refresh_token = str(saved.get("refresh_token") or "")
                refresh_expiry = float(saved.get("refresh_expires_at") or 0)
                if not refresh_token or refresh_expiry <= now:
                    saved["needs_reauth"] = True
                    saved["auth_error"] = "refresh_token_expired"
                    saved["auth_error_at"] = now
                    self._save(saved)
                    raise OAuthSessionExpired(
                        "Mallss Nexus Route refresh token expired. Sign in again with /provider."
                    )

                try:
                    payload = await self._post_form("/auth/oauth/token", {
                        "grant_type": "refresh_token",
                        "client_id": CLIENT_ID,
                        "refresh_token": refresh_token,
                    })
                except OAuthHTTPError as exc:
                    # Re-read while still holding the process lock. A previous worker
                    # may have rotated the token before this process obtained the lock.
                    latest = self._load()
                    latest_refresh = str(latest.get("refresh_token") or "")
                    latest_access = str(latest.get("access_token") or "")
                    latest_expiry = float(latest.get("expires_at") or 0)
                    if (
                        latest_refresh
                        and latest_refresh != refresh_token
                        and latest_access
                        and latest_expiry > time.time() + 15
                        and not latest.get("needs_reauth")
                    ):
                        return latest_access

                    if exc.status_code == 401 or exc.error_code.lower() in (
                        "invalid_grant", "refresh_token_revoked", "refresh_token_expired"
                    ):
                        latest["needs_reauth"] = True
                        latest["auth_error"] = exc.error_code or "refresh_token_rejected"
                        latest["auth_error_at"] = time.time()
                        if latest:
                            self._save(latest)
                        raise OAuthSessionExpired(
                            "Mallss Nexus Route refresh token was expired or revoked by the server. "
                            "Sign in again with /provider, then restart the gateway."
                        ) from exc
                    raise

                next_access = str(payload.get("access_token") or "")
                next_refresh = str(payload.get("refresh_token") or "")
                if not next_access or not next_refresh:
                    raise RuntimeError("OAuth refresh did not return rotated access and refresh tokens.")
                now = time.time()
                saved.update({
                    "access_token": next_access,
                    "refresh_token": next_refresh,
                    "expires_at": now + int(payload.get("expires_in") or 3600),
                    "refresh_expires_at": now + int(payload.get("refresh_expires_in") or 2592000),
                    "user": payload.get("user") if isinstance(payload.get("user"), dict) else saved.get("user", {}),
                    "needs_reauth": False,
                })
                saved.pop("auth_error", None)
                saved.pop("auth_error_at", None)
                self._save(saved)
                return next_access

    async def logout(self) -> None:
        async with self._refresh_lock:
            async with self._store_lock():
                saved = self._load()
                refresh_token = str(saved.get("refresh_token") or "")
                try:
                    if refresh_token and not saved.get("needs_reauth"):
                        await self._post_form("/auth/oauth/revoke", {
                            "client_id": CLIENT_ID,
                            "token": refresh_token,
                            "token_type_hint": "refresh_token",
                        })
                finally:
                    self.store_path.unlink(missing_ok=True)
