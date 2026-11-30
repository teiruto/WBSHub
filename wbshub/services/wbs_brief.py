import re
from graphlib import CycleError, TopologicalSorter
from uuid import uuid4

from .. import clock, repository
from . import organization, records, work_calendar


def parse_tasks(text):
    tasks = {}
    for line_number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        fields = [value.strip() for value in re.split(r"[|｜\t]", line)]
        if not 2 <= len(fields) <= 6:
            raise ValueError(f"{line_number}行目は「コード | 作業名 | 担当者 | 開始日 | 完了日 | 前提コード」の順で入力してください。")
        code, name, assignee, start, end, dependencies = fields + [""] * (6 - len(fields))
        if not re.fullmatch(r"[1-9][0-9]*(?:\.[1-9][0-9]*)*", code) or not name:
            raise ValueError(f"{line_number}行目のWBSコードと作業名を確認してください。")
        if code in tasks:
            raise ValueError(f"WBSコード {code} が重複しています。")
        start_date, end_date = clock.parse_date(start), clock.parse_date(end)
        if (start and not start_date) or (end and not end_date):
            raise ValueError(f"{code} の日付を yyyy/mm/dd で入力してください。")
        if end_date and (not start_date or end_date < start_date):
            raise ValueError(f"{code} の完了日には、同日かそれ以前の開始日が必要です。")
        tasks[code] = {
            "code": code, "name": name, "assignee": assignee,
            "parent": code.rpartition(".")[0], "planned_start": start_date, "planned_end": end_date,
            "predecessor_codes": [part.strip() for part in re.split(r"[,、]", dependencies) if part.strip()],
        }
    for task in tasks.values():
        for code in [task["parent"], *task["predecessor_codes"]]:
            if code and code not in tasks:
                raise ValueError(f"{task['code']} が参照する WBS {code} が見つかりません。")
    try:
        TopologicalSorter({code: task["predecessor_codes"] for code, task in tasks.items()}).prepare()
    except CycleError as exc:
        raise ValueError(f"前提タスクが循環しています（{' → '.join(exc.args[1])}）。") from exc
    return sorted(tasks.values(), key=lambda task: tuple(int(part) for part in task["code"].split(".")))


def create_project(conn, name, scope="", tasks=()):
    name = name.strip()
    if not name:
        raise ValueError("プロジェクト名を入力してください。")
    used = {row["code"] for row in conn.execute("SELECT code FROM projects")}
    number = 1
    while f"WBS-{number:03}" in used:
        number += 1
    project_id = conn.execute(
        "INSERT INTO projects(code,name,client_name,vendor_name,scope,created_at) VALUES(?,?, '', '', ?,?)",
        (f"WBS-{number:03}", name, scope.strip(), clock.iso()),
    ).lastrowid
    company_id = conn.execute("INSERT INTO companies(project_id,name,kind) VALUES(?,?,'internal')",
                              (project_id, "チーム")).lastrowid
    assignees = {}
    item_ids = {}
    items = []
    for task in tasks:
        name = task["assignee"]
        key = name.casefold()
        if key and key not in assignees:
            assignees[key] = organization.save_member(conn, project_id, {
                "name": name, "role": "担当者", "company_id": company_id, "email": f"{uuid4().hex}@wbs.invalid",
            })
        item = {
            "code": task["code"], "name": task["name"], "owner_member_id": assignees.get(key),
            "parent_id": item_ids.get(task["parent"]),
            "planned_start": task["planned_start"], "planned_end": task["planned_end"],
        }
        item["id"] = records.save_work_item(conn, project_id, item)["item_id"]
        item_ids[item["code"]] = item["id"]
        if task["predecessor_codes"]:
            items.append(dict(item, predecessor_codes=task["predecessor_codes"]))
    for item in items:
        records.save_work_item(conn, project_id, item)

    dates = [task[field] for task in tasks for field in ("planned_start", "planned_end") if task[field]]
    if dates:
        work_calendar.save_calendar(conn, project_id, [5, 6], min(dates), max(dates), [])
    return repository.get_project_by_id(conn, project_id)


def update_project(conn, project_id, name, scope):
    name = name.strip()
    if not name:
        raise ValueError("プロジェクト名を入力してください。")
    updated = conn.execute("UPDATE projects SET name=?, scope=? WHERE id=?", (name, scope.strip(), project_id))
    if not updated.rowcount:
        raise ValueError("プロジェクトが見つかりません。")
    return repository.get_project_by_id(conn, project_id)


def delete_project(conn, project_id):
    # Check cross-references after the project's dependent rows have all been removed.
    conn.execute("PRAGMA defer_foreign_keys=ON")
    deleted = conn.execute("DELETE FROM projects WHERE id=?", (project_id,))
    if not deleted.rowcount:
        raise ValueError("プロジェクトが見つかりません。")
    conn.execute("DELETE FROM audit_log WHERE project_id=?", (project_id,))
    conn.execute("DELETE FROM app_meta WHERE key='wbs_hub_project_id' AND value=?", (str(project_id),))
    return repository.get_project(conn)
