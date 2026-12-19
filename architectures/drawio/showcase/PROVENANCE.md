# Showcase diagrams: provenance

> Commit IDs in this document name sanitized equivalents of the builds that ran; see the
> [history note](../../../README.md#history-note).

This records how the three icon-first diagrams in this folder were produced and changed.
Hashes are of the files as committed. The working copy and the blob are identical, because
the repository checks text out with LF.

## Round 1: built with the FAF skill (2026-10-21)

| Step | What was used |
|---|---|
| Method | The FAF **`faf-drawio-azure-diagrams`** skill from the Azure-Samples *factory-agents-forge* core plugin (revision folder `1a0ca9b3c51`): its workflow (`SKILL.md`), the Foundry rules file, the general layout guidance, the icon guidance (Azure2 icons, 48×48 border badges), the zone palette of its Foundry template and its anti-pattern list. |
| Drawing | [`_build_showcase.py`](_build_showcase.py) writes the three `.drawio` files. The Foundry icons it uses are copied into [`_assets/`](_assets/). |
| Export | draw.io desktop 32.5.5: PNG with `--scale 2 --border 24`, SVG with `--embed-svg-images`. |
| Originals | Copied from [`../backups/20261020-184848Z/`](../backups/20261020-184848Z/), which is left untouched. |

The FAF-Architect-Agent took part only in the *earlier*, retired `decision1-flows` round: it
wrote a layout specification. It was **not** run on this set in round 1.

## Round 2: reviewed and edited by the FAF-Architect-Agent (2026-10-22)

**Agent.** The actual **FAF-Architect-Agent** reviewed the current copies.
- Its default model (Claude Sonnet 4.6) was unavailable, so it ran on **gpt-6-astra**, the
  model the owner chose for this agent when the default was unavailable in the earlier round.
- It read the three `.drawio` files, the generator and the FAF skill's rules, viewed the three
  PNGs, and checked them against the implementation as of commit `861da65`.
- It edited **only** the data in `_build_showcase.py` (17 lines changed). It did not touch
  any `.drawio`, PNG, SVG or backup, and it ran no export.

**Its verdict, as delivered:**

| Drawing | Verdict | Reason |
|---|---|---|
| `00-overview` | CHANGE | Title over three words; dashed hosted-agent and approval connections suggested unbuilt behaviour |
| `11-journey-travel` | CHANGE | The commit label needed the consent record; title and dash meaning also needed correcting |
| `12-journey-shopping` | CHANGE | The same corrections, with the consent record shown beside the order |

**Its changes:**
- **Three-word limit:** the titles became `Trusted agentic commerce`, `Travel success path` and
  `Shopping success path`. The journeys are now explicitly the success path, so the
  reconciliation of a stopped or failed turn is not depicted.
- **Consent pending until a later approval:** `Mandate` became `Consent hold`, in both
  journeys and in the overview legend.
- **Consent record written in the same write:** `Order` became `Order + consent`, and
  `Booked` became `Booking + consent`. Both stay on the existing data node, so no separate
  write is implied.
- **Dashed means not built:**
  - Implemented zone borders, the hosted-agent link, the approval link and the
    next-message divider are now solid.
  - Both legends read `Not built` (was `integration point`).
  - The payment and merchant edges and outlines stay dashed.
- No steps, icons, connections or recovery branches were added.

**After the agent.** The owner regenerated and exported all three drawings once, since every
drawing had changed. Same export settings and the same 3717-pixel-wide output:
- The anti-pattern gate passed:

  | File | Cells | Label words | Result |
  |---|---:|---:|---|
  | `00-overview.drawio` | 84 | 72 | OK |
  | `11-journey-travel.drawio` | 76 | 59 | OK |
  | `12-journey-shopping.drawio` | 76 | 59 | OK |

- The four diagram contract tests passed, and the three PNGs were viewed after export.

**Gate script.** The checker is kept outside the repository because its deny-list names
private estate identifiers. SHA-256 `30b197482de5baff8529500448b2a12936e3189bb3a029fe15bf60c19e3b258e`.

**Originals retained.**
- `../backups/20261020-184848Z/` is unchanged.
- The pre-review showcase files remain in git history, for example at commit `861da65`.

## FAF inputs (SHA-256)

| Skill file | SHA-256 |
|---|---|
| `SKILL.md` | `c341225479d2295edea3c1aaaa5e4a083522f4ecee9730b4bbde9f8b58278175` |
| `references/agentic-foundry-architecture-diagram-rules.md` | `39105cdac45a0b7d36dbbc7505be0fcf27ee265355ec1fba53135b081b698142` |
| `references/agentic-foundry-architecture-skinny.drawio` | `7d93dffe1cc53c7c92f9a3e0ca9306132fb7fa1e92f18414f1d1dcaacd1c91bb` |
| `references/azure-diagram-general-guidance.md` | `acce21962e5de38b100d5a15d83a1f3aeaacb44fd2bbfe1837b185c174a16df6` |
| `references/azure-icons-guidance.md` | `854641fbfc635a437dfdd909ba4abac87204f4c329f11d7d7ff81e916d89401f` |
| `references/layout-antipatterns.md` | `27837df8dd2e46514faafd019e4a5e4b4cb64a26a740a0b7f9d2748c81e77e35` |
| `references/export-guidance.md` | `6a0d43e867b42d77d690f4d7abf5ce1f31db8265c00531f74d472be03f78ad45` |

## Delivered files after round 2 (SHA-256, bytes)

| File | SHA-256 | Bytes |
|---|---|---:|
| `00-overview.drawio` | `c15d468129d7bb311f86c3480a9619520b003dcce6589d46894464b152afb203` | 130614 |
| `00-overview.png` | `905fe6b1935986f324ca9fc29091ef76090e8d8678eb05f145c68a49306f75d7` | 679745 |
| `00-overview.svg` | `d277e548bd5c55cd658da9ef029bc4468965974aa0c9868b19f056641f468aa4` | 623332 |
| `11-journey-travel.drawio` | `c3afc0a2aa377a719420f63a29fafbb8e4be5eb0aca1ebe2b045649b27c2e96d` | 204646 |
| `11-journey-travel.png` | `61dde3e429e086e3c525f7a2f2364c397d981527aa0befdce69b3fb973b1ab3d` | 613860 |
| `11-journey-travel.svg` | `e21efb228698c9440bb539abcb9f5f88fde7d1e0cc185cb1c9084e1142b95d73` | 661913 |
| `12-journey-shopping.drawio` | `200680d8bbfb22a7edd3c99611a0da7630f830edef09b1b91cfa7e44bb8d9bf0` | 204647 |
| `12-journey-shopping.png` | `028473d52a892b3d3bc6de390f12081e7ca7d260be080abe0a47cd588bef45aa` | 625405 |
| `12-journey-shopping.svg` | `b7fc800086bb49a4f61ec4b58657d5d1017c2df520640463e241786707ad9a60` | 671974 |
| `_build_showcase.py` | `d939e6321b353cf1510d630a3ea594138816a64a5ec5f21ef326a986c09ee6de` | 25352 |
| `_assets/foundry.png` | `8483b66184bafb23bfd53c962693ec8bfca155f5638adce4d1a374d6d863a496` | 14396 |
| `_assets/foundry-agent-service.svg` | `a13c64ff4304e3ce8f3fc91ea017d3e9227fa580d54a780bbe05cdd6f252e972` | 3658 |
| `_assets/foundry-models-192.png` | `f49e2bcd1f67a78efc3ec6387d021807221c6616b726c1a2d6086695de720d65` | 16972 |

## What the diagrams do not claim

- They illustrate the PoC's architecture. They do not show measured performance.
- The journeys show the success path only. A stopped or failed turn is reconciled from the
  store (committed, not committed or unknown), and the diagrams do not draw that path.
- The dashed Payments and Merchant boxes are integration points that are **not built**.
  Nothing in these diagrams shows a payment-network or processor integration as implemented.
