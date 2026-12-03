"""
The query service reports every `/ask` source in an error answer, and
`AskResponse` rejects an answer that leaves one out. The service keeps its own
list (it doesn't import gub_agent), so the two must stay equal.
"""

from __future__ import annotations

import pytest

pytest.importorskip("fastapi")

from gub_agent.schemas.ask import SOURCES, AskResponse  # noqa: E402
from query_service.app import SOURCES as SERVICE_SOURCES  # noqa: E402
from query_service.app import error_answer  # noqa: E402


def test_the_service_lists_every_ask_source():
    assert SERVICE_SOURCES == SOURCES


def test_the_services_error_answer_is_a_valid_ask_response():
    answer = AskResponse.model_validate(error_answer("X", "x", "conversation-1"))
    assert answer.kind == "error"
    assert set(answer.sources) == set(SOURCES)
