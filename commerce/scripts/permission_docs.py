"""Generate the permission documentation of Commerce from the catalogue and the route declarations (M8 / WP-C8).

    python -m PE.commerce.scripts.permission_docs            # (re)write the three documents under docs/commerce/
    python -m PE.commerce.scripts.permission_docs --check    # exit 1 if a document is not what the code generates

    docs/commerce/permission-catalogue.md        what is IN FORCE: the catalogue in its nine areas, the safe-minimum
                                                 outcome per role, and the permission every route declares
    docs/commerce/permission-grid-proposal.md    a PROPOSAL for the Project Owner (OD-29) — NOT policy
    docs/commerce/permission-grid-proposal.json  the same proposal as a grid document. It names no approval and is
                                                 marked a proposal: the service REFUSES to load it
                                                 (core/permissions.py validate_grid)

The proposal below (``PROPOSAL``) lives in this script only. The service never imports this module
(tests/test_permission_engine.py); what is in force is core/permissions.py.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "sqlite://")          # importing the route table opens no connection

from PE.commerce.core import permissions as perms  # noqa: E402

DOCS = Path(__file__).resolve().parents[2] / "docs" / "commerce"
CATALOGUE_MD, PROPOSAL_MD, PROPOSAL_JSON = (
    "permission-catalogue.md", "permission-grid-proposal.md", "permission-grid-proposal.json")

A, D, R = perms.ALLOWED, perms.DENIED, perms.APPROVAL_REQUIRED

# ---------------------------------------------------------------------------------------------------------------
# PROPOSAL for the Project Owner (owner-decision register OD-29, option (a): "engineering proposes the grid from the
# agreement, the owner approves it"). NOT POLICY. Read from the names of the six duty profiles; every cell is the
# Owner's to change. Only ``operation`` permissions appear: governance, approval and financial permissions are fixed
# by the Owner's established rules and are not part of a grid. A cell that is absent is ``denied``.
# ---------------------------------------------------------------------------------------------------------------
PROPOSAL: dict[str, dict[str, str]] = {
    "sales_assistant": {
        "shop_profile.storefront.read": A, "inventory.stock.read": A, "sales.order.read": A,
        "sales.order.negotiate": A, "sales.order.cancel": R, "sales.basket.manage": A,
        "customers.inquiry.read": A, "customers.inquiry.mark_read": A,
        # M9 / WP-C9: the person at the counter may correct today's hours — with a Manager's approval
        "shop_profile.hours.manage": R,
    },
    "cashier": {
        "sales.order.read": A,
        # taking payments, cash and refunds are FINANCIAL: not delegable in WP-C8 — WP-C10 / OD-31 decide them
    },
    "stock_assistant": {
        "shop_profile.storefront.read": A, "inventory.stock.read": A, "inventory.stock.adjust": A,
        "inventory.transfer.manage": R,
        # M9 / WP-C9: suppliers and their prices are the business's private records — proposed to stay with the
        # Owner and the Manager (an explicit "denied", so that the Owner sees the cell)
        "inventory.supplier.manage": D,
    },
    "catalogue_assistant": {
        "shop_profile.storefront.read": A, "catalogue.listing.create": A, "catalogue.listing.update": A,
        "catalogue.listing.delete": R, "catalogue.variant.manage": A, "catalogue.publish": R,
        "catalogue.discount.manage": R, "catalogue.promotion.manage": R,
        # M9 / WP-C9: the shop's published profile (name, description, media) — with a Manager's approval
        "shop_profile.profile.update": R,
    },
    "customer_assistant": {
        "customers.inquiry.read": A, "customers.inquiry.mark_read": A, "customers.presence.read": A,
        "customers.profile.read": A, "customers.conversation.reply": A, "reputation.comment.moderate": R,
        "customers.conversation.read": A, "customers.prompt.send": A, "customers.call.answer": A,
        "reputation.review.reply": R,
    },
    "fulfilment_assistant": {
        "sales.order.read": A, "sales.order.cancel": R, "sales.fulfilment.update": A, "inventory.stock.read": A,
        # M9 / WP-C9: branch settings (timezone, collection / delivery offered, preparation time) — proposed to stay
        # with the Owner and the Manager (an explicit "denied", so that the Owner sees the cell)
        "shop_profile.settings.manage": D,
    },
}


def proposal_document() -> dict:
    grid: dict[str, dict[str, str]] = {}
    for profile, cells in PROPOSAL.items():
        for key, outcome in cells.items():
            grid.setdefault(key, {})[f"{perms.STAFF}:{profile}"] = outcome
    return {
        "status": "PROPOSAL - not approved by the Project Owner (OD-29); the service refuses to load this file",
        "approval_reference": "",
        "grid": {k: dict(sorted(v.items())) for k, v in sorted(grid.items())},
    }


def _routes() -> list[tuple[str, str, perms.Declared]]:
    from PE.commerce.main import app
    return [(m, p, d) for m, p, d in perms.route_declarations(app)]


def _status(p: perms.Permission) -> str:
    return f"planned ({p.planned})" if p.planned else "in use"


HEADER = ("<!-- GENERATED by `python -m PE.commerce.scripts.permission_docs` from commerce/core/permissions.py and "
          "the route declarations. Do not edit: change the code and regenerate. -->\n")


def catalogue_md() -> str:
    routes = _routes()
    by_permission: dict[str, list[str]] = {}
    for method, path, declared in routes:
        by_permission.setdefault(declared.permission, []).append(f"`{method} {path}`")
    out = [HEADER, "# Commerce permission catalogue — what is in force (M8 / WP-C8)\n",
           "> **Policy in force.** OD-29 and OD-30 were **decided by the Project Owner on 8 December 2026** "
           "(owner-decision register, update of 2026-12-15) and are built: Staff authority is a predefined, "
           "Owner-approved duty profile and nothing else, default deny, and Staff grant nothing (OD-29); the Owner "
           "alone appoints and removes a Manager, and a Manager manages the Staff of the scope of its own membership "
           "(OD-30). **One thing is still the Owner's:** which operation each duty profile holds. No Owner-approved "
           "record of it exists, so every bundle is **empty** — the decision's own default deny, here called the "
           "SAFE MINIMUM. Nothing in this document is an Owner-approved grid. The proposal prepared for the Owner is "
           "a separate document: [permission-grid-proposal.md](permission-grid-proposal.md).\n",
           "## 1. Roles, duty profiles, outcomes\n",
           "- **Roles in a business:** `owner` (the business owner — `businesses.owner_user_uuid`, never a membership "
           "row), `manager`, `staff`. A business role is not a Weespas role.",
           "- **Duty profiles of Staff** (a named bundle of permissions; the person stays Staff): "
           + ", ".join(f"`{k}` ({t})" for k, t in perms.DUTY_PROFILES.items()) + ".",
           "- **Bundles in force:** " + ("; ".join(
               f"`{k}`: " + (", ".join(f"`{x}`" for x in sorted(v)) or "empty") for k, v in perms.PROFILE_BUNDLES.items()))
           + ". The content of each bundle is not evidenced by an Owner-approved record (the one open item of "
           "OD-29): until it is, a Staff member holds the member basics only.",
           "- **Outcomes:** `allowed`, `denied`, `approval_required` (the approval of a Manager covering the shop, or "
           "of the Owner — given in the app by that signed-in person; a PIN is not built).\n",
           "## 2. The safe minimum, by kind of permission\n",
           "| Kind | Owner | Manager | Staff | Changeable by an approved grid |", "|---|---|---|---|---|"]
    sample = {k: next(p for p in perms.CATALOGUE if p.kind == k) for k in perms.KINDS}
    notes = {perms.GOVERNANCE: "governance: the business, its Managers (appointing and removing one is the Owner's "
                               "alone — OD-30), its consents, its audit log",
             perms.STAFF_MANAGEMENT: "managing STAFF (OD-30): inviting, assigning an approved duty profile, "
                                     "deactivating, reactivating, removing — a Manager only for the Staff of the "
                                     "scope of its own membership, never a Manager",
             perms.OPERATION: "operations of a shop", perms.APPROVAL: "deciding approval requests",
             perms.FINANCIAL_READ: "reading financial records (the Owner: read-only)",
             perms.FINANCIAL_WRITE: "payments, refunds, delegation — built in WP-C10; nothing is delegable here",
             perms.MEMBER: "a member's own authority and own approval requests"}
    for kind in perms.KINDS:
        p = sample[kind]
        staff = perms.safe_minimum(p, perms.STAFF, "cashier")
        if kind == perms.OPERATION:
            staff = "by duty profile (bundles empty: denied)"
        out.append(f"| `{kind}` — {notes[kind]} | {perms.safe_minimum(p, perms.OWNER)} | "
                   f"{perms.safe_minimum(p, perms.MANAGER)} | {staff} | "
                   f"{'yes (Manager, Staff profiles)' if kind in perms.ADJUSTABLE_KINDS else 'no — fixed'} |")
    out += ["", "A route bound `owner-account` (§4) is reached by the business Owner only, whatever the table says for "
            "Manager: it is an M7 route keyed on the caller's own seller account. Its records are re-keyed to a shop — "
            "and opened to members through this engine — by the package that owns the operation (WP-C9 / WP-C10).\n",
            "## 3. The catalogue — nine areas\n"]
    for number, (area, title) in enumerate(perms.AREAS.items(), start=1):
        out += [f"### 3.{number} {title} (`{area}`)\n",
                "| Permission | What | Kind | Status | Owner | Manager | Staff | Attributed | Routes |",
                "|---|---|---|---|---|---|---|---|---|"]
        for p in (x for x in perms.CATALOGUE if x.area == area):
            staff = sorted({perms.safe_minimum(p, perms.STAFF, d) for d in perms.DUTY_PROFILES})
            out.append(f"| `{p.key}` | {p.title} | {p.kind} | {_status(p)} | {perms.safe_minimum(p, perms.OWNER)} | "
                       f"{perms.safe_minimum(p, perms.MANAGER)} | {' / '.join(staff)} | "
                       f"{'yes' if p.sensitive else 'no'} | {'<br>'.join(by_permission.get(p.key, [])) or '—'} |")
        out.append("")
    out += ["## 4. Every route and the permission it declares\n",
            "Access classes that are not a business permission: `public` (no identity), `discovery` (any signed-in "
            "person, no shop context — published fields only), `self` (the signed-in person's own records), "
            "`platform` (a Weespas platform-staff action on its own service credential). A business permission is "
            "bound `membership` (the engine resolves the path's shop / business against the caller's membership in "
            "force and enforces the outcome) or `owner-account` (see §2).\n",
            "| Route | Declares | Binding | Also serves |", "|---|---|---|---|"]
    for method, path, d in routes:
        binding = d.binding or "—"
        if d.binding == perms.MEMBERSHIP:
            binding = f"membership ({d.scope})"
        out.append(f"| `{method} {path}` | `{d.permission}` | {binding} | {', '.join(d.also) or '—'} |")
    counts = {}
    for _m, _p, d in routes:
        key = d.binding or d.permission
        counts[key] = counts.get(key, 0) + 1
    out += ["", f"{len(routes)} routes: " + ", ".join(f"{n} {k}" for k, n in sorted(counts.items())) + ".", ""]
    return "\n".join(out)


def proposal_md() -> str:
    out = [HEADER, "# PROPOSAL — permission grid for Owner review (OD-29) — NOT POLICY\n",
           "> **This is a proposal by engineering for the Project Owner. It is not approved, it is not in force, and "
           "the service refuses to load it.** What is in force is the safe minimum (every duty-profile bundle "
           "empty): [permission-catalogue.md](permission-catalogue.md). The Project Owner decided the MODEL of OD-29 "
           "on 8 December 2026 — predefined, Owner-approved duty profiles, default deny, Staff grant nothing — and "
           "that decision does not state which operation each profile holds. **That content is what is requested "
           "here**: the Owner approves, changes or replaces the cells below. Until then no cell is in force, and "
           "none is to be read as approved. Every cell is the Owner's to change.\n",
           "## What the proposal covers — and what it cannot\n",
           "- Only **operation** permissions, for the six Staff duty profiles. A Manager is `allowed` every operation "
           "within the scope of the membership (the safe minimum already) — the Owner may restrict cells for Manager "
           "in the approved grid as well.",
           "- **Not in any grid:** governance (the Owner's), managing Staff (the Owner's and, within the scope of "
           "its membership, a Manager's — OD-30, fixed; never a duty profile's: Staff grant nothing — OD-29), "
           "deciding approvals (Owner / Manager), and everything "
           "financial. Nothing financial is delegable in WP-C8; the Cashier's payment permissions, refunds and "
           "delegation are WP-C10 with OD-31.",
           "- `planned` permissions have no route yet: their cells take effect when the package that builds the "
           "operation arrives.",
           "- Where this proposal says `approval_required`, the approval is a Manager's (or the Owner's), in-app.\n",
           "## The proposed grid\n",
           "| Permission | What | Status | " + " | ".join(perms.DUTY_PROFILES.values()) + " |",
           "|---|---|---|" + "---|" * len(perms.DUTY_PROFILES)]
    for p in (x for x in perms.CATALOGUE if x.kind == perms.OPERATION):
        cells = [PROPOSAL[d].get(p.key, D) for d in perms.DUTY_PROFILES]
        out.append(f"| `{p.key}` | {p.title} | {_status(p)} | " + " | ".join(
            f"**{c}**" if c != D else c for c in cells) + " |")
    out += ["", "## How an approved grid is put in force\n",
            "The Owner's decision is recorded (owner-decision register), the grid document "
            "(`permission-grid-proposal.json`, edited to the decision) gets its `approval_reference` and loses its "
            "`status: PROPOSAL` line, and the service is started with `COMMERCE_PERMISSION_GRID_FILE` pointing at it. "
            "A document without an approval reference, marked a proposal, or touching a governance / approval / "
            "financial permission is refused at start-up.", ""]
    return "\n".join(out)


def documents() -> dict[str, str]:
    return {CATALOGUE_MD: catalogue_md(), PROPOSAL_MD: proposal_md(),
            PROPOSAL_JSON: json.dumps(proposal_document(), indent=2, sort_keys=True) + "\n"}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m PE.commerce.scripts.permission_docs", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true", help="verify the documents instead of writing them")
    ap.add_argument("--out", type=Path, default=DOCS)
    a = ap.parse_args(argv)
    stale = []
    for name, content in documents().items():
        path = a.out / name
        if a.check:
            if not path.exists() or path.read_text(encoding="utf-8") != content:
                stale.append(name)
        else:
            path.write_text(content, encoding="utf-8")
            print(f"wrote {path}")
    if stale:
        print("stale (regenerate with python -m PE.commerce.scripts.permission_docs): " + ", ".join(stale),
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
