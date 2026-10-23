"""A small MCP Streamable-HTTP client for Visa's hosted server, written for payments.

A general MCP SDK would work, and Visa says a standard client should. This one exists
because three behaviours have to be exactly right and visible in review:

* **Delivery is reported, never guessed.** Every request ends as ``not_sent`` (it
  provably did not leave), ``sent_unknown`` (it may have been processed: timeout, a
  dropped connection after sending) or ``answered``. A mutating call that ends
  ``sent_unknown`` is an unknown outcome to the ledger, not a failure.
* **Nothing that creates, changes or issues is retried.** ``call_tool`` makes exactly one
  attempt when ``mutating=True``. Read-only calls (tool listing, documented lookups) may
  be retried a bounded number of times. A 401 is never retried in place: Visa's contract
  is to mint a new token and start a new session, and that is a decision for the caller.
* **Every session is closed with an HTTP DELETE.** Visa keeps a copy of the token's
  credentials for the life of a session and does not clean up idle sessions. ``close``
  reports whether the server acknowledged the DELETE; an unacknowledged close is
  ``close_unconfirmed`` and is recorded as such, never as deleted.

The bearer token is sent on every request and appears nowhere else: not in a log line,
not in an exception, not in a returned object.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

import httpx

from .settings import VISA_SANDBOX_BASE_URL
from .token import MintedToken

NOT_SENT = "not_sent"
SENT_UNKNOWN = "sent_unknown"
ANSWERED = "answered"

PROTOCOL_VERSION = "2025-06-18"
SUPPORTED_VERSIONS = frozenset({"2025-06-18", "2025-03-26", "2024-11-05"})
CLIENT_INFO = {"name": "agentic-commerce-payments", "version": "1.0.0"}

#: Errors that prove the request never reached anything it could change.
_NOT_SENT_ERRORS = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.UnsupportedProtocol)
#: JSON-RPC errors raised before a method runs (parse, invalid request, unknown method,
#: invalid params). Anything else may have been raised from inside the tool.
_PRE_EXECUTION_RPC_ERRORS = frozenset({-32700, -32600, -32601, -32602})
_CORRELATION_HEADERS = ("x-correlation-id", "x-request-id", "correlation-id", "x-amzn-requestid")


class McpError(Exception):
    """The session is not usable. Never carries the token or a response body."""


@dataclass(frozen=True)
class SessionOwner:
    """Whose session this is. Every field is required; none comes from a model."""

    tenant_id: str
    org_id: str
    app: str
    conversation_id: str

    def key(self) -> tuple[str, str, str, str]:
        return (self.tenant_id, self.org_id, self.app, self.conversation_id)


@dataclass
class McpAnswer:
    delivery: str
    http_status: int | None = None
    result: dict[str, Any] | None = field(default=None, repr=False)
    rpc_error: dict[str, Any] | None = None
    correlation_id: str = ""
    elapsed_ms: int = 0
    transport_error: str = ""

    @property
    def auth_rejected(self) -> bool:
        return self.delivery == ANSWERED and self.http_status == 401

    @property
    def tool_error(self) -> bool:
        return bool(self.result and self.result.get("isError"))

    @property
    def succeeded(self) -> bool:
        return self.succeeded_rpc() and not self.tool_error

    def succeeded_rpc(self) -> bool:
        """A JSON-RPC result arrived (the tool itself may still have reported an error)."""
        return (
            self.delivery == ANSWERED and self.http_status is not None
            and 200 <= self.http_status < 300 and self.rpc_error is None
            and self.result is not None
        )

    def outcome(self) -> str:
        """``succeeded``, ``not_executed``, ``failed`` or ``unknown`` — the ledger's words.

        ``not_executed`` only where the protocol proves it: the request never left, the
        server refused it at authentication (Visa: code against the 401 status), the HTTP
        layer rejected it with a 4xx, or JSON-RPC refused it before running the method.
        ``failed`` is a tool that ran and reported an error. Everything else, including
        every 5xx and every lost answer, is ``unknown``.
        """
        if self.delivery == NOT_SENT:
            return "not_executed"
        if self.delivery == SENT_UNKNOWN or self.http_status is None:
            return "unknown"
        if self.http_status == 401 or 400 <= self.http_status < 500:
            return "not_executed"
        if self.http_status >= 500:
            return "unknown"
        if self.rpc_error is not None:
            code = self.rpc_error.get("code")
            return "not_executed" if code in _PRE_EXECUTION_RPC_ERRORS else "unknown"
        if self.result is None:
            return "unknown"
        return "failed" if self.tool_error else "succeeded"

    def payload(self) -> Any:
        """The tool's own answer: the JSON in its first text content, or the raw result."""
        if not self.result:
            return None
        structured = self.result.get("structuredContent")
        if isinstance(structured, dict):
            return structured
        content = self.result.get("content")
        if isinstance(content, list) and content and isinstance(content[0], dict):
            text = content[0].get("text")
            if isinstance(text, str):
                try:
                    return json.loads(text)
                except ValueError:
                    return text
        return self.result


@dataclass
class CloseResult:
    #: ``closed`` (2xx), ``already_gone`` (404: the server holds no such session),
    #: ``close_unsupported`` (405), ``close_unconfirmed`` (anything else, including a
    #: lost answer) or ``not_opened``.
    outcome: str
    reason: str
    http_status: int | None = None
    session_ref: str = ""
    closed_at: float = 0.0

    @property
    def remote_deletion_confirmed(self) -> bool:
        return self.outcome == "closed"


def _endpoint(base_url: str) -> str:
    if base_url.rstrip("/") != VISA_SANDBOX_BASE_URL:
        raise McpError("only the Visa sandbox origin is allowed")
    return VISA_SANDBOX_BASE_URL + "/mcp"


def session_ref(session_id: str) -> str:
    """A loggable reference for a session id: a digest, not the id itself."""
    import hashlib

    return "mcps-" + hashlib.sha256(session_id.encode("utf-8")).hexdigest()[:16] if session_id else ""


class McpSession:
    """One MCP session for one owner, opened once, closed once."""

    def __init__(
        self,
        *,
        base_url: str,
        token: MintedToken,
        owner: SessionOwner,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_s: float = 20.0,
        read_retries: int = 2,
        clock: Any = time.time,
    ) -> None:
        self._url = _endpoint(base_url)
        self._token = token
        self.owner = owner
        self._timeout = timeout_s
        self._read_retries = read_retries
        self._clock = clock
        self._http = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_s, connect=5.0),
            follow_redirects=False,
            transport=transport,
            headers={"User-Agent": f"{CLIENT_INFO['name']}/{CLIENT_INFO['version']}"},
        )
        self.state = "new"
        self.session_id = ""
        self.protocol_version = ""
        self.server_info: dict[str, Any] = {}
        self._ids = 0
        self.close_result: CloseResult | None = None

    # -- public -----------------------------------------------------------------

    @property
    def token_purpose(self) -> str:
        return self._token.purpose

    @property
    def token_expired(self) -> bool:
        """Whether this session's token is within the refresh margin of expiry, or past it."""
        return self._token.expired(self._clock())

    @property
    def ref(self) -> str:
        return session_ref(self.session_id)

    async def open(self) -> McpAnswer:
        """``initialize`` then ``notifications/initialized``. Raises :class:`McpError` unless open."""
        if self.state != "new":
            raise McpError("a session is opened once")
        if self._token.expired(self._clock()):
            await self._http.aclose()
            self.state = "closed"
            raise McpError("the token has expired; mint a new one for a new session")
        answer = await self._rpc(
            "initialize",
            {"protocolVersion": PROTOCOL_VERSION, "capabilities": {}, "clientInfo": CLIENT_INFO},
            # One attempt. A retried initialize whose first answer was lost leaves a
            # session nobody knows the id of, and Visa does not clean up idle sessions.
            retries=0,
        )
        if not answer.succeeded_rpc():
            if self.session_id:
                # The server issued a session even though initialize failed: it exists
                # remotely, and Visa does not clean up idle sessions, so it is DELETEd.
                self.state = "open"
                await self.close("initialize_failed")
            else:
                await self._http.aclose()
                self.state = "closed"
            raise McpError(
                "initialize failed: " + (
                    f"HTTP {answer.http_status}" if answer.http_status else answer.delivery
                )
            )
        result = answer.result or {}
        version = str(result.get("protocolVersion") or "")
        if version not in SUPPORTED_VERSIONS:
            self.state = "open"
            await self.close("unsupported_protocol_version")
            raise McpError("the server negotiated an unsupported protocol version")
        self.protocol_version = version
        self.server_info = dict(result.get("serverInfo") or {})
        self.state = "open"
        await self._notify("notifications/initialized")
        return answer

    async def list_tools(self) -> list[dict[str, Any]]:
        """Every tool, in one page (Visa does not paginate today). Read-only; retried within bounds."""
        answer = await self._call("tools/list", {}, retries=self._read_retries)
        if not answer.succeeded_rpc():
            raise McpError(
                "tools/list failed: " + (f"HTTP {answer.http_status}" if answer.http_status else answer.delivery)
            )
        tools = (answer.result or {}).get("tools")
        if not isinstance(tools, list):
            raise McpError("tools/list returned no tool list")
        return [t for t in tools if isinstance(t, dict)]

    async def call_tool(self, name: str, arguments: dict[str, Any], *, mutating: bool) -> McpAnswer:
        """One tool call. Exactly one attempt when ``mutating``."""
        return await self._call(
            "tools/call", {"name": name, "arguments": arguments},
            retries=0 if mutating else self._read_retries,
        )

    async def close(self, reason: str) -> CloseResult:
        """DELETE the session. Idempotent; the first result is kept and returned again."""
        if self.close_result is not None:
            return self.close_result
        if self.state != "open" or not self.session_id:
            # Never opened: nothing exists remotely. Opened without a session id: the
            # server did not issue one, so there is nothing to DELETE — recorded under its
            # own name, because Visa's contract expects one and its absence is a finding.
            outcome = "no_session_id" if self.state == "open" else "not_opened"
            self.close_result = CloseResult(outcome, reason, closed_at=self._clock())
            self.state = "closed"
            await self._http.aclose()
            return self.close_result
        ref = self.ref
        try:
            response = await asyncio.wait_for(
                self._http.delete(self._url, headers=self._headers()), timeout=min(self._timeout, 10.0)
            )
            status = response.status_code
            outcome = (
                "closed" if 200 <= status < 300 else
                "already_gone" if status == 404 else
                "close_unsupported" if status == 405 else
                "close_unconfirmed"
            )
            self.close_result = CloseResult(outcome, reason, status, ref, self._clock())
        except (httpx.HTTPError, asyncio.TimeoutError):
            self.close_result = CloseResult("close_unconfirmed", reason, None, ref, self._clock())
        finally:
            self.state = "closed"
            await self._http.aclose()
        return self.close_result

    # -- internals --------------------------------------------------------------

    def _headers(self, *, with_session: bool = True) -> dict[str, str]:
        headers = {
            "Authorization": "Bearer " + self._token.token.reveal(),
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        }
        if with_session and self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        if self.protocol_version:
            headers["MCP-Protocol-Version"] = self.protocol_version
        return headers

    async def _notify(self, method: str) -> None:
        body = {"jsonrpc": "2.0", "method": method}
        try:
            await asyncio.wait_for(
                self._http.post(self._url, headers=self._headers(), json=body), timeout=self._timeout
            )
        except (httpx.HTTPError, asyncio.TimeoutError):
            pass  # a lost notification is retried by nothing; the next request shows the state

    async def _call(self, method: str, params: dict[str, Any], *, retries: int) -> McpAnswer:
        if self.state != "open":
            return McpAnswer(NOT_SENT, transport_error="session_not_open")
        if self._token.expired(self._clock()):
            # Refused before sending: a request made with an expired token is a 401 at
            # best and an ambiguous outcome at worst. Visa's renewal is a new session.
            return McpAnswer(NOT_SENT, transport_error="token_expired")
        return await self._rpc(method, params, retries=retries)

    async def _rpc(self, method: str, params: dict[str, Any], *, retries: int) -> McpAnswer:
        attempt = 0
        while True:
            answer = await self._once(method, params)
            retryable = answer.delivery in (NOT_SENT, SENT_UNKNOWN) or (
                answer.http_status is not None and answer.http_status >= 500
            )
            if attempt >= retries or not retryable or answer.auth_rejected:
                return answer
            attempt += 1
            await asyncio.sleep(min(0.5 * attempt, 2.0))

    async def _once(self, method: str, params: dict[str, Any]) -> McpAnswer:
        self._ids += 1
        request_id = f"{self._ids}-{uuid.uuid4().hex[:8]}"
        body = {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}
        started = time.monotonic()
        try:
            async with asyncio.timeout(self._timeout):
                request = self._http.build_request("POST", self._url, headers=self._headers(), json=body)
                response = await self._http.send(request, stream=True)
                try:
                    if method == "initialize":
                        self.session_id = response.headers.get("mcp-session-id", "") or self.session_id
                    correlation = next(
                        (response.headers[h] for h in _CORRELATION_HEADERS if response.headers.get(h)), ""
                    )
                    if response.status_code >= 300:
                        await response.aread()
                        return McpAnswer(ANSWERED, response.status_code, correlation_id=correlation,
                                         elapsed_ms=_ms(started))
                    message = await _read_response(response, request_id)
                finally:
                    await response.aclose()
        except _NOT_SENT_ERRORS as exc:
            return McpAnswer(NOT_SENT, elapsed_ms=_ms(started), transport_error=type(exc).__name__)
        except (httpx.HTTPError, TimeoutError, asyncio.TimeoutError) as exc:
            return McpAnswer(SENT_UNKNOWN, elapsed_ms=_ms(started), transport_error=type(exc).__name__)
        if message is None:
            return McpAnswer(SENT_UNKNOWN, response.status_code, correlation_id=correlation,
                             elapsed_ms=_ms(started), transport_error="no_response_message")
        return McpAnswer(
            ANSWERED, response.status_code,
            result=message.get("result") if isinstance(message.get("result"), dict) else None,
            rpc_error=message.get("error") if isinstance(message.get("error"), dict) else None,
            correlation_id=correlation, elapsed_ms=_ms(started),
        )


async def _read_response(response: httpx.Response, request_id: str) -> dict[str, Any] | None:
    """The JSON-RPC response with ``request_id``, from a JSON body or an SSE stream."""
    kind = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if kind == "application/json":
        raw = await response.aread()
        if not raw:
            return None
        try:
            message = json.loads(raw)
        except ValueError:
            # An answer that cannot be read is no answer: the caller records it unknown.
            return None
        if isinstance(message, list):
            message = next((m for m in message if isinstance(m, dict) and m.get("id") == request_id), None)
        return message if isinstance(message, dict) and message.get("id") == request_id else None
    if kind == "text/event-stream":
        data: list[str] = []
        async for line in response.aiter_lines():
            if line.startswith("data:"):
                data.append(line[5:].lstrip())
                continue
            if line.strip() or not data:
                continue
            try:
                message = json.loads("\n".join(data))
            except ValueError:
                message = None
            data = []
            if isinstance(message, dict) and message.get("id") == request_id and (
                "result" in message or "error" in message
            ):
                return message
        if data:
            try:
                message = json.loads("\n".join(data))
            except ValueError:
                return None
            if isinstance(message, dict) and message.get("id") == request_id:
                return message
        return None
    await response.aread()
    return None


def _ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)
