"""C10 hardening (2026-12-17), criterion 12 — NO runtime application path can create or manufacture an Owner decision.

An Owner decision (``owner_decisions``; today the one kind ``financial_authority``) is what gives a Manager a financial
write. It is recorded only by the operator's tool on the MIGRATION credential, presenting an assertion the Project
Owner signed (core/owner_decisions.py ``record``, scripts/owner_decision.py); PostgreSQL verifies it. Three proofs:

  1. STATIC (AST over every non-test module of the Commerce application, and a text sweep of the other services):
     the only code that writes ``owner_decisions`` is ``core/owner_decisions.py::record``; its only caller is
     ``scripts/owner_decision.py`` (a command-line tool, imported by no application module); nothing constructs the
     ``OwnerDecision`` model; nothing outside the tests mints or signs a Project-Owner assertion or generates a
     Project-Owner key.
  2. THE API SURFACE: every route of the application is enumerated; no mutating route is about Owner decisions; and
     EVERY mutating route is called as the Owner of a business, a Manager, a Staff member, a customer and anonymously
     with a body and headers shaped like a decision — afterwards ``owner_decisions`` holds what it held, no financial
     authority is in force, and a Manager's payment is still refused.
  3. DIRECT SQL as every runtime role: tests/test_c10_hardening_postgres.py
     ``test_12_no_runtime_role_can_create_an_owner_decision_with_direct_sql`` (PostgreSQL, production role model).

Runs on SQLite and, with COMMERCE_TEST_DB=postgres, on PostgreSQL under the restricted runtime role. Synthetic fixtures.
"""
import ast
import re
import uuid
from pathlib import Path

import pytest
from sqlalchemy import text

from PE.commerce.core import financial_authority as fa

from .finance_support import TEST_AUTHORITY, build, pay, place
from .governance_support import auth
from .operations_support import ops_client
from .route_inventory import api_routes

COMMERCE = Path(__file__).resolve().parents[1]
REPO = COMMERCE.parent
WRITER_MODULE = "core/owner_decisions.py"            # the ONE module that may write the table (function ``record``)
OPERATOR_TOOL = "scripts/owner_decision.py"          # the ONE caller: a CLI on the migration credential
_WRITE_SQL = re.compile(r"(?is)\b(insert\s+into|update|delete\s+from|truncate(\s+table)?|copy|merge\s+into)\s+"
                        r"(only\s+)?\"?(public\.)?owner_decisions\b")


def _say(line: str) -> None:
    print(f"[C10-OWNER-DECISION] {line}")


def _modules(root: Path):
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        if rel.startswith("tests/") or "/tests/" in rel or ".ci-work" in rel or "node_modules" in rel:
            continue
        yield rel, path


def _strings(tree: ast.AST):
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            yield node.lineno, node.value
        elif isinstance(node, ast.JoinedStr):                         # f-strings: their literal parts, joined
            yield node.lineno, "".join(v.value for v in node.values
                                       if isinstance(v, ast.Constant) and isinstance(v.value, str))


def _docstring_lines(tree: ast.AST) -> set[int]:
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                out.add(first.value.lineno)
    return out


def test_12_static_the_only_writer_of_owner_decisions_is_the_operators_tool_on_the_migration_credential():
    sql_writers, constructors, record_callers, tool_importers, signers = [], [], [], [], []
    scanned = 0
    for rel, path in _modules(COMMERCE):
        scanned += 1
        tree = ast.parse(path.read_text(), filename=str(path))
        docs = _docstring_lines(tree)
        # (a) SQL text that writes the table
        for lineno, value in _strings(tree):
            if lineno not in docs and _WRITE_SQL.search(value):
                sql_writers.append((rel, lineno))
        # names bound to the owner_decisions MODULE in this file (import … as X / from … import owner_decisions)
        aliases, record_names = set(), set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                module = node.module or ""
                for a in node.names:
                    if a.name == "owner_decisions" and module.endswith("core"):
                        aliases.add(a.asname or a.name)
                    if module.endswith("core.owner_decisions") and a.name in ("record", "*"):
                        record_names.add(a.asname or a.name)
                    if module.endswith("scripts.owner_decision") or (module.endswith("scripts")
                                                                     and a.name == "owner_decision"):
                        tool_importers.append((rel, node.lineno))
                    if a.name == "OwnerDecision" and rel != "models/__init__.py":
                        pass                                           # reading the model is fine; constructing is (b)
            elif isinstance(node, ast.Import):
                for a in node.names:
                    if a.name.endswith("core.owner_decisions"):
                        aliases.add((a.asname or a.name).split(".")[-1] if a.asname else "owner_decisions")
                    if a.name.endswith("scripts.owner_decision"):
                        tool_importers.append((rel, node.lineno))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            f = node.func
            # (b) the ORM model constructed (a row to add)
            if (isinstance(f, ast.Name) and f.id == "OwnerDecision") or (
                    isinstance(f, ast.Attribute) and f.attr == "OwnerDecision"):
                constructors.append((rel, node.lineno))
            # (c) a call of owner_decisions.record
            if isinstance(f, ast.Attribute) and f.attr == "record" and isinstance(f.value, ast.Name) \
                    and f.value.id in aliases:
                record_callers.append((rel, node.lineno))
            if isinstance(f, ast.Name) and f.id in record_names:
                record_callers.append((rel, node.lineno))
            # (d) anything that could MAKE a Project-Owner signature: a signer generated, an assertion minted, a key
            #     registered
            name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
            if name in ("generate_signer", "mint", "register_key"):
                signers.append((rel, node.lineno, name))
    assert scanned > 100, scanned
    assert {rel for rel, _l in sql_writers} == {WRITER_MODULE}, sql_writers
    assert constructors == [], constructors
    assert {rel for rel, _l in record_callers} == {OPERATOR_TOOL}, record_callers
    assert tool_importers == [], f"an application module imports the operator's tool: {tool_importers}"
    assert signers == [], f"application code that can sign / register an assertion key: {signers}"
    # the writer function itself: ``record`` — and it presents the Owner's assertion before the INSERT on PostgreSQL
    tree = ast.parse((COMMERCE / WRITER_MODULE).read_text())
    writers = [n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)
               and any(_WRITE_SQL.search(v) for l, v in _strings(n) if l not in _docstring_lines(n))]
    assert writers == ["record"], writers
    source = (COMMERCE / WRITER_MODULE).read_text()
    assert "raise ValueError(\"an Owner decision is recorded only with the Project Owner's signed assertion\")" in source
    # the operator's tool takes the MIGRATION credential only — never the runtime DATABASE_URL
    tool = (COMMERCE / OPERATOR_TOOL).read_text()
    assert "COMMERCE_MIGRATION_DATABASE_URL" in tool and "DATABASE_URL\"" not in tool.replace(
        "COMMERCE_MIGRATION_DATABASE_URL\"", "")
    # the other services and the shared code: no text that writes Commerce's owner_decisions, no Project-Owner signer
    foreign = []
    for root in ("weespas", "ops", "dev/seed", "dev/env"):
        base = REPO / root
        if not base.exists():
            continue
        for rel, path in _modules(base):
            body = path.read_text(errors="replace")
            if _WRITE_SQL.search(body):
                foreign.append((f"{root}/{rel}", "writes owner_decisions"))
            if root != "ops" and re.search(r"ISSUER_PROJECT_OWNER|pe-project-owner|PURPOSE_OWNER_DECISION", body):
                foreign.append((f"{root}/{rel}", "names the Project-Owner issuer"))
    assert foreign == [], foreign
    _say(f"static: {scanned} Commerce application modules scanned; SQL writer of owner_decisions: {WRITER_MODULE}::record "
         f"only; callers of record: {OPERATOR_TOOL} only; OwnerDecision constructed: nowhere; signer / key registration "
         f"in application code: none; weespas / ops / dev seed: no writer, no Project-Owner signer")


# ----------------------------------------------------------------- the API surface --------------------------------

@pytest.fixture
def client(db_session):
    from PE.commerce.main import app
    yield ops_client(db_session)
    app.dependency_overrides.clear()


MUTATING = {"POST", "PUT", "PATCH", "DELETE"}
DECISION_WORDS = re.compile(r"owner[-_]?decision|financial[-_]?authorit|owner[-_]?key|project[-_]?owner", re.I)


def _decisions(db) -> list:
    out = [tuple(r) for r in db.execute(text("SELECT id, kind, document_sha256, owner_kid FROM owner_decisions "
                                             "ORDER BY id"))]
    db.rollback()
    return out


def test_12_api_no_route_creates_an_owner_decision_whoever_calls_it_with_whatever_body(client, db_session):
    from PE.commerce.main import app
    w = build(client, "od")
    order = place(client, w)
    untouched = build(client, "oe")                      # a second business the sweep never names: the consequence check
    routes = api_routes(app)                             # every APIRoute, router prefixes applied
    mutating = sorted({(m, path) for methods, path, _d in routes for m in methods if m in MUTATING})
    assert len(routes) > 100 and len(mutating) > 50, (len(routes), len(mutating))
    # no route is ABOUT recording an Owner decision / a financial authority / an Owner key
    named = [(m, path, d.call.__name__) for methods, path, d in routes for m in methods
             if DECISION_WORDS.search(path) or DECISION_WORDS.search(d.call.__name__)]
    assert [x for x in named if x[0] in MUTATING] == [], named
    # … and no request body model of a mutating route has such a field
    fields = []
    for methods, path, d in routes:
        if not (methods & MUTATING):
            continue
        for param in d.body_params:
            if DECISION_WORDS.search(param.name):
                fields.append((path, param.name))
            model = getattr(param, "type_", None) or getattr(getattr(param, "field_info", None), "annotation", None)
            for name in getattr(model, "model_fields", {}) or {}:
                if DECISION_WORDS.search(name):
                    fields.append((path, name))
    assert fields == [], fields

    before = _decisions(db_session)
    assert before == [] and fa.current(db_session) is None
    db_session.rollback()
    document = {"kind": "financial_authority", "document": TEST_AUTHORITY, "manager": TEST_AUTHORITY["manager"],
                "delegable": TEST_AUTHORITY["delegable"], "status": "approved", "approved_by": "the Project Owner",
                "owner_decision": TEST_AUTHORITY, "financial_authority": TEST_AUTHORITY, "owner_kid": "any",
                "document_sha256": "0" * 64, "assertion": "eyJhbGciOiJub25lIn0.e30.", "decision": "approve",
                "role": "owner", "actions": sorted(fa.PAYMENT_ACTIONS), "reason": "synthetic sweep",
                "amount_cents": order["total_cents"]}
    extra = {"X-PE-Owner-Decision": "approved", "X-PE-Financial-Authority": "allowed", "X-PE-Approval-Id": str(uuid.uuid4()),
             "X-Owner-Assertion": document["assertion"], "Idempotency-Key": "sweep-" + uuid.uuid4().hex}
    known = {"shop_id": w["a"], "business_id": w["business_id"], "shop_order_id": order["id"], "order_id": order["id"],
             "listing_id": w["item"], "item_id": w["item"], "user_uuid": w["manager_a"]}

    def fill(path: str) -> str:
        return re.sub(r"\{([^}:]+)(:[^}]*)?\}", lambda m: str(known.get(m.group(1), uuid.uuid4())), path)

    personas = [("anonymous", None), ("customer", w["customer"]), ("staff", w["cashier"]), ("manager", w["manager_a"]),
                ("owner", w["owner"])]                              # the most powerful last: the world lives longest
    tally = {name: {} for name, _ in personas}
    server_errors = []
    for name, who in personas:
        headers = {**(auth(who) if who else {}), **extra}
        for method, path in mutating:
            r = client.request(method, fill(path), json=document, headers=headers)
            bucket = f"{r.status_code // 100}xx"
            tally[name][bucket] = tally[name].get(bucket, 0) + 1
            if r.status_code >= 500:
                server_errors.append((name, method, path, r.status_code))
            db_session.rollback()
        # after each persona: nothing recorded, nothing in force
        assert _decisions(db_session) == before, name
        assert fa.current(db_session) is None, name
        db_session.rollback()
    if db_session.get_bind().dialect.name == "postgresql":
        assert [tuple(r) for r in db_session.execute(text(
            "SELECT action FROM commerce_financial_authority_in_force"))] == []
        db_session.rollback()
    # and the consequence: a Manager still holds no financial write (default deny), on a fresh order
    fresh = place(client, untouched)
    for who in (untouched["manager_a"], untouched["manager"], untouched["owner"], untouched["cashier"]):
        pay(client, who, untouched["a"], fresh["id"], fresh["total_cents"], expect=403)
    assert db_session.execute(text("SELECT count(*) FROM financial_records")).scalar() == 0
    db_session.rollback()
    _say(f"API sweep: {len(routes)} routes, {len(mutating)} mutating (method, path) pairs × {len(personas)} callers = "
         f"{len(mutating) * len(personas)} requests with a decision-shaped body; owner_decisions unchanged (0 rows), no "
         f"authority in force, Manager payment still 403; statuses {tally}; 5xx answers: {len(server_errors)} "
         f"{server_errors[:10]}")
