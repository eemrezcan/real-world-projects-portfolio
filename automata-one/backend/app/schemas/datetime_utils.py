from __future__ import annotations

from datetime import date, datetime, time, timezone
from typing import Any


def _default_timezone():
    return datetime.now().astimezone().tzinfo or timezone.utc


def parse_optional_frontend_datetime(
    value: Any,
    *,
    field_name: str,
    end_of_day_for_date_only: bool = False,
) -> datetime | None:
    if value is None or value == "":
        return None

    default_timezone = _default_timezone()
    parsed: datetime
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, date):
        parsed_time = time.max if end_of_day_for_date_only else time.min
        parsed = datetime.combine(value, parsed_time, tzinfo=default_timezone)
    elif isinstance(value, str):
        normalized = value.strip()
        if not normalized:
            return None
        if normalized.endswith("Z"):
            normalized = normalized[:-1] + "+00:00"
        try:
            if "T" not in normalized and " " not in normalized:
                parsed_date = date.fromisoformat(normalized)
                parsed_time = time.max if end_of_day_for_date_only else time.min
                parsed = datetime.combine(parsed_date, parsed_time, tzinfo=default_timezone)
            else:
                parsed = datetime.fromisoformat(normalized)
        except ValueError as exc:
            raise ValueError(f"{field_name} must be a valid ISO date or datetime") from exc
    else:
        raise ValueError(f"{field_name} must be a valid ISO date or datetime")

    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=default_timezone)
    return parsed
