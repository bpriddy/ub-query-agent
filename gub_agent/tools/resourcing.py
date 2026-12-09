"""
resourcing.py — staffing and capacity for `/ask`, from resourcing (gub-agent#117).

Tools:
  resourcing_catalog      — the data dictionary: every view and column, what
                            it means and the values it holds, read first to
                            map a fuzzy question onto exact values
  resourcing_allocations  — who is on what, over which dates, for how many
                            hours a day, from the planners' assignments
  resourcing_capacity     — each person's capacity, confirmed, tentative and
                            available hours over a window, by office, role,
                            skill, team or person

Resourcing (UB D45) blends each planner's "leg" (Runn and Float) into curated
views and computes capacity. It is read through UB's relay
(`/relay/resourcing/*`, gcp-universal-backend#301), as the user, so the
"Resourcing reader" grant (`resourcing_reader`) is checked in UB and nowhere
else. The relay answers `{data, meta: {sources: [{source, asOf,
contractVersion}], limit, offset, nextOffset}}`, and takes filters as
`col=v` / `col.<op>=v` (ne, in, gt, gte, lt, lte, contains, is_null), AND
only, each parameter at most once.

These tools do the joins in code (assignments + projects + people; UB's
staff directory for office and job title, which no planner leg holds) so the
model spends one round per staffing question. They never compute capacity:
resourcing does, and its figures are quoted as they come.

Offered only on the `/ask` engine (`config.ASK_CONTRACT`).

The relay's error codes come back as they are (`RESOURCING_NO_GRANT`,
`RESOURCING_CAPACITY_OFF`, …), so the `/ask` turn reports the source as
failed rather than failing the answer.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from ._client import gub_get
from .capacity import (
    MAX_ROWS,
    WEEKDAYS,
    bounded,
    day_names,
    is_error,
    normalize,
    resolve_office,
    to_date,
    ub_directory,
    working_days,
)

RELAY = "/relay/resourcing"
#: The relay's largest page.
PAGE = 1000
#: Pages one read may follow (nextOffset) before it stops and says so.
MAX_PAGES = 5
MAX_ALLOCATIONS = 150
MAX_PROJECT_MATCHES = 5
MAX_NO_RECORD = 25
#: Resourcing computes capacity over at most this many days.
MAX_CAPACITY_DAYS = 190
#: The relay refuses a parameter value longer than 1000 characters, so a long
#: `.in` list is split over several calls.
MAX_IN_CHARS = 900
#: Leave, as opposed to holidays and rostered days off.
LEAVE_TYPES = "time_off,sabbatical,mat_leave"

KeyT = tuple[str, str]  # (source, id): ids are only unique within a leg


# ── reading the relay ─────────────────────────────────────────────────────────


class _Read:
    """Rows of one or more relay reads, the legs that answered, and whether a
    read stopped before its last page."""

    def __init__(self) -> None:
        self.rows: list[dict] = []
        self.sources: dict[str, dict] = {}
        # Columns UB withheld from this user (its field tiers): left out of rows.
        self.withheld: set[str] = set()
        self.cut = False

    def add_withheld(self, withheld: Any) -> None:
        self.withheld.update(str(w) for w in (withheld or []) if isinstance(w, str))

    def add_meta(self, meta: Any) -> None:
        for s in (meta or {}).get("sources") or []:
            if isinstance(s, dict) and s.get("source"):
                self.sources[str(s["source"])] = s

    def merge(self, other: _Read) -> None:
        self.rows.extend(other.rows)
        self.sources.update(other.sources)
        self.withheld |= other.withheld
        self.cut = self.cut or other.cut


async def _get(path: str, tool_context: Any, max_pages: int = MAX_PAGES, **params: Any):
    """Every row of a relay read, following `nextOffset` up to `max_pages`
    pages; an error dict on failure."""
    out = _Read()
    offset = 0
    for _ in range(max_pages):
        page = await gub_get(path, tool_context, limit=PAGE, offset=offset or None, **params)
        if is_error(page):
            return page
        out.add_meta(page.get("meta"))
        out.add_withheld(page.get("withheld"))
        data = page.get("data") or []
        out.rows.extend(r for r in data if isinstance(r, dict))
        nxt = (page.get("meta") or {}).get("nextOffset")
        if nxt is None:
            return out
        offset = int(nxt)
    out.cut = True
    return out


def _chunks(values: list[str]) -> list[str]:
    """Comma-joined `.in` values, each under the relay's length limit."""
    out: list[str] = []
    cur: list[str] = []
    size = 0
    for v in values:
        if cur and size + len(v) + 1 > MAX_IN_CHARS:
            out.append(",".join(cur))
            cur, size = [], 0
        cur.append(v)
        size += len(v) + 1
    if cur:
        out.append(",".join(cur))
    return out


async def _get_in(
    path: str, column: str, values: list[str], tool_context: Any, **params: Any
) -> _Read | dict:
    """Rows whose `column` is one of `values`: one read per chunk, merged."""
    wanted = sorted({v for v in values if v and "," not in v})
    out = _Read()
    if not wanted:
        return out
    got = await bounded(
        [
            lambda c=c: _get(path, tool_context, **{f"{column}.in": c}, **params)
            for c in _chunks(wanted)
        ]
    )
    for g in got:
        if is_error(g):
            return g
        out.merge(g)
    return out


def _key(row: dict, column: str = "id") -> KeyT:
    return (str(row.get("source") or ""), str(row.get(column) or ""))


def _sources(*reads: _Read) -> list[dict]:
    """Each leg that answered and how fresh it is, for the answer to cite."""
    merged: dict[str, dict] = {}
    for r in reads:
        merged.update(r.sources)
    return [
        {"source": s, "as_of": m.get("asOf"), "contract_version": m.get("contractVersion")}
        for s, m in sorted(merged.items())
    ]


def _withheld(*reads: Any) -> dict:
    """The columns UB withheld from this user, for the answer to say so; empty
    (and left out) when nothing was."""
    fields = sorted(set().union(*(r.withheld for r in reads if isinstance(r, _Read))))
    if not fields:
        return {}
    return {
        "withheld": fields,
        "withheld_note": "The user isn't allowed to see these fields. Say so plainly; "
        "don't present them as missing or unknown.",
    }


def _with_hint(err: dict) -> dict:
    """The relay's error as is, with what it means for the answer."""
    hints = {
        "RESOURCING_NO_GRANT": 'The user lacks UB\'s "Resourcing reader" grant.',
        "RESOURCING_CAPACITY_OFF": "Resourcing does not serve capacity yet in this "
        "environment. Say capacity could not be read; resourcing_allocations still works.",
        "RESOURCING_NOT_CONFIGURED": "Resourcing is not configured in this environment.",
        "RESOURCING_BAD_QUERY": "Resourcing refused the query's filters.",
        "RESOURCING_UPSTREAM_ERROR": "Resourcing could not be read.",
        "FIELD_NOT_PERMITTED": "The user isn't allowed to see what this asked for "
        "(UB's field tiers): say so plainly. It is not missing data and not a failure.",
    }
    hint = hints.get(str(err.get("code")))
    return {**err, "hint": hint} if hint else err


def _stem(term: str) -> str:
    """A text filter that matches the forms of a role or team word:
    "strategy" → "strateg" (Strategist), "art director" → "art direct"
    (Art Direction). Resourcing's `.contains` is case-insensitive."""
    words = term.strip().split()
    if not words:
        return term.strip()
    last = words[-1]
    for suffix in ("ists", "ers", "ors", "ion", "ist", "ing", "er", "or", "y", "s"):
        if last.lower().endswith(suffix) and len(last) - len(suffix) >= 4:
            last = last[: -len(suffix)]
            break
    return " ".join([*words[:-1], last])


def _spelled(email: str) -> str:
    """jane.park@anomaly.com → "jane park"."""
    return normalize(email.split("@", 1)[0].replace(".", " ").replace("_", " "))


async def _find_people(person: str, tool_context: Any, **params: Any) -> tuple[_Read | dict, str]:
    """People by email, else by the name the email spells (one match only),
    else, for a name, by name. Returns the read and how it matched."""
    wanted = person.strip()
    if "@" in wanted:
        got = await _get(f"{RELAY}/people", tool_context, email=wanted.lower(), **params)
        if is_error(got) or got.rows:
            return got, "email"
        name = _spelled(wanted)
        if not name:
            return got, ""
        by_name = await _get(f"{RELAY}/people", tool_context, **{"name.contains": name}, **params)
        if is_error(by_name):
            return by_name, ""
        by_name.rows = [p for p in by_name.rows if normalize(p.get("name")) == name]
        if len({_key(p) for p in by_name.rows}) == 1:
            return by_name, "name"
        by_name.rows = []
        return by_name, ""
    got = await _get(f"{RELAY}/people", tool_context, **{"name.contains": wanted}, **params)
    return got, "name"


# ── resourcing_allocations ────────────────────────────────────────────────────


def _pattern(rows: list[dict]):
    """A person's contracted minutes on a day, from their working patterns."""
    dated = sorted(rows, key=lambda r: r.get("start_date") or "")

    def minutes(day: date) -> float:
        for r in reversed(dated):
            s, e = to_date(r.get("start_date")), to_date(r.get("end_date"))
            if (s is None or s <= day) and (e is None or day <= e):
                by_day = r.get("minutes_by_weekday")
                if isinstance(by_day, dict):
                    return float(by_day.get(WEEKDAYS[day.weekday()]) or 0)
                return float(r.get("minutes_per_day") or 0) if day.weekday() < 5 else 0
        return 0

    return minutes


async def resourcing_allocations(
    person_email: str | None = None,
    project_name: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    tool_context: Any = None,
) -> dict:
    """
    Look up staffing allocations in resourcing (the resource planners: Runn
    and Float): who is assigned to which project, over which dates, for how
    many hours a day, and whether that work is confirmed or tentative.

    Use this for who is staffed on a project, what a person is on, or every
    booking in a date range. Give a person's email (from UB's staff records),
    a project's name, a date range, or any mix. For who is FREE, over
    capacity, or how booked a team or office is, use `resourcing_capacity`.

    Examples:
    - "who is allocated to the Nike holiday project?" → project_name="Nike holiday"
    - "what is ada@anomaly.com on next month?" → person_email="ada@anomaly.com",
      start_date="2026-12-01", end_date="2026-12-31"
    - "which projects have open placeholder roles in December?" →
      start_date="2026-12-01", end_date="2026-12-31"

    Args:
        person_email: The person's work email, exactly as in UB's staff record
        project_name: All or part of the project's name (case-insensitive)
        start_date: Only allocations ending on or after this date (YYYY-MM-DD);
            open-ended allocations always count
        end_date: Only allocations starting on or before this date (YYYY-MM-DD)

    Returns:
        dict with 'allocations' (person, email, project, client, start_date,
        end_date (null = open-ended), hours_per_day, billable, status
        "confirmed"/"tentative", placeholder, role, works = the person's
        working days, source = the planner); for a person, their 'leave';
        for a project, a 'summary' (people on it and their summed hours a day
        on start_date, else today); and 'sources', each planner with its
        'as_of' (when resourcing last read it): cite it. A placeholder row is
        an unfilled role, not a person. When a project name matches several
        projects, 'projects' lists them and nothing else: ask the user which
        one. A person with no record comes back with a note saying so: that
        is not the same as free. An 'error' dict when resourcing can't be
        read, with its 'code' (RESOURCING_NO_GRANT means the user lacks the
        Resourcing reader grant).
    """
    if not person_email and not project_name and not start_date and not end_date:
        return {
            "error": True,
            "status": 400,
            "message": "Give a person_email, a project_name, a date range, or a mix.",
        }
    for value in (start_date, end_date):
        if value is not None and to_date(value) is None:
            return {"error": True, "status": 400, "message": "Dates must be YYYY-MM-DD."}

    notes: list[str] = []
    reads: list[_Read] = []
    filters: dict[str, Any] = {}
    people_by_key: dict[KeyT, dict] = {}
    person_keys: set[KeyT] | None = None
    project_keys: set[KeyT] | None = None
    projects_by_key: dict[KeyT, dict] = {}

    if person_email:
        found, how = await _find_people(person_email, tool_context)
        if is_error(found):
            return _with_hint(found)
        reads.append(found)
        if not found.rows:
            return {
                "allocations": [],
                "note": f"Resourcing has no person with the email {person_email}. Their time is "
                "not planned there: do not call them free or unbooked; say they have no record.",
                "sources": _sources(found),
                **_withheld(found),
            }
        if how == "name":
            p = found.rows[0]
            notes.append(
                f"Matched {person_email} to {p.get('name')} by name: the planner holds "
                f"{'no email' if not p.get('email') else 'a different email (' + p['email'] + ')'}."
            )
        person_keys = {_key(p) for p in found.rows}
        people_by_key.update({_key(p): p for p in found.rows})
        filters["person_id.in"] = ",".join(sorted({k[1] for k in person_keys}))

    if project_name:
        found = await _get(
            f"{RELAY}/projects", tool_context, **{"name.contains": project_name.strip()}
        )
        if is_error(found):
            return _with_hint(found)
        reads.append(found)
        wanted = project_name.strip().lower()
        matches = found.rows
        exact = [p for p in matches if (p.get("name") or "").strip().lower() == wanted]
        if exact:
            matches = exact
        names = sorted({(p.get("name") or "").strip() for p in matches})
        if not matches:
            return {
                "allocations": [],
                "note": f"Resourcing has no project named like {project_name!r}.",
                "sources": _sources(found),
                **_withheld(found),
            }
        if len(names) > 1:
            return {
                "projects": [
                    {
                        "name": p.get("name"),
                        "client": p.get("client"),
                        "archived": p.get("is_archived"),
                        "source": p.get("source"),
                    }
                    for p in matches[:MAX_PROJECT_MATCHES]
                ],  # fmt: skip
                "note": "Several projects match; ask the user which one.",
                "sources": _sources(found),
                **_withheld(found),
            }
        # One name, possibly in more than one planner.
        project_keys = {_key(p) for p in matches}
        projects_by_key.update({_key(p): p for p in matches})
        filters["project_id.in"] = ",".join(sorted({k[1] for k in project_keys}))

    if end_date:
        filters["start_date.lte"] = end_date
    path = f"{RELAY}/assignments"
    if start_date:
        # Filters are AND only: the allocations overlapping the range are the
        # ones ending after its start plus the open-ended ones, read apart.
        got = await bounded(
            [
                lambda: _get(path, tool_context, **filters, **{"end_date.gte": start_date}),
                lambda: _get(path, tool_context, **filters, **{"end_date.is_null": "true"}),
            ]
        )
        for g in got:
            if is_error(g):
                return _with_hint(g)
        assignments = got[0]
        assignments.merge(got[1])
    else:
        assignments = await _get(path, tool_context, **filters)
        if is_error(assignments):
            return _with_hint(assignments)
    reads.append(assignments)

    # The id filters cross legs (ids are per leg): keep the legs' own rows.
    seen: set[KeyT] = set()
    rows = []
    for a in assignments.rows:
        k = _key(a)
        if k in seen:
            continue
        seen.add(k)
        src = str(a.get("source") or "")
        if person_keys is not None and (src, str(a.get("person_id"))) not in person_keys:
            continue
        if project_keys is not None and (src, str(a.get("project_id"))) not in project_keys:
            continue
        rows.append(a)
    rows.sort(key=lambda a: (a.get("start_date") or "", str(a.get("project_id")), _key(a)))
    shown = rows[:MAX_ALLOCATIONS]

    # Names for the rows shown, and working days for their people.
    need_people = sorted(
        {
            str(a.get("person_id"))
            for a in shown
            if not a.get("is_placeholder") and _key(a, "person_id") not in people_by_key
        }
    )
    need_projects = sorted(
        {str(a.get("project_id")) for a in shown if _key(a, "project_id") not in projects_by_key}
    )
    person_ids = sorted({str(a.get("person_id")) for a in shown if not a.get("is_placeholder")})
    calls = [
        lambda: _get_in(f"{RELAY}/people", "id", need_people, tool_context),
        lambda: _get_in(f"{RELAY}/projects", "id", need_projects, tool_context),
        lambda: _get_in(f"{RELAY}/working_patterns", "person_id", person_ids, tool_context),
    ]
    if person_keys is not None:
        # A person's leave answers "when is X back?" and "is X off?".
        leave_from = start_date or date.today().isoformat()
        leave_params = {"end_date.gte": leave_from, "type.in": LEAVE_TYPES}
        if end_date:
            leave_params["start_date.lte"] = end_date
        ids = sorted({k[1] for k in person_keys})
        calls.append(
            lambda: _get_in(f"{RELAY}/time_off", "person_id", ids, tool_context, **leave_params)
        )
    extra = await bounded(calls)
    for got in extra[:2]:
        if is_error(got):
            return _with_hint(got)
        reads.append(got)
    people_by_key.update({_key(p): p for p in extra[0].rows})
    projects_by_key.update({_key(p): p for p in extra[1].rows})
    patterns: dict[KeyT, list[dict]] = {}
    if is_error(extra[2]):
        notes.append("Working days could not be read from resourcing.")
    else:
        for w in extra[2].rows:
            patterns.setdefault(_key(w, "person_id"), []).append(w)
    around = to_date(start_date) or date.today()

    allocations = []
    for a in shown:
        pk = _key(a, "person_id")
        who = people_by_key.get(pk) or {}
        what = projects_by_key.get(_key(a, "project_id")) or {}
        minutes = a.get("minutes_per_day")
        placeholder = bool(a.get("is_placeholder"))
        row: dict[str, Any] = {
            "person": who.get("name") or ("placeholder" if placeholder else None),
            "email": who.get("email"),
            "project": what.get("name"),
            "client": what.get("client"),
            "start_date": a.get("start_date"),
            "end_date": a.get("end_date"),
            "hours_per_day": round(minutes / 60, 2) if isinstance(minutes, (int, float)) else None,
            "billable": a.get("is_billable"),
            "status": "tentative" if what.get("is_tentative") else "confirmed",
            "role": a.get("role"),
            "source": a.get("source"),
        }
        if a.get("end_date") is None:
            row["open_ended"] = True
        if placeholder:
            row["placeholder"] = True
        elif pk in patterns:
            row["works"] = working_days(_pattern(patterns[pk]), around)
        allocations.append(row)

    out: dict[str, Any] = {"count": len(rows), "allocations": allocations}
    if person_keys is not None:
        leave = extra[3]
        if is_error(leave):
            notes.append("Leave could not be read from resourcing.")
        else:
            name = next(iter(people_by_key[k].get("name") for k in person_keys), None)
            out["leave"] = [
                {"person": name, "start_date": t.get("start_date"), "end_date": t.get("end_date"),
                 "type": t.get("type"), "whole_days": t.get("minutes_per_day") is None}
                for t in sorted(leave.rows, key=lambda t: t.get("start_date") or "")
                if (str(t.get("source")), str(t.get("person_id"))) in person_keys
            ] or [{"person": name, "leave": "none booked"}]  # fmt: skip
    if project_keys is not None:
        # "how many people are on X, and how many hours a day?" on the day
        # asked about (start_date, else today): summed here.
        on = to_date(start_date) or date.today()
        live = [
            a
            for a in allocations
            if (to_date(a["start_date"]) or date.min) <= on <= (to_date(a["end_date"]) or date.max)
        ]
        people_on = {a["person"] for a in live if not a.get("placeholder")}
        out["summary"] = [
            {
                "on_date": on.isoformat(),
                "people": len(people_on),
                "hours_per_day": round(sum(a["hours_per_day"] or 0 for a in live), 2),
                "open_placeholder_roles": sum(1 for a in live if a.get("placeholder")),
            }
        ]
    if len(rows) > MAX_ALLOCATIONS or assignments.cut:
        notes.append("More allocations exist than are listed; narrow the dates or the filter.")
    out["sources"] = _sources(*reads)
    out.update(_withheld(*reads))
    if notes:
        out["notes"] = notes
    return out


# ── resourcing_capacity ───────────────────────────────────────────────────────


def _hours(value: Any) -> float:
    return float(value) if isinstance(value, (int, float)) else 0.0


def _norm(value: Any) -> str:
    """A label as compared: case and spacing ignored, nothing else."""
    return " ".join(value.split()).lower() if isinstance(value, str) else ""


def _exact(values: list[str] | None) -> set[str]:
    """The labels asked for (`roles`, `teams`), as compared."""
    return {_norm(v) for v in values or [] if _norm(v)}


def _leave_text(leave: Any) -> str:
    """Resourcing's leave spans in words: "2026-12-21..2027-01-04;
    2026-11-23 sabbatical (4h/day)". Rostered days off are not leave."""
    parts = []
    for t in leave if isinstance(leave, list) else []:
        if not isinstance(t, dict) or t.get("type") == "rostered_off":
            continue
        s, e = t.get("startDate"), t.get("endDate")
        text = str(s) if not e or e == s else f"{s}..{e}"
        if t.get("type") and t["type"] != "time_off":
            text += f" {t['type']}"
        per_day = t.get("hoursPerDay")
        if isinstance(per_day, (int, float)):
            text += f" ({per_day:g}h/day)"
        parts.append(text)
    return "; ".join(parts)


def _projects_text(projects: Any) -> str:
    """Hours per project, largest first, tentative work marked, as the old
    Runn rows had them: "Vela Motors - EV Launch 16h; Solace Pitch (TENTATIVE) 8h"."""
    rows = [p for p in projects if isinstance(p, dict)] if isinstance(projects, list) else []
    rows.sort(key=lambda p: -_hours(p.get("hours")))
    return "; ".join(
        f"{p.get('project') or 'unnamed project'}{' (TENTATIVE)' if p.get('tentative') else ''} "
        f"{_hours(p.get('hours')):g}h"
        for p in rows
        if _hours(p.get("hours")) > 0
    )


def _holidays(c: dict) -> list[tuple[str, str | None]]:
    """A row's public holidays in the window, (date, name), by date: names
    from `holidayDetails` where the leg has them, else the bare `holidays`."""
    named: dict[str, str | None] = {}
    for h in c.get("holidayDetails") or []:
        if isinstance(h, dict) and to_date(h.get("date")):
            named[str(h["date"])[:10]] = h.get("name") or None
    for h in c.get("holidays") or []:
        if to_date(h):
            named.setdefault(str(h)[:10], None)
    return sorted(named.items())


def _capacity_row(c: dict, s: date, e: date) -> dict[str, Any]:
    """One person's capacity row: flat scalars only (the evidence index keeps
    a row's scalar fields and nothing nested, and the answer is cited
    against it)."""
    cap, alloc = _hours(c.get("capacityHours")), _hours(c.get("allocatedHours"))
    row: dict[str, Any] = {
        "person": c.get("name"),
        "email": c.get("email"),
        "role": c.get("role"),
        "capacity_h": cap,
        "allocated_h": alloc,
        "confirmed_h": _hours(c.get("confirmedHours")),
        "tentative_h": _hours(c.get("tentativeHours")),
        "available_h": _hours(c.get("availableHours")),
        "available_if_tentative_drops_h": _hours(c.get("availableIfTentativeDropsHours")),
        "utilization_pct": c.get("utilizationPercent"),
        "time_off_h": _hours(c.get("timeOffHours")),
        "source": c.get("source"),
    }
    if c.get("region"):
        row["region"] = c.get("region")
    by_day = c.get("hoursByWeekday")
    worked = c.get("workingDays")
    if isinstance(by_day, dict) and by_day:
        # "Mon-Thu 8h", as the old Runn rows said it.
        row["works"] = working_days(lambda d: 60 * _hours(by_day.get(WEEKDAYS[d.weekday()])), s)
    elif isinstance(worked, list):
        row["works"] = day_names([WEEKDAYS.index(d) for d in worked if d in WEEKDAYS])
    if c.get("team"):
        row["team"] = c.get("team")
    leave = _leave_text(c.get("leave"))
    if leave:
        row["leave"] = leave
    holidays = _holidays(c)
    if holidays:
        # "2026-11-26 Thanksgiving Day; 2026-11-27 holiday", as the old rows had it.
        row["holidays"] = "; ".join(f"{d} {n or 'holiday'}" for d, n in holidays)
    ends = to_date(c.get("contractEnds"))
    if ends:
        row["contract_ends"] = ends.isoformat()
    projects = _projects_text(c.get("projects"))
    if projects:
        row["projects"] = projects

    flags = []
    if cap > 0 and alloc > cap:
        flags.append("over_capacity")
    if cap == 0:
        if leave:
            flags.append("on_leave_whole_window")
        elif _hours(c.get("timeOffHours")) > 0:
            flags.append("off_whole_window")
        else:
            flags.append("not_working_in_window")
    if c.get("partTime"):
        flags.append("part_time")
    if ends and s <= ends < e:
        flags.append("contract_ends_in_window")
    elif ends and ends >= e:
        flags.append("contract_ends_soon_after_window")
    if flags:
        row["flags"] = ", ".join(flags)
    return row


def _names(rows: list[dict], keep: Any, label: Any = None) -> str:
    return (
        ", ".join(
            f"{r['person']} ({label(r)})" if label else str(r["person"]) for r in rows if keep(r)
        )
        or "nobody"
    )


async def resourcing_capacity(
    start: str,
    end: str,
    office: str | None = None,
    roles: list[str] | None = None,
    skill: str | None = None,
    teams: list[str] | None = None,
    person: str | None = None,
    tool_context: Any = None,
) -> dict:
    """
    How much time people have over a date range, from resourcing (the
    resource planners: Runn and Float), which computes it: each person's
    capacity (their working pattern, less leave and public holidays), their
    confirmed and tentative hours, available hours (and available if the
    tentative work fell through), utilization, with totals.

    Use this for: who is free or available, who has capacity, who is over
    capacity or underbooked, who is on the bench, how booked or utilized a
    team or office is, who is part-time, who is off or on leave in a period,
    whose contract ends, and who could cover for someone. One call covers
    everyone; filter by office, roles, skill, teams or person as the question
    says.

    `roles` and `teams` are EXACT values, as resourcing holds them: take them
    from `resourcing_catalog` (people.role, people.team), every value the
    question means. A word the user said ("creatives") is not a value: never
    pass it here unread.

    Examples:
    - "who's free for art direction in LA next week?" → resourcing_catalog
      first, then start="2026-11-23", end="2026-11-27", office="LA",
      roles=["Art Director", "Senior Art Director", "Associate Art Director"]
    - "how booked is the strategy team in Q1?" → start="2027-01-01",
      end="2027-03-31", teams=["Strategy"]
    - "who has motion design skills and is free next week?" →
      skill="motion design", start/end the week

    Args:
        start: First day of the window (YYYY-MM-DD)
        end: Last day of the window (YYYY-MM-DD), at most 190 days on
        office: A UB office as the user said it ("LA", "New York", "London").
            A person's planner `region` (a UB office name) decides it; for
            people with no region yet, UB's staff directory, joined on
            email, then on name
        roles: Exact planner roles from resourcing_catalog (people.role):
            a person matches when their planner role is one of them or, with
            no planner role and an office given, their UB job title is
        skill: A planner skill ("motion design")
        teams: Exact planner teams from resourcing_catalog (people.team)
        person: One person, by work email or name, for a question about them
            alone ("is Isaac overbooked before Christmas?")

    Returns:
        dict with 'start', 'end', 'days', 'weekdays' (Mon-Fri days in the
        window), 'public_holidays' in it, 'filters', 'totals' (one row:
        people, capacity_h, allocated_h, confirmed_h, tentative_h,
        available_h, available_if_tentative_drops_h, time_off_h,
        utilization_pct, confirmed_pct, over_capacity count), 'lists'
        (on_leave, over_capacity, nothing_booked, part_time, no_capacity,
        contract_ends: every name, whole) and 'people', one row each, most
        available first: capacity_h, allocated_h, confirmed_h, tentative_h,
        available_h, available_if_tentative_drops_h, utilization_pct,
        time_off_h, works (their working days), leave, holidays,
        contract_ends, projects (hours each, tentative marked), team, role,
        role_from "ub_title" when only the UB job title matched the roles, and
        flags (over_capacity, part_time, on_leave_whole_window,
        contract_ends_in_window, ...); and 'sources', each planner with its
        'as_of' (when resourcing last read it): cite it. 'no_record' lists UB
        staff in scope with no planner record (they are NOT free).
        'warnings' says who was matched by name or could not be placed. An
        'error' dict when resourcing or UB can't be read, with its 'code'
        (RESOURCING_CAPACITY_OFF: resourcing does not serve capacity yet).
    """
    s, e = to_date(start), to_date(end)
    if not s or not e or len(start) != 10 or len(end) != 10:
        return {"error": True, "status": 400, "message": "Give start and end as YYYY-MM-DD."}
    if e < s:
        return {"error": True, "status": 400, "message": "end is before start."}
    days = (e - s).days + 1
    if days > MAX_CAPACITY_DAYS:
        return {
            "error": True,
            "status": 400,
            "message": f"The window is longer than {MAX_CAPACITY_DAYS} days; ask for a shorter "
            "one, or split it.",
        }

    office_rec, err = await resolve_office(office, tool_context)
    if err is not None:
        return err

    # People filters the relay applies, the same for the people view and for
    # capacity. Role is matched in code when it can fall back to UB's job
    # title, so it is a relay filter only when nothing else needs the roster.
    people_filter: dict[str, str] = {}
    shown_filters: dict[str, str] = {}
    role_set, team_set = _exact(roles), _exact(teams)
    if team_set:
        shown_filters["teams"] = ", ".join(sorted(teams or []))
    if skill:
        people_filter["skills.contains"] = _stem(skill)
        shown_filters["skill"] = f"skills contain {_stem(skill)!r}"
    if role_set:
        shown_filters["roles"] = ", ".join(sorted(roles or []))
    if office_rec is not None:
        shown_filters["office"] = office_rec.get("name")

    warnings: list[str] = []
    reads: list[_Read] = []
    path = f"{RELAY}/capacity"
    window = {"from": s.isoformat(), "to": e.isoformat()}
    no_record: list[dict] = []
    # Per person: how they were matched to UB staff, and whether only their
    # UB title (not the planner's role) answered to the role.
    match_how: dict[KeyT, str] = {}
    by_title: set[KeyT] = set()

    if person:
        found, how = await _find_people(person, tool_context, **people_filter)
        if is_error(found):
            return _with_hint(found)
        reads.append(found)
        if not found.rows:
            return {
                "people": [],
                "note": f"Resourcing has no person matching {person!r}. Their time is not "
                "planned there: do not call them free; say they have no record.",
                "sources": _sources(found),
                **_withheld(found),
            }
        if how == "name" and "@" in person:
            warnings.append(f"Matched {person} by the name it spells; the planner's email differs.")
        shown_filters["person"] = person
        candidates: list[dict] | None = found.rows
    else:
        candidates = None

    # Who is in scope is worked out here, from the roster, when an office
    # needs UB's staff; else the relay filters capacity itself, and roles and
    # teams are matched on its rows below.
    wanted_keys: set[KeyT] | None = None
    if office_rec is not None:
        directory = await ub_directory(tool_context, office_rec)
        if is_error(directory):
            return directory
        if directory.truncated:
            warnings.append("UB's staff list was cut short; some of the office may be missing.")
        staff: list[dict] = directory.staff
        if candidates is None:
            roster = await _get(
                f"{RELAY}/people", tool_context, is_archived="false", **people_filter
            )
            if is_error(roster):
                return _with_hint(roster)
            reads.append(roster)
            if roster.cut:
                warnings.append("The planner's people list was cut short; answers may be short.")
            candidates = roster.rows

        staff_by_email = {
            (st.get("email") or "").strip().lower(): st for st in staff if st.get("email")
        }
        staff_by_name: dict[str, list[dict]] = {}
        for st in staff:
            staff_by_name.setdefault(normalize(st.get("fullName")), []).append(st)
        matched_staff: set[Any] = set()
        no_email_unplaced = 0
        name_matched: list[str] = []
        wanted_keys = set()
        for p in candidates:
            k = _key(p)
            st = staff_by_email.get((p.get("email") or "").strip().lower())
            how = "ub_email"
            if st is None:
                same = staff_by_name.get(normalize(p.get("name")), [])
                st, how = (same[0], "ub_name_match") if len(same) == 1 else (None, "")
            if st is not None:
                matched_staff.add(st.get("id"))
            if p.get("region"):
                # The planner's own region (a UB office name) is the truth;
                # UB's directory is only the fallback for people without one.
                if _norm(p.get("region")) != _norm(office_rec.get("name")):
                    continue
                how = "region"
            elif st is None:
                if not p.get("email"):
                    no_email_unplaced += 1
                continue
            if team_set and _norm(p.get("team")) not in team_set:
                continue
            if role_set and _norm(p.get("role")) not in role_set:
                # No planner role: their UB job title, when it is one of them.
                if p.get("role") or st is None or _norm(st.get("title")) not in role_set:
                    continue
                by_title.add(k)
            wanted_keys.add(k)
            # A name match is said where it decided something: the office.
            if how != "region" and st is not None:
                match_how[k] = how
                if how == "ub_name_match":
                    name_matched.append(p.get("name") or "")
        if name_matched:
            warnings.append(
                "Matched to UB by name, not email (no email in the planner, or a different "
                f"one): {', '.join(sorted(name_matched))}."
            )
        if no_email_unplaced:
            warnings.append(
                f"{no_email_unplaced} people in the planner have no email and no name match in "
                f"UB's {office_rec.get('name')} staff, so they could not be matched to an office "
                "and are left out; some may work there."
            )
        if not team_set and not skill and not person:
            for st in staff:
                if st.get("id") in matched_staff:
                    continue
                if role_set and _norm(st.get("title")) not in role_set:
                    continue
                entry = {"person": st.get("fullName"), "email": st.get("email"),
                         "title": st.get("title")}  # fmt: skip
                if st.get("officeName"):
                    entry["office"] = st.get("officeName")
                no_record.append(entry)
    elif candidates is not None:
        wanted_keys = {_key(p) for p in candidates}

    if wanted_keys is None:
        capacity = await _get(path, tool_context, max_pages=1, **window, **people_filter)
    elif not wanted_keys:
        capacity = _Read()
    else:
        capacity = await _get_in(
            path, "id", sorted({k[1] for k in wanted_keys}), tool_context, **window,
            **people_filter,
        )  # fmt: skip
    if is_error(capacity):
        return _with_hint(capacity)
    reads.append(capacity)

    rows: list[dict] = []
    seen: set[KeyT] = set()
    no_role = 0
    for c in capacity.rows:
        k = (str(c.get("source") or ""), str(c.get("personId") or ""))
        if k in seen or (wanted_keys is not None and k not in wanted_keys):
            continue
        if office_rec is None and not person:
            if team_set and _norm(c.get("team")) not in team_set:
                continue
            if role_set and _norm(c.get("role")) not in role_set:
                if not c.get("role"):
                    no_role += 1
                continue
        seen.add(k)
        row = _capacity_row(c, s, e)
        if office_rec is not None:
            row["office"] = office_rec.get("name")
            if match_how.get(k) == "ub_name_match":
                row["office_from"] = "ub_name_match"
        if k in by_title:
            row["role_from"] = "ub_title"
        rows.append(row)

    rows.sort(key=lambda r: (-r["available_h"], r["person"] or ""))

    def total(field: str) -> float:
        return round(sum(r[field] for r in rows), 1)

    cap_sum, alloc_sum, conf_sum = total("capacity_h"), total("allocated_h"), total("confirmed_h")
    # Each holiday date once: its name where any row has one, and how many
    # of the people listed it falls on.
    holidays: dict[str, list] = {}
    for c in capacity.rows:
        if (str(c.get("source") or ""), str(c.get("personId") or "")) in seen:
            for d, name in _holidays(c):
                entry = holidays.setdefault(d, [None, 0])
                entry[0] = entry[0] or name
                entry[1] += 1

    def flagged(flag: str):
        return lambda r: flag in r.get("flags", "")

    out: dict[str, Any] = {
        "start": s.isoformat(),
        "end": e.isoformat(),
        "days": days,
        "weekdays": sum(1 for i in range(days) if (s + timedelta(days=i)).weekday() < 5),
        # Already out of capacity; listed because they explain it.
        "public_holidays": [
            {"date": d, "name": name, "people": n} for d, (name, n) in sorted(holidays.items())
        ],
        "filters": shown_filters,
        # A one-row list, so the totals are a citable evidence row.
        "totals": [
            {
                "people": len(rows),
                "capacity_h": cap_sum,
                "allocated_h": alloc_sum,
                "confirmed_h": conf_sum,
                "tentative_h": total("tentative_h"),
                "available_h": total("available_h"),
                "available_if_tentative_drops_h": total("available_if_tentative_drops_h"),
                "time_off_h": total("time_off_h"),
                "utilization_pct": round(100 * alloc_sum / cap_sum) if cap_sum else None,
                "confirmed_pct": round(100 * conf_sum / cap_sum) if cap_sum else None,
                "over_capacity": sum(1 for r in rows if flagged("over_capacity")(r)),
            }
        ],
        # The lists questions most often want whole, never cut by the row cap.
        "lists": [
            {
                "on_leave": _names(rows, lambda r: "leave" in r, lambda r: r["leave"]),
                "over_capacity": _names(rows, flagged("over_capacity")),
                "nothing_booked": _names(
                    rows, lambda r: r["capacity_h"] > 0 and r["allocated_h"] == 0
                ),
                "part_time": _names(rows, flagged("part_time")),
                "no_capacity": _names(rows, lambda r: r["capacity_h"] == 0),
                "contract_ends": _names(
                    rows, lambda r: "contract_ends" in r, lambda r: r["contract_ends"]
                ),
            }
        ],
        "people": rows[:MAX_ROWS],
        "sources": _sources(*reads),
        **_withheld(*reads),
    }
    if len(rows) > MAX_ROWS:
        out["people_not_listed"] = len(rows) - MAX_ROWS
    if no_record:
        out["no_record"] = {
            "count": len(no_record),
            "note": "In UB but with no planner record: their time is not planned, so they are "
            "NOT free and not in the totals. Say so; never call them available.",
            "people": no_record[:MAX_NO_RECORD],
        }
    title_only = sorted(r["person"] or "" for r in rows if r.get("role_from") == "ub_title")
    if title_only:
        warnings.append(
            "Matched the role on UB's job title, not the planner's role "
            f"(role_from: ub_title): {', '.join(title_only)}."
        )
    if skill and not rows and not person:
        warnings.append(
            f"No one in the planners has a skill like {skill!r}. Skills are the planners' own "
            "(few are recorded); try roles instead."
        )
    if role_set and no_role:
        warnings.append(
            f"{no_role} people in the planners have no role recorded, so they could not be "
            "matched to the roles; some may be among them."
        )
    if (role_set or team_set) and not rows and not person:
        warnings.append(
            "No one holds those exact roles or teams. Check them against resourcing_catalog's "
            "values; they must be written as it lists them."
        )
    if capacity.cut:
        warnings.append("Resourcing returned more people than one call reads; totals may be short.")
    if warnings:
        out["warnings"] = warnings
    return out


# ── resourcing_catalog ────────────────────────────────────────────────────────


def _catalog_column(c: dict, view: str, legs: list[str]) -> dict[str, Any]:
    """One column for the model: what it means and what it holds, compact."""
    out: dict[str, Any] = {"column": c.get("name"), "type": c.get("type")}
    if c.get("description"):
        out["about"] = c["description"]
    col_legs = [str(leg.get("source")) for leg in c.get("legs") or [] if isinstance(leg, dict)]
    if col_legs and sorted(col_legs) != sorted(legs):
        out["only_in"] = ", ".join(col_legs)
    values = c.get("values")
    if isinstance(values, list) and values:
        out["values"] = "; ".join(
            f"{v.get('value')} ({v.get('count')})"
            + (
                ""
                if sorted(v.get("legs") or []) == sorted(col_legs)
                else f" [{', '.join(v.get('legs') or [])}]"
            )
            for v in values
            if isinstance(v, dict)
        )
        if c.get("valuesNotShown"):
            again = f"resourcing_catalog(view={view!r}, column={c.get('name')!r})"
            out["more_values"] = f"{c['valuesNotShown']} more: {again}"
    elif c.get("valuesOmitted"):
        out["values"] = "not listed (an identifier or free text): filter it with a query"
    rng = c.get("range")
    if isinstance(rng, dict) and rng.get("min") is not None:
        out["range"] = f"{rng.get('min')} .. {rng.get('max')}"
    return out


async def resourcing_catalog(
    view: str | None = None,
    column: str | None = None,
    tool_context: Any = None,
) -> dict:
    """
    What resourcing holds, before you query it: every view of the planners
    (Runn and Float) and every column, what it means, and the values actually
    in it with how many rows have each (roles, teams, tags, clients, leave
    types, holiday names; dates and numbers as a range). Archived people are
    not counted.

    Call this FIRST for any staffing question that names a kind of person,
    work or time off in the user's own words ("creatives", "designers",
    "anyone senior", "off sick", "pitch work", "the Chevy team"): read the
    values, choose every one the question means, and pass them exactly to
    `resourcing_capacity` (`roles`, `teams`) or use them in your reading of
    `resourcing_allocations`. Say in the answer which values you counted
    ("creatives: Creative Director, Senior Creative, Senior Copywriter, …").
    Judge by meaning, not spelling: a Senior Copywriter is a creative; a
    Head of Design is a designer.

    Args:
        view: One view only ("people", "time_off", …): optional
        column: With `view`, one column with ALL its values, when the overview
            says there are more ("more_values")

    Returns:
        dict with 'views': each with 'view', 'about', 'rows' per planner and
        'columns' (column, type, about, values "Senior Creative (9); …",
        'only_in' when one planner has it, 'range', 'more_values'), and
        'sources' (each planner's as_of). An 'error' dict when resourcing or
        UB can't be read, with its 'code' and a 'hint'.
    """
    params: dict[str, str] = {}
    if view:
        params["view"] = view.strip().lower()
    if column:
        if not view:
            return {"error": True, "status": 400, "message": "Give `view` with `column`."}
        params["column"] = column.strip().lower()
    got = await gub_get(f"{RELAY}/catalog", tool_context, **params)
    if is_error(got):
        return _with_hint(got)
    read = _Read()
    read.add_meta(got.get("meta"))
    read.add_withheld(got.get("withheld"))
    views_out = []
    for v in (got.get("data") or {}).get("views") or []:
        if not isinstance(v, dict):
            continue
        legs = [str(leg.get("source")) for leg in v.get("legs") or [] if isinstance(leg, dict)]
        entry: dict[str, Any] = {
            "view": v.get("view"),
            "rows": ", ".join(
                f"{leg.get('source')} {leg.get('rows')}"
                for leg in v.get("legs") or []
                if isinstance(leg, dict)
            ),
            "columns": [
                _catalog_column(c, str(v.get("view")), legs)
                for c in v.get("columns") or []
                if isinstance(c, dict)
            ],
        }
        if v.get("description"):
            entry["about"] = v["description"]
        views_out.append(entry)
    return {"views": views_out, "sources": _sources(read), **_withheld(read)}


RESOURCING_TOOLS = [resourcing_catalog, resourcing_allocations, resourcing_capacity]
