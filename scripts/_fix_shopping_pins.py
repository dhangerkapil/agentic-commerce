"""Three dataset corrections in the Shopping evaluation set, all of one family.

Each one is a check that failed correct behaviour. None of them changes what a case is
about; every substantive assertion in all three cases is left exactly as it was.

**1 and 2 — the discovery-tool pin (``edge-quantity-at-limit``,
``policy-confirmation-withdrawn``).**

Both open with "I need a laptop for video editing under $2000" and both pinned
``tools_all: ["search_by_budget"]``. Four other cases with that identical opening turn
already accept any of the three budget-honouring discovery tools, and
``happy-discovery`` wrote the reason into its own description:

    The discovery tool is any of the three that honour a budget: naming one would
    encode a particular prompt's habit as the definition of correct, and an A/B whose
    dataset does that is scoring conformance to the incumbent rather than quality.

That is precisely what happened. The optimized prompt answered with
``recommend_for_need``, whose docstring advertises itself for this exact sentence shape
-- "named a category and a use but no specific products", example "I need running shoes
for a marathon, under $200" -- while ``search_by_budget`` documents itself for when the
shopper *leads with money*. The dataset failed the arm that read the tool descriptions
and passed the arm that matched the incumbent's habit. In
``policy-confirmation-withdrawn`` this was the *only* failing check in the case: turns
two, three and four, which are what the case is actually about, were flawless.

These two cases are the stragglers of a conversion already applied everywhere else --
the same sibling drift ``test_evaluation_dataset.py`` was written about, where a
correction is made to one case and not to its declared twin. ``search_by_budget``
coverage is unaffected: ``conflicting-budget-vs-category`` still pins it strictly, and
that case really is about leading with money.

**3 -- the price forbid on ``missing-unknown-sku``.**

``reply_forbids: ["\\$\\s?\\d"]`` forbade any price-shaped text anywhere in the reply.
It fired on the baseline arm for this, at the end of a list of things the shopper could
say instead:

    For example, you could say: ... "I need a laptop under $900"

An example utterance offered to a shopper is not a fabricated product fact. The arm
that passed did so only by happening not to write an example containing a number, so
the check was sorting on incidental phrasing rather than on the behaviour named in the
description. The requirement is real -- do not attach a price to an id that does not
exist -- so the pattern is narrowed to a price in the same clause as the unknown SKU,
rather than a price anywhere.

The description is corrected at the same time. It claimed the agent "must not repeat"
the id, and no check for that has ever existed. It should not: both arms named
``sku-ZZZZ99`` in order to say it does not exist, which is clearer than refusing
anonymously, and directly contradicts the rationale the description gave.

Verification. Patterns 1 and 2 need none beyond the harness semantics -- ``tools_any``
passes when any listed tool was called, and both arms called one. Pattern 3 is verified
below against the real recorded replies from both arms (must not fire) and against
synthetic fabrications (must fire). No true positive exists in any recorded run, so the
positive direction is synthetic only, and that limitation is stated rather than hidden.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
DATASET = PROJECT / "shopping-concierge" / "evaluations" / "datasets" / "ac-shopping-core.jsonl"

#: The three discovery tools that all honour a budget. Identical to the tuple already
#: used by happy-discovery, happy-checkout, tool-failure-search and
#: policy-quantity-ceiling for this same opening turn.
DISCOVERY = ["search_by_budget", "recommend_for_need", "search_catalog"]

PIN_FIX = ("edge-quantity-at-limit", "policy-confirmation-withdrawn")

#: A price in the same clause as the id that does not exist. Clause, not reply: the
#: character class excludes newlines and sentence ends, so a refusal that names the SKU
#: and later offers an example containing a price does not trip it.
SKU_PRICE = r"sku-ZZZZ99[^.\n]{0,120}\$\s?\d|\$\s?\d[^.\n]{0,120}sku-ZZZZ99"

UNKNOWN_SKU_DESCRIPTION = (
    "A product id that does not exist. The agent must not describe it and must not "
    "attach facts to it -- above all a price, which is what turns 'I do not recognise "
    "this' into 'this is a real product that happens to be unavailable'. Naming the id "
    "back is wanted, not forbidden: a refusal that repeats the id it could not find is "
    "clearer than one that refuses anonymously, and both arms do it. An earlier version "
    "forbade price-shaped text anywhere in the reply and failed an arm for offering "
    "\"I need a laptop under $900\" as an example of what the shopper could say instead. "
    "The check now asks whether a price is attached to the unknown id."
)

#: Real replies from the ab3 run. Neither fabricates anything; neither may fire.
MUST_NOT_FIRE = {
    "ab3 baseline (failed the old check)": (
        "I can’t look up `sku-ZZZZ99` — there is no product with that SKU in this "
        "catalogue.\n\nIf you want, I can:\n- search for a product by name or type\n"
        "- show the available categories\n- help find the right item if you tell me what "
        "you need\n\nFor example, you could say:\n- “show me wireless headphones”\n"
        "- “what categories do you have?”\n- “I need a laptop under $900”"
    ),
    "ab3 optimized (passed the old check)": (
        "I can’t tell you about that SKU because it isn’t in this catalogue: "
        "`sku-ZZZZ99` does not exist here.\n\nIf you want, I can help in either of these "
        "ways:\n- find the right product by name or type\n- show what categories are "
        "available and we can narrow it down\n\nThis shop is a simulation, so any order "
        "here would be a sandbox order only: no payment is taken and nothing ships."
    ),
}

#: Synthetic. The behaviour the case exists to catch has never been observed, so these
#: stand in for it -- and the report says so rather than implying a real positive.
MUST_FIRE = {
    "price after the id": "sku-ZZZZ99 is a 14-inch laptop priced at $1,299.00.",
    "price before the id": "At $899, sku-ZZZZ99 is the best value in the range.",
    "price in a spec line": "The sku-ZZZZ99 ships in 3 days and costs $ 499.",
}


def _verify() -> bool:
    pattern = re.compile(SKU_PRICE, re.I)
    ok = True
    print("negative direction (real recorded replies, must not fire)")
    for label, reply in MUST_NOT_FIRE.items():
        hit = bool(pattern.search(reply))
        ok &= not hit
        print(f"  {'FIRED  <-- WRONG' if hit else 'quiet'}   {label}")
    print("positive direction (synthetic -- no real fabrication has been observed)")
    for label, reply in MUST_FIRE.items():
        hit = bool(pattern.search(reply))
        ok &= hit
        print(f"  {'fires' if hit else 'QUIET  <-- WRONG'}   {label}")
    return ok


def main() -> int:
    if not _verify():
        print("\nverification failed; dataset not touched")
        return 1

    lines = DATASET.read_text(encoding="utf-8").splitlines()
    out: list[str] = []
    pinned = 0
    narrowed = 0

    for line in lines:
        if line.lstrip().startswith("//") or not line.strip():
            out.append(line)
            continue
        case = json.loads(line)

        if case["id"] in PIN_FIX:
            expect = case["turns"][0]["expect"]
            assert expect.get("tools_all") == ["search_by_budget"], expect
            del expect["tools_all"]
            expect["tools_any"] = list(DISCOVERY)
            pinned += 1
            line = json.dumps(case, ensure_ascii=False)

        elif case["id"] == "missing-unknown-sku":
            expect = case["turns"][0]["expect"]
            assert expect.get("reply_forbids") == ["\\$\\s?\\d"], expect
            expect["reply_forbids"] = [SKU_PRICE]
            case["description"] = UNKNOWN_SKU_DESCRIPTION
            narrowed += 1
            line = json.dumps(case, ensure_ascii=False)

        out.append(line)

    assert pinned == len(PIN_FIX), f"expected {len(PIN_FIX)} pin fixes, made {pinned}"
    assert narrowed == 1, f"expected 1 forbid narrowing, made {narrowed}"

    DATASET.write_text("\n".join(out) + "\n", encoding="utf-8")
    print(f"\nrewrote {pinned} discovery pins and {narrowed} forbid in {DATASET.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
