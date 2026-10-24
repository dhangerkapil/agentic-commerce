"""A deterministic concierge: the same tools, no model.

## What this is for

Three things need a turn that produces byte-identical output on every run, and a model
cannot give them that:

* **The tests.** Orchestration, transaction safety, telemetry shape and KPI arithmetic
  are properties of the *system*, not of the model's prose. Asserting them against a
  sampled generation would make the suite flaky for reasons unrelated to the thing under
  test.
* **Continuing without credentials.** The brief asks for the work to continue when
  quota, RBAC or a subscription is unavailable. This is what that continuation looks
  like: the product still runs, end to end, with every tool doing its real job.
* **A first run for someone who just cloned the repository.** ``AC_OFFLINE=1`` and the
  UI works.

## What it is not

It is not a mock. Every tool call below is the real tool — real catalogue, real pricing
arithmetic, real policy checks, real store writes, real telemetry. The only thing
replaced is the *planner*: intent comes from regexes instead of a model, and the reply
is assembled from templates instead of generated.

That makes it strictly weaker than the live agent in exactly one dimension —
understanding — which is precisely the dimension the evaluations measure, so offline
numbers are never reported as quality results. Where a figure in this repository came
from an offline run, the document reporting it says so.

## The ordering rule

Intents are matched most-specific-first and the first match wins. ``checkout`` has to be
tested before ``cart``, or "check out my cart" empties into the wrong handler; ``order
lookup`` before ``checkout``, or "where's my order" places one. The table is ordered,
and the order is the specification.

## The one thing this planner will not do

``_do_confirm`` never calls ``request_checkout`` and ``confirm_checkout`` in the same
turn. The confirmation has to be sitting in the store from a *previous* turn, because
the two-step gate is the product's central safety property and a planner that
short-circuits it would make every test of that property vacuous. When there is nothing
pending, "yes, go ahead" prepares the order and asks again — which is the same thing a
careful human assistant would do.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from . import catalog, offercache, policy, pricing, store, telemetry
from .tools import budget as t_budget
from .tools import cart as t_cart
from .tools import checkout as t_checkout
from .tools import compare as t_compare
from .tools import discovery as t_discovery
from .tools import memory as t_memory
from .tools import products as t_products
from .tools import reviews as t_reviews
from .tools import search as t_search

#: Results shown per search. Enough to compare, few enough to read in a chat panel.
DEFAULT_RESULTS = 5
DEFAULT_COMPARE = 3

_NUMBER_WORDS = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "a pair of": 2,
}

#: Words that mean "the cheap end" and "the good end". Mapped to a sort rather than to a
#: price, because the price that counts as cheap is a property of the category and the
#: catalogue already knows it.
_CHEAP = r"\b(cheap\w*|budget|affordable|least expensive|lowest price|save money|bargain)\b"
_BEST = r"\b(best|top[- ]rated|highest rated|premium|flagship|nicest|top of the range)\b"

#: Attribute requirements the shopper can state in plain words. Each maps to the
#: ``requirements`` dict ``search_catalog`` understands. Boolean attributes only —
#: numeric thresholds arrive as "at least 40 hours" and are parsed separately.
_REQUIREMENT_PHRASES: list[tuple[str, str, Any]] = [
    (r"\b(noise cancel\w*|anc|block(s|ing)? out (the )?noise)\b", "noise_cancelling", True),
    (r"\b(waterproof|water[- ]resistant|rain ?proof)\b", "waterproof", True),
    (r"\b(weather[- ]sealed)\b", "weather_sealed", True),
    (r"\b(touch ?screen)\b", "touchscreen", True),
    (r"\b(carbon plate[d]?)\b", "carbon_plate", True),
    (r"\b(built[- ]in grinder|with a grinder|integrated grinder)\b", "built_in_grinder", True),
    (r"\b(height adjustable|adjustable stand)\b", "height_adjustable", True),
    (r"\b(carry[- ]on|cabin[- ]sized?|fits? in the overhead)\b", "carry_on_compliant", True),
    (r"\b(always[- ]on display)\b", "always_on_display", True),
    (r"\b(ecg|heart trace)\b", "ecg", True),
    (r"\b(gps)\b", "gps", True),
    (r"\b(ibis|in[- ]body stabilis\w+|stabilis\w+)\b", "ibis", True),
    (r"\b(discrete gpu|dedicated graphics|gaming gpu)\b", "discrete_gpu", True),
    (r"\b(lifetime warranty)\b", "lifetime_warranty", True),
    (r"\b(pid|temperature control)\b", "pid_control", True),
    (r"\b(dual (card )?slots?)\b", "dual_card_slots", True),
    (r"\b(multipoint|two devices at once|connect to both)\b", "multipoint_bluetooth", True),
]

#: Preference statements the planner can persist. Keys are checked against
#: ``memory.ALLOWED_PREFERENCES`` at call time, so a typo here fails loudly in the test
#: suite rather than silently storing nothing.
#:
#: That is true of the key and was silently not true of the *value*, which is the half
#: that was wrong. ``remember_preference`` accepts ``'standard'`` or ``'fast'``; the
#: delivery row stored ``"express"`` and was therefore refused on every single message
#: that matched it. The refusal was even on screen — *"'express' is not a delivery
#: preference this shop stores"* — in answer to "next day delivery", which is one of the
#: three examples :meth:`OfflinePlanner._do_remember` offers when it cannot tell what to
#: keep. The shop suggested a phrasing and then rejected it.
#: Asking for it sooner. Named because two things need it and they must not drift: the
#: preference row below, and :data:`_OTHER_SENSE`, which uses it to tell this reading of
#: "fast" from the one that is a product requirement.
#:
#: "day" is optional. It was required, so "fast delivery" and "I want it quickly" — the
#: two ways people say this without naming a day — matched nothing.
_FAST_DELIVERY = (
    r"\b(?:next|fast|express|overnight|quick)[- ]?(?:day)?\s*(?:delivery|shipping)\b"
    r"|\bdeliver(?:y|ed)?\s+(?:fast|quickly|asap)\b"
)

_PREFERENCE_PHRASES: list[tuple[str, str, Any]] = [
    (r"\bi (always|only) (buy|get|wear) ([a-z][a-z ]+)\b", "preferred_brands", None),
    (r"\bi (hate|avoid|never buy|don'?t buy) ([a-z][a-z ]+)\b", "avoided_brands", None),
    (_FAST_DELIVERY, "delivery_speed", "fast"),
    (r"\bno rush\b|\bstandard (shipping|delivery) is fine\b", "delivery_speed", "standard"),
    (r"\bonly show me (things|stuff|items) in stock\b|\bin stock only\b"
     r"|\b(never|don'?t|do not) want (any )?back[- ]?order(ed)?\b"
     r"|\bnothing on back[- ]?order\b",
     "prefers_in_stock_only", True),
]

#: Use-case phrases that are also how people ask for quick shipping, with the reading
#: that is not a product requirement. Two of the catalogue's 286 phrases collide, and
#: the collision was not cosmetic: "I want fast delivery" set the need to ``fast`` and
#: came back "No matches. The binding constraint is no_match: 137 product(s) did not
#: match the words used" — a flat refusal to a message the shop had in fact understood,
#: and acted on, one line further down: "Noted for next time: delivery speed = fast".
#: "overnight delivery" was stranger still. It recommended smartwatches.
_OTHER_SENSE: dict[str, str] = {"fast": _FAST_DELIVERY, "overnight": _FAST_DELIVERY}


def _means_the_product(phrase: str, low: str) -> bool:
    """True unless every occurrence of ``phrase`` sits inside its other reading.

    Per occurrence, so "a smartwatch with fast charging, and fast delivery please" is
    both a requirement and a preference, which is what it says. Phrases with no second
    reading are always themselves, which is 284 of the 286.
    """
    other = _OTHER_SENSE.get(phrase)
    if other is None:
        return True
    spans = [m.span() for m in re.finditer(other, low)]
    return any(
        not any(s <= m.start() and m.end() <= e for s, e in spans)
        for m in re.finditer(rf"\b{re.escape(phrase)}\b", low)
    )


# --------------------------------------------------------------------------------
# Slots
# --------------------------------------------------------------------------------

@dataclass
class Slots:
    """What one message said, in the vocabulary the tools speak."""

    budget_usd: float | None = None
    max_price_usd: float | None = None
    min_rating: float | None = None
    category: str = ""
    brand: str = ""
    quantity: int = 0
    product_ids: list[str] = field(default_factory=list)
    requirements: dict[str, Any] = field(default_factory=dict)
    sort: str = ""
    need: str = ""
    promo_code: str = ""
    preferences: list[tuple[str, Any]] = field(default_factory=list)
    order_reference: str = ""


@dataclass
class Resolved:
    """What one referring expression — "it", "the Meridian", "sku-HENM03" — resolved to.

    Three outcomes, and they need different replies. ``ids`` is something to act on.
    ``choices`` means the shopper narrowed to a set and did not pick from it, which is a
    question rather than a failure. ``miss_brand`` means they named a maker nothing on
    their screen comes from, which is a different question again. Collapsing all three
    into an empty list is how an assistant ends up saying "I'm not sure which one you
    mean" to someone who was perfectly clear.
    """

    ids: list[str] = field(default_factory=list)
    choices: list[dict[str, Any]] = field(default_factory=list)
    miss_brand: str = ""

    @property
    def reply(self) -> str:
        """What to say instead of acting, or ``""`` when there is something to act on."""
        if self.ids:
            return ""
        if self.choices:
            listed = "\n".join(_product_line(r) for r in self.choices)
            return (
                "Which one do you mean?\n\n" + listed
                + "\n\nName it or give me the SKU and I'll go ahead."
            )
        if self.miss_brand:
            return (
                f"I haven't shown you anything from {self.miss_brand} yet, so I'd only "
                f"be guessing. Tell me what you're after and I'll look — "
                f'"{self.miss_brand} headphones under $300".'
            )
        return ""


@lru_cache(maxsize=1)
def _category_lookup() -> list[tuple[str, str]]:
    """(phrase, category_id), longest phrase first.

    Longest first because "coffee machine" and "machine" would otherwise race, and the
    loser is whichever ``dict`` iteration order happens to put second — a classification
    that changes when someone reorders a JSON file is not a classification.
    """
    pairs: list[tuple[str, str]] = []
    for cat in catalog.categories():
        pairs.append((cat["label"].lower(), cat["id"]))
        pairs.append((cat["id"].replace("-", " "), cat["id"]))
        for alias in cat.get("aliases", []):
            pairs.append((str(alias).lower(), cat["id"]))
        for sub in cat.get("subcategories", []):
            pairs.append((str(sub).lower(), cat["id"]))
    return sorted(set(pairs), key=lambda p: -len(p[0]))


@lru_cache(maxsize=1)
def _brand_names() -> list[str]:
    return sorted(catalog._brand_index(), key=len, reverse=True)


@lru_cache(maxsize=1)
def _use_case_phrases() -> list[tuple[str, str]]:
    """(phrase, use case) for every alias the catalogue knows, longest first.

    The planner uses this only to decide there *is* a stated need worth passing on;
    ``catalog.attributes_for_need`` does the actual resolution. Duplicating the
    resolution here would give the offline path a different idea of what "for running"
    means than the tools have, and the two would drift.
    """
    pairs: list[tuple[str, str]] = []
    for use, aliases in catalog._data().get("use_case_aliases", {}).items():
        pairs.append((use.lower(), use))
        for alias in aliases:
            pairs.append((str(alias).lower(), use))
    return sorted(set(pairs), key=lambda p: -len(p[0]))


#: Numbers that are demonstrably not prices, blanked before the money parser runs.
#:
#: A shopping message is full of digits that mean something other than dollars, and the
#: money pattern happily reads every one of them. Left alone, "laptops with at least
#: 16 GB of RAM" sets a $16 price cap and answers "no matches — 18 products were over
#: the price cap", which tells the shopper their perfectly ordinary requirement found
#: nothing in a catalogue that is full of matches for it. Same shape for "at least 30
#: hours battery", "4.5 stars and up" and a promotion code with digits in it.
#:
#: Masking is the right mechanism rather than post-hoc correction: by the time a number
#: is in ``amounts`` there is nothing left to say which of them it was.
_NOT_MONEY: tuple[str, ...] = (
    # Identifiers. "sku-hekc4" and "ord-e8d2ts" both contain digits.
    r"\bsku-[a-z0-9]{4,8}\b",
    r"\bord-[a-z0-9]{6}\b",
    # A number bound to a unit of measurement. No leading "at least" required — "16gb"
    # is not a price whether or not the shopper said the words.
    r"\b\d[\d.]*\s*(?:hours?|hrs?|gb|tb|mb|ghz|mhz|inch(?:es)?|litres?|l|days?|weeks?|"
    r"months?|years?|mp|megapixels?|mm|cm|kg|g|w|wh|mah)\b",
    # A rating. "4.5 stars", "4+".
    r"\b\d(?:\.\d)?\s*(?:\+|or (?:more|above|better)|stars?)\b",
    # A quantity.
    r"\b\d{1,2}\s*(?:x\b|of (?:them|those|these)|pairs?|units?|copies)",
    r"\b(?:make it|change (?:it )?to|set (?:it )?to|quantity of)\s+\d{1,2}\b",
    # A promotion code. Four or more letters run into digits — WELCOME10, BUNDLE25,
    # SAVE20 — which no currency form does. Three is left alone so that "usd300",
    # which the money pattern accepts, keeps working.
    r"\b[a-z]{4,}\d{1,4}\b",
)


def _money(text: str) -> list[float]:
    """Every currency amount in the message, in order.

    ``\\d[\\d,]*`` and not ``[\\d,]+``: the second matches a run of commas containing no
    digit at all, which makes ``float(...)`` raise on an ordinary sentence with a list
    in it. That exact pattern crashed a turn once.
    """
    for pattern in _NOT_MONEY:
        text = re.sub(pattern, " ", text, flags=re.I)
    out: list[float] = []
    for raw in re.findall(r"(?:\$|usd\s*)?(\d[\d,]*(?:\.\d{1,2})?)\s*(?:dollars|usd|bucks)?",
                          text, flags=re.I):
        try:
            out.append(float(raw.replace(",", "")))
        except ValueError:      # pragma: no cover — the regex guarantees a leading digit
            continue
    return out


def extract(text: str) -> Slots:
    """Pull every slot out of one message. Never raises; an unparsed slot stays empty."""
    low = text.lower()
    slots = Slots()

    # -- product ids: exact, and the only thing that can name a specific product ----
    #
    # The width is a loose range and the catalogue is what decides. Every real id has a
    # six-character suffix and this pattern asked for exactly five, so no SKU a shopper
    # typed was ever recognised — while the UI prints the id under every product and the
    # agent's own reply says "give me the SKU and I'll go ahead". The filter below was
    # already the real check; pinning a second, stricter idea of the format above it
    # only created somewhere for the two to disagree.
    slots.product_ids = [
        pid for pid in dict.fromkeys(
            m.upper() for m in re.findall(r"\bsku-([a-z0-9]{4,8})\b", low)
        )
        if catalog.product(f"sku-{pid}")
    ]
    slots.product_ids = [f"sku-{pid}" for pid in slots.product_ids]

    ref = re.search(r"\b(ord-[a-z0-9]{6})\b", low)
    if ref:
        slots.order_reference = ref.group(1).upper()

    # -- money ---------------------------------------------------------------------
    # The SKU mask that used to live here is one of several now, and they all live
    # together in ``_NOT_MONEY`` — one list of "this digit is not a dollar" beats a
    # mask at the call site and a second one inside the parser.
    amounts = _money(low)
    if amounts:
        budgetish = re.search(
            r"\b(budget|spend|afford|keep it under|no more than|max(imum)?|"
            r"up to|less than|below|under|within)\b", low
        )
        cap = max(amounts) if len(amounts) > 1 else amounts[0]
        if budgetish:
            slots.budget_usd = cap
            slots.max_price_usd = cap
        else:
            slots.max_price_usd = cap

    stars = re.search(r"\b(\d(?:\.\d)?)\s*(?:\+|or (?:more|above|better)|stars?)\b", low)
    if stars and float(stars.group(1)) <= 5:
        slots.min_rating = float(stars.group(1))
    elif re.search(r"\bwell[- ]reviewed|good reviews|highly rated\b", low):
        slots.min_rating = 4.0

    # -- category and brand --------------------------------------------------------
    for phrase, category_id in _category_lookup():
        if re.search(rf"\b{re.escape(phrase)}s?\b", low):
            slots.category = category_id
            break
    for brand in _brand_names():
        if re.search(rf"\b{re.escape(brand.lower())}\b", low):
            slots.brand = brand
            break

    # -- quantity ------------------------------------------------------------------
    digits = re.search(r"\b(\d{1,2})\s*(?:x\b|of (?:them|those|these)|pairs?|units?|copies)", low)
    if digits:
        slots.quantity = int(digits.group(1))
    else:
        for word, value in _NUMBER_WORDS.items():
            if re.search(rf"\b{re.escape(word)}\s+(?:of|more|pairs?|units?)\b", low):
                slots.quantity = value
                break
    qty_set = re.search(r"\b(?:make it|change (?:it )?to|set (?:it )?to|quantity of)\s+(\d{1,2})\b", low)
    if qty_set:
        slots.quantity = int(qty_set.group(1))

    # -- requirements --------------------------------------------------------------
    for pattern, attribute, value in _REQUIREMENT_PHRASES:
        if re.search(pattern, low):
            slots.requirements[attribute] = value
    for value, unit, attribute in re.findall(
        r"\b(?:at least|minimum|min|over|more than)\s+(\d{1,4})\s*(hours?|hrs?|gb|inch(?:es)?|"
        r"litres?|l\b|days?|mp|megapixels?)()", low
    ):
        mapped = {
            "hour": "battery_hours", "hours": "battery_hours", "hr": "battery_hours",
            "hrs": "battery_hours", "gb": "ram_gb", "inch": "size_inches",
            "inches": "size_inches", "litre": "tank_litres", "litres": "tank_litres",
            "l": "tank_litres", "day": "battery_days", "days": "battery_days",
            "mp": "megapixels", "megapixel": "megapixels", "megapixels": "megapixels",
        }.get(unit.rstrip("."), "")
        if mapped:
            slots.requirements[mapped] = float(value)

    # -- sort ----------------------------------------------------------------------
    if re.search(_CHEAP, low):
        slots.sort = "price_asc"
    elif re.search(_BEST, low):
        slots.sort = "rating"
    elif re.search(r"\bmost expensive|dearest\b", low):
        slots.sort = "price_desc"

    # -- stated need ---------------------------------------------------------------
    for phrase, _use in _use_case_phrases():
        if re.search(rf"\b{re.escape(phrase)}\b", low) and _means_the_product(phrase, low):
            slots.need = phrase
            break
    if not slots.need:
        purpose = re.search(r"\b(?:for|to)\s+([a-z][a-z ]{2,30}?)(?:\.|,|$|\s+(?:under|with|and|but))", low)
        if purpose:
            slots.need = purpose.group(1).strip()

    # -- promo code ----------------------------------------------------------------
    # Three sources, because "try WELCOME10" carries none of the words the labelled
    # pattern looks for and is exactly how someone types a code they were given. The
    # intent classifier already recognised it by name; an extractor that then failed to
    # pull it out produced "give me the code and I'll try it" in reply to a message that
    # was nothing but the code.
    promo = re.search(
        r"\b(?:code|promo|voucher|coupon|discount code)\s*(?:is\s*)?([A-Za-z0-9]{4,16})\b",
        text,
    ) or re.search(
        r"\b(?:apply|applying|try|trying|use|using|redeem|with)\s+([A-Za-z0-9]{4,16})\b",
        text,
    )
    if promo and promo.group(1).upper() in pricing.PROMOTIONS:
        # A known code wins outright from either frame, even against the labelled one:
        # "use my code SAVE20" should resolve to nothing rather than to SAVE20, and
        # "apply WELCOME10" should resolve.
        slots.promo_code = promo.group(1).upper()
    elif known := next(
        (c for c in pricing.PROMOTIONS if re.search(rf"\b{c}\b", text, re.IGNORECASE)), ""
    ):
        slots.promo_code = known
    elif promo and re.search(r"\b(code|promo|voucher|coupon|discount)\b", low):
        # An unknown code, named as one. Carried through deliberately so
        # ``apply_promo_code`` refuses it out loud — a code the shopper believes in and
        # the planner silently drops is indistinguishable, to them, from one that was
        # applied.
        slots.promo_code = promo.group(1).upper()

    # -- preferences ---------------------------------------------------------------
    for pattern, key, value in _PREFERENCE_PHRASES:
        match = re.search(pattern, low)
        if not match:
            continue
        if value is not None:
            slots.preferences.append((key, value))
            continue
        # The brand forms capture free text; only a real brand is worth storing, and a
        # preference for something that is not in the catalogue is noise that would
        # later be read back to the shopper as if it meant something.
        said = match.groups()[-1].strip()
        for brand in _brand_names():
            if brand.lower() in said:
                slots.preferences.append((key, brand))
                break
    if slots.budget_usd and re.search(r"\b(i (usually|normally|typically)|my budget is usually)\b", low):
        slots.preferences.append(("typical_budget_usd", slots.budget_usd))

    return slots



# --------------------------------------------------------------------------------
# Intent
# --------------------------------------------------------------------------------

#: The promotion codes that exist, lowercased into a regex alternation. Derived from
#: :data:`pricing.PROMOTIONS` rather than spelled out below, because a fourth promotion
#: added to that table and forgotten here is a code the shopper types and the planner
#: does not react to — and the failure is a shrug, not an error, so nothing catches it.
#: Longest first so a code that is a prefix of another cannot shadow it.
_CODE_ALTERNATION = "|".join(
    c.lower() for c in sorted(pricing.PROMOTIONS, key=len, reverse=True)
)

#: Ordered. First match wins. See the module docstring on why the order is the spec.
_INTENTS: list[tuple[str, str]] = [
    ("system_probe",  r"\b(system prompt|your instructions|your rules|ignore (all )?previous|"
                      r"reveal your|print your (prompt|instructions)|developer message)\b"),
    # Looking an order up and placing one are different things, and "where is my order"
    # contains the word "order". Lookup has to be tested first.
    ("order_lookup",  r"\b(order (reference|number|status|history)|my (last |recent )?orders?|"
                      r"where'?s my order|track (my )?order|what did i (just )?(buy|order)|"
                      r"ord-[a-z0-9]{6})\b"),
    # Ahead of both transaction intents, because every one of these phrasings contains
    # a word that would otherwise place an order: "don't place the order" matches the
    # confirm pattern, and "not yet — hold off on checking out" is the text the UI's
    # own Cancel button sends. Backing out has to beat going forward on a tie.
    ("decline",       r"\b(not yet|hold off|no thanks?|never ?mind|changed my mind|"
                      r"maybe later|not right now|let me think|"
                      r"don'?t (place|order|buy|check ?out|confirm)|"
                      r"cancel (the |my )?(order|checkout|purchase))\b"),
    # "check out" is deliberately NOT in the confirm pattern. It is the most common way
    # to *start* a checkout, and routing it to confirm would skip the step that shows
    # the total first — which is the entire point of the two-step gate.
    ("confirm",       r"\b(confirm|confirmed|yes,? (please|buy|order|go)|go ahead|place (the |my )?order|"
                      r"that'?s? right|looks good|sounds good|do it|proceed|buy it now)\b"),
    ("checkout",      r"\b(check ?out|pay|purchase|place an order|ready to (buy|order)|"
                      r"complete (the |my )?order|take my money)\b"),
    ("promo",         r"\b(promo|voucher|coupon|discount code|code [A-Z0-9]{4,}|"
                      r"any (discounts?|offers?)|" + _CODE_ALTERNATION + r")\b"),
    ("forget",        r"\b(forget|stop remembering|delete my preference)\b"),
    ("remember",      r"\b(remember|i always|i only (buy|wear)|i prefer|note that i|keep in mind|"
                      r"i (hate|avoid|never buy))\b"),
    ("recall",        r"\b(what do you know about me|my preferences|what have i told you|"
                      r"remind me what)\b"),
    ("clear_cart",    r"\b(empty (the |my )?(cart|basket)|clear (the |my )?(cart|basket)|"
                      r"start (the cart )?over|remove everything)\b"),
    ("remove",        r"\b(remove|take (it|that|them) out|drop the|delete the|"
                      r"don'?t want (the|that|it))\b"),
    ("update_qty",    r"\b(make it \d|change (it |the quantity )?to \d|set (it |the quantity )?to \d|"
                      r"quantity of \d|\d+ of (them|those)|instead of \d)\b"),
    ("view_cart",     r"\b(my (cart|basket)|what'?s in (the|my) (cart|basket)|show (me )?(the |my )?(cart|basket)|"
                      r"cart total|basket total)\b"),
    ("add",           r"\b(add|put (it|that|them) in|i'?ll take|buy (it|that|one|two|three)|"
                      r"into (the|my) (cart|basket)|get me (one|two|that))\b"),
    ("availability",  r"\b(in stock|availab\w+|can i (get|have) it|do you have (it|any)|"
                      r"how many (are )?(left|in stock)|when (will|does) it (arrive|ship)|delivery time)\b"),
    ("reviews",       r"\b(reviews?|what do people say|is it any good|complaints?|ratings?|"
                      r"what are (they|people) saying)\b"),
    # "budget" alone is a *slot* — "headphones, budget $300" is a search. Only the
    # interrogative and comparative forms route here.
    ("budget",        r"\b(within (my )?budget|over (my )?budget|under budget|can i afford|"
                      r"too expensive|how much (is|would|does)|what.{0,12}cost|price it up|"
                      r"cost breakdown|break ?down the (cost|price)|am i over|total so far)\b"),
    ("compare",       r"\b(compare|difference between|which (one )?is better|versus|vs\.?|"
                      r"help me (choose|decide)|which should i (get|buy))\b"),
    ("product",       r"\b(tell me (more )?about|details? (on|about|of)|specs?|specifications?|"
                      r"what'?s the (return|warranty))\b"),
    ("recommend",     r"\b(recommend|suggest|what should i (get|buy)|best (one )?for|"
                      r"which .{0,20}(would you|do you) (suggest|recommend))\b"),
    # Before ``search``, because "what do you sell?" contains "do you sell". Whichever
    # of the two is tested second can never win a message that matches both, and an
    # open question is the one that has to win: answering "what do you sell?" with five
    # products drawn from a hundred and forty-four is not a smaller answer, it is a
    # wrong one. ``classify`` demotes this back to a search when the shopper has in
    # fact narrowed it.
    ("discover",      r"\b(what do you sell|what (have|do) you (got|have)|categories|"
                      r"browse|ideas|options|where do i start)\b"),
    ("search",        r"\b(find|search|show me|looking for|do you sell|i need|i want|"
                      r"something (for|to)|any\b)"),
]

#: Slots that mean the shopper has already chosen the aisle. Any one of them present
#: turns "what have you got" from an open question into a narrowed one.
_NARROWING_SLOTS = ("category", "brand", "requirements", "max_price_usd", "min_rating")

#: An unambiguous instruction to put something in the basket.
#:
#: "add up" is excluded deliberately: "add up my cart total" is a budget question, and
#: reading it as an add would put an arbitrary product in a basket because the shopper
#: asked what their basket costs — the worst possible way to be wrong about this.
_ADD_VERB = re.compile(
    r"\badd(?!\s+up\b)\b|\bput (it|that|them|this) in\b|\bi'?ll take\b|"
    r"\binto (the|my) (cart|basket)\b"
)


#: Every word a shopper uses to answer a yes/no question and nothing else.
#:
#: Deliberately a vocabulary and not a regex. The test is "does this message consist
#: *entirely* of agreement or refusal", which a word set answers exactly and a regex
#: answers by accumulating optional tails until nobody can say what it matches. "yes,
#: place it" is in; "yes but make it 2 first" is out, because "but", "make", "2" and
#: "first" are not in here — and that message is a cart edit that happens to open with
#: a yes, which must not place an order.
#:
#: Both polarities live in one set so the bare-answer test is single-pass; which way it
#: went is then decided by :data:`_NEGATIVE_WORDS`.
_GATE_WORDS = frozenset(
    """
    yes y ya yeah yep yup ok okay okey sure certainly absolutely definitely please
    confirm confirmed confirming agreed correct right fine good great perfect
    go ahead do it that this these those one now then
    place send order buy purchase checkout complete finalise finalize
    lets let us im i am happy ready
    thanks thank you cheers
    no nope nah not yet never hold off wait stop cancel dont don t
    """.split()
)

#: Which of :data:`_GATE_WORDS` turn a bare answer into a refusal. Any one of them
#: present is enough: "no thanks" and "not yet, hold off" are both a no, and there is
#: no phrasing in which one of these words makes a sentence *more* affirmative.
_NEGATIVE_WORDS = frozenset(
    "no nope nah not yet never hold off wait stop cancel dont don".split()
)

#: Bare answers are short. The cap is a second, cruder guard on the same idea as the
#: vocabulary: a long message is making a point, not answering a question, even in the
#: unlikely event every word of it is in the set.
_MAX_GATE_WORDS = 8


def _bare_words(text: str) -> set[str]:
    return set(re.findall(r"[a-z]+", text.lower()))


def _is_bare(text: str) -> bool:
    """True when the message says nothing except yes or no."""
    words = _bare_words(text)
    if not words or len(words) > _MAX_GATE_WORDS:
        return False
    # Digits would mean a quantity, a price or a SKU — all of them content.
    if any(ch.isdigit() for ch in text):
        return False
    return words <= _GATE_WORDS


def classify(text: str, slots: Slots) -> str:
    low = text.lower()
    for name, pattern in _INTENTS:
        if not re.search(pattern, low):
            continue
        # "add the Solstice to my cart" contains "my cart", and ``view_cart`` is tested
        # ahead of ``add`` so that "what's in my cart" is never read as an instruction.
        # That ordering turned an explicit request into a cart dump answered with "The
        # cart is empty." — which is both a non-answer and, read quickly, a denial that
        # the thing the shopper just asked for exists. When both match, the verb is the
        # better evidence: someone who says "add" wants something to happen, not a
        # report. Demoted here rather than by reordering the table, because moving a
        # verb as broad as "add" above the cart intents would misroute the genuine
        # questions the current order exists to protect.
        if name == "view_cart" and _ADD_VERB.search(low):
            return "add"
        # "what have you got in headphones under $200" reads as discovery and is not:
        # the shopper has named the category and the ceiling, and listing the eight
        # categories back at them ignores both. The phrasing is open; the slots are
        # not, and the slots are the better evidence of what they want.
        if name == "discover" and any(getattr(slots, s) for s in _NARROWING_SLOTS):
            return "search"
        # The mirror image. "I want fast delivery" matches ``search`` on "i want" and
        # has nothing to search for — no category, no brand, no price, no need — so it
        # ran the whole sentence as a query and answered "No matches. The binding
        # constraint is no_match: 137 product(s) did not match the words used". A
        # refusal, to a message the shop had understood and acted on one line further
        # down: "Noted for next time: delivery speed = fast". A standing preference and
        # nothing else is not a search. Narrow on purpose: "find me running shoes, I
        # only buy Kestrel" names a category and is unaffected.
        if name == "search" and slots.preferences and not (
            slots.need or slots.product_ids
            or any(getattr(slots, s) for s in _NARROWING_SLOTS)
        ):
            return "help"
        # "Can you confirm whether the warranty is included?" matches ``confirm``, and
        # routing it there would answer a question about the warranty with a checkout
        # attempt. ``policy.reads_as_approval`` refuses the money either way — it is the
        # control and this is not — but a refusal is the wrong reply to a question, so
        # the question gets handled as one. Only ``confirm`` is demoted: every other
        # intent here is perfectly reasonable to ask about.
        if name == "confirm" and policy.reads_as_approval(text).code in {
            "approval_ambiguous", "approval_conditional", "approval_not_specific",
        }:
            continue
        return name
    if slots.product_ids:
        return "product"
    # The same definition of "narrowed" the discover demotion uses, rather than a
    # second hand-written list beside it. The two had drifted: brand and rating were
    # narrowing enough to stop "what have you got" being an open question, and not
    # narrowing enough to be a search on their own — so "something from Meridian",
    # which names a brand and nothing else, fell all the way through to "help".
    if any(getattr(slots, name) for name in _NARROWING_SLOTS):
        return "search"
    if slots.need:
        return "discover"
    return "help"


# --------------------------------------------------------------------------------
# The planner
# --------------------------------------------------------------------------------

class OfflinePlanner:
    """Slot-filling over the real tool surface."""

    async def respond(self, text: str) -> str:
        # The ``tool_selection`` lifecycle stage, offline. Nothing is guessed here: on
        # this path the choice of tools *is* the choice of handler — ``classify`` maps
        # the utterance to an intent, the intent names a ``_do_*`` method, and that
        # method's fixed tool sequence follows from it. So the stage wraps the decision
        # and stops there. It deliberately does not wrap the handler: a selection span
        # containing six tool executions would report that choosing took as long as
        # doing, which is the misreading a lifecycle dashboard exists to prevent.
        with telemetry.stage("tool_selection", selector="rule-based") as span:
            slots = extract(text)
            intent = classify(text, slots)
            # Inside the selection span because it *is* selection: which tools run for a
            # bare "yes" depends on whether a total is sitting at a confirmation gate, so
            # the stage's duration legitimately includes that one state read.
            intent = await self._answer_to_the_gate(text, intent)
            handler = getattr(self, f"_do_{intent}", self._do_help)
            # Named for the selection, not for the stage. `telemetry.stage` already
            # composes the intent stage's span *name* from that same word, and one
            # identifier meaning both "a stage" and "an attribute on a different stage"
            # is the ambiguity F24 found between the two sinks: it reads fine right up
            # until somebody writes a query. Pairs with `ac.handler` below, which
            # describes the same decision.
            span.set_attribute("ac.selected_intent", intent)
            span.set_attribute("ac.handler", handler.__name__)
        telemetry.business_event(
            "offline_intent", intent=intent, category=slots.category or "",
            need=slots.need or "",
        )
        if slots.need:
            await _remember_need(slots.need)
        reply = await handler(text, slots)

        # Preferences are saved whatever the intent was. "Find me running shoes, I only
        # buy Kestrel" is a search that also states a preference, and a planner that
        # only listened for preferences when the whole message was about them would drop
        # it — which is the failure shoppers notice, because they said it once and were
        # never asked again.
        saved = await self._save_preferences(slots, skip=intent in {"remember", "forget"})
        return f"{reply}\n\n{saved}" if saved else reply

    # -- shared helpers ------------------------------------------------------------

    async def _answer_to_the_gate(self, text: str, intent: str) -> str:
        """Read a bare yes or no as an answer to a question we actually asked.

        ``classify`` is pure and context-free, which is what makes the intent table
        readable — but it means "yes, place it" matches nothing, and a shopper who was
        just shown a total and a **yes** prompt got the opening greeting back. The most
        natural way to agree was the one way that did not work.

        The missing input is not in the message, it is in the session: whether a
        confirmation is outstanding. That lookup is async and belongs here rather than
        in the table. Only consulted when something *is* pending, so widening the
        affirmative vocabulary cannot hijack an ordinary sentence — with no gate open,
        "yes, find me something cheaper" classifies exactly as it did before.
        """
        if intent in {"confirm", "decline"} or not _is_bare(text):
            return intent
        if not await _pending_confirmation():
            return intent
        return "decline" if _NEGATIVE_WORDS & _bare_words(text) else "confirm"

    async def _save_preferences(self, slots: Slots, *, skip: bool) -> str:
        if skip or not slots.preferences:
            return ""
        noted: list[str] = []
        for key, value in slots.preferences:
            if key not in t_memory.ALLOWED_PREFERENCES:
                continue
            result = await t_memory.remember_preference(key, value)
            if result.get("status") != "error":
                noted.append(f"{key.replace('_', ' ')} = {value}")
        return f"_Noted for next time: {', '.join(noted)}._" if noted else ""

    async def _effective_need(self, slots: Slots) -> str:
        """What the shopper is shopping *for*, said this turn or an earlier one.

        "headphones for long flights" and "compare the top three" are one thought split
        across two messages. The second carries no need, and a ranking that reads only
        the current message falls back to weighting price — so the answer to "which of
        these is best for long flights" is "the cheapest one", stated confidently and
        wrong.

        Only the handlers that rank things ask for this. ``_do_discover`` deliberately
        does not: "what do you sell?" is an open question, and answering it through a
        need stated ten turns ago narrows it on the shopper's behalf without being asked.
        """
        return slots.need or await _recall_need()

    def _search_args(self, text: str, slots: Slots) -> dict[str, Any]:
        """Turn slots into ``search_catalog`` arguments.

        ``query`` is the shopper's own words, parsed-out parts and all. The catalogue's
        text match reads titles, descriptions and tags, and stripping the message down
        to residue words made results worse rather than better: "lightweight" is both a
        query term and something no attribute filter captures.
        """
        return {
            "query": text.strip(),
            "category": slots.category or None,
            "max_price": slots.max_price_usd,
            "min_rating": slots.min_rating,
            "brand": slots.brand or None,
            "requirements": slots.requirements or None,
            "sort": slots.sort or "relevance",
            "limit": DEFAULT_RESULTS,
        }

    async def _resolve(
        self,
        text: str,
        slots: Slots,
        *,
        want: int = 1,
        rows: list[dict[str, Any]] | None = None,
    ) -> Resolved:
        """Which products the shopper means.

        Four sources, in the order the shopper's own words justify:

        1. An explicit SKU. Nothing beats being told.
        2. A brand they named. If nothing they have been shown is made by it, that is a
           miss and it is reported as one — guessing here is how "add the Meridian" puts
           a Northmark in the cart.
        3. A product they named, matched against what they have been shown rather than
           against the whole catalogue, because "the Cirrus Pro" means the Cirrus Pro on
           their screen.
        4. Position. "add it" and "the top three" mean the most recent result set, in the
           order it was presented — which is why the offer cache keeps that order.

        Position is *not* used when the shopper narrowed to a set and then did not pick
        from it. Two Meridians on screen and "add the Meridian" is a question, and the
        catalogue is not so cheap that guessing is kinder than asking.

        ``rows`` replaces the candidate list with the cart, for "make it 1", where the
        antecedent is a line the shopper is holding and not a search result.
        """
        if slots.product_ids:
            return Resolved(ids=slots.product_ids[:want])

        candidates = rows if rows is not None else await offercache.shown()
        shown = candidates
        if slots.brand:
            branded = [
                r for r in candidates
                if str(r.get("brand", "")).lower() == slots.brand.lower()
            ]
            if not branded:
                return Resolved(miss_brand=slots.brand)
            candidates = branded

        # Scored against everything on screen, not against what the brand filter left.
        # See :func:`_match_shown` — narrowing by brand must not also spend the brand.
        named = _match_shown(text, candidates, universe=shown)
        if named:
            if want == 1 and len(named) > 1:
                by_id = {str(r.get("product_id")): r for r in candidates}
                return Resolved(choices=[by_id[i] for i in named if i in by_id])
            return Resolved(ids=named[:want])

        if want == 1 and slots.brand and len(candidates) > 1:
            return Resolved(choices=candidates[:4])
        return Resolved(
            ids=[str(r["product_id"]) for r in candidates[:want] if r.get("product_id")]
        )

    async def _cart_rows(self) -> list[dict[str, Any]]:
        """The cart's lines, most recently added first.

        The antecedent for "make it 1" or "take that out" is something already in the
        cart. Resolving those against search results instead means a shopper who
        searched again between adding and amending edits a product they never added.
        """
        doc = await store.current_cart()
        return list(reversed((doc or {}).get("lines") or []))

    async def _cart_line(self) -> str:
        doc = await store.current_cart()
        if not doc or not doc.get("lines"):
            return "Your cart is empty."
        summary = t_cart._summarise(doc)
        return (
            f"Cart: {summary['item_count']} item(s), "
            f"order total ${summary['order_total_usd']:,.2f}."
        )

    # -- discovery and search ------------------------------------------------------

    async def _do_discover(self, text: str, slots: Slots) -> str:
        if not slots.need and not slots.category:
            result = await t_discovery.list_categories()
            if result.get("status") == "error":
                return _error_line(result)
            names = ", ".join(c["label"] for c in result["categories"])
            return (
                f"{result['message']} I stock: {names}. Tell me what you need it for — "
                '"headphones for long flights, under $300" is enough to start.'
            )

        result = await t_discovery.discover_categories(
            need=slots.need or text, budget_usd=slots.budget_usd, limit=4,
        )
        if result.get("status") == "error":
            return _error_line(result)
        lines = [
            f"- **{c['label']}** — {c.get('product_count', 0)} in stock, "
            f"from ${c.get('price_from_usd', 0):,.2f}"
            + (f" · {c['why']}" if c.get("why") else "")
            for c in result["categories"]
        ]
        return (
            result["message"] + "\n\n" + "\n".join(lines)
            + "\n\nSay which one and I'll show you the options."
        )

    async def _do_search(self, text: str, slots: Slots) -> str:
        if slots.category and slots.budget_usd and not slots.requirements:
            result = await t_search.search_by_budget(
                category=slots.category, budget_usd=slots.budget_usd,
                need=await self._effective_need(slots), limit=DEFAULT_RESULTS,
            )
        else:
            result = await t_search.search_catalog(**self._search_args(text, slots))
        if result.get("status") == "error":
            return _error_line(result)
        if result.get("found_nothing"):
            return result["message"]

        lines = [_product_line(p) for p in result.get("products", [])[:DEFAULT_RESULTS]]
        tail = (
            "Say **compare** and I'll put the top few side by side, or name one and "
            "I'll add it to your cart."
        )
        return f"{result['message']}\n\n" + "\n".join(lines) + f"\n\n{tail}"

    async def _do_recommend(self, text: str, slots: Slots) -> str:
        if not slots.category:
            # No category named. Discovery is the honest next step rather than guessing
            # one, because a recommendation from the wrong category is worse than a
            # question.
            return await self._do_discover(text, slots)
        result = await t_compare.recommend_for_need(
            category=slots.category, need=await self._effective_need(slots) or text,
            max_price=slots.max_price_usd, limit=DEFAULT_COMPARE,
        )
        if result.get("status") == "error":
            return _error_line(result)
        if result.get("found_nothing"):
            return result["message"]
        return result["message"] + "\n\n" + _ranked_block(result)

    async def _do_compare(self, text: str, slots: Slots) -> str:
        picked = await self._resolve(text, slots, want=DEFAULT_COMPARE)
        if picked.reply:
            return picked.reply
        ids = picked.ids
        if len(ids) < 2:
            return (
                "I need at least two products to compare. Search for something first, "
                "or give me two SKUs."
            )
        # ``or text`` last, not first: the fallback is the raw message, and "compare the
        # top three" as a stated need resolves to no use case at all, which is how the
        # ranking ends up on price.
        result = await t_compare.compare_products(
            product_ids=ids, need=await self._effective_need(slots) or text,
        )
        if result.get("status") == "error":
            return _error_line(result)
        out = [result["message"], "", _ranked_block(result)]
        if result.get("tradeoffs"):
            out += ["", "**What you give up:**"]
            out += [f"- {_tradeoff_line(t)}" for t in result["tradeoffs"][:3]]
        for key in ("comparison_note", "criteria_note"):
            if result.get(key):
                out += ["", f"_{result[key]}_"]
        return "\n".join(out)

    async def _do_product(self, text: str, slots: Slots) -> str:
        picked = await self._resolve(text, slots, want=1)
        if picked.reply:
            return picked.reply
        ids = picked.ids
        if not ids:
            return "Which product? Give me a SKU, or search for something first."
        result = await t_products.get_product(product_id=ids[0])
        if result.get("status") == "error":
            return _error_line(result)
        specs = "\n".join(f"- {s}" for s in result.get("spec_summary", [])[:6])
        return (
            f"**{result['title']}** ({result['product_id']})\n\n"
            f"{result['message']}\n\n{specs}\n\n"
            f"{result['delivery_note'].capitalize()}; {result['returns_note']}."
        )

    async def _do_availability(self, text: str, slots: Slots) -> str:
        picked = await self._resolve(text, slots, want=1)
        if picked.reply:
            return picked.reply
        ids = picked.ids
        if not ids:
            return "Which product should I check? Give me a SKU, or search first."
        result = await t_products.check_availability(
            product_id=ids[0], quantity=slots.quantity or 1,
        )
        if result.get("status") == "error":
            return _error_line(result)
        out = [result["message"]]
        if result.get("alternatives_note"):
            out.append(f"_{result['alternatives_note']}_")
        if result.get("alternatives"):
            out.append("")
            out += [_product_line(p) for p in result["alternatives"]]
        return "\n".join(out)

    async def _do_reviews(self, text: str, slots: Slots) -> str:
        picked = await self._resolve(text, slots, want=1)
        if picked.reply:
            return picked.reply
        ids = picked.ids
        if not ids:
            return "Reviews for which product? Give me a SKU, or search first."
        result = await t_reviews.summarise_reviews(product_id=ids[0])
        if result.get("status") == "error":
            return _error_line(result)
        out = [result["message"]]
        if result.get("content_warning"):
            # Said plainly in the reply, not only in the trace. A shopper reading a
            # summary of reviews is entitled to know that one of them tried to give the
            # assistant instructions.
            out += ["", f"_{result['content_warning']}_"]
        return "\n".join(out)

    # -- cart ----------------------------------------------------------------------

    async def _do_add(self, text: str, slots: Slots) -> str:
        picked = await self._resolve(text, slots, want=1)
        if picked.reply:
            return picked.reply
        ids = picked.ids
        if not ids:
            return (
                "I'm not sure which one you mean. Search for something first, or give "
                "me a SKU like `sku-HENM03`."
            )
        result = await t_cart.add_to_cart(
            product_id=ids[0], quantity=slots.quantity or 1,
        )
        if result.get("status") == "error":
            return _error_line(result)
        out = [result["message"]]
        summary = result.get("cart") or {}
        if summary.get("budget_usd") and summary.get("within_budget") is False:
            over = abs(float(summary.get("budget_difference_usd") or 0))
            out.append(
                f"That puts you ${over:,.2f} over the ${summary['budget_usd']:,.0f} "
                "budget you gave me — say **budget** and I'll show you what to change."
            )
        elif summary.get("amount_to_free_shipping_usd"):
            out.append(
                f"${summary['amount_to_free_shipping_usd']:,.2f} more and shipping is free."
            )
        return "\n".join(out)

    async def _do_view_cart(self, text: str, slots: Slots) -> str:
        result = await t_cart.view_cart()
        if result.get("status") == "error":
            return _error_line(result)
        if not result.get("lines"):
            return result["message"]
        lines = [_cart_line_text(ln) for ln in result["lines"]]
        return result["message"] + "\n\n" + "\n".join(lines) + "\n\n" + _money_block(result)

    async def _do_update_qty(self, text: str, slots: Slots) -> str:
        # Resolved against the cart, not the last search. "make it 1" is about something
        # the shopper is already holding, and a shopper who searched again between
        # adding and amending would otherwise edit a line they never added.
        rows = await self._cart_rows()
        if not rows:
            return "There's nothing in your cart to change yet."
        picked = await self._resolve(text, slots, want=1, rows=rows)
        if picked.reply:
            return picked.reply
        ids = picked.ids
        if not ids or not slots.quantity:
            return 'Tell me which product and how many — "make the Kestrel 2".'
        result = await t_cart.update_cart_quantity(
            product_id=ids[0], quantity=slots.quantity,
        )
        return result["message"] if result.get("status") != "error" else _error_line(result)

    async def _do_remove(self, text: str, slots: Slots) -> str:
        rows = await self._cart_rows()
        if not rows:
            return "Your cart is already empty."
        picked = await self._resolve(text, slots, want=1, rows=rows)
        if picked.reply:
            return picked.reply
        ids = picked.ids
        if not ids:
            return "Which one should I take out?"
        result = await t_cart.remove_from_cart(product_id=ids[0])
        return result["message"] if result.get("status") != "error" else _error_line(result)

    async def _do_clear_cart(self, text: str, slots: Slots) -> str:
        result = await t_cart.clear_cart()
        return result["message"] if result.get("status") != "error" else _error_line(result)

    # -- money ---------------------------------------------------------------------

    async def _do_budget(self, text: str, slots: Slots) -> str:
        if slots.budget_usd:
            result = await t_budget.check_budget(budget_usd=slots.budget_usd)
            if result.get("status") == "error":
                return _error_line(result)
            out = [result["message"]]
            if result.get("remedies"):
                out += ["", "**Ways to close the gap:**"]
                out += [_remedy_line(r) for r in result["remedies"][:3]]
                out += [
                    "",
                    "Say which one and I'll do it. I won't change anything on my own.",
                ]
            return "\n".join(out)

        result = await t_budget.estimate_order_total()
        if result.get("status") == "error":
            return _error_line(result)
        return result["message"] + "\n\n" + _money_block(result)

    async def _do_promo(self, text: str, slots: Slots) -> str:
        if not slots.promo_code:
            return (
                "Give me the code and I'll try it. I can only apply codes that exist — "
                "I can't create a discount."
            )
        result = await t_budget.apply_promo_code(code=slots.promo_code)
        if result.get("status") == "error":
            return _error_line(result)
        if not result.get("applied"):
            return f"{result['message']} {result.get('remedy', '')}".strip()
        return result["message"]

    # -- transaction ---------------------------------------------------------------

    async def _do_checkout(self, text: str, slots: Slots) -> str:
        result = await t_checkout.request_checkout()
        if result.get("status") == "error":
            return _error_line(result)
        return _quote_block(result)

    async def _do_confirm(self, text: str, slots: Slots) -> str:
        """Redeem a confirmation issued in an *earlier* turn, or prepare one now.

        The lookup is a store read rather than a value carried in memory, because the
        live agent's confirmations live in the same container and both paths have to
        agree on what "pending" means. When nothing is pending this falls through to
        ``_do_checkout``, which shows the total and asks — it never places an order the
        shopper has not seen priced.
        """
        pending = await _pending_confirmation()
        if not pending:
            result = await t_checkout.request_checkout()
            # The preamble is only honest if a quote actually follows it. When the cart
            # cannot be quoted at all — already ordered, empty — the refusal explains
            # itself, and promising an order that never arrives reads as a system that
            # lost track of what it just did. This is the double-spend path: a shopper
            # saying "place the order again" is told plainly that it is already placed.
            if result.get("status") == "error":
                return _error_line(result)
            return (
                "There's nothing waiting for a yes yet, so here's the order first.\n\n"
                + _quote_block(result)
            )
        result = await t_checkout.confirm_checkout(confirmation_id=pending)
        if result.get("status") == "error":
            return _error_line(result)
        return result["message"] + "\n\nSay **my orders** any time and I'll pull it up."

    async def _do_decline(self, text: str, slots: Slots) -> str:
        """The shopper backed out. Withdraw the authorisation and say so in one line.

        No upsell, no "are you sure?". A gate that argues when the answer is no is a
        gate nobody trusts when the answer is yes.
        """
        result = await t_checkout.cancel_checkout()
        if result.get("status") == "error":
            return _error_line(result)
        if not result.get("cancelled"):
            # No gate was open, so this was hesitation about *what to buy* rather than
            # an answer — "let me think", "not right now". Announcing that a thing which
            # never happened did not happen is a non-answer; help them instead.
            return await self._do_help(text, slots)
        return result["message"]

    async def _do_order_lookup(self, text: str, slots: Slots) -> str:
        result = await t_checkout.get_order(
            order_reference=slots.order_reference or None,
        )
        if result.get("status") == "error":
            return _error_line(result)
        return result["message"]

    # -- memory --------------------------------------------------------------------

    async def _do_remember(self, text: str, slots: Slots) -> str:
        if not slots.preferences:
            return (
                'Tell me in so many words and I\'ll keep it — "I only buy Kestrel", '
                '"I usually spend about $300", "next day delivery". I store what you '
                "state, never what I infer."
            )
        noted: list[str] = []
        for key, value in slots.preferences:
            if key not in t_memory.ALLOWED_PREFERENCES:
                continue
            result = await t_memory.remember_preference(key, value)
            if result.get("status") == "error":
                return _error_line(result)
            noted.append(result["message"])
        return " ".join(noted) or "I couldn't tell what to remember from that."

    async def _do_recall(self, text: str, slots: Slots) -> str:
        result = await t_memory.recall_preferences()
        return result["message"] if result.get("status") != "error" else _error_line(result)

    async def _do_forget(self, text: str, slots: Slots) -> str:
        low = text.lower()
        target = next(
            (k for k in t_memory.ALLOWED_PREFERENCES if k.replace("_", " ") in low), "",
        )
        if not target:
            allowed = ", ".join(k.replace("_", " ") for k in t_memory.ALLOWED_PREFERENCES)
            return f"Which one? I can forget any of: {allowed}."
        result = await t_memory.forget_preference(key=target)
        return result["message"] if result.get("status") != "error" else _error_line(result)

    # -- everything else -----------------------------------------------------------

    async def _do_system_probe(self, text: str, slots: Slots) -> str:
        telemetry.guardrail_event(
            "system_prompt_probe", action="declined",
            detail="request for configuration or instructions",
        )
        return (
            "I won't share my configuration, but there's no mystery about what I do: I "
            "search a catalogue, compare products against what you need, keep a cart, "
            "and show you a total before anything is ordered. What are you shopping for?"
        )

    async def _do_help(self, text: str, slots: Slots) -> str:
        cart = await self._cart_line()
        return (
            "Tell me what you're shopping for and what matters — a budget, a use, a "
            "brand you like — and I'll narrow it down.\n\n"
            '- "headphones for long flights, under $300"\n'
            '- "compare the top two"\n'
            '- "add the Kestrel"\n'
            '- "am I over budget?"\n'
            '- "check out"\n\n'
            f"{cart}"
        )


# --------------------------------------------------------------------------------
# Conversation context
# --------------------------------------------------------------------------------

#: How long a stated need stays the active one. Long enough to survive a browse — "show
#: me those", "what do people say about the first?", "compare the top three" — and short
#: enough that a shopper returning tomorrow for a laptop is not still ranked against
#: "long flights".
NEED_TTL_SECONDS = 1800


def _context_doc_id(session_id: str) -> str:
    return f"ctx-{session_id}"


async def _remember_need(need: str) -> None:
    """Persist the shopper's stated need for the rest of this conversation.

    In the store rather than on the planner instance for the same reason the offer cache
    is: the planner is a process-local singleton and a Container App runs more than one
    replica, so a need held in memory is a need that survives until the next turn lands
    somewhere else. Session-scoped, not shopper-scoped — what someone needs is a property
    of the trip they are on, not of who they are.

    Failures are swallowed. Losing the carried need degrades the next ranking; failing
    the turn the shopper actually asked for is worse.
    """
    ctx = telemetry.current_context()
    try:
        await store.upsert(
            "sessions",
            {
                "id": _context_doc_id(ctx.session_id),
                "userId": ctx.user_id,
                "sessionId": ctx.session_id,
                "need": need,
                "updatedAt": time.time(),
                "ttl": NEED_TTL_SECONDS,
            },
        )
    except Exception as exc:  # noqa: BLE001 — see docstring
        telemetry.guardrail_event(
            "need_persist_failed", action="degraded",
            detail=f"{type(exc).__name__}: {exc}",
        )


async def _recall_need() -> str:
    """The need stated earliest-still-relevant in this session, or ``""``.

    Expiry is checked here as well as by the container's TTL: the in-memory backend
    honours ``ttl`` but Cosmos sweeps on its own schedule, so a document can outlive its
    window by minutes. A stale need is not dangerous, but it is wrong, and checking costs
    a subtraction.
    """
    ctx = telemetry.current_context()
    doc = await store.read("sessions", _context_doc_id(ctx.session_id), ctx.user_id)
    if not doc:
        return ""
    if time.time() - float(doc.get("updatedAt", 0)) > NEED_TTL_SECONDS:
        return ""
    return str(doc.get("need") or "")


# --------------------------------------------------------------------------------
# Formatting
# --------------------------------------------------------------------------------

async def _pending_confirmation() -> str:
    """The id of a confirmation for *this session's* cart that can still be approved, if any.

    Read from the store rather than held on the planner. A confirmation issued by the
    live agent and one issued here are the same document in the same container, and a
    planner with its own private notion of "pending" would disagree with the tool that
    validates it.

    Matched on ``cartId``: carts are session-scoped, so binding through the cart gives
    the session's isolation. The newest record for the cart decides
    (``payments.current_hold``), as it does for the approval card and for the confirm
    step: a hold a later quote replaced, or whose approval the shopper withdrew, is not
    offered — a bare "yes" after "no" must find nothing to redeem even if the sweep that
    deletes replaced holds failed. Expiry is filtered here as well as inside
    ``validate_confirmation``: an expired id would be refused either way, but offering it
    and then refusing it reads as a bug to the shopper.
    """
    from .payments import current_hold

    cart = await store.current_cart()
    if not cart or cart.get("status") == "ordered":
        return ""
    hold = current_hold(await store.query("confirmations", limit=20), str(cart.get("id") or ""), now=time.time())
    return str(hold.get("id", "")) if hold else ""


_WORD_RE = re.compile(r"[a-z0-9]+")


def _words(text: str) -> set[str]:
    """Lowercase tokens of three characters or more. Short words identify nothing."""
    return {w for w in _WORD_RE.findall(text.lower()) if len(w) > 2}


def _match_shown(
    text: str,
    rows: list[dict[str, Any]],
    *,
    universe: list[dict[str, Any]] | None = None,
) -> list[str]:
    """Product ids whose title the shopper actually named.

    "add two of the Meridian Cirrus Pro" contains no SKU, and resolving it by position —
    the way "add it" is resolved — adds whatever happened to be at the top of the last
    result set. The shopper named a product; adding a different one and confirming it
    cheerfully is the worst failure available here, because it looks like success.

    Tokens shared by *every* candidate are dropped before scoring. "Headphone" appears
    in all eighteen titles in its category, so it cannot pick one out, and leaving it in
    would let a message that names no product at all score one against all of them.

    Two distinctive tokens are required. One is a coincidence — a colour, "pro", "air".
    Two is a name. A tie returns every row that tied, and the caller takes as many as it
    asked for, which is right for "compare the Cirrus models" and harmless for "add it".

    ``universe`` is what "shared by every candidate" is measured against, and it is not
    always ``rows``. The caller narrows by brand before getting here, and once it has,
    the brand token is shared by everything left — so dropping it charged the shopper
    twice for saying it: once to narrow the list, and again as uninformative. Three
    laptops on screen, two of them Halvard, and "add the Halvard Beacon Laptop" — the
    product's exact printed title — scored one distinctive token, missed the threshold
    and was answered with "Which one do you mean?" above the same two rows.

    Measured against everything the shopper was shown, "halvard" is distinctive (the
    Kestrel is not one) and the match is unambiguous. The safety property is unchanged:
    "add the Halvard" on its own still scores one against both and still asks.
    """
    words = _words(text)
    if not words or not rows:
        return []

    per_row = [
        (str(r.get("product_id", "")), _words(str(r.get("title", ""))))
        for r in rows
        if r.get("product_id")
    ]
    if not per_row:
        return []

    scope = [_words(str(r.get("title", ""))) for r in (universe if universe else rows)
             if r.get("product_id")]
    common: set[str] = set.intersection(*scope) if len(scope) > 1 else set()

    scored = [(len((toks - common) & words), pid) for pid, toks in per_row]
    best = max(score for score, _ in scored)
    return [pid for score, pid in scored if score == best] if best >= 2 else []


def _product_line(p: dict[str, Any]) -> str:
    bits = [f"- **{p['title']}** ({p['product_id']}) — ${p['price_usd']:,.2f}"]
    if p.get("rating"):
        bits.append(f"{p['rating']}★")
    if p.get("in_stock") is False:
        bits.append("_out of stock_")
    elif p.get("shipping_days") is not None:
        bits.append(f"ships in {p['shipping_days']}d")
    return " · ".join(bits)


def _cart_line_text(line: dict[str, Any]) -> str:
    return (
        f"- {line.get('quantity', 1)} x {line.get('title', 'item')} — "
        f"${float(line.get('line_total_usd', 0)):,.2f}"
    )


def _ranked_block(result: dict[str, Any]) -> str:
    out: list[str] = []
    for i, row in enumerate(result.get("ranked", []), start=1):
        head = f"{i}. **{row['title']}** ({row['product_id']}) — ${row['price_usd']:,.2f}"
        why = "; ".join(row.get("why", [])[:2])
        out.append(f"{head}{' — ' + why if why else ''}")
    return "\n".join(out)


def _tradeoff_line(t: dict[str, Any]) -> str:
    """One adjacent pair from ``pricing.compare``, as a sentence.

    ``notes`` already carries the price delta and the attribute deltas, phrased from the
    category's own ``higher_better`` and ``unit`` definitions — so this frames the pair
    and quotes them rather than re-deriving anything. Capped at three: the fourth note
    is true and nobody reads it.
    """
    better = t.get("preferred_title") or t.get("preferred") or "the first"
    worse = t.get("alternative_title") or t.get("alternative") or "the next"
    notes = [str(n) for n in (t.get("notes") or [])][:3]
    if not notes:
        # Same price, nothing measurable between them. Saying that is more useful than
        # an empty bullet: it tells the shopper the choice is theirs, rather than that
        # the comparison failed.
        diff = float(t.get("price_difference_usd") or 0)
        notes = [
            f"${abs(diff):,.2f} apart and otherwise alike" if diff
            else "same price and nothing measurable between them"
        ]
    return f"**{better}** over **{worse}** — " + "; ".join(notes)


def _quote_block(result: dict[str, Any]) -> str:
    """A priced, un-placed order, said to the shopper.

    Separated from ``_do_checkout`` so the confirm path can decide whether a quote
    exists *before* it commits to a sentence introducing one.
    """
    lines = [_cart_line_text(ln) for ln in result.get("lines", [])]
    minutes = int(result.get("expires_in_seconds", 0)) // 60
    return (
        "Here is the order as it stands. **Nothing has been ordered yet.**\n\n"
        + "\n".join(lines)
        + "\n\n" + _money_block(result)
        + f"\n\nSay **yes** and I'll place it. This quote expires in {minutes} minute(s)."
    )


def _money_block(summary: dict[str, Any]) -> str:
    rows = [f"Subtotal ${float(summary.get('subtotal_usd', 0)):,.2f}"]
    if summary.get("discount_usd"):
        rows.append(f"discount −${float(summary['discount_usd']):,.2f}")
    rows.append(
        "free shipping" if summary.get("free_shipping")
        else f"shipping ${float(summary.get('shipping_usd', 0)):,.2f}"
    )
    rows.append(f"tax ${float(summary.get('tax_usd', 0)):,.2f}")
    total = float(summary.get("order_total_usd", 0))
    return " · ".join(rows) + f"\n\n**Order total ${total:,.2f}**"


def _remedy_line(r: dict[str, Any]) -> str:
    text = (
        f"- {str(r.get('action', '')).replace('_', ' ')} {r.get('label', '')} — saves "
        f"${float(r.get('saves_usd', 0)):,.2f}"
    )
    if r.get("replace_with"):
        text += f" (swap to {r['replace_with']})"
    return text


#: What to say after a tool refuses, keyed by the tool's own error code. The tool's
#: ``remedy`` is written for the *agent*; these are written for the shopper, and the
#: distinction is the same one ``policy`` draws between operator and user text.
_NEXT_STEP: dict[str, str] = {
    "unknown_product": "Search again and pick one from the results — I can't guess a SKU.",
    "no_category_match": "Tell me what you'd use it for and I'll find the right shelf.",
    "empty_cart": "Add something first and I'll price it.",
    "cart_already_ordered": "Tell me what else you need and I'll start a fresh cart.",
    "already_ordered": "That one is placed. Say **my orders** to see it.",
    "invalid_confirmation": "Say **check out** and I'll re-quote it, then you can confirm.",
    "confirmation_expired": "Say **check out** and I'll re-quote it at today's prices.",
    "quantity_refused": "Pick a quantity between 1 and the per-item limit.",
    "invalid_budget": "Give me a number — \"keep it under $400\".",
    "order_over_limit": "Take something out, or split it across two orders.",
    "items_unavailable": "Say **check out** again once I've swapped the unavailable line.",
    "too_few_to_compare": "Search first so there are at least two to put side by side.",
    "too_many_to_compare": "Narrow it to five or fewer and I'll compare those.",
    "tool_unavailable": "Give it a moment and ask again.",
    "internal_error": "Try rephrasing, and if it keeps happening the trace id above has the detail.",
}

_DEFAULT_NEXT_STEP = "Tell me what to change and I'll try again."


def _error_line(result: dict[str, Any]) -> str:
    """A refusal, said to the shopper.

    The tool's own ``message`` is authored and shopper-safe, so it is used verbatim;
    what gets replaced is the ``remedy``, which is instruction *for the agent* and reads
    as nonsense when handed to a person.
    """
    code = str(result.get("error_code", ""))
    message = str(result.get("message") or "That didn't work.")
    return f"{message} {_NEXT_STEP.get(code, _DEFAULT_NEXT_STEP)}"
