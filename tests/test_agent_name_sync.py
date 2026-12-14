"""AgentName (agent/state.py) muss zu _AGENTS (agent/supervisor.py) passen.

Python kann ein Literal nicht aus einem Dict ableiten, ohne dass mypy den Typ verliert.
Dieser Test hält beide zusammen: Wer in _AGENTS einen Agenten einträgt, muss ihn auch
in AgentName ergänzen. Vorher fehlten system_agent, youtube_agent und music_analysis_agent.
"""

from typing import get_args

from agent.state import AgentName
from agent.supervisor import _AGENTS


def test_agent_name_deckt_alle_registrierten_agenten_ab():
    assert set(get_args(AgentName)) == set(_AGENTS) | {"FINISH"}


def test_agent_name_hat_keine_doppelten_eintraege():
    namen = get_args(AgentName)
    assert len(namen) == len(set(namen))
