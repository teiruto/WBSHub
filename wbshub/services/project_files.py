"""Portable, versioned project files."""
import json
import sqlite3
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from tempfile import NamedTemporaryFile

from . import wbs_brief


FORMAT = "wbshub"
VERSION = 1
PROJECT = "name scope client_name vendor_name start_date end_date status"
COMPANY = "id name kind contact_name contact_email timezone notes"
MEMBER = (
    "id company_id name email role employment_type work_style timezone language "
    "is_pm manager_member_id active daily_capacity_hours start_date end_date notes created_at"
)
ASSIGNEE = "member_id affiliation company_name personal_name email phone"
TASK = (
    "id parent_id code name kind sort_order archived owner_member_id secondary_owner_member_id "
    "status progress_pct estimated_hours remaining_hours completion_criteria planned_start "
    "planned_duration planned_end baseline_start baseline_end actual_start actual_end "
    "last_signal_at last_update_at updated_by notes created_at execution_id execution_current"
)
LINK = "predecessor_id successor_id dependency_type lag_days"
CALENDAR = "weekend_mask display_start display_end"
HOLIDAY = "holiday_date name source"
BASELINE = "name actor created_at"
REVIEW = "source_id checked_at observation context strategy review_group impact_scopes needs_action action_id acted_at execution_id approved_at"
MANUAL_RISK = "task_id description created_at"
UPDATE = "entity_id member_id source progress_pct status comment raw created_at"


def _project_rows(conn, table, fields, project_id, order="id"):
    return [dict(row) for row in conn.execute(
        f"SELECT {', '.join(fields.split())} FROM {table} WHERE project_id=? ORDER BY {order}", (project_id,),
    )]


def _renumber(rows):
    return {row["id"]: key for key, row in enumerate(rows, 1)}


def _map_refs(row, mapping, *fields):
    for field in fields:
        if row.get(field) is not None:
            row[field] = mapping[row[field]]


def export_project(conn, project_id):
    row = conn.execute(f"SELECT {', '.join(PROJECT.split())} FROM projects WHERE id=?", (project_id,)).fetchone()
    if row is None:
        raise ValueError("プロジェクトが見つかりません。")
    data = {"format": FORMAT, "version": VERSION, "project": dict(row)}
    for key, table, fields, order in (
        ("companies", "companies", COMPANY, "id"),
        ("members", "members", MEMBER, "id"),
        ("tasks", "work_items", TASK, "id"),
        ("links", "work_item_dependencies", LINK, "predecessor_id, successor_id"),
        ("calendar", "project_calendar_settings", CALENDAR, "project_id"),
        ("holidays", "project_holidays", HOLIDAY, "holiday_date"),
        ("baselines", "wbs_baselines", BASELINE + " snapshot_json", "id"),
    ):
        data[key] = _project_rows(conn, table, fields, project_id, order)
    data["assignees"] = [dict(row) for row in conn.execute(
        f"SELECT {', '.join('d.' + field for field in ASSIGNEE.split())} "
        "FROM wbs_assignee_details d JOIN members m ON m.id=d.member_id WHERE m.project_id=? ORDER BY m.id",
        (project_id,),
    )]
    data["reviews"] = [dict(row) for row in conn.execute(
        f"SELECT {', '.join('r.' + field for field in REVIEW.split())} "
        "FROM wbs_reviews r JOIN work_items w ON w.id=r.source_id WHERE w.project_id=? ORDER BY r.id", (project_id,),
    )]
    data["manual_risks"] = [dict(row) for row in conn.execute(
        f"SELECT {', '.join('r.' + field for field in MANUAL_RISK.split())} "
        "FROM wbs_manual_risks r JOIN work_items w ON w.id=r.task_id WHERE w.project_id=? ORDER BY r.id",
        (project_id,),
    )]
    data["updates"] = [dict(row) for row in conn.execute(
        f"SELECT {', '.join(UPDATE.split())} FROM status_updates "
        "WHERE project_id=? AND entity_type='work_item' AND entity_id IN "
        "(SELECT id FROM work_items WHERE project_id=?) ORDER BY id", (project_id, project_id),
    )]
    companies, members, tasks = (_renumber(data[key]) for key in ("companies", "members", "tasks"))
    for row in data["companies"]:
        _map_refs(row, companies, "id")
    for row in data["members"]:
        _map_refs(row, companies, "company_id")
        _map_refs(row, members, "id", "manager_member_id")
    for row in data["tasks"]:
        _map_refs(row, tasks, "id", "parent_id")
        _map_refs(row, members, "owner_member_id", "secondary_owner_member_id", "updated_by")
    for row in data["assignees"]:
        _map_refs(row, members, "member_id")
    for row in data["links"]:
        _map_refs(row, tasks, "predecessor_id", "successor_id")
    for row in data["reviews"]:
        _map_refs(row, tasks, "source_id")
        row["action_id"] = tasks.get(row["action_id"])
    for row in data["manual_risks"]:
        _map_refs(row, tasks, "task_id")
    for row in data["updates"]:
        _map_refs(row, tasks, "entity_id")
        _map_refs(row, members, "member_id")

    missing = {}
    for baseline in data["baselines"]:
        snapshot = json.loads(baseline.pop("snapshot_json"))
        for row in snapshot:
            for field in ("id", "parent_id"):
                old = row.get(field)
                if old is not None:
                    row[field] = tasks[old] if old in tasks else missing.setdefault(old, -len(missing)-1)
            for field in ("phase_id", "phase_name"):
                row.pop(field, None)
        baseline["snapshot"] = snapshot
    return json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n"


def save_project_file(path, contents):
    destination = Path(path)
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf8", newline="\n", dir=destination.parent, delete=False) as file:
            temporary = Path(file.name)
            file.write(contents)
        temporary.replace(destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _insert(conn, table, fields, row, **extra):
    data = {field: row[field] for field in fields.split()}
    data.update(extra)
    return conn.execute(
        f"INSERT INTO {table} ({', '.join(data)}) VALUES ({', '.join('?' for _ in data)})", tuple(data.values()),
    ).lastrowid


def _import_rows(conn, table, fields, rows, project_id, **extra):
    return [_insert(conn, table, fields, row, project_id=project_id, **extra) for row in rows]


def _validate_ids(rows):
    ids = [row["id"] for row in rows]
    if any(type(key) is not int or key < 1 for key in ids) or len(set(ids)) != len(ids):
        raise ValueError("ファイル内の項目番号が正しくありません。")
    return ids


def import_project(conn, contents):
    try:
        data = json.loads(contents)
    except (ValueError, RecursionError) as exc:
        raise ValueError("プロジェクトファイルを読み取れません。") from exc
    if not isinstance(data, dict) or data.get("format") != FORMAT or data.get("version") != VERSION:
        raise ValueError("対応していないプロジェクトファイルです。")
    conn.execute("SAVEPOINT import_project")
    try:
        project = _load_project(conn, data)
    except (AttributeError, KeyError, TypeError, ValueError, sqlite3.Error, OverflowError) as exc:
        conn.execute("ROLLBACK TO import_project")
        conn.execute("RELEASE import_project")
        raise ValueError("プロジェクトファイルの内容が正しくありません。") from exc
    conn.execute("RELEASE import_project")
    return project


def _load_project(conn, data):
    project_data = data["project"]
    company_ids, member_ids, task_ids = (_validate_ids(data[key]) for key in ("companies", "members", "tasks"))
    tasks = set(task_ids)
    parents = {row["id"]: [row["parent_id"]] if row["parent_id"] is not None else [] for row in data["tasks"]}
    dependencies = {key: [] for key in tasks}
    for link in data["links"]:
        if link["predecessor_id"] not in tasks:
            raise ValueError("前提作業が見つかりません。")
        dependencies[link["successor_id"]].append(link["predecessor_id"])
    for graph in (parents, dependencies):
        try:
            TopologicalSorter(graph).prepare()
        except CycleError as exc:
            raise ValueError("作業の親子関係または前提が循環しています。") from exc

    project = wbs_brief.create_project(conn, project_data["name"], project_data["scope"])
    project_id = project["id"]
    properties = PROJECT.split()[2:]
    conn.execute(f"UPDATE projects SET {', '.join(field + '=?' for field in properties)} WHERE id=?",
                 (*[project_data[field] for field in properties], project_id))
    conn.execute("DELETE FROM companies WHERE project_id=?", (project_id,))
    companies = dict(zip(company_ids, _import_rows(conn, "companies", COMPANY[3:], data["companies"], project_id)))

    for member in data["members"]:
        _map_refs(member, companies, "company_id")
    members = dict(zip(member_ids, _import_rows(conn, "members", MEMBER[3:], data["members"], project_id,
                                               manager_member_id=None)))
    for member in data["members"]:
        if member["manager_member_id"] is not None:
            conn.execute("UPDATE members SET manager_member_id=? WHERE id=?",
                         (members[member["manager_member_id"]], members[member["id"]]))
    for assignee in data["assignees"]:
        _map_refs(assignee, members, "member_id")
        _insert(conn, "wbs_assignee_details", ASSIGNEE, assignee)

    for task in data["tasks"]:
        task.setdefault("execution_id", None)
        task.setdefault("execution_current", 0)
        _map_refs(task, members, "owner_member_id", "secondary_owner_member_id", "updated_by")
    items = dict(zip(task_ids, _import_rows(conn, "work_items", TASK[3:], data["tasks"], project_id, parent_id=None)))
    for task in data["tasks"]:
        if task["parent_id"] is not None:
            conn.execute("UPDATE work_items SET parent_id=? WHERE id=?", (items[task["parent_id"]], items[task["id"]]))
    for row in data["links"]:
        _map_refs(row, items, "predecessor_id", "successor_id")
    _import_rows(conn, "work_item_dependencies", LINK, data["links"], project_id)
    _import_rows(conn, "project_calendar_settings", CALENDAR, data["calendar"], project_id)
    _import_rows(conn, "project_holidays", HOLIDAY, data["holidays"], project_id)
    for baseline in data["baselines"]:
        snapshot = baseline["snapshot"]
        for row in snapshot:
            for field in ("id", "parent_id"):
                key = row.get(field)
                if key is not None and key >= 0:
                    row[field] = items[key]
        _insert(conn, "wbs_baselines", BASELINE, baseline, project_id=project_id,
                snapshot_json=json.dumps(snapshot, ensure_ascii=False, allow_nan=False))
    for review in data["reviews"]:
        _map_refs(review, items, "source_id", "action_id")
        _insert(conn, "wbs_reviews", REVIEW, {"strategy": "", "review_group": "", "impact_scopes": "", "execution_id": None, "approved_at": None, **review})
    for risk in data.get("manual_risks", []):
        _map_refs(risk, items, "task_id")
        _insert(conn, "wbs_manual_risks", MANUAL_RISK, risk)
    for update in data["updates"]:
        _map_refs(update, items, "entity_id")
        _map_refs(update, members, "member_id")
    _import_rows(conn, "status_updates", UPDATE, data["updates"], project_id, entity_type="work_item")
    return dict(conn.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone())
