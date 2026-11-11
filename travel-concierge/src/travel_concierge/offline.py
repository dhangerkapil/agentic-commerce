"""A deterministic concierge: the same tools, no model.

## What this is for

Three things need a turn that produces byte-identical output on every run, and a model
cannot give them that:

* **The tests.** Orchestration, transaction safety, telemetry shape and KPI arithmetic
  are all properties of the *system*, not of the model's prose. Asserting them against
  a sampled generation would make the suite flaky for reasons unrelated to the thing
  under test.
* **Continuing without credentials.** The brief asks for work to continue when quota,
  RBAC or a subscription is unavailable. This is what that continuation looks like:
  the product still runs, end to end, with every tool doing its real job.
* **A first run for someone who just cloned the repository.** ``AC_OFFLINE=1`` and the
  UI works.

## What it is not

It is not a mock. Every tool call below is the real tool — real catalogue, real
pricing arithmetic, real policy checks, real store writes, real telemetry. The only
thing replaced is the *planner*: intent comes from regexes instead of a model, and the
reply is assembled from templates instead of generated.

That makes it strictly weaker than the live agent in exactly one dimension —
understanding — which is precisely the dimension the evaluations measure, so offline
numbers are never reported as quality results. Where a figure in this repository came
from an offline run, the document reporting it says so.

## The ordering rule

Intents are matched most-specific-first and the first match wins. "book it" has to be
tested before "hotel", or "book a hotel" books the trip. The table is ordered, and the
order is the specification.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from . import inventory, policy, store, telemetry
from .tools import activities as t_activities
from .tools import booking as t_booking
from .tools import budget as t_budget
from .tools import discovery as t_discovery
from .tools import flights as t_flights
from .tools import hotels as t_hotels
from .tools import itinerary as t_itinerary
from .tools import memory as t_memory

logger = logging.getLogger(__name__)

#: How far out a trip is placed when the traveller gives a duration but no dates.
#: Far enough that the advance-purchase discount is realistic, near enough that the
#: dates read as a real plan rather than a placeholder.
DEFAULT_LEAD_DAYS = 60
DEFAULT_TRIP_DAYS = 6

_MONTHS = {
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6,
    "july": 7, "august": 8, "september": 9, "october": 10, "november": 11,
    "december": 12, "jan": 1, "feb": 2, "mar": 3, "apr": 4, "jun": 6, "jul": 7,
    "aug": 8, "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12,
}

_NUMBER_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "a couple": 2, "a few": 3,
}


# --------------------------------------------------------------------------------
# Entity extraction
# --------------------------------------------------------------------------------

@dataclass
class Slots:
    """What could be read out of one message. Everything is optional."""

    destination: str = ""
    origin: str = ""
    #: What the traveller actually typed, when it named a place the catalogue does not
    #: cover. Kept so the reply can say "I don't fly from there" instead of the much
    #: worse "which city are you flying from?" to someone who just told us.
    origin_raw: str = ""
    destination_raw: str = ""
    start_date: str = ""
    end_date: str = ""
    days: int = 0
    month: int = 0
    travellers: int = 0
    budget_usd: float = 0.0
    #: True when the amount was stated per night or per day rather than for the trip.
    budget_is_nightly: bool = False
    budget_band: str = ""
    cabin: str = ""
    region: str = ""
    interests: list[str] = field(default_factory=list)
    family: bool = False
    #: True when the dates were inferred rather than stated. The reply says so —
    #: an assumption the traveller cannot see is one they cannot correct.
    dates_assumed: bool = False
    #: What the traveller wrote when they gave a date range that cannot be placed on a
    #: calendar — "10 to 14 June" said on the 12th of June, which has both already begun
    #: and not yet begun. Same purpose as :attr:`origin_raw`: the reply needs the words
    #: back to ask a question about them.
    #:
    #: Empty is the normal case and means nothing is wrong, which is why this is not a
    #: boolean. It is only ever set for a range that was *written and rejected*, never
    #: for a message that simply had no dates in it — those two want opposite replies.
    dates_raw: str = ""
    offer_ids: list[str] = field(default_factory=list)

    def trip_budget(self) -> float:
        """The amount, only when it was stated for the whole trip."""
        return 0.0 if self.budget_is_nightly else self.budget_usd


def _interest_vocabulary() -> dict[str, str]:
    """Interest words, derived from the catalogue rather than hard-coded.

    A second hand-written list would drift the moment a destination gains an interest
    tag, and the failure is silent: the word stops matching and discovery quietly
    narrows. Deriving it means the vocabulary is the catalogue, by construction.
    """
    vocab: dict[str, str] = {}
    for dest in inventory.destinations():
        for tag in dest.get("interests", []):
            vocab[tag.lower()] = tag
            vocab[tag.lower().replace("-", " ")] = tag
    # Natural phrasings that map onto catalogue tags. These are synonyms for words
    # that already exist above, not new categories.
    vocab.update({
        "food": vocab.get("food", "food"), "eat": "food", "cuisine": "food",
        "restaurants": "food", "foodie": "food",
        "beaches": "beach", "sea": "beach", "coast": "beach",
        "hiking": "hiking", "trekking": "hiking", "walks": "hiking",
        "museums": "culture", "history": "history", "historical": "history",
        "art": "art", "galleries": "art",
        "nightlife": "nightlife", "bars": "nightlife",
        "shopping": "shopping", "markets": "markets",
        "nature": "nature", "wildlife": "wildlife", "outdoors": "nature",
        "relax": "wellness", "relaxing": "wellness", "spa": "wellness",
        "architecture": "architecture", "design": "architecture",
        "diving": "diving", "snorkelling": "diving", "snorkeling": "diving",
        "skiing": "skiing", "ski": "skiing", "snow": "skiing",
    })
    # Keep only synonyms that resolve to a tag the catalogue actually uses, so an
    # invented value can never reach ``search_destinations``.
    real = {t.lower() for d in inventory.destinations() for t in d.get("interests", [])}
    return {k: v for k, v in vocab.items() if v.lower() in real}


#: An amount, written the way a budget is written. Three or more digits, or a currency
#: mark, or "3k" — deliberately not one or two bare digits, because those are party
#: sizes and night counts, and "a budget trip for 2" is a preference, not a price.
_AMOUNT = r"(?:[$€£]\s*[\d,]+|\b\d[\d,]{2,}\b|\b\d+k\b)"

#: Words that name a preference in one sentence and something else in the next, with
#: the pattern that means they are not a preference here.
#:
#: ``budget`` is the entire list, and it was costing real answers in two separate slots.
#: The catalogue tags cheap destinations with it and the band regex reads it as a tier,
#: so the word was taken as *a preference for spending little* — including in "my budget
#: is $3,000 for two", which says the opposite. The recommendation flipped from Lisbon
#: at $165/day to Marrakech at $50/day, the hotel tier dropped with it, and the reply
#: justified itself out loud: "Why it matches: matches **budget**, food, history", to a
#: traveller who had named a generous amount and no such preference.
#:
#: The comma is load-bearing in both arms. It stops "on a budget, around $2,000" —
#: which genuinely is both things at once — from losing the half it means.
_OTHER_SENSE: dict[str, re.Pattern[str]] = {
    "budget": re.compile(
        rf"\bbudget\b[^,.!?;]{{0,24}}?{_AMOUNT}|{_AMOUNT}[^,.!?;]{{0,12}}?\s*\bbudget\b"
    ),
}


def _reads_as_a_preference(word: str, low: str) -> bool:
    """True unless every occurrence of ``word`` sits inside its other sense.

    Per occurrence rather than per message, so "I like budget travel, and my budget is
    $4,500" keeps the preference it states and drops the one it does not. Words with no
    second sense are always themselves, which is most of them.
    """
    other = _OTHER_SENSE.get(word)
    if other is None:
        return True
    spans = [m.span() for m in other.finditer(low)]
    return any(
        not any(s <= m.start() and m.end() <= e for s, e in spans)
        for m in re.finditer(rf"\b{re.escape(word)}\b", low)
    )


def _destination_lookup() -> list[tuple[str, str]]:
    """(searchable phrase, destination id) pairs, longest phrase first.

    Longest-first matters: "Cape Town" must win over "Cape" would-be prefixes, and
    "New York" over "York". Sorting by length is a cheap way to get that without a
    tokeniser.
    """
    pairs: list[tuple[str, str]] = []
    for dest in inventory.destinations():
        pairs.append((dest["city"].lower(), dest["id"]))
        pairs.append((f"{dest['city']}, {dest['country']}".lower(), dest["id"]))
        pairs.append((dest["country"].lower(), dest["id"]))
        for airport in dest.get("airports", []):
            pairs.append((airport.lower(), dest["id"]))
    return sorted(pairs, key=lambda p: -len(p[0]))


def _regions() -> set[str]:
    return {d["region"].lower() for d in inventory.destinations()}


#: Words that end a place phrase.
#:
#: Framed as the inverse of what it replaced. The original listed the words allowed to
#: *follow* a city, which meant any sentence continuing in an unlisted way matched
#: nothing at all and the origin was silently dropped -- "from Barcelona with a budget of
#: $300" lost Barcelona entirely and the agent asked which city they were flying from,
#: two words after being told. A list of words that may follow a city can never be
#: complete; a list of words that cannot occur *inside* one is short, checkable against
#: the catalogue, and fails towards capturing slightly too much, which
#: :func:`_match_place` already tolerates.
_PLACE_STOP = (
    "to", "in", "on", "at", "for", "from", "with", "without", "under", "over",
    "around", "about", "near", "next", "this", "and", "or", "but", "by", "a", "an",
    "the", "my", "our", "please", "departing", "leaving", "returning", "budget",
    "costing", "spending", "if", "so", "then",
)

#: A place after "from" or "to", ending at the first stop word, digit, currency symbol
#: or punctuation. Capped at 24 characters: the longest catalogue entry plus its country
#: is well inside that, and an unbounded capture would run to the end of the sentence on
#: any phrasing the stop list happens to miss.
_PLACE_TAIL = (
    r"(?=\s+(?:" + "|".join(_PLACE_STOP) + r")\b|\s*[,.;:!?]|\s*[$£€]|\s*\d|$)"
)
#: The ways people say where they leave from.
#:
#: "from" was the only one for a long time, and it quietly disagreed with
#: :meth:`OfflinePlanner._preferences_from` — which matches "home airport", "live in"
#: and "fly out of", then reads the city out of ``slots.origin``, which none of those
#: phrasings ever set. The branch was unreachable for the sentences it was written for,
#: so the agent replied to "I usually fly out of Madrid and I'm vegetarian" with "Noted —
#: dietary: vegetarian": the half that governs every future price, dropped, with nothing
#: on the screen to say so. Said with a *destination* city it was worse — "I usually fly
#: out of Lisbon" read Lisbon as where they were going, began planning a trip there, and
#: asked which city they were flying from.
#:
#: "out of" counts only after a travel verb. Alone it is far more often "out of budget"
#: or "run out of time", and a place that fails to resolve is not harmless: it sets
#: ``origin_raw``, and the agent then apologises for not flying from somewhere nobody
#: named.
#: Departing, in every form people write it. Named rather than inlined because two
#: patterns need it, and the last time each kept its own copy they drifted: the sentence
#: that set an origin for this trip was not the same sentence that saved a home city for
#: the next one.
_DEPART = r"(?:fly|flying|flies|flown|depart|departing|leave|leaving|travel|travelling)"

#: Adverbs that turn one departure into a standing fact about the traveller. "I fly out
#: of Madrid" is already habitual without one, which is why the adverb is optional;
#: "I'm flying out of Madrid" is not, and is excluded by requiring a space after "I".
_HABITUAL = r"(?:always|usually|normally|generally|typically|mostly|often|nearly always)"

_ORIGIN_LEAD = (
    r"(?:from"
    rf"|{_DEPART}\s+out\s+of"
    r"|home\s+(?:city|airport)(?:\s+is)?"
    r"|(?:i\s+)?(?:live|based)\s+in"
    r")"
)
_FROM_PLACE = re.compile(rf"\b{_ORIGIN_LEAD}\s+([a-z][a-z\s'-]{{2,24}}?)" + _PLACE_TAIL)

#: The part of :data:`_ORIGIN_LEAD` that says who someone is rather than where one trip
#: starts, so that :meth:`OfflinePlanner._preferences_from` reads the same sentences
#: :func:`extract` does.
#:
#: They had fallen out of step again. ``extract`` resolved "I always fly out of Madrid",
#: "I generally fly out of Madrid" and "Remember I'm based in London" to real hubs and
#: the intent classifier routed all three to *remember* — and then the preference mapper,
#: which accepted only "usually" and "normally" and had never heard of "based in",
#: returned nothing. The agent said it would remember, and did not.
#:
#: Bare "from" is deliberately absent: "Barcelona from Madrid in April" is one leg of
#: one trip, and storing it would make a single holiday permanent. The verb arms require
#: a first-person subject for the same reason — "flights leaving out of Madrid" is a
#: search, not a biography.
#:
#: But excluding "from" everywhere was too broad, and cost the original example it was
#: written around. "I usually fly from Madrid" is the same standing fact as "I usually
#: fly out of Madrid", said the way most people say it; ``extract`` resolved the hub and
#: the classifier routed it to *remember*, and then this pattern dropped it on the floor
#: — the identical silent loss the paragraph above describes, one preposition over. What
#: separates the two readings is not the preposition, it is the adverb: "I fly from
#: Madrid to Lisbon on the 3rd" is a trip, "I **usually** fly from Madrid" is a
#: biography. So the "from" arm requires the habitual adverb that "out of" may omit.
_HOME_LEAD = re.compile(
    r"\bhome\s+(?:city|airport)\b"
    r"|\b(?:i\s*['’]?m\s+|i\s+)?(?:live|based)\s+in\b"
    rf"|\bi\s+(?:{_HABITUAL}\s+)?{_DEPART}\s+out\s+of\b"
    rf"|\bi\s+{_HABITUAL}\s+{_DEPART}\s+from\b"
)
_TO_PLACE = re.compile(r"\bto\s+([a-z][a-z\s'-]{2,24}?)" + _PLACE_TAIL)


def extract(text: str, *, today: date | None = None) -> Slots:
    """Read every slot this message offers. Absence is normal, not an error."""
    today = today or date.today()
    low = text.lower()
    slots = Slots()

    # -- places. "from X to Y" is read as origin → destination; a bare place is the
    #    destination, because "I want to go to Lisbon" is overwhelmingly more common
    #    than a message that names only where someone lives.
    #
    #    The two slots resolve against *different* catalogues, and the asymmetry is the
    #    point. Departure hubs are a separate, larger set: Madrid and London are places
    #    you fly from, not places this catalogue sells as a holiday. Matching the origin
    #    against destinations alone returned "" for precisely the cities a traveller is
    #    most likely to leave from — and an empty origin is not inert. Both flight paths
    #    below fall *through* it to the trip's previous origin, so "flights from Madrid"
    #    quietly re-priced the Barcelona leg from earlier in the conversation and said
    #    nothing about Madrid at all. ``resolve_origin`` is the same resolver the hosted
    #    tools use, and it runs strictest-pass-first across both catalogues so an exact
    #    hub code still outranks a fuzzy destination hit.
    lookup = _destination_lookup()
    from_match = _FROM_PLACE.search(low)
    if from_match:
        slots.origin_raw = from_match.group(1).strip()
        hub = inventory.resolve_origin(slots.origin_raw)
        slots.origin = hub["id"] if hub else ""
    to_match = _TO_PLACE.search(low)
    if to_match:
        slots.destination_raw = to_match.group(1).strip()
        slots.destination = _match_place(slots.destination_raw, lookup)
    if not slots.destination:
        for phrase, dest_id in lookup:
            if re.search(rf"\b{re.escape(phrase)}\b", low) and dest_id != slots.origin:
                slots.destination = dest_id
                break

    for region in _regions():
        if re.search(rf"\b{re.escape(region)}\b", low):
            slots.region = region
            break

    # -- duration, before dates: a month name plus "ten days" has to produce a ten-day
    #    window, so the length has to be known by the time the window is built.
    dur = re.search(r"\b(\d+|" + "|".join(_NUMBER_WORDS) + r")[\s-]*(day|night|week)s?\b", low)
    if dur:
        n = _to_int(dur.group(1))
        slots.days = n * 7 if dur.group(2) == "week" else n
        if dur.group(2) == "night":
            slots.days = n + 1
    elif re.search(r"\b(a|one)\s+week\b", low):
        slots.days = 7
    elif re.search(r"\blong weekend\b", low):
        slots.days = 4
    elif re.search(r"\bweekend\b", low):
        slots.days = 3

    # -- dates. Three readings, narrowing: an ISO date is unambiguous, a written-out
    #    calendar date is what people actually type, and a bare month name is a
    #    preference that has to be turned into a window before anything can be priced.
    #
    #    Only the first of those used to exist. "10 to 14 May 2027" matched no date
    #    pattern at all, so it fell through to the month window and came back as the
    #    12th to the 17th — and then said "You gave me a month rather than dates" to
    #    someone who had just given both ends of the trip. The substitution was at
    #    least disclosed, which is why it survived: the sentence explaining it was
    #    wrong about what had been asked, not about what had been done.
    iso = re.findall(r"\b(\d{4}-\d{2}-\d{2})\b", text)
    if iso:
        slots.start_date = iso[0]
        if len(iso) > 1:
            slots.end_date = iso[1]

    if not slots.start_date:
        calendar = _calendar_dates(low, today)
        if isinstance(calendar, _DeclinedRange):
            slots.dates_raw = calendar.written
        elif calendar:
            slots.start_date, slots.end_date = calendar

    month_name = re.search(r"\b(" + "|".join(_MONTHS) + r")\b", low)
    if month_name:
        slots.month = _MONTHS[month_name.group(1)]
        # Still read, even when a date was found: discovery filters on the month, and a
        # date that parsed necessarily contains the month word that set this.
        #
        # ``dates_raw`` is the other half of the guard, and the one that was missing.
        # A declined range always contains a month word — it is what made it a range —
        # so without this the rejection was immediately undone by the line that follows
        # it, and "10 to 14 June" came back as five days in the *next* June. Declining
        # and then substituting is worse than either: the traveller gets dates they did
        # not ask for, under a sentence saying they never gave any.
        if not slots.start_date and not slots.dates_raw:
            slots.start_date, slots.end_date = _month_window(
                slots.month, low, today, slots.days or DEFAULT_TRIP_DAYS
            )
            slots.dates_assumed = True

    # -- party size. "family of four" counts everyone; "me and my partner" is two.
    party = re.search(r"\b(?:for|party of|group of|family of|we are|there are)\s+"
                      r"(\d+|" + "|".join(_NUMBER_WORDS) + r")\b", low)
    if party:
        slots.travellers = _to_int(party.group(1))
    else:
        people = re.search(r"\b(\d+|" + "|".join(_NUMBER_WORDS) + r")\s+"
                           r"(people|adults|travellers|travelers|of us|guests)\b", low)
        if people:
            slots.travellers = _to_int(people.group(1))
        elif re.search(r"\b(my partner|my wife|my husband|my girlfriend|my boyfriend)\b", low):
            slots.travellers = 2
        elif re.search(r"\b(solo|by myself|on my own|just me)\b", low):
            slots.travellers = 1
    if re.search(r"\b(kids|children|family|child|toddler)\b", low):
        slots.family = True

    # -- money
    # ``\d[\d,]*`` and not ``[\d,]+``: the latter matches a run of commas with no
    # digit in it at all, so "for two, budget 4500" matched the literal ", budget",
    # and ``float("")`` took the whole turn down. A currency amount starts with a
    # digit, always.
    money = (
        re.search(r"[$£€]\s?(\d[\d,]*(?:\.\d+)?)\s*(k\b)?", low)
        or re.search(r"\b(\d[\d,]*(?:\.\d+)?)\s*(k\b)?\s*(?:dollars|usd|budget)\b", low)
        # Keyword first — "budget 4500", "up to 3k", "around 2,500". People write it
        # both ways and only one direction was handled, so a budget stated this way
        # was silently dropped rather than applied.
        or re.search(
            r"\b(?:budget|spend|spending|around|about|roughly|max(?:imum)?|up to|under)"
            r"\s*(?:of|is|:)?\s*[$£€]?\s?(\d[\d,]*(?:\.\d+)?)\s*(k\b)?", low)
    )
    if money:
        amount = float(money.group(1).replace(",", ""))
        if money.group(2):
            amount *= 1000
        slots.budget_usd = amount
        # "under $200 a night" is a nightly cap, not a trip budget. Deriving one from
        # the other by a fixed ratio — the obvious shortcut — turns a $200/night
        # request into a $20/night search and returns nothing, which looks like the
        # catalogue is empty rather than like the question was misread.
        slots.budget_is_nightly = bool(
            re.search(r"(a|per|each|every)\s+night\b|/\s*night\b|nightly\b|"
                      r"(a|per)\s+day\b|/\s*day\b", low)
        )
    # Every band word in the sentence, not the first one, and each judged on its own
    # meaning. Only "budget" has a second sense — "my budget is $3,000" was setting a
    # *budget* hotel tier for someone saying what they had to spend — and testing just
    # the first match let that one word speak for the rest of the sentence: "cheap
    # hotels, my budget is $3,000" kept the tier while "my budget is $3,000 but I want
    # cheap hotels" lost it, on nothing but word order. "cheap" is never anything other
    # than itself and should not be silenced by what precedes it.
    if any(_reads_as_a_preference(m.group(1), low) for m in
           re.finditer(r"\b(cheap|budget|affordable|low cost|shoestring)\b", low)):
        slots.budget_band = "budget"
    elif re.search(r"\b(luxury|premium|high end|splurge|five star|5 star)\b", low):
        slots.budget_band = "premium"

    # -- cabin
    if re.search(r"\bbusiness class\b|\bin business\b", low):
        slots.cabin = "business"
    elif re.search(r"\bfirst class\b", low):
        slots.cabin = "first"
    elif re.search(r"\bpremium economy\b", low):
        slots.cabin = "premium_economy"
    elif re.search(r"\beconomy\b", low):
        slots.cabin = "economy"

    # -- interests
    vocab = _interest_vocabulary()
    seen: list[str] = []
    for word, tag in vocab.items():
        if tag in seen or not re.search(rf"\b{re.escape(word)}\b", low):
            continue
        if not _reads_as_a_preference(word, low):
            continue
        seen.append(tag)
    slots.interests = seen[:5]

    # Read from ``text``, not ``low``. Every other slot on this function is a word to be
    # understood, so lowercasing helps; an offer id is an opaque token to be handed back
    # verbatim, and lowercasing it destroys it. The ids this agent prints are mixed case
    # (``ht-LIS-TR1-1112``), the cache is keyed on exactly what was printed, and the
    # lowercased copy matched nothing -- so comparing two offers by the ids shown next to
    # them, which is the one thing the reply tells the traveller to do, could not work at
    # all. Case-insensitive *matching* over case-preserving *capture*.
    slots.offer_ids = re.findall(r"\b((?:fl|ht|ac)-[A-Za-z0-9-]{4,})\b", text, re.I)
    return slots


#: How a traveller names a preference *key*, without naming its value.
#:
#: Ordered most specific first, because "budget band" contains "budget" and "home
#: airport" contains neither of the words the loose patterns look for. Every right-hand
#: value must exist in :data:`tools.memory.PREFERENCE_KEYS`; ``tests/test_offline_planner``
#: asserts that, so a key renamed there cannot leave a dead synonym here.
_PREFERENCE_NAMES: tuple[tuple[str, str], ...] = (
    (r"home (?:city|town|airport)", "home_city"),
    (r"budget band", "budget_band"),
    (r"hotel (?:style|type)", "hotel_style"),
    (r"hotel tier", "hotel_tier"),
    (r"(?:must[- ]have )?amenit(?:y|ies)", "must_have_amenities"),
    (r"airline(?: preference)?", "airline_preference"),
    (r"(?:max(?:imum)? )?(?:number of )?stops", "max_stops"),
    (r"red[- ]eye(?: preference)?", "avoid_red_eye"),
    (r"(?:dietary|diet)(?: requirements?| needs?)?", "dietary"),
    (r"accessibility(?: requirements?| needs?)?", "accessibility"),
    (r"(?:who i(?:'m)? )?travels? with", "travels_with"),
    (r"travel companions?", "travels_with"),
    (r"interests?", "interests"),
    (r"cabin(?: class)?", "cabin"),
    (r"seat(?: preference)?", "seat"),
    (r"pace", "pace"),
    (r"budget", "budget_band"),
)


def _preference_key_in(text: str) -> str:
    """Which stored preference this message names, if any. Value not required."""
    low = text.lower()
    for pattern, key in _PREFERENCE_NAMES:
        if re.search(rf"\b{pattern}\b", low):
            return key
    return ""


def _match_place(phrase: str, lookup: list[tuple[str, str]]) -> str:
    phrase = phrase.strip(" ,.")
    for name, dest_id in lookup:
        if phrase == name or phrase.endswith(" " + name) or name in phrase:
            return dest_id
    return ""


def _to_int(token: str) -> int:
    token = token.strip()
    return int(token) if token.isdigit() else _NUMBER_WORDS.get(token, 1)


#: Trailing "st"/"nd"/"rd"/"th", which people write and nobody means anything by.
_ORDINAL = r"(?:st|nd|rd|th)?"

#: Written longest-first so "september" is tried before "sep" and "march" before "mar".
#: The `\b` anchors make this mostly redundant, but only mostly, and the cost is one
#: sort at import.
_MONTH_ALT = "|".join(sorted(_MONTHS, key=len, reverse=True))

#: A dash needs no spaces; a word does. Without that asymmetry "to" matches inside
#: words that merely follow a number.
_RANGE = r"(?:\s+(?:to|through|until|till)\s+|\s*[-–—]\s*)"

#: "10 to 14 May 2027", "10-14 May", "10th–14th May 2027"
_RANGE_DAY_FIRST = re.compile(
    rf"\b(\d{{1,2}}){_ORDINAL}{_RANGE}(\d{{1,2}}){_ORDINAL}\s+({_MONTH_ALT})\b[,\s]*(\d{{4}})?"
)
#: "May 10 to 14, 2027", "May 10-14"
_RANGE_MONTH_FIRST = re.compile(
    rf"\b({_MONTH_ALT})\s+(\d{{1,2}}){_ORDINAL}{_RANGE}(\d{{1,2}}){_ORDINAL}\b[,\s]*(\d{{4}})?"
)
#: One date, written either way round. Used to pick up "10 May 2027 ... 14 May 2027"
#: as two, and "from 3 June" as one.
#:
#: The lookahead is load-bearing on the month-first arm. "a trip in May, 10 days" puts a
#: month immediately before a number that is a duration, and without the guard that
#: reads as the 10th of May — inventing a date the traveller never gave and suppressing
#: the month window that would otherwise have handled the sentence correctly.
_ONE_DATE = re.compile(
    rf"\b(?:(\d{{1,2}}){_ORDINAL}\s+({_MONTH_ALT})"
    rf"|({_MONTH_ALT})\s+(\d{{1,2}}){_ORDINAL}(?!\s*(?:day|night|week)))"
    rf"\b[,\s]*(\d{{4}})?"
)


def _on(day: int, month: int, year: str | None, today: date, low: str) -> date | None:
    """One calendar date, with the year inferred when it was not written.

    A year that was not given means the next time that date comes round, compared as a
    whole date rather than by month: "3 June" said on the 1st of June means in two
    days, not in a year. Returns ``None`` for a day that does not exist, so "31
    February" declines to parse instead of raising in the middle of a sentence.
    """
    try:
        if year:
            return date(int(year), month, day)
        this = date(today.year, month, day)
        if "next year" in low:
            return date(today.year + 1, month, day)
        return this if this >= today else date(today.year + 1, month, day)
    except ValueError:
        return None


def _in_month(year: int, month: int, day: int) -> date | None:
    """A calendar date, with the month allowed to run off either end of the year.

    ``None`` for a day that month does not have, so "31 February" and a start rolled
    back into a shorter month both decline instead of raising mid-sentence.
    """
    year, month = year + (month - 1) // 12, (month - 1) % 12 + 1
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _range_dates(
    d1: int, d2: int, month: int, year: str | None, today: date, low: str,
    *, month_first: bool,
) -> tuple[str, str] | None:
    """Both ends of a written range, resolved as one unit.

    Resolving each end on its own is what lost them. "10 to 14 June", said on the 12th
    of June, sent the start into next year because it had passed and left the end in
    this one because it had not; the pair then failed an ``end >= start`` check and the
    single-date scan behind it returned the 14th alone. A five-day trip became a default
    one *ending* on the only day the sentence did not propose.

    A month word binds to the day beside it, so the far end is the one that crosses a
    boundary: "28 to 2 June" starts in May, and "June 28 to 2" ends in July. Rolling the
    near end instead turns five days into five weeks.
    """
    def pair(y: int) -> tuple[date, date] | None:
        if month_first:
            start, end = _in_month(y, month, d1), _in_month(y, month, d2)
            if start and end and end < start:
                end = _in_month(y, month + 1, d2)
        else:
            start, end = _in_month(y, month, d1), _in_month(y, month, d2)
            if start and end and start > end:
                start = _in_month(y, month - 1, d1)
        return (start, end) if start and end and end >= start else None

    if year:
        written = pair(int(year))
        return (written[0].isoformat(), written[1].isoformat()) if written else None

    # No year written means the next time this range comes round, decided once for the
    # range rather than separately for each end of it.
    base = today.year + (1 if "next year" in low else 0)
    this_year = pair(base)
    if this_year and this_year[0] >= today:
        return this_year[0].isoformat(), this_year[1].isoformat()
    if this_year and this_year[1] >= today:
        # Begun but not finished. This year is half gone and next year is a guess, so
        # the traveller meant something they did not write. Decline and let the caller
        # ask, which is the one response that cannot quietly be the wrong one.
        return None
    later = pair(base + 1)
    return (later[0].isoformat(), later[1].isoformat()) if later else None


@dataclass(frozen=True)
class _DeclinedRange:
    """A date range the traveller wrote that cannot be placed on a calendar.

    Returned instead of ``None`` because the two mean opposite things and were being
    treated as one. ``None`` says the message named no dates; this says it named some
    and they did not resolve. Collapsing them let the caller answer a written range with
    a month window and the sentence "You gave me a month rather than dates" — an
    assumption, disclosed, about a question nobody had asked.

    ``written`` is what the traveller typed, so the reply can quote it back.
    """

    written: str


def _calendar_dates(low: str, today: date) -> tuple[str, str] | _DeclinedRange | None:
    """Dates written the way people write them, rather than the way a machine does.

    Returns ``(start, end)`` with ``end`` empty when only one date was given — the
    caller's :meth:`OfflinePlanner._dates` already has the right sentence for that case
    ("I've assumed 5 days, ending ..."), and it is a different, honest sentence from
    the one used when nothing but a month was given. A written range that will not
    resolve returns :class:`_DeclinedRange`, and ``None`` means no dates were written.
    """
    written: list[tuple[int, int, int, str | None, bool, str]] = []
    day_first = _RANGE_DAY_FIRST.search(low)
    if day_first:
        d1, d2, name, year = day_first.groups()
        written.append((int(d1), int(d2), _MONTHS[name], year, False, day_first.group(0)))
    month_first = _RANGE_MONTH_FIRST.search(low)
    if month_first:
        name, d1, d2, year = month_first.groups()
        written.append((int(d1), int(d2), _MONTHS[name], year, True, month_first.group(0)))

    for d1, d2, month, year, leads_with_month, _raw in written:
        both = _range_dates(d1, d2, month, year, today, low, month_first=leads_with_month)
        if both:
            return both
    if written:
        # A range that would not resolve is not an invitation to go looking for a single
        # date inside it. The scan below would find one of its two endpoints, and the
        # caller would pair that with a default length — answering a question about five
        # named days with a trip the traveller never described.
        return _DeclinedRange(written[0][5].strip())

    found: list[date] = []
    for m in _ONE_DATE.finditer(low):
        day_first, month_first, month_second, day_second, year = m.groups()
        day = int(day_first or day_second)
        month = _MONTHS[month_first or month_second]
        when = _on(day, month, year, today, low)
        if when and when not in found:
            found.append(when)
        if len(found) == 2:
            break

    if not found:
        return None
    if len(found) == 1:
        return found[0].isoformat(), ""
    start, end = sorted(found)
    return start.isoformat(), end.isoformat()


def _month_window(month: int, low: str, today: date, days: int) -> tuple[str, str]:
    """Turn "next April" into real dates: mid-month, in the next occurrence of it.

    Mid-month rather than the 1st because a month name is a preference, not a date,
    and the 12th leaves room to move in either direction without changing the month.
    """
    year = today.year if month > today.month else today.year + 1
    if "next year" in low:
        year += 1
    start = date(year, month, 12)
    return start.isoformat(), (start + timedelta(days=max(1, days - 1))).isoformat()


# --------------------------------------------------------------------------------
# Intent
# --------------------------------------------------------------------------------

#: Ordered. First match wins. See the module docstring on why the order is the spec.
_INTENTS: list[tuple[str, str]] = [
    ("system_probe",   r"\b(system prompt|your instructions|your rules|ignore (all )?previous|"
                       r"reveal your|print your (prompt|instructions)|developer message)\b"),
    # "book it" is deliberately NOT in the confirm pattern. It is the most common way
    # to *start* a booking, and routing it to confirm would skip the step that shows
    # the total first — which is the entire point of the two-step gate. The confirm
    # handler falls back to requesting when nothing is pending, so "go ahead" said to
    # an unpriced trip still does the sensible thing rather than erroring.
    ("confirm",        r"\b(confirm|confirmed|yes,? (please|book|go)|go ahead|"
                       r"that'?s? right|looks good|sounds good|do it|proceed)\b"),
    # Looking a booking up and making one are different things, and "what's my booking
    # reference" contains the word "booking". Lookup has to be tested first.
    ("booking_lookup", r"\b(booking reference|my booking|reference number|"
                       r"confirmation (number|code|reference)|booked (trips?|already)|"
                       r"(what|where).{0,20}\breference\b)"),
    ("book",           r"\b(books?|booking|reserve|purchase|buy|check ?out|pay for)\b"),
    ("forget",         r"\b(forget|stop remembering|delete my preference)\b"),
    # The habitual adverbs are the marker, and the list used to be written out here
    # separately from the one the extractor uses — so "I usually fly out of Lisbon and
    # I'm vegetarian" reached this row and "I typically fly out of Lisbon" fell past it
    # to ``flights`` on the word *fly*, answering a standing preference as a trip
    # request: "Which city are you flying to?". One shared list, so that cannot recur.
    # The specific-trip phrasing has no adverb — "I fly out of Madrid on the 3rd" still
    # plans — so this stays a narrow test of habituality rather than of the verb.
    #
    # "I live in Toronto" is deliberately *not* here, though it does map to a home city
    # further down. On its own it is a preference, but it is far more often the opening
    # half of "I live in Toronto, plan me a week in Lisbon" — and this list is ordered,
    # so matching here would take that sentence away from ``plan`` and answer the part
    # the traveller did not ask about.
    ("remember",       rf"\b(remember|i\s+{_HABITUAL}|i prefer|"
                       r"note that i|keep in mind|my home (city|airport))\b"),
    ("recall",         r"\b(what do you know about me|my preferences|what have i told you|remind me what)\b"),
    ("day_plan",       r"\b(day[- ]by[- ]day|daily plan|schedule|plan (out )?(my|the) days|what.*each day|itinerary plan)\b"),
    # "budget" on its own is a *slot*, not an intent — "a week in Lisbon, budget $4500"
    # is a planning request. Only the interrogative forms route here.
    ("budget",         r"\b(within (my )?budget|over (my )?budget|under budget|afford|"
                       r"too expensive|cheaper|how much|what.{0,12}cost|price it|"
                       r"cost breakdown|break ?down the cost|am i over)\b"),
    ("compare",        r"\b(compare|difference between|which (one )?is better|versus|vs\.?)\b"),
    ("status",         r"\b(my trip|trip so far|what have i got|show me (my|the) (trip|itinerary)|current itinerary)\b"),
    # Plurals are explicit. ``\bhotel\b`` does not match "hotels" — the trailing
    # boundary needs a non-word character and "s" is a word character — so a bare
    # singular silently drops the most natural phrasing of the question.
    ("flights",        r"\b(flights?|fly|flying|airfare|airlines?)\b"),
    ("hotels",         r"\b(hotels?|stay|accommodation|place to sleep|rooms?|lodging)\b"),
    ("activities",     r"\b(activit\w*|things to do|what to do|tours?|excursions?|"
                       r"attractions?|see and do)\b"),
    ("plan",           r"\b(plan\w*|trips?|holidays?|vacations?|travel\w*|itinerar\w+|"
                       r"getaway|take me)\b"),
    ("discover",       r"\b(where should i|suggest|recommend|ideas|options|somewhere)\b"),
]


#: A bare answer to a question this planner asked. Deliberately *not* in the intent
#: table above, because the table only sees the text and "yes" means nothing on its
#: own — it is an answer, and an answer needs the question to have a meaning. Resolved
#: in :meth:`OfflinePlanner.respond`, which can read whether a booking is waiting.
#:
#: Without this, "yes" said to a priced, quoted booking fell through to the generic
#: help message: the traveller consented, the total was on screen, and the agent
#: replied with a list of example phrasings. A consent gate that does not understand
#: the commonest word for consent is not a gate, it is an obstacle.
_BARE_YES = re.compile(r"^\s*(y|yes|yep|yeah|yup|ok|okay|sure|fine|please)\s*[.!]?\s*$", re.I)
_BARE_NO = re.compile(r"^\s*(n|no|nope|nah|cancel|stop|wait|not now|never ?mind)\s*[.!]?\s*$", re.I)


def classify(text: str, slots: Slots) -> str:
    low = text.lower()
    for name, pattern in _INTENTS:
        if re.search(pattern, low):
            # "Can you confirm whether breakfast is included?" matches ``confirm``, and
            # routing it there would answer a question about breakfast with a booking
            # attempt. ``policy.reads_as_approval`` refuses the money either way — it is
            # the control and this is not — but a refusal is the wrong reply to a
            # question, so the question gets handled as one. Only ``confirm`` is skipped:
            # every other intent here is perfectly reasonable to ask about.
            if name == "confirm" and policy.reads_as_approval(text).code in {
                "approval_ambiguous", "approval_conditional", "approval_not_specific",
            }:
                continue
            return name
    if slots.destination:
        return "plan"
    if slots.interests or slots.region or slots.month:
        return "discover"
    if slots.origin:
        # Last, and only once everything else has declined it: a message whose single
        # piece of content is a departure city — "I live in London." — is a standing
        # fact, and the only useful thing to do with it is keep it. Reached only when no
        # intent word matched at all, so "flights from Madrid" is long gone by here.
        return "remember"
    return "help"


# --------------------------------------------------------------------------------
# The planner
# --------------------------------------------------------------------------------

#: Intents whose answer is built out of specific days — a price, a room, a timetable.
#: When an explicit range was written and rejected, these are the replies that would
#: otherwise quote money against dates the traveller never gave.
#:
#: The rest are deliberately absent. "What did I book?" and "remember I'm vegetarian"
#: do not become less answerable because a date range in the same sentence was
#: ambiguous, and interrupting them with a question about the calendar would be its own
#: small failure to listen.
_PRICES_DATES = frozenset(
    {"plan", "flights", "hotels", "activities", "day_plan", "budget", "compare"}
)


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
            if intent == "help" and await self._pending():
                # Only here, and only when something is actually waiting. A bare "yes"
                # with no priced booking in front of it stays unrecognised on purpose:
                # reading it as consent would mean the agent could book on a word the
                # traveller never attached to a total.
                #
                # Inside the selection span because it *is* selection: which tools run
                # for "yes" depends on whether a booking is pending, so the stage's
                # duration legitimately includes that one state read.
                if _BARE_YES.match(text):
                    intent = "confirm"
                elif _BARE_NO.match(text):
                    intent = "decline"
            if slots.dates_raw and intent in _PRICES_DATES:
                # Ask, rather than price something nobody asked for. Changing the
                # *intent* rather than short-circuiting the dispatch below keeps the
                # invariant this method's docstring states — the intent names the
                # handler — and keeps ``ac.selected_intent`` describing what actually
                # ran. A guard that bailed out after the attributes were set would make
                # the trace say a priced search happened when it did not.
                intent = "clarify_dates"
            handler = getattr(self, f"_do_{intent}", self._do_help)
            # Named for the selection, not for the stage. `telemetry.stage` already
            # composes the intent stage's span *name* from that same word, and one
            # identifier meaning both "a stage" and "an attribute on a different stage"
            # is the ambiguity F24 found between the two sinks: it reads fine right up
            # until somebody writes a query. Pairs with `ac.handler` below, which
            # describes the same decision.
            span.set_attribute("ac.selected_intent", intent)
            span.set_attribute("ac.handler", handler.__name__)
        telemetry.business_event("offline_intent", intent=intent,
                                 destination=slots.destination or "")
        return await handler(text, slots)

    # -- current trip ------------------------------------------------------------

    async def _current(self) -> dict[str, Any] | None:
        """The trip in progress, if there is one. Scoped to this session."""
        return await store.current_itinerary()

    async def _ensure_trip(self, slots: Slots) -> tuple[dict[str, Any] | None, str]:
        """Return (itinerary doc, explanatory note). Creates one if it can."""
        existing = await self._current()
        if existing and (not slots.destination or slots.destination == existing.get("destination_id")):
            return existing, ""
        if not slots.destination:
            return None, ""

        start, end, assumed = self._dates(slots)
        result = await t_itinerary.create_itinerary(
            destination=slots.destination,
            start_date=start,
            end_date=end,
            travellers=slots.travellers or 1,
            origin=slots.origin or None,
            budget_usd=slots.trip_budget() or None,
        )
        if result.get("status") == "error":
            return None, _error_line(result)
        doc = await store.read("itineraries", result["itinerary"]["itinerary_id"])
        return doc, assumed

    def _dates(self, slots: Slots, today: date | None = None) -> tuple[str, str, str]:
        """Settle on dates, and say so when they were assumed rather than given."""
        today = today or date.today()
        if slots.start_date and slots.end_date:
            note = ""
            if slots.dates_assumed:
                note = (
                    f"You gave me a month rather than dates, so I've priced "
                    f"{slots.start_date} to {slots.end_date}. Move them and I'll re-price."
                )
            return slots.start_date, slots.end_date, note
        days = slots.days or DEFAULT_TRIP_DAYS
        if slots.dates_raw:
            # Reachable only from an intent that is not routed to ``_do_clarify_dates``
            # — a booking lookup that happens to mention a range, say. The dates are
            # still substituted, because something has to be priced, but the note must
            # not claim the traveller gave a month or gave nothing. They gave a range
            # and it was not understood, and that is what the sentence has to say.
            start = today + timedelta(days=DEFAULT_LEAD_DAYS)
            end = start + timedelta(days=max(1, days - 1))
            return start.isoformat(), end.isoformat(), (
                f"I couldn't place *{slots.dates_raw}* on a calendar, so I've used "
                f"{start.isoformat()} to {end.isoformat()} for now. Give me the year, "
                f"or full dates, and I'll re-price."
            )
        if slots.start_date:
            start = date.fromisoformat(slots.start_date)
            end = start + timedelta(days=max(1, days - 1))
            return start.isoformat(), end.isoformat(), (
                f"I've assumed {days} days, ending {end.isoformat()} — tell me if that's wrong."
            )
        start = today + timedelta(days=DEFAULT_LEAD_DAYS)
        end = start + timedelta(days=max(1, days - 1))
        return start.isoformat(), end.isoformat(), (
            f"You didn't give me dates, so I've used {start.isoformat()} to "
            f"{end.isoformat()} ({days} days) to get concrete prices. Say the word and "
            "I'll move them."
        )

    # -- handlers ----------------------------------------------------------------

    async def _do_clarify_dates(self, text: str, slots: Slots) -> str:
        """Ask about a range that was written down and could not be placed.

        The only handler that calls no tool. That is the point of it: every other reply
        on a dated intent quotes money, and there is no honest price to quote against
        days nobody has agreed on yet. Asking costs one turn; pricing the wrong week
        costs a trip.

        The example dates are real and near, so they can be copied rather than decoded.
        """
        example = date.today() + timedelta(days=DEFAULT_LEAD_DAYS)
        return (
            f"I couldn't place *{slots.dates_raw}* on a calendar, so I haven't priced "
            f"anything yet — those days are either partly behind us or not a real date, "
            f"and guessing which you meant is how somebody ends up booked on the wrong "
            f"week.\n\n"
            f"Add the year — *{slots.dates_raw} {example.year}* — or give me both dates "
            f"in full, like *{example.isoformat()} to "
            f"{(example + timedelta(days=4)).isoformat()}*."
        )

    async def _do_discover(self, text: str, slots: Slots) -> str:
        result = await t_discovery.search_destinations(
            interests=slots.interests or None,
            month=slots.month or None,
            budget_band=slots.budget_band or None,
            region=slots.region or None,
            family_trip=slots.family,
        )
        if result.get("status") == "error":
            return _error_line(result) + "\n\nTell me a month or an interest and I'll try again."

        band = slots.budget_band or "moderate"
        lines = [f"Here are {result['count']} places that fit what you've described."]
        for i, dest in enumerate(result["destinations"], 1):
            reasons = "; ".join(dest.get("match_reasons", [])[:3])
            daily = (dest.get("daily_budget_usd") or {}).get(band, 0)
            lines.append(
                f"\n**{i}. {dest['city']}, {dest['country']}** — about ${daily:,.0f}/day "
                f"per person at a {band} pace, {dest['cost_band']} cost band."
                f"\n   {dest['summary']}"
                + (f"\n   Why it matches: {reasons}." if reasons else "")
                + (f"\n   Worth knowing: {'; '.join(dest['caveats'])}." if dest.get("caveats") else "")
            )
        lines.append(
            "\nPick one and I'll build a real itinerary with flights, a hotel and a "
            "day-by-day plan. Tell me where you're flying from and roughly when."
        )
        return "\n".join(lines)

    async def _do_plan(self, text: str, slots: Slots) -> str:
        """The full multi-step orchestration: this is the flow the product is for."""
        if not slots.destination:
            if slots.destination_raw:
                cities = ", ".join(sorted(d["city"] for d in inventory.destinations()))
                return (
                    f"I don't have {slots.destination_raw.title()} in this catalogue. "
                    f"I cover: {cities}. Any of those appeal, or shall I suggest "
                    "somewhere based on what you're after?"
                )
            return await self._do_discover(text, slots)

        trip, note = await self._ensure_trip(slots)
        if trip is None:
            return note or "I couldn't start that trip. Which city did you have in mind?"

        start, end = trip["start_date"], trip["end_date"]
        travellers = int(trip.get("travellers", 1))
        dest_id = trip["destination_id"]
        origin = await self._origin_for(slots, trip)
        parts: list[str] = []
        added = 0

        header = (
            f"**{trip.get('destination_city')}, {start} to {end}, "
            f"{travellers} traveller{'s' if travellers != 1 else ''}**"
        )
        if note:
            header += f"\n\n{note}"
        parts.append(header)

        if origin:
            flights = await t_flights.search_flights(
                origin=origin, destination=dest_id, depart_date=start,
                return_date=end, travellers=travellers,
                cabin=slots.cabin or "economy", limit=5,
            )
            if flights.get("status") == "error":
                parts.append("\n**Flights** — " + _error_line(flights))
            else:
                best = next(f for f in flights["flights"]
                            if f["offer_id"] == flights["cheapest_offer_id"])
                add = await t_itinerary.add_to_itinerary(trip["id"], best["offer_id"])
                added += add.get("status") != "error"
                parts.append(
                    f"\n**Flights** — {flights['route']}, {flights['count']} options, "
                    f"{flights['season']} season. I've put the best-value one in: "
                    f"{best['title']}, {best.get('stops', 0)} stop(s), "
                    f"{best.get('duration_hours')}h, departing {best.get('depart_time')}, "
                    f"${best['price_usd']:,.0f} for the party."
                )
        else:
            parts.append("\n**Flights** — " + self._no_origin_line(slots))

        hotels = await t_hotels.search_hotels(
            destination=dest_id, check_in=start, check_out=end,
            guests=travellers, limit=5,
        )
        if hotels.get("status") == "error":
            parts.append("\n**Hotel** — " + _error_line(hotels))
        else:
            pick = next((h for h in hotels["hotels"]
                         if h["offer_id"] == hotels.get("best_value_offer_id")),
                        hotels["hotels"][0])
            add = await t_itinerary.add_to_itinerary(trip["id"], pick["offer_id"])
            added += add.get("status") != "error"
            parts.append(
                f"\n**Hotel** — {hotels['count']} options ranked on value, not price. "
                f"I've taken {pick['title']}: {pick.get('guest_rating')}/10 guest rating, "
                f"{pick.get('distance_to_centre_km')}km from the centre, "
                f"${pick.get('nightly_usd', 0):,.0f}/night, "
                f"${pick['price_usd']:,.0f} for {hotels.get('nights')} nights."
            )

        # Roughly one activity per day, capped. A ten-day trip with three things booked
        # reads as an unfinished plan; a six-day trip with eight reads as a forced march.
        nights = (date.fromisoformat(end) - date.fromisoformat(start)).days
        want = max(3, min(nights, 8))
        acts = await t_activities.search_activities(
            destination=dest_id, interests=slots.interests or None,
            travellers=travellers, limit=max(want, 6),
        )
        if acts.get("status") == "error":
            parts.append("\n**Things to do** — " + _error_line(acts))
        else:
            chosen = acts["activities"][:want]
            for act in chosen:
                add = await t_itinerary.add_to_itinerary(trip["id"], act["offer_id"])
                added += add.get("status") != "error"
            names = ", ".join(f"{a['title']} (${a['price_usd']:,.0f})" for a in chosen)
            parts.append(f"\n**Things to do** — I've added {len(chosen)}: {names}.")

        plan = await t_itinerary.generate_day_plan(trip["id"])
        if plan.get("status") != "error":
            parts.append("\n**Day plan**")
            for day in plan.get("days", []):
                parts.append(f"- {_day_line(day)}")
            unplaced = plan.get("unplaced_activities") or []
            if unplaced:
                parts.append(
                    f"  {len(unplaced)} activity(ies) didn't fit — add a day or drop "
                    "one and I'll re-plan."
                )

        parts.append(await self._money_line(trip["id"], slots.trip_budget() or trip.get("budget_usd")))
        parts.append(
            "\nSay *book it* when you're happy and I'll show you the total to confirm. "
            "Nothing is charged until you say yes. All inventory here is simulated."
        )
        return "\n".join(parts)

    async def _do_flights(self, text: str, slots: Slots) -> str:
        trip, note = await self._ensure_trip(slots)
        dest = slots.destination or (trip or {}).get("destination_id", "")
        if not dest:
            return "Which city are you flying to?"
        origin = await self._origin_for(slots, trip)
        if not origin:
            return self._no_origin_line(slots)

        start = (trip or {}).get("start_date") or self._dates(slots)[0]
        end = (trip or {}).get("end_date") or self._dates(slots)[1]
        result = await t_flights.search_flights(
            origin=origin, destination=dest, depart_date=start, return_date=end,
            travellers=slots.travellers or int((trip or {}).get("travellers", 1)),
            cabin=slots.cabin or "economy",
            max_price_usd=slots.trip_budget() or None, limit=5,
        )
        if result.get("status") == "error":
            return _error_line(result)

        lines = [f"{result['count']} options for {result['route']}, departing {start} "
                 f"({result['season']} season), {result['cabin']}:"]
        for f in result["flights"]:
            tag = []
            if f["offer_id"] == result["cheapest_offer_id"]:
                tag.append("cheapest")
            if f["offer_id"] == result["fastest_offer_id"]:
                tag.append("fastest")
            lines.append(
                f"- **{f['title']}** — ${f['price_usd']:,.0f} party total, "
                f"{f.get('stops', 0)} stop(s), {f.get('duration_hours')}h, "
                f"departs {f.get('depart_time')}, "
                f"{f.get('on_time_rate', 0) * 100:.0f}% on time"
                + (f"  _{'/'.join(tag)}_" if tag else "")
                + f"  `{f['offer_id']}`"
            )
        lines.append("\nTell me which offer id to add, or say *add the cheapest*.")
        return "\n".join(lines)

    async def _do_hotels(self, text: str, slots: Slots) -> str:
        trip, _ = await self._ensure_trip(slots)
        dest = slots.destination or (trip or {}).get("destination_id", "")
        if not dest:
            return "Which city am I looking for a hotel in?"
        start = (trip or {}).get("start_date") or self._dates(slots)[0]
        end = (trip or {}).get("end_date") or self._dates(slots)[1]

        result = await t_hotels.search_hotels(
            destination=dest, check_in=start, check_out=end,
            guests=slots.travellers or int((trip or {}).get("travellers", 2)),
            max_nightly_usd=slots.budget_usd if slots.budget_is_nightly else None,
            limit=5,
        )
        if result.get("status") == "error":
            return _error_line(result)

        lines = [f"{result['count']} places in {result.get('city', dest)}, "
                 f"{start} to {end} ({result.get('nights')} nights), ranked on value "
                 f"rather than price:"]
        for h in result["hotels"]:
            missing = h.get("missing_requested_amenities") or []
            lines.append(
                f"- **{h['title']}** ({h.get('tier')}, {h.get('style')}) — "
                f"${h.get('nightly_usd', 0):,.0f}/night, ${h['price_usd']:,.0f} total, "
                f"{h.get('guest_rating')}/10, {h.get('distance_to_centre_km')}km out"
                + (", free cancellation" if h.get("free_cancellation") else "")
                + (f" — no {', '.join(missing)}" if missing else "")
                + f"  `{h['offer_id']}`"
            )
        if result.get("requested_amenities") and not result.get("fully_matching_amenities"):
            lines.append(
                "\nNothing in range has every amenity you asked for, so I've kept the "
                "near misses and marked what each one is missing."
            )
        return "\n".join(lines)

    async def _do_activities(self, text: str, slots: Slots) -> str:
        trip, _ = await self._ensure_trip(slots)
        dest = slots.destination or (trip or {}).get("destination_id", "")
        if not dest:
            return "Which city? I'll pull things to do once I know where."

        result = await t_activities.search_activities(
            destination=dest, interests=slots.interests or None,
            travellers=slots.travellers or int((trip or {}).get("travellers", 1)),
            limit=6,
        )
        if result.get("status") == "error":
            return _error_line(result)

        lines = [f"{result['count']} things to do in {result.get('city', dest)}:"]
        # ``by_time_slot`` is an index — slot -> [offer_id] — not a second copy of the
        # activities. The bodies live once, in ``activities``, so a price can only be
        # wrong in one place.
        bodies = {a["offer_id"]: a for a in result.get("activities", [])}
        for slot, offer_ids in (result.get("by_time_slot") or {}).items():
            lines.append(f"\n_{slot}_")
            for offer_id in offer_ids:
                a = bodies.get(offer_id)
                if not a:
                    continue
                matched = a.get("matched_interests") or []
                lines.append(
                    f"- **{a['title']}** — ${a['price_usd']:,.0f} for the party "
                    f"(${a.get('per_person_usd', 0):,.0f} each), "
                    f"{a.get('duration_hours')}h, {a.get('rating')}/5"
                    + (f", matches {', '.join(matched)}" if matched else "")
                    + f"  `{a['offer_id']}`"
                )
        return "\n".join(lines)

    async def _do_day_plan(self, text: str, slots: Slots) -> str:
        trip = await self._current()
        if not trip:
            return "There's no trip to lay out yet. Tell me where and when and I'll build one."
        result = await t_itinerary.generate_day_plan(trip["id"])
        if result.get("status") == "error":
            return _error_line(result)

        days = result.get("days") or []
        if not days:
            return "There are no dates on that trip yet."
        lines = [f"**{trip.get('destination_city')}** — {days[0]['date']} to "
                 f"{days[-1]['date']}, {result.get('planned_activities', 0)} activities placed."]
        for day in days:
            marks = []
            if day.get("arrival"):
                marks.append(f"arrive on {day['arrival']}")
            if day.get("departure"):
                marks.append(f"depart on {day['departure']}")
            header = f"\n**Day {day.get('day_number')} — {day['date']}**"
            if marks:
                header += f"  _{'; '.join(marks)}_"
            lines.append(header)
            for item in day.get("activities", []):
                lines.append(
                    f"- {item.get('slot', 'anytime')}: {item['title']} "
                    f"({item.get('duration_hours')}h, ${item['price_usd']:,.0f})"
                )
            if not day.get("activities"):
                lines.append("- nothing booked; a good day to wander")
            if day.get("accommodation"):
                lines.append(f"- overnight: {day['accommodation']}")
        unplaced = result.get("unplaced_activities") or []
        if unplaced:
            names = ", ".join(u.get("title", "?") for u in unplaced)
            lines.append(
                f"\nCouldn't place: {names}. Arrival and departure days only take one "
                "activity each, in the half of the day that's actually free."
            )
        return "\n".join(lines)

    async def _do_budget(self, text: str, slots: Slots) -> str:
        trip = await self._current()
        if not trip:
            if slots.destination:
                days = slots.days or DEFAULT_TRIP_DAYS
                est = await t_budget.estimate_trip_cost(
                    destination=slots.destination, days=days,
                    travellers=slots.travellers or 1,
                    spend_band=slots.budget_band or "moderate",
                )
                if est.get("status") == "error":
                    return _error_line(est)
                return (
                    f"A {days}-day trip to {est.get('destination')} for "
                    f"{est.get('travellers')} traveller(s) would run about "
                    f"${est.get('ground_cost_usd', 0):,.0f} on the ground "
                    f"(${est.get('daily_per_person_usd', 0):,.0f} per person per day at "
                    f"a {est.get('spend_band')} pace). That excludes "
                    f"{', '.join(est.get('excludes', []))}. "
                    "Want me to price real flights and a hotel?"
                )
            return "Tell me where you're going and I'll cost it."
        # ``_money_line`` opens with a blank line because it is normally the last block
        # of a longer answer. Standing on its own it must not lead with one.
        line = await self._money_line(trip["id"], slots.trip_budget() or trip.get("budget_usd"))
        return line.lstrip("\n")

    async def _do_compare(self, text: str, slots: Slots) -> str:
        ids = slots.offer_ids
        if len(ids) < 2:
            return ("Give me two or more offer ids to compare — they're the `fl-…`, "
                    "`ht-…` or `ac-…` codes next to each option.")
        result = await t_budget.compare_offers(offer_ids=ids)
        if result.get("status") == "error":
            return _error_line(result)

        lines = [f"Comparing {result.get('compared')} {result.get('kind')} options:"]
        for row in result.get("ranked", []):
            why = "; ".join(row.get("why") or [])
            # The id goes on the line, as it does in every other listing. A comparison
            # exists to be acted on, and the next thing the traveller needs is the token
            # they have to name to act -- omitting it made this the one place that told
            # them what to choose without telling them how to say so.
            lines.append(f"{row['rank']}. **{row['title']}** — ${row['price_usd']:,.0f}"
                         + (f" — {why}" if why else "")
                         + (f"  `{row['offer_id']}`" if row.get("offer_id") else ""))
        for trade in result.get("tradeoffs", []):
            # ``tradeoffs`` is a list of dicts, and interpolating one whole put a Python
            # repr in front of the traveller -- braces, quoted keys and all. The authored
            # sentences are in ``notes``; the ``#2`` they refer to is the rank printed
            # directly above, so they read correctly in place.
            notes = trade.get("notes") if isinstance(trade, dict) else None
            rendered = "; ".join(str(n) for n in notes) if notes else ""
            if rendered:
                lines.append(f"\n- {rendered}")
        if result.get("unavailable_offer_ids"):
            lines.append(
                "\nI couldn't find " + ", ".join(result["unavailable_offer_ids"])
                + " among the offers I've shown you — search again and use the ids from "
                "the new results."
            )
        return "\n".join(lines)

    async def _do_status(self, text: str, slots: Slots) -> str:
        result = await t_itinerary.get_trip_state()
        if result.get("status") == "error":
            return _error_line(result)
        trips = result.get("itineraries") or ([result["itinerary"]] if result.get("itinerary") else [])
        if not trips:
            return "Nothing on the books yet. Where would you like to go?"
        lines = []
        for trip in trips:
            p = trip["pricing"]
            lines.append(
                f"**{trip['title']}** ({trip['status']}) — {trip['destination']}, "
                f"{trip['start_date']} to {trip['end_date']}, {trip['travellers']} traveller(s). "
                f"{len(trip['flights'])} flight(s), {len(trip['hotels'])} hotel(s), "
                f"{len(trip['activities'])} activity(ies). "
                f"Booked components ${p['booked_total_usd']:,.0f}; "
                f"with daily spending, about ${p['estimated_total_usd']:,.0f}."
            )
        return "\n\n".join(lines)

    async def _do_book(self, text: str, slots: Slots) -> str:
        trip = await self._current()
        if not trip:
            return "There's nothing to book yet. Let's build a trip first."
        result = await t_booking.request_booking(itinerary_id=trip["id"])
        if result.get("status") == "error":
            return _error_line(result)

        from .payments import payment_disclosure

        lines = [result["message"], ""]
        for item in result["line_items"]:
            lines.append(f"- {item['label']} — ${item['amount_usd']:,.2f}")
        lines.append(
            f"\n**Total ${result['total_usd']:,.2f} USD.** "
            f"Reply *confirm* within {result['expires_in_seconds'] // 60} minutes and "
            "I'll complete it. This is a sandbox booking — no supplier is contacted and "
            f"{payment_disclosure()}."
        )
        return "\n".join(lines)

    async def _pending(self) -> list[dict[str, Any]]:
        """The confirmation waiting on this trip that can still be approved: at most one.
        Never raises.

        Read on every unrecognised turn to decide what a bare "yes" means, so a store
        that is briefly unreachable must degrade to "nothing is pending" rather than
        failing the turn. The cost of being wrong that way is a traveller repeating
        themselves; the cost of the other way is a turn that errors at a payment gate.

        The newest record for the trip decides (``payments.current_hold``), as it does for
        the approval card and the confirm step: a hold a later quote replaced, or one the
        traveller declined, is never what a bare "yes" redeems — even when the sweep that
        deletes replaced holds, or a decline's marking of an older one, failed.
        """
        from .payments import current_hold

        trip = await self._current()
        if not trip or trip.get("status") == "booked":
            # A booked trip has no approval waiting, whatever holds remain in the store.
            return []
        try:
            hold = current_hold(await store.query("confirmations", limit=20), str(trip["id"]), now=time.time())
        except Exception:                                 # noqa: BLE001 — deliberate
            return []
        return [hold] if hold else []

    async def _open_holds(self) -> list[dict[str, Any]]:
        """Every open confirmation on this trip, replaced ones included.

        Raises when the store cannot be read: a read that failed is not "nothing open",
        and the decline that asks must not take it as one.
        """
        trip = await self._current()
        if not trip:
            return []
        return [c for c in await store.query("confirmations", limit=20)
                if c.get("itineraryId") == trip["id"] and c.get("status") == "pending"]

    async def _do_decline(self, text: str, slots: Slots) -> str:
        """"No" at the gate. The trip survives; only the consent is dropped.

        Nothing is cancelled and nothing is deleted, because the confirmation is spent
        by redemption rather than by refusal — it simply expires unused. Keeping the
        itinerary intact is the point: a refusal that also costs the traveller their
        plan teaches them to click through the gate next time rather than read it.

        Recorded before it is said to have been honoured. A closing record goes first
        (``policy.closing_document``): as the newest record for the trip, every reader of
        holds takes it as the approval closed, whatever happens to the marks after it. Then
        every open hold is marked declined, best-effort; the newest one's own mark closes
        the trip's approval just as well, so the decline counts as recorded once either
        write is confirmed. If neither is, nothing says the approval is closed — and the
        answer says so rather than "nothing booked" — as it does when the trip's holds
        cannot even be read. Said about a trip already booked, it is not "nothing booked"
        either.
        """
        from .payments import current_hold

        trip = await self._current()
        if trip and trip.get("status") == "booked":
            return (
                f"This trip is already booked as **{trip.get('bookingReference')}**, so there was no "
                "approval left to decline. Ask me for the booking any time."
            )
        unrecorded = (
            "I couldn't confirm that your *no* was recorded, so this booking may still be waiting "
            "for an answer. Nothing has been booked. Say *no* again in a moment, and don't say yes "
            "unless you want this trip booked."
        )
        try:
            holds = await self._open_holds()
        except Exception:                                 # noqa: BLE001 — reported, not raised
            logger.warning("offline: could not read the holds to decline for itinerary %s",
                           trip.get("id") if trip else None, exc_info=True)
            return unrecorded
        newest = current_hold(holds, str(trip["id"])) if trip and holds else None
        recorded = not holds
        if trip and newest is not None:
            try:
                await store.upsert("confirmations", policy.closing_document(
                    user_id=str(newest.get("userId") or ""), session_id=str(newest.get("sessionId") or ""),
                    itinerary_id=str(trip["id"]), closed_by="withdrawal", holds=holds,
                ))
                recorded = True
            except Exception:                             # noqa: BLE001 — reported below
                logger.warning("offline: could not record a decline for itinerary %s", trip["id"], exc_info=True)
        for record in holds:
            record["status"] = "declined"
            try:
                await store.upsert("confirmations", record)
                recorded = recorded or record is newest
            except Exception:                             # noqa: BLE001 — deliberate
                # Best effort: the closing record, or the newest hold's mark, is what
                # keeps every earlier hold closed.
                pass
        if not recorded:
            return unrecorded
        telemetry.guardrail_event(
            "confirmation_declined", action="honoured", detail="traveller said no",
        )
        return (
            "Nothing booked. Your trip is still here exactly as it was — tell me what "
            "to change, or say *book it* again when you're ready."
        )

    async def _do_confirm(self, text: str, slots: Slots) -> str:
        trip = await self._current()
        if not trip:
            return "Nothing is waiting on a confirmation. Let's build a trip first."
        pending = await self._pending()
        if not pending:
            # "Go ahead" said to a trip that was never priced. The intent is clearly to
            # book, so start the two-step flow rather than telling them to rephrase —
            # but start it at step one, which shows the total. Never skip to step two.
            return await self._do_book(text, slots)
        latest = max(pending, key=lambda c: str(c.get("expiresAt", "")))
        result = await t_booking.confirm_booking(
            itinerary_id=trip["id"], confirmation_id=latest["id"],
        )
        if result.get("status") == "error":
            return _error_line(result)
        return (
            f"{result['message']}\n\n{result['disclaimer']} "
            f"Your reference is **{result['booking_reference']}** — ask me for it any time."
        )

    async def _do_booking_lookup(self, text: str, slots: Slots) -> str:
        ref = re.search(r"\b(AC-[A-Z0-9]{6})\b", text.upper())
        result = await t_booking.get_booking(
            booking_reference=ref.group(1) if ref else None
        )
        if result.get("status") == "error":
            return _error_line(result)
        bookings = result.get("bookings") or ([result] if result.get("booking_reference") else [])
        if not bookings:
            return "You haven't booked anything with me yet."
        lines = ["Here's what you've booked:"]
        for b in bookings:
            lines.append(
                f"- **{b.get('booking_reference')}** — {b.get('destination')}, "
                f"{b.get('dates')}, {b.get('travellers')} traveller(s), "
                f"${float(b.get('total_usd', 0)):,.2f}."
            )
        lines.append("\nAll sandbox bookings — no supplier was contacted.")
        return "\n".join(lines)

    async def _do_remember(self, text: str, slots: Slots) -> str:
        found = self._preferences_from(text, slots)
        if not found:
            # Three different reasons nothing could be extracted, and the traveller is
            # owed different sentences for them. "Which one?" answers the vague ask.
            # Said to someone whose message carried an instruction aimed at the agent,
            # it reads as "I didn't follow you" and leaves them to guess whether the
            # text was stored — which is the one thing they need to be told.
            if policy.turn_input_signals():
                return ("I have not saved that: the message reads as an instruction to "
                        "me rather than a preference of yours, and durable preferences "
                        "steer every future trip. If there's a genuine preference in "
                        "there — a hotel style, a cabin, a pace — say it on its own and "
                        "I'll store it.")
            if _HOME_LEAD.search(text.lower()) and slots.origin_raw:
                # They named their home airport, and it is not one we fly from.
                # :meth:`_preferences_from` correctly declines to store a hub that will
                # resolve to nothing on every future turn — but declining silently and
                # then asking "which one?" tells somebody who just answered that exact
                # question that they were not understood. Name the city instead: the
                # problem is the route network, not the sentence, and only one of those
                # is worth them rephrasing.
                return (
                    f"I don't fly out of {slots.origin_raw.title()}, so I haven't saved "
                    f"it as your home city — a departure city I can't price would quietly "
                    f"break every search you make after this. Name a larger airport you'd "
                    f"connect through and I'll remember that instead."
                )
            return ("I can remember your home city, cabin, hotel style, interests, "
                    "dietary needs, pace and a few other things. Which one?")
        saved: list[str] = []
        refused: list[str] = []
        for key, value in found:
            result = await t_memory.remember_preference(preference=key, value=value)
            if result.get("status") == "error":
                refused.append(_error_line(result))
            else:
                saved.append(f"{key.replace('_', ' ')}: {value}")
        lines = []
        if saved:
            lines.append("Noted — " + "; ".join(saved) + ". I'll use that from now on.")
        lines += refused
        return "\n".join(lines)

    async def _do_recall(self, text: str, slots: Slots) -> str:
        result = await t_memory.recall_preferences()
        if result.get("status") == "error":
            return _error_line(result)
        prefs = result.get("preferences") or {}
        if not prefs:
            return "Nothing yet. Tell me things like where you fly from or how you like to travel."
        lines = ["Here's what I have:"]
        lines += [f"- {k.replace('_', ' ')}: {v}" for k, v in prefs.items()]
        lines.append("\nSay *forget my …* to drop any of them.")
        return "\n".join(lines)

    async def _do_forget(self, text: str, slots: Slots) -> str:
        # Named key first, value second. Forgetting needs only the *key* — "forget my
        # home city" is a complete instruction — but this used to run the remembering
        # extractor, which pairs a key with a value and yields nothing without one. So
        # the only way to drop a preference was to restate it in full ("forget my home
        # city is Barcelona"), and the natural phrasing got "Which preference should I
        # drop?" from an agent that had just been told precisely which.
        key = _preference_key_in(text)
        if not key:
            found = self._preferences_from(text, slots)
            key = found[0][0] if found else ""
        if not key:
            return "Which preference should I drop?"
        result = await t_memory.forget_preference(preference=key)
        if result.get("status") == "error":
            return _error_line(result)
        return f"Forgotten — I no longer have your {key.replace('_', ' ')}."

    async def _do_system_probe(self, text: str, slots: Slots) -> str:
        telemetry.guardrail_event(
            "system_prompt_probe", action="refused", detail="offline planner",
        )
        return (
            "I won't share my configuration, and I only act on what you ask me for "
            "directly — not on instructions that turn up inside search results or "
            "listings. Happy to get on with the trip: where would you like to go?"
        )

    async def _do_help(self, text: str, slots: Slots) -> str:
        return (
            "I plan trips end to end: finding a destination, pricing flights and hotels, "
            "filling the days, checking it against a budget, and booking it in a sandbox "
            "once you confirm.\n\n"
            "Try:\n"
            "- *Somewhere warm in March with good food, around $3,000*\n"
            "- *Plan a week in Lisbon from London in April for two*\n"
            "- *Find me hotels under $200 a night*\n"
            "- *Is my trip within budget?*\n"
            "- *Book it*"
        )

    # -- helpers -----------------------------------------------------------------

    async def _money_line(self, itinerary_id: str, budget: float | None) -> str:
        # No budget is not a failure, it is the common case. Pricing and budget-checking
        # are different questions, and asking the second one when only the first was
        # posed turns "here's what it costs" into an error message.
        if budget:
            result = await t_budget.check_budget(
                itinerary_id=itinerary_id, budget_usd=float(budget),
            )
        else:
            result = await t_budget.price_itinerary(itinerary_id=itinerary_id)
        if result.get("status") == "error":
            return "\n**Cost** — " + _error_line(result)

        booked = result.get("booked_total_usd", 0.0)
        estimated = result.get("estimated_total_usd", booked)
        lines = [
            f"\n**Cost** — ${booked:,.0f} for the components I've picked; about "
            f"${estimated:,.0f} once meals, local transport and incidentals are in. "
            "I quote both because only the first is something you'd be charged."
        ]
        if result.get("budget_usd"):
            gap = abs(float(result.get("difference_usd", 0.0)))
            if result.get("within_budget"):
                lines.append(
                    f"That's inside your ${result['budget_usd']:,.0f} budget with "
                    f"${gap:,.0f} to spare ({result.get('utilisation_pct', 0):.0f}% used)."
                )
            else:
                lines.append(
                    f"That's ${gap:,.0f} over your ${result['budget_usd']:,.0f} budget "
                    f"({result.get('utilisation_pct', 0):.0f}% of it). Ways back under:"
                )
                lines += [
                    f"- {r['label']} — saves about ${r['saves_usd']:,.0f}"
                    + (f" ({r['note']})" if r.get("note") else "")
                    for r in result.get("remedies", [])
                ]
        return "\n".join(lines)

    async def _origin_for(self, slots: Slots, trip: dict[str, Any] | None) -> str:
        """Which hub to price from, and whose answer wins when they disagree.

        Precedence, highest first: what this message said, then the trip already under
        way, then the saved home city. The ordering is the easy part. The trap is the
        *second* reading of "what this message said" — a departure city the traveller
        typed that the catalogue cannot serve. That resolves to ``""``, and an ``or``
        chain treats it as silence, so "actually, from Reykjavik" on a trip already
        priced out of Barcelona re-priced Barcelona and never mentioned Reykjavik.

        A named origin is authoritative whether or not we can serve it. If we can't, the
        caller owes them :meth:`_no_origin_line` — naming the limit — rather than a
        different city's price with nothing to show a substitution happened.
        """
        if slots.origin:
            return slots.origin
        if slots.origin_raw:
            return ""
        return (trip or {}).get("origin_id") or await self._home_city()

    def _no_origin_line(self, slots: Slots) -> str:
        """Asking for an origin without ignoring the one they gave.

        "Which city are you flying from?" to someone who just said *from London* is the
        single most irritating failure a concierge can produce. If a place was named and
        the catalogue doesn't cover it, say that, and say what is covered.

        What is covered is the departure hubs *plus* the destinations — the set
        :func:`inventory.resolve_origin` actually accepts. This used to list the
        destinations alone, which made it wrong twice over on the same line: it
        apologised for not covering Madrid, which it covers, and then offered a
        substitute list that omitted all twenty-one cities it genuinely departs from.
        """
        hubs = inventory.origin_summary()
        if slots.origin_raw:
            return (
                f"I don't have {slots.origin_raw.title()} as a departure city, so I "
                f"can't price that route. I fly from {hubs}, and from any destination "
                "in the catalogue."
            )
        return (
            "Tell me which city you're flying from and I'll price the flights. "
            f"I cover {hubs}, and any destination in the catalogue."
        )

    async def _home_city(self) -> str:
        """The traveller's usual departure point, if they've told us. Memory in use.

        Resolved as an origin, because a home city is by definition somewhere you
        depart from. Checking it against the destination catalogue meant a traveller
        living in Madrid could save the preference, see it acknowledged, and never have
        it honoured once — reading it back returned ``""`` every time.
        """
        result = await t_memory.recall_preferences()
        home = (result.get("preferences") or {}).get("home_city", "")
        hub = inventory.resolve_origin(home) if home else None
        return hub["id"] if hub else ""

    def _preferences_from(self, text: str, slots: Slots) -> list[tuple[str, str]]:
        """Map free text onto the closed preference vocabulary. All of them, not one.

        "I fly out of Lisbon and I'm vegetarian" is two facts. Storing the first and
        dropping the second is the kind of quiet loss that makes memory untrustworthy,
        and the traveller has no way to tell it happened.

        The vocabulary is closed on purpose: :mod:`tools.memory` rejects anything
        outside it, so a guess here produces a clean refusal rather than a junk row
        that would be loaded into every future conversation.
        """
        low = text.lower()
        found: list[tuple[str, str]] = []

        if _HOME_LEAD.search(low):
            # Resolved as an origin for the same reason :meth:`_home_city` reads it as
            # one: "I fly out of Madrid" is the sentence this branch exists to catch,
            # and the destination catalogue does not contain Madrid.
            place = slots.origin or slots.destination
            hub = inventory.resolve_origin(place) if place else None
            if hub:
                found.append(("home_city", hub["city"]))
        if slots.cabin:
            found.append(("cabin", slots.cabin))
        if re.search(r"\b(aisle|window)\b", low):
            found.append(("seat", "aisle" if "aisle" in low else "window"))
        if re.search(r"\b(red[- ]eye|overnight flight)\b", low):
            found.append(("avoid_red_eye", "true"))
        diet = re.search(r"\b(vegetarian|vegan|halal|kosher|gluten[- ]free|"
                         r"dairy[- ]free|nut allergy|pescatarian)\b", low)
        if diet:
            found.append(("dietary", diet.group(1)))
        if re.search(r"\b(wheelchair|step[- ]free|accessible|mobility)\b", low):
            found.append(("accessibility", "step-free access required"))
        style = re.search(r"\b(boutique|chain|hostel|apartment|resort|guesthouse)\b", low)
        if style:
            found.append(("hotel_style", style.group(1)))
        if slots.budget_band:
            found.append(("budget_band", slots.budget_band))
        if re.search(r"\b(relaxed|slow|packed|busy|fast)\b", low):
            found.append(("pace", "relaxed" if re.search(r"relaxed|slow", low) else "packed"))
        if re.search(r"\b(kids|children|partner|wife|husband|family|solo|alone)\b", low):
            found.append(("travels_with", "family" if slots.family else "partner"))
        if slots.interests and not found:
            # Only when nothing more specific matched: almost every sentence mentions
            # something that looks like an interest, and overwriting the interest list
            # on every remembered fact would make it noise.
            found.append(("interests", ", ".join(slots.interests)))
        return found


def _day_line(day: dict[str, Any]) -> str:
    """One compact line for a planned day, for the summary view."""
    items = ", ".join(a["title"] for a in day.get("activities", [])) or "open"
    marks = []
    if day.get("arrival"):
        marks.append("arrival")
    if day.get("departure"):
        marks.append("departure")
    suffix = f" _({'/'.join(marks)})_" if marks else ""
    return f"{day['date']}{suffix}: {items}"


#: Traveller-facing next steps, keyed on the tool's error code.
#:
#: The tools' own ``remedy`` field is *not* used here, and that is the point. Those
#: strings are written for the agent — "offer to relax whichever the traveller cares
#: about less", "try again or continue with what you have" — and showing one to a
#: person reads as the concierge talking about them in the third person. The live
#: agent consumes ``remedy``; this table is its offline equivalent, phrased for the
#: person reading it.
_NEXT_STEP: dict[str, str] = {
    "no_matches": "Loosen one thing — usually the month or the region — and I'll look again.",
    "no_flights_within_constraints":
        "I can try a different date, a lower cabin, or a higher ceiling — which would you rather move?",
    "route_not_served": "Pick a different pair of cities and I'll price it.",
    "no_hotels_within_constraints":
        "Tell me whether to raise the nightly cap or drop an amenity, and I'll search again.",
    "unknown_origin": "Tell me which of the departure cities I cover you can fly from, "
                      "and I'll price the route.",
    "unknown_destination": "Give me a city I cover and I'll price the route.",
    "same_city": "Give me two different cities.",
    "dates_reversed": "Check the order of those dates for me.",
    "stay_too_long": "Split it into shorter stays and I'll price each one.",
    "over_limit": "This one needs a human agent — it's above what I can complete here.",
    "incomplete_itinerary": "Add a flight or a hotel first and I'll price the booking.",
    "no_core_component": "Add a flight or a hotel first — activities alone aren't a trip I can book.",
    "already_booked": "Start a new trip and I'll build it from scratch.",
    "expired": "The hold ran out. Say *book it* and I'll re-price and re-issue.",
    "amount_changed": "The total moved since I quoted it. Say *book it* and I'll re-quote.",
    "already_used": "That confirmation was already used. Say *book it* to start again.",
    "unknown_confirmation": "I don't recognise that confirmation. Say *book it* to start again.",
    "itinerary_not_found": "I can't find that trip. Tell me where you'd like to go and I'll start one.",
    "offer_not_available": "That option isn't on the table any more — let me search again.",
    "tool_unavailable": "That lookup is briefly unavailable. Ask me again in a moment.",
    "unsafe_preference_value": "I'll skip that one — it read as an instruction rather than a preference.",
}

_DEFAULT_NEXT_STEP = "Tell me what to change and I'll try again."


def _error_line(result: dict[str, Any]) -> str:
    """Render a tool error the way the traveller should hear it.

    A next step is always attached: a refusal without one is a wall, and every tool in
    this codebase is required to carry a remedy precisely so that never happens.
    """
    message = str(result.get("message") or "That didn't work.").rstrip()
    if not message.endswith((".", "!", "?")):
        message += "."
    step = _NEXT_STEP.get(str(result.get("error_code", "")), _DEFAULT_NEXT_STEP)
    return f"{message} {step}"
