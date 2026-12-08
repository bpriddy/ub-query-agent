"""
agents.evidence_index — office records (UB D48, #119).

An account or campaign detail carries each office's own record in `offices`,
beside the global record (the entity's own status and fields). Pinned here:

  * each office's fields are indexed as fields OF the entity, labeled by office
    (`offices[NYC].statusMarkdown`), so a fact from London's record is cited as
    London's and never as the global one;
  * an office's status text has the priority the global text has: kept when the
    index runs out of room, ahead of the metadata;
  * the office records are not also indexed as id-less stub rows of their own;
  * an office document's `[src: …]` markers attribute the entity when UB sends
    no `_cited` (an older UB); with `_cited`, UB's resolved set is used;
  * an entity with no office records indexes exactly as before.
"""

from __future__ import annotations

from types import SimpleNamespace

from gub_agent.agents import evidence_index as ei
from gub_agent.agents.evidence_index import (
    evidence_index,
    provenance,
    record_evidence,
    reset_evidence_index,
)


def _tool(name: str) -> SimpleNamespace:
    return SimpleNamespace(name=name)


def _start(monkeypatch, cap: int | None = None, invocation_id: str = "inv-o") -> SimpleNamespace:
    if cap is not None:
        monkeypatch.setattr(ei, "MAX_ENTRIES", cap)
    ctx = SimpleNamespace(invocation_id=invocation_id)
    reset_evidence_index(ctx)
    return ctx


def _campaign(**overrides) -> dict:
    return {
        "id": "c1",
        "name": "Holiday 2026",
        "status": "pitch",
        "statusMarkdown": "Global plan agreed. [src: 1Global]",
        "offices": [
            {
                "officeId": "o-nyc",
                "officeName": "NYC",
                "status": "live",
                "budget": "1200.00",
                "statusMarkdown": "NYC launched the hero spot. [src: 1Nyc]",
            },
            {
                "officeId": "o-ldn",
                "officeName": "London",
                "status": None,
                "budget": None,
                "statusMarkdown": "London is still in pitch. [src: 1Ldn]",
            },
        ],
        **overrides,
    }


def test_each_office_record_is_indexed_on_the_entity_under_its_office(monkeypatch):
    ctx = _start(monkeypatch)
    record_evidence(_tool("get_campaign"), {}, ctx, _campaign())
    index = evidence_index("inv-o")

    nyc = index["get_campaign:c1:offices[NYC].statusMarkdown"]
    assert nyc["entity_id"] == "c1"
    assert nyc["value"].startswith("NYC launched")
    assert nyc["source_file_ids"] == ["1Nyc"]
    assert index["get_campaign:c1:offices[NYC].status"]["value"] == "live"
    assert index["get_campaign:c1:offices[London].statusMarkdown"]["source_file_ids"] == ["1Ldn"]
    # The global record stays where it was.
    assert index["get_campaign:c1:statusMarkdown"]["value"].startswith("Global plan")
    assert index["get_campaign:c1:status"]["value"] == "pitch"


def test_an_office_value_that_is_null_or_blank_is_not_a_field(monkeypatch):
    ctx = _start(monkeypatch)
    record_evidence(_tool("get_campaign"), {}, ctx, _campaign())
    index = evidence_index("inv-o")
    assert "get_campaign:c1:offices[London].status" not in index
    assert "get_campaign:c1:offices[London].budget" not in index
    assert "get_campaign:c1:offices[NYC].officeName" not in index


def test_office_records_are_not_also_indexed_as_rows_of_their_own(monkeypatch):
    ctx = _start(monkeypatch)
    record_evidence(_tool("get_campaign"), {}, ctx, _campaign())
    assert not any(key.startswith("get_campaign:offices") for key in evidence_index("inv-o"))


def test_office_status_text_is_kept_ahead_of_metadata_when_room_runs_out(monkeypatch):
    # Entity entry + 3 status texts fit; the rest of the row does not.
    ctx = _start(monkeypatch, cap=4)
    record_evidence(_tool("get_campaign"), {}, ctx, _campaign())
    index = evidence_index("inv-o")
    assert set(index) == {
        "get_campaign:c1",
        "get_campaign:c1:statusMarkdown",
        "get_campaign:c1:offices[NYC].statusMarkdown",
        "get_campaign:c1:offices[London].statusMarkdown",
    }


def test_office_markers_attribute_the_entity_without_cited(monkeypatch):
    ctx = _start(monkeypatch)
    record_evidence(_tool("get_campaign"), {}, ctx, _campaign())
    assert provenance("inv-o")["c1"] == ["1Global", "1Nyc", "1Ldn"]


def test_ubs_resolved_cited_set_wins_when_present(monkeypatch):
    ctx = _start(monkeypatch)
    cited = {"1Global": {"name": "Plan"}, "1Nyc": {"name": "NYC brief"}}
    record_evidence(_tool("get_campaign"), {}, ctx, _campaign(_cited=cited))
    assert provenance("inv-o")["c1"] == ["1Global", "1Nyc"]


def test_an_account_overview_indexes_its_office_records(monkeypatch):
    ctx = _start(monkeypatch)
    account = {
        "id": "a1",
        "name": "Diageo",
        "currentState": {"status": "active", "status_markdown": "Global account notes."},
        "offices": [{"officeId": "o-ldn", "officeName": "London", "status": "paused"}],
        "campaigns": [{"id": "c9", "name": "Other", "status": "live", "offices": []}],
    }
    record_evidence(_tool("get_account_overview"), {}, ctx, account)
    index = evidence_index("inv-o")
    assert index["get_account_overview:a1:offices[London].status"]["value"] == "paused"
    assert index["get_account_overview:a1:currentState.status_markdown"]["value"] == (
        "Global account notes."
    )
    # The campaign stubs are still stubs; their (record-less) offices are not rows.
    assert "get_account_overview:c9" in index


def test_an_entity_with_no_office_records_indexes_as_before(monkeypatch):
    ctx = _start(monkeypatch)
    plain = _campaign(offices=[])
    record_evidence(_tool("get_campaign"), {}, ctx, plain)
    assert not any("offices[" in key for key in evidence_index("inv-o"))
