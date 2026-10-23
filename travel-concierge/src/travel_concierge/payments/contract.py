"""Which Visa MCP tools this application may call, and on what schema.

Visa's server lists every tool whether or not the organization is provisioned for it, and
a few listed tools do not work yet. So four facts are kept apart for every tool, and a
tool is called only when the first three hold:

* **listed** — present in an authenticated ``tools/list`` answer;
* **pinned** — its ``inputSchema`` fingerprint equals the one recorded, after review,
  in ``visa_tool_schemas.json`` (the argument builders here were written against Visa's
  public examples, and they are only trusted against a schema somebody has read);
* **implemented** — this code has a builder and a classifier for it;
* **entitled** and **exercised** are learned only from real calls, and are reported, not
  assumed: listing a tool proves neither.

The shipped pin file is empty: no authenticated discovery has been observed yet. Until it
is filled from a reviewed discovery, every tool is uncallable, and the provider refuses
before any consent is spent.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PIN_FILE = Path(__file__).with_name("visa_tool_schemas.json")

VIC = "vic"
VTS = "vts"


@dataclass(frozen=True)
class ToolSpec:
    name: str
    family: str
    #: Creates, changes, issues or reports something. Never retried.
    mutating: bool
    #: Has an argument builder and an answer classifier here.
    implemented: bool
    role: str


TOOLS: dict[str, ToolSpec] = {
    spec.name: spec
    for spec in (
        ToolSpec("enroll-card", VIC, True, False,
                 "enrol a card the consumer has tokenized through VTS; conditional on the "
                 "enrollment route, and its consent fields must come from the consumer"),
        ToolSpec("initiate-purchase-instruction", VIC, True, True,
                 "create the consumer's purchase instruction, with assurance and limits"),
        ToolSpec("update-purchase-instruction", VIC, True, False,
                 "change an instruction; needs fresh assurance; not used here"),
        ToolSpec("cancel-purchase-instruction", VIC, True, True,
                 "cancel an instruction before any money moves; needs fresh assurance"),
        ToolSpec("get-transaction-credentials", VIC, True, True,
                 "issue the network token and cryptogram for one purchase"),
        ToolSpec("confirmations", VIC, True, True,
                 "report the processor's outcome to Visa"),
        ToolSpec("get-token-status", VTS, False, False,
                 "read a VTS token's status; a documented lookup"),
    )
}


class ContractError(Exception):
    """A tool may not be called. ``code`` says which fact failed."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def fingerprint(schema: Any) -> str:
    """SHA-256 of the schema in canonical JSON: sorted keys, no whitespace."""
    canonical = json.dumps(schema, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def pins(path: Path = PIN_FILE) -> dict[str, str]:
    """Tool name -> reviewed schema fingerprint. Empty until a discovery is reviewed."""
    if not path.is_file():
        return {}
    doc = json.loads(path.read_text(encoding="utf-8"))
    tools = doc.get("tools") or {}
    return {str(k): str(v) for k, v in tools.items() if isinstance(v, str)}


@dataclass
class ToolStatus:
    name: str
    listed: bool = False
    implemented: bool = False
    pinned: bool = False
    #: ``None`` when the tool is not listed or not pinned, so there is nothing to compare.
    schema_matches: bool | None = None
    observed_fingerprint: str = ""
    entitled: bool | None = None
    exercised: bool = False
    notes: list[str] = field(default_factory=list)

    @property
    def callable(self) -> bool:
        return self.listed and self.implemented and self.pinned and self.schema_matches is True


def assess(listed: list[dict[str, Any]], *, pinned: dict[str, str] | None = None) -> dict[str, ToolStatus]:
    """The four facts for every known tool, plus any listed tool this code does not know."""
    pinned = pins() if pinned is None else pinned
    seen = {str(t.get("name")): t for t in listed if t.get("name")}
    out: dict[str, ToolStatus] = {}
    for name in sorted(set(TOOLS) | set(seen)):
        spec = TOOLS.get(name)
        status = ToolStatus(name=name, implemented=bool(spec and spec.implemented))
        tool = seen.get(name)
        if tool is not None:
            status.listed = True
            status.observed_fingerprint = fingerprint(tool.get("inputSchema") or {})
        if name in pinned:
            status.pinned = True
            if status.listed:
                status.schema_matches = pinned[name] == status.observed_fingerprint
        if spec is None:
            status.notes.append("listed but not allowlisted; never called")
        out[name] = status
    return out


def require_callable(name: str, statuses: dict[str, ToolStatus]) -> ToolSpec:
    spec = TOOLS.get(name)
    if spec is None or not spec.implemented:
        raise ContractError("tool_not_allowlisted", f"{name} is not an allowlisted tool")
    status = statuses.get(name)
    if status is None or not status.listed:
        raise ContractError("tool_not_listed", f"{name} was not in the server's tool list")
    if not status.pinned:
        raise ContractError("tool_not_pinned", f"{name} has no reviewed schema pin")
    if status.schema_matches is not True:
        raise ContractError("tool_schema_changed", f"{name}'s schema differs from the reviewed pin")
    return spec


def pinned_names(pinned: dict[str, str] | None = None) -> list[str]:
    return sorted((pins() if pinned is None else pinned).keys())
