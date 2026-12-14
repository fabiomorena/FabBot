"""
bot/flug/netz.py – Phase 247 (Issue #385), POST seit Phase 248 (Issue #387)

HTTP mit JSON-Antwort und harter Größengrenze. Die Antwort wird gestreamt und
bei Überschreiten abgebrochen, statt sie komplett in den FabBot-Prozess zu
laden.
"""

import json
from typing import Any

import httpx

MAX_BYTES = 2_000_000
_OK_GET = frozenset({200})
_OK_POST = frozenset({200, 201})  # Duffel antwortet auf POST mit 201 Created
# Nur gzip anbieten: httpx entpackt vor der MAX_BYTES-Prüfung, und zstd/br
# könnten aus einem kleinen Stück Gigabytes machen (Security-Review L4).
_KODIERUNG = {"Accept-Encoding": "gzip"}
# Große Stücke: das unveränderliche Sammeln kopiert das Tupel je Stück.
_STUECK = 65_536


async def hole_json(
    client: httpx.AsyncClient,
    url: str,
    *,
    params: Any,
    headers: dict[str, str] | None = None,
    fehler: type[Exception],
) -> Any:
    """GET mit JSON-Antwort; jede Störung wird als `fehler` mit untainted Text geworfen."""
    return await _anfrage(client, "GET", url, params=params, body=None, headers=headers, fehler=fehler, ok=_OK_GET)


async def sende_json(
    client: httpx.AsyncClient,
    url: str,
    *,
    params: Any,
    body: Any,
    headers: dict[str, str] | None = None,
    fehler: type[Exception],
) -> Any:
    """POST mit JSON-Body und JSON-Antwort; Fehlerbehandlung wie hole_json."""
    return await _anfrage(client, "POST", url, params=params, body=body, headers=headers, fehler=fehler, ok=_OK_POST)


async def _anfrage(
    client: httpx.AsyncClient,
    methode: str,
    url: str,
    *,
    params: Any,
    body: Any,
    headers: dict[str, str] | None,
    fehler: type[Exception],
    ok: frozenset[int],
) -> Any:
    teile: tuple[bytes, ...] = ()
    groesse = 0
    try:
        async with client.stream(
            methode, url, params=params, json=body, headers={**_KODIERUNG, **(headers or {})}
        ) as resp:
            if resp.status_code not in ok:
                raise fehler(f"HTTP {resp.status_code}")
            async for stueck in resp.aiter_bytes(chunk_size=_STUECK):
                groesse += len(stueck)
                if groesse > MAX_BYTES:
                    raise fehler("Antwort zu groß")
                teile = (*teile, stueck)
    except httpx.HTTPError as e:
        raise fehler(f"Netzwerkfehler: {type(e).__name__}") from None
    try:
        return json.loads(b"".join(teile))
    except (ValueError, RecursionError):
        raise fehler("Antwort ist kein JSON") from None
