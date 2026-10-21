"""Rebuild `04-tool-orchestration` around the tool surface that exists.

## What was wrong

The old view was titled "the line between code and configuration" and gave half the
canvas to a `Foundry Toolbox - resolved at cold start over MCP`, containing
`offers___knowledge_base_retrieve`, `catalog___knowledge_base_retrieve`,
`reviews___knowledge_base_retrieve`, `tool_search`, `call_tool`, three knowledge bases,
three Search indexes and a set of facades. None of that existed, and none of it exists
now either: every one of those names was invented.

## What was wrong with the correction

Replacing it with "there is no toolbox, no tool protocol and no plugin host" was true on
the day it was written and stopped being true the day `ac-travel-tools` and
`ac-shopping-tools` were created in Foundry, attached to the `WebIQ` connection and
published at version 2. The sentence outlived its subject by a week, and the diagram gate
could not see it: a denial names the capability it denies, so the identifier check reads
`toolbox` as a token the code supports -- which it now does -- and passes. That is what
`DENIABLE` in `check_diagrams.py` exists to catch, and this view is one of the six it
found.

The lesson is not "be careful with denials". It is that a correction is a claim with a
shelf life, and the gate has to police it the same way it polices everything else.

## What replaces it

The boundary that *is* real is a trust boundary, and it was recovered by walking the
call graph from each of the 44 tools to every `store.upsert`, `store.delete` and
`store.save_profile` call site in its package. Three tiers come out of that, and every
row below is a reachable write path rather than a judgement:

  1. returns information, persists nothing                      travel  8 / shopping  7
  2. writes the session offer cache and nothing else            travel  3 / shopping  6
  3. writes durable state, or money                             travel  9 / shopping 11

## Two corrections that nearly shipped

The first walk looked only for `store.upsert` in each tool's own body and reported the
entire cart surface as read-only, because every cart tool persists through `cart._save`.
The second walk followed helpers but not branches, and reported `view_cart` as a write,
because `cart._current` contains an upsert reachable only when the caller passes
`create=True` -- which `view_cart` does not. A diagram claiming `add_to_cart` changes
nothing, or that looking in the cart writes to it, would have been worse than no
diagram. Both were caught by checking a surprising answer against the source.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _rebuild_solution_view import Graph, styles_of  # noqa: E402

HERE = Path(__file__).resolve().parent
OUT = HERE / "04-tool-orchestration.drawio"
STYLE_SRC = HERE / "_04-tool-orchestration.styles.drawio"

W = 2250          # the full content width, matching the other wide views
LANE_W = 1090     # one solution's lane inside a tier
PILL_W, PILL_H, GAP = 340, 30, 12

TIERS = [
    dict(
        key="t1", zone="cfg", title="Tier 1 - returns information, persists nothing",
        caption=("Safe to call speculatively, safe to retry, and never needs a confirmation. A tool lands here "
                 "only if no path from it reaches store.upsert, store.delete or store.save_profile."),
        travel=["get_trip_state", "price_itinerary", "estimate_trip_cost", "compare_offers", "get_booking",
                "recall_preferences", "search_destinations", "get_destination_details"],
        shopping=["view_cart", "estimate_order_total", "get_order", "recall_preferences", "list_categories",
                  "discover_categories", "summarise_reviews"],
    ),
    dict(
        key="t2", zone="band", title="Tier 2 - writes the session offer cache, and nothing else",
        caption=("A search persists the priced items it showed, keyed by session, with a TTL. That is what makes "
                 "\"add the second one\" resolvable a turn later without the model restating a price -- which is why "
                 "add_to_cart takes a sku and a quantity and takes no price at all. The cache is its own container "
                 "and not a field on the profile, because the profile is point-read every turn and this turns over "
                 "every few minutes."),
        travel=["search_flights", "search_hotels", "search_activities"],
        shopping=["search_catalog", "search_by_budget", "get_product", "check_availability", "compare_products",
                  "recommend_for_need"],
    ),
    dict(
        key="t3", zone="code", title="Tier 3 - writes durable state, or money",
        caption=("Everything the confirmation gate, the injection defence and the transaction KPIs key on is in this "
                 "tier. request_booking and request_checkout mint a single-use token into confirmations with a TTL; "
                 "confirm_booking and confirm_checkout consume it and delete it in the same turn, so a replayed "
                 "confirmation finds nothing to redeem. Both write with simulated = true: no reservation is held, no "
                 "payment processor exists and nothing is charged."),
        travel=["create_itinerary", "add_to_itinerary", "remove_from_itinerary", "generate_day_plan", "check_budget",
                "remember_preference", "forget_preference", "request_booking", "confirm_booking"],
        shopping=["add_to_cart", "update_cart_quantity", "remove_from_cart", "clear_cart", "apply_promo_code",
                  "check_budget", "remember_preference", "forget_preference", "request_checkout", "confirm_checkout",
                  "cancel_checkout"],
    ),
]

CONTAINERS = {
    "travel": ["itineraries", "bookings", "profiles", "sessions", "confirmations", "annotations"],
    "shopping": ["carts", "orders", "profiles", "sessions", "confirmations", "annotations"],
}

# --- the half of the tool surface that is not in the image ---------------------------
#
# Read off the running system rather than off intent: the allow-list from
# `agent.py:TOOLBOX_ALLOWED_TOOLS`, the skills from each `toolbox.yaml`, the store name
# and its two models from `scripts/provision_memory.py`. The `WebIQ` connection publishes
# ten tools; three are allow-listed per solution and `WebIQ___browse` is deliberately not
# one of them in either, because a fetched page is an injection carrier and the injection
# defence skill cannot police bytes the model has already read.
PLATFORM = {
    "travel": dict(
        toolbox="ac-travel-tools",
        web=["WebIQ___web", "WebIQ___news", "WebIQ___places"],
        skills=["ac-travel-itinerary-craft", "ac-travel-budget-discipline",
                "ac-travel-booking-consent", "ac-travel-injection-defense"],
        store="ac-travel-memory",
    ),
    "shopping": dict(
        toolbox="ac-shopping-tools",
        web=["WebIQ___web", "WebIQ___news", "WebIQ___images"],
        skills=["ac-shopping-tradeoff-explainer", "ac-shopping-budget-discipline",
                "ac-shopping-checkout-consent", "ac-shopping-injection-defense"],
        store="ac-shopping-memory",
    ),
}

# White, and dashed because the contents are outside the container image. Written out
# here rather than lifted from the styles file: every zone style in that file is a solid
# tint standing for a tier, and this band is not a tier.
PLATFORM_ZONE = ("rounded=1;arcSize=4;whiteSpace=wrap;html=1;fillColor=#FFFFFF;"
                 "strokeColor=#5B8DEF;verticalAlign=top;fontStyle=1;fontSize=20;"
                 "container=1;collapsible=0;fontColor=default;dashed=1;")

COL_W, COL_GAP, PW, PH, PGAP = 342, 12, 302, 26, 6


def lane_height(count: int) -> int:
    rows = (count + 2) // 3
    return 48 + rows * (PILL_H + GAP) + 6


def build() -> str:
    if not STYLE_SRC.exists():
        STYLE_SRC.write_bytes(OUT.read_bytes())
    g = Graph(styles_of(STYLE_SRC))

    g.box("title", "title", "Tool orchestration: two surfaces, and what each call is allowed to touch", 20, 14, 1600, 40)
    g.box(
        "rule", "rule",
        "The agent has two tool surfaces, and they move on different clocks. A versioned Foundry toolbox carries web "
        "context and four skills, and changes with a publish. The 44 Python functions are compiled into the container "
        "image and change with a build, a push and a new agent version.",
        30, 62, W, 52,
    )
    g.box(
        "rule-note", "rule-note",
        "Which surface a tool sits on is a trust decision, not a packaging one. Nothing reachable through the toolbox "
        "can spend money or mutate a trip, a cart or a profile - a surface that can be re-pointed by publishing a new "
        "version is the wrong place for the one control that must not move. The 44 in-image tools are grouped below by "
        "what a call can reach, derived by walking the call graph from each tool to every store.upsert, store.delete "
        "and store.save_profile in its package. Capability labels - discovery, cart, budget, transaction, memory - are "
        "a second axis, carried in code as tools.CAPABILITY and used to score tool selection.",
        30, 122, W, 74,
    )

    # ------------------------------------------------------- the surface outside the image
    y = 210
    plat_cap = (
        "Created in the shared Foundry project and reached over MCP at run time, not baked into any layer. The web "
        "connection publishes ten tools; three are allow-listed per solution and browse is not one of them in either, "
        "because a fetched page is an injection carrier. A skill is attached by reference, so promoting one reaches a "
        "running agent without an image build, and the model pulls a body on demand with load_skill, "
        "read_skill_resource and run_skill_script. Memory extraction and retrieval belong to the platform and are "
        "scoped to one user; the durable preference profile is still written by in-image tools in Tier 3. Every object "
        "carries the ac- prefix because the Foundry project is shared with other workloads."
    )
    lane_h, col_h = 228, 176
    plat_h = 44 + 70 + lane_h + 20
    g.box("plat-zone", "", "Platform surface - versioned in Foundry, outside the container image",
          30, y, W, plat_h, style=PLATFORM_ZONE)
    g.box("plat-cap", "code-sub", plat_cap, 22, 44, W - 60, 62, parent="plat-zone")

    for side, x in (("t", 22), ("s", 22 + LANE_W + 26)):
        sol = "travel" if side == "t" else "shopping"
        p, lane = PLATFORM[sol], f"plat-{side}"
        col_style = "cfg-t" if side == "t" else "cfg-s"
        pill_style = "gt-n0" if side == "t" else "gs-n0"
        g.box(lane, "code-t" if side == "t" else "code-s", f"{sol}-concierge-agent",
              x, 114, LANE_W, lane_h, parent="plat-zone")

        cols = (
            ("tbx", "Foundry Toolbox", [f"{p['toolbox']}  -  v2 default"] + p["web"]),
            ("skl", "Skills  -  by reference", p["skills"]),
            ("mem", "Foundry Memory",
             [p["store"], "chat  gpt-5.4", "embeddings  text-embedding-3-small"]),
        )
        for ci, (key, title, pills) in enumerate(cols):
            col = f"{lane}-{key}"
            g.box(col, col_style, title, 20 + ci * (COL_W + COL_GAP), 40, COL_W, col_h, parent=lane)
            for i, name in enumerate(pills):
                g.box(f"{col}-{i}", pill_style, name, 20, 44 + i * (PH + PGAP), PW, PH, parent=col)

    y += plat_h + 24
    for tier in TIERS:
        k = tier["key"]
        lanes = max(lane_height(len(tier["travel"])), lane_height(len(tier["shopping"])))
        cap_h = 66 if k == "t1" else 86
        zone_h = 44 + cap_h + lanes + 20

        g.box(f"{k}-zone", tier["zone"], tier["title"], 30, y, W, zone_h)
        g.box(f"{k}-cap", "code-sub", tier["caption"], 22, 44, W - 60, cap_h - 8, parent=f"{k}-zone")

        for side, names, lane_style, pill_style, x in (
            ("t", tier["travel"], "code-t", "ct-n0", 22),
            ("s", tier["shopping"], "code-s", "cs-n0", 22 + LANE_W + 26),
        ):
            lane = f"{k}-{side}"
            label = "travel-concierge-agent" if side == "t" else "shopping-concierge-agent"
            g.box(lane, lane_style, f"{label}  -  {len(names)}", x, 44 + cap_h, LANE_W, lanes, parent=f"{k}-zone")
            for i, name in enumerate(names):
                col, row = i % 3, i // 3
                g.box(f"{lane}-{i}", pill_style, name,
                      20 + col * (PILL_W + GAP), 40 + row * (PILL_H + GAP), PILL_W, PILL_H, parent=lane)
        y += zone_h + 24

    # --------------------------------------------------------------- what a call reaches
    # Two rows of container pills at 34 pitch need 108, not the 96 the lane first had --
    # the second row hung 4px past the border in the raster, which is the kind of thing
    # only a render shows. The 20px gutter between the lanes is there because without it
    # the two boxes share an edge and read as one box with a divider down the middle.
    g.box("band", "pin", "What a call reaches - one Cosmos account, one database per solution", 30, y, W, 228)
    g.box("band-icon", "tgt-cosmos", "", 60, 60, 65, 52, parent="band")
    for side, x in (("travel", 170), ("shopping", 1190)):
        g.box(f"band-{side}", "code-t" if side == "travel" else "code-s",
              f"ac-{side}  -  6 containers, every one partitioned on /userId", x, 44, 1000, 112, parent="band")
        for i, name in enumerate(CONTAINERS[side]):
            g.box(f"band-{side}-{i}", "ct-n0" if side == "travel" else "cs-n0", name,
                  20 + (i % 3) * (PILL_W - 20), 44 + (i // 3) * (PILL_H + 4), PILL_W - 36, PILL_H - 4, parent=f"band-{side}")
    g.box(
        "band-note", "band-note",
        "No tool holds a Search client and no tool reaches another solution's database. sessions and confirmations "
        "carry a per-item TTL because both are worthless once stale; annotations deliberately has none, because a "
        "human's feedback on a trace outlives the trace. Nothing here stores what was said - the event log records "
        "what the agent did, which is why judge.py scores traces rather than conversations.",
        30, 176, W - 60, 44, parent="band",
    )

    return g.render("Tool orchestration", "tool-orchestration")


if __name__ == "__main__":
    OUT.write_text(build(), encoding="utf-8")
    print(f"wrote {OUT.name}")
