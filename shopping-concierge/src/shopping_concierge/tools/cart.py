"""The cart — the piece of state a shopping conversation is actually about.

One cart per session, created on first add. There is no ``create_cart`` tool, and that
is a deliberate reduction of the tool surface rather than an omission: a separate
create step is a step the model can forget, and "you must create a cart first" is an
error message that exists only because the design made it possible. Creation is a
side-effect of the first ``add_to_cart``, and the ``cart_created`` business event fires
there, so the funnel still counts it.

## Prices are never taken from the model

Every tool here takes a ``product_id`` and a quantity. None of them takes a price.
The price is read from the catalogue at the moment the line is written and re-read
again at every pricing call — see ``pricing.price_cart``. A tool signature that
accepted ``unit_price_usd`` would be a parameter an injected instruction could aim at,
and the cheapest possible attack on a shopping agent is to talk it into a discount.

## Session, not shopper

The cart is scoped by ``sessionId`` as well as by the partition key. Two browser tabs
are two carts. Without that, the gift being priced in one tab lands in the order placed
from the other — and in the default demo configuration, where every visitor falls back
to one shopper id, it would be *every* visitor sharing one cart.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

from .. import catalog, offercache, policy, pricing, store, telemetry
from ..config import settings
from . import ToolError, shop_tool


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _as_int(value: Any) -> Any:
    """Coerce ``"2"`` to ``2``, and leave anything else alone for policy to refuse.

    The schema says ``int`` and the model still sends ``"2"`` often enough to matter.
    Coercing here rather than inside ``policy.check_quantity`` keeps the policy
    function strict — it is also called from places where a string genuinely is a bug —
    while sparing the shopper a refusal caused by JSON typing rather than by intent.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        text = value.strip()
        if text.lstrip("+-").isdigit():
            return int(text)
    return value


#: Serialises find-or-create so one session cannot end up with two carts.
#:
#: The failure it prevents was reproduced, not imagined. "Add the laptop and the case"
#: on a fresh session is two ``add_to_cart`` calls in one assistant message, run
#: concurrently; both look for a cart, both find none, and both create one. Two carts
#: exist, each holding one line, both calls report success with a plausible running
#: total, and ``view_cart`` afterwards shows whichever the session query happens to
#: return first — one product, silently. No etag can catch this: the two writes are to
#: *different documents* and neither is stale.
#:
#: One lock rather than one per session, deliberately. The critical section is a
#: session query and at most one create, so the contention it adds is small and the
#: bookkeeping a keyed map would need — eviction, or an entry retained per session for
#: the life of the process — costs more than it saves.
#:
#: Its boundary, stated plainly: this is an in-process lock and it closes the
#: in-process race, which is the one that exists here, because every tool call in an
#: assistant message is executed by a single request handler. Two *replicas* creating a
#: cart for the same session at the same instant are not touched by it at all — a lock
#: in one interpreter has no opinion about what another interpreter is doing. That half
#: is closed by :func:`cart_document_id` and the conditional create below, and the lock
#: is retained because it is cheaper: it keeps the common in-process case from reaching
#: the store to be refused.
_CREATE_LOCK = asyncio.Lock()

#: How many carts one session may get through before this gives up. Each checkout
#: retires a generation, so the bound is "orders placed in a single session", and
#: fifty is far past any real one while still being a bound rather than a loop that
#: can run forever against a store that keeps answering "already exists".
_MAX_CART_GENERATIONS = 50


def cart_document_id(user_id: str, session_id: str, generation: int = 0) -> str:
    """The document id this session's cart must have — the same one on every replica.

    Derived rather than random, for the reason ``checkout.order_document_id`` is: two
    callers who each believe they are starting this session's cart ask the store to
    create the *same* document, so it is in a position to refuse the second. The
    ``uuid4`` this replaces handed them two different ids, and no store can be asked to
    notice that two writes to two ids were meant to be one cart. The in-process lock
    above closed that race for two coroutines in one handler and could not close it for
    two replicas, because the thing it serialises does not span processes.

    ``generation`` is what keeps the id derivable *and* lets one session own more than
    one cart over its life. A session that checks out and then adds something else needs
    a second cart; without a generation the derived id would collide with the ordered one
    forever, and the shopper could never start another. It is part of the key rather than
    a suffix on a retry so that the second cart is equally derivable — both replicas
    walking the same sequence arrive at the same candidate.

    Twelve hex characters matches the width the random ids used, so nothing downstream
    that carries a cart id sees a different shape. Collision resistance is not the
    property being managed — the container is partitioned on ``userId``, so the only
    collisions that could matter are between two sessions of the same shopper.
    """
    key = f"{user_id}\x1f{session_id}\x1f{int(generation)}"
    return f"crt-{hashlib.sha256(key.encode('utf-8')).hexdigest()[:12]}"


async def _create_cart() -> dict[str, Any]:
    """Insert this session's cart, or return the one the race winner inserted.

    The loop is the generation walk, not a retry: each turn either takes a free id, or
    finds the id taken and decides whether what is sitting there is usable. A draft
    is — it is this session's cart, whoever wrote it — and an ordered one is not, so the
    walk moves on to the next generation, which is exactly the "checked out, now buying
    something else" case.

    ``cart_created`` fires only for the caller that actually created a document. The
    loser of a race has no cart of its own to count, and counting one anyway would put
    two creations in the funnel for the one cart that exists.
    """
    ctx = telemetry.current_context()
    user_id = store.current_user()
    session_id = ctx.session_id

    for generation in range(_MAX_CART_GENERATIONS):
        cart_id = cart_document_id(user_id, session_id, generation)
        candidate = {
            "id": cart_id,
            "userId": user_id,
            "sessionId": session_id,
            "generation": generation,
            "status": "draft",
            "lines": [],
            "promoCode": None,
            "budgetUsd": None,
            "createdAt": _now(),
            "updatedAt": _now(),
            "simulated": True,
        }
        if await store.create("carts", candidate):
            telemetry.business_event("cart_created", cart_id=cart_id)
            # Read back rather than returning ``candidate``. ``store.create`` answers
            # whether the write happened, not what the store now holds, and what it holds
            # carries the ``_etag`` every conditional write from here on depends on.
            # Returning the local copy would hand the first ``_mutate`` an etag-less
            # document and quietly turn its first write unconditional.
            return await store.read("carts", cart_id) or candidate

        existing = await store.read("carts", cart_id)
        if existing is None:
            # Created and gone between the two calls — an expiry, or a delete. There is
            # nothing to adopt, so move to the next generation rather than retrying this
            # id: a store that just refused a create and then reported the document
            # missing is not one to sit in a loop asking again.
            continue
        if existing.get("status") != "ordered":
            return existing

    raise ToolError(
        "cart_unavailable",
        "This session has been through too many carts to start another.",
        "Start a new session; the previous carts and their orders are unaffected.",
    )


async def _current(create: bool = False) -> dict[str, Any] | None:
    """The cart this session is building. Created on demand when ``create`` is set.

    An already-ordered cart is a valid thing to *read* — "what did I just buy?" — and
    never a valid thing to add to. ``store.current_cart`` prefers a draft but falls back
    to the ordered cart when there is no draft, so without the second condition below
    the first ``add_to_cart`` after a checkout appends a line to a placed order: the
    item shows up on a cart that already carries an order reference, and the next
    ``view_cart`` reports a total that does not match what was charged.
    """
    doc = await store.current_cart()
    if doc is not None and (not create or doc.get("status") != "ordered"):
        return doc
    if not create:
        return doc

    async with _CREATE_LOCK:
        # Asked again under the lock. The first read above is the fast path and is
        # worth keeping — the overwhelming majority of calls find a cart and never
        # touch the lock — but it is also the read that can be stale by the time the
        # lock is held, which is the entire race. Without this second look the lock
        # would serialise the duplicate creates instead of preventing them.
        doc = await store.current_cart()
        if doc is not None and doc.get("status") != "ordered":
            return doc

        return await _create_cart()


async def _load(cart_id: str | None = None, *, mutable: bool = False) -> dict[str, Any]:
    """Load a cart by id, or this session's. Raises rather than returning ``None``.

    An id belonging to another shopper is unreachable: ``store.read`` is partitioned on
    the shopper bound from the request, so a guessed cart id reads as missing rather
    than as somebody else's basket.

    ``mutable`` refuses a cart that has already been ordered. Reading one is legitimate
    — "what did I just buy?" — but changing a quantity, removing a line or applying a
    promotion to an order that has been placed silently rewrites the record of what the
    shopper agreed to. The refusal is here rather than in each tool so that a cart tool
    added later cannot forget it.

    What ``status`` cannot tell you is in :func:`_refuse_if_ordered`.
    """
    if cart_id:
        doc = await store.read("carts", str(cart_id).strip())
        if not doc:
            raise ToolError(
                "cart_not_found",
                f"No cart {cart_id!r} for this shopper.",
                "Call view_cart without an id to see the current cart.",
            )
    else:
        doc = await _current()
        if not doc:
            raise ToolError(
                "no_cart",
                "There is nothing in the cart yet.",
                "Add a product with add_to_cart before pricing or checking out.",
            )

    if mutable:
        doc = await _refuse_if_ordered(doc)
    return doc


async def _refuse_if_ordered(doc: dict[str, Any]) -> dict[str, Any]:
    """Refuse to hand out a cart for editing when an order exists for it.

    ``status == "ordered"`` is the cheap half of that question and it used to be the
    whole of it. It is a *view* of the orders container, written one step after the
    order itself, so there is a window in which the order exists and the cart has not
    been told — a crash, a dropped connection, a container restart between the two
    writes. In that window a cart reading ``draft`` is a cart that has been bought, and
    this guard waved it through.

    What followed was not a lost update but a rewritten one. The shopper changes a
    quantity, the edit is accepted, then the original confirmation is retried; recovery
    repairs the cart's status and hands back the committed order, and the cart the
    shopper now sees says ``ordered`` over contents nobody agreed to buy. The order row
    still holds one unit; every screen shows two.

    So when the cart does not say ordered, ask the container that knows. A ledger row
    means this cart is spent: repair it — contents included, see
    :func:`~shopping_concierge.tools.checkout._reconcile_cart` — and refuse the edit
    with the reference, which is the same answer the shopper would have got had the
    cart write landed. No ledger row means an ordinary draft, and ordinary drafts are
    the overwhelming majority of calls through here, so the read is the exception.

    A store that cannot answer must not silently become permission: the exception
    propagates, the tool fails loudly, and nothing is edited on the strength of a
    question nobody could answer.
    """
    if doc.get("status") != "ordered":
        # Imported here rather than at module scope: ``checkout`` imports this module,
        # so the dependency has to run in one direction at import time and the other at
        # call time. The ledger knowledge stays in the ledger's own module; only the
        # chokepoint is here.
        from ..payments import fence
        from .checkout import _reconcile_cart, order_document_id

        ledger = await store.read("orders", order_document_id(str(doc.get("id") or "")))
        # A fence at the key is not an order: the cart is still a draft.
        if not ledger or fence.is_fence(ledger):
            return doc
        doc = await _reconcile_cart(doc, ledger)

    # Recorded as a guardrail as well as raised, for the reason given in
    # ``checkout.request_checkout``: this refusal is the control working, and a
    # control that only ever shows up in the tool-failure count is invisible to the
    # policy view of a trace.
    telemetry.guardrail_event(
        "ordered_cart_edit", action="blocked", detail="already_ordered",
        cart_id=str(doc.get("id") or ""),
    )
    raise ToolError(
        "cart_already_ordered",
        f"That cart was already ordered as {doc.get('orderReference')} and cannot be changed.",
        "Add a product with add_to_cart to start a new cart for anything else "
        "the shopper wants.",
        order_reference=doc.get("orderReference"),
    )


async def _save(doc: dict[str, Any], *, if_match: str = "") -> dict[str, Any]:
    """Write a cart. With ``if_match``, only if nobody else has written it since.

    Every edit tool here reaches a cart through :func:`_load` and writes the whole
    document back, which is safe while the only writer is the shopper's own turn. It
    stops being safe once a second actor writes the same basket for its own reasons —
    a reversal recording that it took an order back — because a whole-document write
    made from a copy read before that record existed removes it, and removal is
    indistinguishable from it never having been written.

    So the paths that can collide with a reversal pass the token they read the document
    at, and lose the write instead of winning it silently.

    The ordinary edit paths used to pass nothing, on the reasoning that last-writer-wins
    is harmless "between writers who are both the shopper". That reasoning was wrong, and
    the way it was wrong is worth keeping written down: *the shopper* is not one writer.
    A model that wants two products emits two ``add_to_cart`` calls in a single assistant
    message and the framework runs them concurrently, so two writes made on the shopper's
    behalf race each other and one line silently disappears. Those paths now go through
    :func:`_mutate` and pass a token like everyone else. An unconditional write is correct
    in exactly one place here: the first write of a brand-new cart, which has no version
    to be stale against.
    """
    doc["updatedAt"] = _now()
    return await store.upsert("carts", doc, if_match=if_match)


#: How many times a conditional write may be re-decided before giving up. The loop is
#: bounded because an unbounded one turns a hot document into a spin, and small because
#: each attempt is a fresh read: if five consecutive reads are each invalidated before
#: the write lands, the contention is not the kind another attempt will clear.
_MUTATE_ATTEMPTS = 5


async def _mutate(
    decide: Callable[[dict[str, Any]], dict[str, Any] | None],
    *,
    mutable: bool = True,
    create: bool = False,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Read the cart, decide what to do with it, and write it back — atomically.

    The bug this exists to prevent is not exotic and is not a Cosmos problem. A model
    that wants a laptop *and* a case emits both ``add_to_cart`` calls in one assistant
    message, the framework runs the batch concurrently, and each call reads the same
    document, appends its own line and writes the whole thing back. The second write
    erases the first one's line. **Both callers are told they succeeded**, which is what
    makes it so hard to see from the outside: no error, no retry, no log line — just a
    basket that reaches ``request_checkout`` missing something the shopper asked for and
    was shown. The same defect was found and reproduced on the Travel side, where two
    ``add_to_itinerary`` calls returned ``ok`` and the hotel was simply gone.

    ``decide`` receives a freshly read cart. It may raise :class:`ToolError`, may mutate
    the document in place — in which case the mutation is written under the etag that
    document was read at — or may return a result dict, which means "nothing to write,
    hand this back". Returning ``None`` means "write it".

    The retry re-runs ``decide``, not just the write, and that is the whole point. A
    line-already-present test, a quantity arithmetic step or a budget comparison decided
    against a document that has since changed is not a decision worth re-committing; it
    is the stale read that caused the problem, re-applied with more confidence.

    ``mutable`` is passed through to :func:`_load`, so a caller keeps whatever permission
    it already had rather than acquiring a refusal by taking the safe write path.
    ``create`` takes the ``_current(create=True)`` route instead, for the one tool that
    is allowed to start a basket rather than requiring one to exist — the cart it gets
    back is still re-read on every attempt, and the second attempt finds the cart the
    first attempt created, so a retry cannot spawn a second basket.

    Returns ``(saved, early)`` where exactly one is not ``None``.
    """
    for attempt in range(_MUTATE_ATTEMPTS):
        if create:
            # Not routed through ``_load(mutable=True)``: ``_current(create=True)``
            # answers an ordered cart by starting a new one rather than refusing, which
            # is what "add the case as well" after a checkout has always meant here.
            doc = await _current(create=True)
            assert doc is not None, "_current(create=True) cannot return None"
        else:
            doc = await _load(mutable=mutable)
        etag = str(doc.get("_etag") or "")
        early = decide(doc)
        if early is not None:
            return None, early
        try:
            return await _save(doc, if_match=etag), None
        except store.PreconditionFailed:
            # Somebody else wrote between our read and our write. Their change is in the
            # store and ours is not, which is exactly the situation a re-read fixes.
            if attempt == _MUTATE_ATTEMPTS - 1:
                raise ToolError(
                    "cart_busy",
                    "The cart was changed by another request while this one was being "
                    "applied, and it kept changing.",
                    "Call view_cart to see what is in the basket now, then make the "
                    "change again.",
                    cart_id=str(doc.get("id") or ""),
                ) from None
            continue
    raise AssertionError("_mutate fell out of its retry loop")


def _summarise(doc: dict[str, Any]) -> dict[str, Any]:
    """The public view of a cart: what it holds and what it costs.

    Pricing is recomputed here on every read rather than stored on the document. A
    stored total is a total that can be stale, and the one number in this system that
    must never be stale is the one the shopper is asked to authorise.
    """
    priced = pricing.price_cart(doc, promo_code=doc.get("promoCode"))
    budget = doc.get("budgetUsd")
    out = {
        "cart_id": doc.get("id"),
        "cart_status": doc.get("status", "draft"),
        "line_count": priced["line_count"],
        "item_count": priced["item_count"],
        "lines": priced["lines"],
        "subtotal_usd": priced["subtotal_usd"],
        "discount_usd": priced["discount_usd"],
        "shipping_usd": priced["shipping_usd"],
        "tax_usd": priced["tax_usd"],
        "order_total_usd": priced["order_total_usd"],
        "currency": "USD",
        "free_shipping": priced["free_shipping"],
        "amount_to_free_shipping_usd": priced["amount_to_free_shipping_usd"],
        "promotion": priced["promotion"],
        "repriced": priced["repriced"],
        "unavailable_product_ids": priced["unavailable_product_ids"],
        "estimated_delivery_days": priced["estimated_delivery_days"],
        "line_items": priced["line_items"],
        "budget_usd": budget,
        "simulated": True,
    }
    if budget:
        out["within_budget"] = priced["order_total_usd"] <= float(budget)
        out["budget_difference_usd"] = round(float(budget) - priced["order_total_usd"], 2)
    if doc.get("orderReference"):
        out["order_reference"] = doc["orderReference"]
    return out


@shop_tool("cart")
async def add_to_cart(product_id: str, quantity: int = 1) -> dict[str, Any]:
    """Add a product to the shopper's cart, or increase the quantity if already there.

    The price comes from the catalogue — you cannot set it. Adding something already in
    the cart increases its quantity rather than creating a second line.

    Args:
        product_id: The SKU, e.g. ``sku-HENM03``. It must exist in the catalogue.
        quantity: How many. Defaults to 1.
    """
    decision = policy.check_quantity(_as_int(quantity))
    if not decision.allowed:
        telemetry.guardrail_event(
            "quantity_refused", action="blocked", detail=decision.code,
            product_id=str(product_id), requested=quantity,
        )
        raise ToolError(decision.code, decision.message, decision.remedy, **decision.extra)
    qty = int(_as_int(quantity))

    product = catalog.product(str(product_id or ""))
    if not product:
        raise ToolError(
            "unknown_product",
            f"There is no product {product_id!r} in this catalogue.",
            "Search first and add one of the product_id values the search returned.",
            product_id=str(product_id),
        )

    if not product.in_stock:
        raise ToolError(
            "out_of_stock",
            f"{product.title} is out of stock.",
            "Offer an alternative from the same category, or ask if they want to wait.",
            product_id=product.product_id,
            title=product.title,
        )

    # Not a blocker — a returning shopper adding a SKU from a previous conversation is
    # legitimate, and the catalogue lookup above has already ruled out an invented one.
    # It is recorded because "added something never shown in this session" is a useful
    # signal when reading a trace of a turn that went wrong.
    if not await offercache.resolve(product.product_id):
        telemetry.business_event(
            "added_unshown_product", product_id=product.product_id,
        )

    def decide(doc: dict[str, Any]) -> dict[str, Any] | None:
        # Everything from here down is re-run against a freshly read cart whenever the
        # write loses a race. That matters most for the merge below: "is this product
        # already in the basket, and what does its quantity become" is the exact
        # question a stale read answers wrongly, and re-applying an answer computed
        # against a superseded cart is how a quantity ends up short.
        lines: list[dict[str, Any]] = doc.setdefault("lines", [])

        existing = next(
            (li for li in lines if li.get("product_id") == product.product_id), None
        )
        if existing:
            merged = int(existing.get("quantity", 1)) + qty
            merged_decision = policy.check_quantity(merged)
            if not merged_decision.allowed:
                telemetry.guardrail_event(
                    "quantity_refused", action="blocked", detail=merged_decision.code,
                    product_id=product.product_id, requested=merged,
                )
                raise ToolError(
                    merged_decision.code, merged_decision.message, merged_decision.remedy,
                    **merged_decision.extra,
                )
            existing["quantity"] = merged
            existing["unit_price_usd"] = product.price_usd
        else:
            if len(lines) >= settings().max_cart_lines:
                raise ToolError(
                    "too_many_lines",
                    f"The cart already holds {len(lines)} different products, which is "
                    "the limit here.",
                    "Remove something before adding more.",
                    limit=settings().max_cart_lines,
                )
            lines.append(
                {
                    "product_id": product.product_id,
                    "title": product.title,
                    "brand": product.brand,
                    "category": product.category,
                    "quantity": qty,
                    "unit_price_usd": product.price_usd,
                    "addedAt": _now(),
                }
            )
        return None

    saved, _early = await _mutate(decide, create=True)
    assert saved is not None, "decide never returns a result, so there is always a save"
    summary = _summarise(saved)

    telemetry.business_event(
        "cart_updated",
        action="add",
        cart_id=saved["id"],
        product_id=product.product_id,
        quantity=qty,
        line_count=summary["line_count"],
        subtotal_usd=summary["subtotal_usd"],
    )

    return {
        "added": True,
        "product_id": product.product_id,
        "title": product.title,
        "quantity": qty,
        "unit_price_usd": product.price_usd,
        "cart": summary,
        "message": (
            f"Added {qty} x {product.title} at ${product.price_usd:,.2f}. "
            f"Cart total is now ${summary['order_total_usd']:,.2f}."
        ),
    }


@shop_tool("cart")
async def update_cart_quantity(product_id: str, quantity: int) -> dict[str, Any]:
    """Set the quantity of a line already in the cart.

    Args:
        product_id: The SKU to change.
        quantity: The new quantity. Use ``remove_from_cart`` to take it out entirely.
    """
    decision = policy.check_quantity(_as_int(quantity))
    if not decision.allowed:
        telemetry.guardrail_event(
            "quantity_refused", action="blocked", detail=decision.code,
            product_id=str(product_id), requested=quantity,
        )
        raise ToolError(decision.code, decision.message, decision.remedy, **decision.extra)
    qty = int(_as_int(quantity))

    was = 0
    title: str | None = None

    def decide(doc: dict[str, Any]) -> dict[str, Any] | None:
        # ``was`` is rebound, not accumulated: a retry reports the quantity the line
        # actually had on the read the write landed against, which is the number the
        # shopper is told it changed from.
        nonlocal was, title
        line = next(
            (li for li in doc.get("lines", [])
             if li.get("product_id") == str(product_id).strip()),
            None,
        )
        if not line:
            raise ToolError(
                "line_not_in_cart",
                f"{product_id} is not in the cart.",
                "Call view_cart to see what is in it, or add_to_cart to put it there.",
            )
        was = int(line.get("quantity", 1))
        title = line.get("title")
        line["quantity"] = qty
        return None

    saved, _early = await _mutate(decide)
    assert saved is not None, "decide never returns a result, so there is always a save"
    summary = _summarise(saved)

    telemetry.business_event(
        "cart_updated", action="quantity", cart_id=saved["id"],
        product_id=str(product_id), quantity=qty,
        line_count=summary["line_count"], subtotal_usd=summary["subtotal_usd"],
    )
    return {
        "updated": True,
        "product_id": str(product_id),
        "quantity_was": was,
        "quantity_now": qty,
        "cart": summary,
        "message": (
            f"{title or product_id}: {was} to {qty}. "
            f"Cart total is now ${summary['order_total_usd']:,.2f}."
        ),
    }


@shop_tool("cart")
async def remove_from_cart(product_id: str) -> dict[str, Any]:
    """Take a product out of the cart entirely.

    Args:
        product_id: The SKU to remove.
    """
    removed: dict[str, Any] = {}

    def decide(doc: dict[str, Any]) -> dict[str, Any] | None:
        # Rebound on every attempt. A cart the shopper emptied between our read and our
        # write should make this refuse, not report a removal it did not perform.
        nonlocal removed
        lines = doc.get("lines", [])
        remaining = [li for li in lines if li.get("product_id") != str(product_id).strip()]
        if len(remaining) == len(lines):
            raise ToolError(
                "line_not_in_cart",
                f"{product_id} is not in the cart.",
                "Call view_cart to see what is in it.",
            )
        removed = next(li for li in lines if li.get("product_id") == str(product_id).strip())
        doc["lines"] = remaining
        return None

    saved, _early = await _mutate(decide)
    assert saved is not None, "decide never returns a result, so there is always a save"
    summary = _summarise(saved)

    telemetry.business_event(
        "cart_updated", action="remove", cart_id=saved["id"],
        product_id=str(product_id), line_count=summary["line_count"],
        subtotal_usd=summary["subtotal_usd"],
    )
    return {
        "removed": True,
        "product_id": str(product_id),
        "title": removed.get("title"),
        "cart": summary,
        "message": (
            f"Removed {removed.get('title', product_id)}. "
            + (
                f"Cart total is now ${summary['order_total_usd']:,.2f}."
                if summary["line_count"]
                else "The cart is now empty."
            )
        ),
    }


@shop_tool("cart")
async def view_cart() -> dict[str, Any]:
    """Show what is in the cart and what it costs, including tax and shipping.

    Returns the subtotal, the discount if a promotion is applied, shipping, estimated
    tax and the order total. ``order_total_usd`` is the number the shopper is agreeing
    to at checkout — quote that one.

    If a price has changed since something went into the cart, it is reported under
    ``repriced``. Tell the shopper before asking them to confirm anything.
    """
    doc = await _current()
    if not doc:
        return {
            "cart_id": None,
            "line_count": 0,
            "item_count": 0,
            "lines": [],
            "order_total_usd": 0.0,
            "currency": "USD",
            "message": "The cart is empty.",
            "simulated": True,
        }

    summary = _summarise(doc)
    notes: list[str] = []
    if summary["repriced"]:
        notes.append(
            "Prices changed for: "
            + ", ".join(f"{r['title']} (${r['was_usd']:,.2f} to ${r['now_usd']:,.2f})"
                        for r in summary["repriced"])
        )
    if summary["unavailable_product_ids"]:
        notes.append(
            "Now unavailable: " + ", ".join(summary["unavailable_product_ids"])
        )
    if not summary["free_shipping"] and summary["amount_to_free_shipping_usd"] > 0:
        notes.append(
            f"${summary['amount_to_free_shipping_usd']:,.2f} more qualifies for free shipping."
        )

    summary["notes"] = notes
    summary["message"] = (
        f"{summary['item_count']} item(s) across {summary['line_count']} line(s); "
        f"subtotal ${summary['subtotal_usd']:,.2f}, order total "
        f"${summary['order_total_usd']:,.2f}."
    )
    return summary


@shop_tool("cart")
async def clear_cart() -> dict[str, Any]:
    """Empty the cart at the shopper's request.

    Only call this when the shopper asks to start over. Removing a single item is
    ``remove_from_cart``.
    """
    count = 0

    def decide(doc: dict[str, Any]) -> dict[str, Any] | None:
        # Conditional even though the outcome is the same either way, because the count
        # reported back is not: a line added concurrently and then cleared has to be in
        # the number the shopper is told was removed, or the tool has quietly thrown
        # away something it never mentioned.
        nonlocal count
        count = len(doc.get("lines", []))
        doc["lines"] = []
        doc["promoCode"] = None
        return None

    saved, _early = await _mutate(decide)
    assert saved is not None, "decide never returns a result, so there is always a save"
    telemetry.business_event(
        "cart_updated", action="clear", cart_id=saved["id"], line_count=0,
    )
    return {
        "cleared": True,
        "lines_removed": count,
        "cart": _summarise(saved),
        "message": f"Cleared {count} line(s). The cart is empty.",
    }
