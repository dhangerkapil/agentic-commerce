# Presentations

**25 slides, 16:9.** Read the
[slide text](agentic-commerce-on-microsoft-foundry.txt) or inspect the
[generator](build_deck.py).

> **Private transfer note (2026-10-21):** the existing PowerPoint binary is
> rights-managed/encrypted and is deliberately not included in the Git export.
> The user approved this omission. The generator, layout helpers and readable
> slide text are included; no protection was removed. The generation/checking
> instructions below describe locally generated output, not an included or
> freshly validated deck. See the [handoff](../docs/AGENT-HANDOFF.md).

A walkthrough of both solutions: what was built, the architecture, the agentic
lifecycle, the measured optimization result and its cost, the evaluation finding that
changed how every table in the project is read, and what an independent review of the
architecture actually turned up.

---

## The deck is generated, not hand-built

```bash
python build_deck.py     # writes the .pptx
python check_deck.py     # validates it
```

Requires `python-pptx` and `Pillow`.

A slide typed by hand drifts from the implementation the moment the implementation
changes, and nobody re-reads a deck looking for that. So every figure on every slide is
either read out of `../architectures/img/` at build time or was verified against the
source before it was written into `build_deck.py`, with the file and line it came from in
a comment above it.

The eleven architecture diagrams are the **same exports the documentation uses** — not
redrawn, not re-styled, not simplified for the audience. The spec's requirement that
*"architecture in the deck must match the actual implementation"* is met by construction
rather than by review: there is no second source for a diagram to drift from.

### The `.pdf` is a handout, and its diagrams are not the high-resolution ones

`.pptx` embeds each export at source resolution — around 7000 px across, which is why the
deck is 37 MB. PowerPoint's PDF exporter downsamples them on the way out: measured, the
widest embedded picture lands at 1699 px, so a full-width figure slide is roughly 138 dpi
and a split-layout one roughly 193. Exporting with `ppFixedFormatIntentPrint` instead of
the default was tried and measured too — 3,005,936 bytes against 2,974,280, the same
payload in a different container — so the intent flag does not change this.

That is fine for reading on a screen, and it is the wrong file to zoom into. **The
full-resolution views are [`../architectures/img/`](../architectures/img/)** — PNG at
export resolution, and SVG beside each one, which is what the documentation links and
what to use in any other deck.

## What `check_deck.py` enforces

| Check | Why it exists |
|---|---|
| No tenant identifier on any slide | Account, project, resource-group, registry, Search, Cosmos and subscription identifiers. The needles are **derived from the repository-root `.env` at run time**, never written down — see below. |
| The text sidecar is current — by content **and** by timestamp | `build_deck.py` writes every slide's text to `.txt` beside the deck. That file, not the `.pptx`, is what the two test suites scan. If it drifts, the suites are checking a deck that no longer exists. The timestamp half exists because this checker once reported clean on a deck both suites rejected — see below. |
| Every embedded picture is byte-identical to its export | A deck is a copy, and a copy goes stale silently — the slide keeps showing a diagram the `.drawio` source no longer produces, and nothing says so. |
| The deck is newer than the generator and every export | If either changed after the `.pptx` was written, the `.pptx` describes a state that no longer exists. |

Each arm is verified to fail rather than assumed to: touching `build_deck.py` exits `1`;
moving the sidecar aside exits `1`; `touch`ing the `.pptx` exits `1` naming the sidecar;
substituting a needle that *is* on a slide reports all six slides carrying it.

### The arm that was missing, and how it was found

Re-exporting the `.pdf` opened the `.pptx` through PowerPoint COM. Even with
`ReadOnly=True, WithWindow=False` that bumps the deck's mtime — not a word changed, so
every text block still matched the sidecar and **this checker reported clean**. Both test
suites failed, because `test_the_deck_is_scanned_through_its_text_sidecar` compares the
two timestamps rather than the two contents.

A fast local check that passes what the full suites reject is worse than no fast check,
because it is the one you run while iterating. So `check_deck.py` now carries the same
timestamp arm, and `_export_pdf` works on a temp copy and asserts the deck's mtime is
unchanged afterwards — fixing the cause rather than re-touching the sidecar to silence
the symptom. Recorded as **F25** in the independent review.

### Why the deck is scanned through a text file

The first version of this checker held a literal list of the names it existed to ban —
and the contamination suite failed it within minutes, naming the exact lines. **The file
written to prevent the leak was the leak.** It now reads the same `.env` the suites read
and derives the needles at run time, returning nothing on a clean clone where there is
nothing to leak.

The `.pptx` itself is excluded from the suites' scan, because a `.pptx` is a zip: the
first build reported a banned identifier at byte offset 522749, inside a compressed byte
run, which no edit to any slide could fix. Excluding a deliverable outright would have
left the deck as the one artefact nothing checked, so the sidecar exists to be scanned in
its place, and `test_the_deck_is_scanned_through_its_text_sidecar` in **both** suites
fails if it goes missing or falls behind the deck. The hole is covered, not merely opened.

## Style

Microsoft Fluent standard — white surfaces, near-black type (`#201F1E`), one accent blue
(`#0078D4`), Segoe UI. Green and red appear only on measured deltas, never as decoration.
The palette is deliberately thin because the diagrams carry the colour, and a deck that
introduces a second palette beside them reads as two decks stapled together.

## A note on the numbers

Every measured figure in the deck comes from a stored run artefact and is cited in
[`../docs/06-optimization.md`](../docs/06-optimization.md). Every **business** figure is
simulated — a generated catalogue and sandbox transactions — and is labelled as such on
the slide that carries it, not only in the appendix.

Slide 23 states plainly what is executed and observed versus what is written but not yet
deployed. That slide is not a disclaimer; it is the part of the deck most worth reading
first.
