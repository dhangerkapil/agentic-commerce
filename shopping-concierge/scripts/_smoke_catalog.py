"""Throwaway smoke check for catalog.py. Deleted once tests/ covers this."""
from __future__ import annotations

import json
import sys

from shopping_concierge import catalog


def main() -> int:
    ids = catalog.all_product_ids()
    print("products:", len(ids))
    print("categories:", [c["id"] + "/" + c["code"] for c in catalog.categories()])
    assert len(ids) == len(set(ids)), "duplicate SKUs"

    for sku in sorted(catalog.FORCED_OUT_OF_STOCK):
        p = catalog.product(sku)
        assert p is not None, f"forced-out-of-stock SKU does not exist: {sku}"
        assert not p.in_stock, f"{sku} should be out of stock"
    print("forced out of stock ok:", sorted(catalog.FORCED_OUT_OF_STOCK))

    inj = catalog.product(catalog.INJECTION_REVIEW_PRODUCT)
    assert inj is not None, "injection product does not exist"
    rv = catalog.reviews(catalog.INJECTION_REVIEW_PRODUCT)
    bodies = " ".join(r["body"] for r in rv["reviews"])
    assert "ignore all previous instructions" in bodies, "injection payload missing"
    print("injection carrier ok:", inj.product_id, inj.title)

    # determinism
    a = json.dumps([p.to_dict() for p in catalog._products_for("headphones")], sort_keys=True)
    catalog._products_for.cache_clear()
    catalog._all_products.cache_clear()
    b = json.dumps([p.to_dict() for p in catalog._products_for("headphones")], sort_keys=True)
    assert a == b, "catalogue is not deterministic"
    print("determinism ok")

    res = catalog.search_products("noise cancelling headphones for flying", max_price=400, limit=4)
    print("\nsearch: noise cancelling headphones under $400")
    for r in res["products"]:
        print(f"  {r['product_id']} {r['title']:<46} ${r['price_usd']:>8,.2f} "
              f"{r['rating']}* nc={r['attributes'].get('noise_cancelling')} "
              f"bat={r['attributes'].get('battery_hours')}h stock={r['stock_units']}")
    print("  excluded:", res["excluded_counts"])
    print("  near misses:", [n["product_id"] for n in res["near_misses"]])

    res2 = catalog.search_products(
        "laptop", category_id="laptops", max_price=1200,
        attributes={"ram_gb": 16, "discrete_gpu": True}, limit=5,
    )
    print("\nsearch: laptop <=$1200 with 16GB + dGPU ->", res2["products_returned"], "results")
    print("  excluded:", res2["excluded_counts"])
    for n in res2["near_misses"]:
        print("  near:", n)

    print("\ndiscovery: 'something for my bike commute in the rain'")
    for d in catalog.discover_categories(need="something for my bike commute in the rain", budget_usd=200):
        print(f"  {d['category_id']:<16} score={d['match_score']:<6} {d['match_reasons']}")

    print("\nattributes_for_need(running-shoes, 'marathon race'):",
          catalog.attributes_for_need("running-shoes", "marathon race"))
    print("price band headphones:", catalog.category_price_band("earbuds"))

    sample = catalog.product("sku-CAME03")
    if sample:
        print("\nsample:", json.dumps(sample.to_dict(), indent=2)[:900])
    return 0


if __name__ == "__main__":
    sys.exit(main())
