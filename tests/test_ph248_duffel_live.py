"""
tests/test_ph248_duffel_live.py – Phase 248 (Issue #387)

Live-Bestätigung von Alarm-Kandidaten: Bewertung, Token-Prüfung,
Monatskappe im Store und das Gedächtnis gegen doppelt bezahlte Suchen.
"""

import asyncio
import json
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import SecretStr

from agent.config import get_settings
from bot.flug import duffel, live, store
from bot.flug.duffel import DuffelFehler, LiveAngebot, LiveSuche
from bot.flug.modelle import LiveErgebnis, LivePruefung, LiveStatus
from tests.flug_testdaten import angebot, watch

JETZT = datetime(2026, 11, 20, 18, 0, tzinfo=timezone.utc)
TOKEN = "duffel_live_abcdefghijkl"


@pytest.fixture(autouse=True)
def isoliert(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "_STORE_FILE", tmp_path / "flug_watches.json")
    monkeypatch.setattr(live, "get_settings", lambda: _settings(TOKEN))
    # Jeder Test muss suche_live selbst mocken – sonst fällt er laut auf.
    monkeypatch.setattr(live, "suche_live", AsyncMock(side_effect=AssertionError("suche_live nicht gemockt")))
    yield


def _settings(token: str) -> SimpleNamespace:
    return SimpleNamespace(duffel_token=SecretStr(token))


def _live(preis: int, owner: str = "FR", airlines: frozenset[str] | None = None) -> LiveAngebot:
    return LiveAngebot(preis=preis, owner=owner, airlines=airlines or frozenset({owner}))


def _suche(*angebote: LiveAngebot, verworfen: int = 0) -> LiveSuche:
    return LiveSuche(angebote=angebote, verworfen=verworfen)


# ── Testschutz ────────────────────────────────────────────────────────────────


def test_tests_haben_keinen_duffel_zugang():
    """conftest: leerer Token und eine API-Basis, die nirgendwo hinführt."""
    assert get_settings().duffel_token.get_secret_value() == ""
    assert duffel._BASIS.startswith("https://duffel.invalid/")


# ── bewerte_live ──────────────────────────────────────────────────────────────


def test_bestaetigt_wenn_guenstigstes_unter_grenze():
    erg = live.bewerte_live(watch(max_preis=150), angebot(preis=89), _suche(_live(170), _live(120, owner="LH")))
    assert erg == LiveErgebnis(status=LiveStatus.BESTAETIGT, preis=120, airline="LH")


def test_grenze_selbst_ist_bestaetigt():
    erg = live.bewerte_live(watch(max_preis=150), angebot(preis=89), _suche(_live(150)))
    assert erg.status is LiveStatus.BESTAETIGT


def test_widerlegt_wenn_teurer_und_duffel_verkauft_die_airline():
    erg = live.bewerte_live(watch(max_preis=150), angebot(preis=89, airline="FR"), _suche(_live(210, "LH"), _live(190)))
    assert erg == LiveErgebnis(status=LiveStatus.WIDERLEGT, preis=190)


@pytest.mark.parametrize(
    ("cache", "suche"),
    [
        (angebot(airline="FR"), _suche(_live(190, "LH"))),  # Airline nicht bei Duffel
        (angebot(airline="EN"), _suche(_live(190, "LH", frozenset({"LH", "EN"})))),  # nur Codeshare (Review M-1a)
        (angebot(airline="FR"), _suche(_live(190, "FR"), verworfen=1)),  # Bild unvollständig (Review M-1b)
        (angebot(airline=""), _suche(_live(190, "FR"))),  # Cache ohne Airline
        (angebot(airline="FR", umstiege=3), _suche(_live(190, "FR"))),  # Duffel sucht max. 2 Umstiege
        (angebot(airline="FR"), _suche()),  # gar nichts gefunden
    ],
)
def test_nicht_vergleichbar_bleibt_ungeprueft(cache, suche):
    erg = live.bewerte_live(watch(max_preis=150), cache, suche)
    assert erg == LiveErgebnis(status=LiveStatus.UNGEPRUEFT, grund="nicht_vergleichbar")


# ── pruefe_live ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("token", ["", "   ", "duffel_test_abcdefghijkl", "sk-proj-abcdefghijkl", "duffel_live_kurz"])
async def test_ohne_gueltigen_live_token_keine_abfrage(monkeypatch, token):
    monkeypatch.setattr(live, "get_settings", lambda: _settings(token))

    erg = await live.pruefe_live(watch(), angebot(), jetzt=JETZT)

    assert erg == live.AUS
    live.suche_live.assert_not_awaited()
    assert "live_suchen" not in store.lade_status()


async def test_live_abfrage_mit_daten_des_angebots(monkeypatch):
    suche = AsyncMock(return_value=_suche(_live(80)))
    monkeypatch.setattr(live, "suche_live", suche)

    erg = await live.pruefe_live(watch(), angebot(umstiege=0, umstiege_rueck=2), jetzt=JETZT)

    assert erg.status is LiveStatus.BESTAETIGT
    kwargs = suche.await_args.kwargs
    assert (kwargs["origin"], kwargs["ziel"]) == ("BER", "ROM")
    assert (kwargs["hin"], kwargs["zurueck"]) == (date(2027, 3, 5), date(2027, 3, 10))
    assert kwargs["max_umstiege"] == 2
    assert kwargs["token"] == TOKEN


async def test_nur_hin_ohne_rueckflug(monkeypatch):
    suche = AsyncMock(return_value=_suche())
    monkeypatch.setattr(live, "suche_live", suche)
    await live.pruefe_live(watch(hin_und_zurueck=False), angebot(rueckflug=None, umstiege=0), jetzt=JETZT)
    assert suche.await_args.kwargs["zurueck"] is None
    assert suche.await_args.kwargs["max_umstiege"] == 1


async def test_monatskappe_stoppt_abfragen(monkeypatch):
    monkeypatch.setattr(live, "MAX_SUCHEN_PRO_MONAT", 2)
    suche = AsyncMock(return_value=_suche(_live(80)))
    monkeypatch.setattr(live, "suche_live", suche)

    ergebnisse = [await live.pruefe_live(watch(), angebot(), jetzt=JETZT) for _ in range(3)]

    assert suche.await_count == 2
    assert ergebnisse[-1] == LiveErgebnis(status=LiveStatus.UNGEPRUEFT, grund="limit")


async def test_neuer_monat_hat_neues_kontingent(monkeypatch):
    monkeypatch.setattr(live, "MAX_SUCHEN_PRO_MONAT", 1)
    suche = AsyncMock(return_value=_suche(_live(80)))
    monkeypatch.setattr(live, "suche_live", suche)

    await live.pruefe_live(watch(), angebot(), jetzt=JETZT)
    await live.pruefe_live(watch(), angebot(), jetzt=datetime(2026, 12, 1, 0, 5, tzinfo=timezone.utc))

    assert suche.await_count == 2


async def test_fehlschlag_zaehlt_trotzdem_als_suche(monkeypatch):
    """Ob Duffel die Suche schon gezählt hat, ist unklar – konservativ mitzählen."""
    monkeypatch.setattr(live, "suche_live", AsyncMock(side_effect=DuffelFehler("HTTP 500")))
    erg = await live.pruefe_live(watch(), angebot(), jetzt=JETZT)
    assert erg == LiveErgebnis(status=LiveStatus.UNGEPRUEFT, grund="fehler")
    assert store.lade_status()["live_suchen"] == 1


async def test_haengender_server_wird_nach_gesamtfrist_abgebrochen(monkeypatch):
    """Security-Review L3: httpx' Timeout gilt pro Lesevorgang, nicht für den ganzen Abruf."""
    monkeypatch.setattr(live, "_GESAMTFRIST", 0.05)

    async def haengt(*args, **kwargs):
        await asyncio.sleep(10)

    monkeypatch.setattr(live, "suche_live", haengt)
    erg = await live.pruefe_live(watch(), angebot(), jetzt=JETZT)
    assert erg.grund == "fehler"


async def test_kontingent_nicht_reservierbar_heisst_keine_abfrage(monkeypatch):
    """Fail-closed: ohne gespeicherte Reservierung kein kostenpflichtiger Request."""
    monkeypatch.setattr(store, "reserviere_live_suche", AsyncMock(side_effect=store.StoreFehler("kaputt")))

    erg = await live.pruefe_live(watch(), angebot(), jetzt=JETZT)

    assert erg.grund == "fehler"
    live.suche_live.assert_not_awaited()


# ── pruefe_kandidat: Gedächtnis ───────────────────────────────────────────────


async def test_derselbe_kandidat_wird_nicht_erneut_bezahlt(monkeypatch):
    suche = AsyncMock(return_value=_suche(_live(190)))
    monkeypatch.setattr(live, "suche_live", suche)

    w, erg1 = await live.pruefe_kandidat(watch(), angebot(preis=89), jetzt=JETZT)
    w, erg2 = await live.pruefe_kandidat(w, angebot(preis=89), jetzt=JETZT + timedelta(hours=23))

    assert suche.await_count == 1
    assert erg1 == erg2 == LiveErgebnis(status=LiveStatus.WIDERLEGT, preis=190)
    assert w.live_pruefung is not None and w.live_pruefung.preis == 89


@pytest.mark.parametrize(
    ("zweiter", "spaeter"),
    [
        (angebot(preis=120), timedelta(hours=1)),  # anderer Preis
        (angebot(preis=89, abflug="2027-03-06T06:10:00+01:00"), timedelta(hours=1)),  # anderer Termin
        (angebot(preis=89), timedelta(hours=25)),  # Ergebnis zu alt
    ],
)
async def test_neuer_kandidat_oder_altes_ergebnis_fragt_neu(monkeypatch, zweiter, spaeter):
    suche = AsyncMock(return_value=_suche(_live(190)))
    monkeypatch.setattr(live, "suche_live", suche)

    w, _ = await live.pruefe_kandidat(watch(), angebot(preis=89), jetzt=JETZT)
    await live.pruefe_kandidat(w, zweiter, jetzt=JETZT + spaeter)

    assert suche.await_count == 2


async def test_limit_wird_nicht_gemerkt(monkeypatch):
    monkeypatch.setattr(live, "MAX_SUCHEN_PRO_MONAT", 0)
    w, erg = await live.pruefe_kandidat(watch(), angebot(), jetzt=JETZT)
    assert erg.grund == "limit"
    assert w.live_pruefung is None


async def test_fehler_wird_gemerkt(monkeypatch):
    """Ein gescheiterter Abruf hat womöglich schon gekostet – nicht im nächsten Lauf wiederholen."""
    monkeypatch.setattr(live, "suche_live", AsyncMock(side_effect=DuffelFehler("HTTP 500")))
    w, _ = await live.pruefe_kandidat(watch(), angebot(), jetzt=JETZT)
    assert w.live_pruefung is not None and w.live_pruefung.ergebnis.grund == "fehler"


async def test_gedaechtnis_ueberlebt_den_store():
    a = angebot()
    gemerkt = LivePruefung(
        preis=a.preis,
        abflug=a.abflug,
        rueckflug=a.rueckflug,
        ergebnis=LiveErgebnis(status=LiveStatus.WIDERLEGT, preis=190),
        geprueft=JETZT,
    )
    await store.fuege_hinzu(watch(live_pruefung=gemerkt))
    assert store.lade_watches()[0].live_pruefung == gemerkt


def test_eintrag_aus_phase_247_bleibt_gueltig():
    roh = watch().model_dump(mode="json")
    del roh["live_pruefung"]
    store._STORE_FILE.write_text(json.dumps({"watches": [roh]}))
    assert store.lade_watches()[0].live_pruefung is None


# ── Store: Kontingent ─────────────────────────────────────────────────────────


async def test_kontingent_ueberlebt_andere_schreibzugriffe():
    assert await store.reserviere_live_suche("2026-11", 5) is True
    await store.speichere_status(fehlschlaege=2, gemeldet=False, letzter_lauf="x")
    await store.fuege_hinzu(watch())
    await store.ersetze((watch(letzter_preis=99),))
    status = store.lade_status()
    assert (status["live_monat"], status["live_suchen"]) == ("2026-11", 1)
    assert status["fehlschlaege"] == 2


def _status(**felder) -> None:
    store._STORE_FILE.write_text(json.dumps({"watches": [], **felder}))


@pytest.mark.parametrize("kaputt", ["7", -1, 2.5, True, None, [1]])
async def test_kaputter_zaehler_sperrt_statt_zurueckzusetzen(kaputt):
    _status(live_monat="2026-11", live_suchen=kaputt)
    assert await store.reserviere_live_suche("2026-11", 100) is False


async def test_fehlender_zaehler_im_laufenden_monat_sperrt():
    _status(live_monat="2026-11")
    assert await store.reserviere_live_suche("2026-11", 100) is False


@pytest.mark.parametrize("monat", [None, 202611, "2026-13", "kaputt", "2027-01"])
async def test_kaputter_oder_kuenftiger_monat_sperrt(monat):
    """Review L1: kein frisches Kontingent durch einen unlesbaren oder verstellten Monat."""
    _status(live_monat=monat, live_suchen=100)
    assert await store.reserviere_live_suche("2026-11", 100) is False


async def test_kaputter_zaehler_aus_altem_monat_wird_neu_begonnen():
    _status(live_monat="2026-10", live_suchen="x")
    assert await store.reserviere_live_suche("2026-11", 100) is True
    assert store.lade_status()["live_suchen"] == 1


async def test_kaputte_datei_wirft_beim_reservieren():
    store._STORE_FILE.write_text("{kaputt")
    with pytest.raises(store.StoreFehler):
        await store.reserviere_live_suche("2026-11", 100)
