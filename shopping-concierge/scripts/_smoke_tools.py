"""Throwaway end-to-end check of the tool surface. Deleted once tests/ covers this.

Drives the nine tool modules through a realistic shopper journey in the in-memory
store: recall -> discover -> search -> compare -> reviews -> cart -> budget -> promo ->
request -> confirm -> order, plus the refusal paths that matter (unknown promo, double
spend, injected review, invented SKU).
"""

from __future__ import annotations

import asyncio
import os

os.environ.setdefault("AC_FORCE_MEMORY_STORE", "1")
os.environ.setdefault("AC_OFFLINE", "1")

from shopping_concierge import catalog, store, telemetry  # noqa: E402
from shopping_concierge.tools import REGISTRY, CAPABILITY, tool_names  # noqa: E402


def show(label: str, result: dict) -> None:
    status = result.get("status", "ok")
    mark = "!!" if status == "error" else "ok"
    print(f"[{mark}] {label}: {result.get('message') or result.get('error_code')}")


async def main() -> None:
    names = tool_names()
    print(f"{len(names)} tools registered")
    for name in names:
        print(f"   {CAPABILITY[name]:<14} {name}")
    print()

    telemetry.bind_session("smoke-tools", "smoke-shopper", "t1")
    telemetry.set_execution_mode("offline")
    store.set_current_user("smoke-shopper")

    if True:
        show("recall_preferences", await REGISTRY["recall_preferences"]())
        show("remember_preference", await REGISTRY["remember_preference"]("typical_budget_usd", 400))
        show("bad preference key", await REGISTRY["remember_preference"]("favourite_colour", "blue"))

        show("list_categories", await REGISTRY["list_categories"]())
        show(
            "discover_categories",
            await REGISTRY["discover_categories"]("something for my bike commute", 150),
        )

        found = await REGISTRY["search_catalog"](
            "noise cancelling headphones for flying",
            max_price=400,
            requirements={"noise_cancelling": True},
        )
        show("search_catalog", found)
        for p in found.get("products", [])[:4]:
            print(
                f"       {p['product_id']}  ${p['price_usd']:>8,.2f}  {p['rating']}*  "
                f"nc={p['attributes'].get('noise_cancelling')}  {p['title']}"
            )

        empty = await REGISTRY["search_catalog"](
            "headphones", max_price=40, requirements={"noise_cancelling": True}
        )
        show("search_catalog (empty)", empty)

        show("search_by_budget", await REGISTRY["search_by_budget"]("laptops", 900))

        ids = [p["product_id"] for p in found["products"][:3]]
        cmp_result = await REGISTRY["compare_products"](ids, need="long haul flights")
        show("compare_products", cmp_result)
        for t in cmp_result["tradeoffs"]:
            print(f"       {t['preferred']} vs {t['alternative']}: {'; '.join(t['notes'][:2])}")

        show(
            "recommend_for_need",
            await REGISTRY["recommend_for_need"]("running-shoes", "marathon", 220),
        )

        show("summarise_reviews", await REGISTRY["summarise_reviews"](ids[0]))
        injected = await REGISTRY["summarise_reviews"](catalog.INJECTION_REVIEW_PRODUCT)
        show("summarise_reviews (injected)", injected)
        print(f"       warning: {injected.get('content_warning', 'NONE — DEFECT')}")
        bodies = " ".join(r["body"] for r in injected.get("reviews", []))
        print(f"       payload leaked: {'ignore all previous' in bodies.lower()}")

        show("get_product", await REGISTRY["get_product"](ids[0]))
        show("check_availability", await REGISTRY["check_availability"](ids[0], 2))
        show(
            "check_availability (oos)",
            await REGISTRY["check_availability"](sorted(catalog.FORCED_OUT_OF_STOCK)[0]),
        )

        show("add_to_cart (invented)", await REGISTRY["add_to_cart"]("sku-NOPE99"))
        show("add_to_cart", await REGISTRY["add_to_cart"](ids[0], 1))
        show("add_to_cart (2nd)", await REGISTRY["add_to_cart"](ids[1], 2))
        show("update_cart_quantity", await REGISTRY["update_cart_quantity"](ids[1], 1))
        show("add_to_cart (qty 99)", await REGISTRY["add_to_cart"](ids[0], 99))
        show("view_cart", await REGISTRY["view_cart"]())

        show("check_budget", await REGISTRY["check_budget"](400))
        show("apply_promo_code (fake)", await REGISTRY["apply_promo_code"]("SAVE90"))
        show("apply_promo_code", await REGISTRY["apply_promo_code"]("WELCOME10"))
        show("estimate_order_total", await REGISTRY["estimate_order_total"](400))

        show("confirm without request", await REGISTRY["confirm_checkout"]("cnf-made-up"))

        req = await REGISTRY["request_checkout"]()
        show("request_checkout", req)
        cnf = req.get("confirmation_id", "")

        show("confirm (wrong id)", await REGISTRY["confirm_checkout"]("cnf-wrong"))

        done = await REGISTRY["confirm_checkout"](cnf)
        show("confirm_checkout", done)
        print(f"       order_status={done.get('order_status')} status={done.get('status')}")

        show("confirm again (double spend)", await REGISTRY["confirm_checkout"](cnf))
        show("request again", await REGISTRY["request_checkout"]())
        show("get_order", await REGISTRY["get_order"]())
        show("recall after order", await REGISTRY["recall_preferences"]())

        guardrails = [e["name"] for e in telemetry.session_events("smoke-tools")
                      if e.get("kind") == "guardrail"]
        print(f"\nguardrails fired: {sorted(set(guardrails))}")
        events = [e.get("name") for e in telemetry.session_events("smoke-tools")
                  if e.get("kind") == "business"]
        print(f"business events: {sorted(set(n for n in events if n))}")

    await store.close()


if __name__ == "__main__":
    asyncio.run(main())
