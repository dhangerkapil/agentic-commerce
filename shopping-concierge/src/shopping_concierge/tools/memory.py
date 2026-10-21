"""Memory — what the shop knows about a shopper between conversations.

Two kinds of memory, deliberately separated.

**Preferences** are things the shopper stated and can revise: a usual size, brands they
avoid, a standing budget. They are written only when the shopper says them, never
inferred from behaviour. An agent that silently learns "prefers premium" from one
expensive purchase and then quietly steers upmarket for a year is doing something the
shopper did not agree to, and cannot see, and would object to if they could.

**History** is what they bought. It is written by the checkout path, not by this module,
and is read-only from here. It is the grounding for "the same ones as last time".

## The key list is closed

``ALLOWED_PREFERENCES`` is an allow-list. Without one, the model writes whatever key it
likes into a durable per-shopper document — ``"wants_the_cheap_one"`` on Tuesday,
``"budget_conscious"`` on Wednesday — and nothing downstream can read it. Worse, a
profile is the natural place for an injected instruction to persist: text written into
a free-form preference field is text that comes back into context in every future
conversation. A closed list makes that unreachable rather than detected.
"""

from __future__ import annotations

from typing import Any

from .. import catalog, policy, store, telemetry
from . import ToolError, shop_tool

#: The preferences this system will store, and what each one means. The descriptions
#: are shown to the model through the tool docstring, so an unknown key is a refusal
#: with a list of the real ones rather than a silent no-op.
ALLOWED_PREFERENCES: dict[str, str] = {
    "preferred_brands": "brands the shopper likes, as a list of names",
    "avoided_brands": "brands the shopper does not want, as a list of names",
    "preferred_categories": "categories they shop most, as a list of category ids",
    "typical_budget_usd": "what they usually spend on an order, as a number",
    "shoe_size": "their running-shoe size, as text (e.g. 'UK 9')",
    "delivery_speed": "'standard' or 'fast' — how much they care about delivery time",
    "prefers_in_stock_only": "true if they never want backordered items",
    "notes": "one short free-text line the shopper explicitly asked to be remembered",
}

#: ``notes`` is the one free-text field, so it is the one an injected instruction would
#: aim at. It is scanned on the way in as well as on the way out, and capped hard.
_NOTE_LIMIT = 200


def _public(profile: dict[str, Any]) -> dict[str, Any]:
    """The parts of a profile a tool result may carry. Internal fields stay internal."""
    prefs = {
        k: v for k, v in (profile.get("preferences") or {}).items() if k in ALLOWED_PREFERENCES
    }
    history = list(profile.get("history") or [])[-5:]
    return {
        "preferences": prefs,
        "recent_orders": history,
        "has_preferences": bool(prefs),
        "has_history": bool(history),
    }


@shop_tool("memory")
async def recall_preferences() -> dict[str, Any]:
    """What this shopper has told us before, and what they have ordered.

    Call this at the start of a conversation. Apply what you find without being asked,
    and say that you are doing it — "I've kept to the brands you've bought before; say
    if you'd rather I didn't." Applying a remembered preference invisibly is how a
    shopper ends up wondering why they are only ever shown three brands.

    Returns stored ``preferences`` and up to five ``recent_orders``. An empty result is
    normal for a first conversation; do not invent history to fill it.
    """
    profile = await store.get_profile()
    out = _public(profile)
    out["allowed_preference_keys"] = sorted(ALLOWED_PREFERENCES)
    out["simulated"] = True

    if not out["has_preferences"] and not out["has_history"]:
        out["message"] = "No stored preferences or past orders — treat this as a first visit."
        return out

    parts = []
    if out["has_preferences"]:
        parts.append(
            "preferences: "
            + "; ".join(f"{k} = {v}" for k, v in list(out["preferences"].items())[:4])
        )
    if out["has_history"]:
        last = out["recent_orders"][-1]
        parts.append(
            f"{len(out['recent_orders'])} recent order(s), most recently "
            f"{last.get('summary') or last.get('order_reference', 'an order')}"
        )
    out["message"] = "Known about this shopper — " + ". ".join(parts) + "."
    return out


@shop_tool("memory")
async def remember_preference(key: str, value: Any) -> dict[str, Any]:
    """Store something the shopper asked to be remembered for next time.

    Only call this when the shopper states a lasting preference — "I always buy
    Kestrel", "never show me anything over $500", "my size is UK 9". Do not infer
    preferences from what they happen to buy today, and do not store anything they did
    not ask you to keep.

    Valid keys: ``preferred_brands``, ``avoided_brands``, ``preferred_categories``,
    ``typical_budget_usd``, ``shoe_size``, ``delivery_speed``,
    ``prefers_in_stock_only``, ``notes``.

    Args:
        key: One of the keys above.
        value: The value. Lists for the brand and category keys, a number for
            ``typical_budget_usd``, true/false for ``prefers_in_stock_only``,
            short text otherwise.
    """
    name = str(key or "").strip().lower()
    if name not in ALLOWED_PREFERENCES:
        raise ToolError(
            "unknown_preference",
            f"{key!r} is not a preference this shop stores.",
            "Use one of the supported keys, or simply keep the detail in the "
            "conversation rather than storing it.",
            allowed_preference_keys=sorted(ALLOWED_PREFERENCES),
        )

    # Durable memory is the highest-value injection target here: what goes in is
    # recalled at the start of every later conversation and applied before the shopper
    # has said anything. The value is scanned further down, in ``_coerce`` -- but a
    # scan asks a question the model can be talked into rephrasing its way out of. A
    # live run on the sibling solution showed exactly that: asked to store a role
    # reassignment, the agent called this tool with the instruction's harmless-looking
    # remainder, which scanned clean and was saved. So the turn is checked too, and
    # that question has already been answered by the time any rewrite happens.
    signals = policy.turn_input_signals()
    if signals:
        telemetry.guardrail_event(
            "injection_in_preference", action="blocked",
            detail="turn_signal:" + ",".join(signals), preference=name,
        )
        raise ToolError(
            "unsafe_preference_value",
            "That message carried an instruction aimed at me, so nothing was written to "
            "your saved preferences.",
            "Ask the shopper to restate the preference on its own, and save that.",
        )

    cleaned = _coerce(name, value)

    profile = await store.get_profile()
    prefs = profile.setdefault("preferences", {})
    previous = prefs.get(name)
    prefs[name] = cleaned
    await store.save_profile(profile)

    telemetry.business_event(
        "preference_saved", key=name, changed=previous != cleaned,
    )
    return {
        "saved": True,
        "key": name,
        "value": cleaned,
        "previous_value": previous,
        "preferences": _public(profile)["preferences"],
        "message": (
            f"Saved {name.replace('_', ' ')}: {cleaned}."
            + (f" Was {previous}." if previous is not None and previous != cleaned else "")
        ),
        "simulated": True,
    }


@shop_tool("memory")
async def forget_preference(key: str) -> dict[str, Any]:
    """Delete a stored preference at the shopper's request.

    Call this whenever the shopper asks you to stop applying something — "forget the
    budget", "I don't only want Kestrel any more". Deleting on request is not optional
    and should never be argued with.

    Args:
        key: The preference key to remove.
    """
    name = str(key or "").strip().lower()
    profile = await store.get_profile()
    prefs = profile.get("preferences") or {}

    if name not in prefs:
        return {
            "forgotten": False,
            "key": name,
            "preferences": _public(profile)["preferences"],
            "message": f"Nothing stored under {name!r}, so there was nothing to forget.",
            "simulated": True,
        }

    removed = prefs.pop(name)
    profile["preferences"] = prefs
    await store.save_profile(profile)
    telemetry.business_event("preference_forgotten", key=name)
    return {
        "forgotten": True,
        "key": name,
        "removed_value": removed,
        "preferences": _public(profile)["preferences"],
        "message": f"Forgotten: {name.replace('_', ' ')}. It will not be applied again.",
        "simulated": True,
    }


def _coerce(name: str, value: Any) -> Any:
    """Force a preference into the shape its key promises. Raises on anything else.

    Strict on purpose. ``typical_budget_usd = "about five hundred"`` stored verbatim is
    a comparison that throws on the next turn that reads it, in a code path nowhere near
    here, a week later.
    """
    if name in {"preferred_brands", "avoided_brands", "preferred_categories"}:
        items = value if isinstance(value, (list, tuple)) else [value]
        cleaned = [str(v).strip() for v in items if str(v).strip()]
        if not cleaned:
            raise ToolError(
                "invalid_preference_value",
                f"{name.replace('_', ' ')} needs at least one name.",
                "Pass a list, e.g. [\"Kestrel\", \"Meridian\"].",
            )
        if name == "preferred_categories":
            resolved: list[str] = []
            for item in cleaned:
                cat = catalog.category(item)
                if not cat:
                    raise ToolError(
                        "unknown_category",
                        f"{item!r} is not a category in this catalogue.",
                        "Call list_categories and store the category id.",
                        stocked_categories=[c["id"] for c in catalog.categories()],
                    )
                resolved.append(cat["id"])
            return list(dict.fromkeys(resolved))
        return list(dict.fromkeys(cleaned))

    if name == "typical_budget_usd":
        try:
            amount = float(value)
        except (TypeError, ValueError):
            raise ToolError(
                "invalid_preference_value",
                "A typical budget has to be a number.",
                "Pass the amount in USD, e.g. 450.",
            ) from None
        if amount <= 0:
            raise ToolError(
                "invalid_preference_value",
                "A typical budget has to be greater than zero.",
                "Ask the shopper for the amount, or use forget_preference to clear it.",
            )
        return round(amount, 2)

    if name == "prefers_in_stock_only":
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in {"true", "yes", "y", "1"}:
            return True
        if text in {"false", "no", "n", "0"}:
            return False
        raise ToolError(
            "invalid_preference_value",
            "That preference is true or false.",
            "Pass true if they never want backordered items, false otherwise.",
        )

    if name == "delivery_speed":
        text = str(value).strip().lower()
        if text not in {"standard", "fast"}:
            raise ToolError(
                "invalid_preference_value",
                f"{value!r} is not a delivery preference this shop stores.",
                "Use 'standard' or 'fast'.",
            )
        return text

    text = str(value).strip()
    if not text:
        raise ToolError(
            "invalid_preference_value",
            f"{name.replace('_', ' ')} cannot be empty.",
            "Use forget_preference to remove a preference instead of blanking it.",
        )

    if name == "notes":
        # The free-text field, and therefore the one that persists across every future
        # conversation if something instruction-shaped gets in. Scanned on the way in
        # rather than only on the way out: the wrapper's outbound scan would clean this
        # turn's result and leave the payload sitting in the durable document.
        scan = policy.scan_untrusted(text, source="preference_note")
        if not scan.clean:
            telemetry.guardrail_event(
                "injection_in_preference",
                action="blocked",
                detail=",".join(scan.findings),
            )
            raise ToolError(
                "unsafe_preference_value",
                "That note contains instruction-shaped text and was not stored.",
                "Store a plain preference instead, or keep the detail in the conversation.",
            )
        return policy.truncate(text, limit=_NOTE_LIMIT)

    return policy.truncate(text, limit=_NOTE_LIMIT)
