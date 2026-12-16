"""The population layout: who owns, manages, staffs and buys where — computed per index, never materialised.

Layout (every function is O(1) or O(shops) and deterministic)
    accounts      role r, index i < planned(r). Telephone: the role's block of the development NDC 199 allocator
                  (ids.py PHONE_BLOCKS: owner 50 000 · manager 150 000 · staff 300 000 · customer 500 000 numbers).
                  Requests beyond a role's block are BLOCKED (telephone capacity), never given an invented number.
    businesses    business b is registered by owner b (one business per owner), b < min(businesses, owners planned)
    shops         spread evenly over the businesses (business b holds base+1 shops when b < remainder); shop g ↔ (b, s)
    managers      manager m → shop g = m (one Manager in force per scope — the OD-30 safe minimum); m in
                  [shops, shops + businesses) → business-wide Manager of business m − shops; beyond → BLOCKED (no scope)
    staff         staff t → one of the shops that HAS a Manager (t mod shop-managers), invited by that Manager — a
                  Manager manages the Staff of its own scope (OD-30); duty profile = the approved profiles in turn
                  (OD-29). Without any shop Manager: invited by the Owner
    listings      listing l → shop g = l mod shops, its n = l div shops-th item (ids.listing: category, price, stock,
                  variants for some items, an offer for some shops)
    orders        order o → customer o mod customers; a shop of the customer's county (else any); 1–3 distinct
                  items of it (a variant where the item has variants), quantity 1–3 each; a TARGET fulfilment state
                  (order_state: placed 15 % · accepted 10 % · prepared 10 % · ready 10 % · collected 50 % ·
                  cancelled 5 %) reached through the real fulfilment API
    sales         SIMULATED paid outcomes (dev_simulated_sales): the first `sales` orders whose target state is
                  `collected`, each at most once — never a payment, receipt or financial record
    counties      business b and customer c get a county by a weighted hash; a shop is in its business's county.
                  With the M6 location source the weights are the counties' CANDIDATE INVENTORY COVERAGE (genuine M4
                  candidates inside each genuine ADM1 county) and every shop gets a verified point in its county;
                  without one a county is a plan label only.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

from PE.dev.seed.config import (
    ACCOUNT_ROLES,
    COUNTIES,
    ENTITIES,
    NOMINAL_COUNTY_WEIGHTS,
    Targets,
)
from PE.dev.seed.ids import phone_capacity

# OD-29: the predefined, approved duty profiles (commerce/core/permissions.py DUTY_PROFILES — the commerce phase
# asserts the two are identical before inviting anybody).
DUTY_PROFILES = ("sales_assistant", "cashier", "stock_assistant", "catalogue_assistant", "customer_assistant",
                 "fulfilment_assistant")
REASON_PHONE = ("telephone capacity: the development NDC 199 allocator (ids.py PHONE_BLOCKS) gives this role {cap} "
                "numbers; Weespas needs a unique telephone per account and numbers outside NDC 199 are never used")
REASON_NO_OWNER = "no owner account planned for this business (one business per owner)"
REASON_NO_SCOPE = "no Manager scope left (one Manager in force per shop and per business — OD-30 safe minimum)"
REASON_UNMAPPED = ("shop-location-unmapped: a listing needs its shop's point and no location source is configured "
                   "(PE_DEMO_SEED_LOCATION_SOURCE=m6-tiles with a prepared placement plan; coordinates are never "
                   "invented) — shops stay unmapped")
REASON_NO_LISTINGS = "no published listing to order (listings were not created)"
REASON_NO_CUSTOMERS = "no customer account planned"
REASON_NO_ORDERS = "no order to pay"
REASON_NO_REVIEWS = ("OD-38: a review is a genuine verified-purchase review of a SETTLED order; seeded orders are never "
                     "settled or paid (a simulated sale changes no order), so no review is generated")
# Target fulfilment state of order o (per mille thresholds) — reached through POST …/fulfilment, one legal step at a
# time, by the shop's Manager; cancelled by the shop with a reason.
ORDER_STATES = (("placed", 150), ("accepted", 250), ("prepared", 350), ("ready", 450), ("collected", 950),
                ("cancelled", 1000))
FULFILMENT_PATH = ("accepted", "prepared", "ready", "collected")


def _h(*parts) -> int:
    return int.from_bytes(hashlib.sha256("|".join(map(str, parts)).encode()).digest()[:8], "big")


@dataclass(frozen=True)
class Layout:
    targets: Targets
    weights: dict
    county_basis: str
    listings_possible: bool = False          # a location source exists for shop points
    accounts: dict = field(default_factory=dict)     # role → planned
    businesses: int = 0
    shops: int = 0
    shop_managers: int = 0
    business_managers: int = 0

    # ---- construction ----
    @classmethod
    def build(cls, targets: Targets, *, weights: dict | None = None, county_basis: str = "nominal",
              listings_possible: bool = False) -> Layout:
        w = dict(weights or NOMINAL_COUNTY_WEIGHTS)
        accounts = {r: min(targets.account_count(r), phone_capacity(r)) for _e, r in ACCOUNT_ROLES}
        b = min(targets.businesses, accounts["owner"])
        s = targets.shops if b else 0
        sm = min(accounts["manager"], s)
        bm = min(max(accounts["manager"] - s, 0), b)
        return cls(targets=targets, weights=w, county_basis=county_basis, listings_possible=listings_possible,
                   accounts=accounts, businesses=b, shops=s, shop_managers=sm, business_managers=bm)

    # ---- accounts ----
    def account_county(self, role: str, i: int) -> str:
        if role == "owner":
            return self.business_county(i) if i < self.businesses else self._weighted("owner", i)
        if role == "manager":
            if i < self.shop_managers:
                return self.shop_county(i)
            if i < self.shop_managers + self.business_managers:
                return self.business_county(i - self.shops)
            return self._weighted("manager", i)
        if role == "staff":
            g = self.staff_shop(i)
            return self.shop_county(g) if g is not None else self._weighted("staff", i)
        return self._weighted("customer", i)

    # ---- counties ----
    def _weighted(self, *key) -> str:
        total = sum(self.weights.values())
        x = _h("county", *key) % total
        for c in COUNTIES:
            x -= self.weights.get(c, 0)
            if x < 0:
                return c
        return COUNTIES[-1]

    def business_county(self, b: int) -> str:
        return self._weighted("business", b)

    def shop_county(self, g: int) -> str:
        return self.business_county(self.shop_of(g)[0])

    # ---- shops ----
    def shops_of_business(self, b: int) -> int:
        base, rem = divmod(self.shops, self.businesses) if self.businesses else (0, 0)
        return base + (1 if b < rem else 0)

    def shop_of(self, g: int) -> tuple[int, int]:
        base, rem = divmod(self.shops, self.businesses)
        big = rem * (base + 1)
        if g < big:
            return divmod(g, base + 1)
        b, s = divmod(g - big, base)
        return rem + b, s

    def shop_index(self, b: int, s: int) -> int:
        base, rem = divmod(self.shops, self.businesses)
        return b * (base + 1) + s if b < rem else rem * (base + 1) + (b - rem) * base + s

    # ---- governance ----
    def manager_scope(self, m: int):
        """('shop', g) | ('business', b) | None (blocked)."""
        if m < self.shop_managers:
            return ("shop", m)
        if m < self.shop_managers + self.business_managers:
            return ("business", m - self.shops)
        return None

    def staff_shop(self, t: int) -> int | None:
        if not self.shops:
            return None
        return t % self.shop_managers if self.shop_managers else t % self.shops

    def shop_manager(self, g: int) -> int | None:
        return g if g < self.shop_managers else None

    @staticmethod
    def duty_profile(t: int) -> str:
        return DUTY_PROFILES[t % len(DUTY_PROFILES)]

    # ---- catalogue / orders ----
    def listings_planned(self) -> int:
        return self.targets.listings if (self.shops and self.listings_possible) else 0

    def listing_of(self, l: int) -> tuple[int, int]:
        return l % self.shops, l // self.shops            # (shop g, item n)

    def listings_of_shop(self, g: int) -> int:
        n = self.listings_planned()
        return n // self.shops + (1 if g < n % self.shops else 0) if self.shops else 0

    def orders_planned(self) -> int:
        if not self.listings_planned() or not self.accounts["customer"]:
            return 0
        return self.targets.orders

    def sales_planned(self, authority_in_force: bool = False) -> int:
        """Simulated paid outcomes (dev_simulated_sales): bounded by the orders whose target state is collected.
        (``authority_in_force`` is kept for the protected-workflow path of financial.py, which pays REAL shop orders
        only under an Owner-approved financial authority.)"""
        return sum(1 for _ in self.sale_orders(self.targets.sales)) if self.listings_possible else 0

    def county_shops(self) -> dict:
        """county → shop indices that hold at least one listing (O(shops) — at most a few thousand ints)."""
        out = {c: [] for c in COUNTIES}
        for g in range(self.shops):
            if self.listings_of_shop(g):
                out[self.shop_county(g)].append(g)
        return out

    def order_of(self, o: int, county_shops: dict) -> tuple[int, int, int, int]:
        """(customer c, shop g, first item n, its quantity) — the first line of order o (order_lines: all of them)."""
        c, g, lines = self.order_lines(o, county_shops)
        return c, g, lines[0][0], lines[0][1]

    def order_lines(self, o: int, county_shops: dict) -> tuple[int, int, list]:
        """(customer c, shop g, [(item n, quantity), …]) — 1–3 DISTINCT items of the shop."""
        c = o % self.accounts["customer"]
        pool = county_shops.get(self.account_county("customer", c)) or [g for v in county_shops.values() for g in v]
        k = _h("order", o)
        g = pool[k % len(pool)]
        have = self.listings_of_shop(g)
        want = min(have, 1 + (k >> 50) % 3)
        first = (k >> 20) % have
        lines = []
        for j in range(want):
            n = (first + j * (1 + (k >> 8) % max(have - 1, 1))) % have
            if any(n == x for x, _q in lines):
                n = next(x for x in range(have) if all(x != y for y, _q in lines))
            lines.append((n, 1 + (k >> (40 + 3 * j)) % 3))
        return c, g, lines

    @staticmethod
    def order_state(o: int) -> str:
        x = _h("order-state", o) % 1000
        for state, upto in ORDER_STATES:
            if x < upto:
                return state
        return ORDER_STATES[-1][0]

    def sale_orders(self, limit: int):
        """The orders that get a SIMULATED paid outcome: the first ``limit`` whose target state is collected."""
        n = 0
        for o in range(self.orders_planned()):
            if n >= limit:
                return
            if self.order_state(o) == "collected":
                n += 1
                yield o

    # ---- the plan table ----
    def table(self, *, authority_in_force: bool) -> dict:
        """entity → county → {requested, planned} plus entity → [reasons for planned < requested]."""
        t = self.targets
        rows = {e: {c: {"requested": 0, "planned": 0} for c in COUNTIES + ("unassigned",)} for e in ENTITIES}
        reasons: dict = {e: [] for e in ENTITIES}

        def add(entity, county, requested=0, planned=0):
            rows[entity][county]["requested"] += requested
            rows[entity][county]["planned"] += planned

        for entity, role in ACCOUNT_ROLES:
            req, planned = t.account_count(role), self.accounts[role]
            for i in range(planned):
                add(entity, self.account_county(role, i), 1, 1)
            add(entity, "unassigned", req - planned, 0)
            if planned < req:
                reasons[entity].append(REASON_PHONE.format(cap=phone_capacity(role)))
        managers_scoped = self.shop_managers + self.business_managers
        if managers_scoped < self.accounts["manager"]:
            reasons["managers"].append(REASON_NO_SCOPE)
            # accounts beyond the scopes are created but hold no membership; count the membership shortfall here
        for b in range(self.businesses):
            c = self.business_county(b)
            add("businesses", c, 1, 1)
            for _s in range(self.shops_of_business(b)):
                add("shops", c, 1, 1)
        add("businesses", "unassigned", t.businesses - self.businesses, 0)
        add("shops", "unassigned", t.shops - self.shops, 0)
        if self.businesses < t.businesses:
            reasons["businesses"].append(REASON_NO_OWNER)
        if self.shops < t.shops:
            reasons["shops"].append("no business to hold the shop locations")
        nl = self.listings_planned()
        if nl:
            for g in range(self.shops):
                k = self.listings_of_shop(g)
                if k:
                    add("listings", self.shop_county(g), k, k)
        add("listings", "unassigned", t.listings - nl, 0)
        if nl < t.listings:
            reasons["listings"].append(REASON_UNMAPPED if self.shops else "no shop locations")
        no = self.orders_planned()
        if no:
            cs = self.county_shops()
            for o in range(no):
                _c, g, _n, _q = self.order_of(o, cs)
                add("orders", self.shop_county(g), 1, 1)
        add("orders", "unassigned", t.orders - no, 0)
        if no < t.orders:
            reasons["orders"].append(REASON_NO_LISTINGS if not nl else REASON_NO_CUSTOMERS)
        sale_list = list(self.sale_orders(self.targets.sales)) if no else []
        ns = len(sale_list)
        add("sales", "unassigned", t.sales - ns, 0)
        if ns:
            cs = self.county_shops()
            for o in sale_list:
                _c, g, _n, _q = self.order_of(o, cs)
                add("sales", self.shop_county(g), 1, 1)
                rows["sales"]["unassigned"]["requested"] -= 1
                rows["sales"][self.shop_county(g)]["requested"] += 1
        if ns < t.sales:
            reasons["sales"].append(REASON_NO_ORDERS if not no else
                                    f"simulated sales are bounded by the orders whose target fulfilment state is "
                                    f"collected ({ns}); a simulated sale is never recorded for an open or cancelled "
                                    "order")
        return {"rows": rows, "reasons": {k: v for k, v in reasons.items() if v},
                "managers": {"accounts": self.accounts["manager"], "shop_memberships": self.shop_managers,
                             "business_memberships": self.business_managers}}
