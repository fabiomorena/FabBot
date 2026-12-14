"""
bot/flug/duffel.py – Phase 248 (Issue #387)

Client für Duffels Live-Suche: ein Offer Request für genau einen Termin
(`POST /air/offer_requests?return_offers=false`), danach die günstigsten
Angebote dazu (`GET /air/offers?sort=total_amount`). So bleibt die Antwort
klein – mit return_offers=true kämen alle Angebote auf einmal, oft mehrere MB.

Kosten: Duffel zählt jeden Offer Request als Suche; ohne Buchungen ist jede
Suche kostenpflichtig (0,005 $). Das Kontingent verwaltet bot/flug/live.py –
dieses Modul fragt nur ab.

Der Token geht nur als Authorization-Header raus. Preise kommen in der
Billing-Währung der Duffel-Organisation; alles außer EUR wird verworfen,
damit nie Pfund mit einer Euro-Grenze verglichen werden.
"""

import logging
import math
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

import httpx

from bot.flug.netz import hole_json, sende_json

logger = logging.getLogger(__name__)

_BASIS = "https://api.duffel.com/air"
_VERSION = "v2"
_WAEHRUNG = "EUR"
# Unter dem HTTP-Timeout des Aufrufers (live.py), sonst bricht httpx vor Duffel ab.
_SUPPLIER_TIMEOUT_MS = 15000
# Tief genug, um die Cache-Airline unter den günstigsten zu finden; 50 Angebote
# bleiben deutlich unter netz.MAX_BYTES.
_LIMIT = 50
_IATA = re.compile(r"[A-Z0-9]{2}")
# Plausibilitätsgrenzen: math.ceil auf Decimal("1E+999999999") hinge sonst, und
# "0.0001" würde auf 1 € aufgerundet als Bestätigung durchgehen.
_MIN_BETRAG = Decimal(1)
_MAX_BETRAG = Decimal(100_000)
_ANFRAGE_ID = re.compile(r"orq_[A-Za-z0-9]{1,64}")


class DuffelFehler(RuntimeError):
    """Abruf oder Auswertung der Duffel-Antwort ist fehlgeschlagen."""


@dataclass(frozen=True)
class LiveAngebot:
    """Ein Live-Angebot, reduziert auf das, was die Bewertung braucht."""

    preis: int  # aufgerundet: ein Live-Preis wird nie günstiger dargestellt als er ist
    owner: str  # verkaufende Airline – nur sie zeigt, dass Duffel deren Tarife führt
    airlines: frozenset[str]  # Owner + Marketing- und Operating-Carrier aller Segmente


@dataclass(frozen=True)
class LiveSuche:
    """Ergebnis einer Live-Suche. `verworfen` > 0 heißt: das Bild ist unvollständig –
    das günstigste Angebot könnte gerade das unbrauchbare gewesen sein."""

    angebote: tuple[LiveAngebot, ...]
    verworfen: int = 0


async def suche_live(
    client: httpx.AsyncClient,
    *,
    origin: str,
    ziel: str,
    hin: date,
    zurueck: date | None,
    max_umstiege: int,
    token: str,
) -> LiveSuche:
    """Sucht live für genau einen Termin (1 Erwachsener, Economy)."""
    headers = {"Authorization": f"Bearer {token}", "Duffel-Version": _VERSION, "Accept": "application/json"}
    slices = [{"origin": origin, "destination": ziel, "departure_date": hin.isoformat()}]
    if zurueck is not None:
        slices = [*slices, {"origin": ziel, "destination": origin, "departure_date": zurueck.isoformat()}]
    body = {
        "data": {
            "slices": slices,
            "passengers": [{"type": "adult"}],
            "cabin_class": "economy",
            "max_connections": max_umstiege,
        }
    }
    antwort = await sende_json(
        client,
        f"{_BASIS}/offer_requests",
        params={"return_offers": "false", "supplier_timeout": str(_SUPPLIER_TIMEOUT_MS)},
        body=body,
        headers=headers,
        fehler=DuffelFehler,
    )
    liste = await hole_json(
        client,
        f"{_BASIS}/offers",
        params={
            "offer_request_id": _anfrage_id(antwort),
            "sort": "total_amount",
            "limit": str(_LIMIT),
            "max_connections": str(max_umstiege),
        },
        headers=headers,
        fehler=DuffelFehler,
    )
    return parse_angebote(liste)


def _anfrage_id(antwort: Any) -> str:
    daten = antwort.get("data") if isinstance(antwort, dict) else None
    anfrage_id = daten.get("id") if isinstance(daten, dict) else None
    if not isinstance(anfrage_id, str) or not _ANFRAGE_ID.fullmatch(anfrage_id):
        raise DuffelFehler("Offer Request ohne gültige id")
    return anfrage_id


def parse_angebote(daten: Any) -> LiveSuche:
    """Wandelt die Offer-Liste um; kaputte Einträge und Fremdwährungen fallen raus."""
    eintraege = daten.get("data") if isinstance(daten, dict) else None
    if not isinstance(eintraege, list):
        raise DuffelFehler("Antwort ohne data-Liste")

    mit_waehrung = tuple(e for e in eintraege if isinstance(e, dict) and isinstance(e.get("total_currency"), str))
    in_eur = tuple(e for e in mit_waehrung if e["total_currency"] == _WAEHRUNG)
    if mit_waehrung and not in_eur:
        # Laut scheitern statt still "keine Angebote": sonst fällt eine falsche
        # Billing-Währung nie auf.
        raise DuffelFehler("Unerwartete Währung – Duffel-Billing-Währung muss EUR sein")

    angebote = tuple(a for a in (_parse_eintrag(e) for e in in_eur) if a is not None)
    verworfen = len(eintraege) - len(angebote)
    if verworfen:
        logger.warning(f"Duffel: {verworfen} von {len(eintraege)} Angeboten unbrauchbar")
    return LiveSuche(angebote=angebote, verworfen=verworfen)


def _parse_eintrag(eintrag: dict[str, Any]) -> LiveAngebot | None:
    try:
        betrag = Decimal(str(eintrag["total_amount"]))
        if not betrag.is_finite() or not _MIN_BETRAG <= betrag <= _MAX_BETRAG:
            return None
        slices = eintrag["slices"]
        if not isinstance(slices, list) or not slices:
            return None
        segmente = tuple(_segmente(s) for s in slices)
        if any(not seg for seg in segmente):
            return None
        owner = _code(eintrag.get("owner"))
        carrier = {
            _code(seg.get(feld))
            for liste in segmente
            for seg in liste
            for feld in ("marketing_carrier", "operating_carrier")
        }
        return LiveAngebot(
            preis=math.ceil(betrag),
            owner=owner,
            airlines=frozenset(c for c in {owner, *carrier} if c),
        )
    except (KeyError, TypeError, ValueError, ArithmeticError):  # InvalidOperation ⊂ ArithmeticError
        return None


def _segmente(slice_: Any) -> tuple[dict[str, Any], ...]:
    segmente = slice_.get("segments") if isinstance(slice_, dict) else None
    if not isinstance(segmente, list):
        return ()
    return tuple(s for s in segmente if isinstance(s, dict))


def _code(carrier: Any) -> str:
    """IATA-Code eines Carrier-Objekts – nur saubere zwei Zeichen, sonst leer."""
    code = carrier.get("iata_code") if isinstance(carrier, dict) else None
    return code if isinstance(code, str) and _IATA.fullmatch(code) else ""
