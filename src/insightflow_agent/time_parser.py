from __future__ import annotations

import calendar
import re
from datetime import date, timedelta

from insightflow_query.models import TimeRange


def _month_range(year: int, month: int) -> TimeRange:
    return TimeRange(start=date(year, month, 1), end=date(year, month, calendar.monthrange(year, month)[1]))


def _previous_month(period: TimeRange) -> TimeRange:
    previous_end = period.start - timedelta(days=1)
    return _month_range(previous_end.year, previous_end.month)


def _previous_year(period: TimeRange) -> TimeRange:
    start = period.start.replace(year=period.start.year - 1)
    try:
        end = period.end.replace(year=period.end.year - 1)
    except ValueError:
        end = period.end.replace(year=period.end.year - 1, day=28)
    return TimeRange(start=start, end=end)


def comparison_baseline(current: TimeRange, year_over_year: bool = False) -> TimeRange:
    if year_over_year:
        return _previous_year(current)
    if current.start.day == 1 and current.end == _month_range(current.start.year, current.start.month).end:
        return _previous_month(current)
    days = (current.end - current.start).days + 1
    return TimeRange(start=current.start - timedelta(days=days), end=current.start - timedelta(days=1))


def extract_periods(question: str, as_of: date | None) -> tuple[list[TimeRange], bool]:
    periods: list[TimeRange] = []
    occupied: list[tuple[int, int]] = []
    range_pattern = re.compile(
        r"(?P<start>20\d{2}-\d{2}-\d{2})\s*(?:至|到|~|～|—)\s*(?P<end>20\d{2}-\d{2}-\d{2})"
    )
    for match in range_pattern.finditer(question):
        periods.append(
            TimeRange(
                start=date.fromisoformat(match.group("start")), end=date.fromisoformat(match.group("end"))
            )
        )
        occupied.append(match.span())

    def overlaps(span: tuple[int, int]) -> bool:
        return any(span[0] < end and start < span[1] for start, end in occupied)

    current_year: int | None = None
    month_pattern = re.compile(
        r"(?<![\d-])(?:(?P<year>20\d{2})年)?(?P<month>1[0-2]|0?[1-9])月"
    )
    unresolved_year = False
    for match in month_pattern.finditer(question):
        if overlaps(match.span()):
            continue
        if match.group("year"):
            current_year = int(match.group("year"))
        year = current_year or (as_of.year if as_of else None)
        if year is None:
            unresolved_year = True
            continue
        periods.append(_month_range(year, int(match.group("month"))))
        occupied.append(match.span())

    iso_month_pattern = re.compile(r"(?<!\d)(?P<year>20\d{2})-(?P<month>0[1-9]|1[0-2])(?!-\d)")
    for match in iso_month_pattern.finditer(question):
        if not overlaps(match.span()):
            periods.append(_month_range(int(match.group("year")), int(match.group("month"))))
            occupied.append(match.span())

    if as_of and not periods:
        if "上个月" in question or "上月" in question:
            periods.append(_previous_month(_month_range(as_of.year, as_of.month)))
        elif "本月" in question or "这个月" in question:
            periods.append(_month_range(as_of.year, as_of.month))
        elif "近30天" in question or "最近30天" in question:
            periods.append(TimeRange(start=as_of - timedelta(days=29), end=as_of))

    unique: list[TimeRange] = []
    for period in periods:
        if period not in unique:
            unique.append(period)
    return unique, unresolved_year
