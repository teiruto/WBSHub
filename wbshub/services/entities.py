
ENTITY_LABELS = {
    "work_item": "WBS",
    "deliverable": "成果物",
    "issue": "課題",
    "risk": "リスク",
    "finding": "指摘",
    "change_request": "変更要求",
    "project": "プロジェクト",
}

STATUS_LABELS = {
    "not_started": "未着手",
    "in_progress": "進行中",
    "blocked": "ブロック",
    "done": "完了",
    "waiting": "待ち",
    "open": "未対応",
    "resolved": "解決済み",
    "closed": "クローズ",
    "identified": "識別",
    "analyzing": "分析中",
    "mitigating": "対応中",
    "occurred": "発生",
    "pending": "未検収",
    "accepted": "検収済み",
    "rejected": "差戻し",
    "draft": "草稿",
    "submitted": "提出済み",
    "in_review": "レビュー中",
    "approved": "承認",
    "rework": "修正中",
    "requested": "起案",
    "assessing": "評価中",
    "approved_cr": "承認",
}

PRIORITY_LABELS = {"high": "高", "medium": "中", "low": "低"}
SEVERITY_LABELS = {"high": "高", "medium": "中", "low": "低"}
ISSUE_STATUS_LABELS = {
    "open": "起票",
    "in_progress": "対応中",
    "waiting": "先方待ち",
    "resolved": "解決済み",
    "closed": "クローズ",
}
RISK_STATUS_LABELS = {
    "identified": "識別",
    "analyzing": "分析中",
    "mitigating": "対応中",
    "occurred": "発生",
    "closed": "クローズ",
}
EMPLOYMENT_LABELS = {
    "正社員": "正社員",
    "準委任": "準委任",
    "請負": "請負",
    "派遣": "派遣",
    "客先": "客先",
    "業務委託": "業務委託",
}
FORMAT_LABELS = {"text": "本文のみ", "xlsx": "Excel添付", "csv": "CSV添付"}
CONTRACT_LABELS = {
    "employment": "雇用",
    "quasi_mandate": "準委任",
    "fixed_price": "請負",
    "dispatch": "派遣",
    "other": "その他",
}
WAITING_LABELS = {
    "none": "なし",
    "customer": "客先",
    "prime": "元請け",
    "partner": "協力会社",
    "internal": "社内",
}
DIRECTION_LABELS = {"push": "本人発信", "pull": "PM確認", "passive": "観測のみ"}
CHANNEL_LABELS = {"email": "メール", "slack": "Slack", "teams": "Teams", "none": "なし"}
CHANNEL_OPTIONS = {"protocol": "プロトコル準拠", "email": "メール", "slack": "Slack", "teams": "Teams"}
NOTIFY_LABELS = {"none": "通知しない", "digest": "まとめて", "immediate": "即時"}
EVENT_LABELS = {
    "status_update": "進捗確認",
    "weekly_report": "週次報告",
    "issue": "課題",
    "risk": "リスク",
    "deliverable": "成果物",
    "escalation": "エスカレーション",
    "meeting_poll": "会議日程調整",
}


def _row(row) -> dict:
    return dict(row) if row is not None else {}






def add_status_update(
    conn,
    project_id: int,
    entity_type: str,
    entity_id: int,
    member_id: int | None,
    source: str,
    progress_pct: int | None,
    status: str | None,
    comment: str | None,
    raw: str | None,
    created_at: str,
) -> None:
    conn.execute(
        "INSERT INTO status_updates(project_id, entity_type, entity_id, member_id, source, "
        "progress_pct, status, comment, raw, created_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (project_id, entity_type, entity_id, member_id, source, progress_pct, status, comment, raw, created_at),
    )


