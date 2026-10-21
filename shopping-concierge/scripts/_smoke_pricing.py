"""Throwaway smoke check for pricing.py. Deleted once tests/ covers this."""
from __future__ import annotations

import json
import sys

from shopping_concierge import catalog, pricing
from shopping_concierge.config import settings


def main() -> int:
    cfg = settings()
    print("solution:", cfg.solution, "| db:", cfg.cosmos_database, "| agent:", cfg.agent_name)
    print("tax %:", cfg.tax_rate_pct, "| ship:", cfg.shipping_flat_usd,
          "| free over:", cfg.free_shipping_threshold_usd)

    cart = {
        "id": "crt-demo",
        "lines": [
            {"product_id": "sku-HENM03", "quantity": 1, "unit_price_usd": 399.95},
            {"product_id": "sku-BAFW02", "quantity": 2},
        ],
    }
    priced = pricing.price_cart(cart)
    print("\npriced cart:")
    for li in priced["line_items"]:
        print(f"  {li['category']:<12} {li['label'][:44]:<46} {li['amount_usd']:>10,.2f}  {li['detail']}")
    print(f"  {'TOTAL':<12} {'':<46} {priced['order_total_usd']:>10,.2f}")
    print("  repriced:", priced["repriced"])
    print("  unavailable:", priced["unavailable_product_ids"])

    print("\npromo:")
    for code in ("WELCOME10", "BUNDLE25", "SAVE90", ""):
        print(" ", code or "(empty)", "->", pricing.apply_promotion(code, priced["subtotal_usd"]))

    p2 = pricing.price_cart(cart, promo_code="WELCOME10")
    print("\nwith WELCOME10: subtotal", p2["subtotal_usd"], "discount", p2["discount_usd"],
          "tax", p2["tax_usd"], "ship", p2["shipping_usd"], "total", p2["order_total_usd"])

    small = {"lines": [{"product_id": "sku-HEKS01", "quantity": 1}]}
    ps = pricing.price_cart(small)
    print("\nsmall cart total:", ps["order_total_usd"], "| shipping:", ps["shipping_usd"],
          "| to free shipping:", ps["amount_to_free_shipping_usd"])

    print("\nbudget check @ $500:")
    bud = pricing.check_budget(cart, 500.0)
    print("  within:", bud["within_budget"], "diff:", bud["difference_usd"],
          "utilisation:", bud["utilisation_pct"])
    for r in bud["remedies"]:
        print(f"    {r['action']:<16} saves ${r['saves_usd']:>9,.2f}  {r.get('label','')[:38]}"
              f"  {r.get('note','')}")

    print("\ncompare: 3 headphones for flying")
    rows = catalog.search_products("headphones", category_id="headphones",
                                   attributes={"noise_cancelling": True}, limit=3)["products"]
    cmp_ = pricing.compare(rows, need="long-haul flying", priorities=["battery_hours"])
    print("  criteria:", cmp_["criteria"], "| implied:", cmp_["implied_from_need"])
    for r in cmp_["ranked"]:
        print(f"    #{r['rank']} {r['title'][:40]:<42} ${r['price_usd']:>8,.2f} "
              f"score={r['score']:<6} {r['why']}")
    for t in cmp_["tradeoffs"]:
        print("    tradeoff:", t["preferred"], "vs", t["alternative"], "->", t["notes"])

    print("\nout-of-stock cart pricing:")
    oos = pricing.price_cart({"lines": [{"product_id": "sku-LAME03", "quantity": 1}]})
    print("  unavailable:", oos["unavailable_product_ids"], "| total:", oos["order_total_usd"])

    print("\nunknown sku:")
    bad = pricing.price_cart({"lines": [{"product_id": "sku-NOPE99", "quantity": 1}]})
    print("  lines:", bad["line_count"], "| unavailable:", bad["unavailable_product_ids"],
          "| total:", bad["order_total_usd"])
    assert bad["order_total_usd"] == 0.0
    assert json.dumps(priced, sort_keys=True) == json.dumps(pricing.price_cart(cart), sort_keys=True)
    print("\ndeterminism ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
