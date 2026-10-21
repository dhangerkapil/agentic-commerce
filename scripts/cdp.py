"""
A very small Chrome DevTools Protocol client, built on the standard library.

Why this exists rather than `playwright` or `puppeteer`: the documentation screenshots
have to be reproducible by anyone who clones this repository, and adding a browser
automation framework — plus its ~150 MB browser download — as a dependency of the *docs*
build is a poor trade for what is ultimately "open a page, click two things, save a PNG".
Edge ships with Windows and Chromium ships with most Linux images, so the only thing
actually missing is a way to talk to one. That is this file.

It implements exactly the slice of CDP the screenshot tool needs and nothing else:
a WebSocket client (RFC 6455, client side, no extensions) and request/response
correlation over it. It is not a general-purpose automation library and should not grow
into one — if this file starts needing frame trees or network interception, that is the
signal to take the dependency instead.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import socket
import struct
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

# Browsers, most-preferred first. Edge is listed before Chrome because this project is
# developed on Windows where Edge is guaranteed present; the rest are here so the docs
# build is not Windows-only.
BROWSERS = (
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    "/usr/bin/microsoft-edge",
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
)

_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"  # RFC 6455 §1.3


class UnserializableResult(RuntimeError):
    """The page evaluated to something CDP would not hand back by value.

    `Runtime.evaluate` with `returnByValue` answers with a RemoteObject, and a RemoteObject
    carries a `value` only when the browser could serialize one. A function, a symbol, `NaN`,
    `Infinity` and a BigInt all come back *successfully*, with no `value` at all — some of
    them with an `unserializableValue` instead. Reading that reply with `.get("value")` turns
    every one of them into `None`, which is also exactly what a page that evaluated to `null`
    returns. The two are not the same answer and must not share a representation: one is the
    page telling you something, the other is this client having nothing to tell you.

    A subclass of `RuntimeError` because that is what a failed evaluate has always raised and
    callers catch it, but a distinct type because the reactions differ — a failed evaluate is
    usually a page mid-navigation and worth retrying, while this says the same thing on every
    attempt and retrying it only moves the blame onto the clock.
    """


# The three RemoteObject fields the *browser* fills in from a closed vocabulary. A page
# chooses which of these it gets classified as; it does not choose the words. Quoting them
# therefore quotes CDP, not the document. Anything arriving in these fields that is not in
# the vocabulary is not a protocol value and is reported like page text instead.
_REMOTE_TYPES = frozenset(
    ("object", "function", "undefined", "string", "number", "boolean", "symbol", "bigint")
)
_REMOTE_SUBTYPES = frozenset(
    ("array", "null", "node", "regexp", "date", "map", "set", "weakmap", "weakset",
     "iterator", "generator", "error", "proxy", "promise", "typedarray", "arraybuffer",
     "dataview", "webassemblymemory", "wasmvalue")
)
# `unserializableValue` carries two different things under one field name, and they are not
# equally safe to quote.
#
# These four are a closed set the *browser* chooses from to say that an IEEE double had no
# JSON form. A page can cause one, but it cannot author one: there is no fifth. Quoting them
# quotes CDP, and they are worth quoting, because "the expression produced NaN" and "the
# expression produced Infinity" are different things to have found out.
_NONFINITE = frozenset(("NaN", "Infinity", "-Infinity", "-0"))
# A BigInt literal is the other thing, and its digits are the page's own. The bound that was
# here — forty digits, quoted verbatim, longer hashed — was found by an independent review
# driving both clients: six- and forty-digit values authored by the page survived into typed
# errors, into thrown-value errors and out through the journey's settling loop, while a
# forty-one-digit one did not. A length is not a confidentiality boundary. The digits go
# through `_opaque` like every other page-authored string, and the classification stays:
# `type='bigint'` is still quoted from the closed vocabulary above, and the label below says
# which kind of unserializable value this was without saying which one.
_BIGINT = re.compile(r"\A-?[0-9]+n\Z")


def _opaque(text: str) -> str:
    """Page-authored text named by its size and digest: confirmable, not disclosing.

    A reader who suspects the className was `HTMLFormElement` can hash those fourteen
    characters themselves and compare. That answers the question without this message
    having answered it, and two different failures still read differently.
    """
    digest = hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:12]
    return f"<{len(text)} chars sha256:{digest}>"


def _describe(remote: dict) -> str:
    """How to name a RemoteObject in an error without quoting the page back.

    `description` and `className` are the page's. For a function, `description` *is* its
    source text, so a credential closed over in a helper is in there verbatim; for an
    instance, `className` is a name the document chose. Either one placed into an exception
    message is handed to every reader that exception eventually reaches — a log line, a
    JSON receipt, a screenshot of a terminal — and these errors are raised while driving
    pages that may be part-way through an authentication. So neither is quoted.

    Dropping them outright would cost the only thing that makes this message worth raising:
    two unrelated failures would read identically. `_opaque` keeps them apart.

    `unserializableValue` is split for the same reason rather than matched against one
    pattern: the four non-finite numbers are the browser's vocabulary and are quoted, and a
    BigInt's digits are the document's and are not.
    """
    parts = []
    for key, vocabulary in (("type", _REMOTE_TYPES), ("subtype", _REMOTE_SUBTYPES)):
        value = remote.get(key)
        if value is None:
            continue
        text = str(value)
        parts.append(f"{key}={text!r}" if text in vocabulary
                     else f"{key}=(not a CDP {key}) {_opaque(text)}")
    raw = remote.get("unserializableValue")
    if raw is not None:
        text = str(raw)
        if text in _NONFINITE:
            parts.append(f"unserializableValue={text!r}")
        elif _BIGINT.match(text):
            parts.append(f"unserializableValue=(bigint) {_opaque(text)}")
        else:
            parts.append(f"unserializableValue=(unrecognized) {_opaque(text)}")
    for key in ("className", "description"):
        value = remote.get(key)
        if value is not None:
            parts.append(f"{key}={_opaque(str(value))}")
    return ", ".join(parts) or "a reply carrying no description of itself"


def _describe_exception(detail: dict) -> str:
    """A thrown value named the same way, plus the position, which the browser counts.

    `exceptionDetails.text` is the prefix the browser puts in front of a throw — usually
    the word "Uncaught" — but for a failure to compile it carries the message as well, and
    an expression can be built from page text. It is treated as the page's for that reason.
    The line and column are the browser's own count of our expression and say where to
    look without saying what is there.
    """
    line, column = detail.get("lineNumber"), detail.get("columnNumber")
    where = (f" at line {line + 1} column {column + 1} of the evaluated expression"
             if isinstance(line, int) and isinstance(column, int) else "")
    thrown = detail.get("exception")
    if isinstance(thrown, dict):
        return f"the page threw {_describe(thrown)}{where}"
    text = detail.get("text")
    if isinstance(text, str):
        return f"the evaluation reported a failure, {_opaque(text)}{where}"
    return f"the evaluation reported a failure describing itself no further{where}"


def find_browser() -> str:
    """The first Chromium-family browser on this machine, or a clear error."""
    override = os.environ.get("AC_BROWSER")
    if override:
        if not os.path.exists(override):
            raise FileNotFoundError(f"AC_BROWSER is set to {override!r}, which does not exist")
        return override
    for path in BROWSERS:
        if os.path.exists(path):
            return path
    raise FileNotFoundError(
        "No Chromium-family browser found. Install Microsoft Edge or Google Chrome, "
        "or set AC_BROWSER to the executable."
    )


class WebSocket:
    """
    Client half of RFC 6455, text frames only.

    Deliberately minimal: no extensions are negotiated, so no frame is ever compressed,
    and the only control frames that arrive in practice are ping and close. Continuation
    frames *are* handled, because a `Page.captureScreenshot` reply is several megabytes
    of base64 and browsers do fragment it.
    """

    def __init__(self, url: str, timeout: float = 30.0) -> None:
        parts = urlparse(url)
        self.sock = socket.create_connection((parts.hostname, parts.port or 80), timeout=timeout)
        self.sock.settimeout(timeout)
        self._buf = b""

        key = base64.b64encode(os.urandom(16)).decode()
        path = parts.path + (f"?{parts.query}" if parts.query else "")
        handshake = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {parts.hostname}:{parts.port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n"
            "\r\n"
        )
        self.sock.sendall(handshake.encode())

        head = self._read_until(b"\r\n\r\n")
        if b"101" not in head.split(b"\r\n", 1)[0]:
            raise ConnectionError(f"WebSocket upgrade refused: {head.split(chr(13).encode())[0]!r}")

        expected = base64.b64encode(hashlib.sha1((key + _GUID).encode()).digest()).decode()
        if expected.lower().encode() not in head.lower():
            raise ConnectionError("WebSocket accept key did not match; refusing to continue")

    # -- plumbing ---------------------------------------------------------------

    def _read_until(self, marker: bytes) -> bytes:
        while marker not in self._buf:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("browser closed the connection during handshake")
            self._buf += chunk
        head, self._buf = self._buf.split(marker, 1)
        return head + marker

    def _recv_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self.sock.recv(max(65536, n - len(self._buf)))
            if not chunk:
                raise ConnectionError("browser closed the connection")
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def send(self, text: str) -> None:
        payload = text.encode()
        mask = os.urandom(4)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))

        n = len(payload)
        if n < 126:
            header = struct.pack("!BB", 0x81, 0x80 | n)
        elif n < 65536:
            header = struct.pack("!BBH", 0x81, 0x80 | 126, n)
        else:
            header = struct.pack("!BBQ", 0x81, 0x80 | 127, n)
        self.sock.sendall(header + mask + masked)

    def recv(self) -> str:
        """One complete message, reassembling continuation frames."""
        chunks: list[bytes] = []
        while True:
            b0, b1 = struct.unpack("!BB", self._recv_exact(2))
            fin, opcode, masked, length = b0 & 0x80, b0 & 0x0F, b1 & 0x80, b1 & 0x7F

            if length == 126:
                (length,) = struct.unpack("!H", self._recv_exact(2))
            elif length == 127:
                (length,) = struct.unpack("!Q", self._recv_exact(8))

            mask = self._recv_exact(4) if masked else b""
            data = self._recv_exact(length) if length else b""
            if masked:
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))

            if opcode == 0x8:  # close
                raise ConnectionError("browser closed the WebSocket")
            if opcode == 0x9:  # ping -> pong, then keep reading
                self.sock.sendall(struct.pack("!BB", 0x8A, 0x80) + os.urandom(4))
                continue
            if opcode == 0xA:  # pong
                continue

            chunks.append(data)
            if fin:
                return b"".join(chunks).decode()

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


@dataclass
class Browser:
    """A headless browser process plus a CDP connection to its first page."""

    executable: str
    width: int = 1600
    height: int = 1000
    scale: int = 2
    proc: subprocess.Popen | None = field(default=None, repr=False)
    ws: WebSocket | None = field(default=None, repr=False)
    _next_id: int = 0
    _profile: str = ""

    def __enter__(self) -> "Browser":
        self.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.stop()

    def start(self) -> None:
        port = _free_port()
        self._profile = tempfile.mkdtemp(prefix="ac-shots-")
        self.proc = subprocess.Popen(
            [
                self.executable,
                "--headless=new",
                f"--remote-debugging-port={port}",
                f"--user-data-dir={self._profile}",
                f"--window-size={self.width},{self.height}",
                f"--force-device-scale-factor={self.scale}",
                "--hide-scrollbars",
                "--disable-gpu",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-extensions",
                "--disable-background-networking",
                # A headless page is never the foreground window, and Chromium throttles
                # animation frames for anything it thinks is hidden. Without these, entry
                # animations freeze part-way and elements are captured semi-transparent.
                "--disable-renderer-backgrounding",
                "--disable-backgrounding-occluded-windows",
                "--disable-features=CalculateNativeWinOcclusion",
                # This tool only ever points at a localhost dev server, and the shots are
                # of a simulated storefront. Nothing here touches a real profile or a
                # real credential.
                "about:blank",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        target = _wait_for_target(port)
        self.ws = WebSocket(target)
        self.call("Page.enable")
        self.call("Runtime.enable")
        # Stated over CDP as well as on the command line. `--window-size` and
        # `--force-device-scale-factor` interact differently across Chromium versions,
        # and a documentation screenshot that silently changes resolution between two
        # machines is worse than one that is merely small.
        self.call(
            "Emulation.setDeviceMetricsOverride",
            width=self.width,
            height=self.height,
            deviceScaleFactor=self.scale,
            mobile=False,
        )
        # Belt and braces on the same problem, and the better half of the fix: both apps
        # already honour `prefers-reduced-motion` by collapsing every animation to
        # effectively zero duration. Asking for it here means a screenshot never depends
        # on an animation having finished, which is not a thing a screenshot should ever
        # depend on.
        self.call(
            "Emulation.setEmulatedMedia",
            features=[{"name": "prefers-reduced-motion", "value": "reduce"}],
        )

    def stop(self) -> None:
        if self.ws:
            self.ws.close()
            self.ws = None
        if self.proc:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
            self.proc = None

    # -- CDP --------------------------------------------------------------------

    def call(self, method: str, **params: Any) -> dict:
        assert self.ws, "browser not started"
        self._next_id += 1
        msg_id = self._next_id
        self.ws.send(json.dumps({"id": msg_id, "method": method, "params": params}))

        while True:
            reply = json.loads(self.ws.recv())
            if reply.get("id") != msg_id:
                continue  # an event, or a reply to something we no longer care about
            if "error" in reply:
                raise RuntimeError(f"{method} failed: {reply['error']}")
            return reply.get("result", {})

    # -- the three things a screenshot script actually needs ---------------------

    def goto(self, url: str, ready: str = "true", timeout: float = 30.0) -> None:
        """Navigate, then spin until `ready` (a JS expression) is truthy."""
        self.call("Page.navigate", url=url)
        self.wait_for(ready, timeout=timeout)

    def js(self, expression: str, timeout: float = 30.0) -> Any:
        """Evaluate an expression, awaiting it if it returns a promise."""
        result = self.call(
            "Runtime.evaluate",
            expression=expression,
            awaitPromise=True,
            returnByValue=True,
            timeout=int(timeout * 1000),
        )
        if result.get("exceptionDetails"):
            raise RuntimeError(
                f"page script failed: {_describe_exception(result['exceptionDetails'])}"
            )

        remote = result.get("result", {})
        if "value" in remote:
            return remote["value"]
        if remote.get("type") == "undefined":
            # The one shape with no `value` that genuinely means "nothing came back".
            # Python has a single empty value, so this reads as None — as `null`, which
            # arrives *with* `value: None`, already does.
            return None
        raise UnserializableResult(
            "the page evaluated successfully but CDP returned no value for it "
            f"({_describe(remote)}). Reporting None here would be indistinguishable from a "
            "page that evaluated to null; return something serializable instead."
        )

    def wait_for(self, expression: str, timeout: float = 30.0, poll: float = 0.15) -> None:
        deadline = time.monotonic() + timeout
        last: Exception | None = None
        while time.monotonic() < deadline:
            try:
                if self.js(f"Boolean({expression})"):
                    return
                last = None
            except UnserializableResult:
                # Not transient, and not the clock's fault. Spinning here until the timeout
                # would report "timed out waiting for X" about an expression that answered
                # immediately, every time, with something this client cannot read.
                raise
            except RuntimeError as exc:  # page mid-navigation; keep trying
                last = exc
            time.sleep(poll)
        raise TimeoutError(f"timed out waiting for {expression!r}" + (f" ({last})" if last else ""))

    def screenshot(self, path: str, full_page: bool = True) -> int:
        """
        Save a PNG and return its size in bytes.

        `captureBeyondViewport` is what makes this worth doing at all: it renders the
        whole document rather than the part a window happens to show, which is precisely
        what the embedded browser in an IDE cannot do.
        """
        params: dict[str, Any] = {"format": "png", "captureBeyondViewport": full_page}
        result = self.call("Page.captureScreenshot", **params)
        raw = base64.b64decode(result["data"])
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(raw)
        return len(raw)


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_for_target(port: int, timeout: float = 30.0) -> str:
    """The debugger URL of the browser's first page target."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=2) as resp:
                targets = json.loads(resp.read().decode())
            for target in targets:
                if target.get("type") == "page" and target.get("webSocketDebuggerUrl"):
                    return str(target["webSocketDebuggerUrl"])
        except (urllib.error.URLError, ConnectionError, TimeoutError, json.JSONDecodeError):
            pass
        time.sleep(0.25)
    raise TimeoutError(f"browser did not expose a debugging page on port {port}")
