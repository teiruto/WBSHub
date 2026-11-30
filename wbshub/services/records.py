import json
import secrets
from graphlib import TopologicalSorter

from .. import clock
from ..db import log_audit
from . import entities, wbs_planning, work_calendar


_UNCHANGED = object()


def _actor_name(conn, actor_id: int | None) -> str:
    if not actor_id:
        return "PM"
    row = conn.execute("SELECT name FROM members WHERE id = ?", (actor_id,)).fetchone()
    return row["name"] if row else "PM"


def _int_or_none(value):
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None






def _status_label(value: str | None) -> str:
    return entities.STATUS_LABELS.get(value or "", value or "-")


def _validated_date(value, label):
    if value is None or str(value).strip() == "":
        return None
    parsed = clock.parse_date(value)
    if not parsed:
        raise ValueError(f"{label}は yyyy/mm/dd 形式で入力してください")
    return parsed


def _validate_work_item_member(conn, project_id, member_id, label):
    if member_id is None:
        return None
    exists = conn.execute(
        "SELECT 1 FROM members WHERE id = ? AND project_id = ? AND active = 1",
        (member_id, project_id),
    ).fetchone()
    if not exists:
        raise ValueError(f"{label}がこのプロジェクトの有効なメンバーではありません")
    return member_id


def _dependency_would_cycle(conn, project_id, successor_id, predecessors):
    edges = conn.execute(
        "SELECT predecessor_id, successor_id FROM work_item_dependencies "
        "WHERE project_id = ? AND successor_id != ?",
        (project_id, successor_id),
    ).fetchall()
    graph = {}
    for edge in edges:
        graph.setdefault(edge["predecessor_id"], set()).add(edge["successor_id"])
    for predecessor_id in predecessors:
        graph.setdefault(predecessor_id, set()).add(successor_id)
    for predecessor_id in predecessors:
        pending = [successor_id]
        visited = set()
        while pending:
            current = pending.pop()
            if current == predecessor_id:
                return True
            if current in visited:
                continue
            visited.add(current)
            pending.extend(graph.get(current, ()))
    return False


def _deleted_predecessor(conn, project_id, item_id, text):
    """Resolve a shown "1.1（削除済み）" back to the hidden row, preferring the one this task already depends on."""
    from ..repository import DELETED_PREDECESSOR_SUFFIX

    if not text.endswith(DELETED_PREDECESSOR_SUFFIX):
        return None
    label = text[:-len(DELETED_PREDECESSOR_SUFFIX)].strip()
    rows = conn.execute(
        "SELECT id FROM work_items WHERE project_id=? AND archived=1 AND substr(code,1,?)=?",
        (project_id, len(label) + 1, f"{label}~"),
    ).fetchall()
    linked = {row["predecessor_id"] for row in conn.execute(
        "SELECT predecessor_id FROM work_item_dependencies WHERE successor_id=?", (item_id,))} if item_id else set()
    current = [row for row in rows if row["id"] in linked]
    if len(current) == 1 or len(rows) == 1:
        return (current or rows)[0]
    if rows:
        raise ValueError(f"削除済みの前提タスク {label} が複数あるため特定できません")
    return None


def invalidate_ancestor_execution(conn, item_id):
    conn.execute("""
        WITH RECURSIVE parents(id) AS (
            SELECT parent_id FROM work_items WHERE id=?
            UNION
            SELECT w.parent_id FROM work_items w JOIN parents p ON w.id=p.id
        )
        UPDATE work_items SET execution_current=0 WHERE id IN (SELECT id FROM parents) AND execution_current=1
        """, (item_id,))


def save_work_item(conn, project_id: int, data: dict, actor_id: int | None = None, approved_change=False,
                   *, preserve_plan_dates=False, preserve_progress=False) -> dict:
    item_id = _int_or_none(data.get("id"))
    code = str(data.get("code") or "").strip()
    name = str(data.get("name") or "").strip()
    kind = str(data.get("kind") or "task")
    status = str(data.get("status") or "not_started")
    if not code or not name:
        raise ValueError("WBSコードと作業項目名は必須です")
    if kind not in ("task", "milestone", "deliverable"):
        raise ValueError("作業種別が正しくありません")
    if status not in ("not_started", "in_progress", "blocked", "done"):
        raise ValueError("状態が正しくありません")
    duplicate = conn.execute(
        "SELECT id FROM work_items WHERE project_id = ? AND code = ? AND id != COALESCE(?, -1)",
        (project_id, code, item_id),
    ).fetchone()
    if duplicate:
        raise ValueError(f"WBSコード {code} は既に使われています")

    parent_id = _int_or_none(data.get("parent_id"))
    if parent_id:
        parent = conn.execute("SELECT id, project_id FROM work_items WHERE id = ?", (parent_id,)).fetchone()
        if not parent or parent["project_id"] != project_id or parent_id == item_id:
            raise ValueError("親項目が正しくありません")
        ancestor = parent
        while ancestor:
            if ancestor["id"] == item_id:
                raise ValueError("親子関係に循環は設定できません")
            ancestor = conn.execute(
                "SELECT p.id, p.project_id FROM work_items child JOIN work_items p ON p.id = child.parent_id WHERE child.id = ?",
                (ancestor["id"],),
            ).fetchone()

    primary_owner = _validate_work_item_member(conn, project_id, _int_or_none(data.get("owner_member_id")), "主担当")
    secondary_owner = _validate_work_item_member(conn, project_id, _int_or_none(data.get("secondary_owner_member_id")), "副担当")
    plan_start = _validated_date(data.get("planned_start"), "計画開始日")
    plan_end = _validated_date(data.get("planned_end"), "計画完了日")
    actual_start = _validated_date(data.get("actual_start"), "実績開始日")
    actual_end = _validated_date(data.get("actual_end"), "実績完了日")
    try:
        duration_raw = data.get("planned_duration")
        duration = int(duration_raw) if duration_raw not in (None, "") else None
    except (TypeError, ValueError) as exc:
        raise ValueError("計画日数は0以上の整数で入力してください") from exc
    if duration is not None and duration < 0:
        raise ValueError("計画日数は0以上で入力してください")
    calendar_state = work_calendar.get_calendar(conn, project_id)
    if preserve_plan_dates and item_id:
        current = conn.execute("SELECT planned_start,planned_end,planned_duration FROM work_items "
                               "WHERE project_id=? AND id=?", (project_id, item_id)).fetchone()
        if not current:
            raise ValueError("WBS項目が見つかりません")
        plan_start = clock.parse_date(current["planned_start"])
        plan_end = clock.parse_date(current["planned_end"])
        duration = current["planned_duration"]
    elif plan_start and duration is not None:
        computed_end = work_calendar.add_workdays(plan_start, duration, calendar_state)
        if plan_end and computed_end != plan_end:
            raise ValueError("計画開始日・計画日数・計画完了日の整合が取れていません")
        plan_end = computed_end
    elif plan_start and plan_end:
        if plan_end < plan_start:
            raise ValueError("計画完了日は計画開始日以降にしてください")
        duration = work_calendar.working_days_between(plan_start, plan_end, calendar_state)
    elif plan_end and not plan_start:
        raise ValueError("計画完了日を設定する場合は計画開始日も入力してください")
    if actual_start and actual_end and actual_end < actual_start:
        raise ValueError("実績完了日は実績開始日以降にしてください")

    try:
        progress_pct = max(0, min(100, int(data.get("progress_pct") or 0)))
    except (TypeError, ValueError) as exc:
        raise ValueError("進捗率は0から100の整数で入力してください") from exc
    if status == "done" and not preserve_progress:
        progress_pct = 100
        actual_end = actual_end or clock.today()
    notes = str(data.get("notes") or "").strip()
    timestamp = clock.iso()

    before_snapshot = None
    remaining_hours = wbs_planning.optional_nonnegative_number(data.get("remaining_hours"), "残工数")
    criteria = str(data.get("completion_criteria") or "").strip()
    if item_id:
        before = conn.execute("SELECT * FROM work_items WHERE id = ? AND project_id = ?", (item_id, project_id)).fetchone()
        if not before:
            raise ValueError("WBS項目が見つかりません")
        before_snapshot = dict(before)
        if "remaining_hours" not in data:
            remaining_hours = before["remaining_hours"]
        if "completion_criteria" not in data:
            criteria = before["completion_criteria"]
        conn.execute(
            "UPDATE work_items SET parent_id=?, code=?, name=?, kind=?, owner_member_id=?, "
            "secondary_owner_member_id=?, status=?, progress_pct=?, planned_start=?, planned_duration=?, "
            "planned_end=?, actual_start=?, actual_end=?, notes=?, last_update_at=?, updated_by=? WHERE id=?",
            (
                parent_id, code, name, kind, primary_owner, secondary_owner, status, progress_pct,
                clock.date_str(plan_start) if plan_start else None, duration,
                clock.date_str(plan_end) if plan_end else None, clock.date_str(actual_start) if actual_start else None,
                clock.date_str(actual_end) if actual_end else None, notes, timestamp, actor_id, item_id,
            ),
        )
    else:
        cursor = conn.execute(
            "INSERT INTO work_items(project_id, parent_id, code, name, kind, owner_member_id, "
            "secondary_owner_member_id, status, progress_pct, planned_start, planned_duration, planned_end, "
            "actual_start, actual_end, notes, last_update_at, updated_by, created_at) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                project_id, parent_id, code, name, kind, primary_owner, secondary_owner, status, progress_pct,
                clock.date_str(plan_start) if plan_start else None, duration,
                clock.date_str(plan_end) if plan_end else None, clock.date_str(actual_start) if actual_start else None,
                clock.date_str(actual_end) if actual_end else None, notes, timestamp, actor_id, timestamp,
            ),
        )
        item_id = cursor.lastrowid
        if parent_id:
            invalidate_ancestor_execution(conn, item_id)
    conn.execute(
        "UPDATE work_items SET remaining_hours=?, completion_criteria=? WHERE id=?",
        (None if status == "done" and not preserve_progress else remaining_hours, criteria, item_id),
    )

    predecessor_codes = data.get("predecessor_codes") or []
    if isinstance(predecessor_codes, str):
        predecessor_codes = [code.strip() for code in predecessor_codes.replace(";", ",").split(",") if code.strip()]
    predecessor_ids = []
    for predecessor_code in predecessor_codes:
        row = conn.execute(
            "SELECT id FROM work_items WHERE project_id = ? AND code = ?",
            (project_id, str(predecessor_code).strip()),
        ).fetchone()
        if not row:
            row = _deleted_predecessor(conn, project_id, item_id, str(predecessor_code).strip())
        if not row:
            raise ValueError(f"前提タスク {predecessor_code} が見つかりません")
        if row["id"] == item_id:
            raise ValueError("自分自身を前提タスクにはできません")
        predecessor_ids.append(row["id"])
    predecessor_ids = sorted(set(predecessor_ids))
    if _dependency_would_cycle(conn, project_id, item_id, predecessor_ids):
        raise ValueError("前提タスクに循環ができるため保存できません")
    existing_ids = sorted(row["predecessor_id"] for row in conn.execute(
        "SELECT predecessor_id FROM work_item_dependencies WHERE successor_id=?", (item_id,)
    ))
    if existing_ids != predecessor_ids:
        conn.execute("DELETE FROM work_item_dependencies WHERE successor_id = ?", (item_id,))
        for predecessor_id in predecessor_ids:
            conn.execute(
                "INSERT INTO work_item_dependencies(project_id, predecessor_id, successor_id) VALUES(?, ?, ?)",
                (project_id, predecessor_id, item_id),
            )
    after_snapshot = dict(conn.execute("SELECT * FROM work_items WHERE id=?", (item_id,)).fetchone())
    audited_fields = ("code", "name", "parent_id", "kind", "owner_member_id", "secondary_owner_member_id",
                      "status", "progress_pct", "planned_start", "planned_duration", "planned_end",
                      "actual_start", "actual_end", "notes", "remaining_hours", "completion_criteria")
    field_changes = {field: {"before": before_snapshot.get(field) if before_snapshot else None, "after": after_snapshot.get(field)}
                     for field in audited_fields
                     if before_snapshot is None or before_snapshot.get(field) != after_snapshot.get(field)}
    log_audit(
        conn,
        project_id,
        _actor_name(conn, actor_id),
        "save_work_item",
        "work_item",
        item_id,
        json.dumps({"code": code, "name": name, "predecessors": predecessor_codes, "changes": field_changes}, ensure_ascii=False),
    )
    return {"item_id": item_id, "created": not bool(data.get("id"))}


def next_work_item_code(conn, project_id: int, parent_id: int | None = None) -> str:
    rows = [dict(row) for row in conn.execute(
        "SELECT id,code FROM work_items WHERE project_id=?", (project_id,)
    ).fetchall()]
    if parent_id:
        parent = next((item for item in rows if item["id"] == parent_id), None)
        if not parent:
            raise ValueError("親WBS項目が見つかりません")
        prefix = f"{parent['code']}."
        suffixes = [
            int(item["code"][len(prefix):])
            for item in rows
            if item["code"].startswith(prefix) and item["code"][len(prefix):].isdigit()
        ]
        return f"{prefix}{max(suffixes, default=0) + 1}"
    roots = [int(item["code"]) for item in rows if item["code"].isdigit()]
    return str(max(roots, default=0) + 1)


def insert_work_item_before(conn, project_id: int, target_id: int, actor_id: int | None = None,
                            name: str = "新しい作業項目") -> dict:
    from .. import repository

    items = repository.get_work_items(conn, project_id)
    target = next((item for item in items if item["id"] == target_id), None)
    if not target:
        raise ValueError("挿入位置のWBS項目が見つかりません")
    parent_id = target["parent_id"]
    siblings = [item for item in items if item["parent_id"] == parent_id]
    result = save_work_item(conn, project_id, {
        "code": next_work_item_code(conn, project_id, parent_id), "name": name,
        "parent_id": parent_id,
    }, actor_id)
    ids = [item["id"] for item in siblings]
    ids.insert(ids.index(target_id), result["item_id"])
    conn.executemany("UPDATE work_items SET sort_order=? WHERE id=?", [(index, item_id) for index, item_id in enumerate(ids)])
    renumber_wbs(conn, project_id)
    return result


def _wbs_number_assignments(groups, reserved):
    assignments = {}

    def visit(parent_id, prefix):
        index = 0
        for key in groups.get(parent_id, []):
            index += 1
            code = f"{prefix}.{index}" if prefix else str(index)
            while code in reserved:
                index += 1
                code = f"{prefix}.{index}" if prefix else str(index)
            assignments[key] = code
            visit(key, code)

    visit(None, "")
    if len(assignments) != sum(map(len, groups.values())):
        raise ValueError("WBSの階層が不正です")
    return assignments


def sync_parent_plan_dates(conn, project_id):
    """Store each parent's plan dates as the range rolled up from its children."""
    from .. import repository

    stored = {row["id"]: (row["planned_start"], row["planned_duration"], row["planned_end"]) for row in conn.execute(
        "SELECT id,planned_start,planned_duration,planned_end FROM work_items WHERE project_id=? AND archived=0",
        (project_id,))}
    changes = [
        (item["planned_start"], item["planned_duration"], item["planned_end"], item["id"], project_id)
        for item in repository.get_work_items(conn, project_id, rollup_plan=True)
        if not item["is_leaf"]
        and stored.get(item["id"]) != (item["planned_start"], item["planned_duration"], item["planned_end"])
    ]
    conn.executemany("UPDATE work_items SET planned_start=?,planned_duration=?,planned_end=? WHERE id=? AND project_id=?",
                     changes)
    return len(changes)


def place_work_items_after(conn, project_id, item_ids, anchor_id):
    """Move sibling rows directly below the anchor row and renumber the WBS."""
    from .. import repository

    items = repository.get_work_items(conn, project_id)
    by_id = {item["id"]: item for item in items}
    if anchor_id not in by_id or any(key not in by_id for key in item_ids):
        raise ValueError("追加先の行が見つかりません")
    parent_id = by_id[anchor_id]["parent_id"]
    if any(by_id[key]["parent_id"] != parent_id for key in item_ids):
        raise ValueError("追加先と同じ階層の行だけを並べ替えられます")
    moving = list(dict.fromkeys(item_ids))
    siblings = [item["id"] for item in items if item["parent_id"] == parent_id and item["id"] not in moving]
    position = siblings.index(anchor_id) + 1
    siblings[position:position] = moving
    conn.executemany("UPDATE work_items SET sort_order=? WHERE id=? AND project_id=?",
                     [(index, key, project_id) for index, key in enumerate(siblings)])
    renumber_wbs(conn, project_id)


def group_work_items(conn, project_id, item_ids, name, actor_id=None, *, visible_ids=None):
    """Group adjacent sibling rows; with visible_ids, rows hidden by filters do not break adjacency."""
    from .. import repository

    items = repository.get_work_items(conn, project_id)
    by_id = {item["id"]: item for item in items}
    selected = set(item_ids)
    if not selected <= by_id.keys():
        raise ValueError("選択した作業が変更されました。行を選び直してください。")

    def has_selected_parent(item_id):
        parent = by_id[item_id]["parent_id"]
        while parent in by_id:
            if parent in selected:
                return True
            parent = by_id[parent]["parent_id"]
        return False

    roots = {item_id for item_id in selected if not has_selected_parent(item_id)}
    parents = {by_id[item_id]["parent_id"] for item_id in roots}
    if len(roots) < 2 or len(parents) != 1:
        raise ValueError("同じ親の下に並ぶ2行以上を選択してください。")
    parent_id, = parents
    siblings = [item["id"] for item in items if item["parent_id"] == parent_id]
    shown = set(visible_ids) | roots if visible_ids is not None else set(siblings)
    shown_siblings = [item_id for item_id in siblings if item_id in shown]
    positions = [index for index, item_id in enumerate(shown_siblings) if item_id in roots]
    first, last = positions[0], positions[-1]
    if last-first+1 != len(roots):
        raise ValueError("間の行も含めて連続した範囲を選択してください。")

    grouped = [item_id for item_id in siblings if item_id in roots]
    group_id = save_work_item(conn, project_id, {
        "code": next_work_item_code(conn, project_id, parent_id), "name": name,
        "parent_id": parent_id,
    }, actor_id)["item_id"]
    # Rows hidden between the selected rows stay at the same level, right after the new group.
    start = siblings.index(grouped[0])
    siblings = [item_id for item_id in siblings if item_id not in roots]
    siblings.insert(start, group_id)
    conn.executemany("UPDATE work_items SET parent_id=?,sort_order=? WHERE id=? AND project_id=?",
                     [(group_id, index, item_id, project_id) for index, item_id in enumerate(grouped)])
    conn.executemany("UPDATE work_items SET sort_order=? WHERE id=? AND project_id=?",
                     [(index, item_id, project_id) for index, item_id in enumerate(siblings)])
    renumber_wbs(conn, project_id)
    log_audit(conn, project_id, _actor_name(conn, actor_id), "group_work_items", "work_item", group_id,
              json.dumps({"item_ids": grouped}, ensure_ascii=False))
    return group_id


def reserved_wbs_codes(conn, project_id):
    return {row["code"] for row in conn.execute("SELECT code FROM work_items WHERE project_id=? AND archived=1", (project_id,))}


def renumber_wbs(conn, project_id):
    from .. import repository
    rows = repository.get_work_items(conn, project_id)
    groups = {}
    for row in rows:
        groups.setdefault(row["parent_id"], []).append(row["id"])
    assignments = _wbs_number_assignments(groups, reserved_wbs_codes(conn, project_id))
    changes = {row["code"]: assignments[row["id"]] for row in rows}
    token = secrets.token_hex(12)
    for item_id in assignments:
        conn.execute("UPDATE work_items SET code=? WHERE id=? AND project_id=?", (f"__renumber_{token}_{item_id}", item_id, project_id))
    for item_id, code in assignments.items():
        conn.execute("UPDATE work_items SET code=? WHERE id=? AND project_id=?", (code, item_id, project_id))
    return changes



def _plan_wbs_move(by_id, item_id, target_id, after, as_child):
    item, target = by_id.get(item_id), by_id.get(target_id)
    if not item or not target:
        raise ValueError("移動する項目が見つかりません")
    if item_id == target_id:
        raise ValueError("自分自身の下へ移動できません")
    new_parent = target_id if as_child else target["parent_id"]
    ancestor = new_parent
    while ancestor is not None:
        if ancestor == item_id:
            raise ValueError("自分の子孫の下へ移動できません")
        ancestor = by_id[ancestor]["parent_id"]
    siblings = [row["id"] for row in by_id.values() if row["parent_id"] == new_parent]
    original = siblings[:]
    if item_id in siblings:
        siblings.remove(item_id)
    if as_child:
        siblings.append(item_id)
    else:
        siblings.insert(siblings.index(target_id) + int(after), item_id)
    changed = siblings != original or item["parent_id"] != new_parent
    return new_parent, siblings, changed




def selected_wbs_roots(by_id, item_ids):
    selected = set(item_ids)
    roots = []
    for key, row in by_id.items():
        if key not in selected:
            continue
        parent = row["parent_id"]
        while parent in by_id and parent not in selected:
            parent = by_id[parent]["parent_id"]
        if parent not in selected:
            roots.append(key)
    return roots


def _plan_wbs_row_move(by_id, item_ids, target_id, after, as_child):
    if not item_ids or not set(item_ids) <= by_id.keys() or target_id not in by_id:
        raise ValueError("移動する行または移動先が見つかりません。")
    roots = selected_wbs_roots(by_id, item_ids)
    moving = set(roots)
    parent = target_id if as_child else by_id[target_id]["parent_id"]
    ancestor = target_id
    while ancestor in by_id:
        if ancestor in moving:
            raise ValueError("移動する行や、その子孫には移動できません。")
        ancestor = by_id[ancestor]["parent_id"]
    groups = {}
    original = []
    for key, row in by_id.items():
        current_parent = row["parent_id"]
        if current_parent == parent:
            original.append(key)
        if key not in moving:
            groups.setdefault(current_parent, []).append(key)
    siblings = groups.setdefault(parent, [])
    index = len(siblings) if as_child else siblings.index(target_id) + int(after)
    siblings[index:index] = roots
    return roots, parent, groups, siblings != original


def preview_wbs_row_move(by_id, reserved, item_ids, target_id, after=False, as_child=False):
    roots, _, groups, _ = _plan_wbs_row_move(by_id, item_ids, target_id, after, as_child)
    codes = _wbs_number_assignments(groups, reserved)
    return {key: codes[key] for key in roots}


def move_wbs_rows(conn, project_id, item_ids, target_id, after=False, actor_id=None, *, as_child=False):
    from .. import repository

    by_id = {item["id"]: item for item in repository.get_work_items(conn, project_id)}
    roots, parent, groups, changed = _plan_wbs_row_move(by_id, item_ids, target_id, after, as_child)
    if not changed:
        return False
    conn.executemany("UPDATE work_items SET parent_id=?,sort_order=? WHERE id=? AND project_id=?",
                     [(parent, index, key, project_id) for index, key in enumerate(groups[parent])])
    changes = renumber_wbs(conn, project_id)
    log_audit(conn, project_id, _actor_name(conn, actor_id), "move_work_item", "work_item", roots[0],
              json.dumps({"item_ids": roots, "target_id": target_id, "after": after, "as_child": as_child, "codes": changes}))
    return True


def move_work_item(conn, project_id: int, item_id: int, target_id: int, after: bool = False, actor_id: int | None = None, as_child: bool = False) -> bool:
    from .. import repository

    items = repository.get_work_items(conn, project_id)
    by_id = {item["id"]: item for item in items}
    new_parent, siblings, changed = _plan_wbs_move(by_id, item_id, target_id, after, as_child)
    if not changed:
        return False
    item = by_id[item_id]
    changes = {}
    if item["parent_id"] != new_parent:
        descendants = []

        def collect(parent_id):
            for row in items:
                if row["parent_id"] == parent_id:
                    descendants.append(row)
                    collect(row["id"])

        collect(item_id)
        moving_ids = {item_id, *(row["id"] for row in descendants)}
        occupied = {row["code"] for row in items if row["id"] not in moving_ids}
        prefix = f"{by_id[new_parent]['code']}." if new_parent else ""
        number = 1
        while f"{prefix}{number}" in occupied:
            number += 1
        assigned = {item_id: f"{prefix}{number}"}
        occupied.add(assigned[item_id])
        for row in descendants:
            child_prefix = assigned[row["parent_id"]] + "."
            number = 1
            while f"{child_prefix}{number}" in occupied:
                number += 1
            assigned[row["id"]] = f"{child_prefix}{number}"
            occupied.add(assigned[row["id"]])
        token = secrets.token_hex(12)
        for moving_id, new_code in assigned.items():
            changes[by_id[moving_id]["code"]] = new_code
            conn.execute("UPDATE work_items SET code=? WHERE id=?", (f"__moving_{moving_id}_{token}", moving_id))
        for moving_id, new_code in assigned.items():
            conn.execute("UPDATE work_items SET code=? WHERE id=?", (new_code, moving_id))
        conn.execute("UPDATE work_items SET parent_id=? WHERE id=? AND project_id=?", (new_parent, item_id, project_id))
    conn.executemany("UPDATE work_items SET sort_order=? WHERE id=? AND project_id=?",
                     [(index, row_id, project_id) for index, row_id in enumerate(siblings)])
    changes.update(renumber_wbs(conn, project_id))
    log_audit(conn, project_id, _actor_name(conn, actor_id), "move_work_item", "work_item", item_id,
              json.dumps({"target_id": target_id, "after": after, "as_child": as_child, "codes": changes}, ensure_ascii=False))
    return True


def _wbs_dependency_rows(conn, project_id):
    return [tuple(row) for row in conn.execute(
        "SELECT predecessor_id,successor_id,dependency_type,lag_days FROM work_item_dependencies "
        "WHERE project_id=? ORDER BY predecessor_id,successor_id", (project_id,)
    )]


def capture_wbs_structure(conn, project_id, *, include_dependencies=False):
    rows = [dict(row) for row in conn.execute("SELECT * FROM work_items WHERE project_id=? ORDER BY id", (project_id,))]
    snapshot = {"rows": rows}
    if include_dependencies:
        snapshot["dependencies"] = _wbs_dependency_rows(conn, project_id)
    return snapshot


def restore_wbs_structure(conn, project_id, expected, target, actor_id=None):
    current = capture_wbs_structure(conn, project_id)

    def shape(snapshot):
        return [(row["id"], row["code"], row["parent_id"], row["sort_order"], row.get("archived", 0)) for row in snapshot["rows"]]

    if shape(current) != shape(expected):
        raise ValueError("WBSの階層が変更されたため、この操作は取り消せません")
    current_rows = {row["id"]: row for row in current["rows"]}
    target_rows = {row["id"]: row for row in target["rows"]}
    added = target_rows.keys() - current_rows.keys()
    removed = current_rows.keys() - target_rows.keys()
    if "dependencies" in expected:
        touched = added | removed

        def affected(edges):
            return [edge for edge in edges if edge[0] in touched or edge[1] in touched]

        affected_current = affected(_wbs_dependency_rows(conn, project_id))
        if affected_current != affected(expected["dependencies"]):
            raise ValueError("複製した項目の依存関係が変更されたため、この操作は取り消せません")
        conn.executemany("DELETE FROM work_item_dependencies WHERE project_id=? AND predecessor_id=? AND successor_id=?",
                         [(project_id, predecessor, successor) for predecessor, successor, _, _ in affected_current])
    token = secrets.token_hex(12)
    for item_id in current_rows.keys() & target_rows.keys():
        conn.execute("UPDATE work_items SET code=? WHERE id=? AND project_id=?",
                     (f"__restore_{item_id}_{token}", item_id, project_id))
    creation_order = TopologicalSorter({
        key: [target_rows[key]["parent_id"]] if target_rows[key]["parent_id"] in added else [] for key in added
    }).static_order()
    for item_id in creation_order:
        row = target_rows[item_id]
        columns = list(row)
        conn.execute(f"INSERT INTO work_items ({','.join(columns)}) VALUES ({','.join('?' for _ in columns)})",
                     [row[column] for column in columns])
    for item_id in current_rows.keys() & target_rows.keys():
        if current_rows[item_id]["parent_id"] in removed:
            conn.execute("UPDATE work_items SET parent_id=? WHERE id=? AND project_id=?",
                         (target_rows[item_id]["parent_id"], item_id, project_id))
    removal_order = TopologicalSorter({
        key: [current_rows[key]["parent_id"]] if current_rows[key]["parent_id"] in removed else [] for key in removed
    }).static_order()
    for item_id in reversed(list(removal_order)):
        delete_work_item(conn, project_id, item_id, actor_id)
    for item_id, row in target_rows.items():
        conn.execute("UPDATE work_items SET code=?,parent_id=?,sort_order=?,archived=? WHERE id=? AND project_id=?",
                     (row["code"], row["parent_id"], row["sort_order"], row.get("archived", 0), item_id, project_id))
    if "dependencies" in expected:
        conn.executemany(
            "INSERT INTO work_item_dependencies(project_id,predecessor_id,successor_id,dependency_type,lag_days) VALUES(?,?,?,?,?)",
            [(project_id, *edge) for edge in affected(target["dependencies"])],
        )
    log_audit(conn, project_id, _actor_name(conn, actor_id), "restore_wbs_structure", "project", project_id, "WBS階層の履歴を復元")


def bulk_update_work_items(conn, project_id: int, item_ids: list[int], field: str, value, actor_id: int | None = None) -> None:
    allowed = {"status", "owner_member_id", "secondary_owner_member_id"}
    if field not in allowed:
        raise ValueError("一括変更できない項目です")
    if field == "status" and value not in ("not_started", "in_progress", "blocked", "done"):
        raise ValueError("状態が正しくありません")
    if field in ("owner_member_id", "secondary_owner_member_id"):
        _validate_work_item_member(conn, project_id, value, "担当者")
    for item_id in dict.fromkeys(item_ids):
        row = conn.execute("SELECT * FROM work_items WHERE id=? AND project_id=?", (item_id, project_id)).fetchone()
        if not row:
            raise ValueError("選択した項目が見つかりません")
        timestamp = clock.iso()
        if field == "status" and value == "done":
            conn.execute("UPDATE work_items SET status=?, progress_pct=100, remaining_hours=NULL, actual_end=COALESCE(actual_end, ?), last_update_at=?, updated_by=? WHERE id=?",
                         (value, clock.date_str(), timestamp, actor_id, item_id))
        else:
            conn.execute(f"UPDATE work_items SET {field}=?, last_update_at=?, updated_by=? WHERE id=?",
                         (value, timestamp, actor_id, item_id))
        log_audit(conn, project_id, _actor_name(conn, actor_id), "bulk_update_work_item", "work_item", item_id,
                  json.dumps({"field": field, "before": row[field], "after": value}, ensure_ascii=False))


def preview_wbs_replacement(conn, project_id, field, find, replacement):
    if field not in ("name", "notes"):
        raise ValueError("置換できない項目です")
    if not find:
        raise ValueError("検索文字列を入力してください")
    rows = conn.execute(f"SELECT id,code,name,{field} AS value FROM work_items WHERE project_id=? ORDER BY id", (project_id,))
    result = []
    for row in rows:
        original = row["value"] or ""
        if find not in original:
            continue
        changed = original.replace(find, replacement)
        if field == "name" and not changed.strip():
            raise ValueError(f"{row['code']} の作業項目名が空になるため置換できません")
        if original != changed:
            result.append({"id": row["id"], "code": row["code"], "name": row["name"], "before": original, "after": changed})
    return result


def replace_wbs_text(conn, project_id, field, changes, actor_id=None):
    if field not in ("name", "notes"):
        raise ValueError("置換できない項目です")
    for change in changes:
        cursor = conn.execute(f"UPDATE work_items SET {field}=?,last_update_at=?,updated_by=? "
                              f"WHERE project_id=? AND id=? AND COALESCE({field},'')=?",
                              (change["after"], clock.iso(), actor_id, project_id, change["id"], change["before"]))
        if cursor.rowcount != 1:
            raise ValueError(f"{change['code']} が変更されたため置換できません")
        log_audit(conn, project_id, _actor_name(conn, actor_id), "replace_wbs_text", "work_item", change["id"],
                  json.dumps({"field": field, "before": change["before"], "after": change["after"]}, ensure_ascii=False))


def work_item_record_label(conn, item_id):
    checks = {
        "wbs_reviews": ("source_id=? OR action_id=?", "確認メモ"),
        "wbs_manual_risks": ("task_id=?", "リスク"),
        "status_updates": ("entity_type='work_item' AND entity_id=?", "更新履歴"),
    }
    # Older databases can still have records linked to WBS items.
    legacy = {
        "deliverables": ("work_item_id=?", "成果物"),
        "issues": ("work_item_id=?", "課題"),
        "notifications": ("entity_type='work_item' AND entity_id=?", "通知履歴"),
        "contact_tasks": ("entity_type='work_item' AND entity_id=?", "連絡タスク"),
        "item_shares": ("entity_type='work_item' AND entity_id=?", "共有設定"),
        "governance_conditions": ("work_item_id=?", "運営条件"),
    }
    checks.update((row["name"], legacy[row["name"]]) for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    ) if row["name"] in legacy)
    if "governance_conditions" in checks:
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(governance_conditions)")}
        if "work_item_id" not in columns:
            del checks["governance_conditions"]
    for table, (condition, label) in checks.items():
        params = (item_id,) * condition.count("?")
        if conn.execute(f"SELECT 1 FROM {table} WHERE {condition} LIMIT 1", params).fetchone():
            return label
    return None


def delete_work_item(conn, project_id: int, item_id: int, actor_id: int | None = None) -> None:
    item = conn.execute("SELECT code, name FROM work_items WHERE id=? AND project_id=?", (item_id, project_id)).fetchone()
    if not item:
        raise ValueError("WBS項目が見つかりません")
    if conn.execute("SELECT 1 FROM work_items WHERE parent_id=?", (item_id,)).fetchone():
        raise ValueError("子作業がある項目は削除できません")
    if conn.execute("SELECT 1 FROM work_item_dependencies WHERE predecessor_id=? OR successor_id=?",
                    (item_id, item_id)).fetchone():
        raise ValueError("前提タスクに関連する項目は削除できません")
    label = work_item_record_label(conn, item_id)
    if label:
        raise ValueError(f"{label}がある項目は削除できません")
    conn.execute("DELETE FROM work_items WHERE id=? AND project_id=?", (item_id, project_id))
    log_audit(conn, project_id, _actor_name(conn, actor_id), "delete_work_item", "work_item", item_id,
              json.dumps({"code": item["code"], "name": item["name"]}, ensure_ascii=False))


def _branch_ids(conn, project_id, item_id):
    pending, affected = [item_id], set()
    while pending:
        current = pending.pop()
        if current in affected:
            continue
        affected.add(current)
        pending.extend(row["id"] for row in conn.execute("SELECT id FROM work_items WHERE project_id=? AND parent_id=?", (project_id, current)))
    return affected


def _freeze_sibling_order(conn, project_id):
    """Store the shown order, so a hidden row returns to its place even after its code is released."""
    from .. import repository

    groups = {}
    for item in repository.get_work_items(conn, project_id, include_archived=True):
        groups.setdefault(item["parent_id"], []).append(item["id"])
    conn.executemany("UPDATE work_items SET sort_order=? WHERE id=? AND project_id=?",
                     [(index, key, project_id) for siblings in groups.values() for index, key in enumerate(siblings)])


HIDDEN_CODE_MARK = "~"


def hidden_code_label(code):
    """The code a hidden row had while it was shown."""
    return str(code).split(HIDDEN_CODE_MARK, 1)[0]


def archive_work_item(conn, project_id, item_id, actor_id=None, *, release_codes=False):
    """Hide a row and its descendants while keeping their records.

    With release_codes the hidden rows stop holding their WBS codes, so the remaining rows are renumbered
    without gaps; the hidden rows keep the old code as a label ("1.3~45").
    """
    if not conn.execute("SELECT 1 FROM work_items WHERE project_id=? AND id=?", (project_id, item_id)).fetchone():
        raise ValueError("WBS項目が見つかりません")
    if release_codes:
        _freeze_sibling_order(conn, project_id)
    affected = _archive_branch(conn, project_id, item_id, actor_id, release_codes=release_codes)
    if release_codes:
        renumber_wbs(conn, project_id)
    return len(affected)


def _archive_branch(conn, project_id, item_id, actor_id, *, release_codes):
    affected = _branch_ids(conn, project_id, item_id)
    conn.executemany("UPDATE work_items SET archived=1 WHERE project_id=? AND id=?", [(project_id, key) for key in affected])
    if release_codes:
        changes = {}
        for row in conn.execute(f"SELECT id,code FROM work_items WHERE project_id=? AND id IN ({','.join('?' * len(affected))})",
                                (project_id, *affected)).fetchall():
            if HIDDEN_CODE_MARK not in row["code"]:
                changes[row["code"]] = f"{row['code']}{HIDDEN_CODE_MARK}{row['id']}"
                conn.execute("UPDATE work_items SET code=? WHERE id=? AND project_id=?", (changes[row["code"]], row["id"], project_id))
    log_audit(conn, project_id, _actor_name(conn, actor_id), "archive_work_item", "work_item", item_id, json.dumps(sorted(affected)))
    return affected


def remove_work_item(conn, project_id, item_id, actor_id=None):
    """Delete a row from the WBS; rows with children or records are hidden instead so nothing is lost.

    Returns "deleted" or the number of rows hidden.
    """
    deleted, hidden = remove_work_items(conn, project_id, [item_id], actor_id, include_children=True)
    return "deleted" if deleted else hidden


def _promote_children_of_removed_rows(conn, project_id, selected):
    from .. import repository

    replacements = {}
    next_order = {}
    updates = []
    for row in repository.get_work_items(conn, project_id, include_archived=True):
        key, parent = row["id"], row["parent_id"]
        if key in selected:
            replacements[key] = replacements.get(parent, parent)
        elif not row["archived"]:
            parent = replacements.get(parent, parent)
        order = next_order.get(parent, 0)
        next_order[parent] = order + 1
        updates.append((parent, order, key, project_id))
    conn.executemany("UPDATE work_items SET parent_id=?,sort_order=? WHERE id=? AND project_id=?", updates)


def wbs_child_transfer_targets(items, item_ids):
    """Return active sibling categories for a selection whose children can be transferred."""
    active = {item["id"]: item for item in items if not item.get("archived")}
    selected = set(item_ids)
    parents = {active[key]["parent_id"] for key in selected if key in active}
    with_children = {item["parent_id"] for item in active.values()}
    if not selected <= active.keys() or len(parents) != 1 or not selected & with_children:
        return []
    parent, = parents
    return [item for key, item in active.items() if key not in selected and item["parent_id"] == parent
            and (key in with_children or (parent is None and item["kind"] == "task"))]


def _transfer_children_of_removed_rows(conn, project_id, selected, target_id):
    from .. import repository

    items = repository.get_work_items(conn, project_id, include_archived=True)
    if not any(item["id"] == target_id for item in wbs_child_transfer_targets(items, selected)):
        raise ValueError("移し先にできる同じ階層の分類を選び直してください。")
    existing = [item["id"] for item in items if item["parent_id"] == target_id]
    moving = [item["id"] for item in items if item["parent_id"] in selected and not item["archived"]]
    conn.executemany("UPDATE work_items SET parent_id=?,sort_order=? WHERE id=? AND project_id=?",
                     [(target_id, index, key, project_id) for index, key in enumerate(existing + moving)])


def remove_work_items(conn, project_id, item_ids, actor_id=None, *, include_children=False, transfer_to=None):
    """Remove rows and compact the remaining codes once, in the caller's transaction."""
    selected = set(item_ids)
    if not selected:
        return 0, 0
    rows = {row["id"]: row for row in conn.execute(
        "SELECT id,parent_id,archived FROM work_items WHERE project_id=?", (project_id,))}
    if any(key not in rows or rows[key]["archived"] for key in selected):
        raise ValueError("WBS項目が見つかりません")
    if transfer_to is not None:
        if include_children:
            raise ValueError("子作業の移動と削除を同時に指定できません。")
        _transfer_children_of_removed_rows(conn, project_id, selected, transfer_to)
    if include_children:
        roots = []
        for key in sorted(selected):
            parent = rows[key]["parent_id"]
            while parent in rows and parent not in selected:
                parent = rows[parent]["parent_id"]
            if parent not in selected:
                roots.append(key)
        order = roots
        order_saved = False
    else:
        order = reversed(list(TopologicalSorter({
            key: [rows[key]["parent_id"]] if rows[key]["parent_id"] in selected else [] for key in sorted(selected)
        }).static_order()))
        order_saved = transfer_to is None and any(
            row["parent_id"] in selected and row["id"] not in selected and not row["archived"] for row in rows.values())
        if order_saved:
            _promote_children_of_removed_rows(conn, project_id, selected)

    deleted = 0
    hidden = set()
    for key in order:
        if not conn.execute("SELECT 1 FROM work_items WHERE project_id=? AND parent_id=?", (project_id, key)).fetchone():
            conn.execute("SAVEPOINT remove_work_item")
            try:
                delete_work_item(conn, project_id, key, actor_id)
            except ValueError:
                conn.execute("ROLLBACK TO remove_work_item")
            else:
                deleted += 1
                continue
            finally:
                conn.execute("RELEASE remove_work_item")
        if not order_saved:
            _freeze_sibling_order(conn, project_id)
            order_saved = True
        hidden.update(_archive_branch(conn, project_id, key, actor_id, release_codes=True))
    renumber_wbs(conn, project_id)
    return deleted, sum(not rows[key]["archived"] for key in hidden)


def restore_archived_branch(conn, project_id, item_id, actor_id=None):
    """Show a hidden row again, with its hidden ancestors and the descendants hidden with it."""
    row = conn.execute("SELECT parent_id FROM work_items WHERE project_id=? AND id=? AND archived=1", (project_id, item_id)).fetchone()
    if not row:
        raise ValueError("非表示の作業が見つかりません")
    restored = {key for key in _branch_ids(conn, project_id, item_id)
                if conn.execute("SELECT archived FROM work_items WHERE id=?", (key,)).fetchone()["archived"]}
    parent = row["parent_id"]
    while parent:
        ancestor = conn.execute("SELECT parent_id,archived FROM work_items WHERE project_id=? AND id=?", (project_id, parent)).fetchone()
        if not ancestor:
            break
        if ancestor["archived"]:
            restored.add(parent)
        parent = ancestor["parent_id"]
    conn.executemany("UPDATE work_items SET archived=0 WHERE project_id=? AND id=?", [(project_id, key) for key in restored])
    # Rows hidden with released codes get numbers again from their saved position.
    renumber_wbs(conn, project_id)
    log_audit(conn, project_id, _actor_name(conn, actor_id), "restore_archived_item", "work_item", item_id, json.dumps(sorted(restored)))
    return len(restored)


def restore_archived_item(conn, project_id, item_id, actor_id=None):
    item = conn.execute("SELECT parent_id FROM work_items WHERE project_id=? AND id=? AND archived=1", (project_id, item_id)).fetchone()
    if not item:
        raise ValueError("アーカイブ済み項目が見つかりません")
    parent = item["parent_id"]
    while parent:
        row = conn.execute("SELECT parent_id,archived FROM work_items WHERE project_id=? AND id=?", (project_id, parent)).fetchone()
        if not row or row["archived"]:
            raise ValueError("先に親項目を復元してください")
        parent = row["parent_id"]
    conn.execute("UPDATE work_items SET archived=0 WHERE id=? AND project_id=?", (item_id, project_id))
    log_audit(conn, project_id, _actor_name(conn, actor_id), "restore_archived_item", "work_item", item_id, "復元")


def duplicate_work_item(conn, project_id: int, item_id: int, actor_id: int | None = None) -> dict:
    source = conn.execute(
        "SELECT * FROM work_items WHERE id=? AND project_id=?", (item_id, project_id)
    ).fetchone()
    if not source:
        raise ValueError("複製元のWBS項目が見つかりません")
    source = dict(source)
    new_code = next_work_item_code(conn, project_id, source.get("parent_id"))
    data = {
        "code": new_code,
        "name": f"{source['name']} (コピー)",
        "parent_id": source["parent_id"],
        "kind": source["kind"],
        "owner_member_id": source["owner_member_id"],
        "secondary_owner_member_id": source["secondary_owner_member_id"],
        "status": "not_started",
        "progress_pct": 0,
        "planned_start": source["planned_start"],
        "planned_duration": source["planned_duration"],
        "planned_end": source["planned_end"],
        "actual_start": None,
        "actual_end": None,
        "predecessor_codes": [row["predecessor_code"] for row in conn.execute(
            "SELECT p.code AS predecessor_code FROM work_item_dependencies d "
            "JOIN work_items p ON p.id=d.predecessor_id WHERE d.successor_id=? ORDER BY p.code",
            (item_id,),
        ).fetchall()],
        "notes": source["notes"],
        "completion_criteria": source["completion_criteria"],
    }
    result = save_work_item(conn, project_id, data, actor_id)
    if source["estimated_hours"] is not None:
        wbs_planning.set_estimated_hours(conn, project_id, result["item_id"], source["estimated_hours"],
                                         _actor_name(conn, actor_id))
    return result


def duplicate_work_item_branch(conn, project_id, item_id, actor_id=None, *, place_after_source=False):
    from .. import repository

    items = repository.get_work_items(conn, project_id)
    original_edges = _wbs_dependency_rows(conn, project_id)
    copies = {}
    for source in items:
        key = source["id"]
        root = key == item_id
        if not root and source["parent_id"] not in copies:
            continue
        parent = source["parent_id"] if root else copies[source["parent_id"]]
        copies[key] = save_work_item(conn, project_id, dict(
            source, id=None, parent_id=parent, code=next_work_item_code(conn, project_id, parent),
            name=f"{source['name']} (コピー)" if root else source["name"],
            status="not_started", progress_pct=0, actual_start=None, actual_end=None,
            remaining_hours=None, predecessor_codes=[],
        ), actor_id)["item_id"]
        if source["estimated_hours"] is not None:
            wbs_planning.set_estimated_hours(conn, project_id, copies[key], source["estimated_hours"], _actor_name(conn, actor_id))
    if not copies:
        raise ValueError("複製元のWBS項目が見つかりません")
    conn.executemany(
        "INSERT INTO work_item_dependencies(project_id,predecessor_id,successor_id,dependency_type,lag_days) VALUES(?,?,?,?,?)",
        [(project_id, copies.get(predecessor, predecessor), copies[successor], kind, lag)
         for predecessor, successor, kind, lag in original_edges if successor in copies],
    )
    if place_after_source:
        place_work_items_after(conn, project_id, [copies[item_id]], item_id)
    return copies[item_id]


def update_work_item(
    conn,
    item_id: int,
    actor_id: int | None,
    progress_pct: int | None = None,
    status: str | None = None,
    comment: str | None = None,
    notify_mode: str = "saved",
    recipient_ids: list[int] | None = None,
    channel: str | None = None,
    payload_format: str | None = None,
    settings: dict | None = None,
    remaining_hours=_UNCHANGED,
    actual_dates=None,
) -> dict:
    row = conn.execute("SELECT * FROM work_items WHERE id = ?", (item_id,)).fetchone()
    if not row:
        raise ValueError("WBSが見つかりません")
    before = dict(row)
    if progress_pct is not None:
        progress_pct = max(0, min(100, int(progress_pct)))
    if status is not None and status not in ("not_started", "in_progress", "blocked", "done"):
        raise ValueError("不正な状態です")
    new_progress = before["progress_pct"] if progress_pct is None else progress_pct
    new_status = status or before["status"]
    if new_status == "done":
        new_progress = 100
    elif progress_pct == 100 or (new_progress == 100 and status is None):
        new_status = "done"
    elif new_progress == 100:
        new_progress = 0
    if new_status == "not_started" and new_progress > 0:
        if status == "not_started" and progress_pct is None:
            new_progress = 0
        else:
            new_status = "in_progress"
    remaining = (before["remaining_hours"] if remaining_hours is _UNCHANGED else
                 wbs_planning.optional_nonnegative_number(remaining_hours, "残工数"))
    if new_status == "done":
        remaining = None
    actual_end = before["actual_end"]
    actual_start = before.get("actual_start")
    if (new_status != "not_started" or new_progress > 0) and not actual_start:
        actual_start = clock.date_str()
    if new_status == "done" and not actual_end:
        actual_end = clock.date_str()
    if new_status != "done" and status is not None:
        actual_end = None
    if actual_dates is not None:
        start = _validated_date(actual_dates[0], "実績開始日")
        end = _validated_date(actual_dates[1], "実績完了日")
        if start and end and end < start:
            raise ValueError("実績完了日は実績開始日以降にしてください")
        actual_start = clock.date_str(start) if start else None
        actual_end = clock.date_str(end) if end else None
    timestamp = clock.iso()
    conn.execute(
        "UPDATE work_items SET progress_pct = ?, status = ?, actual_start = ?, actual_end = ?, "
        "last_signal_at = ?, last_update_at = ?, updated_by = ?, remaining_hours = ? WHERE id = ?",
        (new_progress, new_status, actual_start, actual_end, timestamp, timestamp, actor_id, remaining, item_id),
    )
    entities.add_status_update(
        conn,
        before["project_id"],
        "work_item",
        item_id,
        actor_id,
        "desktop",
        new_progress,
        new_status,
        comment,
        None,
        timestamp,
    )
    changes = []
    if new_progress != before["progress_pct"]:
        changes.append(f"進捗 {before['progress_pct']}% → {new_progress}%")
    if new_status != before["status"]:
        changes.append(f"状態 {_status_label(before['status'])} → {_status_label(new_status)}")
    change_text = " / ".join(changes) if changes else "更新"
    log_audit(
        conn,
        before["project_id"],
        _actor_name(conn, actor_id),
        "update",
        "work_item",
        item_id,
        json.dumps({
            "before": {"progress": before["progress_pct"], "status": before["status"], "remaining_hours": before["remaining_hours"]},
            "after": {"progress": new_progress, "status": new_status, "remaining_hours": remaining},
        }, ensure_ascii=False),
    )
    return {"item_id": item_id, "change": change_text, "notifications": []}














def update_manager(conn, member_id: int, manager_id: int | None, actor_id: int | None) -> None:
    member = conn.execute("SELECT * FROM members WHERE id=?", (member_id,)).fetchone()
    if not member:
        raise ValueError("メンバーが見つかりません")
    if manager_id and not conn.execute("SELECT 1 FROM members WHERE id=? AND project_id=? AND active=1", (manager_id, member["project_id"])).fetchone():
        raise ValueError("報告先は同じプロジェクトの有効なメンバーを選んでください")
    if manager_id == member_id:
        raise ValueError("自分自身を上位報告先にはできません")
    if manager_id:
        current = manager_id
        seen = set()
        while current and current not in seen:
            seen.add(current)
            if current == member_id:
                raise ValueError("報告経路が循環します")
            row = conn.execute("SELECT manager_member_id FROM members WHERE id = ?", (current,)).fetchone()
            current = row["manager_member_id"] if row else None
    member = conn.execute("SELECT * FROM members WHERE id = ?", (member_id,)).fetchone()
    if not member:
        raise ValueError("メンバーが見つかりません")
    conn.execute("UPDATE members SET manager_member_id = ? WHERE id = ?", (manager_id, member_id))
    log_audit(
        conn,
        member["project_id"],
        _actor_name(conn, actor_id),
        "update",
        "member",
        member_id,
        json.dumps({"manager_member_id": manager_id}, ensure_ascii=False),
    )
