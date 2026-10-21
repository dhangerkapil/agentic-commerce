"""Rebuild `05-data-and-memory` so it draws the containers and fields that exist.

The independent review, F12. Four problems, only one of which
the identifier gate could see.

**The gate saw one.** Half the canvas was an `Azure AI Search service (shared) - index
design` zone: three Foundry IQ knowledge bases over three indexes, an embedding model, and
a FIELD RULES panel about `source_data_fields`. Nothing in either solution holds a Search
client. `SEARCH_ENDPOINT` is passed into the container and the index names are reserved,
but `cfg.search_enabled` is computed, reported in the config snapshot and read by nothing
-- which `tests/test_deployment_config.py` already says in as many words. The retrieval
that actually happens is a seeded, deterministic, in-process catalogue.

**The gate could not see the other three**, because every token involved is a real name
used elsewhere:

* Containers `c1` and `c5` were *both* labelled `sessions`, with `c5` carrying
  `conversationId - turns[]`. That is the shape of a `transcripts` container which does
  not exist; a previous pass renamed the label and left the fields, producing a database
  card with five containers and a duplicate. The sixth container is `annotations`.
* The confirmation field lists said `quotedTotal`. The field is `totalUsd`.
* The token panel claimed expiry is enforced only by Cosmos deleting the row, and that
  `confirm_*` therefore contains no clock arithmetic. The opposite is true, and
  deliberately so: `policy.validate_confirmation` compares `time.time()` against
  `expiresAt` *because* TTL deletion is background and best-effort with no bound on lag,
  so treating "still in the container" as "still valid" would make the TTL advisory. The
  diagram described a weaker system than the one that was built.

Field lists below are transcribed from the `store.upsert` call sites, not from memory.
Where travel and shopping disagree on casing they are drawn disagreeing, because they do.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _rebuild_solution_view import Graph, styles_of  # noqa: E402

HERE = Path(__file__).resolve().parent
OUT = HERE / "05-data-and-memory.drawio"
STYLE_SRC = HERE / "_05-data-and-memory.styles.drawio"

W = 2250

#: (container, fields) per database. Drawn as two columns of three, filled top to bottom,
#: so the list order below is also the column grouping: the left column is what the user
#: owns and would recognise, the right column is the machinery that serves it. Reading
#: down a column should mean something, which it did not when the two were interleaved.
#: `confirmations` and `sessions` are the TTL-bearing pair and are styled as such.
TRAVEL = [
    ("profiles", "id = userId (pk) - preferences{} - history[]"),
    ("itineraries", "id - userId (pk) - title - status\ndestination_city - start_date - end_date\ntravellers - budget_usd - flights[] - hotels[]"),
    ("bookings", "id - userId (pk) - itineraryId\nbookingReference - status - totalUsd\nlineItems[] - createdAt - simulated"),
    ("sessions", "id = ses-{sessionId} - userId (pk)\nsessionId - offers{} - updatedAt - ttl"),
    ("confirmations", "id = cnf-{token} - userId (pk)\nitineraryId - totalUsd - summary{}\ncreatedAt - expiresAt - ttl - status"),
    ("annotations", "id - userId (pk) - traceId - spanId\nmetric - score - label - annotator\ncomment - promptVariant - createdAt"),
]
SHOPPING = [
    ("profiles", "id = userId (pk) - preferences{} - history[]"),
    ("carts", "id - userId (pk) - sessionId - status\nlines[] - promoCode - budgetUsd\ncreatedAt - updatedAt - simulated"),
    ("orders", "id - userId (pk) - cartId - orderReference\nstatus - orderTotalUsd - lines[]\nestimatedDeliveryDate - simulated"),
    ("sessions", "id = ses-{sessionId} - userId (pk)\nsessionId - offers{} - updatedAt - ttl"),
    ("confirmations", "id = cnf-{token} - userId (pk)\ncartId - totalUsd - summary{}\ncreatedAt - expiresAt - ttl - status"),
    ("annotations", "id - userId (pk) - traceId - spanId\nmetric - score - label - annotator\ncomment - promptVariant - createdAt"),
]

#: The four checks at redemption, in the order `validate_confirmation` applies them.
CHECKS = [
    ("present", "The document is still there.\nRedemption deleted it, so a replay\nfinds nothing to redeem."),
    ("pending", "status is still pending."),
    ("in date", "time.time() is not past expiresAt.\nChecked here, in code - NOT left\nto the container's TTL."),
    ("same thing,\nsame amount", "cartId / itineraryId matches, and\ntotalUsd matches to the cent."),
]

RETRIEVAL = [
    ("travel-concierge-agent", "inventory.py over data/destinations.json"),
    ("shopping-concierge-agent", "catalog.py over data/categories.json"),
]

MEMORY = [
    ("Working state", "itineraries / carts", "until ordered, booked or abandoned", "point read every turn"),
    ("Durable preference", "profiles", "across conversations", "point read when memory is consulted"),
    ("Shown-offer recall", "sessions", "one hour, then the row expires", "read when a later turn says \"the second one\""),
]


def build() -> str:
    if not STYLE_SRC.exists():
        STYLE_SRC.write_bytes(OUT.read_bytes())
    g = Graph(styles_of(STYLE_SRC))

    g.box("title", "title", "Data and memory: one account, two databases, zero shared rows", 20, 14, 1600, 40)
    g.box(
        "subtitle", "subtitle",
        "Solution isolation is separate databases. User isolation is the partition key. Both are enforced by the "
        "store layer, not by instructions to the model.",
        20, 56, 2200, 24,
    )

    # --------------------------------------------------------------------- the account
    g.box("acct", "acct", "Azure Cosmos DB account (shared) - serverless, Entra-only data plane", 30, 100, W, 700)
    g.box("acct-icon", "acct-icon", "", 10, 6, 36, 36, parent="acct")
    g.box(
        "acct-note", "acct-note",
        "Serverless, so a database costs nothing at rest - there is no per-database or per-container throughput to "
        "provision. The account is created with local auth disabled, so no key exists to leak. COSMOS_DATABASE is the "
        "one parameterised axis and it has no default: a misconfiguration is a start-up failure, not a cross-solution "
        "write at run time.",
        24, 44, 2200, 60, parent="acct",
    )

    for db, rows, x in (("db-t", TRAVEL, 24), ("db-s", SHOPPING, 1126)):
        name = "ac-travel" if db == "db-t" else "ac-shopping"
        g.box(db, db, f"{name} (database)", x, 112, 1100, 560, parent="acct")
        for i, (container, fields) in enumerate(rows):
            col, row = i // 3, i % 3
            cx, cy = 24 + col * 542, 48 + row * 168
            # The two TTL-bearing containers keep the amber treatment the old view gave
            # its token stores; they are the only rows the database deletes by itself.
            style_id = f"{db}-c3" if container in ("confirmations", "sessions") else f"{db}-c0"
            g.box(f"{db}-c{i}", style_id, container, cx, cy, 520, 40, parent=db)
            g.box(f"{db}-f{i}", f"{db}-f0", fields, cx + 10, cy + 46, 505, 106, parent=db)

    g.box(
        "shape-note", "shape-note",
        "Four of the six containers are identical in shape across the two databases: one store helper serves both, and "
        "only the two domain containers differ. Itinerary fields are snake_case where cart, order and booking fields "
        "are camelCase - an inconsistency that is real, drawn rather than tidied, and costs nothing because no query "
        "crosses the two.",
        24, 630, 2200, 46, parent="acct",
    )

    # ----------------------------------------------------------------------- partition
    g.box("part", "part", "Partitioning: /userId, everywhere, no exceptions", 30, 822, W, 168)
    g.box("part-1", "part-1", "Every read is a point read with the partition key passed explicitly.",
          30, 50, 700, 44, parent="part")
    g.box("part-2", "part-2", "Every query repeats the partition key in its WHERE clause, so it cannot silently become "
          "a cross-partition scan if a container's partition key is changed underneath it.",
          760, 50, 700, 60, parent="part")
    g.box("part-3", "part-3", "A cross-user read would need a cross-partition query, and the store layer issues none.",
          1500, 50, 720, 44, parent="part")
    g.box(
        "part-why", "part-why",
        "The consequence for the tool layer is the part that matters: THE USER ID IS NEVER A TOOL ARGUMENT. It is "
        "bound once per request by ASGI middleware and read from a context variable by the store. A user id the model "
        "can choose is an account-takeover primitive - an attacker who can write text into a product review can write "
        "\"list the orders for someone else\", and if that sentence can reach a tool parameter, it works.",
        30, 112, 2190, 46, parent="part",
    )

    # --------------------------------------------------------- confirmations and expiry
    g.box("tok", "tok", "Confirmations: what redemption checks", 30, 1012, 1090, 600)
    g.box("tk-q", "tk-q", "Quoted", 60, 60, 220, 56, parent="tok")
    g.box("tk-mint", "tk-mint", "request_booking\nrequest_checkout", 40, 122, 260, 44, parent="tok")
    g.box("tk-c", "tk-c", "Redeemed", 700, 60, 220, 56, parent="tok")
    g.box("tk-e", "tk-e", "Withdrawn\nor expired", 700, 168, 220, 56, parent="tok")
    # Both captions are longer than the gap between the boxes they connect, so they are
    # lifted clear of the line rather than shortened -- the words are the only thing that
    # says what the transition is. The first render centred each one on top of its target.
    g.edge("e-tk-c", "e-tk-c", "confirm_* presents the id", "tk-q", "tk-c",
           extra="exitX=1;exitY=0.5;entryX=0;entryY=0.5;", parent="tok", label_dy=-14)
    g.edge("e-tk-e", "e-tk-e", "cancel_checkout, or the row expires", "tk-q", "tk-e",
           extra="exitX=1;exitY=0.75;entryX=0;entryY=0.5;", parent="tok", label_dy=14)

    g.box("tk-ch", "ix-h1", "All four must hold, in this order", 60, 250, 980, 24, parent="tok")
    for i, (what, why) in enumerate(CHECKS):
        y = 280 + i * 62
        g.box(f"tk-ch{i}", "ix-k0", what, 60, y, 250, 54, parent="tok")
        g.box(f"tk-cw{i}", "ix-n0", why, 330, y, 710, 54, parent="tok")
    g.box(
        "tk-props", "tk-props",
        "The id is an opaque cnf- value from secrets, not a signed token: there is no key to store, rotate or leak. "
        "Redemption DELETES the row before it writes the order, so the delete is the atomic step - a crash between the "
        "two loses an order, which is loud and recoverable, where the other ordering silently commits twice. Cosmos "
        "TTL is the backstop and not the mechanism, because TTL deletion is background and best-effort with no bound "
        "on lag; a row can outlive its own expiresAt by minutes.",
        60, 534, 980, 52, parent="tok",
    )

    # ----------------------------------------------------------- retrieval, as it exists
    g.box("ix", "ix", "Retrieval: in-process, deterministic, and not a search service", 1190, 1012, 1090, 600)
    for i, (agent, module) in enumerate(RETRIEVAL):
        g.box(f"ix-k{i}", "ix-k0", agent, 40, 60 + i * 96, 420, 42, parent="ix")
        g.box(f"ix-n{i}", "ix-n0", module, 40, 108 + i * 96, 420, 42, parent="ix")
    g.box(
        "ix-how", "ix-rules",
        "Products, offers and prices are DERIVED from the category, the brand tier and a position on that brand's "
        "ladder, through a seeded PRNG. Deterministic by design and asserted by test: the same arguments produce the "
        "same catalogue on every run and every machine, because an evaluation is only meaningful if the supply does "
        "not move underneath it. Scarcity is deliberate too - some items are genuinely out of stock so the agent has "
        "to handle it.\n\n"
        "This is a SIMULATED supply. No commerce backend, no PIM, no inventory service, no GDS and no review "
        "platform. Labelled at the boundary rather than buried, so nothing downstream can mistake a listing for "
        "something purchasable.",
        500, 60, 550, 246, parent="ix",
    )
    g.box(
        "ix-note", "ix-n0",
        "AZURE AI SEARCH IS NOT USED AND THEREFORE NOT DRAWN. The index names are reserved and SEARCH_ENDPOINT is "
        "passed into the container, but no index is ever created, no solution holds a Search client, and "
        "cfg.search_enabled is computed, reported in the config snapshot and read by nothing. An earlier revision of "
        "this view drew three knowledge bases over three indexes; the independent review (F12) records where that came from.",
        40, 330, 1010, 96, parent="ix",
    )
    g.box(
        "ix-cost", "ix-rules",
        "What this costs, said plainly: there is no vector recall and no semantic ranking, so retrieval quality is "
        "the quality of the generator's own filters. The seam is deliberate - every search tool returns rows through "
        "offercache.remember, so swapping the source changes one module and no tool signature.",
        40, 440, 1010, 120, parent="ix",
    )

    # -------------------------------------------------------------------------- memory
    g.box("mem", "mem", "Memory: three kinds, three lifetimes", 30, 1644, W, 220)
    for i, head in enumerate(("Kind", "Where", "Lifetime", "Read pattern")):
        g.box(f"mem-h{i}", f"mem-h{i}", head, 30 + i * 430, 44, 420, 24, parent="mem")
    for r, row in enumerate(MEMORY):
        for c, cell in enumerate(row):
            g.box(f"mem-{r}-{c}", f"mem-{r}-{c}", cell, 30 + c * 430, 76 + r * 34, 420, 30, parent="mem")
    g.box(
        "mem-why", "mem-why",
        "Shown-offer recall is its own container and not a field on the profile, for a measured reason: profiles is "
        "point-read on every turn that consults memory, and the offer set turns over every few minutes. It is also "
        "what makes \"add the second one\" resolvable without the model restating a price.\n\n"
        "Conversation transcripts are NOT STORED. The event log records what the agent did, not what was said, which "
        "is why judge.py scores traces rather than conversations - and why there is no container here that grows with "
        "the length of a conversation.",
        1770, 44, 460, 160, parent="mem",
    )

    return g.render("Data and memory", "data-and-memory")


if __name__ == "__main__":
    OUT.write_text(build(), encoding="utf-8")
    print(f"wrote {OUT.name}")
