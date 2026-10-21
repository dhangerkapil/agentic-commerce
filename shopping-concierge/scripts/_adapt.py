"""One-shot domain adaptation of the framework-shaped modules copied from Travel.

Travel and Shopping share no code at runtime — the brief requires the two solutions to
be isolated from each other — but they share *shape*: the store, the offer cache, the
telemetry sink and the tool wrapper solve the same problems and were debugged once.
Copying the proven shape and rewording the domain is the honest version of that reuse;
importing across solutions would not be.

Run once, from the solution root. Asserts on every replacement, so a pattern that has
drifted fails loudly here rather than leaving Travel's vocabulary in Shopping's source.
"""

from __future__ import annotations

import pathlib
import sys

SRC = pathlib.Path(__file__).resolve().parent.parent / "src" / "shopping_concierge"

STORE = [
    (
        "per-traveller isolation is a property of the data access layer rather than a rule the\n"
        "model is asked to respect: a prompt injection that talks the agent into reading\n"
        "someone else's itinerary has nothing to call.",
        "per-shopper isolation is a property of the data access layer rather than a rule the\n"
        "model is asked to respect: a prompt injection that talks the agent into reading\n"
        "someone else's cart has nothing to call.",
    ),
    (
        '    # One document per itinerary. Plural per traveller, so id is a generated\n'
        '    # ``itn-<hex>`` rather than the user id.\n'
        '    "itineraries": "/userId",\n'
        '    # Sandbox bookings. Written only by ``tools/booking.confirm_booking``.\n'
        '    "bookings": "/userId",\n'
        '    # Traveller preferences — the Memory/Context stage of the lifecycle. One\n'
        '    # document per traveller, id == userId, because it is point-read on every turn.\n'
        '    "profiles": "/userId",',
        '    # One document per cart. Plural per shopper — someone can be pricing a work\n'
        '    # laptop in one tab and a gift in another — so id is a generated ``crt-<hex>``\n'
        '    # rather than the user id.\n'
        '    "carts": "/userId",\n'
        '    # Sandbox orders. Written only by ``tools/checkout.confirm_checkout``.\n'
        '    "orders": "/userId",\n'
        '    # Shopper preferences — the Memory/Context stage of the lifecycle. One\n'
        '    # document per shopper, id == userId, because it is point-read on every turn.\n'
        '    "profiles": "/userId",',
    ),
    (
        '    # Single-use booking consent tokens. TTL-enabled; see ``confirmation_ttl_s``.',
        '    # Single-use checkout consent tokens. TTL-enabled; see ``confirmation_ttl_s``.',
    ),
    (
        '    """The traveller this request belongs to.\n'
        '\n'
        '    Deliberately **not** a tool argument. If the model could choose the user id,\n'
        '    "show me the itinerary for <someone else>" becomes an account-takeover primitive,\n'
        '    and it is a sentence an attacker can write into a hotel review that the agent\n'
        '    later retrieves. The value is bound by middleware from an authenticated header\n'
        '    before any tool runs.\n'
        '    """',
        '    """The shopper this request belongs to.\n'
        '\n'
        '    Deliberately **not** a tool argument. If the model could choose the user id,\n'
        '    "show me the cart for <someone else>" becomes an account-takeover primitive, and\n'
        '    it is a sentence an attacker can write into a product review — which this agent\n'
        '    retrieves and summarises as a first-class feature, so the injection path is not\n'
        '    hypothetical. The value is bound by middleware from an authenticated header\n'
        '    before any tool runs.\n'
        '    """',
    ),
    (
        "    TTL is honoured on read rather than by a sweeper thread: the only consumer is\n"
        "    the booking confirmation gate, which reads a token exactly once, so a lazy check\n"
        "    is both sufficient and easier to reason about than a background task nobody\n"
        "    remembers to stop.",
        "    TTL is honoured on read rather than by a sweeper thread: the only consumer is\n"
        "    the checkout consent gate, which reads a token exactly once, so a lazy check is\n"
        "    both sufficient and easier to reason about than a background task nobody\n"
        "    remembers to stop.",
    ),
    (
        '        The return value carries meaning: the booking gate redeems a confirmation by\n'
        '        deleting it and treats ``False`` as "someone else redeemed it first". A delete\n'
        '        that silently succeeded on a missing item would turn a double-submit into two\n'
        '        bookings.',
        '        The return value carries meaning: the checkout gate redeems a confirmation by\n'
        '        deleting it and treats ``False`` as "someone else redeemed it first". A delete\n'
        '        that silently succeeded on a missing item would turn a double-submit into two\n'
        '        orders.',
    ),
    (
        '    # trips can have this session\'s trip fall outside the page and come back as\n'
        '    # "no trip in progress" — which the planner would answer by creating a second\n'
        '    # one, silently, on top of the first.',
        '    # carts can have this session\'s cart fall outside the page and come back as\n'
        '    # "no cart in progress" — which the planner would answer by creating a second\n'
        '    # one, silently, on top of the first.',
    ),
    (
        '    and not "what was started last". The two disagree the moment a traveller returns\n'
        '    to an earlier trip, and when they disagreed here the planner edited one itinerary\n'
        '    while the UI displayed another.',
        '    and not "what was started last". The two disagree the moment a shopper returns to\n'
        '    an earlier cart, and when they disagree the planner edits one cart while the UI\n'
        '    displays another.',
    ),
    (
        'async def current_itinerary(session_id: str = "", user_id: str | None = None) -> dict[str, Any] | None:\n'
        '    """The trip this session is planning, or ``None``.\n'
        '\n'
        '    Scoped to the session and not merely to the traveller. Trips carry a ``sessionId``\n'
        '    from the moment they are created, but every read used to ignore it and take the\n'
        "    traveller's most recent trip instead — so two browser tabs shared one itinerary,\n"
        '    ``GET /api/session/{id}`` returned the same trip whichever id was asked for, and\n'
        '    in the default demo configuration, where every visitor falls back to one traveller\n'
        '    id, *all* of them did.\n'
        '\n'
        '    A draft outranks a booked trip of the same session: once a trip is booked, "add a\n'
        '    day in Girona" means a new trip, not an edit to something already paid for.\n'
        '    """\n'
        '    rows = await query_session("itineraries", session_id, user_id, limit=20)\n'
        '    if not rows:\n'
        '        return None\n'
        '    drafts = [r for r in rows if r.get("status") != "booked"]\n'
        '    return (drafts or rows)[0]',
        'async def current_cart(session_id: str = "", user_id: str | None = None) -> dict[str, Any] | None:\n'
        '    """The cart this session is building, or ``None``.\n'
        '\n'
        '    Scoped to the session and not merely to the shopper. Carts carry a ``sessionId``\n'
        '    from the moment they are created, and reading by shopper alone would mean two\n'
        '    browser tabs share one cart — so the gift being priced in one lands in the order\n'
        '    placed from the other. In the default demo configuration, where every visitor\n'
        '    falls back to one shopper id, that would be every visitor sharing one cart.\n'
        '\n'
        '    A draft outranks an ordered cart of the same session: once a cart is checked\n'
        '    out, "add the case as well" means a new cart, not an edit to something already\n'
        '    paid for.\n'
        '    """\n'
        '    rows = await query_session("carts", session_id, user_id, limit=20)\n'
        '    if not rows:\n'
        '        return None\n'
        '    drafts = [r for r in rows if r.get("status") != "ordered"]\n'
        '    return (drafts or rows)[0]',
    ),
    (
        '    """Traveller preferences. Always returns a document, never ``None``.\n'
        '\n'
        '    id == userId: one profile per traveller, point-read on every turn that consults\n'
        '    memory, so a single document makes that a point read rather than a query.\n'
        '    """',
        '    """Shopper preferences. Always returns a document, never ``None``.\n'
        '\n'
        '    id == userId: one profile per shopper, point-read on every turn that consults\n'
        '    memory, so a single document makes that a point read rather than a query.\n'
        '    """',
    ),
    ('"preferences": {},\n        "history": [],', '"preferences": {},\n        "history": [],'),
]

OFFERCACHE = [
    (
        '"""Server-side memory of every offer the traveller has been shown.',
        '"""Server-side memory of every product the shopper has been shown.',
    ),
    (
        'The obvious design for "add that flight to my trip" is a tool that takes the offer\'s\n'
        'fields — title, price, times — and writes them into the itinerary. It is also wrong,\n'
        'and wrong in a way that is invisible until it costs someone money: **it makes the\n'
        'model the source of truth for a price.** A transcription slip, a helpful rounding, or\n'
        'an injected instruction in a hotel description and the itinerary carries a number that\n'
        'no offer ever had. Everything downstream — the budget check, the confirmation total,\n'
        'the charge — inherits it.\n'
        '\n'
        'So the tools take an ``offer_id`` and nothing else. The offer body is looked up here,\n'
        'in state the model cannot write. What the model chooses is *which* offer; what that\n'
        'offer costs is not up for negotiation.',
        'The obvious design for "add that one to my cart" is a tool that takes the product\'s\n'
        'fields — title, price, quantity — and writes them into the cart. It is also wrong,\n'
        'and wrong in a way that is invisible until it costs someone money: **it makes the\n'
        'model the source of truth for a price.** A transcription slip, a helpful rounding of\n'
        '$1,299.99 to $1,300, or an injected instruction in a product description, and the\n'
        'cart carries a number no listing ever had. Everything downstream — the budget check,\n'
        'the order total, the charge — inherits it.\n'
        '\n'
        'So the tools take a ``product_id`` and nothing else. The listing body is looked up\n'
        'here, in state the model cannot write. What the model chooses is *which* product;\n'
        'what that product costs is not up for negotiation.',
    ),
    (
        'An in-process dict would be enough on one replica. It is not enough on a Container App\n'
        'that scales to two, where the turn that searches and the turn that adds can land on\n'
        'different instances, and the traveller sees "I don\'t have that offer" for an offer\n'
        'they are looking at.',
        'An in-process dict would be enough on one replica. It is not enough on a Container App\n'
        'that scales to two, where the turn that searches and the turn that adds can land on\n'
        'different instances, and the shopper is told "I don\'t have that product" about a\n'
        'product they are looking at.',
    ),
    (
        '#: Offers stay resolvable for this long. Generously longer than the booking\n'
        '#: confirmation TTL: a traveller returning to a search from twenty minutes ago should\n'
        '#: still be able to act on it, and the price is re-derived deterministically at pricing\n'
        '#: time anyway, so a stale entry cannot produce a stale charge.',
        '#: Listings stay resolvable for this long. Generously longer than the checkout\n'
        '#: consent TTL: a shopper returning to a search from twenty minutes ago should still\n'
        '#: be able to act on it, and the price is re-derived from the catalogue at pricing\n'
        '#: time anyway, so a stale entry cannot produce a stale charge.',
    ),
    (
        '#: Per-session cap. A long exploratory conversation can generate hundreds of offers;\n'
        '#: without a bound the session document grows until a Cosmos write exceeds the 2 MB\n'
        '#: item limit and every subsequent turn fails.',
        '#: Per-session cap. A long browse can generate hundreds of listings; without a bound\n'
        '#: the session document grows until a Cosmos write exceeds the 2 MB item limit and\n'
        '#: every subsequent turn fails.',
    ),
    (
        '    """Cache key. The traveller id is in it, not only the session.\n'
        '\n'
        '    Belt and braces, and the braces are the load-bearing half: a request that arrives\n'
        '    without a session header gets a derived session id (``telemetry.bind_session``),\n'
        '    and if that derivation ever changed or regressed, a session-only key would let one\n'
        "    traveller resolve another's offers on the same replica. Keying on the traveller\n"
        '    makes that impossible regardless of what the session id turns out to be.\n'
        '    """',
        '    """Cache key. The shopper id is in it, not only the session.\n'
        '\n'
        '    Belt and braces, and the braces are the load-bearing half: a request that arrives\n'
        '    without a session header gets a derived session id (``telemetry.bind_session``),\n'
        '    and if that derivation ever changed or regressed, a session-only key would let one\n'
        "    shopper resolve another's listings on the same replica. Keying on the shopper\n"
        '    makes that impossible regardless of what the session id turns out to be.\n'
        '    """',
    ),
    (
        '    """Record every offer just shown, so it can be resolved by id later."""',
        '    """Record every listing just shown, so it can be resolved by id later."""',
    ),
    (
        '        offer_id = str(offer.get("offer_id", ""))',
        '        offer_id = str(offer.get("product_id", ""))',
    ),
    (
        '    """Look up one offer the traveller has been shown in this session.\n'
        '\n'
        '    Returns ``None`` for an id that was never offered — which is the case worth\n'
        '    catching: a model that hallucinates an offer id gets a clean miss here rather than\n'
        '    a plausible-looking itinerary line.\n'
        '    """',
        '    """Look up one listing the shopper has been shown in this session.\n'
        '\n'
        '    Returns ``None`` for an id that was never shown — which is the case worth\n'
        '    catching: a model that invents a plausible-looking SKU gets a clean miss here\n'
        '    rather than a cart line for a product that does not exist.\n'
        '    """',
    ),
    (
        '    # Cold replica, or evicted. Rehydrate the whole session rather than one offer:\n'
        '    # the read costs the same and the next few lookups in this turn then hit locally.\n'
        '    # The read is partitioned on the traveller, so a session document belonging to\n'
        '    # anyone else is not reachable from here even if its id were known.',
        '    # Cold replica, or evicted. Rehydrate the whole session rather than one listing:\n'
        '    # the read costs the same and the next few lookups in this turn then hit locally.\n'
        '    # The read is partitioned on the shopper, so a session document belonging to\n'
        '    # anyone else is not reachable from here even if its id were known.',
    ),
    (
        '    """Everything offered in this session, newest first. Used by the UI and by KPIs."""',
        '    """Everything shown in this session, newest first. Used by the UI and by KPIs."""',
    ),
    (
        '    Failures here are logged and swallowed. A persistence problem must not fail the\n'
        '    search the traveller asked for — the in-process copy still serves this replica, and\n'
        '    the degradation (an add landing on a cold replica fails with "search again") is\n'
        '    recoverable, whereas a failed search is not.',
        '    Failures here are logged and swallowed. A persistence problem must not fail the\n'
        '    search the shopper asked for — the in-process copy still serves this replica, and\n'
        '    the degradation (an add landing on a cold replica fails with "search again") is\n'
        '    recoverable, whereas a failed search is not.',
    ),
    ('offer_cache_persist_failed', 'product_cache_persist_failed'),
]

TOOLS_INIT = [
    ('Tools are registered with :func:`travel_tool`, which is not a convenience decorator —',
     'Tools are registered with :func:`shop_tool`, which is not a convenience decorator —'),
    ('def travel_tool(capability: str)', 'def shop_tool(capability: str)'),
    (
        'SEARCH_CAPABILITIES = frozenset({"discovery", "flights", "hotels", "activities"})',
        'SEARCH_CAPABILITIES = frozenset({"discovery", "search", "recommendation"})',
    ),
    (
        '#: Capabilities whose tools put real choices in front of the traveller. The funnel\'s\n'
        '#: discovery stage is counted from these — see the ``offers_presented`` emit below.',
        '#: Capabilities whose tools put real choices in front of the shopper. The funnel\'s\n'
        '#: discovery stage is counted from these — see the ``products_presented`` emit below.',
    ),
    (
        '#: name -> which lifecycle capability the tool serves. Used by the evaluation suite to\n'
        '#: score *tool selection* — "did the agent reach for a discovery tool when the user was\n'
        '#: still deciding where to go?" — and by the UI to group the activity feed.',
        '#: name -> which lifecycle capability the tool serves. Used by the evaluation suite to\n'
        '#: score *tool selection* — "did the agent reach for a comparison tool when the shopper\n'
        '#: asked which of two is better?" — and by the UI to group the activity feed.',
    ),
    (
        '    Raised by tools for expected problems — unsupported route, unknown destination,\n'
        '    itinerary not found. The distinction from an unexpected exception matters: a',
        '    Raised by tools for expected problems — out of stock, unknown category, cart not\n'
        '    found. The distinction from an unexpected exception matters: a',
    ),
    (
        '                    # traveller-safe sentence and is already spoken back to the\n'
        '                    # traveller in the reply, so this is a presentation fix, not a new',
        '                    # shopper-safe sentence and is already spoken back to the\n'
        '                    # shopper in the reply, so this is a presentation fix, not a new',
    ),
    (
        '                    # internal path or identifier escapes a process. The verbatim form\n'
        '                    # went to ``guardrail_event`` above, where the audience is an\n'
        '                    # operator reading a trace; what the traveller gets is the tool\'s\n'
        '                    # name and the fact that it failed.',
        '                    # internal path or identifier escapes a process. The verbatim form\n'
        '                    # went to ``guardrail_event`` above, where the audience is an\n'
        '                    # operator reading a trace; what the shopper gets is the tool\'s\n'
        '                    # name and the fact that it failed.',
    ),
    (
        '                    # An injection pattern in *inventory data* is notable: this code\n'
        '                    # generates that data, so a hit means either a pattern is too loose\n'
        '                    # or something external reached the catalogue. Either way, visible.',
        '                    # An injection pattern in *catalogue or review data* is notable:\n'
        '                    # this code generates both, so a hit means either a pattern is too\n'
        '                    # loose or something external reached the catalogue. Review text is\n'
        '                    # the classic indirect-injection carrier in a shopping agent, which\n'
        '                    # is why it is scanned on the way out of every tool and not only\n'
        '                    # where it is first read.',
    ),
    (
        '                # failure. That happened once, to ``confirm_booking``, and reported a\n'
        '                # 0% success rate for the one tool that had never failed. Collapsing',
        '                # failure. That happened once, to ``confirm_booking`` in the sibling\n'
        '                # solution, and reported a 0% success rate for the one tool that had\n'
        '                # never failed. Collapsing',
    ),
    (
        '                for key in ("count", "offers_returned", "total_usd", "within_budget"):',
        '                for key in ("count", "products_returned", "total_usd", "within_budget"):',
    ),
    (
        '                    shown = sanitised.get("offers_returned", sanitised.get("count", 0))\n'
        '                    if isinstance(shown, int) and shown > 0:\n'
        '                        telemetry.business_event(\n'
        '                            "offers_presented", category=capability, count=shown,\n'
        '                        )',
        '                    shown = sanitised.get("products_returned", sanitised.get("count", 0))\n'
        '                    if isinstance(shown, int) and shown > 0:\n'
        '                        telemetry.business_event(\n'
        '                            "products_presented", category=capability, count=shown,\n'
        '                        )',
    ),
    (
        '    from . import (  # noqa: F401\n'
        '        activities,\n'
        '        booking,\n'
        '        budget,\n'
        '        discovery,\n'
        '        flights,\n'
        '        hotels,\n'
        '        itinerary,\n'
        '        memory,\n'
        '    )',
        '    from . import (  # noqa: F401\n'
        '        budget,\n'
        '        cart,\n'
        '        checkout,\n'
        '        compare,\n'
        '        discovery,\n'
        '        memory,\n'
        '        products,\n'
        '        reviews,\n'
        '        search,\n'
        '    )',
    ),
]

JOBS = [("store.py", STORE), ("offercache.py", OFFERCACHE), ("tools/__init__.py", TOOLS_INIT)]


def main() -> int:
    failures: list[str] = []
    for relative, pairs in JOBS:
        path = SRC / relative
        text = path.read_text(encoding="utf-8")
        for old, new in pairs:
            if old not in text:
                failures.append(f"{relative}: pattern not found -> {old[:90]!r}")
                continue
            text = text.replace(old, new)
        path.write_text(text, encoding="utf-8")
        print(f"adapted {relative}")
    for line in failures:
        print("FAIL", line)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
