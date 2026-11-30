"""Baseline and dependency diagnostics for project schedules."""
import json
import math
from datetime import date, timedelta
from graphlib import CycleError, TopologicalSorter

from .. import clock, repository
from ..db import log_audit
from . import work_calendar


# Hours a member works per working day unless their own capacity is set.
DEFAULT_DAILY_CAPACITY_HOURS = 8


def optional_nonnegative_number(raw, label, maximum=None):
    if raw is None or str(raw).strip() == "":
        return None
    bounds = "0以上" if maximum is None else f"0〜{maximum}"
    message = f"{label}は{bounds}の数値で入力してください"
    try:
        value = float(raw)
    except (ValueError, TypeError, OverflowError) as exc:
        raise ValueError(message) from exc
    if not math.isfinite(value) or value < 0 or (maximum is not None and value > maximum):
        raise ValueError(message)
    return value


def set_estimated_hours(conn, project_id, item_id, hours, actor="PM"):
    row = conn.execute("SELECT id, estimated_hours FROM work_items WHERE project_id=? AND id=?",
                       (project_id, item_id)).fetchone()
    if not row:
        raise ValueError("WBS項目が見つかりません")
    value = optional_nonnegative_number(hours, "見積工数")
    conn.execute("UPDATE work_items SET estimated_hours=? WHERE id=? AND project_id=?", (value, item_id, project_id))
    log_audit(conn, project_id, actor, "set_estimated_hours", "work_item", item_id,
              json.dumps({"before": row["estimated_hours"], "after": value}, ensure_ascii=False))


def set_member_capacity(conn, project_id, member_id, hours, actor="PM"):
    value = optional_nonnegative_number(hours, "1稼働日の稼働可能時間", 24)
    row = conn.execute("SELECT daily_capacity_hours FROM members WHERE project_id=? AND id=?",
                       (project_id, member_id)).fetchone()
    if not row:
        raise ValueError("担当者が見つかりません")
    conn.execute("UPDATE members SET daily_capacity_hours=? WHERE project_id=? AND id=?",
                 (value, project_id, member_id))
    log_audit(conn, project_id, actor, "set_daily_capacity_hours", "member", member_id,
              json.dumps({"before": row["daily_capacity_hours"], "after": value}))


def workload_summary(conn, project_id):
    rows = [dict(row) for row in conn.execute(
        "SELECT w.id,w.code,w.name,w.owner_member_id,w.secondary_owner_member_id, "
        "w.estimated_hours,w.remaining_hours,w.status,w.planned_start,w.planned_end FROM work_items w "
        "WHERE w.project_id=? AND w.archived=0 AND NOT EXISTS (SELECT 1 FROM work_items child WHERE child.parent_id=w.id AND child.archived=0) "
        "ORDER BY w.code", (project_id,)
    )]
    members = {row["id"]: row for row in conn.execute(
        "SELECT id,name,daily_capacity_hours FROM members WHERE project_id=?", (project_id,)
    )}
    calendar = work_calendar.get_calendar(conn, project_id)
    daily_capacity = DEFAULT_DAILY_CAPACITY_HOURS
    totals = {}
    allocations = []
    for item in rows:
        primary, secondary = item["owner_member_id"], item["secondary_owner_member_id"]
        if primary is not None and secondary is not None and primary != secondary:
            shares = [(primary, 0.5), (secondary, 0.5)]
        else:
            shares = [(primary if primary is not None else secondary, 1)]
        for member_id, fraction in shares:
            if fraction == 0:
                continue
            row = dict(item)
            for field in ("estimated_hours", "remaining_hours"):
                if row[field] is not None:
                    row[field] *= fraction
            if row["status"] == "done":
                row["remaining_hours"] = 0.0
            allocations.append((member_id, row))
    for key, row in allocations:
        member = members.get(key)
        capacity = member["daily_capacity_hours"] if member else None
        group = totals.setdefault(key, {
            "member_id": key, "name": member["name"] if member else "未割当",
            "daily_capacity": daily_capacity if capacity is None else capacity,
            "hours": 0.0, "missing": 0, "remaining": 0.0, "remaining_missing": 0,
            "unscheduled": 0, "items": [], "weeks": {},
        })
        group["items"].append(row)
        if row["remaining_hours"] is None:
            group["remaining_missing"] += 1
        else:
            group["remaining"] += row["remaining_hours"]
        if row["estimated_hours"] is None:
            group["missing"] += 1
        else:
            group["hours"] += row["estimated_hours"]
            start, end = clock.parse_date(row["planned_start"]), clock.parse_date(row["planned_end"])
            if not start or not end or end < start or (end - start).days > 3660:
                group["unscheduled"] += 1
                continue
            days = []
            day = start
            while day <= end:
                if work_calendar.is_workday(day, calendar):
                    days.append(day)
                day += timedelta(days=1)
            if not days:
                group["unscheduled"] += 1
                continue
            daily_hours = row["estimated_hours"] / len(days)
            for day in days:
                week = day - timedelta(days=day.weekday())
                group["weeks"][week] = group["weeks"].get(week, 0.0) + daily_hours
    for group in totals.values():
        weeks = []
        for start, hours in sorted(group["weeks"].items()):
            capacity = (sum(work_calendar.is_workday(start + timedelta(days=offset), calendar) for offset in range(7))
                        * group["daily_capacity"])
            weeks.append({"start": start.isoformat(), "hours": hours, "capacity": capacity,
                          "overloaded": group["member_id"] is not None and hours > capacity + 1e-9})
        group["weeks"] = weeks
    return sorted(totals.values(), key=lambda group: (group["member_id"] is None, group["name"]))


def _working_start(day, duration, calendar, direction=1):
    if not duration:
        return day
    for _ in range(3661):
        if work_calendar.is_workday(day, calendar):
            return day
        day += timedelta(days=direction)
    raise ValueError("稼働日が見つかりません")


def _required_event(source, dependency, lag, predecessor_duration, calendar):
    fs_offset = int(dependency == "FS" and predecessor_duration != 0)
    required = source + timedelta(days=lag + fs_offset)
    return _working_start(required, fs_offset, calendar)


def _start_for_finish(lower, required, duration, calendar):
    lo, hi = lower.toordinal(), max(lower, required).toordinal()
    while lo < hi:
        mid = (lo + hi) // 2
        day = date.fromordinal(mid)
        if work_calendar.add_workdays(day, duration, calendar) >= required:
            hi = mid
        else:
            lo = mid + 1
    return _working_start(date.fromordinal(lo), duration, calendar)


def critical_path(conn, project_id):
    """Calculate earliest/latest dates and calendar-day float for the current plan."""
    items = repository.get_work_items(conn, project_id)
    edges = [dict(row) for row in conn.execute(
        "SELECT d.predecessor_id,d.successor_id,d.dependency_type,d.lag_days FROM work_item_dependencies d "
        "JOIN work_items p ON p.id=d.predecessor_id JOIN work_items s ON s.id=d.successor_id "
        "WHERE d.project_id=? AND p.archived=0 AND s.archived=0",
        (project_id,),
    )]
    by_id = {item["id"]: item for item in items}
    nodes = {item["id"] for item in items if item["is_leaf"]}
    nodes |= {edge["predecessor_id"] for edge in edges} | {edge["successor_id"] for edge in edges}
    if not nodes:
        raise ValueError("分析対象の作業項目がありません")
    if any(node not in by_id or by_id[node].get("planned_duration") is None or not clock.parse_date(by_id[node].get("planned_start")) for node in nodes):
        raise ValueError("分析対象の全項目に計画開始日と計画日数を設定してください")
    if any(int(by_id[node]["planned_duration"]) > 3660 for node in nodes):
        raise ValueError("計画日数が長すぎるため分析できません")
    calendar = work_calendar.get_calendar(conn, project_id)
    if len(calendar["weekend_days"]) == 7:
        raise ValueError("稼働日がないため分析できません")

    def finish(start, duration):
        return work_calendar.add_workdays(start, duration, calendar)

    incoming = {node: 0 for node in nodes}
    predecessors = {node: [] for node in nodes}
    outgoing = {node: [] for node in nodes}
    for edge in edges:
        outgoing[edge["predecessor_id"]].append(edge)
        predecessors[edge["successor_id"]].append(edge)
        incoming[edge["successor_id"]] += 1
    queue = sorted(node for node in nodes if incoming[node] == 0)
    order, earliest = [], {}
    while queue:
        node = queue.pop(0)
        order.append(node)
        duration = int(by_id[node]["planned_duration"])
        start = _working_start(clock.parse_date(by_id[node]["planned_start"]), duration, calendar)
        for edge in predecessors[node]:
            predecessor = earliest[edge["predecessor_id"]]
            source = predecessor["end"] if edge["dependency_type"][0] == "F" else predecessor["start"]
            required = _required_event(source, edge["dependency_type"], edge["lag_days"],
                                       by_id[edge["predecessor_id"]]["planned_duration"], calendar)
            if edge["dependency_type"][1] == "S":
                start = _working_start(max(start, required), duration, calendar)
            else:
                start = _start_for_finish(start, required, duration, calendar)
        earliest[node] = {"start": start, "end": finish(start, duration)}
        for edge in outgoing[node]:
            successor = edge["successor_id"]
            incoming[successor] -= 1
            if incoming[successor] == 0:
                queue.append(successor)
                queue.sort()
    if len(order) != len(nodes):
        raise ValueError("前提タスクに循環があります")
    planned_ends = [clock.parse_date(by_id[node].get("planned_end")) for node in nodes]
    project_finish = max([entry["end"] for entry in earliest.values()] + [end for end in planned_ends if end])
    latest = {}
    for node in reversed(order):
        duration = int(by_id[node]["planned_duration"])

        def allowed(day):
            end = finish(day, duration)
            if end > project_finish:
                return False
            for edge in outgoing[node]:
                target = latest[edge["successor_id"]]
                source_event = end if edge["dependency_type"][0] == "F" else day
                target_event = target["end"] if edge["dependency_type"][1] == "F" else target["start"]
                required = _required_event(source_event, edge["dependency_type"], edge["lag_days"], duration, calendar)
                if required > target_event:
                    return False
            return True

        lo, hi = earliest[node]["start"].toordinal(), project_finish.toordinal()
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if allowed(date.fromordinal(mid)):
                lo = mid
            else:
                hi = mid - 1
        start = _working_start(date.fromordinal(lo), duration, calendar, direction=-1)
        latest[node] = {"start": start, "end": finish(start, duration)}
    details = []
    for node in order:
        slack = (latest[node]["start"] - earliest[node]["start"]).days
        details.append({**by_id[node], "earliest_start": earliest[node]["start"].isoformat(),
                        "earliest_end": earliest[node]["end"].isoformat(),
                        "latest_start": latest[node]["start"].isoformat(),
                        "latest_end": latest[node]["end"].isoformat(), "float_days": slack})
    return {"items": [item for item in details if item["float_days"] == 0],
            "details": details, "project_finish": project_finish.isoformat()}


def _schedule_rows(conn, project_id):
    return [dict(row) for row in conn.execute(
        "SELECT w.id,w.code,w.name,w.planned_start,w.planned_end,w.planned_duration,w.baseline_start,w.baseline_end,"
        "w.kind,w.parent_id,parent.code AS parent_code,w.completion_criteria,w.archived "
        "FROM work_items w LEFT JOIN work_items parent ON parent.id=w.parent_id "
        "WHERE w.project_id=? ORDER BY w.id", (project_id,)
    )]


def capture_baseline(conn, project_id, actor="PM", name=None):
    rows = [row for row in _schedule_rows(conn, project_id) if not row["archived"]]
    conn.execute("INSERT INTO wbs_baselines(project_id,name,actor,created_at,snapshot_json) VALUES(?,?,?,?,?)",
                 (project_id, name or clock.iso(), actor, clock.iso(), json.dumps(rows, ensure_ascii=False)))
    conn.execute(
        "UPDATE work_items SET baseline_start=CASE WHEN archived=0 THEN planned_start END, "
        "baseline_end=CASE WHEN archived=0 THEN planned_end END WHERE project_id=?",
        (project_id,),
    )
    log_audit(conn, project_id, actor, "capture_wbs_baseline", "project", project_id,
              json.dumps({"item_count": len(rows)}, ensure_ascii=False))
    return len(rows)


def list_baselines(conn, project_id):
    return [dict(row) for row in conn.execute(
        "SELECT id,name,created_at FROM wbs_baselines WHERE project_id=? ORDER BY id DESC", (project_id,),
    )]


def baseline_snapshot(conn, project_id, baseline_id=None):
    if baseline_id is None:
        row = conn.execute(
            "SELECT snapshot_json FROM wbs_baselines WHERE project_id=? ORDER BY id DESC LIMIT 1", (project_id,),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT snapshot_json FROM wbs_baselines WHERE id=? AND project_id=?", (baseline_id, project_id),
        ).fetchone()
    return json.loads(row["snapshot_json"]) if row else None


def analyze_schedule(conn, project_id, baseline_id=None):
    all_rows = _schedule_rows(conn, project_id)
    rows = [row for row in all_rows if not row["archived"]]
    archived_ids = {row["id"] for row in all_rows if row["archived"]}
    by_id = {row["id"]: row for row in rows}
    baseline = None
    if baseline_id is not None:
        snapshot = baseline_snapshot(conn, project_id, baseline_id)
        if snapshot is None:
            raise ValueError("基準計画が見つかりません")
        baseline = {row["id"]: row for row in snapshot}
        for row in rows:
            original = baseline.get(row["id"], {})
            row["baseline_start"] = original.get("planned_start")
            row["baseline_end"] = original.get("planned_end")
    changes = []
    scope_changes = []
    for row in rows:
        original = (baseline or {}).get(row["id"], {})
        fields = {}
        for field, display_field in (
            ("code", "code"), ("name", "name"), ("kind", "kind"),
            ("parent_id", "parent_code"),
            ("completion_criteria", "completion_criteria"),
        ):
            if field in original and original[field] != row[field]:
                fields[field] = (original.get(display_field), row[display_field])
        if fields:
            scope_changes.append({**row, "fields": fields})
        delta = {}
        for field in ("start", "end"):
            base = clock.parse_date(row.get("baseline_" + field))
            planned = clock.parse_date(row.get("planned_" + field))
            if base and planned and base != planned:
                delta[field + "_days"] = (planned - base).days
            elif baseline is not None and row["id"] in baseline and bool(base) != bool(planned):
                delta[field + "_state"] = "設定解除" if base else "新規設定"
        if delta:
            changes.append({**row, **delta})
    issues = []
    calendar = work_calendar.get_calendar(conn, project_id)
    for edge in conn.execute(
        "SELECT predecessor_id, successor_id, dependency_type, lag_days FROM work_item_dependencies WHERE project_id=?",
        (project_id,),
    ):
        predecessor = by_id.get(edge["predecessor_id"])
        successor = by_id.get(edge["successor_id"])
        if not predecessor or not successor:
            continue
        dependency = edge["dependency_type"]
        first_field = "planned_end" if dependency[0] == "F" else "planned_start"
        second_field = "planned_end" if dependency[1] == "F" else "planned_start"
        first = clock.parse_date(predecessor.get(first_field))
        second = clock.parse_date(successor.get(second_field))
        if first is None or second is None:
            continue
        duration = predecessor.get("planned_duration")
        if duration is None and predecessor["kind"] == "milestone":
            duration = 0
        earliest = _required_event(first, dependency, edge["lag_days"], duration, calendar)
        if second < earliest:
            issues.append({"predecessor": predecessor, "successor": successor, "type": dependency,
                           "lag_days": edge["lag_days"], "earliest": earliest.isoformat(),
                           "actual": second.isoformat()})
    return {"changes": changes, "scope_changes": scope_changes, "dependency_issues": issues,
            "added": [row for row in rows if baseline is not None and row["id"] not in baseline],
            "removed": [{**row, "is_archived": key in archived_ids}
                        for key, row in (baseline or {}).items() if key not in by_id]}


def successor_shifts(conn, project_id, source_id=None):
    """Preview later dates while keeping each shifted leaf's working-day duration."""
    items = repository.get_work_items(conn, project_id, rollup_plan=True)
    by_id = {item["id"]: item for item in items}
    calendar = work_calendar.get_calendar(conn, project_id)
    leaves = {key: [] for key in by_id}
    ancestors = {}
    dates, durations = {}, {}
    for item in items:
        key = item["id"]
        if not item["is_leaf"]:
            continue
        start, finish = map(clock.parse_date, (item["planned_start"], item["planned_end"]))
        if item["kind"] == "milestone" and start and not finish:
            finish = start
        dates[key] = start, finish
        durations[key] = (work_calendar.working_days_between(start, finish, calendar)
                          if start and finish and item["planned_duration"] is None else item["planned_duration"])
        parents = []
        current = key
        while current is not None:
            leaves[current].append(key)
            current = by_id[current].get("parent_id")
            if current is not None:
                parents.append(current)
        ancestors[key] = parents

    incoming = {key: [] for key in by_id}
    outgoing = {key: set() for key in by_id}
    for item in items:
        key = item["id"]
        for link in item["predecessors"]:
            predecessor = link["predecessor_id"]
            if predecessor in by_id:
                incoming[key].append(link)
                outgoing[predecessor].add(key)
    try:
        order = list(TopologicalSorter({key: [link["predecessor_id"] for link in links]
                                       for key, links in incoming.items()}).static_order())
    except CycleError as exc:
        raise ValueError("前提作業が循環しています。") from exc

    targets = set(by_id)
    if source_id is not None:
        if source_id not in by_id:
            raise ValueError("作業が見つかりません。")
        targets = set()
        visited = set()
        pending = [(source_id, True)]
        while pending:
            key, expand = pending.pop()
            if (key, expand) in visited:
                continue
            visited.add((key, expand))
            if expand:
                for leaf in leaves[key]:
                    pending.append((leaf, False))
                    pending.extend((parent, False) for parent in ancestors[leaf])
            targets.update(outgoing[key])
            pending.extend((target, True) for target in outgoing[key])
    constraints = [(key, link) for key in order if key in targets for link in incoming[key]]
    original = dates.copy()

    def event(key, side):
        index = int(side == "F")
        choices = [dates[leaf][index] for leaf in leaves[key] if dates[leaf][index] is not None]
        return (max if index else min)(choices, default=None)

    for _ in range(len(constraints) + 1):
        moved = False
        skipped = set()
        for successor, link in constraints:
            predecessor = link["predecessor_id"]
            kind = link["dependency_type"]
            source = event(predecessor, kind[0])
            actual = event(successor, kind[1])
            if source is None or actual is None:
                skipped.add(successor)
                continue
            predecessor_duration = durations.get(predecessor)
            if predecessor_duration is None and by_id[predecessor]["kind"] == "milestone":
                predecessor_duration = 0
            required = _required_event(source, kind, link["lag_days"], predecessor_duration, calendar)
            if actual >= required:
                continue
            scheduled = [key for key in leaves[successor]
                         if all(dates[key]) and durations[key] is not None]
            if not scheduled or (kind[1] == "S" and any(
                    dates[key][0] is not None and dates[key][0] < required
                    for key in set(leaves[successor]) - set(scheduled))):
                skipped.add(successor)
                continue
            if len(calendar["weekend_days"]) == 7 and any(durations[key] for key in scheduled):
                raise ValueError("稼働日がありません。")
            if kind[1] == "S":
                offset = required - actual
            else:
                anchor = max(scheduled, key=lambda key: dates[key][1])
                start = dates[anchor][0]
                offset = _start_for_finish(start, required, durations[anchor], calendar) - start
            for key in scheduled:
                start = _start_for_finish(dates[key][0] + offset, dates[key][1], durations[key], calendar)
                finish = work_calendar.add_workdays(start, durations[key], calendar)
                moved |= (start, finish) != dates[key]
                dates[key] = start, finish
        if not moved:
            break
    else:
        raise ValueError("親子関係と前提が重なり、日程を調整できません。")

    changes = [{"id": key, "code": by_id[key]["code"], "name": by_id[key]["name"],
                "before": original[key], "after": dates[key], "duration": durations[key]}
               for key in dates if dates[key] != original[key]]
    return changes, [by_id[key]["code"] for key in order if key in skipped]


def work_item_risks(conn, project_id, as_of=None, *, items=None):
    today = as_of or clock.today()
    if items is None:
        items = repository.get_work_items(conn, project_id)
    by_code = {item["code"]: item for item in items}
    conflicts = {}
    # A calendar with every weekday disabled cannot be used to calculate FS dates.
    schedule_available = len(work_calendar.get_calendar(conn, project_id)["weekend_days"]) < 7
    issues = analyze_schedule(conn, project_id)["dependency_issues"] if schedule_available else []
    for issue in issues:
        predecessor = issue["predecessor"]["code"]
        conflicts.setdefault(issue["successor"]["id"], []).append(
            f"日程矛盾（前提 {predecessor}、必要日 {issue['earliest']}）"
        )
    def state(item):
        # WBSHub derives the shown state from actual dates; judge risks by the same state.
        return item.get("wbs_state") or item["status"]

    result = []
    for item in items:
        if state(item) == "done":
            continue
        if "wbs_state" in item and item.get("is_leaf") is False:
            # A category only rolls up its tasks; its own row would repeat their risks.
            continue
        reasons = []
        start = clock.days_until(item["planned_start"], today)
        due = clock.days_until(item["planned_end"], today)
        blocked = item["status"] == "blocked"
        overdue = due is not None and due < 0
        if blocked:
            reasons.append("ブロック中")
        if overdue:
            reasons.append(f"期限超過（{-due}日）")
        elif due is not None and due <= 3:
            reasons.append("期限が今日" if due == 0 else f"期限まで{due}日")
        if state(item) == "not_started" and start is not None and start < 0:
            reasons.append("計画開始日を過ぎて未着手")
        if not schedule_available and item["predecessors"]:
            reasons.append("稼働日未設定のため依存日程を判定できません")
        for edge in item["predecessors"]:
            code = edge["predecessor_code"]
            predecessor = by_code.get(code)
            if predecessor is None:
                # WBSHub hides deleted rows that still have records and marks their released code with "~".
                label, hidden = str(code).split("~", 1)[0], "~" in str(code)
                reasons.append(f"前提 {label} が{'削除済み' if hidden else 'アーカイブ済み'}")
            elif edge["dependency_type"] == "FS" and state(predecessor) != "done" and (
                predecessor["status"] == "blocked" or state(item) == "in_progress"
                or any(days is not None and days <= 3 for days in (start, due))
            ):
                reasons.append(f"前提 {code} が未完了")
        reasons.extend(conflicts.get(item["id"], ()))
        if reasons:
            result.append({**item, "reasons": reasons, "urgent": blocked or overdue,
                           "overdue_days": -due if overdue else 0})
    # Most serious first: blocked or overdue, then the longest overdue, then WBS order.
    return sorted(result, key=lambda item: (not item["urgent"], -item["overdue_days"]))
