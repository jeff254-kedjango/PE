"""M10 / WP-C10, OD-33 — the receipt notice as ONE flow across both services: the REAL Commerce receipt outbox and
dispatcher (services/receipt_outbox.py: ``_tick`` — the standalone dispatcher's own pass, on its own purpose
credential — and ``WeespasTransport``) delivering to the REAL Weespas consumer (routers/internal_commerce.py →
services/receipt_channels.py → the ``notifications`` inbox), with a controlled in-process transport between them.

    Commerce API (pay)                 Commerce dispatcher (_tick, purpose ``sweeper``)
      → financial records + receipt      → WeespasTransport(httpx.Client)
        + ONE outbox event (one txn)         → FaultInjector (httpx transport: refused / timeout / 503 / lost answer /
                                                 502 after delivery / garbage answer — or straight through)
                                                 → the Weespas ASGI application (TestClient), its own database
                                                     POST /internal/commerce/receipt-issued (X-Service-Secret)
                                                     → the in-app inbox notification (one per event id)

Nothing is faked on either side of the wire: the fault injector only decides whether a request reaches Weespas and
whether its answer reaches Commerce. What it proves:

  1. a completed shop-order sale commits its financial records, ONE receipt and ONE outbox event atomically; a sale
     whose transaction fails leaves none of them, and nothing is ever delivered for it;
  2. the dispatcher delivers to the consumer, which files ONE in-app inbox notification and answers every channel;
  3. retries, lost answers and replays never file a second notification (``duplicate``);
  4. the receipt is readable by its customer and the shop's authorised side only; the notification is in its
     customer's inbox only;
  5. >= 100 injected transient failures across many sales, all recovered inside the ENGINEERING-DEFAULT retry
     bound; every attempt has a per-channel status (a failure its code); an event that cannot be delivered ends
     ``failed`` after the bound, is kept, and is never retried again;
  6. exactly one receipt and one notification per sale; no amount, item or payment detail in anything a notification
     carries; zero external messages (the external channels are disabled, unconsented SMS/WhatsApp are never tried,
     and only FAKE providers are registered); eTIMS is never called.

RUNNING IT. Both services in one interpreter: the Weespas environment plus GeoAlchemy2 (the only package Commerce has
that Weespas lacks — ci/constraints/{weespas,commerce}.txt). The plain Commerce environment cannot import Weespas: the
module is then SKIPPED with that reason, and PE_REQUIRE_RECEIPT_INTEGRATION=1 turns the skip into a failure (a skip
is not a pass). SQLite by default; COMMERCE_TEST_DB=postgres runs Commerce on a disposable PostgreSQL under the
production privilege model (tests/conftest.py: the dispatcher on the restricted ``commerce_sweeper`` role) and gives
Weespas its own fresh database on the same disposable server. docs/commerce/receipts-and-notifications.md has the
commands.

Synthetic fixtures only; nothing leaves the process.
"""
from __future__ import annotations

import inspect
import json
import os
import random
import re
import socket
import tempfile
import uuid
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from PE.commerce.core import tenancy
from PE.commerce.core.config import settings as commerce_settings
from PE.commerce.main import app as commerce_app
from PE.commerce.models.finance import (
    FinancialRecord, ReceiptDeliveryAttempt, ReceiptOutbox, ReceiptStatutoryReference, ShopReceipt,
)
from PE.commerce.services import etims, receipt_outbox, shop_receipts

from . import finance_support
from .finance_support import build, pay, place
from .governance_support import API, auth
from .operations_support import ok, ops_client

_PG = os.environ.get("COMMERCE_TEST_DB", "sqlite").strip().lower() == "postgres"
_REQUIRED = os.environ.get("PE_REQUIRE_RECEIPT_INTEGRATION", "").strip().lower() in {"1", "true", "yes"}
ENGINE = "postgresql" if _PG else "sqlite"


def _import_weespas() -> SimpleNamespace:
    """Import the Weespas application into this (Commerce test) process. Its settings read the environment ONCE, at
    import: the variables a Weespas test process sets (weespas/tests/conftest.py) are put in place for the import and
    restored afterwards — DATABASE_URL in particular, which both services read (Weespas's own engine is never used
    here: its ``get_db`` is overridden with the test's database)."""
    scratch = tempfile.mkdtemp(prefix="c10-weespas-")
    wanted = {"DATABASE_URL": f"sqlite:///{scratch}/unused.sqlite3", "SECRET_KEY": "c10-integration-test-only-" + "x" * 24,
              "APP_ENV": "test", "DEBUG": "false", "CELERY_BROKER_URL": "memory://",
              "CELERY_RESULT_BACKEND": "cache+memory://", "LEGACY_STORE_FENCE_ON_STARTUP": "false",
              "DATABASE_SCHEMA_STARTUP": ""}
    saved = {k: os.environ.get(k) for k in wanted}
    os.environ.update(wanted)
    try:
        from PE.weespas.core.config import settings
        from PE.weespas.core.database import Base, get_db
        from PE.weespas.main import app
        from PE.weespas.models.notification import Notification
        from PE.weespas.models.user import User, UserRole
        from PE.weespas.services import receipt_channels
        from PE.weespas.services.auth_service import get_current_user
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    return SimpleNamespace(settings=settings, Base=Base, get_db=get_db, app=app, Notification=Notification, User=User,
                           UserRole=UserRole, channels=receipt_channels, get_current_user=get_current_user)


try:
    W = _import_weespas()
except ImportError as exc:                                    # the plain Commerce environment
    if _REQUIRED:
        raise
    pytest.skip(f"the Weespas application cannot be imported in this environment ({exc}); run with the Weespas "
                "environment + GeoAlchemy2 (docs/commerce/receipts-and-notifications.md)", allow_module_level=True)

SECRET = "c10-commerce-service-secret-for-tests-0123456789"
WEESPAS_BASE = "http://weespas.internal.test"
EXTERNAL = ("push", "sms", "whatsapp")


def _authority(db):
    """The TEST-ONLY financial authority of tests/finance_support.py, whichever signature it has: ``authority()``
    (in-memory) or ``authority(db_session)`` (a DB-recorded Owner decision)."""
    params = [p for p in inspect.signature(finance_support.authority).parameters.values()
              if p.default is inspect.Parameter.empty]
    return finance_support.authority(db) if params else finance_support.authority()


def _metrics(name: str, data: dict) -> None:
    """Append the measured counts to RECEIPT_INTEGRATION_METRICS (a JSONL file outside the repository), if set."""
    path = os.environ.get("RECEIPT_INTEGRATION_METRICS")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"engine": ENGINE, "test": name, **data}, sort_keys=True) + "\n")
    print(f"[r2-integration] {ENGINE} {name} {json.dumps(data, sort_keys=True)}")


# ----------------------------- the wire between the services -----------------------------

FAULT_CODES = {                       # fault → the failure code Commerce must record for it
    "refused": "unreachable",         # connection refused: Weespas never saw the event
    "connect-timeout": "timeout",     # connect timed out: Weespas never saw the event
    "503": "http-503",                # an overloaded gateway answered for Weespas: never saw the event
    "lost": "timeout",                # Weespas FILED it; the answer was lost (read timeout)
    "502-after": "http-502",          # Weespas FILED it; the gateway answered 502
    "garbage": "answer-invalid",      # Weespas FILED it; what came back is not the contract
}
REACHES_CONSUMER = {"lost", "502-after", "garbage"}


class FaultInjector(httpx.BaseTransport):
    """The httpx transport of the dispatcher's client: per event id, a script of faults consumed one per request
    (an exhausted script passes requests straight through to the Weespas application)."""

    def __init__(self, weespas_client: TestClient):
        self.weespas = weespas_client
        self.script: dict[str, list[str]] = {}
        self.log: list[tuple[str, str]] = []                  # (event_id, fault | "ok")
        self.bodies: list[bytes] = []                         # every request body that left Commerce
        self.consumer_calls = 0

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        body = request.read()
        self.bodies.append(body)
        eid = json.loads(body).get("event_id", "?")
        queue = self.script.get(eid)
        fault = queue.pop(0) if queue else "ok"
        self.log.append((eid, fault))
        if fault == "refused":
            raise httpx.ConnectError("synthetic: connection refused", request=request)
        if fault == "connect-timeout":
            raise httpx.ConnectTimeout("synthetic: connect timeout", request=request)
        if fault == "503":
            return httpx.Response(503, json={"detail": "synthetic overload"}, request=request)
        assert request.url.host == httpx.URL(WEESPAS_BASE).host
        answer = self.weespas.request(request.method, request.url.path, content=body,
                                      headers={k: v for k, v in request.headers.items()
                                               if k.lower() in ("content-type", "x-service-secret")})
        self.consumer_calls += 1
        if fault == "lost":
            raise httpx.ReadTimeout("synthetic: the answer was lost", request=request)
        if fault == "502-after":
            return httpx.Response(502, text="synthetic bad gateway", request=request)
        if fault == "garbage":
            return httpx.Response(200, text="<html>synthetic proxy page</html>", request=request)
        return httpx.Response(answer.status_code, content=answer.content,
                              headers={"content-type": answer.headers.get("content-type", "application/json")},
                              request=request)

    def injected(self) -> int:
        return sum(1 for _e, f in self.log if f != "ok")


# ----------------------------- fixtures -----------------------------

@pytest.fixture
def client(db_session):
    yield ops_client(db_session)
    commerce_app.dependency_overrides.clear()


@pytest.fixture
def w(client):
    return build(client, "c10i")


@pytest.fixture
def weespas(monkeypatch):
    """The Weespas application on its OWN fresh database (SQLite in memory; under COMMERCE_TEST_DB=postgres a new
    database on the disposable PostgreSQL server), its consumer configured with Commerce's secret, FAKE providers
    registered for every external channel (they record; nothing is sent)."""
    admin = name = None
    if _PG:
        url = make_url(os.environ["COMMERCE_TEST_PG_URL"])
        admin = create_engine(url, isolation_level="AUTOCOMMIT")
        name = "wt_" + uuid.uuid4().hex[:12]
        with admin.connect() as c:
            c.execute(text(f"CREATE DATABASE {name}"))
        engine = create_engine(url.set(database=name))
    else:
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    W.Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)

    def _get_db():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    W.app.dependency_overrides[W.get_db] = _get_db
    monkeypatch.setattr(W.settings, "commerce_introspection_secret", SECRET)
    monkeypatch.setattr(commerce_settings, "weespas_introspection_secret", SECRET)
    monkeypatch.setattr(commerce_settings, "weespas_authority_url", WEESPAS_BASE)
    sent: list[tuple[str, str, str]] = []                      # (channel, user id, preview text) — fakes only
    saved = dict(W.channels.PROVIDERS)
    W.channels.PROVIDERS.clear()
    for channel in EXTERNAL:
        W.channels.PROVIDERS[channel] = (lambda ch: lambda user, preview, event: sent.append(
            (ch, user.id, f"{preview.title}\n{preview.body}")) or True)(channel)
    tc = TestClient(W.app)
    injector = FaultInjector(tc)
    previous = receipt_outbox.set_transport(receipt_outbox.WeespasTransport(client=httpx.Client(transport=injector)))
    try:
        yield SimpleNamespace(engine=engine, Session=Session, client=tc, injector=injector, sent=sent)
    finally:
        receipt_outbox.set_transport(previous)
        W.channels.PROVIDERS.clear()
        W.channels.PROVIDERS.update(saved)
        W.app.dependency_overrides.clear()
        engine.dispose()
        if admin is not None:
            with admin.connect() as c:
                c.execute(text(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)"))
            admin.dispose()


@pytest.fixture
def sealed(monkeypatch):
    """Nothing leaves the process: a real httpx network transport or an outbound socket connection fails the test
    (PostgreSQL is reached by libpq, not Python sockets); a statutory (eTIMS) transport that records and fails."""
    attempts = {"http": 0, "socket": 0, "etims": 0}

    def no_http(self, request):
        attempts["http"] += 1
        raise AssertionError(f"a real HTTP request left the process: {request.url}")

    real_connect = socket.socket.connect
    loopback = {"127.0.0.1", "::1", "localhost"}            # the disposable Redis of the denylist (ci/lib.sh)

    def guarded_connect(self, address):
        if self.family in (socket.AF_INET, socket.AF_INET6) and address[0] not in loopback:
            attempts["socket"] += 1
            raise AssertionError(f"an outbound socket connection was attempted: {address}")
        return real_connect(self, address)

    class NoEtims:
        def request(self, operation, payload):
            attempts["etims"] += 1
            raise AssertionError("an eTIMS request was made with eTIMS disabled")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", no_http)
    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(etims, "TRANSPORT", NoEtims())
    assert commerce_settings.etims_enabled is False
    yield attempts


@pytest.fixture
def dispatcher(db_session, monkeypatch):
    """The dispatcher's own pass (``receipt_outbox._tick``: purpose session ``sweeper``, advisory lock, purpose
    record). PostgreSQL: the conftest gave every purpose its restricted role (``commerce_sweeper``). SQLite: the
    sweeper's engine is the test database's. Backoff 0 so one tick is one retry; the ATTEMPT BOUND stays the
    engineering default."""
    monkeypatch.setattr(commerce_settings, "receipt_outbox_backoff_seconds", 0)
    if not _PG:
        tenancy.override_purpose_engines({"sweeper": db_session.get_bind()})

    def tick() -> dict:
        db_session.rollback()                                   # the shared SQLite connection: no open transaction
        counts = receipt_outbox._tick()
        assert set(counts) == {"due", "delivered", "failed_attempts", "exhausted"}, f"the tick failed: {counts!r}"
        return counts

    yield tick
    if not _PG:
        tenancy.override_purpose_engines({})


# ----------------------------- helpers -----------------------------

def weespas_user(wz, user_id: str, **fields):
    with wz.Session() as s:
        s.add(W.User(id=user_id, name=f"synthetic {user_id}", email=f"{user_id}-{uuid.uuid4().hex[:6]}@synthetic.test",
                     phone="+2547" + str(uuid.uuid4().int)[:8], hashed_password="x", role=W.UserRole.USER, **fields))
        s.commit()


def notifications(wz, user_id: str | None = None) -> list:
    with wz.Session() as s:
        q = s.query(W.Notification).filter(W.Notification.kind == W.channels.KIND_COMMERCE_RECEIPT)
        if user_id is not None:
            q = q.filter(W.Notification.user_id == user_id)
        return [SimpleNamespace(id=n.id, user_id=n.user_id, title=n.title, body=n.body, link=n.link) for n in q.all()]


def inbox(wz, user_id: str) -> list[dict]:
    with wz.Session() as s:
        user = s.get(W.User, user_id)
        s.expunge(user)
    W.app.dependency_overrides[W.get_current_user] = lambda: user
    try:
        r = wz.client.get("/api/v1/notifications")
        assert r.status_code == 200, r.text
        return r.json()
    finally:
        W.app.dependency_overrides.pop(W.get_current_user, None)


def attempts_by_event(db) -> dict[str, dict[int, list[tuple]]]:
    db.rollback()
    out: dict[str, dict[int, list[tuple]]] = {}
    for a in db.query(ReceiptDeliveryAttempt).order_by(ReceiptDeliveryAttempt.attempt,
                                                       ReceiptDeliveryAttempt.channel).all():
        out.setdefault(a.outbox_id, {}).setdefault(int(a.attempt), []).append((a.channel, a.status, a.failure_code))
    db.rollback()
    return out


def sell(client, db, w, customer: str, quantity: int = 2) -> tuple[dict, dict]:
    order = place(client, w, customer=customer, quantity=quantity)
    with _authority(db):
        receipt = pay(client, w["manager"], w["a"], order["id"], order["total_cents"]).json()["receipt"]
    return order, receipt


def private_strings(order: dict, receipt: dict) -> list[str]:
    """What a notification must never carry: the amounts (as cents and as money), the items, the payment."""
    total = int(order["total_cents"])
    return [str(total), f"{total / 100:.2f}", f"{total / 100:,.2f}", str(receipt["subtotal_cents"]),
            "Synthetic item", "cash", "Cash", receipt["receipt_hash"], receipt["chain_tip_hash"], "commission",
            "KES"]


_IDS = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_STAMPS = re.compile(r"\d{4}-\d{2}-\d{2}[T ][0-9:.]+(?:[+-]\d{2}:\d{2}|Z)?")


def assert_no_leak(texts: list[str], order: dict, receipt: dict) -> None:
    """No amount / item / payment detail. Identifiers and timestamps are removed first: a random UUID or a time
    may contain "5000" by chance, and neither is a disclosure."""
    for t in texts:
        t = _STAMPS.sub("<at>", _IDS.sub("<id>", t))
        for private in private_strings(order, receipt):
            assert private not in t, (private, t)


# ----------------------------- 1 · 2 · 4 · 6: one sale, end to end -----------------------------

def test_one_completed_sale_one_receipt_one_event_one_inbox_notification_visible_to_its_customer_only(
        client, w, db_session, weespas, dispatcher, sealed, request):
    weespas_user(weespas, w["customer"])
    weespas_user(weespas, w["customer2"])
    order, receipt = sell(client, db_session, w, w["customer"])
    eid = f"shop_order:{receipt['id']}"

    # 1. records + receipt + ONE event, committed together
    db_session.rollback()
    assert db_session.query(FinancialRecord).filter_by(shop_order_id=order["id"]).count() >= 2   # payment + settlement
    assert db_session.query(ShopReceipt).filter_by(shop_order_id=order["id"]).count() == 1
    events = db_session.query(ReceiptOutbox).all()
    assert [e.id for e in events] == [eid] and events[0].recipient_user_uuid == w["customer"]
    payload = json.loads(events[0].payload)
    assert set(payload) == {"event", "event_id", "receipt_kind", "receipt_id", "recipient_user_uuid", "shop_name",
                            "issued_at", "link"}
    assert_no_leak([events[0].payload], order, receipt)
    db_session.rollback()

    # 2. the dispatcher delivers; Weespas files ONE notification and answers every channel
    assert dispatcher() == {"due": 1, "delivered": 1, "failed_attempts": 0, "exhausted": 0}
    filed = notifications(weespas)
    assert len(filed) == 1
    n = filed[0]
    assert (n.id, n.user_id, n.link) == (W.channels.notification_id(eid), w["customer"], f"/trade/orders/{order['id']}")
    assert attempts_by_event(db_session) == {eid: {1: [("in_app", "delivered", None), ("push", "disabled", None),
                                                       ("sms", "disabled", None), ("whatsapp", "disabled", None)]}}

    # … by the dispatcher's own identity: it recorded its purpose under its own database role (PostgreSQL: the
    # restricted commerce_sweeper role of the production privilege model; SQLite: "development")
    from .conftest import owner_engine_for
    owner = owner_engine_for(request, db_session)
    with owner.connect() as c:
        recorded_roles = [r[0] for r in c.execute(text(
            "SELECT db_role FROM service_purpose_records WHERE purpose = 'sweeper' "
            "AND operation = 'receipt_outbox.dispatch'")).all()]
    if _PG:
        owner.dispose()                                      # SQLite: db_session's own engine — left alone
    assert len(recorded_roles) == 1
    assert recorded_roles[0].endswith("commerce_sweeper") if _PG else recorded_roles[0] == "development"
    db_session.rollback()

    # 3. delivered = done: further passes deliver nothing; replays of the same event are duplicates
    for _ in range(3):
        assert dispatcher()["due"] == 0
    replay = receipt_outbox.WeespasTransport(client=httpx.Client(transport=weespas.injector))
    for _ in range(25):
        answer = replay.deliver(payload)
        assert answer.ok and dict((c, s) for c, s, _f in answer.channels) == {
            "in_app": "duplicate", "push": "not_attempted", "sms": "not_attempted", "whatsapp": "not_attempted"}
    assert len(notifications(weespas)) == 1 and weespas.injector.consumer_calls == 26

    # 4. the receipt: its customer, and the shop's authorised side — nobody else
    mine = ok(client.get(f"{API}/me/shop-receipts/{receipt['id']}", headers=auth(w["customer"])))
    assert mine["tax_notice"] == "NOT A TAX INVOICE" and mine["tax_invoice"] is False
    assert not {"delivery", "commission_cents", "net_to_shop_cents", "buyer_uuid", "issued_by"} & set(mine)
    assert ok(client.get(f"{API}/me/shop-orders/{order['id']}/receipt", headers=auth(w["customer"])))["id"] == receipt["id"]
    for stranger in (w["customer2"], w["outsider"], w["manager"], w["owner"]):
        assert client.get(f"{API}/me/shop-receipts/{receipt['id']}", headers=auth(stranger)).status_code == 404
        assert client.get(f"{API}/me/shop-orders/{order['id']}/receipt", headers=auth(stranger)).status_code == 404
    shop_side = ok(client.get(f"{API}/shops/{w['a']}/shop-receipts/{receipt['id']}", headers=auth(w["owner"])))
    assert shop_side["delivery"]["state"] == "delivered" and shop_side["delivery"]["attempts"] == 1
    for refused in (w["customer"], w["customer2"], w["staff_a"], w["manager_b"], w["outsider"]):
        r = client.get(f"{API}/shops/{w['a']}/shop-receipts/{receipt['id']}", headers=auth(refused))
        assert r.status_code in (403, 404), (refused, r.status_code)
    # … and the notification: in its customer's inbox, in nobody else's
    mine_inbox = inbox(weespas, w["customer"])
    assert [i["id"] for i in mine_inbox] == [n.id] and mine_inbox[0]["kind"] == "commerce_receipt"
    assert inbox(weespas, w["customer2"]) == []

    # 6. nothing a notification carries discloses the sale; nothing external; no eTIMS
    assert_no_leak([n.title, n.body, n.link or "", json.dumps(mine_inbox)]
                   + [b.decode() for b in weespas.injector.bodies], order, receipt)
    assert n.title == f"Your receipt from {receipt['shop_name']}"
    assert weespas.sent == [] and sealed == {"http": 0, "socket": 0, "etims": 0}
    db_session.rollback()
    assert db_session.query(ReceiptStatutoryReference).count() == 0
    assert db_session.query(ShopReceipt).count() == 1 and db_session.query(ReceiptOutbox).count() == 1
    db_session.rollback()
    _metrics("one_sale", {"receipts": 1, "events": 1, "notifications": 1, "dispatch_attempts": 1,
                          "replayed_deliveries": 25, "consumer_calls": weespas.injector.consumer_calls,
                          "external_messages": len(weespas.sent), "etims_calls": sealed["etims"],
                          "dispatcher_db_role": recorded_roles[0]})


# ----------------------------- 5 · 6: >= 100 injected failures across many sales -----------------------------

def test_over_one_hundred_injected_transient_failures_across_many_sales_all_recover_within_the_bound(
        client, w, db_session, weespas, dispatcher, sealed):
    bound = commerce_settings.receipt_outbox_max_attempts
    assert bound == type(commerce_settings).model_fields["receipt_outbox_max_attempts"].default == 8
    rng = random.Random(20261215)                                     # reproducible
    sales = 30
    late = {3, 17}                                                    # their Weespas account appears after 2 passes
    buyers = [f"c10i-buyer-{i}" for i in range(sales)]
    for i, b in enumerate(buyers):
        if i not in late:
            weespas_user(weespas, b)
    sold = [sell(client, db_session, w, b, quantity=1 + i % 3) for i, b in enumerate(buyers)]
    eids = [f"shop_order:{r['id']}" for _o, r in sold]

    # every sale gets a script of transient faults that ends inside the bound (at most bound - 1 failures; the
    # two late accounts also fail their first 2 passes at the consumer: "recipient-unknown")
    kinds = sorted(FAULT_CODES)
    for i, eid in enumerate(eids):
        n = rng.randint(3, bound - 1) if i not in late else 0          # late: 2 consumer-side failures instead
        weespas.injector.script[eid] = [rng.choice(kinds) for _ in range(n)]
    planned = {eid: list(weespas.injector.script[eid]) for eid in eids}

    passes = []
    for p in range(bound + 2):
        if p == 2:
            for i in late:
                weespas_user(weespas, buyers[i])
        passes.append(dispatcher())
    assert passes[-1]["due"] == 0 and all(c["exhausted"] == 0 for c in passes)

    injected = weespas.injector.injected()
    db_session.rollback()
    receipts_count = db_session.query(ShopReceipt).count()
    events_count = db_session.query(ReceiptOutbox).count()
    db_session.rollback()
    assert injected >= 100 and receipts_count == events_count == sales

    # exactly ONE notification per sale, each in its own customer's inbox
    filed = notifications(weespas)
    assert len(filed) == sales
    assert sorted(n.id for n in filed) == sorted(W.channels.notification_id(e) for e in eids)
    for b, eid in zip(buyers, eids):
        assert [n.id for n in notifications(weespas, b)] == [W.channels.notification_id(eid)]

    # every attempt has a per-channel status; each injected fault is recorded with ITS code; the last attempt is the
    # delivery — a ``duplicate`` when an earlier attempt had reached the consumer and lost its answer
    recorded = attempts_by_event(db_session)
    unknown_recipient = total_attempts = 0
    for i, eid in enumerate(eids):
        rows = recorded[eid]
        total_attempts += len(rows)
        assert sorted(rows) == list(range(1, len(rows) + 1)) and len(rows) <= bound
        failures = [rows[a] for a in sorted(rows)[:-1]]
        reached_before = False
        script = iter(planned[eid])
        for att in failures:
            if att[0][0] == "transport":
                fault = next(script)
                assert att == [("transport", "failed", FAULT_CODES[fault])], (eid, att)
                reached_before = reached_before or fault in REACHES_CONSUMER
            else:                                               # the consumer answered: the account is not there yet
                assert i in late and att == [("in_app", "failed", "recipient-unknown"), ("push", "not_attempted", None),
                                             ("sms", "not_attempted", None), ("whatsapp", "not_attempted", None)], att
                unknown_recipient += 1
        assert next(script, None) is None                       # every planned fault was injected
        last = dict((c, (s, f)) for c, s, f in rows[max(rows)])
        assert last["in_app"] == (("duplicate" if reached_before else "delivered"), None), (eid, rows)
        assert {c: last[c][0] for c in EXTERNAL} == ({c: "not_attempted" for c in EXTERNAL} if reached_before
                                                      else {c: "disabled" for c in EXTERNAL})
        assert receipt_outbox.status_of_receipt(db_session, "shop_order", eid.split(":", 1)[1])["state"] == "delivered"
    db_session.rollback()
    assert unknown_recipient >= 1
    assert receipt_outbox.backlog(db_session) == {"pending": 0, "delivered": sales, "failed": 0}
    db_session.rollback()

    # nothing that crossed the wire or landed in an inbox discloses a sale; nothing external; no eTIMS
    for (order, receipt), eid in zip(sold, eids):
        n = next(x for x in filed if x.id == W.channels.notification_id(eid))
        assert_no_leak([n.title, n.body, n.link or ""], order, receipt)
    every_body = [b.decode() for b in weespas.injector.bodies]
    for order, receipt in sold:
        assert_no_leak(every_body, order, receipt)
    assert weespas.sent == [] and sealed == {"http": 0, "socket": 0, "etims": 0}
    duplicates = sum(1 for eid in eids if dict((c, s) for c, s, _f in recorded[eid][max(recorded[eid])])["in_app"]
                     == "duplicate")
    _metrics("over_100_injected_failures", {
        "sales": sales, "receipts": receipts_count, "events": events_count, "notifications": len(filed),
        "injected_transport_failures": injected, "consumer_recipient_unknown_failures": unknown_recipient,
        "total_failed_attempts": injected + unknown_recipient, "dispatch_attempts": total_attempts,
        "requests_on_the_wire": len(weespas.injector.log), "consumer_calls": weespas.injector.consumer_calls,
        "deliveries_answered_duplicate": duplicates, "passes": len(passes), "attempt_bound": bound,
        "faults_by_kind": {k: sum(1 for _e, f in weespas.injector.log if f == k) for k in kinds},
        "external_messages": len(weespas.sent), "etims_calls": sealed["etims"]})


# ----------------------------- 5: terminal behaviour -----------------------------

def test_an_event_that_cannot_be_delivered_ends_failed_after_the_bound_and_is_kept(
        client, w, db_session, weespas, dispatcher, sealed, monkeypatch):
    bound = commerce_settings.receipt_outbox_max_attempts
    weespas_user(weespas, "c10i-down")
    # (a) Weespas unreachable for good; (b) the customer has no Weespas account; (c) Commerce holds the wrong secret
    # for (c) only: a per-event switch in front of the real secret check
    _o1, r_down = sell(client, db_session, w, "c10i-down")
    _o2, r_ghost = sell(client, db_session, w, "c10i-no-account")
    _o3, r_secret = sell(client, db_session, w, w["customer"])
    weespas_user(weespas, w["customer"])
    down, ghost, wrong = (f"shop_order:{r['id']}" for r in (r_down, r_ghost, r_secret))
    weespas.injector.script[down] = ["refused"] * 1000
    real_deliver = receipt_outbox.WeespasTransport.deliver

    def deliver(self, event):
        if event["event_id"] == wrong:
            commerce_settings.weespas_introspection_secret = "not-the-commerce-secret-0123456789"
            try:
                return real_deliver(self, event)
            finally:
                commerce_settings.weespas_introspection_secret = SECRET
        return real_deliver(self, event)

    monkeypatch.setattr(receipt_outbox.WeespasTransport, "deliver", deliver)
    passes = [dispatcher() for _ in range(bound + 4)]
    assert sum(c["exhausted"] for c in passes) == 3 and all(c["due"] == 0 for c in passes[bound:])
    assert sum(c["failed_attempts"] for c in passes) == 3 * bound

    recorded = attempts_by_event(db_session)
    assert {e: len(recorded[e]) for e in (down, ghost, wrong)} == {down: bound, ghost: bound, wrong: bound}
    assert all(rows == [("transport", "failed", "unreachable")] for rows in recorded[down].values())
    assert all(rows == [("in_app", "failed", "recipient-unknown"), ("push", "not_attempted", None),
                        ("sms", "not_attempted", None), ("whatsapp", "not_attempted", None)]
               for rows in recorded[ghost].values())
    assert all(rows == [("transport", "failed", "http-401")] for rows in recorded[wrong].values())
    for r in (r_down, r_ghost, r_secret):
        status = receipt_outbox.status_of_receipt(db_session, "shop_order", r["id"])
        assert (status["state"], status["attempts"]) == ("failed", bound)
    db_session.rollback()
    assert receipt_outbox.backlog(db_session) == {"pending": 0, "delivered": 0, "failed": 3}
    # kept (append-only), never retried again, and NO notification anywhere
    assert db_session.query(ReceiptOutbox).count() == 3
    assert db_session.query(ReceiptDeliveryAttempt).filter(ReceiptDeliveryAttempt.outbox_id.in_([down, ghost, wrong])
                                                           ).count() == bound * (1 + 4 + 1)
    db_session.rollback()
    calls = len(weespas.injector.log)
    assert dispatcher()["due"] == 0 and len(weespas.injector.log) == calls
    assert notifications(weespas) == []
    # the receipt does not depend on the notice: the customer still reads it; the Owner sees the failure
    assert ok(client.get(f"{API}/me/shop-receipts/{r_secret['id']}", headers=auth(w["customer"])))["id"] == r_secret["id"]
    seen = ok(client.get(f"{API}/shops/{w['a']}/shop-receipts/{r_down['id']}", headers=auth(w["owner"])))
    assert seen["delivery"]["state"] == "failed" and seen["delivery"]["attempts"] == bound
    assert {c["channel"]: c["failure_code"] for c in seen["delivery"]["channels"]} == {"transport": "unreachable"}
    assert weespas.sent == [] and sealed == {"http": 0, "socket": 0, "etims": 0}
    _metrics("terminal_failure", {"events": 3, "attempts_each": bound, "failed_attempts": 3 * bound,
                                  "exhausted": 3, "notifications": 0, "attempts_after_exhaustion": 0,
                                  "external_messages": len(weespas.sent)})


# ----------------------------- 6: channels, consent, no fallback -----------------------------

def test_external_channels_need_configuration_and_recorded_consent_and_never_fall_back(
        client, w, db_session, weespas, dispatcher, sealed, monkeypatch):
    """Every external channel ENABLED (mode "all", fake providers): the customer without a recorded preference gets
    the in-app notice only — push/SMS/WhatsApp ``no_consent``, no provider called, no fallback. A customer whose
    recorded preference allows push gets push (a FAKE provider) and still no SMS/WhatsApp: no receipt consent for
    those exists. Commerce records every channel's status per attempt."""
    cfg = W.channels.channel_settings
    for ch in EXTERNAL:
        monkeypatch.setattr(cfg, f"receipt_channel_{ch}_enabled", True)
    monkeypatch.setattr(cfg, "receipt_channel_mode", "all")
    weespas_user(weespas, w["customer"])                                  # notify_push defaults to False
    weespas_user(weespas, w["customer2"], notify_push=True)
    o1, r1 = sell(client, db_session, w, w["customer"])
    o2, r2 = sell(client, db_session, w, w["customer2"])
    assert dispatcher()["delivered"] == 2
    recorded = attempts_by_event(db_session)
    assert recorded[f"shop_order:{r1['id']}"] == {1: [("in_app", "delivered", None), ("push", "no_consent", None),
                                                      ("sms", "no_consent", None), ("whatsapp", "no_consent", None)]}
    assert recorded[f"shop_order:{r2['id']}"] == {1: [("in_app", "delivered", None), ("push", "delivered", None),
                                                      ("sms", "no_consent", None), ("whatsapp", "no_consent", None)]}
    assert [(ch, who) for ch, who, _t in weespas.sent] == [("push", w["customer2"])]          # a FAKE provider
    assert_no_leak([t for _c, _w, t in weespas.sent], o2, r2)
    assert len(notifications(weespas)) == 2
    assert sealed == {"http": 0, "socket": 0, "etims": 0}
    _metrics("channels_consent", {"notifications": 2, "fake_push_handovers": len(weespas.sent),
                                  "sms_sent": 0, "whatsapp_sent": 0, "real_external_messages": 0})


# ----------------------------- 1: a failed transaction leaves nothing -----------------------------

@pytest.mark.parametrize("where", ["after-the-outbox-row", "at-the-receipt"])
def test_a_sale_whose_transaction_fails_leaves_no_record_receipt_or_event_and_nothing_is_delivered(
        client, w, db_session, weespas, dispatcher, sealed, monkeypatch, where):
    weespas_user(weespas, w["customer"])
    order = place(client, w)
    target, name = (receipt_outbox, "enqueue_shop_receipt") if where == "after-the-outbox-row" else (shop_receipts,
                                                                                                    "issue")
    real = getattr(target, name)

    def fail(*a, **k):
        if where == "after-the-outbox-row":
            real(*a, **k)                                      # the event row IS added to the transaction …
        raise RuntimeError(f"synthetic failure {where}")       # … and the transaction fails
    monkeypatch.setattr(target, name, fail)
    with _authority(db_session):
        pay(client, w["manager"], w["a"], order["id"], order["total_cents"], expect=500)
    db_session.rollback()
    for model in (FinancialRecord, ShopReceipt, ReceiptOutbox, ReceiptDeliveryAttempt):
        assert db_session.query(model).count() == 0, model.__tablename__
    db_session.rollback()
    assert dispatcher()["due"] == 0 and weespas.injector.log == [] and notifications(weespas) == []
    # the same sale, retried once the fault is gone: exactly one of everything
    monkeypatch.setattr(target, name, real)
    with _authority(db_session):
        receipt = pay(client, w["manager"], w["a"], order["id"], order["total_cents"]).json()["receipt"]
    db_session.rollback()
    assert db_session.query(ShopReceipt).count() == 1 and db_session.query(ReceiptOutbox).count() == 1
    db_session.rollback()
    assert dispatcher()["delivered"] == 1
    assert [n.id for n in notifications(weespas)] == [W.channels.notification_id(f"shop_order:{receipt['id']}")]
    _metrics(f"failed_transaction[{where}]", {"records_after_failure": 0, "receipts_after_failure": 0,
                                              "events_after_failure": 0, "deliveries_after_failure": 0,
                                              "receipts_after_retry": 1, "notifications_after_retry": 1})
