"""Refuse a deploy whose configuration would quietly damage something.

Run this before ``azd up``. It exits non-zero, with the reason on stdout, when
``azure.yaml`` says something that Azure would accept and a human would regret.

## Why a deploy needs a gate that a test suite does not provide

Every check here is about a failure that does not look like a failure:

* **A name outside this solution's namespace.** ``create_version`` in the Foundry data
  plane upserts by agent name. Deploying ``shopping-concierge-agent`` when someone has
  typed another workload's name replaces *their* deployed agent and reports success.
  There is no error, no confirmation prompt, and no version history that says who did
  it. This is the check the whole script exists for.

* **A reserved variable in an ``env`` block.** The platform injects
  ``APPLICATIONINSIGHTS_CONNECTION_STRING`` and owns the ``FOUNDRY_`` and ``AGENT_``
  prefixes. Declaring one is rejected at deploy time with a message that names the
  variable but not the file, which sends people looking through ``.env`` files for a
  line that is in ``azure.yaml``.

* **A protocol version that disagrees with the code.** Responses 1.0.0 and 2.0.0 are
  not compatible, and the mismatch does not surface at deploy time. The version
  registers cleanly and every invocation afterwards fails.

* **A startup command that is not a real entry point.** A typo here builds, pushes and
  registers a version whose container then crash-loops. The registration has already
  happened by then, so the agent exists and is broken rather than not existing.

The common shape: Azure accepts it, the deploy goes green, and the damage is visible
only to whoever is on the other end. A check that runs before any of that is the only
place these are cheap.

## What this does not check

That the resources exist, that credentials work, or that the image builds. Those need
the network and an authenticated session; this runs offline, in a second, and is safe
to put in front of every deploy precisely because it never touches Azure.

Usage::

    python scripts/check_name_collisions.py          # exit 1 on any problem
    python scripts/check_name_collisions.py --list   # print what was checked, then exit 0
"""

from __future__ import annotations

import argparse
import re
import sys
import tomllib
from pathlib import Path

import yaml

SOLUTION_ROOT = Path(__file__).resolve().parent.parent

#: The two shapes every name this solution owns takes. Kept equal to ``config._NAMESPACES``
#: by ``tests/test_deployment_config.py`` rather than imported, because this script must
#: run in a checkout whose dependencies are not installed.
NAMESPACES = ("ac-shopping", "shopping-concierge")

#: The sibling solution. Its names appearing here is the specific contamination this
#: repository is most likely to produce, because the two trees are near-identical and
#: the second was ported from the first.
SIBLING = "travel"

#: Exact-match reserved variables, plus prefixes the platform owns wholesale.
RESERVED_EXACT = ("APPLICATIONINSIGHTS_CONNECTION_STRING",)
RESERVED_PREFIXES = ("FOUNDRY_", "AGENT_")


def _load_azure_yaml() -> dict:
    with (SOLUTION_ROOT / "azure.yaml").open(encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def _console_scripts() -> set[str]:
    with (SOLUTION_ROOT / "pyproject.toml").open("rb") as fh:
        return set(tomllib.load(fh).get("project", {}).get("scripts", {}))


def _protocol_version_in_code() -> str | None:
    """The value of ``PROTOCOL_VERSION`` in ``host.py``, read as text.

    Read rather than imported: importing ``host`` pulls in the agent framework and the
    Azure SDKs, and this script has to work in a checkout where those are not installed.
    """
    src = (SOLUTION_ROOT / "src" / "shopping_concierge" / "host.py").read_text(
        encoding="utf-8"
    )
    m = re.search(r'^PROTOCOL_VERSION\s*=\s*"([^"]+)"', src, re.MULTILINE)
    return m.group(1) if m else None


def _dockerfile_cmd(name: str) -> list[str] | None:
    """The JSON-form ``CMD`` of a Dockerfile, as a list of arguments."""
    path = SOLUTION_ROOT / name
    if not path.exists():
        return None
    m = None
    for line in path.read_text(encoding="utf-8").splitlines():
        found = re.match(r'^CMD\s+\[(.*)\]\s*$', line.strip())
        if found:
            m = found  # last CMD wins, as in Docker
    if m is None:
        return None
    return re.findall(r'"([^"]+)"', m.group(1))


def _iter_env_items(node: object):
    """Yield every ``(service, key, value)`` from every ``env`` mapping in the tree."""
    services = node.get("services", {}) if isinstance(node, dict) else {}
    for svc_name, svc in services.items():
        if not isinstance(svc, dict):
            continue
        env = svc.get("env") or {}
        if isinstance(env, dict):
            for key, value in env.items():
                yield svc_name, key, value


def problems() -> list[str]:
    """Every reason this configuration should not be deployed, as sentences."""
    found: list[str] = []
    cfg = _load_azure_yaml()
    services = cfg.get("services", {})

    # --- reserved variables ------------------------------------------------------
    for svc_name, key, _ in _iter_env_items(cfg):
        if key in RESERVED_EXACT:
            found.append(
                f"services.{svc_name}.env.{key} is injected by the platform. Listing "
                f"it here fails the deploy with an error that names the variable but "
                f"not this file. Delete the line; the container reads whatever it is "
                f"given."
            )
        for prefix in RESERVED_PREFIXES:
            if key.startswith(prefix):
                found.append(
                    f"services.{svc_name}.env.{key} uses the reserved '{prefix}' "
                    f"prefix. The platform owns it. This solution's own agent name is "
                    f"AC_AGENT_NAME for exactly this reason."
                )

    # --- names outside the namespace ---------------------------------------------
    # Only fields that become an Azure object's name are checked. Prose is not: a
    # description mentioning another product is not a collision, and flagging it would
    # train people to ignore this script.
    for svc_name, svc in services.items():
        if not isinstance(svc, dict):
            continue
        if svc.get("host") == "azure.ai.agent":
            name = svc.get("name", "")
            if not name.startswith(NAMESPACES):
                found.append(
                    f"services.{svc_name}.name is '{name}', which is outside this "
                    f"solution's namespace {NAMESPACES}. create_version upserts by "
                    f"name: deploying this would overwrite whatever agent already "
                    f"holds it, silently and without a version history."
                )
        for key, value in (svc.get("env") or {}).items():
            if key in ("COSMOS_DATABASE", "TOOLBOX_NAME", "OTEL_SERVICE_NAME") or (
                key.startswith("SEARCH_") and key.endswith("_INDEX")
            ):
                if isinstance(value, str) and not value.startswith(NAMESPACES):
                    found.append(
                        f"services.{svc_name}.env.{key} is '{value}', outside the "
                        f"namespace {NAMESPACES}. This solution's data would be "
                        f"written into another workload's store."
                    )

    # --- the sibling solution ------------------------------------------------------
    for svc_name, svc in services.items():
        if not isinstance(svc, dict):
            continue
        for key, value in (svc.get("env") or {}).items():
            if isinstance(value, str) and SIBLING in value.lower():
                found.append(
                    f"services.{svc_name}.env.{key} contains '{SIBLING}'. The two "
                    f"solutions share an estate and must not share an application "
                    f"object; this is what a bad port looks like."
                )

    # --- protocol version ----------------------------------------------------------
    code_version = _protocol_version_in_code()
    for svc_name, svc in services.items():
        if not isinstance(svc, dict) or svc.get("host") != "azure.ai.agent":
            continue
        for entry in svc.get("protocols") or []:
            if not isinstance(entry, dict) or entry.get("protocol") != "responses":
                continue
            declared = str(entry.get("version", ""))
            if code_version and declared != code_version:
                found.append(
                    f"services.{svc_name} declares responses protocol {declared} but "
                    f"host.py serves {code_version}. The version registers cleanly and "
                    f"every invocation afterwards fails."
                )

    # --- entry points --------------------------------------------------------------
    scripts = _console_scripts()
    for svc_name, svc in services.items():
        if not isinstance(svc, dict):
            continue
        cmd = svc.get("startupCommand")
        if cmd and cmd.split()[0] not in scripts:
            found.append(
                f"services.{svc_name}.startupCommand is '{cmd}', which is not a "
                f"console script in pyproject.toml ({sorted(scripts)}). The image "
                f"builds, the version registers, and the container crash-loops."
            )

    # --- the Dockerfile the agent service actually points at -------------------------
    for svc_name, svc in services.items():
        if not isinstance(svc, dict) or svc.get("host") != "azure.ai.agent":
            continue
        path = ((svc.get("docker") or {}).get("path") or "Dockerfile").lstrip("./")
        cmd_parts = _dockerfile_cmd(path)
        if cmd_parts is None:
            found.append(
                f"services.{svc_name}.docker.path is '{path}', which has no JSON-form "
                f"CMD this script can read."
            )
            continue
        startup = (svc.get("startupCommand") or "").split()
        if startup and cmd_parts != startup:
            found.append(
                f"{path} runs {cmd_parts} but services.{svc_name}.startupCommand is "
                f"{startup}. `azd ai agent run` uses the second locally and the "
                f"container uses the first, so a drift only appears in whichever of "
                f"the two you did not test."
            )

    return found


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--list",
        action="store_true",
        help="print the configuration that was checked, then exit 0",
    )
    args = parser.parse_args()

    if args.list:
        cfg = _load_azure_yaml()
        print(f"solution namespace : {NAMESPACES}")
        print(f"console scripts    : {sorted(_console_scripts())}")
        print(f"host.py protocol   : {_protocol_version_in_code()}")
        for svc_name, svc in cfg.get("services", {}).items():
            if isinstance(svc, dict):
                print(f"  {svc_name:18s} host={svc.get('host')} name={svc.get('name', '-')}")
        return 0

    found = problems()
    if not found:
        print("check_name_collisions: OK — nothing here would overwrite anything.")
        return 0

    print(f"check_name_collisions: {len(found)} problem(s). Not safe to deploy.\n")
    for i, problem in enumerate(found, 1):
        print(f"{i}. {problem}\n")
    return 1


if __name__ == "__main__":
    sys.exit(main())
