"""
tests/test_ph248_duffel_client.py – Phase 248 (Issue #387)

Duffel-Client: Request-Aufbau (Offer Request + Offer-Liste) und defensives
Parsen der Angebote.
"""

import json
from datetime import date

import httpx
import pytest

from bot.flug import netz
from bot.flug.duffel import DuffelFehler, LiveAngebot, LiveSuche, parse_angebote, suche_live
from tests.flug_testdaten import duffel_offer

_ANFRAGE = {"data": {"id": "orq_0000AbCdEf123", "slices": [], "passengers": []}}


def _client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _duffel(offers: list[dict], anfrage: dict | None = None, gesehen: list | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        if gesehen is not None:
            gesehen.append(request)
        if request.method == "POST":
            return httpx.Response(201, json=anfrage if anfrage is not None else _ANFRAGE)
        return httpx.Response(200, json={"data": offers, "meta": {"limit": 50, "after": None}})

    return handler


async def _suche(handler, **abweichungen) -> LiveSuche:
    basis = {
        "origin": "BER",
        "ziel": "ROM",
        "hin": date(2027, 3, 5),
        "zurueck": date(2027, 3, 10),
        "max_umstiege": 1,
        "token": "duffel_live_geheim",
    }
    async with _client(handler) as client:
        return await suche_live(client, **{**basis, **abweichungen})


# ── Requests ──────────────────────────────────────────────────────────────────


async def test_suche_live_fragt_offer_request_und_liste_ab():
    gesehen: list[httpx.Request] = []
    suche = await _suche(_duffel([duffel_offer()], gesehen=gesehen))

    post, get = gesehen
    assert (post.method, post.url.path) == ("POST", "/air/offer_requests")
    assert post.url.params["return_offers"] == "false"
    assert post.url.params["supplier_timeout"] == "15000"
    body = json.loads(post.content)["data"]
    assert body["slices"] == [
        {"origin": "BER", "destination": "ROM", "departure_date": "2027-03-05"},
        {"origin": "ROM", "destination": "BER", "departure_date": "2027-03-10"},
    ]
    assert body["passengers"] == [{"type": "adult"}]
    assert body["cabin_class"] == "economy"
    assert body["max_connections"] == 1

    assert (get.method, get.url.path) == ("GET", "/air/offers")
    assert get.url.params["offer_request_id"] == "orq_0000AbCdEf123"
    assert get.url.params["sort"] == "total_amount"
    assert get.url.params["max_connections"] == "1"
    assert int(get.url.params["limit"]) <= 200
    assert suche == LiveSuche(angebote=(LiveAngebot(preis=80, owner="FR", airlines=frozenset({"FR"})),))


async def test_token_nur_im_header():
    gesehen: list[httpx.Request] = []
    await _suche(_duffel([], gesehen=gesehen))
    for req in gesehen:
        assert req.headers["authorization"] == "Bearer duffel_live_geheim"
        assert req.headers["duffel-version"] == "v2"
        assert "geheim" not in str(req.url)


async def test_nur_hin_hat_eine_slice():
    gesehen: list[httpx.Request] = []
    await _suche(_duffel([], gesehen=gesehen), zurueck=None, max_umstiege=2)
    body = json.loads(gesehen[0].content)["data"]
    assert len(body["slices"]) == 1
    assert body["max_connections"] == 2


@pytest.mark.parametrize("status", [401, 422, 429, 500])
async def test_http_fehler_wird_duffelfehler_ohne_token(status):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"errors": [{"code": "x", "message": "duffel_live_geheim"}]})

    with pytest.raises(DuffelFehler) as info:
        await _suche(handler)
    assert str(info.value) == f"HTTP {status}"


@pytest.mark.parametrize(
    "anfrage",
    [
        {},
        {"data": {}},
        {"data": {"id": 42}},
        {"data": {"id": "orq_../../orders"}},
        {"data": {"id": "off_123"}},
    ],
)
async def test_unbrauchbare_anfrage_id_bricht_vor_der_liste_ab(anfrage):
    gesehen: list[httpx.Request] = []
    with pytest.raises(DuffelFehler):
        await _suche(_duffel([], anfrage=anfrage, gesehen=gesehen))
    assert [r.method for r in gesehen] == ["POST"]


async def test_netzwerkfehler_wird_duffelfehler():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("weg")

    with pytest.raises(DuffelFehler, match="ConnectTimeout"):
        await _suche(handler)


async def test_post_antwort_hat_groessengrenze(monkeypatch):
    monkeypatch.setattr(netz, "MAX_BYTES", 100)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(201, content=b"x" * 500)

    with pytest.raises(DuffelFehler, match="zu groß"):
        await _suche(handler)


# ── Parsen ────────────────────────────────────────────────────────────────────


def test_parse_rundet_auf_und_sammelt_airlines():
    basis = duffel_offer(betrag="100.01", owner="LH", segmente=(2, 1))
    erstes, zweites = basis["slices"][0]["segments"]
    codeshare = {**erstes, "operating_carrier": {"iata_code": "EN"}}
    offer = {**basis, "slices": [{"segments": [codeshare, zweites]}, *basis["slices"][1:]]}
    (a,) = parse_angebote({"data": [offer]}).angebote
    assert a == LiveAngebot(preis=101, owner="LH", airlines=frozenset({"LH", "EN"}))


def test_parse_ueberspringt_kaputte_eintraege_und_zaehlt_sie():
    gut = duffel_offer(betrag="55.00")
    kaputt = [
        "kein dict",
        {**gut, "total_amount": None},
        {**gut, "total_amount": "abc"},
        {**gut, "total_amount": "NaN"},
        {**gut, "total_amount": "Infinity"},
        {**gut, "total_amount": "-5.00"},
        {**gut, "total_amount": "0"},
        {**gut, "total_amount": "1E+999999999"},
        {**gut, "slices": "nope"},
        {**gut, "slices": []},
    ]
    suche = parse_angebote({"data": [*kaputt, gut]})
    assert [a.preis for a in suche.angebote] == [55]
    assert suche.verworfen == len(kaputt)


def test_parse_verwirft_unsaubere_airline_codes():
    offer = duffel_offer(owner="F\nR", carrier="https://x")
    (a,) = parse_angebote({"data": [offer]}).angebote
    assert a.owner == ""
    assert a.airlines == frozenset()


def test_parse_fremdwaehrung_wird_uebersprungen_und_gezaehlt():
    suche = parse_angebote({"data": [duffel_offer(waehrung="GBP", betrag="10.00"), duffel_offer(betrag="90.00")]})
    assert [a.preis for a in suche.angebote] == [90]
    assert suche.verworfen == 1


def test_parse_nur_fremdwaehrung_wirft():
    """Billing-Währung nicht EUR: nicht still 'keine Angebote' melden, sondern laut scheitern."""
    with pytest.raises(DuffelFehler, match="Währung"):
        parse_angebote({"data": [duffel_offer(waehrung="USD")]})


def test_parse_leere_liste():
    assert parse_angebote({"data": []}) == LiveSuche(angebote=())


@pytest.mark.parametrize("daten", [[], "x", {"data": "x"}, {"keine": "daten"}])
def test_parse_wirft_bei_unbrauchbarer_antwort(daten):
    with pytest.raises(DuffelFehler):
        parse_angebote(daten)


# ── netz: erlaubte Statuscodes ────────────────────────────────────────────────


async def test_get_akzeptiert_nur_200():
    """Review L3: Travelpayouts mit 201/206 wäre kein normales Ergebnis."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(201, json={"data": []})

    async with _client(handler) as client:
        with pytest.raises(DuffelFehler, match="HTTP 201"):
            await netz.hole_json(client, "https://x.invalid/a", params={}, fehler=DuffelFehler)
