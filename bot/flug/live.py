"""
bot/flug/live.py – Phase 248 (Issue #387)

Live-Bestätigung eines Alarm-Kandidaten bei Duffel, bevor der Alarm rausgeht.
Travelpayouts entdeckt (Cache, gratis), Duffel bestätigt nur Kandidaten.

Regeln:
- BESTAETIGT: Duffel hat am selben Termin ein Angebot ≤ Grenze.
- WIDERLEGT: alles > Grenze **und** Duffel verkauft die Cache-Airline selbst
  (owner) **und** kein Angebot wurde verworfen – sonst könnte schlicht eine
  Billig-Airline fehlen oder ein Codeshare täuschen.
- UNGEPRUEFT: keine Aussage möglich – der Alarm geht wie bisher raus.

Jede Suche merkt sich das letzte Ergebnis (`Watch.live_pruefung`): Derselbe
Kandidat wird erst nach `_GUELTIG` erneut abgefragt – sonst kostete jeder Lauf
mit demselben veralteten Cache-Preis oder nach einem gescheiterten Versand
eine weitere Suche.

Kosten: Ohne Buchungen ist jede Duffel-Suche kostenpflichtig (0,005 $). Die
Kappe ist bewusst eine Konstante statt eines Settings (kein Tippfehler darf
sie aufheben) und wird vor dem Request im Store reserviert – fail-closed.
Test-Token werden ignoriert: Duffel Airways (ZZ) würde Fake-Preise
"bestätigen".
"""

import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone

import httpx

from agent.config import get_settings
from bot.flug import store
from bot.flug.duffel import LiveSuche, suche_live
from bot.flug.modelle import Angebot, LiveErgebnis, LivePruefung, LiveStatus, Watch

logger = logging.getLogger(__name__)

MAX_SUCHEN_PRO_MONAT = 100  # ≤ 0,50 $ im Monat
_MAX_UMSTIEGE = 2  # mehr erlaubt Duffels max_connections nicht
_TIMEOUT = 30.0
_TEST_PRAEFIX = "duffel_test_"
# Positivliste statt nur "kein Test-Token": ein versehentlich eingetragenes
# anderes Geheimnis ginge sonst als Bearer an Duffel (Security-Review L2).
_LIVE_TOKEN = re.compile(r"duffel_live_[A-Za-z0-9_\-=.]{10,300}")
# Gesamtfrist: httpx' Timeout gilt pro Lesevorgang, ein tröpfelnder Server
# hielte den Flug-Bot sonst beliebig lange fest.
_GESAMTFRIST = 45.0
_GUELTIG = timedelta(hours=24)
# Ohne Kosten oder ohne Aussage – nicht merken, beim nächsten Mal neu versuchen.
_NICHT_MERKEN = frozenset({"aus", "limit"})

AUS = LiveErgebnis(status=LiveStatus.UNGEPRUEFT, grund="aus")
_LIMIT = LiveErgebnis(status=LiveStatus.UNGEPRUEFT, grund="limit")
_FEHLER = LiveErgebnis(status=LiveStatus.UNGEPRUEFT, grund="fehler")
_NICHT_VERGLEICHBAR = LiveErgebnis(status=LiveStatus.UNGEPRUEFT, grund="nicht_vergleichbar")


def _token() -> str | None:
    token = get_settings().duffel_token.get_secret_value().strip()
    if not token:
        return None
    if token.startswith(_TEST_PRAEFIX):
        logger.warning("DUFFEL_TOKEN ist ein Test-Token – Live-Prüfung aus (nur Fake-Flüge).")
        return None
    if not _LIVE_TOKEN.fullmatch(token):
        logger.error("DUFFEL_TOKEN hat nicht das Format eines Duffel-Live-Tokens – Live-Prüfung aus.")
        return None
    return token


def bewerte_live(watch: Watch, cache: Angebot, suche: LiveSuche) -> LiveErgebnis:
    """Vergleicht den Cache-Kandidaten mit den Live-Angeboten desselben Termins."""
    live = suche.angebote
    if not live:
        return _NICHT_VERGLEICHBAR
    bestes = min(live, key=lambda a: a.preis)
    if bestes.preis <= watch.max_preis:
        return LiveErgebnis(status=LiveStatus.BESTAETIGT, preis=bestes.preis, airline=bestes.owner)
    vergleichbar = (
        bool(cache.airline)
        and suche.verworfen == 0
        and max(cache.umstiege, cache.umstiege_rueck) <= _MAX_UMSTIEGE
        and any(a.owner == cache.airline for a in live)
    )
    if vergleichbar:
        return LiveErgebnis(status=LiveStatus.WIDERLEGT, preis=bestes.preis)
    return _NICHT_VERGLEICHBAR


async def pruefe_live(watch: Watch, cache: Angebot, *, jetzt: datetime | None = None) -> LiveErgebnis:
    """Prüft einen Alarm-Kandidaten live. Wirft nie (außer Cancellation)."""
    token = _token()
    if token is None:
        return AUS
    monat = (jetzt or datetime.now(timezone.utc)).strftime("%Y-%m")
    try:
        if not await store.reserviere_live_suche(monat, MAX_SUCHEN_PRO_MONAT):
            logger.info("Duffel: Monatskontingent erschöpft – Alarm ohne Live-Prüfung")
            return _LIMIT
    except Exception as e:
        logger.error(f"Duffel: Kontingent nicht reservierbar ({type(e).__name__}) – keine Live-Prüfung")
        return _FEHLER

    try:
        async with asyncio.timeout(_GESAMTFRIST), httpx.AsyncClient(timeout=_TIMEOUT) as client:
            suche = await suche_live(
                client,
                origin=watch.origin.code,
                ziel=watch.ziel.code,
                hin=cache.abflug.date(),
                zurueck=cache.rueckflug.date() if cache.rueckflug is not None else None,
                max_umstiege=min(_MAX_UMSTIEGE, max(1, cache.umstiege, cache.umstiege_rueck)),
                token=token,
            )
    except Exception as e:
        logger.warning(f"Duffel: Live-Prüfung fehlgeschlagen ({type(e).__name__})")
        return _FEHLER

    ergebnis = bewerte_live(watch, cache, suche)
    logger.info(f"Duffel: Live-Prüfung {ergebnis.status.value} ({len(suche.angebote)} Angebote)")
    return ergebnis


async def pruefe_kandidat(watch: Watch, cache: Angebot, *, jetzt: datetime | None = None) -> tuple[Watch, LiveErgebnis]:
    """Live-Prüfung mit Gedächtnis: liefert die Suche mit gemerktem Ergebnis zurück.

    Speichert nicht selbst – das übernimmt der Aufrufer zusammen mit dem
    übrigen Prüfergebnis.
    """
    jetzt = jetzt or datetime.now(timezone.utc)
    letzte = watch.live_pruefung
    if letzte is not None and letzte.gilt_fuer(cache, jetzt, _GUELTIG):
        return watch, letzte.ergebnis
    ergebnis = await pruefe_live(watch, cache, jetzt=jetzt)
    if ergebnis.grund in _NICHT_MERKEN:
        return watch, ergebnis
    gemerkt = LivePruefung(
        preis=cache.preis, abflug=cache.abflug, rueckflug=cache.rueckflug, ergebnis=ergebnis, geprueft=jetzt
    )
    return watch.model_copy(update={"live_pruefung": gemerkt}), ergebnis
