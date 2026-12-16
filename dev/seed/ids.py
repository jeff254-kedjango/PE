"""Every deterministic synthetic value of the seeder — ids, names, contact details, catalogue text.

Identifiers. Every identifier the seeder controls is a uuid5 in ONE dedicated namespace (``DEMO_NAMESPACE``), derived
from a stable seed key (``owner:17``, ``shop:17:3`` …). Two runs with the same configuration produce the same ids;
an existing row with such an id that is not the expected demo record is a COLLISION and is refused, never changed.

Rows created by a Commerce service get their primary key from the service's own default (uuid4). The commerce phase
installs a SQLAlchemy ``before_insert`` hook (commerce.py ``DeterministicIds``) that — only while the seeder is
performing a named operation — fills an EMPTY primary key with ``entity_id(op_key, table, n)``: the n-th row of
``table`` inserted by operation ``op_key``. The service code is unchanged and still decides what it inserts.

Contact details. E-mail addresses are under the reserved ``example.invalid`` domain (RFC 2606/6761: never
deliverable). Telephone numbers come ONLY from the project's existing synthetic-number convention — the block its own
test fixtures generate from: ``+254700000xxx`` / ``+254700001xxx`` / ``+254700002xxx``
(weespas/tests/postgres/legacy_fixture.py; ``+2547000000NN`` throughout weespas/tests), i.e. ``+254700000000`` –
``+254700002999``: 3 000 numbers. Weespas requires a unique telephone per account (``users.phone`` NOT NULL UNIQUE;
sign-up is phone-verified), so the convention caps the number of synthetic ACCOUNTS at 3 000 — beyond it accounts are
reported BLOCKED (telephone capacity) and no real-looking number is ever invented. A number already held by an
existing account is a collision: that synthetic account is blocked and the existing one is never touched. Nothing is
ever sent to any number (safety.py provider tripwire).

Labels. Every human-readable synthetic value says so: names end in ``(demo)``, businesses / shops / listings carry
"PE demo seed — synthetic development data" in their description and a ``PE-DEMO-`` registration reference.
"""
from __future__ import annotations

import hashlib
import uuid

from PE.dev.seed import NAMESPACE_VERSION

DEMO_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "https://pe.invalid/" + NAMESPACE_VERSION)

EMAIL_DOMAIN = "example.invalid"
PHONE_BASE = 700_000_000          # +254 700 000 000
PHONE_CAPACITY = 3_000            # … +254 700 002 999 (the convention of weespas/tests)
SYNTHETIC_LABEL = "PE demo seed — synthetic development data"
REGISTRATION_PREFIX = "PE-DEMO-"

ROLES = ("owner", "manager", "staff", "customer")


def demo_uuid(key: str) -> str:
    return str(uuid.uuid5(DEMO_NAMESPACE, key))


def account_key(role: str, i: int) -> str:
    return f"{role}:{i}"


def account_id(role: str, i: int) -> str:
    """The Weespas ``users.id`` (= the token ``sub`` every service sees) of synthetic account ``role`` #i."""
    return demo_uuid("weespas.user:" + account_key(role, i))


def entity_id(op_key: str, table: str, n: int = 0) -> str:
    """The id of the n-th ``table`` row inserted by seeder operation ``op_key`` (see the module docstring)."""
    return demo_uuid(f"op:{op_key}|{table}|{n}")


def is_demo_id(value: str, op_key: str, table: str, n: int = 0) -> bool:
    return value == entity_id(op_key, table, n)


def _h(*parts) -> int:
    return int.from_bytes(hashlib.sha256("|".join(str(p) for p in parts).encode()).digest()[:8], "big")


def pick(seq, *key):
    return seq[_h(*key) % len(seq)]


# ----------------------------- people -----------------------------

_FIRST = ("Amina", "Brian", "Chebet", "Daniel", "Esther", "Faith", "George", "Halima", "Ian", "Joy", "Kevin",
          "Lilian", "Moses", "Njeri", "Omondi", "Purity", "Quincy", "Rehema", "Samuel", "Tabitha", "Umi", "Victor",
          "Wanjiru", "Xavier", "Yusuf", "Zawadi", "Achieng", "Baraka", "Cynthia", "Dennis", "Eunice", "Felix",
          "Grace", "Hassan", "Irene", "James", "Kendi", "Leah", "Mercy", "Nelson", "Otieno", "Pauline", "Ruth",
          "Stephen", "Tumaini", "Wafula", "Yvonne", "Zainab", "Abdi", "Beatrice", "Collins", "Dorcas", "Edwin")
_LAST = ("Achieng", "Barasa", "Chege", "Datche", "Ekiru", "Gitau", "Hamisi", "Juma", "Kamau", "Kiprop", "Langat",
         "Macharia", "Mutua", "Njoroge", "Nyambura", "Ochieng", "Odhiambo", "Omar", "Otieno", "Rotich", "Ruto",
         "Saidi", "Too", "Wambui", "Wanjala", "Waweru", "Yego", "Kariuki", "Mwangi", "Onyango", "Kilonzo", "Mohamed",
         "Kosgei", "Maina", "Atieno", "Nduta", "Kahindi", "Masha", "Chiro", "Mwakio", "Baya", "Tsuma", "Kibet")


def person_name(role: str, i: int) -> str:
    return f"{pick(_FIRST, 'first', role, i)} {pick(_LAST, 'last', role, i)} (demo)"


def email(role: str, i: int) -> str:
    return f"pe-demo.{role}.{i:05d}@{EMAIL_DOMAIN}"


def phone(ordinal: int) -> str:
    """``ordinal``: the account's position over every role (config.Targets.account_ordinal)."""
    if not 0 <= ordinal < PHONE_CAPACITY:
        raise ValueError(f"the synthetic telephone convention holds {PHONE_CAPACITY} numbers")
    return f"+254{PHONE_BASE + ordinal:09d}"


def is_synthetic_phone(value: str) -> bool:
    if not isinstance(value, str) or not value.startswith("+254") or len(value) != 13 or not value[4:].isdigit():
        return False
    n = int(value[4:])
    return PHONE_BASE <= n < PHONE_BASE + PHONE_CAPACITY


# ----------------------------- businesses / shops -----------------------------

_TRADE_WORDS = ("Jua", "Baraka", "Neema", "Upendo", "Amani", "Tumaini", "Faraja", "Riziki", "Zuri", "Imani",
                "Pendo", "Bahati", "Fanaka", "Mwangaza", "Nuru", "Shamba", "Pwani", "Milima", "Ziwa", "Savanna")
_TRADE_KINDS = {
    "butchery": ("Butchery", "Meats"), "bakery": ("Bakery", "Bakehouse"), "greengrocer": ("Greens", "Fresh Market"),
    "restaurant": ("Kitchen", "Eatery"), "boutique": ("Boutique", "Fashions"), "electronics": ("Electronics", "Tech"),
    "shoes": ("Shoe Corner", "Footwear"), "beauty": ("Beauty Bar", "Salon & Spa"), "hardware": ("Hardware", "Tools"),
    "pharmacy": ("Chemist", "Pharmacy"), "general": ("General Stores", "Supplies"),
}


def business_category(b: int, categories) -> str:
    return pick(categories, "business-category", b)


def trading_name(b: int, category: str) -> str:
    return f"{pick(_TRADE_WORDS, 'tw', b)} {pick(_TRADE_KINDS[category], 'tk', b)} (demo {b:05d})"


def registration_reference(b: int) -> str:
    return f"{REGISTRATION_PREFIX}B{b:05d}"


def shop_name(b: int, s: int, category: str) -> str:
    return f"{trading_name(b, category)} — location {s + 1}"


def shop_description(b: int, s: int) -> str:
    return f"{SYNTHETIC_LABEL}. Business {b:05d}, location {s + 1}. Not a real shop."


# ----------------------------- catalogue -----------------------------
# Per product category: item stems × qualifiers × sizes give hundreds of distinct titles per category, so 25 000
# listings across 20 categories do not repeat within a shop and rarely across shops.
_ITEMS = {
    "fresh-produce": ("Sukuma wiki", "Tomatoes", "Onions", "Avocados", "Mangoes", "Bananas", "Carrots", "Spinach",
                      "Cabbage", "Passion fruit", "Pineapple", "Green peppers"),
    "meat-fish": ("Beef stew cut", "Goat ribs", "Chicken thighs", "Tilapia", "Omena", "Minced beef", "Pork chops",
                  "Whole chicken", "Nile perch fillet", "Beef liver"),
    "bakery-goods": ("White bread", "Brown bread", "Mandazi", "Queen cakes", "Chapati", "Scones", "Croissant",
                     "Banana loaf", "Dinner rolls", "Birthday cake"),
    "groceries": ("Maize flour", "Rice", "Cooking oil", "Sugar", "Tea leaves", "Salt", "Wheat flour", "Beans",
                  "Green grams", "Washing powder", "Bar soap", "Tissue pack"),
    "beverages": ("Mineral water", "Mango juice", "Soda", "Fresh milk", "Yoghurt", "Instant coffee", "Passion juice",
                  "Drinking chocolate", "Tea bags"),
    "prepared-food": ("Pilau plate", "Chips and chicken", "Githeri", "Mukimo", "Beef samosa", "Ugali and fish",
                      "Chapati and beans", "Biryani", "Bhajia", "Matumbo"),
    "clothing": ("Cotton shirt", "Kitenge dress", "Denim jeans", "School sweater", "Kikoi wrap", "T-shirt",
                 "Maasai shuka", "Hoodie", "Office trousers", "Khanga set"),
    "footwear": ("Leather sandals", "Sports shoes", "School shoes", "Gumboots", "Office heels", "Slippers",
                 "Canvas sneakers", "Leather boots"),
    "beauty-care": ("Body lotion", "Shea butter", "Hair food", "Shampoo", "Petroleum jelly", "Lip balm",
                    "Hair braids", "Face wash", "Deodorant"),
    "health": ("First-aid kit", "Hand sanitiser", "Face masks", "Thermometer", "Plasters", "Vitamin C tablets",
               "Oral rehydration salts", "Mosquito repellent"),
    "electronics-phones": ("Phone charger", "Earphones", "Power bank", "USB cable", "Bluetooth speaker",
                           "Screen protector", "Memory card", "Feature phone", "Solar lamp", "Extension cable"),
    "home-furniture": ("Plastic chair", "Wooden stool", "Cooking pot", "Thermos flask", "Bed sheet set",
                       "Mosquito net", "Water jerrycan", "Kitchen knife set", "Basin", "Curtains"),
    "hardware-tools": ("Claw hammer", "Nails", "Padlock", "Paint", "Jembe", "Panga", "Wheelbarrow", "PVC pipe",
                       "Cement bag", "Tape measure", "Screwdriver set"),
    "stationery-books": ("Exercise book", "Ballpoint pens", "Pencils", "Ruler", "Mathematical set", "Atlas",
                         "Story book", "Envelope pack", "Printing paper"),
    "other-products": ("Gift wrap", "Umbrella", "Torch", "Batteries", "Backpack", "Water bottle", "Wall clock",
                       "Photo frame"),
    "repair-services": ("Phone screen repair", "Shoe repair", "Watch repair", "Radio repair", "Bicycle service",
                        "Laptop service"),
    "beauty-services": ("Hair braiding", "Manicure", "Pedicure", "Haircut", "Facial", "Henna design"),
    "tailoring-services": ("Trouser hemming", "Dress fitting", "Zip replacement", "School uniform tailoring",
                           "Suit alteration"),
    "printing-services": ("Photocopy (per page)", "Colour print", "Binding", "Lamination", "Passport photos",
                          "Scanning"),
    "other-services": ("Delivery booking", "Gift packing", "Key cutting", "Phone charging", "Document typing"),
}
_QUALIFIERS = ("", "Premium ", "Value ", "Family ", "Fresh ", "Classic ", "Select ", "Daily ", "Super ", "Local ")
_SIZES = ("", " — small", " — medium", " — large", " — 1 kg", " — 2 kg", " — 500 g", " — pack of 6", " — 1 litre",
          " — pair", " — single")
# Shop category → the product categories its items are drawn from (existing approved slugs only).
SHOP_ITEM_CATEGORIES = {
    "butchery": ("meat-fish", "groceries"), "bakery": ("bakery-goods", "beverages"),
    "greengrocer": ("fresh-produce", "groceries"), "restaurant": ("prepared-food", "beverages"),
    "boutique": ("clothing", "tailoring-services"), "electronics": ("electronics-phones", "repair-services"),
    "shoes": ("footwear", "repair-services"), "beauty": ("beauty-care", "beauty-services"),
    "hardware": ("hardware-tools", "home-furniture"), "pharmacy": ("health", "beauty-care"),
    "general": ("groceries", "stationery-books", "other-products", "printing-services", "other-services"),
}
# Price band (KES cents) per product category.
_PRICE_BAND = {
    "fresh-produce": (2_000, 40_000), "meat-fish": (30_000, 120_000), "bakery-goods": (1_000, 250_000),
    "groceries": (5_000, 60_000), "beverages": (3_000, 40_000), "prepared-food": (10_000, 80_000),
    "clothing": (40_000, 450_000), "footwear": (50_000, 600_000), "beauty-care": (8_000, 120_000),
    "health": (5_000, 300_000), "electronics-phones": (20_000, 800_000), "home-furniture": (15_000, 900_000),
    "hardware-tools": (1_000, 1_200_000), "stationery-books": (2_000, 150_000), "other-products": (10_000, 250_000),
    "repair-services": (20_000, 500_000), "beauty-services": (20_000, 300_000),
    "tailoring-services": (10_000, 250_000), "printing-services": (500, 50_000), "other-services": (5_000, 50_000),
}


def item_kind(product_category: str, kinds: dict) -> str:
    return kinds.get(product_category, "product")


def listing(shop_category: str, b: int, s: int, n: int) -> dict:
    """The n-th catalogue item of shop (b, s): title, description, category, price, stock (deterministic)."""
    cats = SHOP_ITEM_CATEGORIES.get(shop_category, SHOP_ITEM_CATEGORIES["general"])
    cat = cats[n % len(cats)]
    stems = _ITEMS[cat]
    k = _h("item", b, s, n)
    # n walks the stems first so the items of one shop are distinct; qualifier and size vary by shop
    stem = stems[(n // len(cats) + k) % len(stems)]
    size = "" if cat.endswith("-services") else _SIZES[(k >> 16) % len(_SIZES)]
    title = f"{_QUALIFIERS[(k >> 8) % len(_QUALIFIERS)]}{stem}{size}"
    lo, hi = _PRICE_BAND[cat]
    price = lo + (k >> 24) % (hi - lo + 1)
    price = max(100, price - price % 50)                      # whole 50-cent steps
    return {
        "title": title[:200],
        "description": f"{title}. {SYNTHETIC_LABEL} — not a real offer.",
        "product_category": cat,
        "price_cents": int(price),
        "stock_qty": 50 + (k >> 40) % 450,
        "low_stock_threshold": 5,
    }
