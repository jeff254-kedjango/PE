"""Commerce benchmark fixture: shops and listings across six Kenyan towns, through the
application's own catalog code (services/catalog.py), so it is valid for every commit benchmarked.

Run by dev/bench/product_bench.py inside commerce's venv, with the tree under test on PYTHONPATH
and DATABASE_URL pointing at the throwaway commerce database. Prints one JSON line.

  * `--shops` background shops, each owned by its own synthetic seller (a random user uuid),
    placed around six towns with the weights in TOWNS, `--listings` listings each;
  * one shop with `--bench-listings` listings for every bench seller account (`--sellers`, the
    Weespas user ids), so the seller console (/shops/mine) is exercised with a real catalogue.

Deterministic for a given --seed.
"""
from __future__ import annotations

import argparse
import json
import random
import time
import uuid

# (name, lat, lng, share of background shops). Weights are a fixture choice, not market data:
# most supply in Nairobi, some in every other region, so the feed is exercised at very different
# densities (Nairobi ~half the shops, Garissa a few dozen).
TOWNS = [
    ("nairobi", -1.2864, 36.8172, 0.50),
    ("mombasa", -4.0435, 39.6682, 0.15),
    ("kisumu", -0.0917, 34.7680, 0.10),
    ("nakuru", -0.3031, 36.0800, 0.10),
    ("eldoret", 0.5143, 35.2698, 0.10),
    ("garissa", -0.4532, 39.6461, 0.05),
]
WORDS = ["maize", "tomatoes", "sukuma", "mandazi", "chapati", "phone", "charger", "kitenge",
         "shoes", "uniform", "cement", "paint", "fridge", "gas", "milk", "eggs", "rice", "sugar",
         "beans", "avocado", "mango", "solar", "radio", "bicycle", "mattress", "jiko", "soap"]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--shops", type=int, default=1200)
    ap.add_argument("--listings", type=int, default=5)
    ap.add_argument("--bench-listings", type=int, default=20)
    ap.add_argument("--sellers", default="[]", help="JSON list of Weespas user ids")
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()

    from PE.commerce.schemas import catalog as schemas
    from PE.commerce.core.database import SessionLocal
    from PE.commerce.services import catalog

    rng = random.Random(args.seed)
    t0 = time.monotonic()
    out = {"towns": {}, "shops": [], "sellers": [], "listings": [], "bench_shops": {}}
    db = SessionLocal()
    # catalog.create_shop / create_listing commit per row; with fsync on that is one WAL flush per
    # listing. Same rows, same code — commit once per shop instead (flush keeps ids and refresh).
    real_commit = db.commit
    db.commit = db.flush

    def make_shop(owner: str, town: tuple, n_listings: int) -> None:
        name, lat, lng, _ = town
        jl, jg = rng.uniform(-0.03, 0.03), rng.uniform(-0.03, 0.03)      # ~±3 km
        shop = catalog.create_shop(db, owner, schemas.ShopCreate(
            name=f"{name.title()} {rng.choice(WORDS)} store {len(out['shops'])}",
            lat=lat + jl, lng=lng + jg, display_name=f"Seller {owner[:8]}",
            description="Benchmark fixture shop", category="general"))
        out["shops"].append(shop.id)
        out["sellers"].append(shop.seller_id)
        out["towns"][name] = out["towns"].get(name, 0) + 1
        for k in range(n_listings):
            lst = catalog.create_listing(db, owner, shop.id, schemas.ListingCreate(
                title=f"{rng.choice(WORDS)} {rng.choice(WORDS)} {k}",
                description="Benchmark fixture listing", price_cents=rng.randint(50, 50_000) * 100,
                stock_qty=rng.randint(1, 50)))
            out["listings"].append(lst.id)
        real_commit()
        return shop

    weights = [t[3] for t in TOWNS]
    for _ in range(args.shops):
        make_shop(str(uuid.UUID(int=rng.getrandbits(128))), rng.choices(TOWNS, weights)[0], args.listings)
    for sub in json.loads(args.sellers):
        shop = make_shop(sub, TOWNS[0], args.bench_listings)
        out["bench_shops"][sub] = shop.id
    db.close()
    out["seconds"] = round(time.monotonic() - t0, 1)
    out["counts"] = {"shops": len(out["shops"]), "listings": len(out["listings"])}
    # Keep the payload small: samples are enough for request generation.
    out["listings"] = rng.sample(out["listings"], min(2000, len(out["listings"])))
    print(json.dumps(out))


if __name__ == "__main__":
    main()
