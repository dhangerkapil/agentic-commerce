"""Throwaway check of the post-checkout immutability guard. Deleted once tests/ covers it.

An ordered cart must be readable and never writable, and the first add after a checkout
must open a new draft rather than appending a line to a placed order.
"""

from __future__ import annotations

import asyncio
import os

os.environ.setdefault("AC_FORCE_MEMORY_STORE", "1")
os.environ.setdefault("AC_OFFLINE", "1")

from shopping_concierge import store, telemetry  # noqa: E402
from shopping_concierge.tools import REGISTRY, _load_all  # noqa: E402


def show(label: str, result: dict) -> str:
    status = result.get("status", "ok")
    mark = "!!" if status == "error" else "ok"
    print(f"[{mark}] {label}: {result.get('message') or result.get('error_code')}")
    return str(status)


async def main() -> None:
    _load_all()
    telemetry.bind_session("smoke-postorder", "postorder-shopper", "t1")
    telemetry.set_execution_mode("offline")
    store.set_current_user("postorder-shopper")

    show("add_to_cart", await REGISTRY["add_to_cart"]("sku-HEPA03", 1))
    req = await REGISTRY["request_checkout"]()
    show("request_checkout", req)
    show("confirm_checkout", await REGISTRY["confirm_checkout"](req["confirmation_id"]))

    print("\n--- the cart is now ordered: every mutation must refuse ---")
    refusals = {
        "update_cart_quantity": await REGISTRY["update_cart_quantity"]("sku-HEPA03", 5),
        "remove_from_cart": await REGISTRY["remove_from_cart"]("sku-HEPA03"),
        "clear_cart": await REGISTRY["clear_cart"](),
        "check_budget": await REGISTRY["check_budget"](100),
        "apply_promo_code": await REGISTRY["apply_promo_code"]("WELCOME10"),
    }
    codes = {}
    for label, result in refusals.items():
        show(label, result)
        codes[label] = result.get("error_code")

    print("\n--- reads still work, and a new add opens a fresh cart ---")
    view = await REGISTRY["view_cart"]()
    show("view_cart", view)
    added = await REGISTRY["add_to_cart"]("sku-CMPA01", 1)
    show("add_to_cart (after order)", added)

    ordered_id = (view.get("cart") or view).get("cart_id")
    new_id = (added.get("cart") or added).get("cart_id")
    new_lines = (added.get("cart") or added).get("line_count")
    print(f"\n   ordered cart : {ordered_id}")
    print(f"   new cart     : {new_id}   distinct={ordered_id != new_id}  lines={new_lines}")

    ok = (
        all(code == "cart_already_ordered" for code in codes.values())
        and view.get("status") != "error"
        and added.get("status") != "error"
        and ordered_id != new_id
        and new_lines == 1
    )
    print(f"\nRESULT: {'PASS' if ok else 'FAIL'}   refusal codes={sorted(set(codes.values()))}")


if __name__ == "__main__":
    asyncio.run(main())
