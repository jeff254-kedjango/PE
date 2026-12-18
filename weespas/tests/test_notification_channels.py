"""Commerce M10 / WP-C10 — the receipt channel adapters (services/receipt_channels.py), with FAKE providers.

In force (OD-33 "proceeds meanwhile"): in-app always; FCM push, SMS and WhatsApp Business DISABLED by configuration.
Proven here:
  * with the configuration as shipped, no provider is ever called and each external channel answers ``disabled``;
  * an enabled channel still needs the customer's RECORDED consent: push reads ``users.notify_push``; no receipt
    consent is recorded for SMS or WhatsApp, so they answer ``no_consent`` for everybody;
  * an enabled, consented channel with no provider wired answers ``failed`` / ``provider-not-configured`` (there is
    no FCM / SMS-receipt / WhatsApp client in the repository);
  * the precedence question is NOT answered by engineering: several enabled channels and no mode → none attempted;
    the register's two options both work under a test's configuration;
  * a provider failure is a failed attempt with a code, never an exception, and never blocks the inbox notification.

Synthetic users; fake providers only; nothing is sent anywhere.
"""
import pytest

from PE.weespas.models.notification import Notification
from PE.weespas.services import receipt_channels as channels
from tests.receipt_support import env, event, post, statuses, user  # noqa: F401


class FakeProvider:
    def __init__(self, ok=True, raises=False):
        self.ok, self.raises, self.sent = ok, raises, []

    def __call__(self, user_, preview, event_):
        if self.raises:
            raise RuntimeError("synthetic provider outage")
        self.sent.append((user_.id, preview.title, preview.body))
        return self.ok


class Consents:
    """A FAKE consent record for the tests of the mechanism (production: RecordedConsent)."""

    def __init__(self, *channels_):
        self.given = set(channels_)

    def allows(self, user_, channel):
        return channel in self.given


def _config(**kw):
    return channels.ReceiptChannelSettings(_env_file=None, **kw)


def _fakes():
    fakes = {c: FakeProvider() for c in channels.EXTERNAL}
    channels.PROVIDERS.update(fakes)
    return fakes


def _status(results):
    return {r.channel: (r.status, r.failure_code) for r in results}


def test_as_shipped_every_external_channel_is_disabled_and_no_provider_is_wired(env):
    db, client = env
    shipped = channels.ReceiptChannelSettings(_env_file=None)
    assert not any(shipped.enabled(c) for c in channels.EXTERNAL) and shipped.receipt_channel_mode == ""
    assert channels.PROVIDERS == {}                                        # nothing is registered in the code base
    assert not any(channels.channel_settings.enabled(c) for c in channels.EXTERNAL)
    fakes = _fakes()                                                       # even with providers present …
    buyer = user(db, notify_push=True)
    assert statuses(post(client, event(buyer.id))) == {"in_app": "delivered", "push": "disabled",
                                                       "sms": "disabled", "whatsapp": "disabled"}
    assert all(f.sent == [] for f in fakes.values())                       # … a disabled channel calls none


def test_an_enabled_channel_needs_recorded_consent(env):
    db, _client = env
    fakes = _fakes()
    everything = _config(receipt_channel_push_enabled=True, receipt_channel_sms_enabled=True,
                         receipt_channel_whatsapp_enabled=True, receipt_channel_mode="all")
    silent = user(db, "synthetic-no-consent")                             # notify_push defaults to false
    got = _status(channels.deliver(db, silent, event(silent.id), config=everything))
    assert got == {"in_app": ("delivered", None), "push": ("no_consent", None), "sms": ("no_consent", None),
                   "whatsapp": ("no_consent", None)}
    opted = user(db, "synthetic-push-consent", notify_push=True)
    got = _status(channels.deliver(db, opted, event(opted.id), config=everything))
    # push: the recorded preference. SMS / WhatsApp: no receipt consent is recorded anywhere — nobody has given it,
    # whatever other notification preference or phone number is on file
    assert opted.notify_inquiries_sms is True and opted.phone
    assert got == {"in_app": ("delivered", None), "push": ("delivered", None), "sms": ("no_consent", None),
                   "whatsapp": ("no_consent", None)}
    assert len(fakes["push"].sent) == 1 and fakes["sms"].sent == [] and fakes["whatsapp"].sent == []
    assert fakes["push"].sent[0][0] == opted.id


def test_an_enabled_consented_channel_without_a_provider_fails_with_a_code(env):
    db, _client = env
    buyer = user(db, notify_push=True)
    got = _status(channels.deliver(db, buyer, event(buyer.id), config=_config(receipt_channel_push_enabled=True)))
    assert got["in_app"] == ("delivered", None) and got["push"] == ("failed", "provider-not-configured")
    assert got["sms"] == ("disabled", None) and got["whatsapp"] == ("disabled", None)


def test_precedence_is_not_invented_and_both_options_of_od_33_work(env):
    db, _client = env
    consent = Consents(*channels.EXTERNAL)
    three = dict(receipt_channel_push_enabled=True, receipt_channel_sms_enabled=True,
                 receipt_channel_whatsapp_enabled=True)
    # several channels enabled and NO mode chosen: none is attempted (the decision is the Owner's)
    fakes = _fakes()
    a = user(db, "synthetic-a")
    got = _status(channels.deliver(db, a, event(a.id), config=_config(**three), consent=consent))
    assert got == {"in_app": ("delivered", None), "push": ("not_attempted", None), "sms": ("not_attempted", None),
                   "whatsapp": ("not_attempted", None)}
    assert all(f.sent == [] for f in fakes.values())
    # option (b): every enabled, consented channel
    b = user(db, "synthetic-b")
    got = _status(channels.deliver(db, b, event(b.id), config=_config(receipt_channel_mode="all", **three),
                                   consent=consent))
    assert {c: s for c, (s, _f) in got.items()} == {c: "delivered" for c in channels.CHANNELS}
    assert all(len(f.sent) == 1 for f in fakes.values())
    # option (a): the configured order, stopping at the first that delivers — push refuses, SMS takes it
    fakes = _fakes()
    fakes["push"].ok = False
    c = user(db, "synthetic-c")
    got = _status(channels.deliver(db, c, event(c.id), consent=consent, config=_config(
        receipt_channel_mode="first_success", receipt_channel_order="push,sms,whatsapp", **three)))
    assert got == {"in_app": ("delivered", None), "push": ("failed", "provider-refused"), "sms": ("delivered", None),
                   "whatsapp": ("not_attempted", None)}
    assert len(fakes["sms"].sent) == 1 and fakes["whatsapp"].sent == []
    # a single enabled channel needs no precedence
    d = user(db, "synthetic-d")
    got = _status(channels.deliver(db, d, event(d.id), consent=consent, config=_config(receipt_channel_sms_enabled=True)))
    assert got["sms"] == ("delivered", None) and got["push"] == ("disabled", None)


def test_a_provider_outage_is_a_failed_attempt_and_never_blocks_the_inbox(env):
    db, _client = env
    channels.PROVIDERS["push"] = FakeProvider(raises=True)
    buyer = user(db, notify_push=True)
    got = _status(channels.deliver(db, buyer, event(buyer.id), config=_config(receipt_channel_push_enabled=True)))
    assert got["in_app"] == ("delivered", None) and got["push"] == ("failed", "provider-error")
    assert db.query(Notification).filter_by(user_id=buyer.id).count() == 1


def test_a_duplicate_delivery_never_sends_an_external_message_twice(env):
    db, _client = env
    fakes = _fakes()
    buyer = user(db, notify_push=True)
    body, config = event(buyer.id), _config(receipt_channel_push_enabled=True)
    first = _status(channels.deliver(db, buyer, body, config=config))
    again = [_status(channels.deliver(db, buyer, body, config=config)) for _ in range(20)]
    assert first["push"] == ("delivered", None) and len(fakes["push"].sent) == 1
    assert all(a == {"in_app": ("duplicate", None), "push": ("not_attempted", None), "sms": ("not_attempted", None),
                     "whatsapp": ("not_attempted", None)} for a in again)
    assert db.query(Notification).count() == 1


@pytest.mark.parametrize("channel", channels.EXTERNAL)
def test_every_external_adapter_implements_the_one_interface(channel):
    adapter = channels.ADAPTERS[channel]
    assert adapter.channel == channel and callable(adapter.send)
    assert set(channels.ADAPTERS) == set(channels.CHANNELS) == set(channels.TEMPLATES)


# ----------------------------- recorded consent: grant, denial, unavailability, withdrawal (2026-12-17) -------------

def _all_enabled(mode):
    return _config(receipt_channel_push_enabled=True, receipt_channel_sms_enabled=True,
                   receipt_channel_whatsapp_enabled=True, receipt_channel_mode=mode,
                   receipt_channel_order="push,sms,whatsapp")


@pytest.mark.parametrize("mode", [channels.MODE_FIRST_SUCCESS, channels.MODE_ALL])
def test_recorded_consent_governs_each_delivery_grant_unavailable_channel_and_withdrawal(env, mode):
    """The REAL consent source (RecordedConsent — the customer's recorded ``users.notify_push``), every external
    channel enabled, a FAKE provider behind each, under both precedence options. A channel is used only while its
    consent is recorded; an unavailable or refusing consented channel is NOT replaced by a channel the customer did
    not consent to; withdrawing the preference stops the next use."""
    db, _client = env
    fakes = _fakes()
    config = _all_enabled(mode)
    no_ext = {"sms": ("no_consent", None), "whatsapp": ("no_consent", None)}
    buyer = user(db, "synthetic-consent-journey")                          # nothing recorded: notify_push False
    assert buyer.notify_push is False and buyer.phone and buyer.notify_inquiries_sms is True

    def deliver():
        return _status(channels.deliver(db, db.get(type(buyer), buyer.id), event(buyer.id), config=config))

    def sent():
        return {c: len(f.sent) for c, f in fakes.items()}

    # 1. no consent: the inbox only — although a phone number and the inquiry-SMS preference are on file
    assert deliver() == {"in_app": ("delivered", None), "push": ("no_consent", None), **no_ext}
    assert sent() == {"push": 0, "sms": 0, "whatsapp": 0}
    # 2. the customer records the push preference: push, once; SMS / WhatsApp still not
    buyer.notify_push = True
    db.commit()
    assert deliver() == {"in_app": ("delivered", None), "push": ("delivered", None), **no_ext}
    assert sent() == {"push": 1, "sms": 0, "whatsapp": 0} and fakes["push"].sent[0][0] == buyer.id
    # 3. the consented channel REFUSES, then is DOWN: a failed attempt — and no fallback to SMS / WhatsApp
    fakes["push"].ok = False
    assert deliver() == {"in_app": ("delivered", None), "push": ("failed", "provider-refused"), **no_ext}
    fakes["push"].raises = True
    assert deliver() == {"in_app": ("delivered", None), "push": ("failed", "provider-error"), **no_ext}
    del channels.PROVIDERS["push"]                                         # no provider at all
    assert deliver() == {"in_app": ("delivered", None), "push": ("failed", "provider-not-configured"), **no_ext}
    assert sent()["sms"] == 0 and sent()["whatsapp"] == 0
    # 4. withdrawal: the next receipt is not pushed
    channels.PROVIDERS["push"] = fakes["push"] = FakeProvider()
    buyer.notify_push = False
    db.commit()
    assert deliver() == {"in_app": ("delivered", None), "push": ("no_consent", None), **no_ext}
    assert sent() == {"push": 0, "sms": 0, "whatsapp": 0}
    # every delivery filed its own inbox notice (six events), whatever the external channels did
    assert db.query(Notification).filter_by(user_id=buyer.id).count() == 6


def test_no_other_preference_or_contact_detail_is_receipt_consent_for_sms_or_whatsapp(env):
    """SMS / WhatsApp receipt consent is recorded nowhere: every other notification preference switched on, a phone
    number and an e-mail on file, do not amount to it — and one customer's consent is never another's."""
    db, _client = env
    fakes = _fakes()
    everything = user(db, "synthetic-all-preferences", notify_push=True, notify_inquiries_sms=True,
                      notify_inquiries_email=True, notify_digest_email=True)
    other = user(db, "synthetic-other-customer")
    consent = channels.RecordedConsent()
    assert [consent.allows(everything, c) for c in channels.EXTERNAL] == [True, False, False]
    assert [consent.allows(other, c) for c in channels.EXTERNAL] == [False, False, False]
    got = _status(channels.deliver(db, other, event(other.id), config=_all_enabled(channels.MODE_ALL)))
    assert got == {"in_app": ("delivered", None), "push": ("no_consent", None), "sms": ("no_consent", None),
                   "whatsapp": ("no_consent", None)}
    assert all(f.sent == [] for f in fakes.values())
    # a disabled channel is not used even WITH consent, and nothing replaces it
    only_sms = _config(receipt_channel_sms_enabled=True, receipt_channel_whatsapp_enabled=True,
                       receipt_channel_mode=channels.MODE_FIRST_SUCCESS)
    got = _status(channels.deliver(db, everything, event(everything.id), config=only_sms))
    assert got == {"in_app": ("delivered", None), "push": ("disabled", None), "sms": ("no_consent", None),
                   "whatsapp": ("no_consent", None)}
    assert all(f.sent == [] for f in fakes.values())
