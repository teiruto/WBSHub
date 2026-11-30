"""Validate an Excel work list and append its hierarchy to a project."""
import re
from graphlib import CycleError, TopologicalSorter
from unicodedata import normalize

from .. import clock
from ..adapters.xlsx import excel_date
from . import records, wbs_assignees


ALIASES = {
    "code": ("項番", "WBS", "WBSコード"),
    "name": ("作業名", "作業項目", "タスク", "項目/タスク"),
    "owner": ("担当", "担当者", "主担当", "担当者 (正)", "担当者(正)"),
    "start": ("開始日", "計画開始", "計画開始日"),
    "end": ("完了日", "計画完了", "計画完了日", "終了日"),
    "predecessors": ("前提", "前提タスク", "前提作業"),
}


def _text(value):
    return "" if value is None else str(value).strip()


def _code(value):
    return normalize("NFKC", _text(value))


def _read_date(value, date_1904):
    if value in (None, "", "-"):
        return None
    if isinstance(value, (int, float)):
        return excel_date(value, date_1904)
    day = clock.parse_date(_code(value))
    if day is None:
        raise ValueError("日付は yyyy/mm/dd で入力してください。")
    return day


def _project_options(conn, project_id):
    items = {row["code"]: row["id"] for row in conn.execute(
        "SELECT code,id FROM work_items WHERE project_id=? AND archived=0", (project_id,),
    )}
    _, options = wbs_assignees.member_options(conn, project_id)
    names = {}
    for member in wbs_assignees.get_assignees(conn, project_id):
        name = member["name"] or member["role"]
        names.setdefault(name, []).append(member["id"])
    return items, options, names


def preview(conn, project_id, sheet):
    rows, date_1904 = sheet
    rows = [(number, cells) for number, cells in rows if any(_text(value) for value in cells.values())]
    if not rows:
        return [], [(None, "最初のシートにデータがありません。")]
    header_number, header = rows[0]
    labels = {_code(value).upper(): column for column, value in header.items()}
    columns = {key: next((labels[label] for label in options if label in labels), None)
               for key, options in ALIASES.items()}
    missing = [label for key, label in (("code", "項番"), ("name", "作業名")) if not columns[key]]
    if missing:
        return [], [(header_number, "・".join(missing) + "の見出しが必要です。")]
    if len(rows) == 1:
        return [], [(header_number, "見出しの次に作業を入力してください。")]
    existing, options, names = _project_options(conn, project_id)
    tasks = {}
    errors = []
    for number, cells in rows[1:]:
        values = {key: cells.get(column) for key, column in columns.items()}
        try:
            code, name, owner = _code(values["code"]), _text(values["name"]), _text(values["owner"])
            if not re.fullmatch(r"[1-9][0-9]*(?:\.[1-9][0-9]*)*", code):
                raise ValueError("項番が必要です（例 1.2.3）。")
            if not name:
                raise ValueError("作業名が必要です。")
            if code in tasks:
                raise ValueError(f"項番 {code} が重複しています。")
            if owner not in options and len(names.get(owner, ())) > 1:
                raise ValueError(f"担当者 {owner} が複数います。会社名付きで入力してください。")
            start, end = (_read_date(values[key], date_1904) for key in ("start", "end"))
            if end and (not start or end < start):
                raise ValueError("完了日には、それ以前か同日の開始日が必要です。")
            links = [link for link in re.split(r"[,、;\s]+", _code(values["predecessors"])) if link and link != "-"]
            tasks[code] = {"row": number, "code": code, "name": name, "owner": owner,
                           "parent": code.rpartition(".")[0], "start": start, "end": end, "links": list(dict.fromkeys(links))}
        except (ValueError, OverflowError) as exc:
            errors.append((number, str(exc) if not isinstance(exc, OverflowError) else "日付の範囲が正しくありません。"))
    for task in tasks.values():
        if task["parent"] and task["parent"] not in tasks:
            errors.append((task["row"], f"親の項番 {task['parent']} が見つかりません。"))
        for code in task["links"]:
            if code not in tasks and code not in existing:
                errors.append((task["row"], f"前提の項番 {code} が見つかりません。"))
    try:
        TopologicalSorter({code: [link for link in task["links"] if link in tasks]
                           for code, task in tasks.items()}).prepare()
    except CycleError as exc:
        errors.append((tasks[exc.args[1][0]]["row"], "前提作業が循環しています。"))
    return list(tasks.values()), sorted(errors)


def append(conn, project_id, tasks, actor_id=None):
    existing, assignees, names = _project_options(conn, project_id)
    for name, members in names.items():
        if len(members) == 1:
            assignees.setdefault(name, members[0])
    reserved = {code.split(".")[0] for code in existing}
    reserved.update(row["code"].split(".")[0] for row in conn.execute(
        "SELECT code FROM work_items WHERE project_id=?", (project_id,),
    ))
    roots = {task["code"] for task in tasks if not task["parent"]}
    root_codes = {root: root for root in roots - reserved}
    next_root = 1
    for root in sorted(roots & reserved, key=int):
        while str(next_root) in reserved or str(next_root) in roots:
            next_root += 1
        root_codes[root] = str(next_root)
        next_root += 1

    item_ids = {}
    for task in sorted(tasks, key=lambda task: tuple(map(int, task["code"].split(".")))):
        root, dot, suffix = task["code"].partition(".")
        name = task["owner"]
        if name == "-":
            name = ""
        if name and name not in assignees:
            assignees[name] = wbs_assignees.save_assignee(conn, project_id, {
                "affiliation": "社内", "role": "担当", "name": name,
            }, actor_id=actor_id)
        result = records.save_work_item(conn, project_id, {
            "code": root_codes[root] + dot + suffix, "name": task["name"], "owner_member_id": assignees.get(name),
            "parent_id": item_ids.get(task["parent"]), "planned_start": task["start"], "planned_end": task["end"],
        }, actor_id)
        item_ids[task["code"]] = result["item_id"]
    references = existing | item_ids
    conn.executemany(
        "INSERT INTO work_item_dependencies(project_id,predecessor_id,successor_id) VALUES(?,?,?)",
        [(project_id, references[link], item_ids[task["code"]]) for task in tasks for link in task["links"]],
    )
    records.sync_parent_plan_dates(conn, project_id)
    return list(item_ids.values())
