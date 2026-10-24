"""Fences: records that hold an order's or booking's key for good, so that no write of that key
can land after them.

The design is docs/13's "Releasing an authorization after an ambiguous write". An order or
booking is written insert-if-absent under the purchase's own id, in its owner's partition, and
the store refuses a create whose id is taken. A fence created under that same key therefore
proves, for as long as it stands, that no write of the order can land — not a delayed request,
not a retry, and not a writer from an older build that takes no claim.

This module is the compatibility half, and nothing in it writes to the store:

- a fence is typed (:data:`RECORD_TYPE` = :data:`FENCE_TYPE`) and names what it fences — the
  container, the purchase (its key), the owner (its partition), the payment attempt and the
  finalization claim's token (:func:`provenance`);
- every reader of orders and bookings tells a fence from a purchase (:func:`is_fence`,
  :func:`purchases`), so none is shown, counted, resumed or reported as one;
- nothing deletes a fence, or a record that replaced one (:func:`protects_key`), and a fence
  never expires (``ttl`` :data:`NEVER_EXPIRES`): a key that became empty would admit the
  delayed create the fence was there to stop;
- a release proof is relied on only when the fence it names is still there, at that version,
  for that claim (:func:`proves_release`) — never on its kind alone.

The producer that creates a fence is the ``fence_producer`` module: offline-only, and reachable
from nowhere in the application. It derives a proof from what the store returns and gives no claim
back; ``provider.RELEASE_PROOFS`` stays empty, so no proof is accepted. Not built: the replacement
of a fence by a later attempt's record, which would carry the fences before it in :data:`LINEAGE`.
A later attempt's writer that finds a fence refuses instead.
"""

from __future__ import annotations

from typing import Any, Iterable

#: The typed discriminator. Only a fence carries this field, with this value.
RECORD_TYPE = "recordType"
FENCE_TYPE = "purchase-fence/1"
#: Where a fence keeps its provenance.
FENCE = "fence"
#: Where a record that replaced a fence would keep the provenance of every fence before it.
#: Nothing in this build writes one; a record that carries it is protected like a fence.
LINEAGE = "fenceLineage"
#: Cosmos DB's item time to live that never expires, whatever the container's default.
NEVER_EXPIRES = -1
#: The one kind of release proof a fence gives.
PROOF_KIND = "fenced_key"


def _whole(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def is_fence(row: Any) -> bool:
    """Whether a stored row is a fence rather than an order or a booking.

    Read broadly on purpose: any row that says it is a fence — this version or a later one — or
    carries a fence at all is never a purchase, whether or not its provenance is complete. A
    malformed fence is still not an order, and still holds its key.
    """
    if not isinstance(row, dict):
        return False
    return str(row.get(RECORD_TYPE) or "").startswith("purchase-fence") or FENCE in row


def protects_key(row: Any) -> bool:
    """Whether a row holds its key for good: a fence, or a record that replaced one.

    Nothing may delete such a row, and nothing may let it expire.
    """
    return is_fence(row) or (isinstance(row, dict) and bool(row.get(LINEAGE)))


def purchases(rows: Iterable[Any]) -> list[dict[str, Any]]:
    """The rows that are orders or bookings: every fence left out."""
    return [row for row in rows if isinstance(row, dict) and not is_fence(row)]


def provenance(row: Any) -> dict[str, Any] | None:
    """What a fence fences, when its provenance is complete and agrees with the row it is on.

    ``container``; ``purchase``, the business reference and so the row's own id; ``owner``, the
    row's partition; ``attempt``, the payment attempt fenced, from 1; and ``token``, the
    finalization claim the fence was created under. ``None`` for anything else, a malformed
    fence included.
    """
    if not is_fence(row) or row.get(RECORD_TYPE) != FENCE_TYPE:
        return None
    raw = row.get(FENCE)
    if not isinstance(raw, dict):
        return None
    found = {name: str(raw.get(name) or "") for name in ("container", "purchase", "owner", "token")}
    attempt = _whole(raw.get("attempt"))
    if attempt is None or attempt < 1 or not all(found.values()):
        return None
    if found["purchase"] != str(row.get("id") or "") or found["owner"] != str(row.get("userId") or ""):
        return None
    return {**found, "attempt": attempt}


def fence_document(
    *, container: str, purchase: str, owner: str, attempt: int, token: str, created_at: float,
) -> dict[str, Any]:
    """The fence for ``attempt`` of the purchase whose key is ``purchase``, in ``owner``'s partition.

    What the producer creates, insert-if-absent, under the finalization claim ``token``; nothing
    in the application calls it. It carries no order or booking field,
    so nothing reading one can take it for a purchase; no top-level timestamp, so no query
    window is ordered by it; and ``ttl`` :data:`NEVER_EXPIRES`, so it never expires.
    """
    return {
        "id": purchase, "userId": owner, RECORD_TYPE: FENCE_TYPE,
        FENCE: {"container": container, "purchase": purchase, "owner": owner, "attempt": int(attempt),
                "token": token, "createdAt": created_at},
        "ttl": NEVER_EXPIRES,
    }


def release_proof(row: Any) -> dict[str, Any] | None:
    """The release proof a stored fence gives: its durable identity (container, id, owner), the
    attempt and claim token it fences, and its version (``_etag``). ``None`` for anything that
    is not a complete, stored fence."""
    found = provenance(row)
    etag = str(row.get("_etag") or "") if isinstance(row, dict) else ""
    if found is None or not etag:
        return None
    return {"kind": PROOF_KIND, "container": found["container"], "id": found["purchase"], "owner": found["owner"],
            "attempt": found["attempt"], "token": found["token"], "etag": etag}


def proves_release(
    proof: Any, row: Any, *, container: str, purchase: str, owner: str, attempt: Any, token: str,
) -> bool:
    """Whether ``proof`` is borne out by ``row`` — the record read at its key just now — for this
    claim.

    It must be a fence of :data:`PROOF_KIND`'s kind that never expires, at exactly this
    container, key and owner, fencing this attempt under this token, at the version the proof
    names. A proof whose fence is gone, changed, replaced, may expire, or is anyone else's proves
    nothing.
    """
    if not isinstance(proof, dict) or proof.get("kind") != PROOF_KIND:
        return False
    found = provenance(row)
    if found is None or row.get("ttl") != NEVER_EXPIRES:
        return False
    want = {"container": str(container or ""), "purchase": str(purchase or ""), "owner": str(owner or ""),
            "token": str(token or ""), "attempt": _whole(attempt)}
    if not all(want[name] for name in ("container", "purchase", "owner", "token")) or not want["attempt"]:
        return False
    named = {"container": str(proof.get("container") or ""), "purchase": str(proof.get("id") or ""),
             "owner": str(proof.get("owner") or ""), "token": str(proof.get("token") or ""),
             "attempt": _whole(proof.get("attempt"))}
    etag = str(proof.get("etag") or "")
    return named == want and found == want and bool(etag) and str(row.get("_etag") or "") == etag
