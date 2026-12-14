"""
tests/test_ph248_duffel_alarm.py – Phase 248 (Issue #387)

Live-Bestätigung im Alarmweg: Texte, Watcher-Lauf und Sofortprüfung im
Dialog – mit echtem pruefe_kandidat, nur suche_live ist gemockt.
"""

import asyncio
from datetime import date, datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import SecretStr
from telegram.ext import ConversationHandler

from bot.flug import dialog, live, store, watcher
from bot.flug.drossel import Drossel
from bot.flug.duffel import LiveAngebot, LiveSuche
from bot.flug.modelle import LiveErgebnis, LivePruefung, LiveStatus
from bot.flug.texte import CACHE_HINWEIS, LIVE_HINWEIS, alert_text, watch_text, widerlegt_text
from tests.flug_testdaten import BERLIN, ROM, angebot, watch

HEUTE = date(2026, 11, 20)
JETZT = datetime(2026, 11, 20, 18, 0, tzinfo=timezone.utc)
ERLAUBT = frozenset({111})
ALT_GENUG = datetime(2026, 11, 1, tzinfo=timezone.utc)  # außerhalb der Schonfrist


@pytest.fixture(autouse=True)
def isoliert(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "_STORE_FILE", tmp_path / "flug_watches.json")
    monkeypatch.setattr(watcher, "_PAUSE_SEKUNDEN", 0)
    monkeypatch.setattr(
        live, "get_settings", lambda: SimpleNamespace(duffel_token=SecretStr("duffel_live_abcdefghijkl"))
    )
    monkeypatch.setattr(live, "suche_live", AsyncMock(side_effect=AssertionError("suche_live nicht gemockt")))
    yield


def _duffel(monkeypatch, *preise: int, owner: str = "FR") -> AsyncMock:
    suche = AsyncMock(
        return_value=LiveSuche(
            angebote=tuple(LiveAngebot(preis=p, owner=owner, airlines=frozenset({owner})) for p in preise)
        )
    )
    monkeypatch.setattr(live, "suche_live", suche)
    return suche


def _bestaetigt(preis: int = 80) -> LiveErgebnis:
    return LiveErgebnis(status=LiveStatus.BESTAETIGT, preis=preis, airline="FR")


def _widerlegt(preis: int = 190) -> LiveErgebnis:
    return LiveErgebnis(status=LiveStatus.WIDERLEGT, preis=preis)


# ── Texte ─────────────────────────────────────────────────────────────────────


def test_alert_ohne_duffel_ist_unveraendert():
    w, a = watch(), angebot()
    assert alert_text(w, a, live.AUS) == alert_text(w, a)
    assert alert_text(w, a).endswith(CACHE_HINWEIS)


def test_alert_bestaetigt_zeigt_live_preis():
    text = alert_text(watch(), angebot(preis=89), _bestaetigt(80))
    assert "✅ Live geprüft: ab 80 € am selben Termin (FR)" in text
    assert text.endswith(LIVE_HINWEIS)
    assert CACHE_HINWEIS not in text


def test_alert_live_teurer_als_cache_behaelt_cache_hinweis():
    """Review M-2: 120 € live unter der Grenze bestätigt – die 89 € aus dem Cache aber nicht."""
    text = alert_text(watch(max_preis=150), angebot(preis=89), _bestaetigt(120))
    assert "Live geprüft: ab 120 €" in text
    assert CACHE_HINWEIS in text
    assert LIVE_HINWEIS not in text


@pytest.mark.parametrize(
    ("grund", "hinweis"),
    [("limit", "Monat"), ("fehler", "gerade nicht"), ("nicht_vergleichbar", "kein vergleichbares")],
)
def test_alert_ungeprueft_nennt_grund(grund, hinweis):
    text = alert_text(watch(), angebot(), LiveErgebnis(status=LiveStatus.UNGEPRUEFT, grund=grund))
    assert CACHE_HINWEIS in text
    assert hinweis in text


def test_widerlegt_text():
    text = widerlegt_text(watch(max_preis=150), angebot(preis=89), _widerlegt(190))
    assert "89 €" in text and "190 €" in text and "150 €" in text


def test_liste_zeigt_widerlegten_cache_preis():
    a = angebot(preis=89)
    gemerkt = LivePruefung(preis=89, abflug=a.abflug, rueckflug=a.rueckflug, ergebnis=_widerlegt(190), geprueft=JETZT)
    assert "zuletzt 89 € im Cache – live ab 190 €" in watch_text(watch(letzter_preis=89, live_pruefung=gemerkt))


# ── Watcher ───────────────────────────────────────────────────────────────────


def _bot() -> MagicMock:
    bot = MagicMock()
    bot.send_message = AsyncMock()
    return bot


async def _lauf(bot: MagicMock) -> None:
    await watcher.pruefe_alle(bot, "t", HEUTE, erlaubt=ERLAUBT, jetzt=JETZT)


async def test_watcher_widerlegt_sendet_nichts_und_zahlt_nur_einmal(monkeypatch):
    monkeypatch.setattr(watcher, "lade_angebote", AsyncMock(return_value=(angebot(preis=89),)))
    suche = _duffel(monkeypatch, 190)
    await store.fuege_hinzu(watch(angelegt=ALT_GENUG))
    bot = _bot()

    await _lauf(bot)
    await _lauf(bot)

    bot.send_message.assert_not_awaited()
    assert suche.await_count == 1
    (w,) = store.lade_watches()
    assert w.gemeldeter_preis is None  # Review HIGH-1: blockiert keine späteren echten Preise
    assert w.live_pruefung is not None and w.live_pruefung.ergebnis.status is LiveStatus.WIDERLEGT


async def test_nach_widerlegung_alarmiert_ein_echter_preis_unter_der_grenze(monkeypatch):
    """Review HIGH-1: Cache 89 € widerlegt, später echte 120 € bei Grenze 150 €."""
    lade = AsyncMock(return_value=(angebot(preis=89),))
    monkeypatch.setattr(watcher, "lade_angebote", lade)
    _duffel(monkeypatch, 190)
    await store.fuege_hinzu(watch(angelegt=ALT_GENUG, max_preis=150))
    bot = _bot()
    await _lauf(bot)

    lade.return_value = (angebot(preis=120),)
    _duffel(monkeypatch, 120)
    await _lauf(bot)

    assert bot.send_message.await_count == 1
    assert "120 €" in bot.send_message.await_args.kwargs["text"]
    assert store.lade_watches()[0].gemeldeter_preis == 120


async def test_gescheiterter_versand_kostet_keine_neue_suche(monkeypatch):
    """Review HIGH-2: Nutzer hat den Bot blockiert – jeder Lauf versucht erneut, Duffel nur einmal."""
    monkeypatch.setattr(watcher, "lade_angebote", AsyncMock(return_value=(angebot(preis=89),)))
    suche = _duffel(monkeypatch, 80)
    await store.fuege_hinzu(watch(angelegt=ALT_GENUG))
    bot = _bot()
    bot.send_message = AsyncMock(side_effect=RuntimeError("Forbidden"))

    for _ in range(3):
        await _lauf(bot)

    assert bot.send_message.await_count == 3
    assert suche.await_count == 1
    assert store.lade_watches()[0].gemeldeter_preis is None


async def test_watcher_bestaetigt_sendet_mit_live_preis(monkeypatch):
    monkeypatch.setattr(watcher, "lade_angebote", AsyncMock(return_value=(angebot(preis=89),)))
    _duffel(monkeypatch, 80)
    await store.fuege_hinzu(watch(angelegt=ALT_GENUG))
    bot = _bot()

    await _lauf(bot)

    assert "Live geprüft: ab 80 €" in bot.send_message.await_args.kwargs["text"]


async def test_watcher_ohne_alarm_fragt_duffel_nicht(monkeypatch):
    monkeypatch.setattr(watcher, "lade_angebote", AsyncMock(return_value=(angebot(preis=400),)))
    await store.fuege_hinzu(watch(angelegt=ALT_GENUG))

    await _lauf(_bot())

    live.suche_live.assert_not_awaited()


async def test_abbruch_mitten_im_lauf_behaelt_gesendete_alarme(monkeypatch):
    """Review MEDIUM-3: Neustart während der zweiten Live-Prüfung – der erste Alarm bleibt gemerkt."""
    monkeypatch.setattr(watcher, "lade_angebote", AsyncMock(return_value=(angebot(preis=89),)))
    suche = AsyncMock(
        side_effect=[
            LiveSuche(angebote=(LiveAngebot(preis=80, owner="FR", airlines=frozenset({"FR"})),)),
            asyncio.CancelledError(),
        ]
    )
    monkeypatch.setattr(live, "suche_live", suche)
    await store.fuege_hinzu(watch(id="0000000a", angelegt=ALT_GENUG))
    await store.fuege_hinzu(watch(id="0000000b", angelegt=ALT_GENUG))

    with pytest.raises(asyncio.CancelledError):
        await _lauf(_bot())

    gemeldet = {w.id: w.gemeldeter_preis for w in store.lade_watches()}
    assert gemeldet == {"0000000a": 89, "0000000b": None}


# ── Sofortprüfung im Dialog ───────────────────────────────────────────────────


def _update() -> MagicMock:
    update = MagicMock()
    update.effective_user.id = 111
    update.effective_chat.id = 111
    update.effective_message.text = "150"
    update.effective_message.reply_text = AsyncMock()
    update.effective_message.reply_chat_action = AsyncMock()
    update.callback_query = None
    return update


def _entwurf() -> dict:
    return {
        "ziel": ROM,
        "origin": BERLIN,
        "von": date(2027, 3, 1),
        "bis": date(2027, 3, 31),
        "hin_und_zurueck": True,
        "naechte": (None, None),
    }


@pytest.fixture
def sofort(monkeypatch):
    monkeypatch.setattr(dialog, "get_settings", lambda: SimpleNamespace(travelpayouts_token=SecretStr("tp")))
    monkeypatch.setattr(dialog, "_SOFORTPRUEFUNG", Drossel(max_anzahl=5, fenster_sekunden=3600))

    async def erste_pruefung(w, token):
        return w.model_copy(update={"letzter_preis": 89, "gemeldeter_preis": 89}), angebot(preis=89), True

    monkeypatch.setattr(dialog, "erste_pruefung", erste_pruefung)


async def _sofort(update: MagicMock) -> list[str]:
    assert await dialog.on_preis(update, SimpleNamespace(user_data={"flug": _entwurf()})) == ConversationHandler.END
    return [c.args[0] for c in update.effective_message.reply_text.await_args_list]


async def test_sofortpruefung_widerlegt_erklaert_statt_alarm(monkeypatch, sofort):
    _duffel(monkeypatch, 190)
    update = _update()

    texte = await _sofort(update)

    assert not any("Preisalarm" in t for t in texte)
    assert any("190 €" in t for t in texte)
    update.effective_message.reply_chat_action.assert_awaited()
    (w,) = store.lade_watches()
    assert w.gemeldeter_preis is None
    assert w.live_pruefung is not None  # der Watcher zahlt für denselben Kandidaten nicht nochmal


async def test_sofortpruefung_bestaetigt_alarm_mit_live_preis(monkeypatch, sofort):
    _duffel(monkeypatch, 80)
    texte = await _sofort(_update())
    assert any("Preisalarm" in t and "Live geprüft: ab 80 €" in t for t in texte)
    assert store.lade_watches()[0].gemeldeter_preis == 89
