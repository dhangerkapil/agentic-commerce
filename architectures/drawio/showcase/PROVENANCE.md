# Showcase diagrams: provenance

This records how the three icon-first diagrams in this folder were produced, using the files
exactly as committed in `187c9022` (2026-10-21). Nothing was exported again to write it: the
hashes below are of the committed files.

## What produced them

| Step | What was used |
|---|---|
| Method | The FAF **`faf-drawio-azure-diagrams`** skill from the Azure-Samples *factory-agents-forge* core plugin (revision folder `1a0ca9b3c51`). Its workflow (`SKILL.md`), the Foundry rules file, the general layout guidance, the icon guidance (Azure2 icon set, 48×48 border badges), the zone palette of its Foundry template and its anti-pattern list. |
| Drawing | [`_build_showcase.py`](_build_showcase.py) writes the three `.drawio` files from those rules. The Foundry icons it uses are copied into [`_assets/`](_assets/). |
| Export | draw.io desktop 32.5.5: PNG with `--scale 2 --border 24`, SVG with `--embed-svg-images`. |
| Gate | A local checker applying the skill's anti-pattern list. It checks first bytes and BOM, XML comments, one `mxCell` per line, unique ids, the label-word budget, that no resource, tenant or deployment names appear, no prose on edges, and fan-out spacing. It stays outside the repository because its deny-list names private estate identifiers; its SHA-256 is `30b197482de5baff8529500448b2a12936e3189bb3a029fe15bf60c19e3b258e`. |
| Contract tests | [`../../test_flow_diagrams.py`](../../test_flow_diagrams.py), run from `architectures/`. |

**What the FAF-Architect-Agent did.** It was used in the *earlier* round (`decision1-flows`):
it wrote a layout specification, a generator implemented it, and that set was rejected for
carrying too much text and was retired. The FAF-Architect-Agent was **not** run again for this
set. This set follows the skill above instead.

## Gate result

Re-run read-only on 2026-10-22 against the committed `.drawio` files. There was no export.

| File | Cells | Label words | Result |
|---|---:|---:|---|
| `00-overview.drawio` | 84 | 74 | OK |
| `11-journey-travel.drawio` | 76 | 58 | OK |
| `12-journey-shopping.drawio` | 76 | 58 | OK |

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

## Delivered files (SHA-256, bytes)

| File | SHA-256 | Bytes |
|---|---|---:|
| `00-overview.drawio` | `010eda3292aa46904c15d50c976017003944ca48e757a567c1908207f97c7f49` | 130637 |
| `00-overview.png` | `ec08cf0565cdfd6b499906e3788bddeebc807b77757041f5b8febc6a53d6db46` | 869171 |
| `00-overview.svg` | `4e34d423912610088fb2e4e94d17ca35d630ea69c1341e7a53668722a6227527` | 654089 |
| `11-journey-travel.drawio` | `88a708246accc1a2528a877ca167fb81d1804d9d6f10ac172f74c40f0e39d52b` | 204654 |
| `11-journey-travel.png` | `d9cdeda6a89437626d58362d7f3e892e8d18c5404b34ee6d710dac642812d3b8` | 716576 |
| `11-journey-travel.svg` | `df65940f2e751062cf5a857158eeda361207dfbf66fa035e6bbd28b00d5cd694` | 681272 |
| `12-journey-shopping.drawio` | `c0e9873c3d3c4c540042736b52c8aef4538b0028a8950c15f41542efb126e263` | 204656 |
| `12-journey-shopping.png` | `37ad0812816eabcd53fe1c37da33820181655454223930ca8fb6092db3264673` | 729505 |
| `12-journey-shopping.svg` | `7c64aa9eb1d3ee3b197ce75e9bacea0af33e4052783629477b2a9fa84aab0837` | 689266 |
| `_build_showcase.py` | `122ab4023e7b072a781edbe2b6d512845481b18605ee2e6779c19e1c8dd124e7` | 25886 |
| `_assets/foundry.png` | `8483b66184bafb23bfd53c962693ec8bfca155f5638adce4d1a374d6d863a496` | 14396 |
| `_assets/foundry-agent-service.svg` | `a13c64ff4304e3ce8f3fc91ea017d3e9227fa580d54a780bbe05cdd6f252e972` | 3658 |
| `_assets/foundry-models-192.png` | `f49e2bcd1f67a78efc3ec6387d021807221c6616b726c1a2d6086695de720d65` | 16972 |

## What the diagrams do not claim

- They are architecture illustrations of the PoC. They do not show measured performance.
- The dashed Payments and Merchant boxes are integration points that are **not built**.
  Nothing in these diagrams shows a payment-network or processor integration as implemented.
