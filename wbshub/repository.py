import re

from . import clock
from .services import entities, progress, work_calendar


def _row(row) -> dict:
    return dict(row) if row is not None else {}


DELETED_PREDECESSOR_SUFFIX = "（削除済み）"


def predecessor_label(code):
    """How a predecessor code is shown: rows hidden by deletion keep their old number, marked as deleted."""
    text = str(code)
    return text.split("~", 1)[0] + DELETED_PREDECESSOR_SUFFIX if "~" in text else text


def _code_key(code: str):
    parts = re.split(r"(\d+)", str(code or ""))
    return tuple((0, int(part)) if part.isdigit() else (1, part) for part in parts)


def get_project(conn) -> dict:
    row = conn.execute("SELECT * FROM projects ORDER BY id LIMIT 1").fetchone()
    return _row(row)


def get_project_by_id(conn, project_id: int) -> dict:
    return _row(conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone())






def _base_members(conn, project_id: int) -> list[dict]:
    rows = conn.execute(
        "SELECT m.*, c.name AS company_name "
        "FROM members m JOIN companies c ON c.id = m.company_id "
        "WHERE m.project_id = ? ORDER BY m.is_pm DESC, c.kind, m.id",
        (project_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def get_members(conn, project_id: int) -> list[dict]:
    return _base_members(conn, project_id)




def get_work_items(conn, project_id: int, include_archived: bool = False, *,
                   rollup_plan: bool = False, rollup_actual: bool = False, wbs_as_of=None) -> list[dict]:
    rows = [
        dict(row)
        for row in conn.execute(
            "SELECT w.*, m.name AS owner_name, c.name AS owner_company, "
            "sm.name AS secondary_owner_name, sc.name AS secondary_owner_company "
            "FROM work_items w LEFT JOIN members m ON m.id = w.owner_member_id "
            "LEFT JOIN companies c ON c.id = m.company_id "
            "LEFT JOIN members sm ON sm.id = w.secondary_owner_member_id "
            "LEFT JOIN companies sc ON sc.id = sm.company_id "
            "WHERE w.project_id = ? AND (w.archived=0 OR ?)",
            (project_id, int(include_archived)),
        ).fetchall()
    ]
    rows.sort(key=lambda item: _code_key(item["code"]))
    groups = {}
    for item in rows:
        groups.setdefault(item.get("parent_id"), []).append(item)
    for siblings in groups.values():
        if any(item.get("sort_order") is not None for item in siblings):
            siblings.sort(key=lambda item: (item["sort_order"] is None, item["sort_order"] or 0, _code_key(item["code"])))
    ordered = []
    def append_children(parent_id):
        for item in groups.get(parent_id, []):
            ordered.append(item)
            append_children(item["id"])
    append_children(None)
    if len(ordered) == len(rows):
        rows = ordered
    by_id = {item["id"]: item for item in rows}
    calendar_state = work_calendar.get_calendar(conn, project_id)
    dependency_rows = conn.execute(
        "SELECT d.successor_id, d.predecessor_id, p.code AS predecessor_code, d.dependency_type, d.lag_days "
        "FROM work_item_dependencies d JOIN work_items p ON p.id = d.predecessor_id "
        "WHERE d.project_id = ? ORDER BY p.code",
        (project_id,),
    ).fetchall()
    dependencies = {}
    for dependency in dependency_rows:
        dependencies.setdefault(dependency["successor_id"], []).append(dict(dependency))
    rolling = progress.rollup(rows)
    depth_cache = {}

    def depth(item: dict) -> int:
        if item["id"] in depth_cache:
            return depth_cache[item["id"]]
        parent = by_id.get(item.get("parent_id"))
        value = 0 if not parent else depth(parent) + 1
        depth_cache[item["id"]] = value
        return value

    if rollup_plan or rollup_actual:
        for item in sorted(rows, key=depth, reverse=True):
            children = groups.get(item["id"])
            if not children:
                continue
            if rollup_plan:
                item["planned_start"] = min(
                    (child["planned_start"] for child in children if child["planned_start"]), default=None)
                item["planned_end"] = max(
                    (child["planned_end"] for child in children if child["planned_end"]), default=None)
                item["planned_duration"] = None
            if rollup_actual:
                item["actual_start"] = min(
                    (child["actual_start"] for child in children if child["actual_start"]), default=None)
                all_finished = all(child["actual_end"] and
                                   (wbs_as_of is not None or child["status"] == "done" or child["id"] in groups)
                                   for child in children)
                item["actual_end"] = max(child["actual_end"] for child in children) if all_finished else None

    if wbs_as_of is not None:
        from .services import wbs_review

    for item in rows:
        if wbs_as_of is not None:
            item["wbs_state"], item["delay_label"] = wbs_review.task_state(item, wbs_as_of)
        status = item.get("wbs_state", item["status"])
        item["rollup_pct"] = rolling.get(item["id"], item["progress_pct"])
        if item.get("planned_duration") is None and item.get("planned_start") and item.get("planned_end"):
            item["planned_duration"] = work_calendar.working_days_between(
                clock.parse_date(item["planned_start"]), clock.parse_date(item["planned_end"]), calendar_state
            )
        actual_duration_end = clock.parse_date(item.get("actual_end"))
        if (not actual_duration_end and status in ("in_progress", "blocked")
                and not (rollup_actual and groups.get(item["id"]))):
            actual_duration_end = clock.today()
        item["actual_duration"] = work_calendar.working_days_between(
            clock.parse_date(item.get("actual_start")), actual_duration_end, calendar_state
        )
        item["predecessors"] = dependencies.get(item["id"], [])
        item["predecessor_codes"] = [dependency["predecessor_code"] for dependency in item["predecessors"]]
        item["predecessor_text"] = ", ".join(map(predecessor_label, item["predecessor_codes"]))
        item["depth"] = depth(item)
        item["children_count"] = len(groups.get(item["id"], ()))
        item["is_leaf"] = item["children_count"] == 0
        labels = wbs_review.TASK_STATES if wbs_as_of is not None else entities.STATUS_LABELS
        item["status_label"] = labels.get(status, status)
        item["kind_label"] = {"task": "タスク", "milestone": "マイルストーン", "deliverable": "成果物"}.get(item["kind"], item["kind"])
        item["is_overdue"] = bool(
            item.get("planned_end") and status != "done" and clock.days_until(item["planned_end"], wbs_as_of) < 0
        )
        if wbs_as_of is None:
            item["delay_label"] = "完了遅延" if item["is_overdue"] else ""
        item["days_to_due"] = clock.days_until(item.get("planned_end"))
        item["signal_days"] = clock.days_since(item.get("last_signal_at"))
        item["parent_code"] = by_id.get(item.get("parent_id"), {}).get("code")
    return rows




































def get_work_item_export_rows(conn, project_id: int, *,
                              rollup_plan: bool = False, rollup_actual: bool = False, wbs_as_of=None) -> tuple[list[str], list[list]]:
    items = get_work_items(conn, project_id, rollup_plan=rollup_plan, rollup_actual=rollup_actual, wbs_as_of=wbs_as_of)
    headers = [
        "No.",
        "WBSコード",
        "項目／タスク",
        "種別",
        "前提タスク",
        "担当者 (正)",
        "担当者 (副)",
        "状態",
        "遅延",
        "進捗率",
        "計画開始日",
        "計画日数",
        "計画完了日",
        "実績開始日",
        "実績日数",
        "実績完了日",
        "表示進捗",
        "会社",
        "最終反応",
        "備考",
    ]
    rows = []
    for index, item in enumerate(items, start=1):
        rows.append(
            [
                index,
                item["code"],
                item["name"],
                item["kind_label"],
                item.get("predecessor_text") or "",
                item.get("owner_name") or "",
                item.get("secondary_owner_name") or "",
                item["status_label"],
                item["delay_label"],
                item["progress_pct"],
                clock.human_date(item.get("planned_start")),
                item.get("planned_duration"),
                clock.human_date(item.get("planned_end")),
                clock.human_date(item.get("actual_start")),
                item.get("actual_duration"),
                clock.human_date(item.get("actual_end")),
                item["rollup_pct"],
                item.get("owner_company") or "",
                clock.human_date(item.get("last_signal_at")),
                item.get("notes") or "",
            ]
        )
    return headers, rows






