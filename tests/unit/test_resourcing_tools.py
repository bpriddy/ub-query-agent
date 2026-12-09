"""
resourcing.py (gub-agent#117) over a fake relay: `gub_get` / `gub_post` are
replaced at the tool modules' own bindings (as test_fast_path.py does) by a
fake that answers `/relay/resourcing/*` with resourcing's query syntax
(tests/helpers.py `resourcing_read`) and UB's `/org/offices` + `/org/query`.

Pinned here: blended rows keep their leg (`source`) and every answer carries
each leg's `asOf`; ids are only unique within a leg; a date range reads the
open-ended allocations apart and merges them; an office becomes UB staff,
joined to the planner's people by email then by name, and capacity is read
for those people only; who could not be placed is said; team and skill are
team and role are exact values (chosen from resourcing_catalog), a role
matched on an equal UB job title when the planner has none (marked), and
skill a `.contains` filter; rows carry confirmed and tentative hours,
projects, leave, holidays, working days, part-time and contract end;
paging follows `nextOffset` and stops at null (or at the page cap, said); a
long `.in` list is split under the relay's length limit; and the relay's
error codes come back as errors.
"""

from __future__ import annotations

from typing import Any

import pytest

from gub_agent.tools import capacity as capacity_mod
from gub_agent.tools import resourcing
from gub_agent.tools.resourcing import (
    MAX_IN_CHARS,
    _chunks,
    _get,
    resourcing_allocations,
    resourcing_capacity,
    resourcing_catalog,
)
from tests.helpers import resourcing_read

AS_OF = {"runn": "2026-11-24T06:00:00Z", "float": "2026-11-23T22:00:00Z"}

LA = {"id": "office-la", "name": "Los Angeles", "syncCity": "Los Angeles"}
LONDON = {"id": "office-ldn", "name": "London", "syncCity": "London"}


class FakeRelay:
    def __init__(self, legs: dict[str, dict[str, list[dict]]]) -> None:
        #: leg → view → rows (without `source`, as a leg serves them)
        self.legs = legs
        self.calls: list[tuple[str, dict]] = []
        self.capacity: list[dict] | dict = []
        self.catalog: dict = {}
        self.errors: dict[str, dict] = {}
        self.offices = [LA, LONDON]
        self.staff: list[dict] = []
        #: columns UB withholds from this user (its field tiers), on every answer
        self.withheld: list[str] = []

    def _meta(self, legs: list[str], page: dict) -> dict:
        sources = [{"source": s, "asOf": AS_OF[s], "contractVersion": 1} for s in legs]
        return {**page, "sources": sources}

    async def get(self, path: str, tool_context: Any = None, **params: Any) -> Any:
        params = {k: str(v) for k, v in params.items() if v is not None}
        self.calls.append((path, params))
        for prefix, err in self.errors.items():
            if path.startswith(prefix):
                return err
        if path == "/org/offices":
            return self.offices
        view = path.removeprefix("/relay/resourcing/")
        if view == "catalog":
            return self.catalog
        if view == "capacity":
            if isinstance(self.capacity, dict):
                return self.capacity
            status, body = resourcing_read(self.capacity, params, reserved=("from", "to"))
            return body if status == 200 else {"error": True, "status": status, **body}
        legs = [s for s, views in self.legs.items() if view in views]
        if not legs:
            return {"error": True, "status": 404, "code": "RESOURCING_NOT_FOUND"}
        rows = [{"source": s, **r} for s in legs for r in self.legs[s][view]]
        status, body = resourcing_read(rows, params)
        if status != 200:
            return {"error": True, "status": status, **body}
        return {**body, "meta": self._meta(legs, body["meta"]), "withheld": self.withheld}

    async def post(self, path: str, body: dict, tool_context: Any = None) -> Any:
        assert path == "/org/query" and body["entity"] == "staff"
        self.calls.append((path, body["filter"]))
        if "/org/query" in self.errors:
            return self.errors["/org/query"]
        office = body["filter"].get("officeId")
        title = body["filter"].get("title", {}).get("like", "").strip("%").lower()
        rows = [
            s
            for s in self.staff
            if office is None
            or ("eq" in office and s["officeId"] == office["eq"])
            or ("is_null" in office and s["officeId"] is None)
        ]
        rows = [s for s in rows if title in (s.get("title") or "").lower()]
        return {"results": rows, "truncated": False}

    def sent(self, view: str) -> list[dict]:
        return [p for path, p in self.calls if path == f"/relay/resourcing/{view}"]


@pytest.fixture
def relay(monkeypatch):
    fake = FakeRelay({})
    monkeypatch.setattr(resourcing, "gub_get", fake.get)
    monkeypatch.setattr(capacity_mod, "gub_get", fake.get)
    monkeypatch.setattr(capacity_mod, "gub_post", fake.post)
    return fake


def _person(pid: str, name: str, email: str | None, **extra) -> dict:
    return {"id": pid, "name": name, "email": email, "team": "Creative", "is_archived": False,
            "role": "Art Director", "tags": [], **extra}  # fmt: skip


def _assignment(aid: str, person: str, project: str, start: str, end: str | None, **extra):
    return {"id": aid, "person_id": person, "project_id": project, "start_date": start,
            "end_date": end, "minutes_per_day": 240, "is_placeholder": False,
            "role": "Art Director", "is_billable": True, **extra}  # fmt: skip


def _staff(
    sid: str, name: str, email: str | None, office: dict | None, title: str = "Art Director"
) -> dict:
    return {"id": sid, "fullName": name, "email": email, "title": title,
            "officeId": office["id"] if office else None}  # fmt: skip


# ── resourcing_allocations ────────────────────────────────────────────────────


async def test_blended_rows_keep_their_leg_and_every_legs_freshness(relay):
    # The same ids in both legs: a row is joined within its own leg only.
    relay.legs = {
        "runn": {
            "people": [_person("1", "Ada Lovelace", "ada@anomaly.com")],
            "projects": [
                {
                    "id": "10",
                    "name": "Nike Holiday",
                    "client": "Nike",
                    "is_archived": False,
                    "is_tentative": False,
                }
            ],  # fmt: skip
            "assignments": [_assignment("100", "1", "10", "2026-11-02", "2026-12-18")],
        },
        "float": {
            "people": [_person("1", "Alan Turing", "alan@anomaly.com")],
            "projects": [
                {
                    "id": "10",
                    "name": "Nike Holiday",
                    "client": "Nike",
                    "is_archived": False,
                    "is_tentative": True,
                }
            ],  # fmt: skip
            "assignments": [_assignment("100", "1", "10", "2026-12-01", "2026-12-05")],
        },
    }

    result = await resourcing_allocations(project_name="nike holiday")

    rows = {(a["source"], a["person"], a["status"]) for a in result["allocations"]}
    assert rows == {("runn", "Ada Lovelace", "confirmed"), ("float", "Alan Turing", "tentative")}
    assert result["sources"] == [
        {"source": "float", "as_of": AS_OF["float"], "contract_version": 1},
        {"source": "runn", "as_of": AS_OF["runn"], "contract_version": 1},
    ]
    assert result["allocations"][0]["client"] == "Nike"


async def test_a_date_range_reads_open_ended_allocations_apart_and_merges_them(relay):
    relay.legs = {
        "runn": {
            "people": [_person("1", "Ada Lovelace", "ada@anomaly.com")],
            "projects": [
                {
                    "id": "10",
                    "name": "Retainer",
                    "client": None,
                    "is_archived": False,
                    "is_tentative": False,
                }
            ],  # fmt: skip
            "assignments": [
                _assignment("100", "1", "10", "2026-01-05", "2026-03-31"),  # over before
                _assignment("101", "1", "10", "2026-06-01", None),  # open-ended
                _assignment("102", "1", "10", "2026-11-30", "2026-12-04"),
                _assignment("103", "1", "10", "2027-02-01", None),  # starts after
            ],
        }
    }

    result = await resourcing_allocations(start_date="2026-11-23", end_date="2026-12-31")

    assert [(a["start_date"], a["end_date"]) for a in result["allocations"]] == [
        ("2026-06-01", None),
        ("2026-11-30", "2026-12-04"),
    ]
    assert result["allocations"][0]["open_ended"] is True
    # AND-only filters: one read for "ends after the start", one for "never ends".
    reads = relay.sent("assignments")
    assert {r.get("end_date.gte") for r in reads} == {"2026-11-23", None}
    assert {r.get("end_date.is_null") for r in reads} == {"true", None}
    assert all(r["start_date.lte"] == "2026-12-31" for r in reads)


async def test_a_person_with_no_email_in_the_planner_is_found_by_the_name_the_email_spells(
    relay,
):
    relay.legs = {
        "runn": {
            "people": [_person("7", "Jane Park", None)],
            "projects": [
                {
                    "id": "10",
                    "name": "Vela",
                    "client": None,
                    "is_archived": False,
                    "is_tentative": False,
                }
            ],  # fmt: skip
            "assignments": [_assignment("100", "7", "10", "2026-11-02", "2026-12-18")],
            "working_patterns": [
                {
                    "person_id": "7",
                    "start_date": "2025-01-01",
                    "end_date": None,
                    "minutes_per_day": 480,
                    "minutes_by_weekday": {
                        "monday": 480,
                        "tuesday": 480,
                        "wednesday": 480,
                        "thursday": 480,
                        "friday": 0,
                    },
                }
            ],  # fmt: skip
            "time_off": [
                {
                    "person_id": "7",
                    "start_date": "2026-12-21",
                    "end_date": "2027-01-04",
                    "minutes_per_day": None,
                    "type": "time_off",
                },
                {
                    "person_id": "7",
                    "start_date": "2026-11-26",
                    "end_date": "2026-11-26",
                    "minutes_per_day": None,
                    "type": "holiday",
                },
            ],  # fmt: skip
        }
    }

    result = await resourcing_allocations(person_email="Jane.Park@anomaly.com")

    assert result["allocations"][0]["person"] == "Jane Park"
    assert result["allocations"][0]["works"] == "Mon-Thu 8h"
    assert "by name" in result["notes"][0] and "no email" in result["notes"][0]
    assert [t["type"] for t in result["leave"]] == ["time_off"]  # holidays are not leave
    assert relay.sent("people")[0]["email"] == "jane.park@anomaly.com"


async def test_several_projects_named_alike_are_offered_back(relay):
    relay.legs = {
        "runn": {
            "projects": [
                {
                    "id": "10",
                    "name": "Nike Holiday",
                    "client": "Nike",
                    "is_archived": False,
                    "is_tentative": False,
                },
                {
                    "id": "11",
                    "name": "Nike Spring",
                    "client": "Nike",
                    "is_archived": True,
                    "is_tentative": False,
                },
            ],  # fmt: skip
        }
    }
    result = await resourcing_allocations(project_name="nike")
    assert [p["name"] for p in result["projects"]] == ["Nike Holiday", "Nike Spring"]
    assert relay.sent("assignments") == []


async def test_no_grant_comes_back_as_an_error_with_its_code(relay):
    relay.errors["/relay/resourcing"] = {
        "error": True,
        "status": 403,
        "message": "Access denied",
        "code": "RESOURCING_NO_GRANT",
    }
    result = await resourcing_allocations(project_name="nike")
    assert (result["error"], result["code"]) == (True, "RESOURCING_NO_GRANT")
    assert "Resourcing reader" in result["hint"]


# ── resourcing_capacity ───────────────────────────────────────────────────────


def _cap(pid: str, name: str, email: str | None, cap: float, alloc: float, source="runn",
         tentative: float = 0, **extra):  # fmt: skip
    """A /capacity row (resourcing-aggregate#21), with the people columns the
    relay filters on."""
    return {"source": source, "id": pid, "personId": pid, "name": name, "email": email,
            "team": "Creative", "role": "Art Director", "is_archived": False, "skills": [],
            "capacityHours": cap, "allocatedHours": alloc,
            "confirmedHours": alloc - tentative, "tentativeHours": tentative,
            "availableHours": max(cap - alloc, 0),
            "availableIfTentativeDropsHours": max(cap - alloc + tentative, 0),
            "utilizationPercent": round(100 * alloc / cap) if cap else None,
            "timeOffHours": 0, "workingDays": ["monday", "tuesday", "wednesday", "thursday",
            "friday"], "partTime": False, "contractEnds": None, "projects": [],
            "holidays": [], "leave": [], **extra}  # fmt: skip


async def test_an_office_becomes_ub_staff_joined_by_email_then_name(relay):
    relay.staff = [
        _staff("s1", "Marcus Bell", "marcus.bell@anomaly.com", LA),
        _staff("s2", "Sofia Reyes", "sofia.reyes@anomaly.com", LA),
        _staff("s3", "Kai Nakamura", "kai.nakamura@anomaly.com", LA),  # no planner record
    ]
    relay.legs = {
        "runn": {
            "people": [
                _person("1", "Marcus Bell", "marcus.bell@anomaly.com"),
                _person("2", "Sofia Reyes", None),  # no email: matched by name
                _person("3", "Nobody Known", None),  # no email, no match: unplaced
                _person("4", "Oliver Hughes", "oliver.hughes@anomaly.com"),  # London
            ]
        }
    }
    relay.capacity = [
        _cap("1", "Marcus Bell", "marcus.bell@anomaly.com", 24, 0),
        _cap("2", "Sofia Reyes", None, 24, 12),
        _cap("3", "Nobody Known", None, 40, 0),
        _cap("4", "Oliver Hughes", "oliver.hughes@anomaly.com", 40, 40),
    ]

    result = await resourcing_capacity("2026-11-23", "2026-11-27", office="LA")

    assert [r["person"] for r in result["people"]] == ["Marcus Bell", "Sofia Reyes"]
    assert result["people"][1]["office_from"] == "ub_name_match"
    assert all(r["office"] == "Los Angeles" for r in result["people"])
    # Capacity is read for the office's people only.
    [cap_call] = relay.sent("capacity")
    assert cap_call["id.in"] == "1,2" and cap_call["from"] == "2026-11-23"
    assert result["totals"][0] == {
        "people": 2,
        "capacity_h": 48.0,
        "allocated_h": 12.0,
        "confirmed_h": 12.0,
        "tentative_h": 0.0,
        "available_h": 36.0,
        "available_if_tentative_drops_h": 36.0,
        "time_off_h": 0.0,
        "utilization_pct": 25,
        "confirmed_pct": 25,
        "over_capacity": 0,
    }
    assert any("Sofia Reyes" in w for w in result["warnings"])
    assert any("1 people in the planner have no email" in w for w in result["warnings"])
    assert [p["person"] for p in result["no_record"]["people"]] == ["Kai Nakamura"]
    assert result["sources"][0] == {"source": "runn", "as_of": AS_OF["runn"],
                                    "contract_version": 1}  # fmt: skip


async def test_a_planner_region_decides_the_office_before_ub_is_matched(relay):
    relay.staff = [
        _staff("s1", "Abi Weaver", "abi@anomaly.com", LONDON),  # UB's short name
        _staff("s2", "Marcus Bell", "marcus@anomaly.com", LA),
    ]
    relay.legs = {
        "float": {"people": [
            # No email, and UB spells the name differently: placed by region.
            _person("f1", "Abigail Weaver", None, region="London"),
            # UB says LA, the planner says London: the planner's region wins.
            _person("f2", "Marcus Bell", "marcus@anomaly.com", region="London"),
        ]},
        "runn": {"people": [
            # No region yet: UB's directory places him, as before.
            _person("r1", "Oliver Hughes", "oliver@anomaly.com"),
            _person("r2", "Ana Elsewhere", "ana@anomaly.com", region="Los Angeles"),
        ]},
    }  # fmt: skip
    relay.staff.append(_staff("s3", "Oliver Hughes", "oliver@anomaly.com", LONDON))
    relay.capacity = [
        _cap("f1", "Abigail Weaver", None, 40, 30, source="float", region="London"),
        _cap("f2", "Marcus Bell", "marcus@anomaly.com", 40, 0, source="float", region="London"),
        _cap("r1", "Oliver Hughes", "oliver@anomaly.com", 40, 40),
        _cap("r2", "Ana Elsewhere", "ana@anomaly.com", 40, 0, region="Los Angeles"),
    ]
    result = await resourcing_capacity("2026-12-07", "2026-12-11", office="London")
    assert {r["person"] for r in result["people"]} == {"Abigail Weaver", "Marcus Bell",
                                                       "Oliver Hughes"}  # fmt: skip
    abigail = next(r for r in result["people"] if r["person"] == "Abigail Weaver")
    assert abigail["region"] == "London" and "office_from" not in abigail
    assert not any("no email" in w for w in result.get("warnings", []))


async def test_teams_are_exact_values_and_skill_a_contains_filter(relay):
    relay.capacity = [
        _cap("1", "Ana", "ana@anomaly.com", 40, 50, skills=["Motion Design"]),
        _cap("2", "Ben", "ben@anomaly.com", 40, 0, skills=["Motion Design", "CGI"]),
        {**_cap("3", "Cy", "cy@anomaly.com", 40, 0, skills=["Motion Design"]), "team": "Creatives"},
    ]
    result = await resourcing_capacity(
        "2027-01-04", "2027-01-08", teams=["creative"], skill="motion design"
    )
    [call] = relay.sent("capacity")
    assert call["skills.contains"] == "motion design" and "team.contains" not in call
    # "Creatives" is not "Creative": exact values, case and spacing aside.
    assert [r["person"] for r in result["people"]] == ["Ben", "Ana"]
    assert result["filters"]["teams"] == "creative"
    assert result["lists"][0]["over_capacity"] == "Ana"
    assert result["lists"][0]["nothing_booked"] == "Ben"

    relay.calls.clear()
    nobody = await resourcing_capacity("2027-01-04", "2027-01-08", skill="juggling")
    assert nobody["people"] == [] and any("juggling" in w for w in nobody["warnings"])


async def test_roles_are_exact_values_never_a_substring(relay):
    relay.capacity = [
        {**_cap("1", "Ana", "ana@anomaly.com", 40, 0), "role": "Senior Copywriter"},
        {**_cap("2", "Ben", "ben@anomaly.com", 40, 8), "role": "Creative Director"},
        {**_cap("3", "Cy", "cy@anomaly.com", 40, 0), "role": "Creative Technologist"},
        {**_cap("4", "Di", None, 40, 0), "role": None},
    ]
    # The model chose these from resourcing_catalog: a copywriter is a
    # creative though the word isn't in the title; "Creative Technologist"
    # contains the word and was not chosen, so it is not counted.
    result = await resourcing_capacity(
        "2027-01-04", "2027-01-08", roles=["senior copywriter", "Creative  Director"]
    )
    assert [r["person"] for r in result["people"]] == ["Ana", "Ben"]
    [cap] = relay.sent("capacity")
    assert not any(k.startswith("role") for k in cap)
    assert result["filters"]["roles"] == "Creative  Director, senior copywriter"
    assert any("1 people in the planners have no role" in w for w in result["warnings"])

    nobody = await resourcing_capacity("2027-01-04", "2027-01-08", roles=["creatives"])
    assert nobody["people"] == []
    assert any("resourcing_catalog" in w for w in nobody["warnings"])


async def test_an_office_and_roles_match_the_planner_role_or_an_equal_ub_title(relay):
    relay.staff = [
        _staff("s1", "Marcus Bell", "marcus@anomaly.com", LA),  # UB: Art Director
        _staff("s2", "Dylan Cho", "dylan@anomaly.com", LA, title="Senior Designer"),
        _staff("s3", "Kai Nakamura", "kai@anomaly.com", LA, title="Art Director"),
        _staff("s4", "Ria Sen", "ria@anomaly.com", LA, title="Associate Art Director"),
    ]
    relay.legs = {"runn": {"people": [
        _person("1", "Marcus Bell", "marcus@anomaly.com", role=None),
        _person("2", "Dylan Cho", "dylan@anomaly.com", role="Designer"),
        _person("4", "Ria Sen", "ria@anomaly.com", role=None),
    ]}}  # fmt: skip
    relay.capacity = [_cap("1", "Marcus Bell", "marcus@anomaly.com", 40, 0),
                      _cap("2", "Dylan Cho", "dylan@anomaly.com", 40, 0),
                      _cap("4", "Ria Sen", "ria@anomaly.com", 40, 0)]  # fmt: skip
    result = await resourcing_capacity(
        "2027-01-04", "2027-01-08", office="LA", roles=["Art Director"]
    )
    # No planner role, UB title equal to the role: matched (and marked). A
    # title that merely contains it (Associate Art Director) is not.
    assert [r["person"] for r in result["people"]] == ["Marcus Bell"]
    assert result["people"][0]["role_from"] == "ub_title"
    # UB staff there with that title and no planner record.
    assert [p["person"] for p in result["no_record"]["people"]] == ["Kai Nakamura"]


async def test_rows_carry_tentative_projects_leave_holidays_and_contract_end(relay):
    relay.capacity = [
        _cap(
            "1", "Priya Nair", "priya@anomaly.com", 24, 16, tentative=8,
            workingDays=["monday", "tuesday", "wednesday", "thursday"], contractEnds="2026-11-25",
            hoursByWeekday={"monday": 8, "tuesday": 8, "wednesday": 8, "thursday": 8},
            partTime=True,
            projects=[
                {"projectId": "20", "project": "Solace Pitch", "client": "Solace",
                 "tentative": True, "hours": 8},
                {"projectId": "10", "project": "Vela", "client": "Vela", "tentative": False,
                 "hours": 8},
            ],
            holidays=["2026-11-26", "2026-11-27"],
            holidayDetails=[{"date": "2026-11-26", "name": "Thanksgiving Day"},
                            {"date": "2026-11-27", "name": None}],
            leave=[{"startDate": "2026-11-20", "endDate": "2026-11-23", "type": "time_off",
                    "hoursPerDay": None},
                   {"startDate": "2026-11-24", "endDate": "2026-11-24", "type": "sabbatical",
                    "hoursPerDay": 4},
                   {"startDate": "2026-11-27", "endDate": "2026-11-27", "type": "rostered_off",
                    "hoursPerDay": None}],
        ),
        _cap("2", "Theo Grant", "theo@anomaly.com", 0, 0, timeOffHours=40,
             leave=[{"startDate": "2026-11-16", "endDate": "2026-12-04", "type": "time_off",
                     "hoursPerDay": None}]),
        _cap("3", "Sam Rivera", "sam@anomaly.com", 40, 48, partTime=True,
             holidays=["2026-11-26"]),
    ]  # fmt: skip

    result = await resourcing_capacity("2026-11-23", "2026-11-27")

    rows = {r["person"]: r for r in result["people"]}
    priya = rows["Priya Nair"]
    assert (
        priya["confirmed_h"],
        priya["tentative_h"],
        priya["available_if_tentative_drops_h"],
    ) == (8, 8, 16)
    assert priya["projects"] == "Solace Pitch (TENTATIVE) 8h; Vela 8h"
    assert priya["works"] == "Mon-Thu 8h"
    assert priya["holidays"] == "2026-11-26 Thanksgiving Day; 2026-11-27 holiday"
    assert priya["leave"] == "2026-11-20..2026-11-23; 2026-11-24 sabbatical (4h/day)"
    assert priya["contract_ends"] == "2026-11-25"
    # Resourcing's partTime, as it comes.
    assert {"part_time", "contract_ends_in_window"} <= set(priya["flags"].split(", "))
    assert "on_leave_whole_window" in rows["Theo Grant"]["flags"]
    assert set(rows["Sam Rivera"]["flags"].split(", ")) == {"over_capacity", "part_time"}

    lists = result["lists"][0]
    assert lists["part_time"] == "Priya Nair, Sam Rivera"
    assert lists["no_capacity"] == "Theo Grant"
    assert lists["contract_ends"] == "Priya Nair (2026-11-25)"
    assert lists["on_leave"].startswith("Priya Nair (2026-11-20..2026-11-23")
    assert "Theo Grant (2026-11-16..2026-12-04)" in lists["on_leave"]
    assert result["public_holidays"] == [
        {"date": "2026-11-26", "name": "Thanksgiving Day", "people": 2},
        {"date": "2026-11-27", "name": None, "people": 1},
    ]
    # Without hoursByWeekday (an older row), works is the days alone.
    assert rows["Theo Grant"]["works"] == "Mon-Fri"
    totals = result["totals"][0]
    assert (totals["confirmed_h"], totals["tentative_h"]) == (56.0, 8.0)
    assert totals["available_if_tentative_drops_h"] == 16.0
    assert result["weekdays"] == 5


async def test_one_person_by_email_reads_only_their_row(relay):
    relay.legs = {"runn": {"people": [_person("9", "Isaac Moore", "isaac.moore@anomaly.com"),
                                      _person("8", "Ivy Moore", "ivy@anomaly.com")]}}  # fmt: skip
    relay.capacity = [
        _cap("9", "Isaac Moore", "isaac.moore@anomaly.com", 160, 24),
        _cap("8", "Ivy Moore", "ivy@anomaly.com", 160, 24),
    ]
    result = await resourcing_capacity("2026-11-18", "2026-12-24", person="Isaac.Moore@anomaly.com")
    assert [r["person"] for r in result["people"]] == ["Isaac Moore"]
    assert relay.sent("capacity")[0]["id.in"] == "9"


async def test_capacity_off_comes_back_as_an_error_with_its_code(relay):
    relay.capacity = {
        "error": True,
        "status": 503,
        "message": "Company records returned an unexpected error (503)",
        "code": "RESOURCING_CAPACITY_OFF",
    }
    result = await resourcing_capacity("2026-11-23", "2026-11-27")
    assert (result["error"], result["code"]) == (True, "RESOURCING_CAPACITY_OFF")
    assert "resourcing_allocations" in result["hint"]


async def test_a_window_past_190_days_is_refused_without_a_call(relay):
    result = await resourcing_capacity("2027-01-01", "2027-07-31")
    assert result["error"] is True and "190 days" in result["message"]
    assert relay.calls == []
    half_year = await resourcing_capacity("2027-01-01", "2027-06-30")
    assert half_year["days"] == 181 and relay.sent("capacity")[0]["to"] == "2027-06-30"


# ── reading the relay ─────────────────────────────────────────────────────────


async def test_paging_follows_next_offset_and_stops_at_null(relay):
    relay.legs = {"runn": {"people": [_person(str(i), f"P{i}", None) for i in range(2500)]}}
    got = await _get("/relay/resourcing/people", None)
    assert len(got.rows) == 2500 and got.cut is False
    assert [c.get("offset") for c in relay.sent("people")] == [None, "1000", "2000"]


async def test_paging_stops_at_the_page_cap_and_says_so(relay):
    relay.legs = {"runn": {"people": [_person(str(i), f"P{i}", None) for i in range(6000)]}}
    got = await _get("/relay/resourcing/people", None)
    assert len(got.rows) == 5000 and got.cut is True


def test_a_long_in_list_is_split_under_the_relays_limit():
    ids = [f"{70000000 + i}" for i in range(300)]
    parts = _chunks(ids)
    assert len(parts) > 1 and all(len(p) <= MAX_IN_CHARS for p in parts)
    assert ",".join(parts).split(",") == ids


# ── UB's field tiers (gcp-universal-backend#300) ─────────────────────────────


async def test_withheld_columns_are_named_so_the_answer_says_so(relay):
    relay.legs = {"runn": {
        "people": [_person("1", "Ada Lovelace", None)],
        "projects": [{"id": "20", "name": "Nike Holiday", "client": "Nike", "is_archived": False,
                      "is_tentative": False}],
        "assignments": [_assignment("100", "1", "20", "2026-11-01", None)],
    }}  # fmt: skip
    relay.withheld = ["email"]
    result = await resourcing_allocations(project_name="nike")
    assert result["withheld"] == ["email"]
    assert "isn't allowed" in result["withheld_note"]


async def test_nothing_withheld_adds_nothing(relay):
    relay.legs = {"runn": {"people": [], "projects": [], "assignments": []}}
    result = await resourcing_allocations(project_name="nike")
    assert "withheld" not in result


async def test_field_not_permitted_is_said_plainly_and_not_a_failed_source(relay):
    from gub_agent.agents.ask import _counts_as_failure

    refused = {
        "error": True,
        "status": 403,
        "message": "Access denied",
        "code": "FIELD_NOT_PERMITTED",
        "details": {"entity": "resourcing", "fields": ["role"]},
    }
    relay.errors["/relay/resourcing"] = refused
    result = await resourcing_capacity("2026-11-23", "2026-11-27", roles=["Designer"])
    assert result["code"] == "FIELD_NOT_PERMITTED"
    assert result["details"]["fields"] == ["role"]
    assert "not a failure" in result["hint"]
    assert _counts_as_failure("resourcing", result) is False
    assert _counts_as_failure(
        "resourcing", {"error": True, "status": 403, "code": "RESOURCING_NO_GRANT"}
    )


def test_ub_error_details_are_kept():
    import httpx

    from gub_agent.tools._client import _error_dict

    resp = httpx.Response(
        403,
        json={
            "code": "FIELD_NOT_PERMITTED",
            "message": "m",
            "details": {"entity": "resourcing", "fields": ["records"]},
        },  # fmt: skip
        request=httpx.Request("GET", "https://ub.example/relay/resourcing/records"),
    )
    out = _error_dict(resp, "/relay/resourcing/records")
    assert out["code"] == "FIELD_NOT_PERMITTED"
    assert out["details"] == {"entity": "resourcing", "fields": ["records"]}


# ── resourcing_catalog ────────────────────────────────────────────────────────


async def test_the_catalog_is_read_through_ub_and_compacted_for_the_model(relay):
    legs = [{"source": "runn", "rows": 160}, {"source": "float", "rows": 69}]
    relay.catalog = {
        "data": {
            "views": [
                {
                    "view": "people",
                    "description": "Everyone the planner schedules",
                    "legs": legs,
                    "columns": [
                        {
                            "name": "name",
                            "type": "text",
                            "legs": legs,
                            "valuesOmitted": "identifier_or_free_text",
                        },
                        {
                            "name": "role",
                            "type": "text",
                            "description": "Job title",
                            "legs": legs,
                            "values": [
                                {
                                    "value": "Creative Director",
                                    "count": 17,
                                    "legs": ["runn", "float"],
                                },
                                {"value": "Senior Copywriter", "count": 1, "legs": ["float"]},
                            ],
                            "valuesNotShown": 3,
                        },
                        {
                            "name": "skills",
                            "type": "list of text",
                            "legs": [legs[0]],
                            "values": [{"value": "Animation", "count": 1, "legs": ["runn"]}],
                        },
                    ],
                }
            ]
        },
        "meta": {"sources": [{"source": "runn", "asOf": AS_OF["runn"], "contractVersion": 1}]},
        "withheld": ["people.email"],
    }
    result = await resourcing_catalog()
    [people] = result["views"]
    assert people["about"] == "Everyone the planner schedules"
    assert people["rows"] == "runn 160, float 69"
    name, role, skills = people["columns"]
    assert name["values"].startswith("not listed")
    assert role == {
        "column": "role",
        "type": "text",
        "about": "Job title",
        "values": "Creative Director (17); Senior Copywriter (1) [float]",
        "more_values": "3 more: resourcing_catalog(view='people', column='role')",
    }
    assert skills["only_in"] == "runn"
    assert result["sources"][0]["source"] == "runn"
    assert result["withheld"] == ["people.email"]

    await resourcing_catalog(view="People", column="Role")
    assert relay.calls[-1] == ("/relay/resourcing/catalog", {"view": "people", "column": "role"})
    assert (await resourcing_catalog(column="role"))["error"] is True
    relay.errors["/relay/resourcing/catalog"] = {"error": True, "status": 403,
                                                 "code": "RESOURCING_NO_GRANT"}  # fmt: skip
    assert "hint" in await resourcing_catalog()
