from datetime import date, datetime, time, timedelta, timezone

JST = timezone(timedelta(hours=9), "JST")


def now() -> datetime:
    return datetime.now(JST)


def today() -> date:
    return now().date()


def iso(dt: datetime | None = None) -> str:
    return (dt or now()).isoformat(timespec="seconds")


def date_str(value: date | datetime | None = None) -> str:
    if value is None:
        value = today()
    if isinstance(value, datetime):
        value = value.date()
    return value.isoformat()


def parse_date(value: str | None) -> date | None:
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    if "T" in text:
        text = text.split("T", 1)[0]
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        try:
            return datetime.strptime(text, "%Y/%m/%d").date()
        except ValueError:
            return None


def parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        parsed_date = parse_date(value)
        if not parsed_date:
            return None
        parsed = datetime.combine(parsed_date, time.min)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=JST)
    return parsed.astimezone(JST)


def add_days(value: date | str | None, days: int) -> date:
    base = parse_date(value) if isinstance(value, str) else value
    if base is None:
        base = today()
    return base + timedelta(days=days)


def days_since(value: str | None, as_of: date | None = None) -> int | None:
    parsed = parse_dt(value)
    if parsed is None:
        return None
    return ((as_of or today()) - parsed.date()).days


def days_until(value: str | None, as_of: date | None = None) -> int | None:
    parsed = parse_date(value)
    if parsed is None:
        return None
    return (parsed - (as_of or today())).days


def human_date(value: str | date | None, *, default: str = "-") -> str:
    parsed = parse_date(value) if isinstance(value, str) else value
    if parsed is None:
        return default
    return f"{parsed.year:04d}/{parsed.month:02d}/{parsed.day:02d}"


def human_dt(value: str | None) -> str:
    parsed = parse_dt(value)
    if parsed is None:
        return "-"
    return parsed.strftime("%Y/%m/%d %H:%M")


