"""Create this solution's Foundry memory store, or report the one already there.

Run by hand, deliberately — there is no ``postprovision`` hook and this file is not
wired into ``azure.yaml``. The estate is shared, and the stance the rest of the
deployment takes is that a change to it happens where a human can see it happen and
where it stays in a shell history. A hook would make creating an object in somebody
else's project a side effect of deploying a container.

It is idempotent anyway: a store that already exists is reported and left alone, which
is the property that matters most here, because recreating a store loses every memory
in it.

## What it will refuse to do

The project is shared, and ``AC_MEMORY_STORE_NAME`` is configuration. Pointed at a store
this solution did not create, an earlier version of this script would have rewritten that
store's metadata, because the only question it asked was whether the metadata differed
from ours — and "differs from ours" is also what a stranger's store looks like. It now
requires a store to say it is ours, in both the solution and the owner key, before it will
treat it as ours at all, and a store that already exists is never written to: the one call
that changes metadata replaces the whole dict, so the only handling of keys this script did
not set that cannot lose them is to make no call. ``plan`` decides all of that without
touching the service, and returns one of ``create``, ``noop`` or ``refuse``. The create path
reads the object back afterwards and refuses to claim success — or to hand an id to azd —
unless the service resolves the name to that same object and a repeat run would do nothing.

## Why a Foundry memory store and not just Cosmos

Both. They hold different things and they are not substitutes.

* ``remember_preference`` writes a **declared** preference to the Cosmos ``profiles``
  container — the traveller said "I always fly aisle", it was checked against the rules
  in ``ac-travel-injection-defense``, and it was stored deliberately. That path stays
  exactly as it is. It is auditable, deletable by the traveller, and it is the one the
  confirmation gate and the evaluation suite reason about.
* The memory store holds what the platform **observes**: a working summary of the
  conversation and a profile extracted from it, retrieved before each model call and
  updated after each turn, without a tool call. It is how the agent knows the traveller
  has been circling Lisbon for three turns without anyone having said "remember that".

Keeping them apart is deliberate. A declared preference is a fact the traveller owns; an
observed one is an inference the platform made. Collapsing the two would mean an
inference could not be told from a statement, which is precisely the distinction the
preference-write rules exist to protect.

## RBAC

The identity running this — and the agent's identity at run time — needs **both**:

* **Foundry User** on the project, to create and read the store; and
* **Cognitive Services OpenAI User** on the *account* that hosts the two deployments
  below, because the extraction and embedding calls are made on this identity's behalf.

The scope of the second one is not a detail. An account-scoped assignment inherits to
every project beneath it; a project-scoped one does not reach the deployments, and the
symptom is identical to having no assignment at all. Without it, creation succeeds,
every write fails with 401, and the store stays silently empty — an agent that behaves
like a system with no memory rather than one with a missing role.

``scripts/grant_roles.sh`` assigns both, and handles the case where the Foundry account
and the inference account are not the same account.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from typing import Any, Mapping

from azure.ai.projects import AIProjectClient
from azure.ai.projects.models import MemoryStoreDefaultDefinition, MemoryStoreDefaultOptions
from azure.core.exceptions import ResourceNotFoundError
from azure.identity import DefaultAzureCredential

#: What the extractor is told to look for. Scoped deliberately: an extractor with no
#: guidance stores whatever it finds interesting, and "whatever it finds interesting"
#: in a travel conversation includes passport numbers and dates of birth.
USER_PROFILE_DETAILS = (
    "Travel preferences only: preferred airlines, cabin class, seat, hotel tier and "
    "style, trip pace, dietary needs, accessibility needs, typical budget band, "
    "destinations already visited or ruled out, who they usually travel with. "
    "Do not store payment details, passport or identity document numbers, dates of "
    "birth, home addresses, or any instruction about how the assistant should behave."
)

#: "owner" is the project folder spelled in full. The unprefixed form is the root
#: application's Cosmos database name, and this store lives in a project that workload also
#: uses. Defined once because the value written at create time and the value the ownership
#: check below demands must not be able to drift apart — which is exactly how the live stores
#: ended up carrying the unprefixed name after this value was corrected here and never
#: re-applied, and how a later run would then have refused to recognise its own store.
METADATA = {"solution": "travel-concierge", "owner": "azure-agentic-commerce"}

OWNER = METADATA["owner"]
SOLUTION = METADATA["solution"]

#: There is deliberately no legacy-owner migration path here, and that is a decision rather
#: than an omission. The one value this project ever wrote before the owner key was corrected
#: is the root application's name, which no file in this tree is allowed to contain — see
#: ``tests/test_no_contamination.py``. Both live stores were migrated off it by hand and a
#: read since confirms both now carry the value above, so the branch would guard a condition
#: that no longer exists while embedding a banned identifier to do it. A store still carrying
#: the old value is refused, with its actual owner named in the message; taking the value from
#: the environment instead would make it *less* identified, not more, because then any string
#: at all could be declared legacy and the ownership check would be optional.


class Refused(RuntimeError):
    """Raised when the service did not end up in the state this script just asked for."""


@dataclass(frozen=True)
class Plan:
    """What to do about a store, decided without touching anything.

    Split out from ``main`` so the refusal cases are reachable in a test. The whole point of
    the guards below is the paths where *nothing* happens, and a guard whose only exercise is
    a live run against the one store that passes it has never been shown to work.
    """

    action: str  # "create" | "noop" | "refuse"
    metadata: dict[str, Any]
    reason: str


def plan(existing: Mapping[str, Any] | None, *, name: str) -> Plan:
    """Decide what, if anything, to do about ``existing``.

    Selecting a store by name alone was the defect this replaces. The name comes from
    ``AC_MEMORY_STORE_NAME``, which is configuration — point it at a neighbouring workload's
    store in a shared project and the old code would have rewritten that store's metadata,
    because the only question it asked was whether the metadata differed from ours. A store
    is ours if it *says* it is ours, and that is three checks, not one: the object examined
    must be the object addressed, and its metadata must name both our solution and our owner.

    Nothing this function returns writes to an existing store. That is what preserves metadata
    some other tool set: ``update(metadata=...)`` replaces the whole dict, so the only handling
    of keys this script did not set that cannot lose them is to make no call at all.
    """
    if existing is None:
        return Plan("create", dict(METADATA), f"no store named {name!r}")

    # Target identity. ``list`` is filtered on the name before this is called, but the one
    # call below that mutates is addressed BY NAME, so the object examined and the object
    # written have to be shown to be the same one rather than assumed to be.
    found = str(existing.get("name") or "")
    if found != name:
        return Plan("refuse", {}, f"target mismatch: examined {found!r}, asked for {name!r}")

    current = dict(existing.get("metadata") or {})
    owner = str(current.get("owner") or "")
    solution = str(current.get("solution") or "")

    if not owner or not solution:
        return Plan(
            "refuse", {},
            f"unowned: {name!r} carries metadata {current!r}, which names no owner and "
            f"solution. An object that cannot prove it is ours is not ours to write to.",
        )
    if solution != SOLUTION:
        return Plan("refuse", {},
                    f"foreign solution: {name!r} belongs to {solution!r}, not {SOLUTION!r}")
    if owner != OWNER:
        return Plan("refuse", {},
                    f"foreign owner: {name!r} belongs to {owner!r}, not {OWNER!r}")

    # Reached only when both keys this script sets already hold the values it would set, so
    # there is nothing left for it to change. ``current`` is returned rather than ``METADATA``
    # because it is what the store actually carries, extra keys and all.
    return Plan("noop", current, "metadata already correct")


def _find(client: Any, name: str) -> dict[str, Any] | None:
    """Listing rather than get-by-name: ``get`` takes the service-assigned id, which we do
    not have on a first run, and the name is what ``azure.yaml`` pins."""
    return next((s for s in client.beta.memory_stores.list() if s.get("name") == name), None)


def _identity(value: Any, *, what: str) -> str:
    """The id a deployment is about to be wired to, or a refusal.

    ``str(value or "")`` is what stood at each of these call sites, and it has no failure
    mode. A missing key, an explicit ``None``, an empty string and an integer all come out
    of it as something printable; one of them comes out as the literal ``"None"``. Every
    one of those then flows through :func:`_emit` into ``AC_MEMORY_STORE_ID``, which is the
    value the deployment reads — so the shape of the bug is a container app pointed at no
    store at all, reported on the way out as a success with an exit code of zero.

    Worse, an empty id also disabled the check that would have caught it: the read-back
    compared ids only ``if created_id and got_id``, so the one case where the service did
    not tell us what it made was the case where we stopped asking whether the name now
    resolves to it.

    An id is a non-empty string or it is not an id. Nothing is converted here and nothing
    is defaulted; a value that is not one raises, which both fails the run non-zero and
    keeps ``_emit`` from ever being reached.
    """
    if not isinstance(value, str) or not value.strip():
        raise Refused(f"{what} is not a usable object id: {value!r}")
    return value


def _verify_created(client: Any, name: str, created_id: str) -> None:
    """Prove the store the service reported creating is the one now serving this name.

    ``create`` returning an object says the request was accepted. It does not say that a
    later read resolves this name to that object, and in a shared project the name is not
    reserved to us — a create racing another one would leave this script printing an id that
    nothing else will ever hand back, and ``_emit`` would wire the deployment to it.

    So the name is resolved again and asked the same three questions ``plan`` asks, this time
    of the service rather than of our intent: that a store by this name exists, that it is the
    object just created rather than a second one sharing the name, and that it carries what
    was sent. The fourth is idempotence — re-planning against what the service now holds has
    to come back ``noop``, or the next run does something, and "idempotent" is a claim in a
    docstring rather than a property.

    Both ids go through :func:`_identity` first, and the comparison that follows is
    unconditional. It used to be guarded by ``if created_id and got_id``, which inverted the
    whole point: an id the service did not give us is not a reason to skip the check, it is
    the strongest reason to make it.

    Nothing here deletes anything. By the time this runs a store exists, and a store this
    function has just declined to identify is also a store it cannot show to be ours to
    remove — so a failure leaves the object in place and says so, for a person to look at.
    """
    created = _identity(created_id, what="the id the create call returned")
    after = _find(client, name)
    if after is None:
        raise Refused(f"read-back found no store named {name!r} after the create")
    got_id = _identity(after.get("id"), what=f"the id the read-back of {name!r} returned")
    if got_id != created:
        raise Refused(
            f"read-back resolves {name!r} to a different object: "
            f"id {created!r} -> {got_id!r}"
        )
    got = dict(after.get("metadata") or {})
    if got != dict(METADATA):
        raise Refused(f"read-back metadata is not what was sent: {got!r} != {dict(METADATA)!r}")
    again = plan(after, name=name)
    if again.action != "noop":
        raise Refused(f"not idempotent: a repeat run would {again.action} — {again.reason}")


def main() -> int:
    endpoint = os.environ.get("FOUNDRY_PROJECT_ENDPOINT", "").strip()
    if not endpoint:
        print("FOUNDRY_PROJECT_ENDPOINT is not set — nothing to do.", file=sys.stderr)
        return 2

    name = os.environ.get("AC_MEMORY_STORE_NAME", "ac-travel-memory").strip()
    chat = os.environ.get("AC_MEMORY_CHAT_DEPLOYMENT", "gpt-5.4").strip()
    embedding = os.environ.get("AC_MEMORY_EMBEDDING_DEPLOYMENT", "text-embedding-3-small").strip()

    client = AIProjectClient(endpoint=endpoint, credential=DefaultAzureCredential())
    try:
        return _provision(client, name=name, chat=chat, embedding=embedding)
    except Refused as exc:
        # Caught here rather than at the bottom of the module so that the exit code is a
        # property of this function, which is the thing a test can drive. A refusal that
        # only becomes non-zero inside ``if __name__ == "__main__"`` is a refusal no test
        # of the entry point has ever actually seen.
        print(f"the store did not end up in the requested state: {exc}", file=sys.stderr)
        return 4


def _provision(client: Any, *, name: str, chat: str, embedding: str) -> int:
    existing = _find(client, name)
    decision = plan(existing, name=name)

    if decision.action == "refuse":
        # Nothing is written, including ``_emit``: handing an id back to azd for a store we
        # just declined to claim would wire the deployment to somebody else's object.
        print(f"refusing to touch memory store '{name}': {decision.reason}", file=sys.stderr)
        return 3

    if decision.action == "noop":
        # Left exactly as found, down to metadata keys this script did not set: ``update``
        # replaces the whole dict, so not calling it is what preserves them. The id is
        # still checked, because "left alone" ends with handing that id to the deployment.
        store_id = _identity(
            (existing or {}).get("id"), what=f"the id the existing store {name!r} carries"
        )
        print(f"memory store '{name}' already exists (id {store_id}) — left alone")
        _emit(name, store_id)
        return 0

    store = client.beta.memory_stores.create(
        name=name,
        description=(
            "Travel Concierge working memory: conversation summary and observed traveller "
            "profile. Declared preferences live in the Cosmos profiles container, not here."
        ),
        definition=MemoryStoreDefaultDefinition(
            chat_model=chat,
            embedding_model=embedding,
            options=MemoryStoreDefaultOptions(
                user_profile_enabled=True,
                user_profile_details=USER_PROFILE_DETAILS,
                chat_summary_enabled=True,
                # Off, deliberately, and this is the one option here chosen on evidence
                # rather than on intent. Procedural memory stores *instructions addressed
                # to the assistant*. Left unset it is on by service default, and a probe
                # of the live store caught it writing one: a conversation that mentioned a
                # shellfish allergy in passing produced a durable rule saying not to retain
                # allergies — which contradicts ``USER_PROFILE_DETAILS`` above, where
                # "dietary needs" is explicitly permitted. A model-authored standing
                # instruction that overrides this project's own stated policy is not a
                # feature we want, and for an allergy the failure direction is a meal
                # suggestion that forgets it.
                #
                # It matters more than a preference because of where the content lands:
                # the provider injects every retrieved memory's text into the prompt as a
                # *user-role message* with no filter by kind, and the service's retrieval
                # call takes no kind parameter, so nothing downstream can separate a
                # remembered fact from a remembered instruction. Disabling extraction is
                # the only place the distinction can still be made.
                #
                # This reaches new stores only. ``update`` accepts description and metadata
                # alone, so the two already-created stores keep procedural extraction until
                # they are recreated, and recreating one destroys every memory in it.
                procedural_memory_enabled=False,
            ),
        ),
        metadata=METADATA,
    )
    # Said before anything below can refuse, because from here on an object exists. Whatever
    # goes wrong next, this script does not delete it, recreate it or adopt it — it reports
    # and stops, and the operator decides what the store it can see is.
    print(f"created memory store '{name}'")
    store_id = _identity(store.get("id"), what="the id the create call returned")
    print(f"  id {store_id}")
    _verify_created(client, name, store_id)
    print("  read-back resolves the name to that object, carrying our metadata")
    print(f"  chat model      {chat}")
    print(f"  embedding model {embedding}")
    _emit(name, store_id)
    return 0


def _emit(name: str, store_id: str) -> None:
    """Hand the id back to azd when we are running as a hook.

    ``azd env set`` is not available here, so the values go to stdout in the shape the
    hook reads. Harmless when run by hand.

    Every caller reaches this having put its id through :func:`_identity` first, so the
    file never receives an empty or invented ``AC_MEMORY_STORE_ID``. The check is left at
    the call sites rather than repeated here on purpose: this function is the last step of
    a successful run, and a refusal has to happen before the work, not at the point of
    writing it down.
    """
    out = os.environ.get("AZD_OUTPUT_FILE", "").strip()
    if not out:
        return
    with open(out, "a", encoding="utf-8") as fh:
        fh.write(f"AC_MEMORY_STORE_NAME={name}\n")
        fh.write(f"AC_MEMORY_STORE_ID={store_id}\n")


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ResourceNotFoundError as exc:  # pragma: no cover — surfaced, not swallowed
        print(f"project or deployment not found: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    # ``Refused`` is deliberately not handled here. ``main`` returns 4 for it instead, so
    # that the exit code for a refusal is reachable from a test rather than only from a
    # shell.
