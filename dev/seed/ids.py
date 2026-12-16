"""Every deterministic synthetic value of the seeder — ids, names, contact details, catalogue text.

Identifiers. Every identifier the seeder controls is a uuid5 in ONE dedicated namespace (``DEMO_NAMESPACE``), derived
from a stable seed key (``owner:17``, ``shop:17:3`` …). Two runs with the same configuration produce the same ids;
an existing row with such an id that is not the expected demo record is a COLLISION and is refused, never changed.

Rows created by a Commerce service get their primary key from the service's own default (uuid4). The commerce phase
installs a SQLAlchemy ``before_insert`` hook (commerce.py ``DeterministicIds``) that — only while the seeder is
performing a named operation — fills an EMPTY primary key with ``entity_id(op_key, table, n)``: the n-th row of
``table`` inserted by operation ``op_key``. The service code is unchanged and still decides what it inserts.

Contact details. E-mail addresses are under the reserved ``example.invalid`` domain (RFC 2606/6761: never
deliverable). Telephone numbers come from a DEVELOPMENT-ONLY allocator in National Destination Code 199 of the
Kenyan numbering plan: Communications Authority of Kenya, "Telecommunication Numbering Plan for Kenya" (May 2025,
CA/SRM/NNP/MAY/2025), NDC 199 — non-geographic mobile, national significant number of exactly 9 digits (min 9 /
max 9), "Shared resource for internal use for purposes network testing, experimentations"
(https://ca.go.ke/sites/default/files/CA/Numbering%20Plan/Telecommunication%20Numbering%20Plan%20for%20Kenya%20May%202025.pdf).
So every synthetic number is ``+254 199 XXX XXX`` (1 000 000 numbers), and none is a subscriber's: the plan reserves
the block for testing. (The former convention ``+254700000xxx`` sat in an OPERATOR-ASSIGNED block — real numbers —
and capped the seed at 3 000 accounts.) Allocation is deterministic by role and ordinal, in fixed disjoint role
blocks (``PHONE_BLOCKS``): owner #i → +254 199 0ii iii, and so on — two accounts never share a number by
construction, and the same account always gets the same number. A number already held by an existing account is a
COLLISION: that synthetic account is blocked and the existing one is never touched. Nothing is ever sent to any
number (safety.py provider tripwire); the seeder never calls an OTP / SMS / WhatsApp / voice path.

Weespas accepts these numbers unchanged (schemas/auth.py ``normalize_phone``: 12 digits starting 254 → '+254…'; the
sign-in form's ``isKenyanMobileLocal`` accepts 9 digits starting 1 or 7). No validation was changed for them.

Labels. Every human-readable synthetic value says so: names end in ``(demo)``, businesses / shops / listings carry
"PE demo seed — synthetic development data" in their description and a ``PE-DEMO-`` registration reference.
"""
from __future__ import annotations

import hashlib
import uuid

from PE.dev.seed import NAMESPACE_VERSION

DEMO_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "https://pe.invalid/" + NAMESPACE_VERSION)

EMAIL_DOMAIN = "example.invalid"
PHONE_COUNTRY = "+254"
PHONE_NDC = "199"                 # CA Kenya numbering plan (May 2025): NDC 199, NSN 9 digits, internal testing resource
PHONE_SUBSCRIBER_DIGITS = 6       # 9-digit NSN = "199" + 6 digits → 1 000 000 numbers
# role → (first subscriber number, capacity): disjoint blocks inside NDC 199, sized well above the default profile
PHONE_BLOCKS = {"owner": (0, 50_000), "manager": (50_000, 150_000), "staff": (200_000, 300_000),
                "customer": (500_000, 500_000)}
PHONE_ALLOCATOR = "ndc199-role-block/v1"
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


def phone(role: str, i: int) -> str:
    """The synthetic telephone number of account ``role`` #i: ``+254 199`` + the role block's base + i (6 digits)."""
    if role not in PHONE_BLOCKS:
        raise ValueError(f"unknown role {role!r}")
    base, cap = PHONE_BLOCKS[role]
    if not isinstance(i, int) or not 0 <= i < cap:
        raise ValueError(f"the NDC 199 block of role {role} holds {cap} numbers (index {i!r})")
    return f"{PHONE_COUNTRY}{PHONE_NDC}{base + i:0{PHONE_SUBSCRIBER_DIGITS}d}"


def phone_capacity(role: str) -> int:
    return PHONE_BLOCKS[role][1]


def is_synthetic_phone(value: str) -> bool:
    """True for a number of the development NDC 199 range (+254 199 XXX XXX)."""
    return (isinstance(value, str) and len(value) == 13 and value.startswith(PHONE_COUNTRY + PHONE_NDC)
            and value[4:].isdigit())


def phone_owner(value: str):
    """(role, i) a synthetic number was allocated to, or None."""
    if not is_synthetic_phone(value):
        return None
    n = int(value[7:])
    for role, (base, cap) in PHONE_BLOCKS.items():
        if base <= n < base + cap:
            return role, n - base
    return None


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
        "variants": _variants(cat, k, int(price)),
    }


# Variants: a share of the items of the categories where a size / colour / capacity choice is natural.
_VARIANT_SETS = {
    "clothing": ("size", ("S", "M", "L", "XL")), "footwear": ("size", ("38", "40", "42", "44")),
    "beauty-care": ("size", ("100 ml", "250 ml", "500 ml")), "electronics-phones": ("colour", ("Black", "White", "Blue")),
    "home-furniture": ("colour", ("Red", "Green", "Grey")), "beverages": ("pack", ("Single", "6-pack", "12-pack")),
}


def _variants(cat: str, k: int, price: int) -> list:
    spec = _VARIANT_SETS.get(cat)
    if spec is None or (k >> 48) % 5 >= 2:                # ~40 % of the items of those categories
        return []
    attr, values = spec
    n = 2 + (k >> 52) % (len(values) - 1)
    out = []
    for j, v in enumerate(values[:n]):
        p = max(100, price + j * max(50, price // 10))
        out.append({"name": v, "attributes": {attr: v}, "sku": f"PE-DEMO-{k % 100000:05d}-{j}",
                    "price_cents": int(p - p % 50), "stock_qty": 20 + (k >> (8 + 4 * j)) % 80})
    return out


def weekly_hours(shop_category: str, g: int) -> list:
    """Opening hours of shop g (Africa/Nairobi local time): weekdays, Saturday, and Sunday for some shops."""
    k = _h("hours", g)
    opens = ("07:00", "08:00", "08:30", "09:00")[k % 4]
    closes = ("18:00", "19:00", "20:00", "21:00")[(k >> 4) % 4]
    if shop_category == "restaurant":
        opens, closes = "10:00", ("22:00", "23:00")[(k >> 8) % 2]
    out = [{"weekday": d, "opens": opens, "closes": closes} for d in range(5)]
    out.append({"weekday": 5, "opens": "09:00", "closes": ("14:00", "17:00")[(k >> 12) % 2]})
    if (k >> 16) % 3 == 0:
        out.append({"weekday": 6, "opens": "10:00", "closes": "16:00"})
    return out


def offer_for(g: int, listings_of_shop: int):
    """A listing-scoped percentage offer for ~1 shop in 4: (item n, percent off, days) or None."""
    k = _h("offer", g)
    if k % 4 or not listings_of_shop:
        return None
    return (k >> 8) % listings_of_shop, 5 + (k >> 16) % 4 * 5, 30
