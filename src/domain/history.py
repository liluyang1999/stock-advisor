"""Canonical daily-bar calendar contract shared by parsers and calculations."""

from datetime import date, datetime, timedelta, timezone

from .models import DailyBar

EXCHANGE_TIMEZONE = timezone(timedelta(hours=8))
QUOTE_DATE_UNCERTAIN = "实时报价缺少可信交易日期，沿用价格差估计日线衔接，日期对齐不确定。"


def calendar_day(value: object) -> date:
    """Strict calendar date shared by daily bars and dated auxiliary data."""
    if not isinstance(value, str):
        raise ValueError("日期必须是 YYYY-MM-DD")
    try:
        day = date.fromisoformat(value)
    except ValueError:
        raise ValueError(f"日期无效：{value}") from None
    if day.isoformat() != value:
        raise ValueError("日期必须是 YYYY-MM-DD")
    return day


def quote_trading_day(timestamp: str) -> date | None:
    """Use source time, never the local acquisition clock; naive source time is UTC+8."""
    if not isinstance(timestamp, str):
        return None
    try:
        calendar_day(timestamp[:10])
        moment = datetime.fromisoformat(timestamp)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=EXCHANGE_TIMEZONE)
        return moment.astimezone(EXCHANGE_TIMEZONE).date()
    except ValueError, OverflowError:
        return None


def chronological_history(rows: list[DailyBar]) -> list[DailyBar]:
    unique: dict[str, DailyBar] = {}
    for row in rows:
        try:
            calendar_day(row.date)
        except ValueError as exc:
            raise ValueError(f"历史日线{exc}") from None
        previous = unique.get(row.date)
        if previous is not None and previous != row:
            raise ValueError(f"同一交易日存在冲突数据：{row.date}")
        unique[row.date] = row
    return [unique[key] for key in sorted(unique)]
