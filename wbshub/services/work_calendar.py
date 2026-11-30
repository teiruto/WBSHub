from datetime import timedelta

from .. import clock


def _as_date(value):
    return clock.parse_date(value) if value else None


def get_calendar(conn, project_id):
    row = conn.execute(
        "SELECT * FROM project_calendar_settings WHERE project_id = ?",
        (project_id,),
    ).fetchone()
    holidays = {
        item["holiday_date"]: item["name"]
        for item in conn.execute(
            "SELECT holiday_date, name FROM project_holidays WHERE project_id = ? ORDER BY holiday_date",
            (project_id,),
        ).fetchall()
    }
    project = conn.execute("SELECT start_date, end_date FROM projects WHERE id = ?", (project_id,)).fetchone()
    today = clock.today()
    fallback_start = today.replace(day=1)
    project_start = _as_date(project["start_date"]) if project else None
    project_end = _as_date(project["end_date"]) if project else None
    if project_start and project_start > fallback_start:
        fallback_start = project_start
    fallback_end = fallback_start + timedelta(days=180)
    if project_end and project_end >= fallback_start:
        fallback_end = min(project_end, fallback_end)
    if row:
        weekend_mask = int(row["weekend_mask"])
        display_start = _as_date(row["display_start"]) or fallback_start
        display_end = _as_date(row["display_end"]) or fallback_end
    else:
        weekend_mask = (1 << 5) | (1 << 6)
        display_start = fallback_start
        display_end = fallback_end
    return {
        "weekend_days": [day for day in range(7) if weekend_mask & (1 << day)],
        "weekend_mask": weekend_mask,
        "display_start": display_start,
        "display_end": display_end,
        "holidays": holidays,
    }


def is_workday(day, calendar_state):
    if day.weekday() in calendar_state["weekend_days"]:
        return False
    return day.isoformat() not in calendar_state["holidays"]


def add_workdays(start, duration, calendar_state):
    if start is None:
        return None
    remaining = max(0, int(duration or 0))
    day = start
    if remaining == 0:
        return day
    while remaining:
        if is_workday(day, calendar_state):
            remaining -= 1
            if not remaining:
                return day
        day += timedelta(days=1)
    return day


def working_days_between(start, end, calendar_state):
    if start is None or end is None or end < start:
        return None
    count = 0
    day = start
    while day <= end:
        count += int(is_workday(day, calendar_state))
        day += timedelta(days=1)
    return count


def save_calendar(conn, project_id, weekend_days, display_start, display_end, holidays):
    normalized_weekends = sorted({int(day) for day in weekend_days})
    if any(day < 0 or day > 6 for day in normalized_weekends):
        raise ValueError("週末は月曜日=0から日曜日=6で指定してください")
    start = clock.parse_date(display_start) if display_start else None
    end = clock.parse_date(display_end) if display_end else None
    if display_start and not start:
        raise ValueError("ガント表示開始日は yyyy/mm/dd 形式で入力してください")
    if display_end and not end:
        raise ValueError("ガント表示終了日は yyyy/mm/dd 形式で入力してください")
    if start and end and end < start:
        raise ValueError("ガント表示終了日は開始日以降にしてください")
    mask = sum(1 << day for day in normalized_weekends)
    conn.execute(
        "INSERT INTO project_calendar_settings(project_id, weekend_mask, display_start, display_end) "
        "VALUES(?, ?, ?, ?) ON CONFLICT(project_id) DO UPDATE SET "
        "weekend_mask=excluded.weekend_mask, display_start=excluded.display_start, display_end=excluded.display_end",
        (project_id, mask, start.isoformat() if start else None, end.isoformat() if end else None),
    )
    conn.execute("DELETE FROM project_holidays WHERE project_id = ?", (project_id,))
    for holiday in holidays:
        day = clock.parse_date(holiday.get("date"))
        if not day:
            raise ValueError(f"休日の日付は yyyy/mm/dd 形式で入力してください: {holiday.get('date')}")
        conn.execute(
            "INSERT INTO project_holidays(project_id, holiday_date, name, source) VALUES(?, ?, ?, ?)",
            (project_id, day.isoformat(), str(holiday.get("name") or "休日").strip(), holiday.get("source") or "manual"),
        )
    return get_calendar(conn, project_id)
