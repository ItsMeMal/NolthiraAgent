import asyncio
import inspect
import json
import re
import time
import httpx
from typing import List, Dict, Any, Optional, Callable

_RETRYABLE_STATUS_CODES = {408, 429, 500, 502, 503, 504}
_DEFAULT_RETRY_DELAYS = (1.5, 3.0, 5.0)


def normalize_token_usage(raw: Any) -> Optional[Dict[str, int]]:
    """Normalize OpenAI-compatible token usage fields; None means not supplied."""
    if not isinstance(raw, dict):
        return None

    def read_int(*keys: str) -> int:
        for key in keys:
            value = raw.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
                return int(value)
        return 0

    prompt = read_int("prompt_tokens", "input_tokens", "promptTokens", "inputTokens")
    completion = read_int("completion_tokens", "output_tokens", "completionTokens", "outputTokens")
    total = read_int("total_tokens", "totalTokens") or prompt + completion
    if prompt == 0 and completion == 0 and total == 0:
        return None
    if prompt == 0 and total >= completion:
        prompt = total - completion
    if completion == 0 and total >= prompt:
        completion = total - prompt
    return {"input_tokens": prompt, "output_tokens": completion, "total_tokens": total}


def _estimate_text_tokens(value: Any) -> int:
    """Character-based estimate, displayed as estimated rather than provider-reported."""
    if isinstance(value, str):
        return (len(value) + 3) // 4
    if isinstance(value, dict):
        return sum(_estimate_text_tokens(item) for item in value.values())
    if isinstance(value, (list, tuple)):
        return sum(_estimate_text_tokens(item) for item in value)
    return 0


def estimate_context_tokens(messages: Any, tools: Any = None) -> int:
    """Conservative preflight estimate for the complete chat payload, including tool schemas."""
    payload = {"messages": messages or [], "tools": tools or []}
    try:
        serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)
    except (TypeError, ValueError):
        serialized = str(payload)
    message_count = len(messages) if isinstance(messages, (list, tuple)) else 0
    tool_count = len(tools) if isinstance(tools, (list, tuple)) else 0
    # Three characters per token is deliberately safer than the usage-display estimate,
    # especially for source code, JSON arguments, paths, and tool output.
    return max(1, (len(serialized) + 2) // 3 + (message_count * 4) + (tool_count * 8))


def _merge_stream_metadata(existing: Any, incoming: Any) -> Any:
    """Merge streamed provider metadata without altering opaque signature payloads."""
    if isinstance(existing, dict) and isinstance(incoming, dict):
        merged = dict(existing)
        for key, value in incoming.items():
            merged[key] = _merge_stream_metadata(merged.get(key), value)
        return merged
    return incoming


def _merge_streamed_tool_call(
    calls: Dict[int, Dict[str, Any]],
    index: int,
    chunk: Dict[str, Any],
) -> None:
    """Accumulate a streamed tool call while retaining provider-specific fields such as Gemini signatures."""
    function = chunk.get("function") if isinstance(chunk.get("function"), dict) else {}
    raw_arguments = function.get("arguments")
    if raw_arguments is None:
        arguments_chunk = ""
    elif isinstance(raw_arguments, str):
        arguments_chunk = raw_arguments
    else:
        arguments_chunk = json.dumps(raw_arguments, ensure_ascii=False)

    if index not in calls:
        call = {key: value for key, value in chunk.items() if key != "index"}
        call["id"] = str(chunk.get("id") or "")
        call["type"] = chunk.get("type") or "function"
        normalized_function = dict(function)
        normalized_function["name"] = str(function.get("name") or "")
        normalized_function["arguments"] = arguments_chunk
        call["function"] = normalized_function
        calls[index] = call
        return

    call = calls[index]
    incoming_id = str(chunk.get("id") or "")
    current_id = str(call.get("id") or "")
    if incoming_id:
        if not current_id:
            call["id"] = incoming_id
        elif incoming_id == current_id:
            pass
        elif incoming_id.startswith(current_id):
            call["id"] = incoming_id
        else:
            call["id"] = current_id + incoming_id

    current_function = call.setdefault("function", {})
    current_name = str(current_function.get("name") or "")
    incoming_name = str(function.get("name") or "")
    if incoming_name:
        if not current_name:
            current_function["name"] = incoming_name
        elif incoming_name == current_name:
            pass
        elif incoming_name.startswith(current_name):
            current_function["name"] = incoming_name
        else:
            current_function["name"] = current_name + incoming_name

    if arguments_chunk:
        current_function["arguments"] = str(current_function.get("arguments") or "") + arguments_chunk

    # Keep all non-standard function fields and all tool-call-level extensions. Gemini
    # delivers its required signature as extra_content.google.thought_signature.
    for key, value in function.items():
        if key not in {"name", "arguments"}:
            current_function[key] = _merge_stream_metadata(current_function.get(key), value)
    for key, value in chunk.items():
        if key not in {"index", "id", "type", "function"}:
            call[key] = _merge_stream_metadata(call.get(key), value)


class _RetryableAPIError(RuntimeError):
    def __init__(self, status_code: int, message: str):
        self.status_code = status_code
        super().__init__(f"API Error ({status_code}): {message}")


class _AuthenticationAPIError(RuntimeError):
    def __init__(self, status_code: int, message: str):
        self.status_code = status_code
        super().__init__(f"API Error ({status_code}): {message}")


def _is_retryable_status(code: int) -> bool:
    return code in _RETRYABLE_STATUS_CODES or 520 <= code <= 530


def normalize_tool_calls(tool_calls: Any) -> tuple[List[Dict[str, Any]], int]:
    """Keep only tool calls with an ID, function name, and valid JSON-object arguments.

    Returns (normalized_calls, rejected_count). Arguments are always serialized as
    canonical JSON strings so a malformed model response cannot poison later history.
    """
    if tool_calls is None:
        return [], 0
    if not isinstance(tool_calls, list):
        return [], 1

    normalized: List[Dict[str, Any]] = []
    rejected = 0

    def reject_json_constant(value: str):
        raise ValueError(f"Non-standard JSON constant: {value}")

    for raw_call in tool_calls:
        if not isinstance(raw_call, dict):
            rejected += 1
            continue

        call_id = raw_call.get("id")
        call_type = raw_call.get("type") or "function"
        function = raw_call.get("function")
        if (
            not isinstance(call_id, str) or not call_id.strip()
            or call_type != "function"
            or not isinstance(function, dict)
            or not isinstance(function.get("name"), str)
            or not function.get("name", "").strip()
        ):
            rejected += 1
            continue

        raw_arguments = function.get("arguments", "{}")
        try:
            if raw_arguments is None or (isinstance(raw_arguments, str) and not raw_arguments.strip()):
                arguments = {}
            elif isinstance(raw_arguments, dict):
                arguments = raw_arguments
            elif isinstance(raw_arguments, str):
                arguments = json.loads(raw_arguments, parse_constant=reject_json_constant)
            else:
                raise ValueError("Tool arguments must be a JSON string or object")

            if not isinstance(arguments, dict):
                raise ValueError("Tool arguments must decode to a JSON object")
            encoded_arguments = json.dumps(
                arguments,
                ensure_ascii=False,
                separators=(",", ":"),
                allow_nan=False,
            )
        except (TypeError, ValueError, json.JSONDecodeError):
            rejected += 1
            continue

        normalized_call = dict(raw_call)
        normalized_call["id"] = call_id
        normalized_call["type"] = "function"
        normalized_function = dict(function)
        normalized_function["arguments"] = encoded_arguments
        normalized_call["function"] = normalized_function
        normalized.append(normalized_call)

    return normalized, rejected


def sanitize_messages(messages: List[Dict[str, Any]], force_non_empty: bool = False) -> List[Dict[str, Any]]:
    """
    Normalize message content and remove malformed assistant tool calls before
    sending history to strict OpenAI-compatible providers.
    """
    sanitized: List[Dict[str, Any]] = []
    for raw in messages:
        if not isinstance(raw, dict):
            continue
        msg = dict(raw)
        role = msg.get("role", "user")
        content = msg.get("content")
        content_is_multimodal = isinstance(content, list)

        if content is None:
            content_value: Any = ""
        elif isinstance(content, (str, list)):
            content_value = content
        else:
            content_value = str(content)

        rejected_tool_calls = 0
        if role == "assistant" and "tool_calls" in msg:
            valid_calls, rejected_tool_calls = normalize_tool_calls(msg.get("tool_calls"))
            if valid_calls:
                msg["tool_calls"] = valid_calls
            else:
                msg.pop("tool_calls", None)

        if role == "assistant" and msg.get("tool_calls"):
            if isinstance(content_value, str) and not content_value.strip():
                content_value = "[calling tools]"
        elif role == "assistant" and rejected_tool_calls:
            if not isinstance(content_value, str) or not content_value.strip() or content_value.strip() == "[calling tools]":
                content_value = "[A malformed tool call from an earlier response was omitted from conversation history.]"
        elif role == "tool":
            if not isinstance(content_value, str) or not content_value.strip():
                content_value = "(empty tool output)"
        elif force_non_empty and not content_is_multimodal and not str(content_value).strip():
            content_value = " "

        msg["content"] = content_value
        sanitized.append(msg)
    return sanitized


class LLMClient:
    def __init__(
        self,
        api_key: str,
        api_base: str,
        model: str,
        temperature: float = 0.2,
        max_retries: int = 3,
        token_provider: Optional[Callable[[], Any]] = None,
        on_usage: Optional[Callable[[Dict[str, Any]], None]] = None,
        context_window: int = 0,
        fallback_model_provider: Optional[Callable[[], Any]] = None,
    ):
        self.api_key = api_key
        self.api_base = api_base.rstrip("/")
        self.model = model
        self.temperature = temperature
        self.max_retries = max_retries
        self.token_provider = token_provider
        self.on_usage = on_usage
        self.context_window = max(0, int(context_window or 0))
        self.fallback_model_provider = fallback_model_provider
        self._fallback_models_cache: List[str] = []
        self._fallback_models_cache_at = 0.0
        self._fallback_models_cache_key = ""
        self._fallback_cache_ttl = 300.0
        self._fallback_discovery_lock = asyncio.Lock()
        self.last_usage: Dict[str, Any] = {
            "input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "source": "unavailable"
        }
        self.session_usage: Dict[str, int] = {
            "input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "requests": 0, "estimated_requests": 0
        }

    async def chat_completion(
        self,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
        tool_choice: str = "auto",
        on_token: Optional[Callable[[str], None]] = None,
        on_retry: Optional[Callable[[int, int, str], None]] = None,
    ) -> Dict[str, Any]:
        """Try the primary model, then discover same-provider alternatives automatically."""
        primary_model = self.model
        primary_emitted = [False]

        def _track_primary(token: str) -> None:
            if token and token.strip():
                primary_emitted[0] = True
            if on_token:
                on_token(token)

        try:
            return await self._chat_completion_with_retries(
                messages, tools, tool_choice,
                _track_primary if on_token else None,
                on_retry,
                model_id=primary_model,
            )
        except asyncio.CancelledError:
            raise
        except Exception as primary_error:
            # Do not append another model's response after any part of the primary
            # answer has already been streamed to the terminal.
            if primary_emitted[0] or not self._should_try_model_failover(primary_error):
                raise

            fallback_models = await self._discover_fallback_models(primary_model)
            if not fallback_models:
                raise RuntimeError(
                    f"Primary model '{primary_model}' exhausted its retries, but no compatible "
                    f"alternative models were discovered from the active provider. Last error: {primary_error}"
                ) from primary_error

            attempted = [primary_model]
            last_error: Exception = primary_error
            for index, fallback_model in enumerate(fallback_models, 1):
                if on_retry:
                    try:
                        on_retry(
                            index,
                            len(fallback_models),
                            f"Primary retries exhausted; automatic failover to {fallback_model}",
                        )
                    except Exception:
                        pass

                emitted_tokens = [False]

                def _track_fallback(token: str) -> None:
                    if token and token.strip():
                        emitted_tokens[0] = True
                    if on_token:
                        on_token(token)

                try:
                    return await self._chat_completion_with_retries(
                        messages,
                        tools,
                        tool_choice,
                        _track_fallback if on_token else None,
                        on_retry,
                        model_id=fallback_model,
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    attempted.append(fallback_model)
                    last_error = exc
                    if emitted_tokens[0] or not self._should_try_model_failover(exc):
                        raise

            raise RuntimeError(
                f"Automatic model failover exhausted: {' -> '.join(attempted)}. "
                f"Last error: {last_error}"
            ) from last_error

    @staticmethod
    def _should_try_model_failover(error: Exception) -> bool:
        """Do not waste other models when the provider credential itself is rejected."""
        message = str(error).lower()
        if re.search(r"api error \((401|403)\)", message):
            return False
        if any(term in message for term in (
            "invalid api key", "authentication could not be renewed",
            "access token", "provider authentication",
        )):
            return False
        if isinstance(error, (
            httpx.TimeoutException, httpx.ConnectError,
            httpx.RemoteProtocolError, httpx.TransportError,
        )):
            return True
        if "network error after retries" in message:
            return True
        status_match = re.search(r"api error \((\d{3})\)", message)
        if status_match:
            status = int(status_match.group(1))
            if status in (404, 408, 409, 422, 429) or status >= 500:
                return True
            if status == 400 and any(term in message for term in (
                "model not found", "unknown model", "model unavailable",
                "unsupported model", "model does not exist", "no such model",
            )):
                return True
        return False

    async def _discover_fallback_models(self, primary_model: str) -> List[str]:
        """Read the active provider's live model catalog only after primary retries fail."""
        cache_key = f"{self.api_base}|{primary_model}"
        now = time.monotonic()
        async with self._fallback_discovery_lock:
            if (
                self._fallback_models_cache_key == cache_key
                and now - self._fallback_models_cache_at < self._fallback_cache_ttl
            ):
                cached = list(self._fallback_models_cache)
            else:
                cached: List[str] = []
                if self.fallback_model_provider is not None:
                    try:
                        discovered = await asyncio.wait_for(
                            self.fallback_model_provider(),
                            timeout=10.0,
                        )
                        candidates = discovered if isinstance(discovered, (list, tuple)) else []
                        non_chat = re.compile(
                            r"(?:embedding|rerank|whisper|transcri(?:be|ption)|"
                            r"\btts\b|text-to-speech|moderation|image-generation|image-gen)",
                            re.IGNORECASE,
                        )
                        seen = {primary_model}
                        for candidate in candidates:
                            model_id = getattr(candidate, "id", candidate)
                            model_id = str(model_id or "").strip()
                            if not model_id or model_id in seen or non_chat.search(model_id):
                                continue
                            seen.add(model_id)
                            cached.append(model_id)
                            if len(cached) >= 5:
                                break
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        cached = []
                self._fallback_models_cache = list(cached)
                self._fallback_models_cache_at = time.monotonic() if cached else 0.0
                self._fallback_models_cache_key = cache_key
        return [model for model in cached if model != primary_model]

    async def _chat_completion_with_retries(
        self,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
        tool_choice: str = "auto",
        on_token: Optional[Callable[[str], None]] = None,
        on_retry: Optional[Callable[[int, int, str], None]] = None,
        model_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Send one selected model's chat completion with retries and refreshable credentials."""
        if self.token_provider is not None:
            refreshed_key = await self.token_provider()
            if not isinstance(refreshed_key, str) or not refreshed_key.strip():
                raise RuntimeError("Provider authentication returned an empty access token.")
            self.api_key = refreshed_key
        request_model = str(model_id or self.model)
        request_context_window = self.context_window if request_model == self.model else 0
        url = f"{self.api_base}/chat/completions"
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}",
        }
        if "openrouter.ai" in self.api_base:
            headers["HTTP-Referer"] = "https://github.com/ItsMeMal/NolthiraAgent"
            headers["X-Title"] = "Nolthira Agent CLI"

        clean_messages = sanitize_messages(messages)

        async def _finalize(response_msg: Dict[str, Any]) -> Dict[str, Any]:
            usage = normalize_token_usage(response_msg.pop("_nolthira_usage", None))
            source = "api_reported" if usage else "estimated"
            if usage is None:
                input_tokens = _estimate_text_tokens(clean_messages)
                output_tokens = _estimate_text_tokens({
                    "content": response_msg.get("content", ""),
                    "tool_calls": response_msg.get("tool_calls", []),
                })
                usage = {
                    "input_tokens": input_tokens,
                    "output_tokens": output_tokens,
                    "total_tokens": input_tokens + output_tokens,
                }
            for key in ("input_tokens", "output_tokens", "total_tokens"):
                self.session_usage[key] += int(usage.get(key, 0))
            self.session_usage["requests"] += 1
            if source == "estimated":
                self.session_usage["estimated_requests"] += 1
            self.last_usage = {
                **usage,
                "source": source,
                "model": request_model,
                "context_window": request_context_window,
                "session": dict(self.session_usage),
            }
            if self.on_usage:
                try:
                    self.on_usage(dict(self.last_usage))
                except Exception:
                    pass
            return response_msg

        last_err: Optional[Exception] = None
        total_attempts = max(1, self.max_retries + 1)
        auth_refresh_attempted = False

        for attempt in range(total_attempts):
            try:
                if on_token:
                    emitted = [False]

                    def _tracked_token(tok: str):
                        if tok and tok.strip():
                            emitted[0] = True
                        on_token(tok)

                    try:
                        streamed = await self._stream_completion(
                            url, headers, clean_messages, tools, tool_choice, _tracked_token, model_id=request_model
                        )
                        return await _finalize(streamed)
                    except _AuthenticationAPIError:
                        raise
                    except _RetryableAPIError as stream_retry_err:
                        if emitted[0]:
                            raise stream_retry_err
                        # On final attempt, give non-streaming one shot before failing
                        if attempt >= total_attempts - 1:
                            standard = await self._standard_completion(url, headers, clean_messages, tools, tool_choice, model_id=request_model)
                            return await _finalize(standard)
                        raise stream_retry_err
                    except (httpx.TimeoutException, httpx.ConnectError, httpx.RemoteProtocolError, httpx.TransportError):
                        if emitted[0]:
                            raise
                        raise
                    except Exception as stream_err:
                        if emitted[0]:
                            raise stream_err
                        # Stream unsupported or returned 400 -> fallback immediately to non-streaming
                        standard = await self._standard_completion(url, headers, clean_messages, tools, tool_choice, model_id=request_model)
                        return await _finalize(standard)

                standard = await self._standard_completion(url, headers, clean_messages, tools, tool_choice, model_id=request_model)
                return await _finalize(standard)

            except _AuthenticationAPIError as e:
                last_err = e
                if self.token_provider is None or auth_refresh_attempted:
                    raise RuntimeError(str(e))
                auth_refresh_attempted = True
                try:
                    parameters = inspect.signature(self.token_provider).parameters
                    supports_forced_refresh = (
                        "force_refresh" in parameters
                        or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in parameters.values())
                    )
                except (TypeError, ValueError):
                    supports_forced_refresh = False
                if not supports_forced_refresh:
                    raise RuntimeError(
                        "Provider rejected the access token (HTTP 401), but this provider does not "
                        "support forced OAuth refresh. Reconnect the provider."
                    ) from e
                try:
                    refreshed_key = await self.token_provider(
                        force_refresh=True,
                        rejected_token=self.api_key,
                    )
                except Exception as refresh_error:
                    raise RuntimeError(
                        f"Provider authentication could not be renewed after HTTP 401: {refresh_error}"
                    ) from refresh_error
                if not isinstance(refreshed_key, str) or not refreshed_key.strip():
                    raise RuntimeError("Provider authentication refresh returned an empty access token.") from e
                self.api_key = refreshed_key
                headers["Authorization"] = f"Bearer {refreshed_key}"
                continue

            except _RetryableAPIError as e:
                last_err = e
                if attempt >= total_attempts - 1:
                    raise RuntimeError(str(e))
                delay = _DEFAULT_RETRY_DELAYS[min(attempt, len(_DEFAULT_RETRY_DELAYS) - 1)]
                if on_retry:
                    try:
                        on_retry(attempt + 1, self.max_retries, f"HTTP {e.status_code}")
                    except Exception:
                        pass
                await asyncio.sleep(delay)

            except (httpx.TimeoutException, httpx.ConnectError, httpx.RemoteProtocolError, httpx.TransportError) as e:
                last_err = e
                if attempt >= total_attempts - 1:
                    raise RuntimeError(f"Network error after retries: {type(e).__name__}: {e}")
                delay = _DEFAULT_RETRY_DELAYS[min(attempt, len(_DEFAULT_RETRY_DELAYS) - 1)]
                if on_retry:
                    try:
                        on_retry(attempt + 1, self.max_retries, type(e).__name__)
                    except Exception:
                        pass
                await asyncio.sleep(delay)

            except RuntimeError as e:
                err_low = str(e).lower()
                if "content is required" in err_low and attempt == 0:
                    # Force non-empty whitespace on every message and retry once immediately
                    clean_messages = sanitize_messages(messages, force_non_empty=True)
                    if on_retry:
                        try:
                            on_retry(1, 1, "Sanitizing empty content")
                        except Exception:
                            pass
                    continue
                raise

        if last_err:
            raise last_err
        raise RuntimeError("Unknown LLM completion failure")

    async def _standard_completion(
        self,
        url: str,
        headers: Dict[str, str],
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]],
        tool_choice: str,
        model_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "model": str(model_id or self.model),
            "messages": messages,
            "temperature": self.temperature,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = tool_choice

        async with httpx.AsyncClient(timeout=90.0) as client:
            response = await client.post(url, headers=headers, json=payload)
            if response.status_code != 200:
                error_body = response.text
                try:
                    error_json = response.json()
                    err_obj = error_json.get("error", {})
                    err_msg = err_obj.get("message", error_body) if isinstance(err_obj, dict) else str(err_obj)
                except Exception:
                    err_msg = error_body
                if response.status_code == 401:
                    raise _AuthenticationAPIError(response.status_code, err_msg)
                if _is_retryable_status(response.status_code):
                    raise _RetryableAPIError(response.status_code, err_msg)
                raise RuntimeError(f"API Error ({response.status_code}): {err_msg}")

            data = response.json()
            if isinstance(data, dict) and data.get("error") and not data.get("choices"):
                err_obj = data["error"]
                err_msg = err_obj.get("message", str(err_obj)) if isinstance(err_obj, dict) else str(err_obj)
                err_code = int(err_obj.get("code", 502)) if isinstance(err_obj, dict) and str(err_obj.get("code", "")).isdigit() else 502
                if err_code == 401:
                    raise _AuthenticationAPIError(err_code, err_msg)
                if _is_retryable_status(err_code):
                    raise _RetryableAPIError(err_code, err_msg)
                raise RuntimeError(f"API Error ({err_code}): {err_msg}")

            choice = data["choices"][0]
            msg = dict(choice["message"])
            if msg.get("content") is None:
                msg["content"] = ""
            if isinstance(data.get("usage"), dict):
                msg["_nolthira_usage"] = data["usage"]
            return msg

    async def _stream_completion(
        self,
        url: str,
        headers: Dict[str, str],
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]],
        tool_choice: str,
        on_token: Callable[[str], None],
        model_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "model": str(model_id or self.model),
            "messages": messages,
            "temperature": self.temperature,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = tool_choice
        # Mallss Nexus Route emits final usage in choices[0].usage; standard
        # OpenAI providers may emit the usage-only top-level SSE chunk.
        stream_usage: Optional[Dict[str, Any]] = None
        accumulated_content = ""
        tool_calls_dict: Dict[int, Dict[str, Any]] = {}

        async with httpx.AsyncClient(timeout=90.0) as client:
            async with client.stream("POST", url, headers=headers, json=payload) as resp:
                if resp.status_code != 200:
                    err_raw = await resp.aread()
                    err_text = err_raw.decode("utf-8", errors="replace")
                    try:
                        err_json = json.loads(err_text)
                        err_obj = err_json.get("error", {})
                        err_msg = err_obj.get("message", err_text) if isinstance(err_obj, dict) else str(err_obj)
                    except Exception:
                        err_msg = err_text
                    if resp.status_code == 401:
                        raise _AuthenticationAPIError(resp.status_code, err_msg)
                    if _is_retryable_status(resp.status_code):
                        raise _RetryableAPIError(resp.status_code, err_msg)
                    raise RuntimeError(f"API Error ({resp.status_code}): {err_msg}")

                async for line in resp.aiter_lines():
                    if not line:
                        continue
                    if line.startswith("data:"):
                        data_str = line[5:].strip()
                        if data_str == "[DONE]":
                            break
                        try:
                            chunk = json.loads(data_str)
                            if isinstance(chunk, dict) and chunk.get("error") and not chunk.get("choices"):
                                err_obj = chunk["error"]
                                err_msg = err_obj.get("message", str(err_obj)) if isinstance(err_obj, dict) else str(err_obj)
                                raise _RetryableAPIError(502, err_msg)

                            if isinstance(chunk.get("usage"), dict):
                                stream_usage = chunk["usage"]
                            choices = chunk.get("choices", [])
                            if choices and isinstance(choices[0].get("usage"), dict):
                                stream_usage = choices[0]["usage"]
                            if not choices:
                                continue
                            delta = choices[0].get("delta") or choices[0].get("message") or {}

                            text_chunk = delta.get("content")
                            if text_chunk:
                                accumulated_content += text_chunk
                                on_token(text_chunk)

                            tc_chunks = delta.get("tool_calls") or []
                            for tc in tc_chunks:
                                if not isinstance(tc, dict):
                                    continue
                                raw_idx = tc.get("index")
                                tc_id_chunk = tc.get("id") or ""
                                if raw_idx is not None:
                                    idx = raw_idx
                                elif not tool_calls_dict:
                                    idx = 0
                                elif tc_id_chunk and tc_id_chunk != tool_calls_dict.get(max(tool_calls_dict), {}).get("id"):
                                    idx = max(tool_calls_dict) + 1
                                else:
                                    idx = max(tool_calls_dict)

                                _merge_streamed_tool_call(tool_calls_dict, idx, tc)
                        except _RetryableAPIError:
                            raise
                        except Exception:
                            continue

        final_msg: Dict[str, Any] = {
            "role": "assistant",
            "content": accumulated_content if accumulated_content else ("[calling tools]" if tool_calls_dict else ""),
        }
        if tool_calls_dict:
            final_msg["tool_calls"] = [tool_calls_dict[i] for i in sorted(tool_calls_dict.keys())]
        if stream_usage:
            final_msg["_nolthira_usage"] = stream_usage

        return final_msg
