"""
capacity.py — UB's side of the resourcing tools (resourcing.py), and the
matching and wording helpers they share.

Resourcing computes capacity (gub-agent#117); planners hold no office and no
UB job title, so those come from UB: its offices, and its current staff,
joined to resourcing's people on email, then on the normalized full name.
"""

from __future__ import annotations

import asyncio
import re
import unicodedata
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from ._client import gub_get, gub_post

WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
SHORT = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
#: Rows returned in full; past this the rest are counted in the totals only.
MAX_ROWS = 80
#: Concurrent relay/UB requests one call makes.
CONCURRENCY = 4
#: UB's /org/query returns at most this many rows and has no paging.
UB_QUERY_LIMIT = 100

# Short forms people use for an office, beside the office's own name.
OFFICE_ALIASES = {
    "la": "los angeles",
    "nyc": "new york",
    "ny": "new york",
    "sf": "san francisco",
    "ldn": "london",
}


def is_error(response: Any) -> bool:
    return isinstance(response, dict) and response.get("error") is True


def to_date(value: Any) -> date | None:
    if not isinstance(value, str) or len(value) < 10:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


# ── matching words people use to the names planners hold ──────────────────────


def normalize(text: str | None) -> str:
    """Lowercase, accents off, letters and digits only, single spaces."""
    if not text:
        return ""
    folded = unicodedata.normalize("NFKD", text)
    folded = "".join(c for c in folded if not unicodedata.combining(c))
    return " ".join(re.findall(r"[a-z0-9]+", folded.lower()))


def _word_like(a: str, b: str) -> bool:
    """`strategy` ~ `strategist`, `direction` ~ `director`, `design` ~ `designer`."""
    if a == b or a.startswith(b) or b.startswith(a):
        return True
    common = 0
    for x, y in zip(a, b, strict=False):
        if x != y:
            break
        common += 1
    return common >= max(4, round(0.7 * min(len(a), len(b))))


def term_matches(query: str | None, text: str | None) -> bool:
    """Every word of the query is like some word of the text."""
    q, t = normalize(query).split(), normalize(text).split()
    if not q or not t:
        return False
    return all(any(_word_like(w, x) for x in t) for w in q)


# ── wording ───────────────────────────────────────────────────────────────────


def spans(days: Iterable[date]) -> list[str]:
    """[Nov 23, Nov 24, Nov 25] → ["2026-11-23..2026-11-25"]."""
    out: list[str] = []
    run: list[date] = []
    for day in sorted(set(days)):
        if run and (day - run[-1]).days > 1:
            out.append(_span(run))
            run = []
        run.append(day)
    if run:
        out.append(_span(run))
    return out


def _span(run: list[date]) -> str:
    return run[0].isoformat() if len(run) == 1 else f"{run[0]}..{run[-1]}"


def day_names(on: list[int]) -> str:
    """Weekday indexes (Monday 0) in words: [0..4] → "Mon-Fri", [0, 2] → "Mon,Wed"."""
    on = sorted(set(on))
    if not on:
        return "no working days"
    if on == list(range(on[0], on[-1] + 1)):
        return SHORT[on[0]] if len(on) == 1 else f"{SHORT[on[0]]}-{SHORT[on[-1]]}"
    return ",".join(SHORT[i] for i in on)


def working_days(pattern: Callable[[date], float], around: date) -> str:
    """A week of a working pattern (minutes on a day) in words, e.g.
    "Mon-Thu 8h" or "Mon,Wed 4h"."""
    monday = around - timedelta(days=around.weekday())
    week = [pattern(monday + timedelta(days=i)) for i in range(7)]
    on = [i for i, m in enumerate(week) if m > 0]
    if not on:
        return "no working days"
    hours = {round(week[i] / 60, 2) for i in on}
    if len(hours) == 1:
        return f"{day_names(on)} {_fmt_h(hours.pop())}"
    return ", ".join(f"{SHORT[i]} {_fmt_h(round(week[i] / 60, 2))}" for i in on)


def _fmt_h(hours: float) -> str:
    return f"{hours:g}h"


# ── UB's side: offices and staff ──────────────────────────────────────────────


@dataclass
class Directory:
    offices: list[dict]
    #: UB staff (current: active or on leave), each with `officeName`.
    staff: list[dict]
    truncated: bool = False

    def office_named(self, wanted: str) -> dict | None:
        """The office a user's words name: its name, its city, an alias
        (LA, NYC) or its initials."""
        w = normalize(wanted)
        w = OFFICE_ALIASES.get(w.replace(" ", ""), w)
        for o in self.offices:
            names = {normalize(o.get("name")), normalize(o.get("syncCity"))} - {""}
            initials = {"".join(x[0] for x in n.split()) for n in names}
            if w in names or w.replace(" ", "") in initials:
                return o
        for o in self.offices:  # "new york office", "london studio"
            if any(n and n in w for n in (normalize(o.get("name")), normalize(o.get("syncCity")))):
                return o
        return None


async def bounded(calls: list[Callable[[], Awaitable[Any]]]) -> list[Any]:
    sem = asyncio.Semaphore(CONCURRENCY)

    async def one(call: Callable[[], Awaitable[Any]]) -> Any:
        async with sem:
            return await call()

    return await asyncio.gather(*(one(c) for c in calls))


async def staff_where(flt: dict, tool_context: Any, depth: int = 0) -> tuple[list[dict], bool]:
    """Every current staff row matching `flt`. /org/query has no paging, so a
    full answer is split by department, then by the name's first letter."""
    body = {
        "entity": "staff",
        "filter": {**flt, "status": {"in": ["active", "on_leave"]}},
        "sort": [{"field": "fullName", "direction": "asc"}],
        "limit": UB_QUERY_LIMIT,
    }
    res = await gub_post("/org/query", body, tool_context)
    if is_error(res):
        raise UbError(res)
    rows = res.get("results") or []
    if not res.get("truncated"):
        return rows, False
    if depth == 0 and "department" not in flt:
        groups = await gub_post(
            "/org/query",
            {
                "entity": "staff",
                "filter": body["filter"],
                "group_by": ["department"],
                "aggregate": {"n": {"op": "count"}},
                "limit": UB_QUERY_LIMIT,
            },
            tool_context,
        )
        if not is_error(groups) and groups.get("results"):
            parts = []
            for g in groups["results"]:
                dept = g.get("department")
                sub = {**flt, "department": {"eq": dept} if dept else {"is_null": True}}
                parts.append(lambda sub=sub: staff_where(sub, tool_context, depth + 1))
            out, cut = [], False
            for got, t in await bounded(parts):
                out.extend(got)
                cut = cut or t
            return out, cut
    if depth <= 1 and "fullName" not in flt:
        parts = [
            lambda c=c: staff_where({**flt, "fullName": {"like": f"{c}%"}}, tool_context, depth + 2)
            for c in "abcdefghijklmnopqrstuvwxyz"
        ]
        out, cut = [], False
        for got, t in await bounded(parts):
            out.extend(got)
            cut = cut or t
        return out, cut
    return rows, True


class UbError(Exception):
    def __init__(self, response: dict) -> None:
        super().__init__(response.get("message"))
        self.response = response


async def ub_directory(tool_context: Any, office: dict | None = None) -> Directory | dict:
    """UB's offices and current staff (one office's when `office` is given)."""
    offices = await gub_get("/org/offices", tool_context)
    if is_error(offices):
        return offices
    if isinstance(offices, dict):
        offices = offices.get("offices") or offices.get("results") or []
    directory = Directory(offices=list(offices), staff=[])
    if office is not None:
        targets = [office]
    else:
        targets = directory.offices
    try:
        filters = [{"officeId": {"eq": o.get("id")}} for o in targets]
        if office is None:
            filters.append({"officeId": {"is_null": True}})
        parts = [lambda f=f: staff_where(f, tool_context) for f in filters]
        names = {o.get("id"): o.get("name") for o in directory.offices}
        for rows, cut in await bounded(parts):
            for r in rows:
                r.setdefault("officeName", names.get(r.get("officeId")))
            directory.staff.extend(rows)
            directory.truncated = directory.truncated or cut
    except UbError as err:
        return err.response
    return directory


async def resolve_office(office: str | None, tool_context: Any) -> tuple[dict | None, dict | None]:
    """(office record, error dict). No office asked for = (None, None)."""
    if not office:
        return None, None
    offices = await gub_get("/org/offices", tool_context)
    if is_error(offices):
        return None, offices
    if isinstance(offices, dict):
        offices = offices.get("offices") or offices.get("results") or []
    found = Directory(offices=list(offices), staff=[]).office_named(office)
    if found is None:
        names = sorted(o.get("name") for o in offices if o.get("name"))
        return None, {
            "error": True,
            "status": 400,
            "message": f"UB has no office called {office!r}. Offices: {', '.join(names)}.",
        }
    return found, None
