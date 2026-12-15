"""M10 / WP-C10 — AC-C10-6: WeeStock consumes only contract-listed fields; a contract change without a version
change fails a test.

The contract ``pe-commerce-financial-record/1`` (core/financial_contract.py; the document:
docs/commerce/weestock-financial-record-contract.md) was written FROM what WeeStock's readers read today. Its
"protected" set is an engineering proposal — option (b) of OD-32 — awaiting the Owner; the tests keep that statement
in the contract and in the document.
"""
import ast
import importlib
import inspect
from pathlib import Path

from PE.commerce.core import financial_contract as contract
from PE.commerce.core import rls
from PE.commerce.core.database import Base
import PE.commerce.models  # noqa: F401

# version → the fingerprint of the contract's field sets. A CHANGE OF ANY FIELD SET NEEDS A NEW VERSION: add its pin
# here and keep the old ones (they are the history of the contract). Editing a pin in place is the failure this
# test exists to catch.
PINS = {1: "5f01fa53298558f832a8e5fb52ac1c89c3fd024eb1ce6dd5f5de7bcc69b66235"}
REPO = Path(__file__).resolve().parents[2]
DOCUMENT = REPO / "docs" / "commerce" / "weestock-financial-record-contract.md"


def test_ac_c10_6_a_contract_change_without_a_version_change_fails():
    assert contract.ID == "pe-commerce-financial-record/1" and contract.VERSION in PINS
    assert contract.fingerprint() == PINS[contract.VERSION], (
        "the field sets of pe-commerce-financial-record changed: publish a NEW version (VERSION, a new pin, the "
        "document) — never edit a published version")
    # the mechanism itself: any change of any list changes the fingerprint
    original = contract.fingerprint()
    for name, mutate in (("CONSUMABLE", lambda d: d.__setitem__("receipts", d["receipts"] + ("gross_cents",))),
                         ("AGGREGATE_ONLY", lambda d: d.__setitem__("orders", ())),
                         ("PROTECTED_PROPOSAL", lambda d: d.pop("order_events")),
                         ("NEVER_EXPOSED", lambda d: d.__setitem__("receipts", ()))):
        saved = dict(getattr(contract, name))
        try:
            mutate(getattr(contract, name))
            assert contract.fingerprint() != original, name
        finally:
            getattr(contract, name).clear()
            getattr(contract, name).update(saved)
    assert contract.fingerprint() == original


def _attribute_reads(module) -> dict[str, set[str]]:
    """{model class name: attributes read} in a module's source — every ``Model.attr`` expression."""
    found: dict[str, set[str]] = {}
    for node in ast.walk(ast.parse(inspect.getsource(module))):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            found.setdefault(node.value.id, set()).add(node.attr)
    return found


def test_ac_c10_6_weestock_readers_consume_only_contract_listed_fields():
    tables = Base.metadata.tables
    consumed: dict[str, set[str]] = {t: set() for t in contract.CONSUMABLE}
    for name in contract.READERS:
        module = importlib.import_module(name)
        reads = _attribute_reads(module)
        imported = {n for n in dir(module)}
        # no reader of this version touches an M10 record (or the event log): they are not consumable in /1
        assert not (imported & set(contract.UNCONSUMED_MODELS)), (name, imported & set(contract.UNCONSUMED_MODELS))
        for model, table in contract.SOURCE_MODELS.items():
            columns = {a for a in reads.get(model, set()) if a in tables[table].columns}
            extra = columns - set(contract.CONSUMABLE[table])
            assert not extra, f"{name} reads {table}.{sorted(extra)}: not in {contract.ID}"
            consumed[table] |= columns
    # … and the contract lists nothing that no reader reads (it was written from the readers)
    assert {t: tuple(sorted(c)) for t, c in consumed.items()} == contract.CONSUMABLE
    # every listed field exists
    for table, fields in {**contract.CONSUMABLE, **contract.AGGREGATE_ONLY}.items():
        assert set(fields) <= set(tables[table].columns.keys()), table
    for table, fields in contract.NEVER_EXPOSED.items():
        assert table in tables and (fields == ("*",) or set(fields) <= set(tables[table].columns.keys())), table
    for table in contract.PROTECTED_PROPOSAL:
        assert table in tables
    # a never-exposed field is not consumable
    for table, fields in contract.NEVER_EXPOSED.items():
        assert not (set(fields) & set(contract.CONSUMABLE.get(table, ()))), table


def test_weestock_reaches_the_contract_through_its_own_role_and_no_m10_row():
    assert contract.ACCESS_ROLE == rls.PURPOSE_ROLES["weesstock"] == "commerce_weesstock"
    named = {(p.table, p.to) for p in rls.POLICIES}
    weesstock_tables = {t for t, to in named if to == "weesstock"}
    # what the role's policies open: the consenting sellers' orders, receipts and inquiries (+ its purpose record)
    assert weesstock_tables == {"orders", "receipts", "listing_inquiries", "service_purpose_records"}
    from PE.commerce.core.rls_financial import FINANCIAL_TABLES
    assert not (weesstock_tables & set(FINANCIAL_TABLES))            # no policy: no row of any M10 table
    for table in FINANCIAL_TABLES:
        assert {to for t, to in named if t == table} <= {"app", "sweeper"}, table
    # the protected set is append-only at the database (trigger and grants: ops/db/privileges.py)
    from PE.ops.db.privileges import COMMERCE
    assert set(contract.PROTECTED_PROPOSAL) <= set(COMMERCE.append_only)
    assert set(contract.CORRECTION_RECORD_TYPES) == {"refund", "reversal", "correction", "chargeback", "adjustment"}


def test_the_document_states_the_contract_and_that_its_protected_set_awaits_the_owner():
    text = DOCUMENT.read_text(encoding="utf-8")
    assert contract.ID in text and contract.fingerprint() in text
    assert "OD-32" in text and "engineering proposal" in text and "awaiting the Owner" in text
    assert "option (b)" in contract.PROTECTED_STATUS and "awaiting the Owner" in contract.PROTECTED_STATUS
    for table, fields in contract.CONSUMABLE.items():
        for f in fields:
            assert f"`{table}.{f}`" in text, f"the document does not list {table}.{f}"
    assert contract.ACCESS_ROLE in text
