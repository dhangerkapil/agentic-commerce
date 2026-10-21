"""What the memory-store provisioner will and will not write to.

The script creates one object in a *shared* Foundry project, and the name it acts on comes
from ``AC_MEMORY_STORE_NAME``, which is configuration. The interesting paths are therefore
the ones where it does nothing: a store belonging to another solution, a store with no
ownership metadata at all, a name that resolves to something other than what was asked for.
None of those had a test, and none of them is reachable from a live run against the one
store that passes every check.

So these drive ``plan`` directly and assert on a recording client that **zero** mutating
calls were made. A refusal that still issued the update would pass a test that only checked
the return value.

The module lives in ``scripts/`` rather than ``src/``, so it is loaded by path.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "provision_memory.py"


def _load():
    spec = importlib.util.spec_from_file_location("ac_provision_memory_travel", _SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


pm = _load()

NAME = "ac-travel-memory"
OURS = dict(pm.METADATA)


#: "the service did not include the key at all", which is a different shape from a key
#: holding ``None`` and has to be constructible here to be testable.
_ABSENT = object()


def _store(name=NAME, metadata=None, store_id="store-1"):
    store: dict = {"name": name, "metadata": metadata}
    if store_id is not _ABSENT:
        store["id"] = store_id
    return store


class RecordingClient:
    """Counts the calls that change something.

    ``updates`` is the assertion surface for every refusal test below. The script's own
    return code says what it decided; this says what it did.

    ``created`` is the object ``create`` hands back and ``serves`` is what a later ``list``
    shows, defaulting to the same thing. Keeping them separable is what makes "the service
    accepted the create and then resolved the name to something else" expressible, which is
    the case the read-back exists for.
    """

    def __init__(self, stores, *, created=None, serves=None):
        self._stores = list(stores)
        self._created = created
        self._serves = serves
        self.updates: list[tuple] = []
        self.creates: list[str] = []
        self.deletes: list[tuple] = []

    @property
    def beta(self):
        return self

    @property
    def memory_stores(self):
        return self

    def list(self):
        return list(self._stores)

    def update(self, name, *, metadata=None, **kw):
        self.updates.append((name, dict(metadata or {})))
        for s in self._stores:
            if s.get("name") == name:
                s["metadata"] = dict(metadata or {})
        return None

    def create(self, *, name, metadata=None, **kw):
        self.creates.append(name)
        self._stores.append(
            dict(self._serves if self._serves is not None else (self._created or {}))
        )
        return dict(self._created or {})

    def delete(self, *args, **kw):
        # Recorded, never expected. Every assertion on it below is that it stayed empty:
        # a store this script could not identify is not one it may tidy away.
        self.deletes.append((args, kw))
        return None


def _drive(monkeypatch, tmp_path, client):
    """Run the real entry point against ``client``, and read back what it wired up.

    ``AZD_OUTPUT_FILE`` is the spy that matters. It is the file the deployment hook reads
    to learn which store the container app talks to, so "did this run hand an id to the
    deployment" is a question about that file rather than about a return value — and the
    bug these tests cover is precisely one where the return value said success.
    """
    out = tmp_path / "azd.env"
    monkeypatch.setenv("FOUNDRY_PROJECT_ENDPOINT", "https://example.invalid/api/projects/p")
    monkeypatch.setenv("AC_MEMORY_STORE_NAME", NAME)
    monkeypatch.setenv("AZD_OUTPUT_FILE", str(out))
    monkeypatch.setattr(pm, "AIProjectClient", lambda **kw: client)
    monkeypatch.setattr(pm, "DefaultAzureCredential", lambda *a, **kw: object())

    code = pm.main()
    return code, (out.read_text(encoding="utf-8") if out.exists() else "")


# --------------------------------------------------------------------------------
# Refusals — each of these must leave the service untouched
# --------------------------------------------------------------------------------

@pytest.mark.parametrize(
    "metadata, why",
    [
        ({"solution": "shopping-concierge", "owner": pm.OWNER}, "sibling solution"),
        ({"solution": "someone-elses-thing", "owner": "another-team"}, "entirely foreign"),
        ({"solution": pm.SOLUTION, "owner": "another-team"}, "our solution name, their owner"),
    ],
)
def test_a_store_owned_by_someone_else_is_refused(metadata, why):
    """Name alone used to be the whole test. In a shared project it is not an identity.

    The third case is the one that motivates checking both keys: a neighbouring workload
    that happens to label its store with our solution string is still not ours, and an
    owner check alone or a solution check alone would let one of these through.
    """
    decision = pm.plan(_store(metadata=metadata), name=NAME)
    assert decision.action == "refuse", why
    assert decision.metadata == {}


def test_a_store_with_no_ownership_metadata_is_refused():
    """Absent metadata is not an invitation.

    This is the case that would have been easiest to get wrong in the permissive direction —
    an unlabelled store looks abandoned, and claiming it looks like tidying up. It is also
    what somebody else's store looks like before their tooling has run.
    """
    for metadata in (None, {}, {"owner": pm.OWNER}, {"solution": pm.SOLUTION}):
        decision = pm.plan(_store(metadata=metadata), name=NAME)
        assert decision.action == "refuse", metadata
        assert "unowned" in decision.reason


def test_a_store_whose_name_is_not_the_requested_one_is_refused():
    """The mutating call is addressed by name, so the object examined has to be that object."""
    decision = pm.plan(_store(name="some-other-store", metadata=OURS), name=NAME)
    assert decision.action == "refuse"
    assert "target mismatch" in decision.reason


@pytest.mark.parametrize(
    "metadata",
    [
        {"solution": "shopping-concierge", "owner": pm.OWNER},
        {"solution": pm.SOLUTION, "owner": "another-team"},
        None,
        {},
    ],
)
def test_every_refusal_issues_no_call_and_wires_nothing(metadata, monkeypatch, tmp_path):
    """The verdict above is a return value. This is the behaviour.

    ``plan`` could return ``refuse`` and ``main`` could ignore it; nothing in the tests
    above would notice, because they stop at the verdict. An earlier version of this test
    did build a recording client — and then asserted on it without ever having run
    anything through it, so the only thing it proved was that an untouched object is
    untouched. It now drives the real entry point, and checks the deployment output too:
    handing azd an id for a store we just declined to claim would wire the container app
    to somebody else's object, which is the same failure as writing to it.
    """
    client = RecordingClient([_store(metadata=metadata)])

    code, emitted = _drive(monkeypatch, tmp_path, client)

    assert code == 3, f"a refusal must exit non-zero, for metadata {metadata!r}"
    assert client.updates == [], "refused but still wrote"
    assert client.creates == []
    assert emitted == "", "refused but still handed the deployment a store"


# --------------------------------------------------------------------------------
# The cases that do act
# --------------------------------------------------------------------------------

def test_no_store_means_create():
    decision = pm.plan(None, name=NAME)
    assert decision.action == "create"
    assert decision.metadata == OURS


def test_a_store_already_carrying_our_metadata_is_left_alone():
    decision = pm.plan(_store(metadata=dict(OURS)), name=NAME)
    assert decision.action == "noop"


def test_a_store_carrying_a_superseded_owner_value_is_refused_not_adopted():
    """There is no legacy-migration branch, and this is the test that says so deliberately.

    An earlier draft had one, for the single value this project itself wrote before the owner
    key was corrected. Two things removed it. That value is the root application's name, which
    no file in this tree may contain — ``test_no_contamination`` fails the build over it — and
    both live stores were migrated off it by hand, so the branch would have guarded a condition
    that no longer exists while embedding a banned identifier to do it. Refusing is also the
    safer direction: the operator sees the actual owner in the message and decides.
    """
    for superseded in ("some-older-owner", "a-previous-name", pm.OWNER.upper()):
        decision = pm.plan(
            _store(metadata={"solution": pm.SOLUTION, "owner": superseded}), name=NAME
        )
        assert decision.action == "refuse", superseded
        assert superseded in decision.reason  # the operator is told what it actually found


def test_metadata_set_by_other_tooling_is_preserved_by_not_being_written_at_all():
    """``update(metadata=...)`` replaces the whole dict, so this is a real loss, not a theory.

    A store annotated with, say, a cost-centre tag by an estate-wide script has to come back
    out of here still annotated. The previous code sent exactly two keys and deleted the rest.
    What protects them now is that an existing store is never written to: the decision is
    ``noop`` and no mutating call is made, which is a stronger guarantee than merging.
    """
    current = {"solution": pm.SOLUTION, "owner": pm.OWNER,
               "cost-centre": "cc-1234", "created-by": "someone-elses-pipeline"}
    client = RecordingClient([_store(metadata=dict(current))])

    decision = pm.plan(pm._find(client, NAME), name=NAME)
    assert decision.action == "noop"
    assert client.updates == []
    assert pm._find(client, NAME)["metadata"] == current


def test_a_second_run_against_an_existing_store_does_nothing():
    """Idempotence asserted against the state the service reports, not against intent."""
    client = RecordingClient([_store(metadata=dict(OURS))])
    for _ in range(2):
        assert pm.plan(pm._find(client, NAME), name=NAME).action == "noop"
    assert client.updates == []


# --------------------------------------------------------------------------------
# Read-back after a create
# --------------------------------------------------------------------------------

def test_a_create_whose_result_the_service_does_not_serve_is_not_reported_as_success():
    """``create`` returning an object says the request was accepted, not that it now serves.

    Without this, the script prints an id and hands it to azd on the strength of the create
    call's own say-so. A store carrying metadata other than what was sent means something
    else answered to this name.
    """
    client = RecordingClient([_store(metadata={"solution": pm.SOLUTION, "owner": "someone-else"})])
    with pytest.raises(pm.Refused, match="not what was sent"):
        pm._verify_created(client, NAME, "store-1")


def test_a_read_back_that_resolves_the_name_to_a_different_object_is_refused():
    """Same name, different id — a create that raced another one in a shared project."""
    client = RecordingClient([_store(metadata=dict(OURS), store_id="store-2")])
    with pytest.raises(pm.Refused, match="different object"):
        pm._verify_created(client, NAME, "store-1")


def test_a_store_that_is_not_there_after_the_create_is_refused():
    client = RecordingClient([])
    with pytest.raises(pm.Refused, match="no store named"):
        pm._verify_created(client, NAME, "store-1")


def test_a_create_the_service_did_serve_verifies_and_writes_nothing():
    """The control. Without it the three above would pass against a function that always raised."""
    client = RecordingClient([_store(metadata=dict(OURS))])
    pm._verify_created(client, NAME, "store-1")
    assert client.updates == []


# --------------------------------------------------------------------------------
# The id itself
# --------------------------------------------------------------------------------
#
# Every check above is about *which object* to act on. These are about whether the thing
# the service called an id is one at all. ``str(value or "")`` stood at three call sites
# and converted every bad answer into a printable one — ``None`` most memorably, which
# became the four characters ``None`` — and then :func:`_emit` wrote the result into
# ``AC_MEMORY_STORE_ID`` and the run exited zero. The failure is a deployment wired to a
# store that does not exist, announced as a success.

BAD_IDS = [
    pytest.param(_ABSENT, id="no-id-key-at-all"),
    pytest.param(None, id="an-explicit-null"),
    pytest.param("", id="an-empty-string"),
    pytest.param("   ", id="whitespace-only"),
    pytest.param(1234, id="a-number-rather-than-a-string"),
]


@pytest.mark.parametrize("bad", BAD_IDS)
def test_an_existing_store_whose_id_is_unusable_is_refused_and_wires_nothing(
    bad, monkeypatch, tmp_path, capsys
):
    """The quietest of the three, because this path's whole job is to do nothing.

    A store that is already ours and already correct is left alone — and then its id is
    handed to the deployment, which is the one thing this path still does. If that id is
    not an id, "left alone" ends with the container app configured to talk to nothing.
    """
    client = RecordingClient([_store(metadata=dict(OURS), store_id=bad)])

    code, emitted = _drive(monkeypatch, tmp_path, client)

    assert code == 4
    assert emitted == "", "a store with no usable id must not reach the deployment"
    assert client.updates == [] and client.creates == [] and client.deletes == []
    assert "not a usable object id" in capsys.readouterr().err


@pytest.mark.parametrize("bad", BAD_IDS)
def test_a_create_whose_returned_id_is_unusable_is_refused_and_wires_nothing(
    bad, monkeypatch, tmp_path
):
    """The service accepted the create and then did not say what it made.

    This is also the case that used to disable the next check: the read-back compared ids
    only ``if created_id and got_id``, so an empty one skipped the comparison that exists
    to catch exactly this.
    """
    client = RecordingClient([], created=_store(metadata=dict(OURS), store_id=bad))

    code, emitted = _drive(monkeypatch, tmp_path, client)

    assert code == 4
    assert emitted == ""
    assert client.creates == [NAME], "the create really was attempted"
    assert client.deletes == [], "and what it made is left exactly where it is"


@pytest.mark.parametrize("bad", BAD_IDS)
def test_a_read_back_whose_id_is_unusable_is_refused_and_wires_nothing(
    bad, monkeypatch, tmp_path
):
    """Create said ``store-1``; the name now resolves to something that will not say.

    An object that cannot identify itself cannot be shown to be the one just created, so
    it is not treated as if it were.
    """
    client = RecordingClient(
        [],
        created=_store(metadata=dict(OURS), store_id="store-1"),
        serves=_store(metadata=dict(OURS), store_id=bad),
    )

    code, emitted = _drive(monkeypatch, tmp_path, client)

    assert code == 4
    assert emitted == ""
    assert client.deletes == []


def test_a_create_that_succeeded_is_reported_before_anything_can_refuse(
    monkeypatch, tmp_path, capsys
):
    """What the operator is left holding after a refusal, which is a real store.

    There is no undo here on purpose — a store this script has just declined to identify
    is also one it cannot show to be ours to delete, and deleting the wrong store in a
    shared project is worse than leaving a stray one. So the only remedy is that the
    person reading the output knows an object exists before they read why the run failed.
    """
    client = RecordingClient([], created=_store(metadata=dict(OURS), store_id=None))

    code, _ = _drive(monkeypatch, tmp_path, client)
    out = capsys.readouterr()

    assert code == 4
    assert f"created memory store '{NAME}'" in out.out
    assert "not a usable object id" in out.err
    assert client.deletes == []


def test_an_existing_store_with_a_real_id_is_wired_through(monkeypatch, tmp_path):
    """The control for the first case above: a filter that refused everything would pass it."""
    client = RecordingClient([_store(metadata=dict(OURS), store_id="store-1")])

    code, emitted = _drive(monkeypatch, tmp_path, client)

    assert code == 0
    assert f"AC_MEMORY_STORE_NAME={NAME}" in emitted
    assert "AC_MEMORY_STORE_ID=store-1" in emitted
    assert client.updates == [], "and still without writing to it"


def test_a_create_with_a_real_id_the_service_serves_is_wired_through(monkeypatch, tmp_path):
    """The control for the other two, end to end: create, read back, emit."""
    client = RecordingClient([], created=_store(metadata=dict(OURS), store_id="store-9"))

    code, emitted = _drive(monkeypatch, tmp_path, client)

    assert code == 0
    assert client.creates == [NAME]
    assert "AC_MEMORY_STORE_ID=store-9" in emitted


def test_without_a_project_endpoint_nothing_runs_at_all(monkeypatch, tmp_path):
    """The first line of the entry point, asserted because it is also the first guard."""
    out = tmp_path / "azd.env"
    monkeypatch.delenv("FOUNDRY_PROJECT_ENDPOINT", raising=False)
    monkeypatch.setenv("AZD_OUTPUT_FILE", str(out))

    assert pm.main() == 2
    assert not out.exists()
