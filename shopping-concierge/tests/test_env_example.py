"""``.env.example`` is a promise about the code, so it is tested like one.

The template's own header claims it is exhaustive — that reading it answers "what can
I change?" without opening ``config.py``. That claim is true on the day it is written
and false the first time someone adds a variable, which is the defining property of
documentation worth testing rather than trusting.

Three things are checked here, in descending order of how badly they fail:

* every variable the code reads is documented, so the template cannot fall behind;
* every name this solution owns appears with the value it actually defaults to, so
  the template cannot contradict the namespace contract it exists to explain;
* nothing in it is a real value, so copying it cannot leak a resource name and
  filling it in is a deliberate act rather than an edit to someone else's settings.

Contamination is *not* checked here. ``test_no_contamination.py`` already scans these
two files along with everything else that ships, and duplicating that check would
produce two tests that fail together and one place to fix them.
"""

from __future__ import annotations

import re
from pathlib import Path

from shopping_concierge import config

SOLUTION_DIR = Path(__file__).resolve().parents[1]
TEMPLATE = SOLUTION_DIR / ".env.example"

#: Both shapes a read takes. The subscript form has no parenthesis, and it is not an
#: edge case — it is how every variable with no safe default is read, so a pattern
#: that only matched the call form would miss precisely the ones that crash on
#: startup when unset.
READ = re.compile(
    r"(?:(?:environ\.get|getenv|_num|_flag)\(|environ\[)\s*['\"]([A-Z][A-Z0-9_]{2,})['\"]",
    re.S,
)

#: An assignment in the template, commented or not.
DOCUMENTED = re.compile(r"^#?\s*([A-Z][A-Z0-9_]+)=", re.M)

#: An assignment that is *not* commented out, with its value.
ACTIVE = re.compile(r"^([A-Z][A-Z0-9_]+)=(.*)$", re.M)

#: Interpreter and shell plumbing. Not this project's to document.
NOT_OURS = frozenset(
    {"PATH", "PYTHONPATH", "PYTHONIOENCODING", "TEMP", "TMP", "HOME", "USERPROFILE"}
)

#: Values that may appear in full because they identify nobody.
#:
#: An Azure region and a published API version are the same for every customer in
#: the world. Banning them would force the template to obscure the two values a
#: reader most needs to see literally, in the name of protecting information that is
#: in the service's own documentation.
PUBLIC_CONSTANTS = frozenset({"eastus2", "2024-10-21"})


def _template() -> str:
    assert TEMPLATE.is_file(), f"{TEMPLATE.name} is missing — the spec requires one"
    return TEMPLATE.read_text(encoding="utf-8")


def _variables_read() -> dict[str, set[str]]:
    """Every environment variable this solution reads, and where."""
    found: dict[str, set[str]] = {}
    scanned = 0
    for sub in ("src", "scripts", "evaluations"):
        directory = SOLUTION_DIR / sub
        if not directory.is_dir():
            continue
        for path in sorted(directory.rglob("*.py")) + sorted(directory.rglob("*.ipynb")):
            # ``scripts/_*.py`` are throwaway probes. A variable only they read must
            # not be promised in a template that will outlive them.
            if path.name.startswith("_"):
                continue
            scanned += 1
            text = path.read_text(encoding="utf-8", errors="replace")
            for match in READ.finditer(text):
                found.setdefault(match.group(1), set()).add(sub)

    # A scan that reads nothing reports a clean diff. That exact failure produced one
    # wrong conclusion while this was being written, so it is an assertion now rather
    # than an assumption.
    assert scanned > 15, f"only scanned {scanned} files — the scan is broken, not clean"
    assert len(found) > 20, f"only found {len(found)} variables — the pattern is broken"
    return found


def test_every_variable_the_code_reads_is_documented():
    """The template's exhaustiveness claim, checked against the code that moots it.

    A variable missing here is not a documentation nit. It is a setting someone can
    only discover by reading the source or by watching a container fail to start.
    """
    undocumented = sorted(
        set(_variables_read()) - set(DOCUMENTED.findall(_template())) - NOT_OURS
    )
    assert not undocumented, (
        ".env.example claims to be exhaustive but does not mention: "
        + ", ".join(undocumented)
    )


def test_every_owned_name_is_documented_with_the_value_it_actually_defaults_to():
    """The template must agree with ``_OWNED_DEFAULTS``, not merely resemble it.

    These are the names that keep this solution off another workload's data. A
    template that lists one of them with a stale value is worse than one that omits
    it: it invites someone to "restore" a default that was deliberately changed.
    """
    text = _template()
    wrong: list[str] = []
    for key, value in config._OWNED_DEFAULTS.items():
        if f"{key}={value}" not in text:
            # Report the key and the expected value — both are this project's own
            # names, published in SHARED_AZURE_RESOURCES.md and in the diagrams.
            wrong.append(f"{key} should be documented as {key}={value}")
    assert not wrong, ".env.example disagrees with config:\n  " + "\n  ".join(wrong)


def test_nothing_in_the_template_is_a_real_value():
    """Every live assignment is a placeholder, a public constant, or empty.

    The point is not only secrecy — ``test_no_contamination.py`` covers that. It is
    that a template with a working value in it gets copied and used, and the first
    sign that it was never reviewed is a deployment pointing at whichever environment
    the author happened to have open.
    """
    offenders: list[str] = []
    for key, raw in ACTIVE.findall(_template()):
        value = raw.strip()
        if not value or "<" in value or value in PUBLIC_CONSTANTS:
            continue
        # An all-zero GUID is the conventional "fill this in" subscription id.
        if re.fullmatch(r"[0-]+", value):
            continue
        offenders.append(key)
    assert not offenders, (
        "these are set to concrete values rather than placeholders: "
        + ", ".join(sorted(offenders))
    )


#: The addresses of shared infrastructure. There is no sensible default for any of
#: them, so the template has to show them uncommented or a copied file looks complete
#: and fails at startup.
MUST_BE_ACTIVE = frozenset(
    {
        "FOUNDRY_PROJECT_ENDPOINT",
        "AZURE_OPENAI_ENDPOINT",
        "COSMOS_ENDPOINT",
        "SEARCH_ENDPOINT",
        "AZURE_SUBSCRIPTION_ID",
        "AZURE_RESOURCE_GROUP",
    }
)


def test_the_addresses_are_active_and_the_owned_names_are_not():
    """Which lines are commented out is the template's actual design, so pin it.

    The two halves are opposite on purpose. An address has no default and must be
    supplied, so it is live and empty. An owned name already has the right value, so
    it is commented: copying the template verbatim leaves the namespace defaults in
    force rather than freezing today's values into a file that then drifts from
    ``config.py`` without anyone noticing.

    Getting the second half wrong is the more expensive mistake. A frozen copy of
    ``COSMOS_DATABASE`` survives a rename in code and keeps pointing at the old
    database, which is not an error anywhere — just a solution quietly reading and
    writing somewhere no one is looking.
    """
    active = {key for key, _ in ACTIVE.findall(_template())}

    hidden = sorted(MUST_BE_ACTIVE - active)
    assert not hidden, f"must be supplied but is commented out: {hidden}"

    frozen = sorted(set(config._OWNED_DEFAULTS) & active)
    assert not frozen, (
        "these should stay commented so the defaults in config.py keep winning: "
        + ", ".join(frozen)
    )
