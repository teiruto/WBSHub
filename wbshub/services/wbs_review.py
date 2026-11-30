from uuid import uuid4

from .. import clock
from . import records

TASK_STATES = {"not_started": "未着手", "in_progress": "着手中", "done": "完了", "unscheduled": "計画未設定"}
STRATEGIES = {
    "none": "対応不要",
    "monitor": "経過観察",
    "crashing": "クラッシング（人員・費用の追加）",
    "fast_tracking": "ファストトラッキング（並行化）",
    "scope": "スコープ削減・優先度見直し",
    "reallocate": "担当・リソースの再配分",
    "lag": "依存関係・リード／ラグの見直し",
    "efficiency": "効率化・標準化・流用",
    "unblock": "ブロック解消・エスカレーション",
    "reschedule": "期限の再合意・計画の見直し",
    "split": "成果物の分割・段階リリース",
    "other": "その他（メモに記入）",
}
PASSIVE_STRATEGIES = {"none", "monitor"}
IMPACT_SCOPES = {
    "task": "当該作業のみ",
    "successors": "後続作業・他工程",
    "schedule": "マイルストーン・納期",
    "resources": "担当・工数",
    "deliverables": "成果物・品質",
    "budget": "コスト・予算",
    "stakeholders": "顧客・関係者",
    "external": "他チーム・外部連携",
    "unknown": "影響範囲は確認中",
    "none": "影響なし",
}
EXCLUSIVE_SCOPES = {"task", "unknown", "none"}


def manual_risks(conn, project_id):
    return [dict(row) for row in conn.execute("""
        SELECT r.id, r.task_id, r.description
        FROM wbs_manual_risks r JOIN work_items w ON w.id=r.task_id
        WHERE w.project_id=? AND w.archived=0
        ORDER BY r.id DESC
        """, (project_id,))]


def add_manual_risk(conn, project_id, task_id, description):
    if not description.strip():
        raise ValueError("リスクの内容を入力してください。")
    cursor = conn.execute(
        "INSERT INTO wbs_manual_risks(task_id,description,created_at) "
        "SELECT id,?,? FROM work_items WHERE project_id=? AND id=? AND archived=0",
        (description.strip(), clock.iso(), project_id, task_id),
    )
    if not cursor.rowcount:
        raise ValueError("対象の作業を選択してください。")
    return cursor.lastrowid


def schedule_impact(items, task_id, as_of):
    def delay(planned, actual):
        baseline = clock.parse_date(item.get(planned))
        reached = clock.parse_date(item.get(actual))
        return max(0, (min(reached or as_of, as_of) - baseline).days) if baseline else None

    item = items[task_id]
    successors = {}
    for key, row in items.items():
        for edge in row.get("predecessors", ()):
            successors.setdefault(edge["predecessor_id"], []).append(key)
    visited = {task_id}
    waiting = list(successors.get(task_id, ()))
    pending = set()
    while waiting:
        key = waiting.pop()
        if key in visited:
            continue
        visited.add(key)
        waiting.extend(successors.get(key, ()))
        finish = clock.parse_date(items[key].get("actual_end"))
        if finish is None or finish > as_of:
            pending.add(key)
    return delay("planned_start", "actual_start"), delay("planned_end", "actual_end"), [
        row for key, row in items.items() if key in pending
    ]


def progress_reference_date(rule, manual_date=None, *, today=None):
    today = today or clock.today()
    if rule == "manual":
        return manual_date or today
    return today


def task_state(item, as_of):
    start, end, started, finished = (clock.parse_date(item.get(key)) for key in
                                     ("planned_start", "planned_end", "actual_start", "actual_end"))
    if finished:
        return "done", ""
    state = "in_progress" if started else "not_started" if start and end else "unscheduled"
    if started and end and end < as_of:
        return state, "完了遅延"
    if start and end and (started > start if started else start <= as_of):
        return state, "着手遅延"
    return state, ""


def task_actuals(data, before, edited):
    """Reconcile input changes before writing back to the shared task record."""
    start, end = data["actual_start"], data["actual_end"]
    percent = data["progress_pct"]
    if "progress_pct" in edited:
        if percent and not start and "actual_start" not in edited and (not end or percent < 100):
            start = clock.date_str()
        if "actual_end" not in edited:
            end = (end or clock.date_str()) if percent == 100 else None
    if end:
        percent = 100
    elif ("actual_end" in edited and before["actual_end"]) or ("actual_start" in edited and not start):
        percent = 0
    status = "done" if end else "in_progress" if start else "not_started"
    return dict(actual_start=start, actual_end=end, progress_pct=percent, status=status)


def record_execution(conn, project_id, item_id, *, confirm_only=False):
    if confirm_only and conn.execute(
        "SELECT 1 FROM work_items WHERE project_id=? AND id=? AND archived=0 AND execution_current=1",
        (project_id, item_id),
    ).fetchone():
        return
    updated = conn.execute(
        "UPDATE work_items SET execution_id=?, execution_current=1 WHERE project_id=? AND id=? AND archived=0",
        (uuid4().hex, project_id, item_id),
    )
    if not updated.rowcount:
        raise ValueError("Planで作業を作成し、対象の行を選んでください。")
    records.invalidate_ancestor_execution(conn, item_id)


def current_execution_id(conn, project_id, item_id):
    item = conn.execute(
        "SELECT execution_id FROM work_items WHERE project_id=? AND id=? AND archived=0 AND execution_current=1",
        (project_id, item_id),
    ).fetchone()
    return item["execution_id"] if item else None


def invalidate_execution(conn, project_id, item_ids):
    for item_id in dict.fromkeys(item_ids):
        conn.execute(
            "UPDATE work_items SET execution_current=0 WHERE id=? AND project_id=? AND execution_current=1",
            (item_id, project_id),
        )
        records.invalidate_ancestor_execution(conn, item_id)


def reviews(conn, project_id, source_id=None, *, pending=False):
    sql = """SELECT r.*, w.code, w.name, w.owner_member_id,
                    a.code AS action_code, a.name AS action_name, a.archived AS action_archived, a.status AS action_status
             FROM wbs_reviews r JOIN work_items w ON w.id=r.source_id
             LEFT JOIN work_items a ON a.id=r.action_id WHERE w.project_id=?"""
    params = [project_id]
    if source_id is not None:
        sql += " AND r.source_id=?"
        params.append(source_id)
    if pending:
        sql += " AND r.needs_action=1 AND r.acted_at IS NULL AND w.archived=0"
    return [dict(row) for row in conn.execute(sql + " ORDER BY r.id DESC", params)]


def record_check(conn, project_id, source_id, note, needs_action, context="", *, strategy=""):
    note = note.strip()
    if strategy:
        if strategy not in STRATEGIES:
            raise ValueError("対応手法を選び直してください。")
        needs_action = strategy not in PASSIVE_STRATEGIES
    if not note and (needs_action or not context):
        raise ValueError("対応が必要な理由を入力してください。" if needs_action else "確認メモを入力してください。")
    result = conn.execute(
        "INSERT INTO wbs_reviews(source_id,checked_at,observation,needs_action,context,strategy) "
        "SELECT id,?,?,?,?,? FROM work_items WHERE project_id=? AND id=? AND archived=0",
        (clock.iso(), note, int(needs_action), context, strategy, project_id, source_id),
    )
    if not result.rowcount:
        raise ValueError("対象の作業を再選択してください。")
    return result.lastrowid


def record_checklist(conn, project_id, source_id, note, context, strategies, scopes, *, execution_id=None):
    strategies = tuple(dict.fromkeys(strategies))
    scopes = tuple(dict.fromkeys(scopes))
    if set(strategies) - STRATEGIES.keys() or ("none" in strategies and len(strategies) > 1):
        raise ValueError("対応手法を選択してください。「対応不要」は単独で選択します。")
    if set(scopes) - IMPACT_SCOPES.keys() or (len(scopes) > 1 and EXCLUSIVE_SCOPES.intersection(scopes)):
        raise ValueError("影響範囲を選んでください。「当該作業のみ」「影響範囲は確認中」「影響なし」は単独で選択します。")
    note = note.strip()
    if not (note or context or strategies or scopes):
        raise ValueError("確認内容を入力してください。")
    strategies = strategies or ("",)
    group = uuid4().hex
    checked_at = clock.iso()
    impact_scopes = ",".join(scopes)
    result = conn.executemany(
        "INSERT INTO wbs_reviews(source_id,checked_at,observation,context,strategy,needs_action,review_group,impact_scopes,execution_id) "
        "SELECT id,?,?,?,?,?,?,?,? FROM work_items WHERE project_id=? AND id=? AND archived=0",
        [(checked_at, note, context, strategy, int(bool(strategy) and strategy not in PASSIVE_STRATEGIES), group, impact_scopes, execution_id, project_id, source_id)
         for strategy in reversed(strategies)],
    )
    if result.rowcount != len(strategies):
        raise ValueError("対象の作業を再選択してください。")
    return group


def policy_choices(conn, project_id):
    return conn.execute("""
        SELECT r.id FROM wbs_reviews r JOIN work_items w ON w.id=r.source_id
        WHERE w.project_id=? AND w.archived=0 AND r.approved_at IS NULL AND r.strategy!=''
        """, (project_id,))


def approve_policy(conn, project_id, review_id):
    result = conn.execute("""
        UPDATE wbs_reviews SET approved_at=?
        WHERE id=? AND approved_at IS NULL AND strategy!=''
          AND source_id IN (SELECT id FROM work_items WHERE project_id=? AND archived=0)
        """, (clock.iso(), review_id, project_id))
    if not result.rowcount:
        raise ValueError("対応手法を選び直してください。")


def record_policy(conn, project_id, source_id, strategy, note):
    if strategy not in STRATEGIES:
        raise ValueError("対応手法を選択してください。")
    execution_id = current_execution_id(conn, project_id, source_id)
    group = record_checklist(conn, project_id, source_id, note, "", (strategy,), (), execution_id=execution_id)
    conn.execute("UPDATE wbs_reviews SET approved_at=? WHERE review_group=?", (clock.iso(), group))


def create_action(conn, project_id, review_id, name, member_id, due, actor_id=None):
    day = clock.parse_date(due)
    if not name.strip() or day is None:
        raise ValueError("改善作業名と実施日（yyyy/mm/dd）を入力してください。")
    source = conn.execute(
        "SELECT w.parent_id,r.strategy FROM wbs_reviews r JOIN work_items w ON w.id=r.source_id "
        "WHERE r.id=? AND w.project_id=? AND w.archived=0 AND r.needs_action=1 AND r.acted_at IS NULL",
        (review_id, project_id),
    ).fetchone()
    if not source:
        raise ValueError("この確認メモは対応済み、または対象外です。")
    strategy = source["strategy"]
    if strategy not in STRATEGIES or strategy in PASSIVE_STRATEGIES:
        raise ValueError("改善作業に使う対応手法を選んでください。")
    parent_id = source["parent_id"]
    key = records.save_work_item(conn, project_id, {
        "code": records.next_work_item_code(conn, project_id, parent_id),
        "parent_id": parent_id, "name": name.strip(), "owner_member_id": member_id,
        "planned_start": day, "planned_end": day,
    }, actor_id)["item_id"]
    updated = conn.execute("UPDATE wbs_reviews SET action_id=?,acted_at=?,strategy=? WHERE id=? AND acted_at IS NULL",
                           (key, clock.iso(), strategy, review_id))
    if not updated.rowcount:
        raise ValueError("この確認メモにはすでに改善作業が登録されています。")
    return key
