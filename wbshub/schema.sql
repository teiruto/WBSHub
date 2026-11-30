PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS app_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS projects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    client_name TEXT NOT NULL,
    vendor_name TEXT NOT NULL,
    scope TEXT NOT NULL DEFAULT '',
    start_date TEXT,
    end_date TEXT,
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS companies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('internal', 'customer', 'partner')),
    contact_name TEXT,
    contact_email TEXT,
    timezone TEXT NOT NULL DEFAULT 'Asia/Tokyo',
    notes TEXT,
    UNIQUE (project_id, name)
);

CREATE TABLE IF NOT EXISTS members (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    email TEXT NOT NULL,
    role TEXT NOT NULL,
    employment_type TEXT NOT NULL,
    work_style TEXT NOT NULL,
    timezone TEXT NOT NULL DEFAULT 'Asia/Tokyo',
    language TEXT NOT NULL DEFAULT 'ja',
    is_pm INTEGER NOT NULL DEFAULT 0,
    manager_member_id INTEGER REFERENCES members(id) ON DELETE SET NULL,
    active INTEGER NOT NULL DEFAULT 1,
    daily_capacity_hours REAL CHECK (daily_capacity_hours >= 0),
    start_date TEXT,
    end_date TEXT,
    notes TEXT,
    created_at TEXT NOT NULL,
    UNIQUE (project_id, email)
);

CREATE TABLE IF NOT EXISTS wbs_assignee_details (
    member_id INTEGER PRIMARY KEY REFERENCES members(id) ON DELETE CASCADE,
    affiliation TEXT NOT NULL CHECK (affiliation IN ('internal', 'customer')),
    company_name TEXT NOT NULL,
    personal_name TEXT NOT NULL,
    email TEXT NOT NULL,
    phone TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS work_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    parent_id INTEGER REFERENCES work_items(id) ON DELETE CASCADE,
    code TEXT NOT NULL,
    name TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'task' CHECK (kind IN ('task', 'milestone', 'deliverable')),
    sort_order REAL,
    archived INTEGER NOT NULL DEFAULT 0 CHECK(archived IN (0,1)),
    owner_member_id INTEGER REFERENCES members(id) ON DELETE SET NULL,
    secondary_owner_member_id INTEGER REFERENCES members(id) ON DELETE SET NULL,
    status TEXT NOT NULL DEFAULT 'not_started' CHECK (status IN ('not_started', 'in_progress', 'blocked', 'done')),
    progress_pct INTEGER NOT NULL DEFAULT 0 CHECK (progress_pct BETWEEN 0 AND 100),
    execution_id TEXT,
    execution_current INTEGER NOT NULL DEFAULT 0,
    estimated_hours REAL CHECK (estimated_hours IS NULL OR estimated_hours >= 0),
    remaining_hours REAL CHECK (remaining_hours >= 0),
    completion_criteria TEXT NOT NULL DEFAULT '',
    planned_start TEXT,
    planned_duration INTEGER CHECK (planned_duration IS NULL OR planned_duration >= 0),
    planned_end TEXT,
    baseline_start TEXT,
    baseline_end TEXT,
    actual_start TEXT,
    actual_end TEXT,
    last_signal_at TEXT,
    last_update_at TEXT,
    updated_by INTEGER REFERENCES members(id) ON DELETE SET NULL,
    notes TEXT,
    created_at TEXT NOT NULL,
    UNIQUE (project_id, code)
);

CREATE TABLE IF NOT EXISTS work_item_dependencies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    predecessor_id INTEGER NOT NULL REFERENCES work_items(id) ON DELETE CASCADE,
    successor_id INTEGER NOT NULL REFERENCES work_items(id) ON DELETE CASCADE,
    dependency_type TEXT NOT NULL DEFAULT 'FS' CHECK (dependency_type IN ('FS', 'SS', 'FF', 'SF')),
    lag_days INTEGER NOT NULL DEFAULT 0,
    UNIQUE (predecessor_id, successor_id),
    CHECK (predecessor_id != successor_id)
);

CREATE INDEX IF NOT EXISTS idx_work_item_dependencies_successor
    ON work_item_dependencies(successor_id);

CREATE TABLE IF NOT EXISTS project_calendar_settings (
    project_id INTEGER PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
    weekend_mask INTEGER NOT NULL DEFAULT 96 CHECK (weekend_mask BETWEEN 0 AND 127),
    display_start TEXT,
    display_end TEXT
);

CREATE TABLE IF NOT EXISTS project_holidays (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    holiday_date TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'manual' CHECK (source IN ('manual', 'imported')),
    UNIQUE (project_id, holiday_date)
);

CREATE INDEX IF NOT EXISTS idx_project_holidays_date
    ON project_holidays(project_id, holiday_date);

CREATE TABLE IF NOT EXISTS wbs_view_settings (
    project_id INTEGER PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
    settings_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS wbs_baselines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    actor TEXT NOT NULL,
    created_at TEXT NOT NULL,
    snapshot_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS status_updates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    entity_type TEXT NOT NULL,
    entity_id INTEGER NOT NULL,
    member_id INTEGER REFERENCES members(id) ON DELETE SET NULL,
    source TEXT NOT NULL,
    progress_pct INTEGER,
    status TEXT,
    comment TEXT,
    raw TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER,
    actor TEXT,
    action TEXT NOT NULL,
    entity_type TEXT,
    entity_id INTEGER,
    detail_json TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_members_project ON members(project_id);

CREATE INDEX IF NOT EXISTS idx_work_items_project ON work_items(project_id);

CREATE INDEX IF NOT EXISTS idx_work_items_owner ON work_items(owner_member_id);

CREATE INDEX IF NOT EXISTS idx_status_updates_entity ON status_updates(entity_type, entity_id);

CREATE TABLE IF NOT EXISTS wbs_manual_risks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL REFERENCES work_items(id) ON DELETE CASCADE,
    description TEXT NOT NULL CHECK (length(trim(description)) > 0),
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_wbs_manual_risks_task ON wbs_manual_risks(task_id);

CREATE TABLE IF NOT EXISTS wbs_reviews (
    id INTEGER PRIMARY KEY,
    source_id INTEGER NOT NULL REFERENCES work_items(id) ON DELETE CASCADE,
    checked_at TEXT NOT NULL,
    observation TEXT NOT NULL,
    context TEXT NOT NULL,
    strategy TEXT NOT NULL DEFAULT '',
    review_group TEXT NOT NULL DEFAULT '',
    impact_scopes TEXT NOT NULL DEFAULT '',
    needs_action INTEGER NOT NULL CHECK(needs_action IN (0,1)),
    action_id INTEGER REFERENCES work_items(id) ON DELETE SET NULL,
    execution_id TEXT,
    approved_at TEXT,
    acted_at TEXT
);

CREATE INDEX IF NOT EXISTS wbs_reviews_source ON wbs_reviews(source_id,id);
