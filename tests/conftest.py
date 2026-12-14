"""
tests/conftest.py – Globale Test-Fixtures für FabBot.

Isoliert alle Modul-Level-Singletons zwischen Tests via autouse Fixtures.
Verhindert State-Leaks die zu flaky Tests führen können.

Betroffene Singletons:
- _rate_limit_store  (agent/security.py)
- _tts_enabled       (bot/tts.py)
- _current_afplay    (bot/tts.py)
- _profile_cache     (agent/profile.py)
- _pending           (bot/confirm.py)

Phase 87 Fix: TELEGRAM_ALLOWED_USER_IDS muss vor dem Import von bot.auth
gesetzt sein, da _load_allowed_ids() auf Modul-Ebene ausgeführt wird.
setdefault() überschreibt keine echte .env-Werte (lokal/CI-Secrets).
"""

import os

# Muss VOR allen anderen Imports stehen – bot.auth lädt ALLOWED_IDS beim Import.
os.environ.setdefault("TELEGRAM_ALLOWED_USER_IDS", "123456789")

import copy
import pytest


@pytest.fixture(autouse=True)
def reset_rate_limit_store():
    """Leert den Rate-Limit-Store vor und nach jedem Test.
    Verhindert dass Rate-Limit-Tests sich gegenseitig beeinflussen.
    """
    from agent.security import _rate_limit_store

    _rate_limit_store.clear()
    yield
    _rate_limit_store.clear()


@pytest.fixture(autouse=True)
def reset_tts_state():
    """Stellt TTS-State vor und nach jedem Test wieder her.
    Verhindert dass toggle-Tests den State für nachfolgende Tests verändern.
    """
    import bot.tts as tts_module

    original_enabled = tts_module._tts_enabled
    tts_module._current_afplay = None
    yield
    tts_module._tts_enabled = original_enabled
    tts_module._current_afplay = None


@pytest.fixture(autouse=True)
def reset_profile_cache():
    """Stellt den Profil-Cache vor und nach jedem Test wieder her.
    Verhindert dass gemockte Profile in nachfolgenden Tests sichtbar bleiben.
    deepcopy verhindert dass in-place Mutationen (z.B. .update()) den
    gespeicherten Original-Cache verändern.
    """
    import agent.profile as profile_module

    original_cache = copy.deepcopy(profile_module._profile_cache)
    yield
    profile_module._profile_cache = original_cache


@pytest.fixture(autouse=True)
def kein_duffel(monkeypatch):
    """Phase 248: Kein Test darf echte Duffel-Suchen auslösen – die kosten Geld.

    1. DUFFEL_TOKEN leer: Settings hat kein env_file, die .env kommt nur über
       load_dotenv() (main.py, watchdog) in die Umgebung – und das überschreibt
       gesetzte Variablen nicht.
    2. Zweite Sperre: Die API-Basis zeigt ins Nirgendwo (.invalid), falls ein
       Test selbst einen Token setzt und das Mocken vergisst.
    """
    import bot.flug.duffel as duffel_modul

    monkeypatch.setenv("DUFFEL_TOKEN", "")
    monkeypatch.setattr(duffel_modul, "_BASIS", "https://duffel.invalid/air")


@pytest.fixture(autouse=True)
def reset_settings_cache():
    """Leert den get_settings()-Cache vor und nach jedem Test.
    Damit greifen patch.dict("os.environ", ...) Patches korrekt auf Settings.
    """
    from agent.config import get_settings

    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
def isolierte_hochwassermarke(tmp_path, monkeypatch):
    """Biegt die Session-Summary-Hochwassermarke auf tmp_path um (Issue #339).
    Ohne das schreiben summarize_session()-Tests in die echte
    ~/.fabbot/session_summary_state.json – der zweite lokale Lauf sieht dann
    die Marke aus dem ersten und findet "keine neuen Nachrichten".
    """
    import bot.session_summary as ss

    monkeypatch.setattr(ss, "_HOCHWASSERMARKE_DATEI", tmp_path / "session_summary_state.json")


@pytest.fixture(autouse=True)
def reset_confirm_pending():
    """Leert den HITL-Pending-Dict vor und nach jedem Test.
    Verhindert dass hängende Futures aus einem Test den nächsten blockieren.
    """
    from bot.confirm import _pending

    _pending.clear()
    yield
    _pending.clear()


@pytest.fixture(autouse=True)
def mock_keychain():
    """Verhindert echte Keychain-Zugriffe in Tests.
    Nutzt einen zufälligen Fernet-Key pro Test-Session – kein Keychain nötig.
    """
    from cryptography.fernet import Fernet
    import agent.crypto as crypto_module

    original_fernet = crypto_module._fernet
    crypto_module._fernet = Fernet(Fernet.generate_key())
    yield
    crypto_module._fernet = original_fernet
