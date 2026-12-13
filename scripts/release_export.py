"""Export the publishable project to an isolated directory, with a checksum manifest.

This is the first half of the portability proof: producing a copy of the release that
contains *only* this project, outside the tree it was developed in, so that anything the
project silently required from its surroundings fails visibly rather than quietly working.
``release_verify.py`` is the second half and runs inside the copy.

**Which files are the release.** The list is derived from ``.gitignore`` rather than from a
hand-maintained pattern set, because ``.gitignore`` is already the publication contract and
a second copy of it would drift from the first. Git is asked for the answer through a
repository whose metadata directory lives outside the project::

    git --git-dir=<elsewhere> --work-tree=<project> init
    git --git-dir=<elsewhere> --work-tree=<project> ls-files --others --exclude-standard

With an empty index, ``--others --exclude-standard`` is every file that is not ignored,
which is exactly the set a first commit would contain. Nothing is written inside the
project: no ``.git`` directory, no object, no index entry. The temporary git directory is
removed afterwards. When the project is itself a git working tree, its own
``.git/info/exclude`` is passed with ``--exclude-from``: a temporary ``--git-dir`` would
otherwise read an empty one and publish whatever was excluded only locally. The committed
``.gitignore`` still carries every rule that matters, because ``.git/info/exclude`` does not
travel with a copy of the tree.

**The sentinel.** A synthetic ``.env`` is written one level *above* the exported root. Its
values are deliberately unmistakable and its keys deliberately include the ten shared
infrastructure keys, so that a loader which still reaches upward is caught by the values it
picks up rather than by an absence that could equally mean "nothing was there". The
verifier fails if this file is missing: a control that is not present cannot be passed.

**Secrets.** ``.env`` is ignored and therefore never enumerated, but that is a property of
a file this script reads rather than one it can assume, so the copy is checked afterwards
for any file named ``.env`` and for the one key whose value is secret. Only key *names* are
ever printed.

Usage::

    python scripts/release_export.py --dest <empty directory outside this tree>
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
#: The name the release is published under: the manifest's ``project`` field and the
#: export's subdirectory. Fixed rather than taken from ``PROJECT_ROOT.name``, because the
#: checkout's directory name is whatever the clone was called, and this repository's
#: clone is called the root application's Cosmos database. Derived from it, the manifest
#: wrote that reserved identifier into the release it describes (F17). This is the deck's
#: file name, which the contamination tests' anchored matcher reads as a different name.
RELEASE_NAME = "agentic-commerce-on-microsoft-foundry"

#: Written above the exported root. Every value is syntactically plausible and
#: semantically impossible: ``.invalid`` is reserved by RFC 2606 and can never resolve, and
#: the GUID is all-ones. A loader that reaches up gets something that looks usable and is
#: not, which is what makes the failure loud at the first call rather than at deploy time.
SENTINEL = {
    "AC_PARENT_SENTINEL": "this-file-must-never-be-read",
    "FOUNDRY_PROJECT_ENDPOINT": "https://sentinel.invalid/api/projects/sentinel",
    "AZURE_AI_PROJECT_ENDPOINT": "https://sentinel.invalid/api/projects/sentinel",
    "AZURE_OPENAI_ENDPOINT": "https://sentinel.invalid/",
    "COSMOS_ENDPOINT": "https://sentinel.invalid:443/",
    "SEARCH_ENDPOINT": "https://sentinel.invalid/",
    "AZURE_SUBSCRIPTION_ID": "11111111-1111-1111-1111-111111111111",
    "AZURE_RESOURCE_GROUP": "sentinel-rg-must-not-be-read",
    "AZURE_LOCATION": "sentinelregion",
    "APPLICATIONINSIGHTS_CONNECTION_STRING": (
        "InstrumentationKey=11111111-1111-1111-1111-111111111111;"
        "IngestionEndpoint=https://sentinel.invalid/"
    ),
    "AZURE_TRACING_GEN_AI_CONTENT_RECORDING_ENABLED": "sentinel",
    # Owned names, included precisely because they must *not* win: the loader claims each
    # of these for the solution before it reads any shared file. A copy that ends up
    # calling its database ``sentinel-db`` has lost that guarantee.
    "COSMOS_DATABASE": "sentinel-db",
    "AC_AGENT_NAME": "sentinel-agent",
    "OTEL_SERVICE_NAME": "sentinel-service",
}

#: The only key in this project whose value is secret. Checked by name; never printed.
SECRET_KEYS = ("APPLICATIONINSIGHTS_CONNECTION_STRING",)


def publishable_files(root: Path) -> list[str]:
    """Every file a first commit of ``root`` would contain, as forward-slash paths.

    ``.gitignore`` is the contract, and when ``root`` is a git working tree its
    ``.git/info/exclude`` is honoured as well. With a temporary ``--git-dir`` git reads
    the *temporary* repository's ``info/exclude`` and never the project's, so local-only
    exclusions would otherwise be silently dropped from the selection. Passed explicitly
    rather than relied on, so a copy that has lost its ``.git`` still has the committed
    rules and a working tree keeps its local ones.

    Run with ``cwd=root``: when the caller's directory is inside the work tree, git prints
    paths relative to *it*, so a run from ``shopping-concierge/`` listed ``Dockerfile``
    for ``shopping-concierge/Dockerfile`` and missed everything above it.
    """
    had_git = (root / ".git").exists()
    git_dir = Path(tempfile.mkdtemp(prefix="ac_export_git_"))
    try:
        base = ["git", "--git-dir", str(git_dir), "--work-tree", str(root)]
        subprocess.run([*base, "init", "-q"], check=True, capture_output=True, cwd=root)
        listing = [*base, "ls-files", "--others", "--exclude-standard"]
        local_exclude = root / ".git" / "info" / "exclude"
        if local_exclude.is_file():
            listing.append(f"--exclude-from={local_exclude}")
        out = subprocess.run(
            listing, check=True, capture_output=True, text=True, encoding="utf-8", cwd=root,
        )
    finally:
        shutil.rmtree(git_dir, ignore_errors=True)
    # Asserted rather than assumed: the entire reason for ``--git-dir`` is that the source
    # tree is left untouched, and a git version that ignored it would leave a repository
    # in the project being published. A ``.git`` that was already there is the project's
    # own working tree, and is not published: git never lists its own metadata directory.
    if not had_git and (root / ".git").exists():  # pragma: no cover - git ignored --git-dir
        raise SystemExit("git created a repository inside the project; refusing to export")
    return sorted(line for line in out.stdout.splitlines() if line.strip())


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def validate_destination(dest: Path, root: Path) -> None:
    """Refuse a destination that would put the copy back inside the tree it came from.

    The whole value of the export is that its surroundings are empty. A destination under
    the workspace, or under the project, proves nothing -- and a destination that already
    holds files would mix a previous run's output into this one's manifest.
    """
    dest = dest.resolve()
    workspace = root.parent.resolve()
    for forbidden, why in ((root.resolve(), "the project"), (workspace, "the workspace")):
        if dest == forbidden or forbidden in dest.parents:
            raise SystemExit(f"refusing to export into {why}: {dest}")
    if dest.exists() and any(dest.iterdir()):
        raise SystemExit(f"destination is not empty: {dest}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dest", required=True, type=Path,
                        help="empty directory outside this tree; the copy lands in a "
                             f"{RELEASE_NAME}/ subdirectory of it")
    args = parser.parse_args()

    dest = args.dest
    validate_destination(dest, PROJECT_ROOT)
    target = dest / RELEASE_NAME

    # ``reviewer/`` used to be filtered out here behind a flag, while the publication
    # decision was open. It is now settled — the review stays internal — so the exclusion
    # lives in ``.gitignore`` with the reason beside it, and this script keeps its single
    # rule: what git would commit is what ships. A second place that decides what is
    # published is a second place that can disagree with the first.
    names = publishable_files(PROJECT_ROOT)

    manifest: dict[str, dict[str, object]] = {}
    copied_bytes = 0
    for name in names:
        src = PROJECT_ROOT / name
        if not src.is_file():          # a listed path that vanished between the two steps
            raise SystemExit(f"listed but missing: {name}")
        out = target / name
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, out)      # bytes, not text: line endings must survive
        size = out.stat().st_size
        copied_bytes += size
        manifest[name] = {"bytes": size, "sha256": digest(out)}

    # The copy is checked, not trusted. `.env` is ignored by the rules above, so its
    # absence here should be a formality -- which is the reason to assert it rather than
    # to reason about it.
    strays = [n for n in manifest if Path(n).name == ".env" or Path(n).name.endswith(".pem")]
    if strays:
        shutil.rmtree(target, ignore_errors=True)
        raise SystemExit(f"secret-bearing files in the export: {strays}")
    leaked = secret_value_scan(target)
    if leaked:
        shutil.rmtree(target, ignore_errors=True)
        raise SystemExit(f"a secret key has a non-placeholder value in: {leaked}")

    sentinel_path = dest / ".env"
    sentinel_path.write_text(
        "# Synthetic. Written by scripts/release_export.py as a negative control for the\n"
        "# portability check: nothing inside the exported project may read this file.\n"
        "# Every value here is unresolvable by construction.\n"
        + "".join(f"{k}={v}\n" for k, v in SENTINEL.items()),
        encoding="utf-8",
    )

    tree = hashlib.sha256(
        "".join(f"{n}:{manifest[n]['sha256']}\n" for n in sorted(manifest)).encode()
    ).hexdigest()
    record = {
        "project": RELEASE_NAME,
        "exported_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "file_count": len(manifest),
        "total_bytes": copied_bytes,
        "tree_sha256": tree,
        "selection": (
            "git ls-files --others --exclude-standard, .gitignore as the contract"
            + (", plus .git/info/exclude"
               if (PROJECT_ROOT / ".git" / "info" / "exclude").is_file() else "")
        ),
        # Recorded relative to the manifest, not as the absolute path it was written to.
        # The manifest ships inside the export, so an absolute path here would carry the
        # build machine's home directory into the published tree — the exact leak the
        # verifier's boundary check exists to catch, smuggled in by the evidence file that
        # check reads. The sentinel is one level above the root by construction, so the
        # relative form is not an approximation.
        "sentinel_env": "../.env",
        "sentinel_keys": sorted(SENTINEL),
        # The digest, not just the key list, because the verifier has to be able to tell an
        # untouched control from one whose values were edited to something inert. A negative
        # control that can be silently emptied is not a control.
        "sentinel_sha256": hashlib.sha256(sentinel_path.read_bytes()).hexdigest(),
        "files": manifest,
    }
    (target / "release-manifest.json").write_text(
        json.dumps(record, indent=2, sort_keys=False) + "\n", encoding="utf-8"
    )

    print(f"exported   {len(manifest)} files, {copied_bytes / 1e6:.1f} MB")
    print(f"           -> {target}")
    print(f"tree       sha256 {tree}")
    print(f"sentinel   {sentinel_path} ({len(SENTINEL)} keys, all synthetic)")
    print("manifest   release-manifest.json (inside the export, not counted in it)")
    return 0


def secret_value_scan(target: Path) -> list[str]:
    """Files assigning a real-looking value to a secret key. Values are never printed.

    ``.env.example`` is expected to mention every secret key; what it must not do is give
    one a value. The test is therefore on the right-hand side, not on the key.
    """
    offenders: list[str] = []
    placeholders = ("<", "your-", "changeme", "placeholder", "${", "REPLACE")
    needles = tuple(f"{k}=".encode() for k in SECRET_KEYS)
    for path in target.rglob("*"):
        if not path.is_file():
            continue
        # Byte-level prefilter, so a 40 MB film is rejected on one substring search
        # instead of a decode. Also correct for files that are not text at all: a key
        # name that does not appear as bytes cannot appear as a decoded assignment.
        try:
            raw = path.read_bytes()
        except OSError:
            continue
        if not any(n in raw for n in needles):
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            offenders.append(str(path.relative_to(target)).replace("\\", "/"))
            continue
        for line in text.splitlines():
            for key in SECRET_KEYS:
                prefix = f"{key}="
                if not line.strip().startswith(prefix):
                    continue
                value = line.strip()[len(prefix):].strip().strip('"').strip("'")
                if value and not value.startswith(placeholders):
                    offenders.append(str(path.relative_to(target)).replace("\\", "/"))
    return sorted(set(offenders))


if __name__ == "__main__":
    sys.exit(main())
