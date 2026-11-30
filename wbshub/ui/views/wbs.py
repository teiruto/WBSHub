import csv
import copy
import io
import json
import sqlite3
import webbrowser
from pathlib import Path
import tkinter as tk
from datetime import date, timedelta
from tkinter import filedialog, font, ttk
from tkinter.scrolledtext import ScrolledText

from ... import clock, db, repository
from ...adapters import csvfile, print_html, xlsx
from ...services import excel_import, records, wbs_assignees, wbs_planning, wbs_review, work_calendar
from .. import theme
from ..tooltip import add_tooltip
from ..wbs_review import ActDialog, ReviewMemoDialog, review_history
from ..widgets import Card, Modal, ScrollableFrame, TextDialog, form_row, make_form, make_table
from ..wbs_date_picker import DateEntry, WorkspaceDatePicker, color_calendar_icon
from . import common
from .wbs_timeline import TIMELINE_SCALES, WorkTimeline

WORK_STATUS_OPTIONS = ["未着手", "進行中", "ブロック", "完了"]


def _deadline_tag(item, as_of=None):
    """Calculate the WBS deadline indicator independently of manual formatting."""
    if item.get("status") == "done":
        return "done"
    due = clock.parse_date(item.get("planned_end"))
    if due:
        remaining = (due - (as_of or clock.today())).days
        if remaining < 0:
            return "deadline_overdue"
        if remaining <= 3:
            return "deadline_soon"
    return None


def _autofill_values(value, column, count, second=None, calendar=None):
    parsed_date = clock.parse_date(value) if column in (8, 10, 11, 12) else None
    if parsed_date:
        calendar = calendar or {"weekend_days": [5, 6], "holidays": {}}
        if len(calendar["weekend_days"]) == 7:
            raise ValueError("稼働日がないため日付をオートフィルできません")
        next_date = clock.parse_date(second) if second else None
        step = 1
        if next_date and count >= 3:
            if abs((next_date - parsed_date).days) > 3660:
                raise ValueError("日付の増分が大きすぎます")
            if next_date != parsed_date and not work_calendar.is_workday(next_date, calendar):
                raise ValueError("2つ目の日付は稼働日にしてください")
            direction = 1 if next_date >= parsed_date else -1
            day, step = parsed_date, 0
            while day != next_date:
                day += timedelta(days=direction)
                if work_calendar.is_workday(day, calendar):
                    step += direction
        result = [parsed_date.isoformat()]
        current = parsed_date
        for _ in range(1, count):
            remaining = abs(step)
            direction = 1 if step >= 0 else -1
            traversed = 0
            while remaining:
                current += timedelta(days=direction)
                traversed += 1
                if traversed > 36600:
                    raise ValueError("稼働日が見つからないためオートフィルできません")
                if work_calendar.is_workday(current, calendar):
                    remaining -= 1
            result.append(current.isoformat())
        return result
    numeric = value.rstrip("%") if column == 4 else value
    if numeric.isdigit() and column in (4, 9):
        next_number = str(second or "").rstrip("%")
        step = int(next_number) - int(numeric) if count >= 3 and next_number.isdigit() else 1
        return [str(int(numeric) + offset * step) for offset in range(count)]
    return [value] * count


def _row_drop_description(items, source_id, target_id, after, as_child=False):
    source, target = items.get(source_id), items.get(target_id)
    if not source or not target:
        return False, "移動先の行を選んでください"
    parent = target if as_child else items.get(target.get("parent_id"))
    level = f"{parent['code']} {parent['name']} の子項目" if parent else "最上位"
    if source_id == target_id:
        return False, f"移動元と同じ行です（{level}）"
    ancestor_id = target_id if as_child else target.get("parent_id")
    while ancestor_id is not None:
        if ancestor_id == source_id:
            return False, f"移動不可：{level}（自分の子孫）"
        ancestor = items.get(ancestor_id)
        ancestor_id = ancestor.get("parent_id") if ancestor else None
    if as_child:
        return True, f"{level}の末尾に移動（階層変更時はコードを更新）"
    direction = "後" if after else "前"
    return True, f"{level}：{target['code']} {target['name']} の{direction}に移動"


def _column_filter_value(item, column):
    fields = {
        "code": item.get("code"), "name": item.get("name"),
        "status": item.get("status_label"), "progress": f"{item.get('rollup_pct', 0)}%",
        "delay": item.get("delay_label"),
        "predecessor": item.get("predecessor_text"), "owner": item.get("owner_name"),
        "secondary_owner": item.get("secondary_owner_name"),
        "plan_start": common.date_text(item.get("planned_start")),
        "duration": item.get("planned_duration"), "due": common.date_text(item.get("planned_end")),
        "actual_start": common.date_text(item.get("actual_start")),
        "actual_end": common.date_text(item.get("actual_end")),
    }
    value = fields[column]
    return "" if value is None or value == "" or value == "-" else str(value)


def _column_filter_matches(value, condition, *, depth=None):
    level = condition.get("depth")
    if level is not None and depth != level:
        return False
    selected = condition.get("values")
    if selected is not None and value not in selected:
        return False
    query = condition.get("query", "").strip().casefold()
    if not query:
        return True
    value = value.casefold()
    match = condition.get("match")
    if match == "prefix":
        return value.startswith(query)
    if match == "exact":
        return value == query
    return query in value


def _sort_wbs_siblings(items, column, reverse=False):
    groups = {}
    for item in items:
        groups.setdefault(item.get("parent_id"), []).append(item)
    result = []

    def key(item):
        value = _column_filter_value(item, column)
        if column == "code":
            return repository._code_key(value)
        if column in ("progress", "duration"):
            try:
                return float(value.rstrip("%"))
            except ValueError:
                return 0.0
        return value.casefold()

    def visit(parent_id):
        siblings = groups.get(parent_id, [])
        filled = [item for item in siblings if _column_filter_value(item, column)]
        empty = [item for item in siblings if not _column_filter_value(item, column)]
        for item in sorted(filled, key=key, reverse=reverse) + empty:
            result.append(item)
            visit(item["id"])

    visit(None)
    return result if len(result) == len(items) else list(items)


WBS_TABLE_FIELDS = [
    "code", "name", "status", "progress_pct", "predecessor_codes", "owner", "secondary_owner",
    "planned_start", "planned_duration", "planned_end", "actual_start", "actual_end", "delay",
]
# The clam Treeview reserves two pixels at each horizontal edge.
FIXED_TREE_HORIZONTAL_INSET = 4
WBS_HUB_DEFAULT_COLUMNS = ("code", "name", "status", "progress", "owner", "delay")
PROGRESS_FIELDS = {"status", "progress_pct", "actual_start", "actual_end", "remaining_hours"}
PLAN_DATE_FIELDS = {"planned_start", "planned_duration", "planned_end"}
ACTUAL_DATE_FIELDS = {"actual_start", "actual_end"}
ROLLED_UP_DATE_FIELDS = PLAN_DATE_FIELDS | ACTUAL_DATE_FIELDS
ROLLED_UP_FIELDS = ROLLED_UP_DATE_FIELDS | {"progress_pct"}
DATE_FIELDS = (PLAN_DATE_FIELDS - {"planned_duration"}) | ACTUAL_DATE_FIELDS
CLEARABLE_FIELDS = ROLLED_UP_FIELDS | {"owner", "secondary_owner", "predecessor_codes"}
ROW_MOVE_ACTIONS = (("Up", "上へ", "↑"), ("Down", "下へ", "↓"),
                    ("Left", "階層を上げる", "←"), ("Right", "階層を下げる", "→"))
MODE_NAMES = {"structure": "Plan", "progress": "Do", "check": "Check", "act": "Act"}
MODE_GUIDES = {
    "structure": "詳細を表示する作業を1件選択してください。",
    "progress": "作業を選んで「進捗を更新」を押すか、ガントの帯を左右にドラッグして進捗率を変えます。"
                "画面下のボタンで、表示期間の作業だけか全作業かを切り替えられます。",
    "check": "作業を選び、「チェック」で計画と実績を確認します。",
    "act": "対策候補を選ぶか、作業の対応方針を直接決められます。",
}
WBS_SHORTCUTS = [
    ("Ctrl+C", "選択範囲をコピー", "セルをクリックし、Shiftクリックで範囲を選んでコピー", "対応"),
    ("Ctrl+V", "セル範囲を貼り付け", "選択セルを左上としてTSVを貼付", "対応"),
    ("Ctrl+Z", "直前の操作を元に戻す", "直近のWBS追加・編集・複製・貼付を取り消す", "対応"),
    ("Ctrl+Y", "取り消した操作をやり直す", "Ctrl+Zで戻したWBS操作をやり直す", "対応"),
    ("矢印キー", "隣のセルへ移動", "セル／行を移動。階層の開閉は行いません", "対応"),
    ("Tab / Shift+Tab", "次／前のセルへ移動", "編集を保存して次／前のセルを選択", "対応"),
    ("Enter", "入力確定して下へ移動", "セル編集を確定して下の行へ移動", "対応"),
    ("F2", "アクティブセルを編集", "選択中のセルをインライン編集", "対応"),
    ("ダブルクリック", "セルを編集", "クリックしたセルをインライン編集", "対応"),
    ("Ctrl+D", "下方向へコピー", "選択行を複製（新しいWBSコードを採番）", "アプリ向けに変更"),
    ("Insert / Ctrl+N", "行／ブックを追加", "選択行と同じ階層にWBS行を追加", "アプリ向けに変更"),
    ("子行追加", "アウトラインの下位レベル", "選択項目の子として次の番号レベルを追加（1 → 1.1 → 1.1.1）", "アプリ独自"),
    ("Ctrl+F", "検索", "WBS検索欄へ移動", "対応"),
    ("Ctrl+A", "すべて選択", "現在表示中のWBS行を選択", "対応"),
    ("Ctrl+S", "ブックを保存", "変更は自動保存。ショートカットで保存状態を案内", "自動保存"),
    ("Delete", "行を削除／セルをクリア", "Planで選択行を子作業ごと削除。セル選択中は編集可能な値をクリア", "対応"),
    ("Alt+↑／↓／←／→", "行を移動", "Planで上下に移動、または階層を上げ下げ", "対応"),
]


def _gantt_ranges(items, *, rollup_actual=False):
    children = {}
    for item in items:
        children.setdefault(item.get("parent_id"), []).append(item["id"])
    result = {}
    for item in sorted(items, key=lambda row: row.get("depth", 0), reverse=True):
        child_ranges = [result[child_id] for child_id in children.get(item["id"], []) if child_id in result]
        plan_start = clock.parse_date(item.get("planned_start"))
        plan_end = clock.parse_date(item.get("planned_end"))
        actual_start = clock.parse_date(item.get("actual_start"))
        actual_end = clock.parse_date(item.get("actual_end"))
        if (item.get("wbs_state", item.get("status")) in ("in_progress", "blocked") and actual_start and not actual_end
                and not (rollup_actual and child_ranges)):
            actual_end = max(actual_start, clock.today())
        if child_ranges:
            plan_start = plan_start or min((value[0] for value in child_ranges if value[0]), default=None)
            plan_end = plan_end or max((value[1] for value in child_ranges if value[1]), default=None)
            actual_start = actual_start or min((value[2] for value in child_ranges if value[2]), default=None)
            actual_end = actual_end or max((value[3] for value in child_ranges if value[3]), default=None)
        result[item["id"]] = (plan_start, plan_end, actual_start, actual_end)
    return result


class WBSView(ttk.Frame):
    def __init__(self, parent, app, *,
                 defer_initial_column_fit=False):
        super().__init__(parent)
        self.app = app
        self.work_mode = "structure"
        self.progress_date = None
        self.progress_date_rule = "today"
        self.baseline_visible = tk.BooleanVar(self, value=False)
        self.display_baseline_id = None
        self.gantt_scale = "day"
        self.gantt_scale_choice = tk.StringVar(self, value=self.gantt_scale)
        self.gantt_scale_label = tk.StringVar(self, value=TIMELINE_SCALES[self.gantt_scale])
        self.zoom = 100
        self.zoom_label = tk.StringVar(self, value="100%")
        # Do shows only the tasks of the visible Gantt period unless the user asks for every task.
        self.period_filter = True
        self.mode_choice = tk.StringVar(self, value=self.work_mode)
        self._category_labels = []
        self._category_guides = []
        self._outline_job = None
        self._column_fit_job = None
        self._detail_fit_job = None
        self._row_focus_job = None
        self._progress_date_job = None
        self._category_depth = 1
        self._resizing_fixed_heading = False
        self._fixed_column_fill = None
        self.rendered_ids = set()
        self.detail_width = theme.px(300)
        self.detail_editor = None
        self.management_editor = None
        self.column_filter_panel = None
        self._workspace_forms = []
        self._closing_workspace = False
        self.detail_drafts = {}
        self.items = []
        self.by_id = {}
        self._inline_editor = None
        self._undo_stack = []
        self._redo_stack = []
        self._active_item_id = None
        self._active_column = 1
        self._closed_items = set()
        self._operation_anchor = None
        self._operation_drag = None
        self._row_drag = None
        self._hidden_column_widths = {}
        self._management_order = []
        self._column_move_mode = False
        self._moving_column = None
        self._cell_anchor = None
        self._cell_end = None
        self._selection_mode = "rows"
        self._syncing_selection = False
        self._column_filters = {}
        # The hierarchy level belongs to rows, not to a column, so one level applies to the whole sheet.
        self._depth_filter = None
        self._sort_column = None
        self._sort_reverse = False
        self._build()
        self._restore_view_settings()
        self.search_var.trace_add("write", lambda *_args: self.refresh())
        self._apply_zoom_style()
        for pane in (self.tree, self.fixed_tree, self.timeline):
            pane.bind("<Control-MouseWheel>", self._zoom_wheel)
        self._update_column_headings()
        self.refresh(fit_columns=not defer_initial_column_fit)
        if self.work_mode == "structure" and self._active_item_id:
            self.tree.selection_set(str(self._active_item_id))

    def _build(self):
        colors = theme.COLORS
        filters = self.filter_bar = tk.Frame(self, bg=colors["bg"])
        filters.pack(fill="x", pady=(0, 8))
        fields = filters
        self.project_bar = ttk.Frame(filters)
        self.project_bar.pack(side="left")
        fields = self.filter_fields = ttk.Frame(filters)
        fields.pack(side="right")
        ttk.Label(fields, text="検索").pack(side="left")
        self.search_var = tk.StringVar()
        self.search_entry = ttk.Entry(fields, textvariable=self.search_var, width=23)
        self.search_entry.pack(side="left", padx=(6, 14))
        ttk.Label(fields, text="状態").pack(side="left")
        states = list(wbs_review.TASK_STATES.values())
        self.status_combo = ttk.Combobox(fields, state="readonly", width=10, values=["すべて", *states])
        self.status_combo.set("すべて")
        self.status_combo.pack(side="left", padx=(6, 14))
        self.status_combo.bind("<<ComboboxSelected>>", lambda _event: self.refresh())
        reset_actions = filters
        reset_actions = ttk.Frame(fields)
        reset_actions.pack(side="left")
        self.clear_sort_button = ttk.Button(reset_actions, text="並べ替え解除", style="Ghost.TButton",
                                            command=self._clear_sort)
        self.clear_filters_button = ttk.Button(reset_actions, text="絞り込み解除",
                                               style="Ghost.TButton", command=self._reset_filters)

        self.table_tab = ttk.Frame(self)
        self.table_tab.pack(fill="both", expand=True)
        self._build_table_actions()

        footer = self.table_footer = tk.Frame(self.table_tab, bg=colors["bg"])
        footer.pack(side="bottom", fill="x", pady=(5, 0))
        self.lock_icon = tk.PhotoImage(master=self, width=theme.px(14), height=theme.px(14))
        self.unlocked_heading_icon = tk.PhotoImage(master=self, width=self.lock_icon.width(),
                                                   height=self.lock_icon.height())
        # A legend for the lock icon, kept apart from the active-cell text so it is not read as a row state.
        legend = tk.Label(footer, text="＝このモードでは編集できない列", image=self.lock_icon, compound="left",
                          bg=colors["bg"], fg=colors["muted"], font=theme.FONT_TINY, padx=4)
        legend.pack(side="right", padx=(8, 0))
        add_tooltip(legend, "鍵の付いた列は、今のモードでは閲覧のみです。Plan で計画、Do で進捗を編集します。")
        self.active_cell_label = tk.Label(footer, text="", bg=colors["bg"], fg=colors["muted"], font=theme.FONT_TINY)
        self.active_cell_label.pack(side="left")
        self.count_label = tk.Label(footer, text="", bg=colors["bg"], fg=colors["muted"], font=theme.FONT_TINY)
        self.count_label.pack(side="right")
        self.period_toggle = ttk.Button(footer, style="Ghost.TButton", command=self._toggle_period_filter)
        add_tooltip(self.period_toggle, "ガントの表示期間に関係する作業に絞り込みます。")
        ttk.Label(footer, textvariable=self.zoom_label).pack(side="right", padx=8)
        scale_button = ttk.Menubutton(footer, textvariable=self.gantt_scale_label)
        self.gantt_scale_menu = self._make_scale_menu(scale_button)
        scale_button.configure(menu=self.gantt_scale_menu)
        scale_button.pack(side="right", padx=(0, 6))
        add_tooltip(scale_button, "ガントの表示を日・週・月で切り替えます。")
        self.baseline_legend = tk.Label(footer, text="橙の線＝基準計画", font=theme.FONT_TINY,
                                       bg=colors["bg"], fg=colors["amber"])

        from .wbs_panes import WBSPanes
        table_frame = ttk.Frame(self.table_tab)
        self.sheet_panes = WBSPanes(self, table_frame)
        table_frame.rowconfigure(0, weight=1)
        table_parent = self.sheet_panes.bodies["management"]
        management_frame, self.tree = make_table(
            table_parent,
            [
                {"key": "code", "label": "WBS", "width": 76},
                {"key": "name", "label": "作業項目", "width": 240, "stretch": True},
                {"key": "status", "label": "状態", "width": 78},
                {"key": "progress", "label": "進捗", "width": 62, "anchor": "center"},
                {"key": "predecessor", "label": "前提タスク", "width": 84},
                {"key": "owner", "label": "主担当", "width": 105},
                {"key": "secondary_owner", "label": "副担当", "width": 105},
                {"key": "plan_start", "label": "計画開始", "width": 88},
                {"key": "duration", "label": "日数", "width": 54, "anchor": "center"},
                {"key": "due", "label": "計画完了", "width": 88},
                {"key": "actual_start", "label": "実績開始", "width": 88},
                {"key": "actual_end", "label": "実績完了", "width": 88},
            ] + ([{"key": "delay", "label": "遅延", "width": 88}]),
            height=20,
            selectmode="extended",
        )
        management_frame.pack(fill="both", expand=True)
        table_frame.pack(fill="both", expand=True)
        self.tree.configure(show="headings", displaycolumns=tuple(self.tree["columns"])[2:])
        self.tree.heading("#0", text="行")
        self._column_headings = {column: self.tree.heading(column, "text") for column in self.tree["columns"]}
        for column, label in self._column_headings.items():
            self.tree.heading(column, text=f"{label} ▾", command=lambda key=column: self._show_column_filter(key))
        self.tree.column("#0", width=theme.px(52), minwidth=theme.px(40), stretch=False, anchor="center")
        item_frame = self.sheet_panes.bodies["items"]
        self.fixed_tree = ttk.Treeview(item_frame, columns=("code", "name"), displaycolumns=("code", "name"), show="tree headings", selectmode="extended")
        self.fixed_tree.heading("#0", text="行")
        self.fixed_tree.heading("code", text="WBS ▾", command=lambda: self._show_column_filter("code"))
        self.fixed_tree.heading("name", text="作業項目 ▾", command=lambda: self._show_column_filter("name"))
        self.fixed_tree.column("#0", width=theme.px(52), minwidth=theme.px(40), stretch=False, anchor="center")
        self.fixed_tree.column("code", width=theme.px(76), minwidth=theme.px(50), stretch=False)
        self.fixed_tree.column("name", width=theme.px(200), minwidth=theme.px(80), stretch=False)
        self._column_headings.update(code="項番", name="タスク")
        self.fixed_tree.configure(columns=("name", "child_name"), displaycolumns=("name", "child_name"))
        self.fixed_tree.column("#0", width=theme.px(110), minwidth=theme.px(75), anchor="w")
        self.fixed_tree.column("name", width=theme.px(115), minwidth=theme.px(60), stretch=False)
        self.fixed_tree.column("child_name", width=theme.px(140), minwidth=theme.px(60), stretch=False)
        self.fixed_tree.heading("#0", command=lambda: self._show_column_filter("code"))
        self.fixed_tree.heading("name", command=lambda: self._show_column_filter("name"))
        self.fixed_tree.heading("child_name", command=lambda: self._show_column_filter("name"))
        theme.configure_tree_tags(self.fixed_tree)
        ybar = management_frame.grid_slaves(row=0, column=1)[0]
        xbar = management_frame.grid_slaves(row=1, column=0)[0]
        ybar.grid_remove()
        ybar = ttk.Scrollbar(table_frame, orient="vertical", command=self._sheet_yview)
        self.sheet_scrollbar = ybar
        item_scrollbar = ttk.Scrollbar(item_frame, orient="horizontal", command=self.fixed_tree.xview)
        item_scrollbar.grid(row=1, column=0, sticky="ew")
        self.fixed_tree.configure(xscrollcommand=lambda first, last: self._scroll_changed(item_scrollbar, first, last))
        ttk.Frame(self.sheet_panes.bodies["workspace"], height=xbar.winfo_reqheight()).grid(row=1, column=0, sticky="ew")
        self.fixed_tree.grid(row=0, column=0, sticky="nsew")
        self._operation_width = theme.px(48)
        self.fixed_tree.grid_configure(padx=(self._operation_width, 0))
        self.operation_column = tk.Canvas(item_frame, width=self._operation_width, highlightthickness=0)
        self.operation_column.place(in_=self.fixed_tree, x=-self._operation_width, relheight=1)
        for event, handler in (
            ("<Button-1>", self._operation_press), ("<B1-Motion>", self._operation_motion),
            ("<ButtonRelease-1>", self._operation_release), ("<Button-3>", self._operation_menu),
            ("<MouseWheel>", self._fixed_mousewheel), ("<Control-MouseWheel>", self._zoom_wheel),
        ):
            self.operation_column.bind(event, handler)
        self.column_splitter = self.sheet_panes.splitters[0]
        self.detail_panel = tk.Frame(self.sheet_panes.bodies["workspace"], bg=colors["panel"], width=self.detail_width)
        self.detail_panel.pack_propagate(False)
        self.workspace_targets = {
            action: tk.Label(self.detail_panel, font=theme.FONT_BOLD, justify="center",
                             padx=2, pady=4, highlightthickness=1)
            for action in ("promote", "delete")
        }
        self.workspace_drop = self.workspace_targets["promote"]
        self.detail_placeholder = ttk.Label(self.detail_panel, text="詳細を表示する作業を1件選択してください。", wraplength=theme.px(190))
        table_frame.bind("<Configure>", self._fit_fixed_pane, add="+")
        self.fixed_tree.bind("<<TreeviewSelect>>", self._fixed_tree_selected)
        self.fixed_tree.bind("<<TreeviewOpen>>", self._fixed_tree_opened)
        self.fixed_tree.bind("<<TreeviewClose>>", self._fixed_tree_closed)
        self.fixed_tree.bind("<MouseWheel>", self._fixed_mousewheel)
        self.fixed_tree.bind("<Button-3>", self._show_row_menu)
        self.fixed_tree.bind("<ButtonPress-1>", self._row_drag_start, add="+")
        self.fixed_tree.bind("<B1-Motion>", self._row_drag_motion, add="+")
        self.fixed_tree.bind("<ButtonRelease-1>", self._row_drag_end, add="+")
        self.apply_wbs_colors()
        self._drag_line = tk.Frame(self.tree, bg=colors["accent"], height=theme.px(3))
        self._drag_message = tk.Label(self.tree, bg=colors["sidebar"], fg=colors["sidebar_bright"],
                                      font=theme.FONT_SMALL, padx=8, pady=4, anchor="w")
        self._cell_outline = [tk.Frame(self.tree, bg=colors["accent"]) for _ in range(4)]
        self._fixed_cell_outline = [tk.Frame(self.fixed_tree, bg=colors["accent"]) for _ in range(4)]
        self._inactive_cells = []
        self._group_boundary_lines = {self.fixed_tree: [], self.tree: []}
        self._selected_row_lines = {self.fixed_tree: [], self.tree: []}
        self._drag_source_outline = [tk.Frame(self.fixed_tree, bg=colors["red"]) for _ in range(4)]
        self._drag_destination_outline = [tk.Frame(self.fixed_tree, bg=colors["green"]) for _ in range(4)]
        self._drop_hint = tk.Label(self.fixed_tree, bg=colors["sidebar"], fg=colors["sidebar_bright"],
                                   font=theme.FONT_BOLD, padx=8, pady=3)
        self.tree.configure(
            yscrollcommand=lambda first, last: self._scroll_changed(ybar, first, last, vertical=True),
            xscrollcommand=lambda first, last: self._scroll_changed(xbar, first, last),
        )
        self.tree.bind("<Configure>", self._queue_cell_outline, add="+")
        self.tree.bind("<<TreeviewClose>>", self._remember_tree_close)
        self.tree.bind("<<TreeviewOpen>>", self._remember_tree_open)
        self.tree.bind("<<TreeviewSelect>>", self._main_tree_selected, add="+")
        self.tree.bind("<Button-3>", self._show_row_menu)
        self.tree.bind("<ButtonPress-1>", self._row_drag_start, add="+")
        self.tree.bind("<B1-Motion>", self._row_drag_motion, add="+")
        self.tree.bind("<ButtonRelease-1>", self._row_drag_end, add="+")
        self.tree.bind("<Double-1>", self._on_tree_double_click)
        self.tree.bind("<Button-1>", self._on_cell_focus, add="+")
        self.tree.bind("<Return>", self._navigate_enter)
        self.tree.bind("<F2>", self._edit_focused_cell)
        self.tree.bind("<Control-c>", self._copy_rows)
        self.tree.bind("<Control-C>", self._copy_rows)
        self.tree.bind("<Control-v>", self._paste_rows)
        self.tree.bind("<Control-V>", self._paste_rows)
        self.tree.bind("<Control-d>", self._duplicate_selected)
        self.tree.bind("<Control-D>", self._duplicate_selected)
        self.tree.bind("<Control-n>", self._insert_quick_row)
        self.tree.bind("<Control-N>", self._insert_quick_row)
        self.tree.bind("<Insert>", self._insert_quick_row)
        self.tree.bind("<Delete>", self._delete_rows_shortcut)
        for key, _, _ in ROW_MOVE_ACTIONS:
            self.tree.bind(f"<Alt-{key}>", lambda _event, direction=key: self._move_selected_rows(direction))
        self.tree.bind("<Control-z>", self._undo)
        self.tree.bind("<Control-Z>", self._undo)
        self.tree.bind("<Control-y>", self._redo)
        self.tree.bind("<Control-Y>", self._redo)
        self.tree.bind("<Control-f>", self._focus_search)
        self.tree.bind("<Control-F>", self._focus_search)
        self.tree.bind("<Control-a>", self._select_all_visible)
        self.tree.bind("<Control-A>", self._select_all_visible)
        self.tree.bind("<Control-s>", self._auto_saved_shortcut)
        self.tree.bind("<Control-S>", self._auto_saved_shortcut)
        self.tree.bind("<Tab>", lambda event: self._navigate_active(event, 0, 1, wrap=True))
        self.tree.bind("<Shift-Tab>", lambda event: self._navigate_active(event, 0, -1, wrap=True))
        self.tree.bind("<Left>", lambda event: self._navigate_active(event, 0, -1))
        self.tree.bind("<Right>", lambda event: self._navigate_active(event, 0, 1))
        self.tree.bind("<Up>", lambda event: self._navigate_active(event, -1, 0))
        self.tree.bind("<Down>", lambda event: self._navigate_active(event, 1, 0))
        self.tree.bind("<Shift-Left>", lambda event: self._navigate_active(event, 0, -1))
        self.tree.bind("<Shift-Right>", lambda event: self._navigate_active(event, 0, 1))
        self.tree.bind("<Shift-Up>", lambda event: self._navigate_active(event, -1, 0))
        self.tree.bind("<Shift-Down>", lambda event: self._navigate_active(event, 1, 0))
        mouse_bindings = {"<Button-1>", "<Button-3>", "<Double-Button-1>", "<B1-Motion>", "<ButtonRelease-1>",
                          "<Configure>", "<<TreeviewSelect>>", "<<TreeviewOpen>>", "<<TreeviewClose>>"}
        for sequence in self.tree.bind():
            if sequence not in mouse_bindings:
                self.fixed_tree.bind(sequence, self.tree.bind(sequence))
        self.fixed_tree.bind("<Button-1>", self._row_drag_start)
        self.fixed_tree.bind("<Button-1>", self._on_cell_focus, add="+")
        self.fixed_tree.bind("<Double-1>", self._on_tree_double_click)
        self.fixed_tree.bind("<Configure>", self._queue_cell_outline, add="+")
        self._column_move_marker = tk.Frame(self.tree, borderwidth=0)
        self.tree.bind("<ButtonPress-1>", self._start_column_move, add="+")
        self.tree.bind("<B1-Motion>", self._preview_column_move, add="+")
        self.tree.bind("<ButtonRelease-1>", self._finish_column_move, add="+")
        self.tree.bind("<Escape>", self._cancel_column_move, add="+")
        self.fixed_tree.bind("<Button-1>", self._start_fixed_heading_resize, add="+")
        self.fixed_tree.bind("<B1-Motion>", self._resize_fixed_heading, add="+")
        self.fixed_tree.bind("<ButtonRelease-1>", self._end_fixed_heading_resize, add="+")
        self.fixed_tree.bind("<Configure>", self._fixed_geometry_changed, add="+")
        self.fixed_tree.bind("<B1-Motion>", self._queue_cell_outline, add="+")
        self.fixed_tree.bind("<ButtonRelease-1>", self._queue_cell_outline, add="+")
        self.fixed_tree.bind("<Escape>", self._cancel_row_drag)
        for edge in self._fixed_cell_outline:
            self._bind_item_drag_surface(edge)
        gantt_frame = self.sheet_panes.bodies["gantt"]
        self.timeline = WorkTimeline(gantt_frame, self)
        self.timeline.grid(row=0, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(gantt_frame, orient="horizontal", command=self.timeline.xview)
        scrollbar.grid(row=1, column=0, sticky="ew")
        self.timeline.configure(xscrollcommand=self.timeline.on_scroll(scrollbar))
        self.group_headings = {pane: self.sheet_panes.headings[key] for key, pane in (
            ("items", self.fixed_tree), ("workspace", self.detail_panel), ("management", self.tree), ("gantt", self.timeline)
        )}
        self.sheet_panes.reflow()

    def _work_row_tags(self, item):
        tags = ["parent"] if not item["is_leaf"] else []
        if item.get("wbs_state", item["status"]) == "done":
            return [*tags, "done"]
        if self._display_cell(item["id"], "name") == "name":
            return [*tags, f"depth_{theme.wbs_depth_color_index(item['depth'])}"]
        deadline = _deadline_tag(item)
        if item["status"] == "blocked":
            signal = "blocked"
        elif item.get("delay_label") or item["is_overdue"] or deadline == "deadline_overdue":
            signal = "overdue"
        elif deadline == "deadline_soon":
            signal = "deadline_soon_text"
        elif item["kind"] == "milestone":
            signal = "milestone"
        else:
            signal = None
        return [*tags, *([signal] if signal else []), "task_plain"]

    def _row_boundary(self, row):
        """Return the shared color and thickness of a row's top line."""
        item = self.by_id[int(row)]
        depth = item["depth"]
        pane = self.fixed_tree
        previous = pane.prev(row)
        closes_group = previous.isdigit() and pane.item(previous, "open") and bool(pane.get_children(previous))
        if self._display_cell(item["id"], "name") == "name" or closes_group:
            color = theme.WBS_DEPTH_COLORS[theme.wbs_depth_color_index(depth)][1]
        else:
            color = theme.COLORS["muted"] if not depth else theme.COLORS["line"]
        return color, theme.px(1 if depth else 2)

    def apply_wbs_colors(self):
        colors = theme.COLORS
        for pane in (self.tree, self.fixed_tree):
            theme.configure_tree_tags(pane)
            pane.tag_configure("done", background=colors["completed_row"], foreground=colors["completed_text"])
            pane.tag_configure("locked", foreground=colors["muted"])
            pane.tag_configure("deadline_overdue", background=colors["red_soft"], foreground=colors["red"])
            pane.tag_configure("deadline_soon", background=colors["amber_soft"], foreground=colors["text"])
            pane.tag_configure("drag_source", background=colors["accent_soft"], foreground=colors["text"])
            pane.tag_configure("drag_target", background=colors["green_soft"], foreground=colors["text"])
            pane.tag_configure("drag_invalid", background=colors["red_soft"], foreground=colors["red"])
            # A Treeview gives priority to tags created earlier, so the signal color comes before task_plain.
            pane.tag_configure("deadline_soon_text", foreground=colors["amber"])
            pane.tag_configure("task_plain", foreground=colors["task_text"])
            for depth, (background, accent, _) in enumerate(theme.WBS_DEPTH_COLORS):
                pane.tag_configure(f"depth_{depth}", background=background, foreground=accent)
        if hasattr(self, "calendar_icon"):
            color_calendar_icon(self.calendar_icon)
        for x, y, w, h in ((4, 1, 5, 2), (3, 2, 2, 5), (8, 2, 2, 5), (1, 6, 11, 7)):
            self.lock_icon.put(colors["muted"], to=tuple(map(theme.px, (x, y, x+w, y+h))))
        self.lock_icon.put(colors["white"], to=tuple(map(theme.px, (6, 8, 7, 11))))
        if hasattr(self, "timeline"):
            self.sheet_panes.apply_theme()
            self._apply_zoom_style()
            self.timeline.configure(background=colors["white"])
            self.timeline.redraw()
            self._queue_cell_outline()

    def _start_pane_resize(self, event, column=None):
        displayed = self.fixed_tree["displaycolumns"]
        if column is None:
            column = displayed[-1] if displayed else "#0"
        width = self._fixed_column_width(column)
        self._pane_resize_start = (event.x_root, column, width)

    def _resize_pane(self, event):
        start, column, width = self._pane_resize_start
        self._set_split_width(column, width + event.x_root - start)

    def _start_fixed_heading_resize(self, event):
        pane = self.fixed_tree
        if pane.identify_region(event.x, event.y) != "separator":
            return
        column = pane.identify_column(event.x)
        self._start_pane_resize(event, pane.column(column, "id") or "#0")
        self._resizing_fixed_heading = True
        return "break"

    def _resize_fixed_heading(self, event):
        if self._resizing_fixed_heading:
            self._resize_pane(event)
            return "break"

    def _end_fixed_heading_resize(self, event):
        if self._resizing_fixed_heading:
            self._resize_pane(event)
            self._resizing_fixed_heading = False
            return "break"

    def _fixed_column_width(self, column):
        if self._fixed_column_fill and self._fixed_column_fill[0] == column:
            return self._fixed_column_fill[1]
        return self.fixed_tree.column(column, "width")

    def _fixed_items_width(self):
        columns = ("#0", *self.fixed_tree["displaycolumns"])
        return sum(self._fixed_column_width(column) for column in columns) + self._operation_width + FIXED_TREE_HORIZONTAL_INSET

    def _clear_fixed_column_fill(self):
        if self._fixed_column_fill:
            column, width = self._fixed_column_fill
            self._fixed_column_fill = None
            self.fixed_tree.column(column, width=width)

    def _fill_fixed_columns(self):
        pane = self.fixed_tree
        if pane.winfo_width() <= 1:
            return
        columns = ("#0", *pane["displaycolumns"])
        last = columns[-1]
        if self._fixed_column_fill and self._fixed_column_fill[0] != last:
            self._clear_fixed_column_fill()
        base = self._fixed_column_width(last)
        # Fill only the spare pixels. Preserve the measured width for scrolling and layout settings.
        extra = max(0, pane.winfo_width() + self._operation_width - self._fixed_items_width())
        self._fixed_column_fill = (last, base) if extra else None
        if pane.column(last, "width") != base + extra:
            pane.column(last, width=base + extra)
            pane.configure(displaycolumns=pane["displaycolumns"])
            self._queue_cell_outline()

    def _fixed_geometry_changed(self, _event=None):
        self._fill_fixed_columns()
        self.timeline.redraw()

    def _fit_fixed_pane(self, _event=None):
        self._fill_fixed_columns()
        self._fit_detail_width()

    def _queue_detail_fit(self):
        if self._detail_fit_job is None and not self._closing_workspace:
            self._detail_fit_job = self.after_idle(self._fit_detail_after_idle)

    def _fit_detail_after_idle(self):
        self._detail_fit_job = None
        self._fit_detail_width()

    def _fit_detail_width(self):
        total = self.sheet_panes.table.winfo_width()
        if total > 1:
            fixed_width = self._fixed_items_width() if self.sheet_panes._visible("items") else 0
            available = total - fixed_width - self.sheet_scrollbar.winfo_reqwidth() - theme.px(202)
            preferred = self.detail_width if self.work_mode == "structure" else min(self.detail_width, theme.px(215))
            self.detail_panel.configure(width=max(theme.px(90), min(preferred, available)))
        panel = self.column_filter_panel
        width = 0
        if panel:
            width = max(theme.px(245), panel.winfo_reqwidth())
        elif self._workspace_forms:
            panel, minimum = self._workspace_forms[-1]
            width = max(minimum, panel.content.winfo_reqwidth() + theme.px(35), panel.footer.winfo_reqwidth())
        self.sheet_panes.set_workspace_content(panel, width)

    def _set_split_width(self, column, width):
        table_width = self.column_splitter.master.winfo_width()
        if table_width <= 1:
            return
        minimum = self.fixed_tree.column(column, "minwidth")
        fixed_columns = ("#0", *self.fixed_tree["displaycolumns"])
        other_width = sum(self._fixed_column_width(key) for key in fixed_columns if key != column)
        # Keep room for the scrollable columns and vertical scrollbar.
        workspace_minimum = 90 if self.sheet_panes._visible("workspace") else 25
        reserve = self.sheet_scrollbar.winfo_reqwidth() + theme.px(206 + workspace_minimum)
        maximum = table_width - other_width - reserve - (self._operation_width)
        constrained = max(minimum, min(maximum, width))
        if constrained != self._fixed_column_width(column):
            self._clear_fixed_column_fill()
            self.fixed_tree.column(column, width=constrained)
            self._fit_fixed_pane()
            self.timeline.redraw()
            self._queue_cell_outline()

    def _mode_selector(self, toolbar):
        for label, value in (("Plan 項目編集", "structure"), ("Do 進捗更新", "progress"),
                             ("Check 確認", "check"), ("Act 改善", "act")):
            ttk.Radiobutton(toolbar, text=label, value=value, variable=self.mode_choice,
                            command=self._switch_mode).pack(side="left", padx=(0, 5))
        ttk.Separator(toolbar, orient="vertical").pack(side="left", fill="y", padx=(0, 6))

    def _switch_mode(self):
        previous_mode = self.work_mode
        if self._inline_editor:
            self._commit_inline_edit()
            if not self._inline_commit_ok:
                self.mode_choice.set(self.work_mode)
                return
        self._cancel_row_drag()
        self.work_mode = self.mode_choice.get()
        if self.work_mode != previous_mode:
            for form, _ in reversed(self._workspace_forms[:]):
                form.cancel()
        self._row_drag = None
        self._clear_drag_feedback()
        self._build_table_actions()
        self.timeline.cancel_drag()
        if previous_mode != self.work_mode:
            self.timeline.period_anchor = None
            self.timeline.recently_completed.clear()
            self._render()
        self._update_column_headings()
        self._draw_cell_outline()
        for item_id in self.by_id:
            row = str(item_id)
            if self.fixed_tree.exists(row):
                tags = self.tree.item(row, "tags")
                if self.work_mode != "structure":
                    tags = ("locked", *tags)
                self.fixed_tree.item(row, tags=tags)
        self._update_active_cell_hint()
        self.event_generate("<<WBSModeChanged>>")
        self._save_view_settings()

    def _field_allowed(self, field):
        if self.work_mode in ("check", "act") or field in ("status", "delay"):
            return False
        return (self.work_mode == "progress") == (field in PROGRESS_FIELDS)

    def _build_table_actions(self):
        if not hasattr(self, "action_bar"):
            self.action_bar = tk.Frame(self.table_tab, bg=theme.COLORS["bg"])
            self.action_bar.pack(fill="x", pady=(7, 6))
        toolbar = self.action_bar
        for child in toolbar.winfo_children():
            child.destroy()
        self._mode_selector(toolbar)
        if self.work_mode == "structure":
            ttk.Button(toolbar, text="作業を追加", style="Primary.TButton", command=self._insert_quick_row).pack(side="left")
        self.progress_button = ttk.Button(toolbar, text="進捗を更新", command=self._edit_selected,
                                          style="Primary.TButton" if self.work_mode == "progress" else "Secondary.TButton")
        add_tooltip(self.progress_button, lambda: "作業を1件選ぶと押せます。" if self.progress_button.instate(["disabled"])
                    else "選んだ作業の状態・進捗率・実績日を更新します。")
        if self.work_mode == "progress":
            self.progress_button.pack(side="left", padx=(6, 0))
            self.confirm_execution_button = ttk.Button(toolbar, text="実績を確認", command=self._confirm_execution)
            self.confirm_execution_button.pack(side="left", padx=(6, 0))
        self.review_button = None
        if self.work_mode in ("check", "act"):
            self.review_button = ttk.Button(toolbar, text="チェック" if self.work_mode == "check" else "対応方針を確定",
                                            style="Primary.TButton", command=self._open_review_action)
            self.review_button.pack(side="left", padx=(6, 0))
        menus = (
            ("編集", (
                ("子作業を追加", self._insert_child_row),
                ("詳細を入力して追加", self._create_item),
                ("選択行を複製", self._duplicate_selected),
                ("備考", self._edit_notes),
                None,
                ("コピー", self._copy_rows),
                ("貼り付け", self._paste_rows),
                ("オートフィル", self._autofill_selection),
                ("一括変更", self._bulk_edit_dialog),
                ("検索・置換", self._replace_dialog),
                ("変更履歴", self._show_item_history),
            )),
            ("表示", (
                ("基本列に戻す", lambda: self._set_visible_columns(WBS_HUB_DEFAULT_COLUMNS)),
                ("すべての列を表示", lambda: self._set_visible_columns(self.tree["columns"])),
                ("表示する列を選ぶ…", self._column_visibility_dialog),
                None,
                ("進捗基準日へ移動（Ctrl+T）", self._reveal_now),
                ("階層をすべて展開", lambda: self._set_tree_expanded(True)),
                ("階層をすべて折りたたむ", lambda: self._set_tree_expanded(False)),
                ("列フィルタを解除", self._clear_column_filters),
                ("キー操作一覧", self._show_shortcut_help),
            )),
            ("計画・分析", (
                ("計画を基準保存", self._capture_baseline),
                ("計画差分・依存チェック", self._schedule_diagnostics),
                ("クリティカルパス", self._show_critical_path),
                None,
                ("見積工数を設定", self._edit_estimated_hours),
                ("担当者別工数", self._show_workload),
                ("担当者の稼働時間", self._edit_member_capacity),
            )),
            ("ファイル", (
                ("プロジェクトをファイルに保存…", self.app.save_project_file),
                ("ファイルから開く…", self.app.open_project_file),
                None,
                ("Excel出力", self._export_xlsx),
                ("CSV出力", self._export_csv),
                ("印刷用に出力…", self._print_html),
                ("Excelから取り込む…", self._import_xlsx),
                ("アーカイブ一覧・復元", self._archived_items),
            )),
        )
        menu_bar = ttk.Frame(toolbar)
        menu_bar.pack(side="right")
        for title, commands in menus:
            if self.work_mode == "structure":
                commands = [entry for entry in commands if not entry or entry[1] not in (
                    self._copy_rows, self._paste_rows)]
                if title == "編集":
                    commands.insert(1, ("対策から改善作業を追加", lambda: ActDialog(self, self._selected())))
                    commands.insert(2, ("選択行をグループ化", self._group_selected_rows))
                    commands.insert(4, ("子作業を含めて複製", self._duplicate_branch))
                if title == "計画・分析":
                    commands.append(("稼働日・表示期間", self._edit_calendar))
                    commands.append(("前提に合わせて後続をずらす", self._shift_successors))
                commands = [("削除した作業を戻す", self._restore_hidden_form) if entry and entry[1] == self._archived_items
                            else entry for entry in commands]
            else:
                # Bulk edit is left out: Do derives the task state, so it has no field to change in bulk.
                allowed = {self._autofill_selection,
                           self._show_item_history, self._schedule_diagnostics, self._show_critical_path,
                           self._show_workload, self._export_xlsx, self._export_csv, self._print_html,
                           self.app.save_project_file, self.app.open_project_file}
                if self.work_mode in ("check", "act"):
                    allowed.discard(self._autofill_selection)
                if title != "表示":
                    commands = [entry for entry in commands if entry and entry[1] in allowed]
            button = ttk.Menubutton(menu_bar, text=title)
            menu = tk.Menu(button, tearoff=False)
            for command in commands:
                if command is None:
                    menu.add_separator()
                else:
                    label, callback = command
                    menu.add_command(label=label, command=callback)
            if (title == "表示"):
                menu.add_separator()
                menu.add_cascade(label="ガントの表示単位", menu=self._make_scale_menu(menu))
                menu.add_checkbutton(label="基準計画を表示", variable=self.baseline_visible, command=self._toggle_baseline)
                menu.add_command(label="表示する基準計画を選ぶ…", command=self._choose_display_baseline)
                menu.add_checkbutton(label="ダークテーマ", variable=self.app.dark_theme, command=self.app.change_theme)
                if hasattr(self, "sheet_panes"):
                    layout = tk.Menu(menu, tearoff=False)
                    self.app.fill_layout_menu(layout, self.sheet_panes)
                    menu.add_cascade(label="レイアウト", menu=layout)
                menu.add_separator()
                menu.add_command(label="このアプリについて", command=self.app.show_about)
            button.configure(menu=menu)
            button.pack(side="left", padx=(6, 0))

    def _make_scale_menu(self, parent):
        menu = tk.Menu(parent, tearoff=False)
        for scale, label in TIMELINE_SCALES.items():
            menu.add_radiobutton(label=label, variable=self.gantt_scale_choice, value=scale,
                                 command=self._set_gantt_scale)
        return menu

    def _set_gantt_scale(self):
        scale = self.gantt_scale_choice.get()
        if scale == self.gantt_scale:
            return
        self.timeline.scale_anchor = self.timeline.day_at(self.timeline.winfo_width() / 2)
        self.timeline.cancel_drag()
        self.gantt_scale = scale
        self.gantt_scale_label.set(TIMELINE_SCALES[scale])
        self._save_view_settings()
        self.timeline.redraw()

    def _toggle_baseline(self):
        self._save_view_settings()
        self._refresh_baseline()
        if self.baseline_visible.get() and not self.timeline.baseline_ranges:
            self.app.toast("表示できる基準計画の日程がありません。", "info")

    def _choose_display_baseline(self):
        with db.connect() as conn:
            baselines = wbs_planning.list_baselines(conn, self.app.project_id)
        if not baselines:
            self.app.toast("先に計画を基準保存してください。", "info")
            return
        dialog = Modal(self, "表示する基準計画", width=440, workspace=self)
        options = [None] + [row["id"] for row in baselines]
        labels = ["最新を使う"] + [f"{row['name']}（{clock.human_dt(row['created_at'])} / {row['id']}）" for row in baselines]
        choice = ttk.Combobox(dialog.content, state="readonly", values=labels, width=1)
        choice.pack(fill="x")
        choice.current(options.index(self.display_baseline_id) if self.display_baseline_id in options else 0)

        def apply():
            self.display_baseline_id = options[choice.current()]
            self.baseline_visible.set(True)
            self._toggle_baseline()
            dialog.destroy()

        ttk.Button(dialog.footer, text="表示する", style="Primary.TButton", command=apply).pack(side="right")

    def _refresh_baseline(self):
        ranges = {}
        if self.baseline_visible.get():
            with db.connect() as conn:
                snapshot = wbs_planning.baseline_snapshot(conn, self.app.project_id, self.display_baseline_id)
                if snapshot is None and self.display_baseline_id is not None:
                    self.display_baseline_id = None
                    snapshot = wbs_planning.baseline_snapshot(conn, self.app.project_id)
            for row in snapshot or ():
                start, end = (clock.parse_date(row.get(field)) for field in ("planned_start", "planned_end"))
                if start or end:
                    ranges[row["id"]] = start, end
        self.timeline.baseline_ranges = ranges
        if ranges:
            self.baseline_legend.pack(side="right", padx=(0, 6))
        else:
            self.baseline_legend.pack_forget()
        self.timeline.redraw()

    def _visible_column_indices(self):
        columns = list(self.tree["columns"])
        ordered = columns[:2] + self._management_columns()
        return [columns.index(column) for column in ordered if column not in self._hidden_column_widths]

    def _management_columns(self):
        columns = list(self.tree["columns"][2:])
        columns.remove("delay")
        columns.insert(columns.index("status")+1, "delay")
        return self._management_order + [column for column in columns if column not in self._management_order]

    def _cell_rectangle(self):
        if self._selection_mode != "cells" or not self._cell_anchor or not self._cell_end:
            return None
        ids = self._visible_item_ids()
        if self._cell_anchor[0] not in ids or self._cell_end[0] not in ids:
            return None
        first, last = sorted((ids.index(self._cell_anchor[0]), ids.index(self._cell_end[0])))
        visible = self._visible_column_indices()
        anchor, end = self._cell_anchor[1], self._cell_end[1]
        if anchor not in visible or end not in visible:
            return None
        left, right = sorted((visible.index(anchor), visible.index(end)))
        columns = visible[left:right+1]
        return (ids[first:last + 1], columns) if columns else None

    def _apply_column_visibility(self):
        columns = list(self.tree["columns"])
        management = self._management_columns()
        self.tree.configure(displaycolumns=[c for c in management if c not in self._hidden_column_widths])
        fixed = () if "name" in self._hidden_column_widths else ("name", "child_name")
        self.fixed_tree.configure(displaycolumns=fixed)
        self._fit_fixed_pane()
        self._queue_cell_outline()

    def _set_visible_columns(self, visible):
        visible = set(visible) | {"code"}
        for column in self.tree["columns"]:
            pane = self.fixed_tree if column in ("code", "name") else self.tree
            key = "#0" if (column == "code") else column
            if column in visible and column in self._hidden_column_widths:
                width, minimum, stretch = self._hidden_column_widths.pop(column)
                pane.column(key, width=width, minwidth=minimum, stretch=stretch)
            elif column not in visible and column not in self._hidden_column_widths:
                self._hidden_column_widths[column] = (
                    pane.column(key, "width"), pane.column(key, "minwidth"), pane.column(key, "stretch"),
                )
        indices = self._visible_column_indices()
        if self._active_column not in indices:
            self._active_column = indices[0]
            self._selection_mode = "rows"
            self._cell_anchor = self._cell_end = None
        self._apply_column_visibility()
        if (self.items):
            self._queue_column_fit()
        self._update_active_cell_hint()

    def _event_column_index(self, event):
        pane = event.widget
        display_column = pane.identify_column(event.x)
        if not display_column or display_column == "#0":
            return None
        displayed = pane["displaycolumns"]
        displayed = list(pane["columns"]) if displayed == ("#all",) else list(displayed)
        position = int(display_column[1:]) - 1
        if not 0 <= position < len(displayed):
            return None
        key = displayed[position]
        return list(self.tree["columns"]).index("name" if key == "child_name" else key)

    def _display_cell(self, item_id, column):
        if column == "code":
            return "#0"
        if column == "name":
            item = self.by_id[int(item_id)]
            if item.get("parent_id") and item["is_leaf"]:
                return "child_name"
        return column

    def _has_management_cell_selection(self):
        return bool(
            self._selection_mode == "cells" and self._cell_anchor and self._cell_end
            and max(self._cell_anchor[1], self._cell_end[1]) >= 2
        )

    def _select_cells(self, item_id, column, extend=False):
        self._selection_mode = "cells"
        cell = (int(item_id), column)
        if not extend or self._cell_anchor is None:
            self._cell_anchor = cell
        self._cell_end = cell
        self._active_item_id, self._active_column = cell
        if self._has_management_cell_selection():
            for pane in (self.tree, self.fixed_tree):
                if pane.selection():
                    pane.selection_remove(*pane.selection())
                pane.focus(str(item_id))
        else:
            ids = self._visible_item_ids()
            if self._cell_anchor[0] in ids and item_id in ids:
                first, last = sorted((ids.index(self._cell_anchor[0]), ids.index(item_id)))
                self.tree.selection_set([str(value) for value in ids[first:last + 1]])
            self.tree.focus(str(item_id))
        self._update_active_cell_hint()
        self._queue_cell_outline()

    @property
    def progress_reference_date(self):
        return wbs_review.progress_reference_date(self.progress_date_rule, self.progress_date)

    def _sync_period_toggle(self):
        toggle = getattr(self, "period_toggle", None)
        if toggle is None:
            return
        if self.work_mode == "progress":
            toggle.configure(text="表示期間の作業のみ ▾" if self.period_filter else "すべての作業 ▾")
        else:
            toggle.pack_forget()
            return
        if not toggle.winfo_ismapped():
            toggle.pack(side="right", padx=(0, 6), before=self.count_label)

    def _toggle_period_filter(self):
        self.period_filter = not self.period_filter
        message = ("ガントの表示期間に関係する作業だけを表示します。" if self.period_filter
                   else "すべての作業を表示します。")
        self._save_view_settings()
        self.refresh(fit_columns=False)
        self.app.toast(message, "info")

    def _now_row(self):
        """The first task that is going on at the progress reference date, or the next one still to do."""
        reference = self.progress_reference_date
        tasks = [self.by_id[key] for key in self._visible_item_ids() if self.by_id[key]["is_leaf"]]
        open_tasks = [item for item in tasks if item["status"] != "done"]
        # Without dates there is no "now" to show, so the sheet stays at the top.
        for check in (lambda item: item["status"] in ("in_progress", "blocked"),
                      lambda item: (clock.parse_date(item["planned_start"]) or date.max) <= reference,
                      lambda item: clock.parse_date(item["planned_start"]) is not None):
            found = next((item["id"] for item in open_tasks if check(item)), None)
            if found is not None:
                return found
        return None

    def _reveal_now(self, _event=None):
        """Scroll the sheet and the Gantt to the progress reference date."""
        if (not self.tree.winfo_ismapped()):
            return "break"
        row = self._now_row()
        ids = self._visible_item_ids()
        if row in ids:
            self._sheet_yview("moveto", max(0, ids.index(row) - 2) / max(1, len(ids)))
        self.timeline.reveal_progress_date = True
        self.timeline.redraw()
        return "break"

    def refresh(self, *, fit_columns=True):
        with db.connect() as conn:
            # Parent dates are derived from children; store them so copies, analyses and rows that
            # stop being parents never fall back to stale dates.
            records.sync_parent_plan_dates(conn, self.app.project_id)
            self.items = repository.get_work_items(
                conn, self.app.project_id, rollup_plan=True, rollup_actual=True,
                wbs_as_of=self.progress_reference_date)
            self.timeline.calendar = work_calendar.get_calendar(conn, self.app.project_id)
            if self.progress_date_rule != "today" or self.timeline.center_reference:
                calendar = self.timeline.calendar
                day = self.progress_reference_date
                calendar["display_start"] = min(calendar["display_start"], day)
                calendar["display_end"] = max(calendar["display_end"], day)
            self.timeline.ranges = _gantt_ranges(self.items, rollup_actual=True)
        self._refresh_baseline()
        if self._sort_column:
            self.items = _sort_wbs_siblings(self.items, self._sort_column, self._sort_reverse)
        self.by_id = {item["id"]: item for item in self.items}
        self._category_depth = max(1, max((item["depth"] for item in self.items), default=0))
        self._render()
        if (fit_columns):
            self._queue_column_fit()
        visible_ids = self._visible_item_ids()
        if self._active_item_id not in visible_ids:
            self._active_item_id = visible_ids[0] if visible_ids else None
        self._update_active_cell_hint()
        self.timeline.redraw()

    def _restore_view_settings(self):
        self._set_visible_columns(WBS_HUB_DEFAULT_COLUMNS)
        with db.connect() as conn:
            row = conn.execute("SELECT settings_json FROM wbs_view_settings WHERE project_id=?", (self.app.project_id,)).fetchone()
        if not row:
            return
        try:
            values = json.loads(row["settings_json"])
            if not isinstance(values, dict):
                return
            width = values.get("detail_width")
            zoom = values.get("zoom")
            if ((isinstance(zoom, int)) and (50 <= zoom <= 200)):
                self.zoom = zoom
            if (isinstance(values.get("period_filter"), bool)):
                self.period_filter = values["period_filter"]
            if isinstance(width, int) and 0 < width < 5000:
                self.detail_width = width
            if values.get("work_mode") in MODE_NAMES:
                self.work_mode = values["work_mode"]
                self.mode_choice.set(self.work_mode)
                self._build_table_actions()
            self.progress_date = clock.parse_date(values.get("progress_date"))
            rule = values.get("progress_date_rule")
            self.progress_date_rule = rule if rule in ("today", "manual") else "today"
            scale = values.get("gantt_scale")
            if scale in ("day", "week", "month"):
                self.gantt_scale = scale
                self.gantt_scale_choice.set(scale)
                self.gantt_scale_label.set(TIMELINE_SCALES[scale])
            baseline_id = values.get("display_baseline_id")
            self.display_baseline_id = baseline_id if type(baseline_id) is int else None
            self.baseline_visible.set(values.get("baseline_visible") is True)
            self.sheet_panes.restore(values)
            self._clear_fixed_column_fill()
            child_width = values.get("child_task_width")
            if ((isinstance(child_width, int)) and (0 < child_width < 5000)):
                self.fixed_tree.column("child_name", width=child_width)
            valid_columns = set(self.tree["columns"])
            order = values.get("management_column_order")
            if isinstance(order, list):
                allowed = self._management_columns()
                self._management_order = list(dict.fromkeys(column for column in order if column in allowed))
            for column, width in values.get("widths", {}).items():
                if column in valid_columns and isinstance(width, int) and 0 < width < 5000:
                    pane = self.fixed_tree if column in ("code", "name") else self.tree
                    if ((column == "code") and (child_width is None)):
                        continue
                    pane.column("#0" if (column == "code") else column, width=width)
                    if column in self._hidden_column_widths:
                        _, minimum, stretch = self._hidden_column_widths[column]
                        self._hidden_column_widths[column] = (width, minimum, stretch)
            hidden = values.get("hidden", [])
            if values.get("columns_layout_saved") or hidden:
                visible = [column for column in self.tree["columns"] if column not in hidden]
                self._set_visible_columns(visible)
            for column, condition in values.get("filters", {}).items():
                if column not in valid_columns or not isinstance(condition, dict):
                    continue
                selection = condition.get("values")
                if selection is not None and not isinstance(selection, list):
                    continue
                self._column_filters[column] = {"values": None if selection is None else set(selection),
                                                "query": str(condition.get("query", ""))}
                self._column_filters[column]["match"] = condition.get("match", "contains")
                depth = condition.get("depth")
                if type(depth) is int and depth >= 0 and self._depth_filter is None:
                    self._depth_filter = depth
                if selection is None and not self._column_filters[column]["query"]:
                    # Older settings stored only the hierarchy level on a column.
                    del self._column_filters[column]
                    continue
                label = self._column_headings[column]
                self.tree.heading(column, text=f"{label} ●")
                if column in ("code", "name"):
                    self.fixed_tree.heading("#0" if (column == "code") else column, text=f"{label} ●")
            depth = values.get("depth")
            if ((type(depth) is int) and (depth >= 0)):
                self._depth_filter = depth
            if values.get("sort_column") in valid_columns:
                self._sort_column = values["sort_column"]
                self._sort_reverse = bool(values.get("sort_reverse"))
            self._update_column_headings()
            status = str(values.get("status", "すべて"))
            if (status == "進行中"):
                status = "着手中"
            self.status_combo.set(status if status in self.status_combo["values"] else "すべて")
            self.search_var.set(str(values.get("search", "")))
        except (ValueError, TypeError, KeyError, tk.TclError):
            return

    def _save_view_settings(self):
        widths = {}
        for column in self.tree["columns"]:
            if column in self._hidden_column_widths:
                widths[column] = self._hidden_column_widths[column][0]
            elif column in ("code", "name"):
                widths[column] = self._fixed_column_width("#0" if column == "code" else column)
            else:
                widths[column] = self.tree.column(column, "width")
        filters = {}
        for column, condition in self._column_filters.items():
            selection = condition.get("values")
            filters[column] = dict(condition, values=None if selection is None else sorted(selection))
            filters[column].pop("depth", None)
        values = {"columns_layout_saved": True, "widths": widths, "hidden": list(self._hidden_column_widths), "filters": filters,
                  "status": self.status_combo.get(), "search": self.search_var.get(),
                  "sort_column": self._sort_column, "sort_reverse": self._sort_reverse}
        values["depth"] = self._depth_filter
        values["work_mode"] = self.work_mode
        values["progress_date"] = self.progress_date.isoformat() if self.progress_date else None
        values["progress_date_rule"] = self.progress_date_rule
        values["detail_width"] = self.detail_width
        values["zoom"] = self.zoom
        values["gantt_scale"] = self.gantt_scale
        values["baseline_visible"] = self.baseline_visible.get()
        values["display_baseline_id"] = self.display_baseline_id
        values["period_filter"] = self.period_filter
        values["child_task_width"] = self._fixed_column_width("child_name")
        values["management_column_order"] = self._management_order
        values["pane_sizes"] = self.sheet_panes.sizes
        values["pane_layout"] = self.sheet_panes.layout
        values["pane_legacy_sizes"] = sorted(self.sheet_panes.legacy_size_paths)
        values["pane_workspace_open"] = self.sheet_panes.workspace_open
        values["pane_tabs"] = list(self.sheet_panes.tabbed)
        values["pane_active_tab"] = self.sheet_panes.active_tab
        with db.connect() as conn:
            conn.execute("INSERT INTO wbs_view_settings(project_id,settings_json) VALUES(?,?) "
                         "ON CONFLICT(project_id) DO UPDATE SET settings_json=excluded.settings_json",
                         (self.app.project_id, json.dumps(values, ensure_ascii=False)))

    def destroy(self, *, save_settings=True):
        self._closing_workspace = True
        self._cancel_row_drag()
        for job in (self._outline_job, self._column_fit_job, self._row_focus_job, self._progress_date_job, self._detail_fit_job):
            if job is not None:
                self.after_cancel(job)
        if save_settings:
            try:
                self._save_view_settings()
            except (OSError, ValueError, tk.TclError):
                pass
        super().destroy()

    def _filtered_ids(self):
        status = self.status_combo.get()
        query = self.search_var.get().strip().lower()
        row_filters = bool(self._column_filters) or self._depth_filter is not None
        if not row_filters and status == "すべて" and not query:
            return set(self.by_id)
        matched = set()
        for item in self.items:
            if status != "すべて" and item["status_label"] != status:
                continue
            if self._depth_filter is not None and item.get("depth") != self._depth_filter:
                continue
            if any(not _column_filter_matches(_column_filter_value(item, column), condition, depth=item.get("depth"))
                   for column, condition in self._column_filters.items()):
                continue
            haystack = " ".join(
                str(item.get(key) or "") for key in ("code", "name", "owner_name", "owner_company", "status_label")
            ).lower()
            if query and query not in haystack:
                continue
            matched.add(item["id"])
        visible = set(matched)
        for item_id in list(matched):
            parent_id = self.by_id[item_id].get("parent_id")
            while parent_id and parent_id not in visible:
                visible.add(parent_id)
                parent_id = self.by_id[parent_id].get("parent_id")
        return visible

    def _show_column_filter(self, column):
        choice_depths = {}
        for item in self.items:
            choice_depths.setdefault(_column_filter_value(item, column), set()).add(item["depth"])
        choices = sorted(choice_depths, key=lambda value: (not bool(value), value.casefold()))
        if column == "status":
            # States follow the flow of work, not the alphabet.
            flow = list(wbs_review.TASK_STATES.values())
            choices.sort(key=lambda value: (value not in flow, flow.index(value) if value in flow else 0))
        current = self._column_filters.get(column, {})
        selected = current.get("values")
        title = f"{self._column_headings[column]} のフィルタ"
        if self.column_filter_panel:
            self.column_filter_panel.destroy()
        body = self.column_filter_panel = ttk.Frame(self.detail_panel, padding=theme.px(8))
        self._sync_detail_panel(self.tree.selection())
        self._fit_detail_width()
        close = self._close_workspace_filter
        ttk.Label(body, text=title, font=theme.FONT_BOLD).pack(anchor="w")
        query = tk.StringVar(value=current.get("query", ""))
        search = ttk.Entry(body, textvariable=query)
        search.pack(fill="x", pady=(6, 8))
        search.bind("<Escape>", lambda _event: close())
        match_labels = {"部分一致": "contains", "前方一致": "prefix", "完全一致": "exact"}
        match_label = next((label for label, key in match_labels.items() if key == current.get("match")), "部分一致")
        match_choice = tk.StringVar(value=match_label)
        depths = {item["depth"] for item in self.items}
        if self._depth_filter is not None:
            depths.add(self._depth_filter)
        depth_labels = {"全階層": None, **{f"第{depth+1}階層": depth for depth in sorted(depths)}}
        depth_choice = tk.StringVar(value=next(label for label, depth in depth_labels.items() if depth == self._depth_filter))
        options = ttk.Frame(body)
        options.pack(fill="x", pady=(0, 6))
        ttk.Combobox(options, state="readonly", width=10, values=list(match_labels),
                     textvariable=match_choice).pack(side="left", fill="x", expand=True)
        ttk.Combobox(options, state="readonly", width=10, values=list(depth_labels),
                     textvariable=depth_choice).pack(side="left", fill="x", expand=True, padx=(4, 0))
        actions = ttk.Frame(body)
        actions.pack(fill="x", pady=(0, 6))
        list_frame = ttk.Frame(body)
        list_frame.pack(fill="both", expand=True)
        canvas = tk.Canvas(list_frame, highlightthickness=0, bg=theme.COLORS["panel"])
        scrollbar = ttk.Scrollbar(list_frame, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        choice_frame = ttk.Frame(canvas)
        window = canvas.create_window((0, 0), window=choice_frame, anchor="nw")
        choice_frame.bind("<Configure>", lambda _event: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda event: canvas.itemconfigure(window, width=event.width))
        variables = {value: tk.BooleanVar(value=selected is None or value in selected) for value in choices}

        def visible_choices():
            condition = {"query": query.get(), "match": match_labels[match_choice.get()]}
            depth = depth_labels[depth_choice.get()]
            return [value for value in choices if (depth is None or depth in choice_depths[value])
                    and _column_filter_matches(value, condition)]

        def render(*_args):
            for widget in choice_frame.winfo_children():
                widget.destroy()
            for value in visible_choices():
                ttk.Checkbutton(choice_frame, text=value or "（空欄）", variable=variables[value]).pack(anchor="w", fill="x")

        def set_visible(checked):
            for value in visible_choices():
                variables[value].set(checked)

        live = {"job": None}

        def apply(close_panel=True):
            if live["job"] is not None:
                self.after_cancel(live["job"])
                live["job"] = None
            checked = {value for value, variable in variables.items() if variable.get()}
            text = query.get().strip()
            condition = {"values": None if len(checked) == len(choices) else checked, "query": text}
            depth = self._depth_filter
            condition["match"] = match_labels[match_choice.get()]
            depth = depth_labels[depth_choice.get()]
            value = None if condition["values"] is None and not text else condition
            if value != self._column_filters.get(column) or depth != self._depth_filter:
                self._depth_filter = depth
                self._set_column_filter(column, value)
            if close_panel:
                close()

        def apply_live(*_args):
            # In the workspace the sheet follows each change; 適用 only closes the panel.
            if (body.winfo_exists()):
                if live["job"] is not None:
                    self.after_cancel(live["job"])
                live["job"] = self.after(250, lambda: body.winfo_exists() and apply(False))

        def clear():
            # Clears everything this panel shows, including the sheet-wide hierarchy level.
            self._depth_filter = None
            self._set_column_filter(column, None)
            close()

        ttk.Button(actions, text="表示中を全選択", command=lambda: set_visible(True)).pack(side="left")
        ttk.Button(actions, text="表示中を全解除", command=lambda: set_visible(False)).pack(side="left", padx=(4, 0))
        buttons = ttk.Frame(body)
        buttons.pack(fill="x", pady=(8, 0))
        sort_buttons = ttk.Frame(body)
        # Sorting sits with the title, above the conditions; the panel ends with 適用.
        sort_buttons.pack(fill="x", pady=(4, 6), before=search)

        def sort_by(reverse):
            self._sort_column, self._sort_reverse = column, reverse
            self._update_column_headings()
            self.refresh()
            close()

        def clear_sort():
            self._clear_sort()
            close()

        ttk.Button(sort_buttons, text="昇順", width=5, command=lambda: sort_by(False)).pack(side="left")
        ttk.Button(sort_buttons, text="降順", width=5, command=lambda: sort_by(True)).pack(side="left", padx=(4, 0))
        ttk.Button(sort_buttons, text="並べ替え解除", width=10, command=clear_sort).pack(side="left", padx=(4, 0))
        ttk.Button(buttons, text="適用", width=5, style="Primary.TButton", command=apply).pack(side="right")
        ttk.Button(buttons, text="閉じる", width=6, command=close).pack(side="right", padx=(0, 4))
        ttk.Button(buttons, text="条件解除", width=8, command=clear).pack(side="left")
        query.trace_add("write", render)
        match_choice.trace_add("write", render)
        depth_choice.trace_add("write", render)
        for variable in (query, match_choice, depth_choice, *variables.values()):
            variable.trace_add("write", apply_live)
        search.bind("<Return>", lambda _event: apply())
        render()
        search.focus_set()

    def _close_workspace_filter(self):
        if self.column_filter_panel:
            self.column_filter_panel.destroy()
            self.column_filter_panel = None
            self._sync_detail_panel(self.tree.selection())
            self._fit_detail_width()

    def _set_column_filter(self, column, value):
        if value is None:
            self._column_filters.pop(column, None)
        else:
            self._column_filters[column] = value
        self._update_column_headings()
        self.refresh()

    def _row_filters_active(self):
        return bool(self._column_filters) or self._depth_filter is not None

    def _clear_column_filters(self):
        self._column_filters.clear()
        self._depth_filter = None
        self._update_column_headings()
        self.refresh()

    def _clear_sort(self):
        if self._sort_column is not None:
            self._sort_column, self._sort_reverse = None, False
            self._update_column_headings()
            self.refresh()

    def _filters_active(self):
        return bool(self.search_var.get() or self._row_filters_active()
                    or self.status_combo.get() != "すべて")

    def _reset_filters(self):
        self._close_workspace_filter()
        self.status_combo.set("すべて")
        self._column_filters.clear()
        self._depth_filter = None
        self._update_column_headings()
        if self.search_var.get():
            self.search_var.set("")
        else:
            self.refresh()

    def _update_column_headings(self):
        # A heading image affects the native Treeview header height, including at low zoom.
        unlocked_image = self.unlocked_heading_icon
        # Tk also uses #0 to size the heading band when the tree column is hidden.
        self.tree.heading("#0", image=unlocked_image)
        for index, (key, label) in enumerate(self._column_headings.items()):
            filtered = key in self._column_filters or (key == "code" and self._depth_filter is not None)
            symbol = "●" if filtered else "▾"
            order = (" ↓" if self._sort_reverse else " ↑") if key == self._sort_column else ""
            icon = unlocked_image if self._field_allowed(WBS_TABLE_FIELDS[index]) else self.lock_icon
            self.tree.heading(key, text=f"{label} {symbol}{order}", image=icon)
            if key in ("code", "name"):
                fixed_key = "#0" if (key == "code") else key
                fixed_label = "タスク分類" if (key == "name") else label
                self.fixed_tree.heading(fixed_key, text=f"{fixed_label} {symbol}{order}", image=icon)
                if (key == "name"):
                    self.fixed_tree.heading("child_name", text=f"{label} {symbol}{order}", image=icon)

    def _render(self, visible=None):
        tree = self.tree
        selected = self.tree.selection()
        focused = self.tree.focus()
        if visible is None:
            visible = self._filtered_ids()
            if self.work_mode == "progress" and self.period_filter and self.timeline.winfo_width() > 1:
                visible = self.timeline.period_ids(visible)
        self.rendered_ids = visible
        self._syncing_selection = True
        tree.delete(*tree.get_children())
        self.fixed_tree.delete(*self.fixed_tree.get_children())
        row_number = 0
        for item in self.items:
            if item["id"] not in visible:
                continue
            row_number += 1
            parent = str(item["parent_id"]) if item["parent_id"] and item["parent_id"] in visible else ""
            tags = self._work_row_tags(item)
            signal = f"{item['signal_days']}日前" if item["signal_days"] is not None else "-"
            values = self._table_row_values(item)
            tree.insert(
                parent,
                "end",
                iid=str(item["id"]),
                text=str(row_number),
                open=self._row_filters_active() or item["id"] not in self._closed_items,
                values=values,
                tags=tags,
            )
            fixed_values = values[:2]
            task_column = self._display_cell(item["id"], "name")
            if task_column == "child_name":
                fixed_values = ("", item["name"])
            else:
                fixed_values = (values[1], "")
            self.fixed_tree.insert(
                parent, "end", iid=str(item["id"]), text=item["code"],
                open=self._row_filters_active() or item["id"] not in self._closed_items,
                values=fixed_values,
                tags=("locked", *tags) if self.work_mode != "structure" else tags,
            )
        filtered = self._filters_active()
        period = self.work_mode == "progress" and self.period_filter
        count = f"{len(visible)} / {len(self.items)}件を表示" if filtered or period else f"{len(self.items)}件"
        self.count_label.configure(text=count)
        self._sync_period_toggle()
        if filtered:
            self.clear_filters_button.grid(row=0, column=0)
        else:
            self.clear_filters_button.grid_remove()
        if self._sort_column is not None:
            self.clear_sort_button.grid(row=0, column=1)
        else:
            self.clear_sort_button.grid_remove()
        kept = [item_id for item_id in selected if self.tree.exists(item_id)]
        self.tree.selection_set(kept)
        self.fixed_tree.selection_set(kept)
        if focused and self.tree.exists(focused):
            self.tree.focus(focused)
            self.fixed_tree.focus(focused)
        self._syncing_selection = False
        self._queue_cell_outline()

    @staticmethod
    def _table_row_values(item):
        values = (
            item["code"], "　" * item["depth"] + item["name"], item["status_label"],
            f"{item['rollup_pct']}%", item.get("predecessor_text") or "-", item["owner_name"] or "未割当",
            item.get("secondary_owner_name") or "-", common.date_text(item.get("planned_start")),
            item["planned_duration"] if item["planned_duration"] is not None else "-",
            common.date_text(item["planned_end"]), common.date_text(item.get("actual_start")),
            common.date_text(item.get("actual_end")),
        )
        return values + (item["delay_label"],) if "wbs_state" in item else values

    def _queue_column_fit(self):
        if self._column_fit_job is None:
            self._column_fit_job = self.after_idle(self._run_column_fit)

    def _run_column_fit(self):
        self._column_fit_job = None
        self._fit_columns_to_content()

    def _fit_columns_to_content(self, *, on_progress=None):
        fixed = ("#0", *self.fixed_tree["displaycolumns"])
        panes = {key: self.fixed_tree for key in fixed}
        panes.update({key: self.tree for key in self.tree["displaycolumns"]})
        heading = font.Font(root=self, font=self._sheet_font((theme.FONT_FAMILY, 9, "bold")))
        body = font.Font(root=self, font=self._sheet_font(theme.FONT_BOLD))
        widths = {}
        for key, pane in panes.items():
            header = pane.heading(key)
            padding = theme.px(18 + (14 if header["image"] else 0))
            widths[key] = max(pane.column(key, "minwidth"), heading.measure(header["text"]) + padding)
        minimums = widths.copy()
        columns = self.tree["columns"]
        total = len(self.items)
        report_every = max(1, (total + 19) // 20)
        measured = {}
        for row_index, item in enumerate(self.items, 1):
            values = self._table_row_values(item)
            for column, value in zip(columns, values):
                key = self._display_cell(item["id"], column)
                if key in widths:
                    if key == "child_name":
                        value = item["name"]
                    if (key == "name"):
                        # Category names overflow into the empty task cell of their row, so this column only
                        # needs room for the hierarchy guides; task names then start right after them.
                        widths[key] = max(widths[key], self._sheet_px(11 * item["depth"] + 56))
                        continue
                    padding = theme.px(22 + item["depth"] * 6 if key == "#0" else 12)
                    text = str(value)
                    if text not in measured:
                        measured[text] = body.measure(text)
                    widths[key] = max(widths[key], measured[text] + padding)
            if on_progress and row_index % report_every == 0 and row_index < total:
                on_progress(row_index, total)
        # Leave room for the date grid even when a fixed column contains very long names.
        table_width = self.sheet_panes.table.winfo_width()
        if table_width > 1:
            reserve = theme.px(290 if self.work_mode == "structure" else 190) + self._operation_width
            floor = sum(minimums[key] for key in fixed)
            extra = sum(widths[key] for key in fixed) - floor
            if extra and floor + extra > table_width - reserve:
                ratio = max(0, table_width - reserve - floor) / extra
                for key in fixed:
                    widths[key] = minimums[key] + int((widths[key] - minimums[key]) * ratio)
        self._clear_fixed_column_fill()
        for key, width in widths.items():
            if key == "predecessor":
                width = min(width, max(minimums[key], self._sheet_px(94)))
            panes[key].column(key, width=width, stretch=False)
        self._fit_fixed_pane()
        self.timeline.redraw()
        self._queue_cell_outline()
        if on_progress:
            on_progress(total, total)

    def _sheet_px(self, size):
        return theme.px(size * self.zoom / 100)

    def _sheet_font(self, font):
        return (font[0], max(1, round(font[1] * self.zoom / 100)), *font[2:])

    def _apply_zoom_style(self):
        style = ttk.Style(self)
        style.configure("WBSSheet.Treeview", rowheight=self._sheet_px(31), font=self._sheet_font(theme.FONT))
        style.map("WBSSheet.Treeview", background=[], foreground=[])
        style.configure("WBSSheet.Treeview.Heading", font=self._sheet_font((theme.FONT_FAMILY, 9, "bold")))
        style.layout("WBSFixed.WBSSheet.Treeview.Item", [
            ("Treeitem.padding", {"sticky": "nswe", "children": [
                ("Treeitem.image", {"side": "left", "sticky": ""}),
                ("Treeitem.text", {"sticky": "nswe"}),
            ]}),
        ])
        style.configure("WBSFixed.WBSSheet.Treeview", indent=theme.px(6))
        self.tree.configure(style="WBSSheet.Treeview")
        self.fixed_tree.configure(style="WBSFixed.WBSSheet.Treeview")
        for pane in (self.tree, self.fixed_tree):
            pane.tag_configure("parent", font=self._sheet_font(theme.FONT_BOLD))
        self.zoom_label.set(f"{self.zoom}%")

    def _zoom_wheel(self, event):
        if event.delta:
            steps = max(1, abs(event.delta) // 120)
            self.change_zoom(steps * (10 if event.delta > 0 else -10))
        return "break"

    def change_zoom(self, step):
        new_zoom = max(50, min(200, self.zoom + step))
        if new_zoom == self.zoom:
            return "break"
        ratio = new_zoom / self.zoom
        self.zoom = new_zoom
        self._clear_fixed_column_fill()
        extra_columns = ("child_name",)
        for column in (*extra_columns, *self.tree["columns"]):
            pane = self.fixed_tree if column in ("#0", "code", "name", "child_name") else self.tree
            key = "#0" if (column == "code") else column
            if column in self._hidden_column_widths:
                width, minimum, stretch = self._hidden_column_widths[column]
                self._hidden_column_widths[column] = (round(width * ratio), minimum, stretch)
            else:
                pane.column(key, width=round(pane.column(key, "width") * ratio))
        self.fixed_tree.configure(displaycolumns=self.fixed_tree["displaycolumns"])
        self._apply_zoom_style()
        self._fit_columns_to_content()
        self.timeline.redraw()
        if self._inline_editor:
            state = self._inline_editor
            widget = state["widget"]
            column = self.tree["columns"][state["index"]]
            pane = self._reveal_cell(state["item"]["id"], state["index"])
            box = pane.bbox(str(state["item"]["id"]), self._display_cell(state["item"]["id"], column))
            if box:
                x, y, width, height = box
                widget.configure(font=self._sheet_font(theme.FONT))
                widget.place(x=x, y=y, width=width, height=height)
        self._queue_cell_outline()
        return "break"

    def _create_item(self, _event=None):
        self._open_details_dialog(None)

    def _open_details_dialog(self, item):
        with db.connect() as conn:
            before = self._snapshot_work_item(conn, item["id"]) if item else None
        dialog = WorkItemDetailDialog(self, self.app, item, self)
        result = dialog.show()
        if result:
            with db.connect() as conn:
                after = self._snapshot_work_item(conn, result["item_id"])
            self._record_history([{"item_id": result["item_id"], "before": before, "after": after}])
            self.refresh()
            if self.tree.exists(str(result["item_id"])):
                self.tree.selection_set(str(result["item_id"]))
                self.tree.focus(str(result["item_id"]))
            self.app.refresh_header()

    def _insert_quick_row(self, _event=None):
        if self.work_mode != "structure":
            return "break"
        selected = self._selected()
        parent_id = selected.get("parent_id") if selected else None
        self._add_tasks_form("作業を追加", parent_id, "選択行と同じ階層に追加します。" if selected else "第1階層に追加します。")
        return "break"
    def _insert_child_row(self, _event=None):
        selected = self._selected()
        if not selected:
            self.app.toast("子行を追加する親項目を選択してください。", "info")
            return "break"
        self._add_tasks_form("子作業を追加", selected["id"],
                             f"追加先　{selected['code']}　{selected['name']}")
        return "break"
    def _add_tasks_form(self, title, parent_id, subtitle):
        context = (title, parent_id)
        existing = self._workspace_forms[-1][0] if self._workspace_forms else None
        if existing and getattr(existing, "task_context", None) == context and not self.column_filter_panel:
            existing.task_entry.focus_set()
            return
        dialog = Modal(self, title, width=440, workspace=self)
        dialog.subtitle_label.configure(text=subtitle)
        ttk.Label(dialog.content, text="作業名を1行に1つ入力").pack(anchor="w")
        entry = ScrolledText(dialog.content, width=1, height=7, font=theme.FONT, wrap="word")
        entry.pack(fill="both", expand=True, pady=(4, 0))
        dialog.task_context = context
        dialog.task_entry = entry

        def submit(_event=None):
            names = [line.strip() for line in entry.get("1.0", "end-1c").splitlines() if line.strip()]
            if names:
                self._insert_wbs_rows(parent_id, names, title, on_success=dialog.destroy)
            else:
                entry.focus_set()
            return "break"

        ttk.Button(dialog.footer, text="追加", style="Primary.TButton", command=submit).pack(side="right")
        entry.bind("<Control-Return>", submit)
        entry.bind("<Escape>", lambda _event: dialog.cancel())
        entry.focus_set()

    def _insert_wbs_rows(self, parent_id, entries, title, *, after_id=None, on_success=None):
        try:
            with db.connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                before = records.capture_wbs_structure(conn, self.app.project_id)
                lookups = self._paste_lookups(conn)
                created = []
                for entry in entries:
                    entry = {"name": entry} if isinstance(entry, str) else entry
                    data = {
                        "code": records.next_work_item_code(conn, self.app.project_id, parent_id),
                        "parent_id": parent_id,
                    }
                    self._apply_pasted_values(data, entry, lookups)
                    result = records.save_work_item(conn, self.app.project_id, data, self.app.pm_id)
                    created.append(result["item_id"])
                if after_id is not None:
                    records.place_work_items_after(conn, self.app.project_id, created, after_id)
                after = records.capture_wbs_structure(conn, self.app.project_id)
        except Exception as exc:
            self._show_error(title, str(exc), parent=self)
            return "break"
        self._record_history([{"kind": "structure", "item_id": result["item_id"], "before": before, "after": after}])
        if on_success:
            on_success()
        item_id = str(result["item_id"])
        self.status_combo.set("すべて")
        if self.search_var.get():
            self.search_var.set("")
        else:
            self.refresh()
        if not self.tree.exists(item_id):
            self._reset_filters()
        self.tree.selection_set(item_id)
        self.tree.focus(item_id)
        self.tree.see(item_id)
        self.fixed_tree.see(item_id)
        self.app.refresh_header()
        return "break"

    def _edit_calendar(self):
        dialog = WorkCalendarDialog(self.app.root, self.app, self)
        if dialog.show():
            self.refresh()

    def _capture_baseline(self):
        name = self._ask_value("計画を基準保存", "基準計画の名前（過去の版は保持されます）", initialvalue=clock.iso())
        if not name or not name.strip():
            return
        try:
            with db.connect() as conn:
                count = wbs_planning.capture_baseline(conn, self.app.project_id, self.app.pm["name"] if self.app.pm else "PM", name.strip())
        except Exception as exc:
            self._show_error("基準保存", str(exc), parent=self)
            return
        self.refresh()
        self.app.toast(f"{count}項目の計画を基準として保存しました。", "success")

    def _edit_estimated_hours(self):
        item = self._selected()
        if not item:
            self._show_info("見積工数", "作業項目を選択してください。", parent=self)
            return
        if not item["is_leaf"]:
            self._show_info("見積工数", "二重集計を避けるため、子のない作業項目に工数を設定してください。", parent=self)
            return
        current = item.get("estimated_hours")
        value = self._ask_value("見積工数", f"{item['code']} {item['name']} の見積工数（時間）\n空欄で未設定にします。",
                                       initialvalue="" if current is None else str(current), parent=self)
        if value is None:
            return
        try:
            with db.connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                before = conn.execute("SELECT estimated_hours FROM work_items WHERE project_id=? AND id=?", (self.app.project_id, item["id"])).fetchone()["estimated_hours"]
                wbs_planning.set_estimated_hours(conn, self.app.project_id, item["id"], value,
                                                 self.app.pm["name"] if self.app.pm else "PM")
                after = conn.execute("SELECT estimated_hours FROM work_items WHERE project_id=? AND id=?", (self.app.project_id, item["id"])).fetchone()["estimated_hours"]
                if before != after:
                    wbs_review.invalidate_execution(conn, self.app.project_id, [item["id"]])
        except Exception as exc:
            self._show_error("見積工数", str(exc), parent=self)
            return
        self._record_history([{"kind": "hours", "item_id": item["id"], "before": {"hours": before}, "after": {"hours": after}}])
        self.refresh()
        self.app.toast("見積工数を保存しました。", "success")

    def _show_workload(self):
        with db.connect() as conn:
            groups = wbs_planning.workload_summary(conn, self.app.project_id)
        lines = ["■ 担当者別工数（時間）", "最下層の項目を担当者に配分し、見積工数を計画期間内の稼働日に均等配分します。", ""]
        for group in groups:
            lines.append(f"{group['name']}　見積 {group['hours']:g}時間（未設定 {group['missing']}件）"
                         f" / 残 {group['remaining']:g}時間（未設定 {group['remaining_missing']}件）")
            if group["member_id"] is not None:
                lines.append(f"  1稼働日の稼働可能時間：{group['daily_capacity']:g}時間")
            if group["unscheduled"]:
                lines.append(f"  週別に配分できない項目：{group['unscheduled']}件（日付・稼働日を確認）")
            for week in group["weeks"]:
                label = "【超過】" if week["overloaded"] else ""
                lines.append(f"  {clock.human_date(week['start'])} の週：{week['hours']:.1f}時間 / {week['capacity']:g}時間 {label}")
            for item in group["items"]:
                hours = "未設定" if item["estimated_hours"] is None else f"{item['estimated_hours']:g}時間"
                remaining = "未設定" if item["remaining_hours"] is None else f"{item['remaining_hours']:g}時間"
                lines.append(f"  {item['code']} {item['name']}：見積 {hours} / 残 {remaining}"
                             f"　{common.date_text(item['planned_start'])} ～ {common.date_text(item['planned_end'])}")
        TextDialog(self, "担当者別工数", "\n".join(lines), width=900, height=700, workspace=self).show()

    def _edit_member_capacity(self):
        if MemberCapacityDialog(self.app, workspace=self).show():
            self.app.toast("担当者の稼働可能時間を保存しました。", "success")

    def _show_critical_path(self):
        try:
            with db.connect() as conn:
                result = wbs_planning.critical_path(conn, self.app.project_id)
        except ValueError as exc:
            self._show_info("依存経路を分析", str(exc), parent=self)
            return
        lines = ["■ クリティカルな作業（余裕0日）", f"分析上のプロジェクト完了日：{clock.human_date(result['project_finish'])}", "",
                 "計画開始日を最早開始制約とし、稼働日カレンダーと依存関係・暦日ラグを考慮します。", ""]
        lines.extend(f"{item['code']} {item['name']}：{clock.human_date(item['earliest_start'])} ～ "
                     f"{clock.human_date(item['earliest_end'])}" for item in result["items"])
        lines += ["", "■ 全作業の余裕（暦日）"]
        lines.extend(f"{item['code']} {item['name']}：{item['float_days']}日" for item in result["details"])
        TextDialog(self, "クリティカルパス", "\n".join(lines), width=900, height=700, workspace=self).show()

    def _show_item_history(self):
        item = self._selected()
        if not item:
            self._show_info("変更履歴", "作業項目を選択してください。", parent=self)
            return
        with db.connect() as conn:
            rows = [dict(row) for row in conn.execute(
                "SELECT created_at,actor,action,detail_json FROM audit_log "
                "WHERE project_id=? AND entity_type='work_item' AND entity_id=? ORDER BY id DESC",
                (self.app.project_id, item["id"]),
            )]
        lines = [f"■ {item['code']} {item['name']} の変更履歴", ""]
        for row in rows:
            lines.append(f"{clock.human_dt(row['created_at'])} / {row['actor'] or '-'} / {row['action']}")
            try:
                detail = json.loads(row["detail_json"] or "{}")
                if isinstance(detail, dict) and isinstance(detail.get("changes"), dict):
                    for field, change in detail["changes"].items():
                        if field in DATE_FIELDS and isinstance(change, dict):
                            for direction in ("before", "after"):
                                if isinstance(change.get(direction), str):
                                    change[direction] = clock.human_date(change[direction], default=change[direction])
                lines.append(json.dumps(detail, ensure_ascii=False, indent=2))
            except (ValueError, TypeError):
                lines.append(row["detail_json"] or "")
            lines.append("")
        if not rows:
            lines.append("変更履歴はありません。")
        TextDialog(self, "WBS変更履歴", "\n".join(lines), width=900, height=700, workspace=self).show()

    def _replace_dialog(self):
        dialog, body = self._workspace_tool("WBSの検索・置換", width=500, height=330, padding=18)
        field = tk.StringVar(value="作業項目")
        find = tk.StringVar()
        replacement = tk.StringVar()
        ttk.Label(body, text="対象").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Combobox(body, textvariable=field, values=("作業項目", "備考"), state="readonly").grid(row=0, column=1, sticky="ew", pady=4)
        ttk.Label(body, text="検索文字列").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(body, textvariable=find).grid(row=1, column=1, sticky="ew", pady=4)
        ttk.Label(body, text="置換後").grid(row=2, column=0, sticky="w", pady=4)
        ttk.Entry(body, textvariable=replacement).grid(row=2, column=1, sticky="ew", pady=4)
        body.columnconfigure(1, weight=1)

        def preview():
            key = "name" if field.get() == "作業項目" else "notes"
            try:
                with db.connect() as conn:
                    changes = records.preview_wbs_replacement(conn, self.app.project_id, key, find.get(), replacement.get())
            except ValueError as exc:
                self._show_error("検索・置換", str(exc), parent=dialog)
                return
            if not changes:
                self._show_info("検索・置換", "該当する項目はありません。", parent=dialog)
                return
            lines = [f"対象：{len(changes)}件", ""]
            for change in changes:
                lines.extend([f"{change['code']} {change['name']}", f"変更前：{change['before']}", f"変更後：{change['after']}", ""])
            review = TextDialog(dialog, "置換プレビュー", "\n".join(lines), width=900, height=700,
                                workspace=self)
            def confirm():
                review.result = True
                review.destroy()

            ttk.Button(review.footer, text="置換", style="Primary.TButton", command=confirm).pack(side="right", padx=5)
            approved = review.show()
            if not (approved):
                return
            try:
                with db.connect() as conn:
                    history = [{"item_id": change["id"], "before": self._snapshot_work_item(conn, change["id"])} for change in changes]
                    conn.execute("BEGIN IMMEDIATE")
                    wbs_review.invalidate_execution(conn, self.app.project_id, [change["id"] for change in changes])
                    records.replace_wbs_text(conn, self.app.project_id, key, changes, self.app.pm_id)
                    for operation in history:
                        operation["after"] = self._snapshot_work_item(conn, operation["item_id"])
            except Exception as exc:
                self._show_error("検索・置換", str(exc), parent=dialog)
                return
            self._record_history(history)
            dialog.destroy()
            self.refresh()
            self.app.toast(f"{len(changes)}件を置換しました。", "success")

        ttk.Button(body, text="対象を確認", style="Primary.TButton", command=preview).grid(row=3, column=1, sticky="e", pady=(12, 0))

    def _edit_notes(self):
        item = self._selected()
        if not item:
            self._show_info("備考", "作業項目を選択してください。", parent=self)
            return
        dialog = Modal(self.app.root, f"備考：{item['code']} {item['name']}", width=700, height=480,
                       workspace=self)
        dialog.subtitle_label.configure(text="作業の前提や補足を複数行で記録できます。")
        editor = tk.Text(dialog.content, wrap="word", font=theme.FONT, padx=8, pady=6)
        editor.pack(fill="both", expand=True)
        original = item.get("notes") or ""
        editor.insert("1.0", original)

        def save():
            changed = editor.get("1.0", "end-1c")
            if changed == original:
                dialog.destroy()
                return
            try:
                with db.connect() as conn:
                    before = self._snapshot_work_item(conn, item["id"])
                    conn.execute("BEGIN IMMEDIATE")
                    wbs_review.invalidate_execution(conn, self.app.project_id, [item["id"]])
                    records.replace_wbs_text(conn, self.app.project_id, "notes", [{"id": item["id"], "code": item["code"], "before": original, "after": changed}], self.app.pm_id)
                    after = self._snapshot_work_item(conn, item["id"])
            except Exception as exc:
                self._show_error("備考", str(exc), parent=dialog)
                return
            self._record_history([{"item_id": item["id"], "before": before, "after": after}])
            dialog.destroy()
            self.refresh()
            self.app.toast("備考を保存しました。", "success")

        ttk.Button(dialog.footer, text="閉じる", style="Secondary.TButton", command=dialog.cancel).pack(side="right")
        ttk.Button(dialog.footer, text="保存", style="Primary.TButton", command=save).pack(side="right", padx=(0, 8))
        dialog.show()

    def _shift_successors(self, source_id=None):
        if self.work_mode != "structure":
            return
        title = "前提に合わせて後続をずらす"
        try:
            with db.connect() as conn:
                conn.execute("BEGIN")
                changes, skipped = wbs_planning.successor_shifts(conn, self.app.project_id, source_id)
        except (ValueError, OverflowError, sqlite3.Error) as exc:
            self._show_error(title, str(exc))
            return
        dialog = Modal(self, title, width=900, workspace=self)
        message = f"日程を変更する作業 {len(changes)} 件"
        if skipped:
            message += "　日付が足りない作業 " + "、".join(skipped)
        dialog.subtitle_label.configure(text=message)
        table, tree = make_table(dialog.content, [
            {"key": "task", "label": "作業", "width": 220, "stretch": True},
            {"key": "before", "label": "変更前", "width": 170},
            {"key": "after", "label": "変更後", "width": 170},
        ], height=min(12, max(3, len(changes))))
        table.pack(fill="both", expand=True)
        for change in changes:
            before, after = (" ～ ".join(map(clock.human_date, change[key])) for key in ("before", "after"))
            tree.insert("", "end", values=(f"{change['code']}　{change['name']}", before, after))

        def apply():
            history = []
            try:
                with db.connect() as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    if wbs_planning.successor_shifts(conn, self.app.project_id, source_id) != (changes, skipped):
                        raise ValueError("日程や前提が変わりました。変更一覧を開き直してください。")
                    for change in changes:
                        key = change["id"]
                        before = self._snapshot_work_item(conn, key)
                        start, end = change["after"]
                        self._save_mode_values(conn, dict(before, planned_start=start, planned_end=end,
                                                          planned_duration=change["duration"]), before)
                        history.append({"kind": "plan_dates", "item_id": key, "before": before,
                                        "after": self._snapshot_work_item(conn, key)})
                    records.sync_parent_plan_dates(conn, self.app.project_id)
            except (ValueError, OverflowError, sqlite3.Error) as exc:
                dialog.feedback(str(exc))
                return
            self._record_history(history)
            dialog.destroy()
            self.app._refresh()
            self.app.toast(f"{len(changes)} 件の日程を変更しました。", "success")

        ttk.Button(dialog.footer, text="変更する", style="Primary.TButton", command=apply,
                   state="normal" if changes else "disabled").pack(side="right")

    def _schedule_diagnostics(self):
        with db.connect() as conn:
            baselines = wbs_planning.list_baselines(conn, self.app.project_id)
        selected_id = None
        if baselines:
            choices = "\n".join(f"{row['id']}: {row['name']} ({clock.human_dt(row['created_at'])})" for row in baselines)
            selected_id = self._ask_value("比較する基準計画", choices + "\n基準IDを入力してください",
                                          initialvalue=baselines[0]["id"], integer=True)
            if selected_id is None:
                return
        with db.connect() as conn:
            result = wbs_planning.analyze_schedule(conn, self.app.project_id, selected_id)
        lines = ["■ 基準計画との差分（暦日。＋は後ろ倒し）"]
        for item in result["changes"]:
            parts = []
            for key, label in (("start_days", "開始"), ("end_days", "完了")):
                if key in item:
                    parts.append(f"{label} {item[key]:+d}日")
            for key, label in (("start_state", "開始"), ("end_state", "完了")):
                if key in item:
                    parts.append(f"{label} {item[key]}")
            lines.append(f"{item['code']} {item['name']}：{' / '.join(parts)}")
        if not result["changes"]:
            lines.append("差分はありません（基準日が未設定の項目は比較対象外です）。")
        lines += ["", "■ 基準版からの作業範囲の変更"]
        lines.extend(f"追加：{row['code']} {row['name']}" for row in result["added"])
        for row in result["removed"]:
            label = "アーカイブ" if row["is_archived"] else "削除"
            lines.append(f"{label}：{row['code']} {row['name']}")
        labels = {"code": "WBSコード", "name": "項目名", "kind": "種別", "parent_id": "親項目",
                  "completion_criteria": "完了条件"}
        kinds = {"task": "タスク", "milestone": "マイルストーン", "deliverable": "成果物"}
        for row in result["scope_changes"]:
            fields = row["fields"]
            if not fields:
                continue
            lines.append(f"変更：{row['code']} {row['name']}")
            for field, (before, after) in fields.items():
                if field == "kind":
                    before, after = kinds.get(before, before), kinds.get(after, after)
                lines.append(f"  {labels[field]}：{before or '未設定'} → {after or '未設定'}")
        if not any(result[key] for key in ("added", "removed", "scope_changes")):
            lines.append("作業範囲の差分はありません。" if selected_id is not None else "比較する基準計画がありません。")
        lines += ["", "■ 前提タスクの日程矛盾（ラグは暦日）"]
        for issue in result["dependency_issues"]:
            lines.append(f"{issue['predecessor']['code']} → {issue['successor']['code']} "
                         f"({issue['type']}, ラグ {issue['lag_days']}日)："
                         f"{clock.human_date(issue['actual'])} は必要日 {clock.human_date(issue['earliest'])} より前")
        if not result["dependency_issues"]:
            lines.append("日付が設定された依存関係に矛盾はありません。")
        TextDialog(self, "計画差分・依存チェック", "\n".join(lines), width=900, height=700, workspace=self).show()

    def _selected(self):
        item_id = common.selected_id(self.tree)
        return self.by_id.get(item_id) if item_id else None

    def _on_tree_double_click(self, event):
        index = self._event_column_index(event)
        region = event.widget.identify_region(event.x, event.y)
        if ((event.widget is self.fixed_tree) and (region == "tree")):
            if event.widget.identify_element(event.x, event.y) == "Treeitem.indicator":
                return
            index = 0
        if index is not None and region in ("cell", "tree"):
            self._begin_cell_edit(event.widget.identify_row(event.y), f"#{index + 1}")
            return "break"

    def _show_row_menu(self, event):
        if (event.widget.identify_region(event.x, event.y) in ("heading", "separator")):
            index = self._event_column_index(event)
            column = self.tree["columns"][index] if index is not None else None
            return self._show_column_layout_menu(event, column)
        item_id = event.widget.identify_row(event.y)
        if not item_id.isdigit():
            return "break"
        row = int(item_id)
        column = self._event_column_index(event)
        if ((event.widget is self.fixed_tree) and (event.widget.identify_column(event.x) == "#0")):
            column = 0
        rectangle = self._cell_rectangle()
        keep_cells = rectangle and row in rectangle[0] and column in rectangle[1]
        management_cell = column is not None and column >= 2
        keep_rows = self._selection_mode == "rows" and item_id in self.tree.selection() and not management_cell
        if (not (keep_cells or keep_rows)):
            if column is None:
                self._select_operation_rows([row], row)
            else:
                self._select_cells(row, column)
        menu = tk.Menu(self, tearoff=False)
        multi_row = len(rectangle[0]) > 1 if keep_cells else len(self.tree.selection()) > 1
        menu.add_command(label="コピー", command=self._copy_rows, accelerator="Ctrl+C")
        paste_row, paste_column = (rectangle[0][0], rectangle[1][0]) if keep_cells else (row, column)
        field = WBS_TABLE_FIELDS[paste_column] if paste_column is not None else None
        if (field and self._field_allowed(field)
                and (self.by_id[paste_row]["is_leaf"] or field not in ROLLED_UP_FIELDS)):
            def paste_at_cell():
                if self._selection_mode != "cells":
                    self._select_cells(row, column)
                self._paste_rows()

            menu.add_command(label="貼り付け", command=paste_at_cell, accelerator="Ctrl+V")
        clicked_field = WBS_TABLE_FIELDS[column] if column is not None else None
        if not multi_row and clicked_field in DATE_FIELDS and self._field_allowed(clicked_field) and self.by_id[row]["is_leaf"]:
            menu.add_command(label="カレンダーから日付を選ぶ",
                             command=lambda: self._pick_task_date(self.by_id[row], clicked_field))
        if management_cell:
            if not multi_row and clicked_field == "progress_pct" and self.work_mode == "progress" and self.by_id[row]["is_leaf"]:
                self._add_progress_percentages(menu, row)
        else:
            if not multi_row:
                menu.add_separator()
            if self.work_mode == "structure" and (not multi_row or keep_rows):
                self._add_row_move_commands(menu)
            if not multi_row:
                self._add_review_command(menu, row)
            if not multi_row and self.work_mode == "progress":
                if self.by_id[row]["is_leaf"]:
                    self._add_progress_percentages(menu, row)
                menu.add_command(label="進捗を更新", command=self._edit_selected)
            elif not multi_row and self.work_mode == "structure":
                menu.add_command(label="作業の詳細を開く", command=lambda: self._open_details_dialog(self.by_id[row]))
                menu.add_command(label="この行の上に挿入", command=self._insert_row_before)
                menu.add_command(label="子作業を追加", command=self._insert_child_row)
                menu.add_command(label="前提に合わせて後続をずらす", command=lambda: self._shift_successors(row))
                if (not self.by_id[row]["is_leaf"]):
                    menu.add_command(label="子作業を含めて複製", command=self._duplicate_branch)
                menu.add_separator()
                self._add_row_delete_commands(menu, "この行を削除")
            elif self.work_mode == "structure" and keep_rows:
                self._add_row_delete_commands(menu, "選択行を削除")
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
        return "break"

    def _add_progress_percentages(self, menu, row):
        percentages = tk.Menu(menu, tearoff=False)
        for value in range(0, 101, 10):
            percentages.add_command(label=f"{value}%", command=lambda pct=value: self._mouse_progress(row, pct))
        menu.add_cascade(label="進捗率", menu=percentages)

    def _confirm_execution(self):
        item = self._selected()
        if self.work_mode != "progress" or len(self.tree.selection()) != 1 or not item:
            self.app.toast("実績を確認する作業を1件選択してください。")
            return
        try:
            with db.connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                wbs_review.record_execution(conn, self.app.project_id, item["id"], confirm_only=True)
        except (ValueError, sqlite3.Error) as exc:
            self._show_error("実績の確認", str(exc))
            return
        self.app.toast("実績を確認しました。Checkで計画と比較できます。", "success")

    def _open_review_action(self, item=None):
        item = item or (self._selected() if len(self.tree.selection()) == 1 else None)
        if self.work_mode == "act":
            ActDialog(self, item)
        elif item:
            execution_id = None
            if self.work_mode == "check":
                with db.connect() as conn:
                    execution_id = wbs_review.current_execution_id(conn, self.app.project_id, item["id"])
                self.app.refresh_header()
            ReviewMemoDialog(self, item, execution_id)

    def _add_review_command(self, menu, row):
        label = {"check": "チェック", "act": "対応方針を確定"}.get(self.work_mode, "確認メモを残す")
        menu.add_command(label=label, command=lambda: self._open_review_action(self.by_id[row]))

    def _row_drag_start(self, event):
        if (self._row_drag):
            self._cancel_row_drag()
        self._clear_drag_feedback()
        self._row_drag = None
        if self.work_mode != "structure":
            return
        source_tree = event.widget
        if (source_tree is not self.fixed_tree):
            return
        region = source_tree.identify_region(event.x, event.y)
        if region != "tree" and not ((region == "cell")):
            return
        if source_tree.identify_element(event.x, event.y) == "Treeitem.indicator":
            return
        item_id = source_tree.identify_row(event.y)
        if item_id.isdigit():
            key = int(item_id)
            if (self._sort_column):
                self.app.toast("列の並べ替えを解除すると行を移動できます。")
                return
            current = self.tree.selection()
            keep = (((self._selection_mode == "rows") and (len(current) > 1) and (item_id in current) and (not getattr(event, "state", 0) & 0x0005)))
            roots = records.selected_wbs_roots(self.by_id, map(int, current)) if keep else [key]
            self._row_drag = {"item_id": key if key in roots else roots[0], "item_ids": roots, "keep_selection": keep,
                              "x": event.x, "y": event.y, "moving": False}

    def _add_row_move_commands(self, menu):
        for direction, title, arrow in ROW_MOVE_ACTIONS:
            menu.add_command(label=title, accelerator=f"Alt+{arrow}",
                             command=lambda key=direction: self._move_selected_rows(key))
        menu.add_separator()

    def _move_selected_rows(self, direction):
        if self.work_mode != "structure":
            return "break"
        if self._sort_column:
            self.app.toast("列の並べ替えを解除すると行を移動できます。")
            return "break"
        if self._has_management_cell_selection():
            self.app.toast("移動する行を操作列から選んでください。")
            return "break"
        selected = ([int(row) for row in self.tree.selection() if row.isdigit()] if self._selection_mode == "rows"
                    else [self._active_item_id] if self._active_item_id else [])
        roots = records.selected_wbs_roots(self.by_id, selected)
        parents = {self.by_id[key]["parent_id"] for key in roots}
        if len(parents) != 1:
            self.app.toast("同じ階層で移動する行を選んでください。")
            return "break"
        parent, = parents
        siblings = [int(row) for row in self.tree.get_children(str(parent) if parent is not None else "") if row.isdigit()]
        positions = [siblings.index(key) for key in roots if key in siblings]
        if not positions:
            return "break"
        if direction == "Left":
            target, after, as_child = parent, True, False
        elif direction == "Down":
            index = max(positions) + 1
            target, after, as_child = siblings[index] if index < len(siblings) else None, True, False
        else:
            index = min(positions) - 1
            target, after, as_child = siblings[index] if index >= 0 else None, False, direction == "Right"
        if target is None:
            self.app.toast("この方向に移動できる行がありません。")
        else:
            self._move_wbs_rows(roots, target, after, as_child)
        return "break"

    def _move_wbs_rows(self, rows, target, after, as_child):
        try:
            with db.connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                before = records.capture_wbs_structure(conn, self.app.project_id)
                wbs_review.invalidate_execution(conn, self.app.project_id, rows)
                moved = records.move_wbs_rows(conn, self.app.project_id, rows, target, after, self.app.pm_id, as_child=as_child)
                after_state = records.capture_wbs_structure(conn, self.app.project_id) if moved else None
        except (ValueError, sqlite3.Error) as exc:
            self._show_error("行の移動", str(exc), parent=self)
            return
        if moved:
            self._record_history([{"kind": "structure", "item_id": rows[0], "before": before, "after": after_state}])
            if as_child:
                self._closed_items.discard(target)
            self.refresh()
            visible = [key for key in rows if self.tree.exists(str(key))]
            self._select_operation_rows(visible, visible[0] if visible else None)
            if visible:
                self.tree.see(str(visible[0]))
            self.app.refresh_header()
            self.app.toast(f"{len(rows)}行を移動しました。", "success")

    def _row_drag_motion(self, event):
        state = self._row_drag
        if not state:
            return
        if not state["moving"] and abs(event.x - state["x"]) + abs(event.y - state["y"]) >= theme.px(6):
            state["moving"] = True
            (self.fixed_tree).configure(cursor="hand2")
            if (self.fixed_tree.grab_current() is None):
                self.fixed_tree.grab_set()
                state["owns_grab"] = True
        if state["moving"]:
            state["pointer"] = event
            self._draw_workspace_targets(state, event)
            self._preview_row_drag(event, state)
            self._queue_row_drag_scroll(state)
            return "break"

    def _row_drag_scroll_direction(self, event):
        pane = self.fixed_tree
        x, y = event.x_root - pane.winfo_rootx(), event.y_root - pane.winfo_rooty()
        height = pane.winfo_height()
        if not (0 <= x < pane.winfo_width() and 0 <= y < height):
            return 0
        _, heading = self._sheet_rows(pane)
        band = min(theme.px(36), max(0, (height - heading) // 3))
        first, last = self.tree.yview()
        if heading <= y < heading + band and first > 0:
            return -1
        if height - band <= y and last < 1:
            return 1
        return 0

    def _queue_row_drag_scroll(self, state):
        if "scroll_job" not in state and self._row_drag_scroll_direction(state["pointer"]):
            state["scroll_job"] = self.after(85, lambda: self._row_drag_scroll_tick(state))

    def _row_drag_scroll_tick(self, state):
        state.pop("scroll_job", None)
        if self._row_drag is state:
            direction = self._row_drag_scroll_direction(state["pointer"])
            if direction:
                self._sheet_yview("scroll", direction, "units")
                self._queue_row_drag_scroll(state)

    def _over_workspace(self, event):
        pane = self.detail_panel
        x, y = event.x_root - pane.winfo_rootx(), event.y_root - pane.winfo_rooty()
        return pane.winfo_ismapped() and 0 <= x < pane.winfo_width() and 0 <= y < pane.winfo_height()

    def _row_promotion_parent(self, state):
        parents = {self.by_id[key]["parent_id"] for key in state.get("item_ids", (state["item_id"],))}
        parent = next(iter(parents)) if len(parents) == 1 else None
        return parent if parent and self.fixed_tree.exists(str(parent)) else None

    def _workspace_zones(self, state):
        return (
            ("promote", "1階層上へ", "green", not self._sort_column and bool(self._row_promotion_parent(state))),
            ("delete", "子作業ごと削除", "red", True),
        )

    def _workspace_drop_action(self, event, state):
        if not self._over_workspace(event):
            return None
        top, height = self._workspace_target_band(state)
        y = event.y_root - self.detail_panel.winfo_rooty()
        if not top <= y < top + height:
            return None
        x = event.x_root - self.detail_panel.winfo_rootx()
        width = self.detail_panel.winfo_width()
        zones = self._workspace_zones(state)
        for index, (action, _, _, enabled) in enumerate(zones, 1):
            if x < width * index // len(zones):
                return action if enabled else None
        return None

    def _workspace_target_band(self, state):
        heading_bottom = theme.px(4)
        panel_height = self.detail_panel.winfo_height()
        height = max(0, min(theme.px(64), panel_height-heading_bottom))
        source_y = self.fixed_tree.winfo_rooty() + state["y"] - self.detail_panel.winfo_rooty()
        top = max(heading_bottom, min(source_y-height//2, panel_height-height))
        return top, height

    def _draw_workspace_targets(self, state=None, event=None):
        colors = theme.COLORS
        if not state:
            for label in self.workspace_targets.values():
                label.place_forget()
            return
        selected = self._workspace_drop_action(event, state)
        zones = self._workspace_zones(state)
        top, height = self._workspace_target_band(state)
        width = self.detail_panel.winfo_width()
        for hidden in self.workspace_targets.keys() - {zone[0] for zone in zones}:
            self.workspace_targets[hidden].place_forget()
        for index, (action, title, color, enabled) in enumerate(zones):
            label = self.workspace_targets[action]
            left, right = width * index // len(zones), width * (index + 1) // len(zones)
            active = action == selected
            label.configure(text=title, bg=colors[color] if active else colors[f"{color}_soft"] if enabled else colors["bg"],
                            fg=colors["white"] if active else colors[color] if enabled else colors["muted"],
                            highlightbackground=colors[color] if active else colors["line"],
                            wraplength=max(1, right-left-theme.px(6)))
            if height:
                label.place(x=left, y=top, width=max(1, right-left), height=height)
            else:
                label.place_forget()
            label.lift()







    def _row_preview_destination(self, event, state):
        pane = self.fixed_tree
        if self._over_workspace(event):
            if self._workspace_drop_action(event, state) == "promote":
                return self._row_promotion_parent(state), True, False
            return None
        x = event.x_root - pane.winfo_rootx()
        y = event.y_root - pane.winfo_rooty()
        if not (0 <= x < pane.winfo_width() and 0 <= y < pane.winfo_height()):
            return None
        if pane.identify_region(x, y) in ("heading", "separator"):
            return None
        # Hit-test against the original slots so moving the preview cannot change its own target.
        if "slots" not in state:
            state["slots"], _ = self._sheet_rows(pane)
        for target, (top, height) in state["slots"].items():
            if top <= y < top+height:
                position = (y-top)/height
                if position < .40:
                    return target, False, False
                if position >= .60:
                    return target, True, False
                return target, False, True
        return None

    def _restore_row_preview(self, state):
        preview = state.pop("preview", None)
        if not preview:
            return
        original, opened = preview
        for pane in (self.tree, self.fixed_tree):
            pane.detach(*(row for row, _, _ in original))
            for row, parent, index in original:
                pane.move(row, parent, index)
            if opened:
                pane.item(opened, open=False)
        for row, _, _ in original:
            self.fixed_tree.item(row, text=self.by_id[int(row)]["code"])
        self.timeline.redraw()
        self._queue_cell_outline()

    def _cancel_row_drag(self, _event=None):
        state, self._row_drag = self._row_drag, None
        if not state:
            return
        if "scroll_job" in state:
            self.after_cancel(state["scroll_job"])
        if state.get("owns_grab") and self.fixed_tree.grab_current() is self.fixed_tree:
            self.fixed_tree.grab_release()
        self._restore_row_preview(state)
        self._clear_drag_feedback()
        self._draw_workspace_targets()
        self.fixed_tree.configure(cursor="")
        if state["moving"]:
            self.app.toast("")
        return "break"

    def _preview_row_drag(self, event, state):
        destination = self._row_preview_destination(event, state)
        action = self._workspace_drop_action(event, state)
        promotion = action == "promote"
        if "destination" in state and destination == state["destination"] and action == state.get("workspace_action"):
            if promotion and state.get("hint"):
                self.workspace_drop.configure(text=state["hint"])
            else:
                self._place_drop_hint(event, state.get("hint"))
            return
        self._restore_row_preview(state)
        self._clear_drag_feedback()
        state["destination"] = destination
        state["workspace_action"] = action
        state.pop("hint", None)
        if destination is None:
            release_hint = {"delete": "離すと子作業ごと削除します。"}
            self.app.toast(release_hint.get(action, "ドロップ先を選んでください。範囲外で離すと取り消します。"))
            self._queue_cell_outline()
            return
        target, after, as_child = destination
        rows = state["item_ids"]
        try:
            if "reserved_codes" not in state:
                with db.connect() as conn:
                    state["reserved_codes"] = records.reserved_wbs_codes(conn, self.app.project_id)
            codes = records.preview_wbs_row_move(self.by_id, state["reserved_codes"], rows, target, after, as_child)
        except (ValueError, sqlite3.Error) as exc:
            self.app.toast(str(exc))
            state["hint"] = "ここには移動できません"
            self._place_drop_hint(event, state["hint"])
            self._queue_cell_outline()
            return
        _, description = _row_drop_description(self.by_id, state["item_id"], target, after, as_child)
        code_list = list(codes.values())
        new_code = code_list[0] if len(code_list) == 1 else f"{code_list[0]} ～ {code_list[-1]}（{len(rows)}行）"
        converts = as_child and self.by_id[target]["is_leaf"]
        conversion = "（移動先はタスク分類になります）" if converts else ""
        self.app.toast(f"移動後の項番 {new_code}　{description}{conversion}")
        position = "1階層上へ" if promotion else "子にする" if as_child else "後ろに挿入" if after else "前に挿入"
        state["hint"] = f"{position}　→　{new_code}{conversion}"
        tree = self.tree
        source_rows, target_row = list(map(str, rows)), str(target)
        if not all(tree.exists(row) for row in source_rows):
            return
        original = [(row, tree.parent(row), tree.index(row)) for row in source_rows]
        parent = target_row if as_child else tree.parent(target_row)
        siblings = [item for item in tree.get_children(parent) if item not in source_rows]
        index = len(siblings) if as_child else siblings.index(target_row) + int(after)
        opened = parent if as_child and not tree.item(parent, "open") else ""
        state["preview"] = original, opened
        for pane in (tree, self.fixed_tree):
            pane.detach(*source_rows)
            for offset, row in enumerate(source_rows):
                pane.move(row, parent, index + offset)
            if opened:
                pane.item(opened, open=True)
            for item, tag in [*((row, "drag_source") for row in source_rows), (target_row, "drag_target")]:
                pane.item(item, tags=(tag, *pane.item(item, "tags")))
        self._drag_marked = {*rows, target}
        for key, code in codes.items():
            self.fixed_tree.item(str(key), text=code)
        if promotion:
            state["hint"] = f"1階層上へ\n移動後の項番 {new_code}"
            self.workspace_drop.configure(text=state["hint"])
        else:
            self._place_drop_hint(event, state["hint"])
        self.timeline.redraw()
        self._queue_cell_outline()

    def _place_drop_hint(self, event, text):
        if not text:
            return
        pane = self.fixed_tree
        self._drop_hint.configure(text=text)
        width = min(pane.winfo_width(), self._drop_hint.winfo_reqwidth())
        height = self._drop_hint.winfo_reqheight()
        x = event.x_root - pane.winfo_rootx()
        y = event.y_root - pane.winfo_rooty()
        inset = theme.px(12)
        top = max(0, y+inset if y+inset+height <= pane.winfo_height() else y-inset-height)
        self._drop_hint.place(x=max(0, min(x+inset, pane.winfo_width()-width)), y=top, width=width)
        self._drop_hint.lift()

    def _clear_drag_feedback(self):
        if hasattr(self, "_drag_line"):
            self._drag_line.place_forget()
            self._drag_message.place_forget()
        self._drop_hint.place_forget()
        for edge in (*self._drag_source_outline, *self._drag_destination_outline):
            edge.place_forget()
        for item_id in getattr(self, "_drag_marked", set()):
            for pane in (self.tree, self.fixed_tree):
                if pane.exists(str(item_id)):
                    tags = pane.item(str(item_id), "tags")
                    pane.item(str(item_id), tags=tuple(tag for tag in tags if tag not in ("drag_source", "drag_target", "drag_invalid")))
        self._drag_marked = set()

    def _update_drag_feedback(self, event, state):
        self._clear_drag_feedback()
        source_id = state["item_id"]
        target = self.tree.identify_row(event.y)
        target_id = int(target) if target and target.isdigit() else None
        bbox = self.tree.bbox(target) if target else None
        position = (event.y - bbox[1]) / bbox[3] if bbox and bbox[3] else 0
        as_child = bool(bbox and 1 / 3 <= position < 2 / 3)
        after = bool(bbox and position >= 2 / 3)
        valid, description = _row_drop_description(self.by_id, source_id, target_id, after, as_child)
        for item_id, tag in ((source_id, "drag_source"), (target_id, "drag_target" if valid else "drag_invalid")):
            for pane in (self.tree, self.fixed_tree):
                if item_id and pane.exists(str(item_id)):
                    tags = tuple(pane.item(str(item_id), "tags"))
                    pane.item(str(item_id), tags=(tag, *tags))
                    self._drag_marked.add(item_id)
        source = self.by_id.get(source_id, {})
        self._drag_message.configure(text=f"移動中：{source.get('code', '')} {source.get('name', '')}  →  {description}")
        self._drag_message.place(x=theme.px(8), y=theme.px(4), relwidth=0.95)
        self._drag_message.lift()
        if bbox and valid and not as_child:
            line_y = bbox[1] + (bbox[3] - theme.px(3) if after else 0)
            self._drag_line.place(x=0, y=line_y, relwidth=1)
            self._drag_line.lift()

    def _row_drag_end(self, event):
        state = self._row_drag
        destination = None
        action = None
        if ((state) and (state["moving"])):
            action = self._workspace_drop_action(event, state)
            destination = self._row_preview_destination(event, state)
            self._cancel_row_drag()
        self._row_drag = None
        self._clear_drag_feedback()
        self.tree.configure(cursor="")
        if not state or not state["moving"]:
            return
        rows = state["item_ids"]
        if action == "delete":
            self._delete_selected_row(item_ids=rows)
            return "break"
        if self._sort_column:
            self.app.toast("列で並べ替え中は行移動できません。並べ替えを解除してください。", "info")
            return "break"
        if destination is None:
            return "break"
        target, after, as_child = destination
        if all(_row_drop_description(self.by_id, key, target, after, as_child)[0] for key in rows):
            self._move_wbs_rows(rows, target, after, as_child)
        return "break"

    def _remember_tree_close(self, _event=None):
        self.timeline.redraw()
        item_id = self.tree.focus()
        if item_id and str(item_id).isdigit():
            self._closed_items.add(int(item_id))
            if self.fixed_tree.exists(item_id):
                self.fixed_tree.item(item_id, open=False)

    def _column_visibility_dialog(self, column=None):
        WorkColumnLayout(self, column)
        return

    def _show_column_layout_menu(self, event, column):
        menu = tk.Menu(self, tearoff=False)
        menu.add_command(label="表示・非表示／列の順番", command=lambda: self._column_visibility_dialog(column))
        if column in self._management_columns():
            label = "移動を終了" if self._column_move_mode else "移動"
            menu.add_command(label=label, command=lambda: self._set_column_move_mode(not self._column_move_mode))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
        return "break"

    def _set_column_move_mode(self, active):
        self._column_move_mode = active
        self._moving_column = None
        self._column_move_marker.place_forget()
        self.tree.configure(cursor="fleur" if active else "")
        if active:
            self.tree.focus_set()
        self.app.toast("列見出しをドラッグして移動。Escで終了。" if active else "列の移動モードを終了しました。")

    def _cancel_column_move(self, _event=None):
        if self._column_move_mode:
            self._set_column_move_mode(False)
            return "break"

    def _start_column_move(self, event):
        if not self._column_move_mode or self.tree.identify_region(event.x, event.y) != "heading":
            return
        index = self._event_column_index(event)
        if index is not None:
            self._moving_column = self.tree["columns"][index]
            return "break"

    def _column_move_target(self, event):
        if self.tree.identify_region(event.x, event.y) not in ("heading", "separator"):
            return
        index = self._event_column_index(event)
        if index is None:
            return
        target = self.tree["columns"][index]
        if target == self._moving_column:
            return
        columns = list(self.tree["displaycolumns"])
        widths = [self.tree.column(column, "width") for column in columns]
        position = columns.index(target)
        left = sum(widths[:position]) - self.tree.xview()[0]*sum(widths) + 2
        before = event.x < left + widths[position]/2
        return target, before, round(left if before else left+widths[position])

    def _preview_column_move(self, event):
        if not self._moving_column:
            return
        self._column_move_marker.place_forget()
        destination = self._column_move_target(event)
        if destination:
            _, _, x = destination
            _, header = self._sheet_rows(self.tree)
            self._column_move_marker.configure(bg=theme.COLORS["accent"])
            self._column_move_marker.place(x=max(0, min(x, self.tree.winfo_width()-3)), y=0,
                                           width=max(2, theme.px(3)), height=header)
            self._column_move_marker.lift()
        return "break"

    def _finish_column_move(self, event):
        column = self._moving_column
        if not column:
            return
        destination = self._column_move_target(event)
        self._moving_column = None
        self._column_move_marker.place_forget()
        if destination:
            target, before, _ = destination
            order = self._management_columns()
            order.remove(column)
            order.insert(order.index(target) + (not before), column)
            self._management_order = order
            self._apply_column_visibility()
            self._save_view_settings()
        return "break"

    def _remember_tree_open(self, _event=None):
        self.timeline.redraw()
        item_id = self.tree.focus()
        if item_id and str(item_id).isdigit():
            self._closed_items.discard(int(item_id))
            if self.fixed_tree.exists(item_id):
                self.fixed_tree.item(item_id, open=True)

    def _set_tree_expanded(self, expanded):
        self.timeline.redraw()
        self._queue_cell_outline()
        for item in self.items:
            if self.tree.exists(str(item["id"])):
                self.tree.item(str(item["id"]), open=expanded)
                if self.fixed_tree.exists(str(item["id"])):
                    self.fixed_tree.item(str(item["id"]), open=expanded)
                if expanded:
                    self._closed_items.discard(item["id"])
                else:
                    self._closed_items.add(item["id"])

    def _bulk_edit_dialog(self):
        selected = [int(item_id) for item_id in self.tree.selection()]
        if not selected:
            self._show_info("一括変更", "変更する行を選択してください。", parent=self)
            return
        with db.connect() as conn:
            _labels, members = common.member_options(conn, self.app.project_id, include_blank=True, blank_label="未割当")
        fields = {
            "状態": ("status", {label: common.WORK_STATUS[label] for label in WORK_STATUS_OPTIONS}),
            "主担当": ("owner_member_id", members),
            "副担当": ("secondary_owner_member_id", members),
        }
        fields = {label: spec for label, spec in fields.items() if self._field_allowed(spec[0])}
        if not fields:
            self.app.toast("このモードで一括変更できる項目はありません。", "info")
            return
        dialog, body = self._workspace_tool("WBS一括変更", width=400, height=330, padding=20)
        ttk.Label(body, text=f"選択した {len(selected)} 行を変更します").pack(anchor="w", pady=(0, 8))
        field_var, value_var = tk.StringVar(value=next(iter(fields))), tk.StringVar()
        field_box = ttk.Combobox(body, textvariable=field_var, values=list(fields), state="readonly", width=30)
        field_box.pack(fill="x", pady=(0, 8))
        value_box = ttk.Combobox(body, textvariable=value_var, state="readonly", width=30)
        value_box.pack(fill="x", pady=(0, 8))

        def update_values(_event=None):
            options = list(fields[field_var.get()][1])
            value_box.configure(values=options)
            value_var.set(options[0] if options else "")

        def apply():
            key, mapping = fields[field_var.get()]
            if value_var.get() not in mapping:
                return
            try:
                with db.connect() as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    history = []
                    for item_id in selected:
                        before = self._snapshot_work_item(conn, item_id)
                        if not before:
                            raise ValueError("選択した項目が見つかりません")
                        history.append({"item_id": item_id, "before": before})
                    value = mapping[value_var.get()]
                    changed = [operation["item_id"] for operation in history if operation["before"][key] != value]
                    wbs_review.invalidate_execution(conn, self.app.project_id, changed)
                    records.bulk_update_work_items(conn, self.app.project_id, selected, key, value, self.app.pm_id)
                    for operation in history:
                        operation["after"] = self._snapshot_work_item(conn, operation["item_id"])
            except Exception as exc:
                self._show_error("一括変更", str(exc), parent=dialog)
                return
            self._record_history(history)
            dialog.destroy()
            self.refresh()
            self.app.refresh_header()
            self.app.toast(f"{len(selected)}行を変更しました。", "success")

        field_box.bind("<<ComboboxSelected>>", update_values)
        update_values()
        ttk.Button(body, text="変更", style="Primary.TButton", command=apply).pack(side="right")
        ttk.Button(body, text="キャンセル", style="Secondary.TButton", command=dialog.destroy).pack(side="right", padx=(0, 8))

    def _insert_row_before(self):
        item = self._selected()
        if not item:
            return
        name = self._ask_value("行の挿入", "作業名")
        if not name or not name.strip():
            return
        try:
            with db.connect() as conn:
                before = records.capture_wbs_structure(conn, self.app.project_id)
                result = records.insert_work_item_before(conn, self.app.project_id, item["id"], self.app.pm_id, name)
                after = records.capture_wbs_structure(conn, self.app.project_id)
        except Exception as exc:
            self._show_error("行の挿入", str(exc), parent=self)
            return
        self._record_history([{"kind": "structure", "item_id": result["item_id"], "before": before, "after": after}])
        self.refresh()
        item_id = result["item_id"]
        if self.tree.exists(str(item_id)):
            self.tree.selection_set(str(item_id))
            self.tree.focus(str(item_id))
            self.tree.see(str(item_id))
        self.app.refresh_header()

    def _delete_rows_shortcut(self, _event=None):
        if self._selection_mode == "cells":
            self._clear_selected_cells()
        elif self.work_mode == "structure":
            self._delete_selected_row()
        return "break"

    def _clear_selected_cells(self):
        rectangle = self._cell_rectangle()
        if not rectangle:
            return
        ids, columns = rectangle
        fields = {WBS_TABLE_FIELDS[index] for index in columns}
        clearable = {field for field in fields & CLEARABLE_FIELDS if self._field_allowed(field)}
        operations = []
        skipped = fields != clearable
        try:
            with db.connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                lookups = self._paste_lookups(conn)
                for key in ids:
                    editable = clearable if self.by_id[key]["is_leaf"] else clearable - ROLLED_UP_FIELDS
                    skipped |= editable != clearable
                    if not editable:
                        continue
                    before = self._snapshot_work_item(conn, key)
                    if not before:
                        raise ValueError("作業が変更されました。セルを選び直してください。")
                    data = dict(before)
                    self._apply_pasted_values(data, dict.fromkeys(editable, ""), lookups, cell_paste=True)
                    if "planned_start" in editable:
                        data["planned_duration"] = None
                    if "progress_pct" in editable:
                        data["actual_end"] = None
                    if self.work_mode == "progress":
                        data.update(wbs_review.task_actuals(data, before, editable))
                    if data != before:
                        self._save_mode_values(conn, data, before)
                        after = self._snapshot_work_item(conn, key)
                        kind = "plan_dates" if editable & PLAN_DATE_FIELDS else "cell_clear"
                        operations.append(dict(kind=kind, item_id=key, before=before, after=after))
        except (ValueError, sqlite3.Error) as exc:
            self._show_error("セルの値をクリア", str(exc), parent=self)
            return
        if not operations:
            self.app.toast("選択範囲にクリアできる値がありません。")
            return
        self._record_history(operations)
        self.refresh()
        self.app.refresh_header()
        note = " 必須項目・自動集計・ロック中の値は保持しました。" if skipped else ""
        self.app.toast(f"{len(operations)}行の値をクリアしました。Ctrl+Zで戻せます。{note}", "success")

    def _add_row_delete_commands(self, menu, label):
        selected = [int(key) for key in self.tree.selection() if key.isdigit()]
        has_children = any(not self.by_id[key]["is_leaf"] for key in selected)
        menu.add_command(label=f"{label}（子作業も削除）" if has_children else label,
                         command=self._delete_selected_row)
        if has_children:
            menu.add_command(label="子作業を残して削除（1階層上げる）",
                             command=lambda: self._delete_selected_row(include_children=False))
            targets = records.wbs_child_transfer_targets(self.items, selected)
            menu.add_command(label="子作業を別の分類へ移して削除",
                             command=lambda: self._choose_delete_transfer(selected, targets),
                             state="normal" if targets else "disabled")

    def _choose_delete_transfer(self, item_ids, targets):
        dialog = Modal(self, "子作業を移して削除", width=340, workspace=self)
        source = self.by_id[item_ids[0]]
        deleted = f"{source['code']} {source['name']}" if len(item_ids) == 1 else f"選択した{len(item_ids)}行"
        dialog.subtitle_label.configure(text=f"削除する行：{deleted}\n子作業を追加する分類を選んでください。")
        frame, listing = make_table(dialog.content, [
            {"key": "code", "label": "項番", "width": 74, "stretch": False},
            {"key": "name", "label": "移し先の分類", "width": 160, "stretch": True},
        ], height=8, selectmode="browse")
        frame.pack(fill="both", expand=True)
        for target in targets:
            listing.insert("", "end", iid=str(target["id"]), values=(target["code"], target["name"]))

        def apply(_event=None):
            selection = listing.selection()
            if selection and self._delete_selected_row(item_ids=item_ids, transfer_to=int(selection[0]), include_children=False):
                dialog.destroy()
            return "break"

        button = ttk.Button(dialog.footer, text="移して削除", style="Primary.TButton", command=apply, state="disabled")
        button.pack(side="right")
        listing.bind("<<TreeviewSelect>>", lambda _event: button.state(["!disabled"] if listing.selection() else ["disabled"]))
        listing.bind("<Return>", apply)
        listing.bind("<Escape>", lambda _event: dialog.cancel())
        listing.focus_set()

    def _delete_selected_row(self, item=None, *, include_children=True, item_ids=None, transfer_to=None):
        if self.work_mode != "structure":
            return
        if item_ids is None:
            if (item is None):
                item_ids = [int(key) for key in self.tree.selection() if key.isdigit()]
            else:
                item = item or self._selected()
                item_ids = [item["id"]] if item else []
        if not item_ids:
            return
        active_id = item_ids[0]
        following = [transfer_to] if transfer_to is not None else []
        if transfer_to is None and len(item_ids) > 1:
            visible = self._visible_item_ids()
            selected = set(item_ids)
            first = next((i for i, key in enumerate(visible) if key in selected), len(visible))
            following = visible[first:] + visible[:first][::-1]
        deleted = hidden = 0
        try:
            with db.connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                before = records.capture_wbs_structure(conn, self.app.project_id)
                deleted, hidden = records.remove_work_items(
                    conn, self.app.project_id, item_ids, self.app.pm_id,
                    include_children=include_children, transfer_to=transfer_to)
                after = records.capture_wbs_structure(conn, self.app.project_id)
        except Exception as exc:
            self._show_error("行の削除", str(exc), parent=self)
            return
        operation = {"kind": "structure", "item_id": active_id, "before": before, "after": after}
        self._record_history([operation])
        self.refresh()
        if following:
            visible = set(self._visible_item_ids())
            neighbor = next((key for key in following if key in visible), None)
            self._operation_anchor = neighbor
            self._select_operation_rows([neighbor] if neighbor is not None else [], neighbor)
            if neighbor is not None:
                self.tree.see(str(neighbor))
        self.app.refresh_header()
        self._queue_row_focus()
        message = f"{deleted + hidden}件を削除しました。Ctrl+Zで元に戻せます。"
        if hidden:
            message = (f"{deleted + hidden}件を削除（{hidden}件は関連記録を保持して非表示）。"
                       "Ctrl+Z／ファイル → 削除した作業を戻す")
        self.app.toast(message, "success")
        return True

    def _queue_row_focus(self):
        # Let the context menu finish restoring its previous focus before choosing the table.
        if self._row_focus_job is None:
            self._row_focus_job = self.after_idle(self._focus_rows)

    def _focus_rows(self):
        self._row_focus_job = None
        pane = self.tree
        if pane.winfo_ismapped():
            pane.focus_set()

    def _restore_hidden_form(self):
        """List rows hidden by deletion and bring a chosen one back with its branch."""
        with db.connect() as conn:
            rows = [dict(row) for row in conn.execute(
                "SELECT id,code,name,parent_id FROM work_items WHERE project_id=? AND archived=1 ORDER BY id",
                (self.app.project_id,))]
        if not rows:
            self._show_info("削除した作業を戻す", "戻せる作業はありません。", parent=self)
            return
        dialog = Modal(self, "削除した作業を戻す", width=440, workspace=self)
        dialog.subtitle_label.configure(
            text="確認記録や依存関係があるため非表示にした作業です。戻す作業を選んでください。子作業も一緒に戻ります。")
        listing = ttk.Treeview(dialog.content, columns=("name",), show="tree headings", height=10, selectmode="browse")
        listing.heading("#0", text="項番")
        listing.heading("name", text="作業名")
        listing.column("#0", width=theme.px(110), stretch=False)
        listing.column("name", width=theme.px(220))
        hidden = {row["id"] for row in rows}
        pending = list(rows)
        while pending:
            # Insert parents before children; ids normally ascend that way, but moves can reorder them.
            waiting = []
            for row in pending:
                parent = str(row["parent_id"]) if row["parent_id"] in hidden else ""
                if parent and not listing.exists(parent):
                    waiting.append(row)
                    continue
                listing.insert(parent, "end", iid=str(row["id"]), text=records.hidden_code_label(row["code"]),
                               values=(row["name"],), open=True)
            if len(waiting) == len(pending):
                for row in waiting:
                    listing.insert("", "end", iid=str(row["id"]), text=records.hidden_code_label(row["code"]),
                                   values=(row["name"],), open=True)
                break
            pending = waiting
        listing.pack(fill="both", expand=True)
        dialog.listing = listing
        first = listing.get_children()[0]
        listing.selection_set(first)
        listing.focus(first)

        def restore(_event=None):
            selected = listing.selection()
            if not selected:
                return "break"
            item_id = int(selected[0])
            try:
                with db.connect() as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    before = records.capture_wbs_structure(conn, self.app.project_id)
                    count = records.restore_archived_branch(conn, self.app.project_id, item_id, self.app.pm_id)
                    after = records.capture_wbs_structure(conn, self.app.project_id)
            except (ValueError, sqlite3.Error) as exc:
                dialog.notify("削除した作業を戻す", str(exc))
                return "break"
            self._record_history([{"kind": "structure", "item_id": item_id, "before": before, "after": after}])
            dialog.destroy()
            self.refresh()
            if not self.tree.exists(str(item_id)):
                self._reset_filters()
            if self.tree.exists(str(item_id)):
                self.tree.selection_set(str(item_id))
                self.tree.focus(str(item_id))
                self.tree.see(str(item_id))
            self.app.refresh_header()
            self.app.toast(f"{count}件の作業を戻しました。Ctrl+Zで再び非表示にできます。", "success")
            return "break"

        listing.bind("<Double-1>", restore)
        listing.bind("<Return>", restore)
        ttk.Button(dialog.footer, text="戻す", style="Primary.TButton", command=restore).pack(side="right")
        listing.focus_set()

    def _archived_items(self):
        with db.connect() as conn:
            rows = [dict(row) for row in conn.execute("SELECT id,code,name FROM work_items WHERE project_id=? AND archived=1 ORDER BY id", (self.app.project_id,))]
        if not rows:
            self._show_info("アーカイブ", "アーカイブされた項目はありません。", parent=self)
            return
        item_id = self._ask_value("アーカイブ復元", "復元するIDを入力してください（親から順に復元）\n" + "\n".join(
            f"{row['id']}: {row['code']} {row['name']}" for row in rows), integer=True)
        if item_id is None:
            return
        try:
            with db.connect() as conn:
                before = records.capture_wbs_structure(conn, self.app.project_id)
                records.restore_archived_item(conn, self.app.project_id, item_id, self.app.pm_id)
                after = records.capture_wbs_structure(conn, self.app.project_id)
        except Exception as exc:
            self._show_error("復元", str(exc), parent=self)
            return
        self._record_history([{"kind": "structure", "item_id": item_id, "before": before, "after": after}])
        self.refresh()
        self.app.refresh_header()

    def _on_cell_focus(self, event):
        pane = event.widget
        if pane is self.fixed_tree and self._keep_drag_selection():
            return "break"
        item_id = pane.identify_row(event.y)
        region = pane.identify_region(event.x, event.y)
        if item_id and not item_id.isdigit():
            return "break"
        if region == "tree" and item_id:
            self._selection_mode = "rows"
            self._cell_anchor = self._cell_end = None
            self._active_item_id = int(item_id)
            # Let Treeview implement Ctrl/Shift multi-row selection, then mirror it.
            self.after_idle(lambda: self._sync_pane_selection(pane))
            self._queue_cell_outline()
            return
        index = self._event_column_index(event)
        if region == "cell" and item_id and index is not None:
            self._select_cells(int(item_id), index, bool(event.state & 0x0001))
            pane.focus_set()
            return "break"

    def _scroll_changed(self, scrollbar, first, last, vertical=False):
        scrollbar.set(first, last)
        if vertical and hasattr(self, "fixed_tree"):
            self.fixed_tree.yview_moveto(float(first))
            if hasattr(self, "timeline"):
                for key in self.sheet_panes.detached.intersection(self.sheet_panes.popup_scrollbars):
                    self.sheet_panes.popup_scrollbars[key].set(first, last)
                self.timeline.redraw()
        self._queue_cell_outline()

    def _main_tree_selected(self, _event=None):
        self._sync_pane_selection(self.tree)

    def _fixed_tree_selected(self, _event=None):
        self._sync_pane_selection(self.fixed_tree)

    def _sync_pane_selection(self, pane):
        if self._syncing_selection:
            return
        other = self.tree if pane is self.fixed_tree else self.fixed_tree
        selection = tuple(row for row in pane.selection() if row.isdigit())
        if selection != pane.selection():
            pane.selection_set(selection)
        if set(other.selection()) != set(selection):
            self._syncing_selection = True
            other.selection_set(selection)
            if pane.focus():
                other.focus(pane.focus())
            self._syncing_selection = False
        focused = pane.focus()
        if self._selection_mode == "rows" and focused.isdigit() and pane.exists(focused):
            self._active_item_id = int(focused)
        self._update_active_cell_hint()
        self._queue_cell_outline()

    def _fixed_tree_opened(self, _event=None):
        item_id = self.fixed_tree.focus()
        if item_id and self.tree.exists(item_id):
            self._closed_items.discard(int(item_id))
            self.tree.item(item_id, open=True)
            self.timeline.redraw()

    def _fixed_tree_closed(self, _event=None):
        item_id = self.fixed_tree.focus()
        if item_id and self.tree.exists(item_id):
            self._closed_items.add(int(item_id))
            self.tree.item(item_id, open=False)
            self.timeline.redraw()

    def _fixed_mousewheel(self, event):
        self._sheet_yview("scroll", int(-event.delta / 120), "units")
        return "break"

    def _sheet_yview(self, *args):
        state = self._row_drag
        pointer = state.get("pointer") if state else None
        if pointer:
            position = self.tree.yview()[0]
            self._restore_row_preview(state)
            self.tree.yview_moveto(position)
            state.pop("slots", None)
            state.pop("destination", None)
        self.tree.yview(*args)
        self._scroll_changed(self.sheet_scrollbar, *self.tree.yview(), vertical=True)
        if pointer:
            self._preview_row_drag(pointer, state)

    def _queue_cell_outline(self, _event=None):
        if self._outline_job is None:
            self._outline_job = self.after_idle(self._run_cell_outline)

    def _run_cell_outline(self):
        self._outline_job = None
        self._draw_cell_outline()

    def _draw_operation_column(self, rows, header, boundaries):
        lane = self.operation_column
        lane.delete("all")
        colors = theme.COLORS
        lane.configure(bg=colors["white"])
        width = self._operation_width
        lane.create_rectangle(0, 0, width, header, fill=colors["slate_soft"], outline=colors["line"])
        lane.create_text(width/2, header/2, text="操作", fill=colors["text"], font=self._sheet_font(theme.FONT_SMALL))
        selected = set(self.tree.selection())
        for key, (top, height) in rows.items():
            row = str(key)
            if self.by_id[key]["wbs_state"] == "done":
                lane.create_rectangle(0, top, width, top+height, fill=colors["completed_row"], outline="")
            cy = top+height/2
            half = self._operation_button_half(height)
            is_selected = row in selected
            lane.create_rectangle(width/2-half, cy-half, width/2+half, cy+half,
                                  fill=colors["accent_soft"] if is_selected else colors["panel"],
                                  outline=colors["accent"] if is_selected else colors["muted"])
            if self.tree.get_children(row):
                mark = "−" if self.tree.item(row, "open") else "+"
            else:
                mark = "✓" if is_selected else ""
            if mark:
                lane.create_text(width/2, cy, text=mark, fill=colors["text"], font=self._sheet_font(theme.FONT_BOLD))
        for _, top, depth, color, thickness in boundaries:
            if not depth:
                lane.create_rectangle(0, top, width, top+thickness, fill=color, outline="")
        thickness = max(2, self._sheet_px(2))
        for key, (top, height) in rows.items():
            if str(key) in selected:
                for y in (top, top+height-thickness):
                    lane.create_rectangle(0, y, width, y+thickness, fill=colors["accent"], outline="",
                                          tags=("selected_row",))

    def _operation_button_half(self, row_height):
        return min(theme.px(10), max(1, row_height // 2 - 2))

    def _operation_row(self, event):
        y = event.y_root - self.fixed_tree.winfo_rooty()
        row = self.fixed_tree.identify_row(y)
        return int(row) if row.isdigit() else None

    def _operation_over_button(self, event, row):
        _, top, _, height = self.fixed_tree.bbox(str(row))
        y = event.y_root - self.fixed_tree.winfo_rooty()
        half = self._operation_button_half(height)
        return abs(event.x-self._operation_width/2) <= half and abs(y-top-height/2) <= half

    def _select_operation_rows(self, rows, focused):
        rows = list(rows)
        if focused not in rows:
            focused = rows[-1] if rows else None
        self._selection_mode = "rows"
        self._cell_anchor = self._cell_end = None
        self._active_item_id = focused
        for pane in (self.tree, self.fixed_tree):
            pane.selection_set([str(row) for row in rows])
            pane.focus("" if focused is None else str(focused))
        self.tree.focus_set()
        self._update_active_cell_hint()
        self._queue_cell_outline()

    def _select_operation_range(self, anchor, row):
        ids = self._visible_item_ids()
        if row not in ids:
            return
        end = ids.index(row)
        first, last = sorted((ids.index(anchor) if anchor in ids else end, end))
        self._select_operation_rows(ids[first:last+1], row)

    def _operation_press(self, event):
        self._operation_drag = None
        row = self._operation_row(event)
        if row is None:
            return "break"
        if event.state & 0x0001:
            self._select_operation_range(self._operation_anchor, row)
        elif event.state & 0x0004:
            selected = {int(key) for key in self.tree.selection() if key.isdigit()}
            toggled = selected ^ {row}
            self._select_operation_rows([key for key in self._visible_item_ids() if key in toggled], row)
            self._operation_anchor = row
        else:
            self._operation_anchor = row
            self._select_operation_rows([row], row)
            self._operation_drag = {"row": row, "toggle": self._operation_over_button(event, row)}
        return "break"

    def _operation_motion(self, event):
        row = self._operation_row(event)
        state = self._operation_drag
        if state and row is not None:
            if row != state["row"] or not self._operation_over_button(event, row):
                state["toggle"] = False
            if not state["toggle"]:
                self._select_operation_range(state["row"], row)
        return "break"

    def _operation_release(self, event):
        state, self._operation_drag = self._operation_drag, None
        row = self._operation_row(event)
        if not state or row is None:
            return "break"
        if row != state["row"]:
            self._select_operation_range(state["row"], row)
        elif state["toggle"] and self._operation_over_button(event, row) and self.tree.get_children(str(row)):
            opening = not self.tree.item(str(row), "open")
            for pane in (self.tree, self.fixed_tree):
                pane.item(str(row), open=opening)
            if opening:
                self._closed_items.discard(row)
            else:
                self._closed_items.add(row)
            self.timeline.redraw()
            self._queue_cell_outline()
        return "break"

    def _operation_menu(self, event):
        row = self._operation_row(event)
        if row is None:
            return "break"
        if self._selection_mode != "rows" or str(row) not in self.tree.selection():
            self._operation_anchor = row
            self._select_operation_rows([row], row)
        menu = tk.Menu(self, tearoff=False)
        menu.add_command(label="選択行をコピー", command=self._copy_rows)
        if len(self.tree.selection()) == 1:
            self._add_review_command(menu, row)
        if self.work_mode == "structure":
            if len(self.tree.selection()) == 1:
                menu.add_command(label="作業名をまとめて追加", command=lambda: self._paste_rows(add_names=True))
                menu.add_command(label="前提に合わせて後続をずらす", command=lambda: self._shift_successors(row))
                if not self.by_id[row]["is_leaf"]:
                    menu.add_command(label="子作業を含めて複製", command=self._duplicate_branch)
            menu.add_command(label="選択行をグループ化", command=self._group_selected_rows,
                             state="normal" if len(self.tree.selection()) > 1 else "disabled")
            self._add_row_move_commands(menu)
            self._add_row_delete_commands(menu, "選択行を削除")
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
        return "break"

    def _sheet_rows(self, pane, height=None):
        height = pane.winfo_height() if height is None else height
        limit = min(height, pane.winfo_height()) if pane.get_children() else 0
        for y in range(limit):
            row = pane.identify_row(y)
            box = pane.bbox(row) if row else ()
            if box:
                break
        else:
            return {}, self._sheet_px(31)
        header, step = box[1], box[3]
        rows = {}
        top = header
        while row and top < height:
            if row.isdigit():
                rows[int(row)] = top, step
            top += step
            kids = pane.get_children(row) if pane.item(row, "open") else ()
            if kids:
                row = kids[0]
            else:
                while row:
                    sibling = pane.next(row)
                    if sibling:
                        row = sibling
                        break
                    row = pane.parent(row)
        return rows, header

    def _draw_group_boundaries(self):
        for pane, lines in self._group_boundary_lines.items():
            rows, header = self._sheet_rows(pane) if pane.winfo_ismapped() else ({}, self._sheet_px(31))
            boundaries = [(str(key), top, self.by_id[key]["depth"], *self._row_boundary(str(key)))
                          for key, (top, _) in rows.items()]
            for index, (row, top, depth, color, thickness) in enumerate(boundaries):
                if index == len(lines):
                    lines.append(self._sheet_rule(pane))
                line = lines[index]
                left = 0
                if pane is self.fixed_tree and depth and "name" in pane["displaycolumns"]:
                    box = pane.bbox(row, "name")
                    if box:
                        left = self._category_guide_x(box[0], box[2], depth)
                if left >= pane.winfo_width():
                    line.place_forget()
                    continue
                line.configure(bg=color)
                line.place(x=left, y=top, relwidth=1, width=-left, height=thickness)
                line.lower()
            for line in lines[len(boundaries):]:
                line.place_forget()
            if pane is self.tree:
                self._draw_inactive_cells(rows)
            selected = set(pane.selection())
            thickness = max(2, self._sheet_px(2))
            positions = [y for key, (top, height) in rows.items() if str(key) in selected
                         for y in (top, top+height-thickness)]
            markers = self._selected_row_lines[pane]
            for index, y in enumerate(positions):
                if index == len(markers):
                    markers.append(self._sheet_rule(pane))
                line = markers[index]
                line.configure(bg=theme.COLORS["accent"])
                line.place(x=0, y=y, relwidth=1, height=thickness)
                line.lift()
            for line in markers[len(positions):]:
                line.place_forget()
            if pane is self.fixed_tree and pane.winfo_ismapped():
                self._draw_operation_column(rows, header, boundaries)

    def _sheet_rule(self, pane):
        line = tk.Frame(pane, borderwidth=0, highlightthickness=0)
        if pane is self.fixed_tree:
            self._bind_item_drag_surface(line)
        else:
            self._bind_management_overlay(line)
        return line

    def _bind_management_overlay(self, widget):
        for sequence, callback in (
            ("<Button-1>", self._on_cell_focus), ("<Double-1>", self._on_tree_double_click),
            ("<Button-3>", self._show_row_menu),
        ):
            widget.bind(sequence, lambda event, handler=callback: self._forward_item_event(event, handler, pane=self.tree))
        widget.bind("<MouseWheel>", self._fixed_mousewheel)
        widget.bind("<Control-MouseWheel>", self._zoom_wheel)

    def _draw_inactive_cells(self, rows):
        pane = self.tree
        columns = [(key, WBS_TABLE_FIELDS[pane["columns"].index(key)], pane.column(key, "anchor"))
                   for key in pane["displaycolumns"]]
        colors = theme.COLORS
        normal = self._sheet_font(theme.FONT)
        bold = self._sheet_font(theme.FONT_BOLD)
        viewport = pane.winfo_width()
        used = 0
        for key in rows:
            item, row = self.by_id[key], str(key)
            completed = item["wbs_state"] == "done"
            for column, field, anchor in columns:
                if self._field_allowed(field) and (item["is_leaf"] or field not in ROLLED_UP_FIELDS):
                    continue
                box = pane.bbox(row, column)
                if not box:
                    continue
                x, y, width, height = box
                if width <= 0 or x >= viewport or x + width <= 0:
                    continue
                if used == len(self._inactive_cells):
                    label = tk.Label(pane, borderwidth=0, highlightthickness=0, padx=3, pady=0)
                    self._bind_management_overlay(label)
                    self._inactive_cells.append(label)
                label = self._inactive_cells[used]
                used += 1
                label.configure(text=pane.set(row, column), anchor=anchor, font=normal if item["is_leaf"] else bold,
                                bg=colors["completed_row" if completed else "inactive_cell"],
                                fg=colors["inactive_text"])
                depth = item["depth"]
                top = theme.px(1 if depth else 2)
                label.place(x=x, y=y+top, width=width, height=max(1, height-top))
                label.lift()
        for label in self._inactive_cells[used:]:
            label.place_forget()

    def _draw_category_cells(self):
        pane = self.fixed_tree
        labels = self._category_labels
        used = 0
        categories = {}
        if pane["displaycolumns"] == ("name", "child_name") and pane.winfo_ismapped() and pane.get_children():
            normal = self._sheet_font(theme.FONT)
            bold = self._sheet_font(theme.FONT_BOLD)
            measure = {spec: font.Font(root=self, font=spec) for spec in (normal, bold)}
            colors = theme.COLORS
            viewport_bottom = pane.winfo_height()
            y = 0
            previous_row = ""
            while y < viewport_bottom:
                row = pane.identify_row(y)
                box = pane.bbox(row, "name") if row else ()
                if not box:
                    if previous_row:
                        break
                    y += 1
                    continue
                x, top, width, height = box
                y = max(y+1, top+height)
                if row == previous_row:
                    continue
                previous_row = row
                if not row.isdigit():
                    continue
                name = str(pane.set(row, "name"))
                bottom = min(top+height, viewport_bottom)
                category = row if name else pane.parent(row)
                while category:
                    bounds = categories.get(category)
                    if bounds is None:
                        categories[category] = [x, top, width, bottom, bottom if category == row else top]
                    else:
                        bounds[3] = bottom
                    category = pane.parent(category)
                if not name:
                    continue
                if self._inline_editor and str(self._inline_editor["item"]["id"]) == row:
                    continue
                tags = pane.item(row, "tags")
                spec = bold if "parent" in tags else normal
                depth = self.by_id[int(row)]["depth"]
                left = self._category_guide_x(x, width, depth)
                name = name.removeprefix("　" * depth)
                text_width = measure[spec].measure(name) + 6
                inset = left-x
                if not depth and text_width <= width:
                    continue
                available = min(pane.winfo_width()-left, width+pane.column("child_name", "width")-inset)
                if available <= 0:
                    continue
                if used == len(labels):
                    label = tk.Label(pane, anchor="w", padx=3, pady=0, borderwidth=0, highlightthickness=0)
                    self._bind_item_drag_surface(label)
                    labels.append(label)
                label = labels[used]
                used += 1
                bg, fg = colors["white"], colors["text"]
                for tag in reversed(tags):
                    bg = pane.tag_configure(tag, "background") or bg
                    fg = pane.tag_configure(tag, "foreground") or fg
                label.configure(text=theme.ellipsize(name, available-6, measure[spec].measure), font=spec, bg=bg, fg=fg)
                _, boundary = self._row_boundary(row)
                # Cover the native text across the category cell, even when it has a wider indent.
                cover_width = min(available, max(width-inset, text_width))
                label.place(x=left, y=top+boundary, width=cover_width, height=height-boundary)
                label.lift()
        for label in labels[used:]:
            label.place_forget()
        for index, (category, bounds) in enumerate(categories.items()):
            self._place_category_guide(index, bounds, self.by_id[int(category)]["depth"])
        for guides in self._category_guides[len(categories):]:
            for edge in guides:
                edge.place_forget()

    def _place_category_guide(self, index, bounds, depth):
        pane = self.fixed_tree
        if index == len(self._category_guides):
            edges = tuple(tk.Frame(pane, borderwidth=0, highlightthickness=0) for _ in range(2))
            for edge in edges:
                self._bind_item_drag_surface(edge)
            self._category_guides.append(edges)
        x, y, width, bottom, band_top = bounds
        left = self._category_guide_x(x, width, depth)
        next_left = self._category_guide_x(x, width, depth+1)
        thickness = max(1, theme.px(2 if not depth else 1))
        tint, color, _ = theme.WBS_DEPTH_COLORS[theme.wbs_depth_color_index(depth)]
        edge, band = self._category_guides[index]
        right = min(x+width, pane.winfo_width())
        if left >= right or bottom <= y:
            edge.place_forget()
            band.place_forget()
            return
        if bottom > band_top and next_left > left:
            band.configure(bg=tint)
            band.place(x=left, y=band_top, width=next_left-left, height=bottom-band_top)
            band.lift()
        else:
            band.place_forget()
        edge.configure(bg=color)
        edge.place(x=left, y=y, width=min(thickness, right-left), height=bottom-y)
        edge.lift()

    def _category_guide_x(self, x, width, depth):
        visible_width = max(0, min(width, self.fixed_tree.winfo_width()-x))
        step = min(self._sheet_px(11), (visible_width // 2) / self._category_depth)
        return x + round(min(depth, self._category_depth) * step)

    def _bind_item_drag_surface(self, widget):
        for sequence, handler in (
            ("<Button-1>", self._item_overlay_press), ("<B1-Motion>", self._row_drag_motion),
            ("<ButtonRelease-1>", self._row_drag_end), ("<Double-1>", self._on_tree_double_click),
            ("<Button-3>", self._show_row_menu),
        ):
            widget.bind(sequence, lambda event, callback=handler: self._forward_item_event(event, callback))
        widget.bind("<MouseWheel>", self._fixed_mousewheel)
        widget.bind("<Control-MouseWheel>", self._zoom_wheel)

    def _item_overlay_press(self, event):
        self._row_drag_start(event)
        if self._keep_drag_selection():
            return "break"
        if self.fixed_tree.identify_region(event.x, event.y) == "tree":
            row = self.fixed_tree.identify_row(event.y)
            if row.isdigit():
                self._select_cells(int(row), 0, bool(event.state & 0x0001))
                self.fixed_tree.focus_set()
                return "break"
        return self._on_cell_focus(event)

    def _keep_drag_selection(self):
        if self._row_drag and self._row_drag.get("keep_selection"):
            self.fixed_tree.focus_set()
            return True
        return False

    def _forward_item_event(self, event, callback, *, pane=None):
        pane = pane or self.fixed_tree
        event.widget = pane
        event.x = event.x_root - pane.winfo_rootx()
        event.y = event.y_root - pane.winfo_rooty()
        return callback(event)

    def _draw_row_drag_outline(self):
        state = self._row_drag
        for edge in (*self._drag_source_outline, *self._drag_destination_outline):
            edge.place_forget()
        if not state or not state["moving"]:
            return
        pane = self.fixed_tree
        width = pane.winfo_width()
        thickness = max(2, theme.px(2))
        target, _, as_child = state.get("destination") or (None, False, False)
        for key, edges, line_only, color in (
            (state["item_id"], self._drag_source_outline, False, theme.COLORS["red"]),
            (target if as_child else state["item_id"], self._drag_destination_outline,
             not as_child, theme.COLORS["green"]),
        ):
            if edges is self._drag_destination_outline and not state.get("preview"):
                continue
            box = pane.bbox(str(key))
            if not box:
                continue
            _, y, _, height = box
            if line_only:
                inset = theme.px(6)
                rectangles = ((inset, y+thickness, max(1, width-2*inset), thickness),)
            else:
                rectangles = ((0, y, width, thickness), (0, y+height-thickness, width, thickness),
                              (0, y, thickness, height), (width-thickness, y, thickness, height))
            for edge, (x, top, w, h) in zip(edges, rectangles):
                edge.configure(bg=color)
                edge.place(x=x, y=top, width=w, height=h)
                edge.lift()

    def _draw_cell_outline(self):
        self._draw_category_cells()
        self._draw_group_boundaries()
        self._draw_row_drag_outline()
        if self._drop_hint.winfo_manager():
            self._drop_hint.lift()
        for edge in (*self._cell_outline, *self._fixed_cell_outline):
            edge.place_forget()
        rectangle = self._cell_rectangle()
        if not rectangle:
            return
        ids, selected_columns = rectangle
        columns = list(self.tree["columns"])
        for pane, outlines in ((self.tree, self._cell_outline), (self.fixed_tree, self._fixed_cell_outline)):
            displayed = set(pane["displaycolumns"])
            boxes = []
            for item_id in ids:
                for index in selected_columns:
                    key = self._display_cell(item_id, columns[index])
                    if key not in displayed and not (key == "#0" and pane is self.fixed_tree):
                        continue
                    box = pane.bbox(str(item_id), key)
                    if box and box[2] > 0:
                        boxes.append(box)
            if not boxes:
                continue
            gutter = 0
            x1 = max(gutter, min(box[0] for box in boxes))
            y1 = min(box[1] for box in boxes)
            x2 = min(pane.winfo_width(), max(box[0] + box[2] for box in boxes))
            y2 = min(pane.winfo_height(), max(box[1] + box[3] for box in boxes))
            if x2 <= x1 or y2 <= y1:
                continue
            thickness = max(2, theme.px(2))
            rectangles = ((x1, y1, x2 - x1, thickness), (x1, y2 - thickness, x2 - x1, thickness),
                          (x1, y1, thickness, y2 - y1), (x2 - thickness, y1, thickness, y2 - y1))
            locked = not any(self._field_allowed(WBS_TABLE_FIELDS[i]) for i in selected_columns
                             if columns[i] in displayed)
            if (((len(selected_columns) == 1) and (WBS_TABLE_FIELDS[selected_columns[0]] in ROLLED_UP_FIELDS) and (len(ids) == 1) and (not self.by_id[ids[0]]["is_leaf"]))):
                locked = True
            for index, (edge, (x, y, width, height)) in enumerate(zip(outlines, rectangles)):
                color = "red" if (index < 2) else "muted" if locked else "accent"
                edge.configure(bg=theme.COLORS[color])
                edge.place(x=x, y=y, width=width, height=height)
                edge.lift()

    def _edit_focused_cell(self, _event=None):
        item_id = self._active_item_id or self.tree.focus() or (self.tree.selection()[0] if self.tree.selection() else None)
        if item_id:
            self._begin_cell_edit(item_id, f"#{self._active_column + 1}")
        return "break"

    def _update_active_cell_hint(self):
        if hasattr(self, "timeline"):
            self.timeline.redraw()
        selected = self.tree.selection()
        self._sync_detail_panel(selected)
        self.progress_button.state(["!disabled"] if len(selected) == 1 else ["disabled"])
        if self.work_mode == "progress":
            self.confirm_execution_button.state(["!disabled"] if len(selected) == 1 else ["disabled"])
        if self.review_button is not None and self.work_mode == "check":
            self.review_button.state(["!disabled"] if len(selected) == 1 else ["disabled"])
        columns = self.tree["columns"]
        if self._selection_mode == "cells" and self._cell_anchor and self._cell_end:
            start = self.by_id.get(self._cell_anchor[0])
            end = self.by_id.get(self._cell_end[0])
            if start and end and self.tree.exists(str(start["id"])) and self.tree.exists(str(end["id"])):
                first = f"{start['code']} / {self._column_headings[columns[self._cell_anchor[1]]]}"
                last = f"{end['code']} / {self._column_headings[columns[self._cell_end[1]]]}"
                caption = first if first == last else f"{first} ～ {last}"
                if first == last:
                    field = WBS_TABLE_FIELDS[self._cell_anchor[1]]
                    if ((field in ROLLED_UP_FIELDS) and (not start["is_leaf"])):
                        caption += "（子作業から集計・閲覧のみ）"
                    elif not self._field_allowed(field):
                        caption += "（閲覧のみ）"
                self.active_cell_label.configure(text=caption)
                return
        if not selected:
            if not self.items:
                prompt = "「項目編集」で最初の作業を追加してください。" if self.work_mode != "structure" else "「作業を追加」から最初の作業を登録できます。"
            elif self._filters_active() and not self.tree.get_children():
                prompt = "条件に合う作業がありません。"
            else:
                prompt = {"structure": "行番号をドラッグすると作業を移動できます。",
                          "progress": "帯をドラッグ、または作業を右クリックして進捗率を変更できます。",
                          "check": "確認する作業を1件選んでください。",
                          "act": "「対応方針を確定」から対策候補を開けます。"}[self.work_mode]
            self.active_cell_label.configure(text=prompt)
            return
        item = self.by_id.get(int(selected[0]))
        label = f"{len(selected)}件を選択" if len(selected) > 1 else item["code"]
        self.active_cell_label.configure(text=label)

    def _sync_detail_panel(self, selected):
        form = self._workspace_forms[-1][0] if self._workspace_forms else None
        panel = self.column_filter_panel or form
        if not selected and self._has_management_cell_selection() and self._cell_anchor == self._cell_end:
            row = str(self._cell_anchor[0])
            if self.tree.exists(row):
                parent = self.tree.parent(row)
                while parent and self.tree.item(parent, "open"):
                    parent = self.tree.parent(parent)
                if not parent:
                    selected = (row,)
        item = self.by_id.get(int(selected[0])) if len(selected) == 1 else None
        index = None
        if self._selection_mode == "cells" and self._cell_anchor == self._cell_end and self._cell_anchor and item:
            row_id, selected_index = self._cell_anchor
            if row_id == item["id"] and selected_index in self._visible_column_indices():
                index = selected_index
        column = index if index is not None and index >= 2 else None
        management = self.management_editor
        if management and (management.item is not item or management.index != column or management.mode != self.work_mode):
            management.destroy()
            self.management_editor = management = None
        show_items = self.work_mode == "structure" or index in (0, 1)
        item = item if column is None and not panel and show_items else None
        editor = self.detail_editor
        if editor and (editor.source is not item or editor.mode != self.work_mode):
            if editor.mode == "structure":
                changes = editor.changes()
                # A form or filter only hides the editor. Moving to another cell can save it.
                same_row = len(selected) == 1 and str(selected[0]) == str(editor.source["id"])
                leaving = self.work_mode != "structure" or not same_row or (column is not None and not panel)
                if changes and leaving:
                    # Selecting another row saves the edits, like cells in the sheet; only invalid input stays as a draft.
                    error = editor.save_quietly()
                    if error is None:
                        changes = {}
                        self.after_idle(self._after_detail_autosave)
                    else:
                        changes = editor.changes()
                        self.app.toast(f"{editor.source['code']} の変更を保存できないため下書きに残しました：{error}", "error")
                if changes:
                    self.detail_drafts[editor.source["id"]] = changes
                else:
                    self.detail_drafts.pop(editor.source["id"], None)
            editor.destroy()
            self.detail_editor = None
        self._queue_detail_fit()
        self.detail_placeholder.configure(text=MODE_GUIDES.get(self.work_mode, MODE_GUIDES["structure"]))
        reveal = panel is not None and getattr(self, "_active_workspace_tool", None) is not panel
        self._active_workspace_tool = panel
        self.sheet_panes.set_workspace_needed(True, reveal=reveal)
        if not self.detail_panel.winfo_manager():
            self.detail_panel.grid(row=0, column=0, sticky="nsew")
            self._fit_detail_width()
        for workspace_form, _ in self._workspace_forms:
            if workspace_form is not panel:
                workspace_form.pack_forget()
        if panel:
            self.detail_placeholder.pack_forget()
            if self.detail_editor:
                self.detail_editor.pack_forget()
            if management:
                management.pack_forget()
            panel.pack(fill="both", expand=True)
            return
        if column is not None:
            self.detail_placeholder.pack_forget()
            if management is None:
                self.management_editor = management = ManagementCellPane(self, self.by_id[int(selected[0])], column)
            management.pack(fill="both", expand=True)
        elif item is None:
            self.detail_placeholder.pack(padx=8, pady=12)
        elif self.detail_editor is None:
            self.detail_placeholder.pack_forget()
            self.detail_editor = WorkItemDetailPane(self, item, self.detail_drafts.get(item["id"], {}))
            self.detail_editor.pack(fill="both", expand=True)
        elif not self.detail_editor.winfo_manager():
            self.detail_editor.pack(fill="both", expand=True)

    def _after_detail_autosave(self):
        if not self.winfo_exists():
            return
        self.refresh(fit_columns=False)
        self.app.refresh_header()
        self.app.toast("作業の詳細を自動保存しました。Ctrl+Zで元に戻せます。", "success")

    def _open_workspace_form(self, form, width):
        self._close_workspace_filter()
        form.return_focus = self.focus_get()
        self._workspace_forms.append((form, width))
        self._sync_detail_panel(self.tree.selection())

    def _close_workspace_form(self, form):
        was_active = self._workspace_forms and self._workspace_forms[-1][0] is form
        self._workspace_forms = [(widget, width) for widget, width in self._workspace_forms if widget is not form]
        if not self._closing_workspace:
            self._sync_detail_panel(self.tree.selection())
            self._fit_detail_width()
            if was_active:
                focus = form.return_focus
                if focus is not None and focus.winfo_exists() and focus.winfo_ismapped():
                    focus.focus_set()
                elif not self._workspace_forms:
                    self.tree.focus_set()

    def _show_error(self, title, message, *, parent=None):
        self._show_feedback(title, message, parent=parent)

    def _show_info(self, title, message, *, parent=None):
        self._show_feedback(title, message, parent=parent, kind="info")

    def _show_feedback(self, title, message, *, parent=None, kind="error"):
        if self._workspace_forms and not self.column_filter_panel:
            self._workspace_forms[-1][0].feedback(message, kind)
        else:
            self.app.toast(message, kind)

    def _workspace_tool(self, title, *, width, height, padding):
        dialog = Modal(self, title, width=width, height=height, workspace=self)
        parent = dialog.content
        padding = 5
        body = ttk.Frame(parent, padding=padding)
        body.pack(fill="both", expand=True)
        return dialog, body

    def _ask_value(self, title, prompt, *, initialvalue="", parent=None, integer=False):
        dialog = Modal(self, title, width=450, workspace=self)
        ttk.Label(dialog.content, text=prompt, justify="left", wraplength=theme.px(270)).pack(anchor="w")
        value = ttk.Entry(dialog.content, width=20)
        value.insert(0, str(initialvalue))
        value.pack(fill="x", pady=6)

        def submit(_event=None):
            try:
                dialog.result = int(value.get()) if integer else value.get()
            except ValueError:
                dialog.feedback("整数を入力してください。")
                return "break"
            dialog.destroy()
            return "break"

        ttk.Button(dialog.footer, text="適用", style="Primary.TButton", command=submit).pack(side="right")
        value.bind("<Return>", submit)
        value.bind("<Escape>", lambda _event: dialog.cancel())
        value.selection_range(0, "end")
        value.focus_set()
        return dialog.show()

    def _navigate_active(self, event, row_delta=0, column_delta=0, wrap=False):
        ids = self._visible_item_ids()
        if not ids:
            return "break"
        current_id = self._active_item_id
        if current_id not in ids:
            selected = self.tree.focus() or (self.tree.selection()[0] if self.tree.selection() else None)
            current_id = int(selected) if selected and str(selected).isdigit() else ids[0]
        extending = bool(event is not None and event.state & 0x0001 and not wrap)
        if extending and self._cell_anchor is None:
            self._cell_anchor = (current_id, self._active_column)
        row_index = ids.index(current_id)
        column_index = self._active_column
        visible_columns = self._visible_column_indices()
        if column_index not in visible_columns:
            column_index = visible_columns[0]
        if column_delta:
            position = visible_columns.index(column_index) + column_delta
            if wrap and position >= len(visible_columns):
                position = 0
                row_delta += 1
            elif wrap and position < 0:
                position = len(visible_columns) - 1
                row_delta -= 1
            column_index = visible_columns[max(0, min(len(visible_columns) - 1, position))]
        row_index = max(0, min(len(ids) - 1, row_index + row_delta))
        self._select_cells(ids[row_index], column_index, extending)
        self._reveal_cell(ids[row_index], column_index).focus_set()
        return "break"

    def _navigate_enter(self, _event=None):
        return self._navigate_active(None, 1, 0)

    def _focus_search(self, _event=None):
        self.search_entry.focus_set()
        self.search_entry.selection_range(0, "end")
        return "break"

    def _select_all_visible(self, _event=None):
        ids = self._visible_item_ids()
        self._selection_mode = "rows"
        self._cell_anchor = self._cell_end = None
        if ids:
            self.tree.selection_set([str(item_id) for item_id in ids])
            self.fixed_tree.selection_set([str(item_id) for item_id in ids])
        self._queue_cell_outline()
        return "break"

    def _auto_saved_shortcut(self, _event=None):
        self.app.toast("WBSの変更は自動保存されます。", "info")
        return "break"

    def _show_shortcut_help(self):
        WBSShortcutHelpDialog(self).show()

    def _begin_cell_edit(self, item_id, column):
        if self._inline_editor:
            self._inline_editor["widget"].destroy()
            self._inline_editor = None
        if not item_id or not str(item_id).isdigit() or not str(column).startswith("#"):
            return
        item = self.by_id.get(int(item_id))
        index = int(column[1:]) - 1
        if not item or not 0 <= index < len(WBS_TABLE_FIELDS):
            return
        field = WBS_TABLE_FIELDS[index]
        message = self._cell_lock_reason(item, field)
        if message:
            self.app.toast(message, "info")
            return
        if list(self.tree["columns"])[index] in self._hidden_column_widths:
            return
        self._select_cells(int(item_id), index)
        pane = self._reveal_cell(int(item_id), index)
        column_key = list(self.tree["columns"])[index]
        bbox = pane.bbox(str(item_id), self._display_cell(item_id, column_key))
        if not bbox:
            return
        value, mappings = self._cell_editor_options(item, index)
        x, y, width, height = bbox
        if mappings:
            editor = ttk.Combobox(pane, values=list(mappings), state="readonly")
            editor.set(value)
        else:
            editor = ttk.Entry(pane)
            editor.insert(0, value)
            editor.selection_range(0, "end")
        editor.configure(font=self._sheet_font(theme.FONT))
        editor.bind("<Control-MouseWheel>", self._zoom_wheel)
        editor.place(x=x, y=y, width=width, height=height)
        self._inline_editor = {"widget": editor, "item": item, "field": field, "index": index, "mappings": mappings}
        editor.focus_set()
        editor.bind("<Return>", self._commit_and_move_down)
        editor.bind("<Escape>", self._cancel_inline_edit)
        editor.bind("<Tab>", self._commit_and_advance)
        editor.bind("<Shift-Tab>", self._commit_and_advance)
        if mappings:
            editor.bind("<<ComboboxSelected>>", self._commit_inline_edit)

            def show_choices():
                if editor.winfo_exists() and editor.winfo_ismapped():
                    popdown = editor.tk.call("ttk::combobox::PopdownWindow", editor)

                    def cancel_after_unpost():
                        def cancel_if_dismissed():
                            state = self._inline_editor
                            if state and state["widget"] is editor and not editor.tk.getboolean(
                                editor.tk.call("winfo", "ismapped", popdown)
                            ):
                                self._cancel_inline_edit()

                        # Tk delivers a choice event before idle. A dismissed list has no choice event.
                        self.after_idle(cancel_if_dismissed)

                    editor.tk.call("bind", popdown, "<Unmap>", "+" + editor.register(cancel_after_unpost))
                    editor.tk.call("ttk::combobox::Post", editor)

            editor.after_idle(show_choices)
        else:
            editor.bind("<FocusOut>", self._commit_inline_edit)

    def _cell_lock_reason(self, item, field):
        if field in ("status", "delay"):
            return "日付に基づいて自動判定します。"
        if not item["is_leaf"] and field in ROLLED_UP_FIELDS:
            return "子タスクの値から集計します。"
        if not self._field_allowed(field):
            mode = "Do 進捗更新" if field in PROGRESS_FIELDS else "Plan 項目編集"
            return f"{mode} で編集できます。"
        return ""

    def _cell_editor_options(self, item, index, *, editable=True):
        field = WBS_TABLE_FIELDS[index]
        if field in ("owner", "secondary_owner") and editable:
            with db.connect() as conn:
                _, mappings = self._assignment_options(conn)
            member_id = item.get(f"{field}_member_id")
            value = next((label for label, key in mappings.items() if key == member_id), "未割当")
            return value, mappings
        if field in DATE_FIELDS and editable:
            return clock.human_date(item.get(field), default=""), {}
        value = self._table_row_values(item)[index]
        if editable and field == "predecessor_codes" and value == "-":
            value = ""
        if editable and field == "planned_duration" and value == "-":
            value = ""
        return str(value).strip(), {}

    def _cancel_inline_edit(self, _event=None):
        if self._inline_editor:
            self._inline_editor["widget"].destroy()
            self._inline_editor = None
            self._queue_cell_outline()
        return "break"

    def _commit_inline_edit(self, _event=None):
        state = self._inline_editor
        if not state:
            return "break"
        self._inline_commit_ok = False
        value = state["widget"].get().strip()
        state["widget"].destroy()
        self._inline_editor = None
        item, field = state["item"], state["field"]
        self._inline_commit_ok = self._save_cell_value(item, field, value, state["mappings"])
        if self._inline_commit_ok and self.tree.exists(str(item["id"])):
            self.tree.focus_set()
        return "break"

    def _save_cell_value(self, item, field, value, mappings):
        message = self._cell_lock_reason(item, field)
        if message:
            self.app.toast(message, "info")
            return False
        try:
            if field in DATE_FIELDS:
                parsed = clock.parse_date(value)
                value = parsed.isoformat() if parsed else value
                if (value or None) == (item.get(field) or None):
                    return True
                if field in ACTUAL_DATE_FIELDS:
                    return self._set_actual_date(item, field, value or None)
            if field == "progress_pct":
                progress = int(value.rstrip("%") or 0)
                if not 0 <= progress <= 100:
                    raise ValueError("進捗率は0～100%で入力してください")
                return self._mouse_progress(item["id"], progress)
            with db.connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                before = self._snapshot_work_item(conn, item["id"])
                if before is None:
                    raise ValueError("作業項目が見つかりません。")
                data = dict(before)
                if field in ("owner", "secondary_owner"):
                    if value not in mappings:
                        raise ValueError("担当者を選択してください。")
                    data[f"{field}_member_id"] = mappings[value]
                elif field == "predecessor_codes":
                    data[field] = [part.strip() for part in value.replace(";", ",").split(",") if part.strip()]
                elif field in ("planned_duration", "planned_start"):
                    data[field] = value or None
                    data["planned_end"] = None
                elif field == "planned_end":
                    data.update(planned_end=value or None, planned_duration=None)
                else:
                    data[field] = value
                if data == before:
                    return True
                self._save_mode_values(conn, data, before)
                after = self._snapshot_work_item(conn, item["id"])
        except (ValueError, sqlite3.Error) as exc:
            self._show_error("セル編集", str(exc), parent=self)
            return False
        self._record_history([{"item_id": item["id"], "before": before, "after": after}])
        self.refresh()
        self.app.refresh_header()
        return True

    def _commit_and_advance(self, event):
        state = self._inline_editor
        if not state:
            return "break"
        item_id, index = state["item"]["id"], state["index"]
        step = -1 if event.state & 0x0001 else 1
        visible = self._visible_column_indices()
        position = visible.index(index) + step
        next_index = visible[position % len(visible)]
        row_delta = -1 if position < 0 else 1 if position >= len(visible) else 0
        self._commit_inline_edit()
        if not getattr(self, "_inline_commit_ok", False):
            return "break"
        self.after_idle(lambda: self._set_active_cell(item_id, next_index, row_delta))
        return "break"

    def _commit_and_move_down(self, _event=None):
        state = self._inline_editor
        if not state:
            return "break"
        item_id, index = state["item"]["id"], state["index"]
        self._commit_inline_edit()
        if getattr(self, "_inline_commit_ok", False):
            self.after_idle(lambda: self._set_active_cell(item_id, index, 1))
        return "break"

    def _set_active_cell(self, item_id, column_index, row_delta=0):
        visible_ids = self._visible_item_ids()
        if not visible_ids:
            return
        row_index = visible_ids.index(item_id) if item_id in visible_ids else 0
        row_index = max(0, min(len(visible_ids) - 1, row_index + row_delta))
        self._select_cells(visible_ids[row_index], column_index)
        self._reveal_cell(visible_ids[row_index], column_index).focus_set()

    def _reveal_cell(self, item_id, index):
        pane = self.fixed_tree if index < 2 else self.tree
        self.tree.see(str(item_id))
        self.fixed_tree.see(str(item_id))
        if pane is self.tree:
            columns = list(self.tree["displaycolumns"])
            key = list(self.tree["columns"])[index]
            if key in columns:
                widths = [self.tree.column(c, "width") for c in columns]
                total = sum(widths)
                left = sum(widths[:columns.index(key)])
                right = left + self.tree.column(key, "width")
                offset = self.tree.xview()[0] * total
                viewport = self.tree.winfo_width()
                if total and (left < offset or right > offset + viewport):
                    self.tree.xview_moveto(max(0, left if left < offset else right - viewport) / total)
        self.tree.update_idletasks()
        return pane

    @staticmethod
    def _snapshot_work_item(conn, item_id):
        row = conn.execute("SELECT * FROM work_items WHERE id=?", (item_id,)).fetchone()
        if not row:
            return None
        data = dict(row)
        data["predecessor_codes"] = [record["code"] for record in conn.execute(
            "SELECT p.code FROM work_item_dependencies d JOIN work_items p ON p.id=d.predecessor_id "
            "WHERE d.successor_id=? ORDER BY p.code", (item_id,)
        ).fetchall()]
        return {
            key: data.get(key)
            for key in (
                "id", "code", "name", "parent_id", "kind", "owner_member_id", "secondary_owner_member_id",
                "status", "progress_pct", "planned_start", "planned_duration", "planned_end", "actual_start",
                "actual_end", "predecessor_codes", "notes", "completion_criteria", "remaining_hours",
            )
        }

    def _save_mode_values(self, conn, data, before):
        if self.work_mode in ("check", "act"):
            raise ValueError("このモードでは計画と実績は閲覧のみです。")
        if (before):
            data = dict(data)
            writable = {field for field in before if self._field_allowed(field)}
            if self.work_mode == "progress":
                writable.add("status")
            for field, value in before.items():
                if field not in writable:
                    data[field] = value
        elif self.work_mode == "progress":
            raise ValueError("進捗更新では既存の作業を選んでください")
        preserve_plan = self.work_mode == "progress"
        if self.work_mode == "structure" and before:
            preserve_plan = conn.execute(
                "SELECT 1 FROM work_items WHERE parent_id=? AND archived=0 LIMIT 1", (before["id"],)
            ).fetchone() is not None
        result = records.save_work_item(conn, self.app.project_id, data, self.app.pm_id,
                                        preserve_plan_dates=preserve_plan,
                                        preserve_progress=self.work_mode == "structure")
        if (before):
            after = self._snapshot_work_item(conn, result["item_id"])
            if any(after[field] != value for field, value in before.items() if field not in writable):
                raise ValueError("別のモードの値も変更されるため保存できません。作業の状態と日程を確認してください")
            if self.work_mode == "structure":
                if after != before:
                    wbs_review.invalidate_execution(conn, self.app.project_id, [result["item_id"]])
            else:
                wbs_review.record_execution(conn, self.app.project_id, result["item_id"])
        return result

    def _record_history(self, operations):
        if not operations:
            return
        if all(operation.get("before") == operation.get("after") for operation in operations):
            return
        command = copy.deepcopy(operations)
        command[0]["work_mode"] = self.work_mode
        self._undo_stack.append(command)
        if len(self._undo_stack) > 100:
            self._undo_stack.pop(0)
        self._redo_stack.clear()

    @staticmethod
    def _remap_history_id(commands, old_id, new_id):
        for command in commands:
            for operation in command:
                if operation.get("item_id") == old_id:
                    operation["item_id"] = new_id
                for state in (operation.get("before"), operation.get("after")):
                    if state and state.get("id") == old_id:
                        state["id"] = new_id
                    if state and "rows" in state:
                        for row in state["rows"]:
                            if row.get("id") == old_id:
                                row["id"] = new_id
                            if row.get("parent_id") == old_id:
                                row["parent_id"] = new_id
                        state["rows"].sort(key=lambda row: row["id"])

    def _apply_history(self, undo):
        source = self._undo_stack if undo else self._redo_stack
        target = self._redo_stack if undo else self._undo_stack
        if not source:
            self.app.toast("取り消しできる操作がありません。" if undo else "やり直せる操作がありません。", "info")
            return "break"
        command = copy.deepcopy(source[-1])
        if command[0]["work_mode"] != self.work_mode:
            mode = command[0].get("work_mode")
            name = MODE_NAMES.get(mode, "元のモード")
            verb = "取り消す" if undo else "やり直す"
            action = None
            if mode in MODE_NAMES:
                def switch():
                    self.mode_choice.set(mode)
                    self._switch_mode()
                action = (f"{name} に切り替える", switch)
            self.app.toast(f"この操作は {name} で行ったため、{name} に切り替えると{verb}ことができます。", "info",
                           action=action)
            return "break"
        id_remaps = []
        try:
            with db.connect() as conn:
                operations = reversed(command) if undo else command
                for operation in operations:
                    if operation.get("kind") == "hours":
                        expected = operation["after"] if undo else operation["before"]
                        restored = operation["before"] if undo else operation["after"]
                        row = conn.execute("SELECT estimated_hours FROM work_items WHERE project_id=? AND id=?",
                                           (self.app.project_id, operation["item_id"])).fetchone()
                        if not row or row["estimated_hours"] != expected["hours"]:
                            raise ValueError("工数が変更されたため、この操作は取り消せません")
                        wbs_planning.set_estimated_hours(conn, self.app.project_id, operation["item_id"], restored["hours"])
                        continue
                    if operation.get("kind") == "structure":
                        expected = operation["after"] if undo else operation["before"]
                        target_state = operation["before"] if undo else operation["after"]
                        records.restore_wbs_structure(conn, self.app.project_id, expected, target_state, self.app.pm_id)
                        continue
                    state = operation["before"] if undo else operation["after"]
                    if state is None:
                        item_id = operation["item_id"]
                        referenced = conn.execute(
                            "SELECT 1 FROM work_items WHERE parent_id=? "
                            "UNION ALL SELECT 1 FROM work_item_dependencies WHERE predecessor_id=? AND successor_id!=? LIMIT 1",
                            (item_id, item_id, item_id),
                        ).fetchone()
                        if referenced or records.work_item_record_label(conn, item_id):
                            raise ValueError("参照や記録がある作業の追加は取り消せません")
                        conn.execute("DELETE FROM work_items WHERE id=? AND project_id=?", (item_id, self.app.project_id))
                        db.log_audit(conn, self.app.project_id, "PM", "undo_create_work_item", "work_item", item_id, "WBS追加を取り消し")
                        continue
                    data = copy.deepcopy(state)
                    if undo:
                        data["id"] = operation["item_id"]
                    elif operation.get("before") is None:
                        old_id = operation["item_id"]
                        data.pop("id", None)
                        result = records.save_work_item(conn, self.app.project_id, data, self.app.pm_id)
                        new_id = result["item_id"]
                        operation["item_id"] = new_id
                        state["id"] = new_id
                        self._remap_history_id([command], old_id, new_id)
                        id_remaps.append((old_id, new_id))
                        continue
                    else:
                        data["id"] = operation["item_id"]
                    if operation.get("kind") == "plan_dates" and data["planned_end"] and data["planned_duration"] is not None:
                        calendar = work_calendar.get_calendar(conn, self.app.project_id)
                        start = clock.parse_date(data["planned_start"])
                        end = clock.parse_date(data["planned_end"])
                        if work_calendar.add_workdays(start, data["planned_duration"], calendar) != end:
                            # A manually chosen finish can fall on a nonworking day.
                            data["planned_duration"] = None
                    if command[0].get("work_mode"):
                        self._save_mode_values(conn, data, self._snapshot_work_item(conn, data["id"]))
                    else:
                        records.save_work_item(conn, self.app.project_id, data, self.app.pm_id)
        except Exception as exc:
            self._show_error("WBSの取り消し／やり直し", str(exc), parent=self)
            return "break"
        for old_id, new_id in id_remaps:
            self._remap_history_id(self._undo_stack, old_id, new_id)
            self._remap_history_id(self._redo_stack, old_id, new_id)
        source.pop()
        target.append(command)
        self.refresh()
        if command and not self._has_management_cell_selection():
            self._active_item_id = command[-1].get("item_id")
            if self._active_item_id and self.tree.exists(str(self._active_item_id)):
                self.tree.selection_set(str(self._active_item_id))
                self.tree.focus(str(self._active_item_id))
                self.tree.see(str(self._active_item_id))
            self._update_active_cell_hint()
        self.app.refresh_header()
        self.app.toast("操作を取り消しました。" if undo else "操作をやり直しました。", "success")
        return "break"

    def _undo(self, _event=None):
        return self._apply_history(True)

    def _redo(self, _event=None):
        return self._apply_history(False)

    def _visible_item_ids(self):
        result = []

        def visit(parent=""):
            for item_id in self.tree.get_children(parent):
                if not item_id.isdigit():
                    continue
                result.append(int(item_id))
                if self.tree.item(item_id, "open"):
                    visit(item_id)

        visit()
        return result

    def _copy_rows(self, _event=None):
        visible_columns = self._visible_column_indices()
        rectangle = self._cell_rectangle()
        if rectangle:
            ids, selected_columns = rectangle
            buffer = io.StringIO(newline="")
            writer = csv.writer(buffer, delimiter="\t", lineterminator="\n")
            for item_id in ids:
                writer.writerow([_column_filter_value(self.by_id[item_id], self.tree["columns"][index])
                                 for index in selected_columns])
            self.clipboard_clear()
            self.clipboard_append(buffer.getvalue())
            self.update_idletasks()
            self.app.toast("セル範囲をコピーしました。", "success")
            return "break"
        if self._has_management_cell_selection():
            self.app.toast("コピーするセルを選び直してください。", "info")
            return "break"
        selected = set(self.tree.selection())
        if not selected and self.tree.focus():
            selected.add(self.tree.focus())
        rows = []
        for item_id in self._visible_item_ids():
            if str(item_id) in selected:
                values = [_column_filter_value(self.by_id[item_id], column) for column in self.tree["columns"]]
                rows.append([values[index] for index in visible_columns])
        if not rows:
            self.app.toast("コピーするWBS行を選択してください。", "info")
            return "break"
        self.clipboard_clear()
        buffer = io.StringIO(newline="")
        writer = csv.writer(buffer, delimiter="\t", lineterminator="\n")
        writer.writerows(rows)
        self.clipboard_append(buffer.getvalue())
        self.update_idletasks()
        self.app.toast(f"{len(rows)}行をコピーしました。", "success")
        return "break"

    def _duplicate_branch(self):
        return self._duplicate_selected(include_children=True)

    def _duplicate_selected(self, _event=None, *, include_children=False):
        if self.work_mode != "structure":
            return "break"
        item = self._selected()
        if not item:
            self.app.toast("複製するWBS行を選択してください。", "info")
            return "break"
        # In WBSHub a parent row stands for its whole branch, so copying only the row would leave an empty task.
        include_children = include_children or bool((not item["is_leaf"]))
        project_id = self.app.project_id
        try:
            with db.connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                before = records.capture_wbs_structure(conn, project_id, include_dependencies=True)
                if include_children:
                    item_id = records.duplicate_work_item_branch(conn, project_id, item["id"], self.app.pm_id,
                                                                 place_after_source=True)
                else:
                    item_id = records.duplicate_work_item(conn, project_id, item["id"], self.app.pm_id)["item_id"]
                    records.place_work_items_after(conn, project_id, [item_id], item["id"])
                after = records.capture_wbs_structure(conn, project_id, include_dependencies=True)
                operation = {"kind": "structure", "item_id": item_id, "before": before, "after": after}
        except Exception as exc:
            self._show_error("WBS複製", str(exc), parent=self)
            return "break"
        self._record_history([operation])
        self.refresh()
        if self.tree.exists(str(item_id)):
            self.tree.selection_set(str(item_id))
            self.tree.focus(str(item_id))
            self.tree.see(str(item_id))
        self.app.refresh_header()
        return "break"

    def _group_selected_rows(self):
        if self.work_mode != "structure":
            return
        visible = set(self._visible_item_ids())
        selected = [int(row) for row in self.tree.selection() if row.isdigit() and int(row) in visible]
        if len(selected) < 2:
            self.app.toast("操作列からグループ化する行を選択してください。")
            return
        if self._sort_column:
            self.app.toast("並べ替えを解除するとグループ化できます。")
            return
        name = self._ask_value("選択行をグループ化", "新しいタスク分類の名前")
        if not name or not name.strip():
            return
        project_id = self.app.project_id
        try:
            with db.connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                before = records.capture_wbs_structure(conn, project_id)
                wbs_review.invalidate_execution(conn, project_id, selected)
                group_id = records.group_work_items(conn, project_id, selected, name.strip(), self.app.pm_id,
                                                    visible_ids=visible)
                after = records.capture_wbs_structure(conn, project_id)
        except (ValueError, sqlite3.Error) as exc:
            self._show_error("選択行をグループ化", str(exc), parent=self)
            return
        self._record_history([{"kind": "structure", "item_id": group_id, "before": before, "after": after}])
        self.refresh()
        if self.tree.exists(str(group_id)):
            self._operation_anchor = group_id
            self._select_operation_rows([group_id], group_id)
            self.tree.see(str(group_id))
        self.app.refresh_header()

    def _autofill_selection(self):
        ids = self._visible_item_ids()
        if not self._cell_anchor or not self._cell_end or self._cell_anchor[1] != self._cell_end[1]:
            self._show_info("オートフィル", "同じ列で開始セルと終了セルをShiftクリックしてください。", parent=self)
            return
        if self._cell_anchor[0] not in ids or self._cell_end[0] not in ids:
            return
        first, last = sorted((ids.index(self._cell_anchor[0]), ids.index(self._cell_end[0])))
        if first == last:
            self._show_info("オートフィル", "2行以上のセルを選択してください。", parent=self)
            return
        column = self._cell_anchor[1]
        if column == 0:
            self._show_info("オートフィル", "WBSコードは項目の追加・階層移動時に採番されます。", parent=self)
            return
        value = str(self.tree.item(str(ids[first]), "values")[column]).strip()
        if column == 1:
            value = self.by_id[ids[first]]["name"]
        second = str(self.tree.item(str(ids[first + 1]), "values")[column]).strip()
        with db.connect() as conn:
            calendar = work_calendar.get_calendar(conn, self.app.project_id)
        try:
            values = _autofill_values(value, column, last - first + 1, second, calendar)
            if column == 4 and any(not v.lstrip("-").isdigit() or not 0 <= int(v) <= 100 for v in values):
                raise ValueError("進捗のオートフィル結果は0～100%の範囲にしてください")
        except ValueError as exc:
            self._show_error("オートフィル", str(exc), parent=self)
            return
        old_id, old_column = self._active_item_id, self._active_column
        old_anchor, old_end = self._cell_anchor, self._cell_end
        self._active_item_id, self._active_column = ids[first], column
        try:
            self._paste_rows(_text="\n".join(values))
        finally:
            self._active_item_id, self._active_column = old_id, old_column
            self._cell_anchor, self._cell_end = old_anchor, old_end
            self._update_active_cell_hint()
            self._queue_cell_outline()

    def _assignment_options(self, conn):
        return wbs_assignees.member_options(conn, self.app.project_id)

    def _paste_lookups(self, conn):
        _member_labels, member_map = self._assignment_options(conn)
        member_by_name = {}
        for member in conn.execute("SELECT id,name FROM members WHERE project_id=? AND active=1", (self.app.project_id,)):
            member_by_name.setdefault(member["name"], []).append(member["id"])
        return member_map, member_by_name

    @staticmethod
    def _apply_pasted_values(data, updates, lookups, *, cell_paste=False):
        member_map, member_by_name = lookups
        for field, value in updates.items():
            if field in ("code", "name", "notes", "planned_start", "planned_end", "actual_start", "actual_end"):
                if cell_paste and field in ("code", "name") and not value:
                    raise ValueError("WBSコードと作業項目名は空欄にできません")
                if field in ("planned_start", "planned_end", "actual_start", "actual_end") and value == "-":
                    value = ""
                data[field] = value or (data.get(field) if field in ("code", "name") else None)
            elif field in ("owner", "secondary_owner"):
                member_id = member_map.get(value)
                if member_id is None and value and value not in member_map and value != "-":
                    matches = member_by_name.get(value, [])
                    if len(matches) > 1:
                        raise ValueError(f"担当者 {value} が複数いるため、会社名付きで指定してください")
                    member_id = matches[0] if matches else None
                    if member_id is None:
                        raise ValueError(f"担当者 {value} が見つかりません")
                data["owner_member_id" if field == "owner" else "secondary_owner_member_id"] = member_id
            elif field == "status":
                mapped = common.WORK_STATUS.get(value, value)
                if mapped not in ("not_started", "in_progress", "blocked", "done"):
                    raise ValueError(f"状態 {value} が正しくありません")
                data["status"] = mapped
            elif field == "progress_pct":
                data[field] = int(value.rstrip("%") or 0)
                if not 0 <= data[field] <= 100:
                    raise ValueError("進捗率は0～100%で入力してください")
            elif field == "predecessor_codes":
                data[field] = [part.strip() for part in value.replace(";", ",").split(",") if part.strip()]
            elif field == "planned_duration":
                data[field] = None if value in ("", "-") else value
            elif field == "kind":
                mapped = {"タスク": "task", "マイルストーン": "milestone", "成果物": "deliverable"}.get(value, value)
                if mapped not in ("task", "milestone", "deliverable"):
                    raise ValueError(f"種別 {value} が正しくありません")
                data[field] = mapped
        if "planned_start" in updates or "planned_duration" in updates:
            if "planned_end" not in updates:
                data["planned_end"] = None
        elif "planned_end" in updates and "planned_duration" not in updates:
            data["planned_duration"] = None

    def _paste_new_rows(self, rows, *, add_names=False):
        """Add pasted rows as new tasks directly below the selected row, at the same level."""
        rows = [row for row in rows if any(value.strip() for value in row)]
        if not rows:
            return "break"
        selection = self.tree.selection()
        if self.items and len(selection) != 1:
            self.app.toast("追加先と同じ階層の行を1つ選んでください。", "info")
            return "break"
        title = "作業名をまとめて追加"
        if all(len(row) == 1 for row in rows):
            entries = [{"name": row[0].strip()} for row in rows]
        elif add_names:
            self._show_error(title, "作業名を1列に並べてコピーしてください。", parent=self)
            return "break"
        else:
            # Rows copied from this sheet: map the values back to the visible columns they came from.
            title = "行を貼り付け"
            fields = [WBS_TABLE_FIELDS[index] for index in self._visible_column_indices()]
            if any(len(row) > len(fields) for row in rows):
                self._show_error(title, "貼り付ける列が表示中の列より多いため、追加できません。", parent=self)
                return "break"
            entries = [{field: value.strip() for field, value in zip(fields, row)
                        if field != "code" and field not in PROGRESS_FIELDS and self._field_allowed(field)}
                       for row in rows]
        if any(not entry.get("name") for entry in entries):
            self._show_error(title, "作業名が空欄の行は追加できません。", parent=self)
            return "break"
        selected = self.by_id.get(int(selection[0])) if selection else None
        return self._insert_wbs_rows(selected["parent_id"] if selected else None,
                                     entries, title, after_id=selected["id"] if selected else None)

    def _paste_rows(self, _event=None, _text=None, *, add_names=False):
        if self.work_mode in ("check", "act"):
            return "break"
        try:
            text = self.clipboard_get() if _text is None else _text
        except tk.TclError:
            self.app.toast("クリップボードに表データがありません。", "info")
            return "break"
        rows = [row for row in csv.reader(io.StringIO(text), delimiter="\t") if row]
        if not rows:
            return "break"
        aliases = {
            "WBS": "code", "WBSコード": "code", "項番": "code", "作業項目": "name", "タスク": "name",
            "項目／タスク": "name", "項目/タスク": "name",
            "種別": "kind", "状態": "status", "遅延": "delay", "進捗": "progress_pct", "進捗率": "progress_pct",
            "前提タスク": "predecessor_codes", "主担当": "owner", "担当者 (正)": "owner", "担当者（正）": "owner",
            "副担当": "secondary_owner", "担当者 (副)": "secondary_owner", "担当者（副）": "secondary_owner",
            "計画開始": "planned_start", "計画開始日": "planned_start", "日数": "planned_duration", "計画日数": "planned_duration",
            "計画完了": "planned_end", "計画完了日": "planned_end", "実績開始": "actual_start", "実績開始日": "actual_start",
            "実績完了": "actual_end", "実績完了日": "actual_end", "備考": "notes",
        }
        labels = set(aliases) | set(self._column_headings.values())
        heading_cells = [value.strip() for value in rows[0] if value.strip()]
        if ((len(heading_cells) >= 2) and (all(value in labels for value in heading_cells))):
            # A heading row copied from Excel or a WBS is not data; paste the rows below it by position.
            rows = rows[1:]
            if not rows:
                return "break"
        if self.work_mode == "structure" and (add_names or self._selection_mode == "rows" or not self.items):
            return self._paste_new_rows(rows, add_names=add_names)
        rectangle = self._cell_rectangle()
        try:
            if rectangle is None:
                raise ValueError("更新するセルを選んで値を貼り付けてください")
            visible_columns = self._visible_column_indices()
            first_position = visible_columns.index(rectangle[1][0])
            column_indices = visible_columns[first_position:]
            fields = [WBS_TABLE_FIELDS[index] for index in column_indices]
            if any(not self._field_allowed(field) for field in fields[:max(map(len, rows))]):
                raise ValueError("別のモードの列が含まれています。編集できる列だけを選んでください")
            visible_ids = self._visible_item_ids()
            start_index = visible_ids.index(rectangle[0][0])
            if start_index + len(rows) > len(visible_ids) or any(len(row) > len(fields) for row in rows):
                raise ValueError("貼り付け先の行または列が足りません")
            with db.connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                lookups = self._paste_lookups(conn)
                saved_ids = []
                history_operations = []
                for offset, cells in enumerate(rows):
                    item = self.by_id[visible_ids[start_index + offset]]
                    updates = dict(zip(fields, (cell.strip() for cell in cells)))
                    if not item["is_leaf"]:
                        if "progress_pct" in updates:
                            raise ValueError("親項目の進捗は子タスクから集計されるため貼り付けできません")
                        if ROLLED_UP_DATE_FIELDS.intersection(updates):
                            raise ValueError("親項目の日付は子タスクから集計されるため貼り付けできません")
                    before = self._snapshot_work_item(conn, item["id"])
                    if before is None:
                        raise ValueError("作業が変更されました。最新の行で貼り付けてください。")
                    data = dict(before)
                    self._apply_pasted_values(data, updates, lookups, cell_paste=True)
                    if self.work_mode == "progress" and (ACTUAL_DATE_FIELDS | {"progress_pct"}).intersection(updates):
                        data.update(wbs_review.task_actuals(data, before, updates))
                    result = self._save_mode_values(conn, data, before)
                    saved_ids.append(result["item_id"])
                    after = self._snapshot_work_item(conn, result["item_id"])
                    history_operations.append({"item_id": result["item_id"], "before": before, "after": after})
        except Exception as exc:
            self._show_error("WBS貼り付け", str(exc), parent=self)
            return "break"
        self._record_history(history_operations)
        self.refresh()
        self._select_cells(rectangle[0][0], column_indices[0])
        self._select_cells(saved_ids[-1], column_indices[max(map(len, rows)) - 1], extend=True)
        self.tree.see(str(saved_ids[-1]))
        self.app.refresh_header()
        self.app.toast(f"{len(saved_ids)}行を貼り付けました。", "success")
        return "break"

    def _edit_selected(self):
        item = self._selected()
        if not item:
            self._show_info("WBS更新", "更新する作業項目を選択してください。", parent=self)
            return
        self._update_progress(item)

    def _snapshot_gantt_task(self, conn, key):
        active_leaf = conn.execute(
            "SELECT 1 FROM work_items WHERE id=? AND project_id=? AND archived=0 "
            "AND NOT EXISTS (SELECT 1 FROM work_items WHERE parent_id=? AND archived=0)",
            (key, self.app.project_id, key),
        ).fetchone()
        if not active_leaf:
            raise ValueError("作業が変更されました。最新の行で日付を更新してください。")
        return self._snapshot_work_item(conn, key)

    def _pick_task_date(self, item, field, initial=None):
        if not self._field_allowed(field) or not item["is_leaf"]:
            return
        name = {"planned_start": "計画開始日", "planned_end": "計画完了日",
                "actual_start": "実績開始日", "actual_end": "実績完了日"}[field]
        expected = clock.parse_date(item["planned_start"]), clock.parse_date(item["planned_end"])

        def apply(day):
            if field in ACTUAL_DATE_FIELDS:
                self._set_actual_date(item, field, day.isoformat())
            else:
                start, end = expected
                if field == "planned_start":
                    start = day
                else:
                    end = day
                if (start, end) != expected:
                    self._set_gantt_plan_dates(item["id"], expected, start, end)

        WorkspaceDatePicker(self, f"{name}を選択", initial or clock.parse_date(item[field]), apply)

    def _set_gantt_plan_dates(self, key, expected, start, end):
        if self.work_mode != "structure":
            return
        try:
            with db.connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                before = self._snapshot_gantt_task(conn, key)
                current = clock.parse_date(before["planned_start"]), clock.parse_date(before["planned_end"])
                if current != expected:
                    raise ValueError("日程が変更されました。最新の行で操作してください。")
                data = dict(before, planned_start=start, planned_end=end, planned_duration=None)
                self._save_mode_values(conn, data, before)
                after = self._snapshot_work_item(conn, key)
        except (ValueError, sqlite3.Error) as exc:
            self._show_error("計画日程", str(exc), parent=self)
            self.refresh()
            return
        self._record_history([dict(kind="plan_dates", item_id=key, before=before, after=after)])
        self.refresh()
        self.app.refresh_header()

    def _set_actual_date(self, item, field, value):
        if self.work_mode != "progress":
            return False
        if value == item[field]:
            return True
        key = item["id"]
        try:
            with db.connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                before = self._snapshot_gantt_task(conn, key)
                if any(before[name] != item[name] for name in ("status", "progress_pct", "actual_start", "actual_end")):
                    raise ValueError("作業が変更されました。最新の行で実績日を更新してください。")
                data = dict(before)
                data[field] = value
                data.update(wbs_review.task_actuals(data, before, {field}))
                self._save_mode_values(conn, data, before)
                after = self._snapshot_work_item(conn, key)
        except (ValueError, sqlite3.Error) as exc:
            self._show_error("実績日の更新", str(exc), parent=self)
            self.refresh()
            return False
        self._record_history([dict(item_id=key, before=before, after=after)])
        if field == "actual_end" and value is not None:
            self.timeline.keep_completed_row(key)
        self.refresh()
        self.app.refresh_header()
        label = "実績開始日" if field == "actual_start" else "実績完了日"
        message = f"{label}を {clock.human_date(after[field])} に設定しました。" if value is not None else f"{label}を解除しました。"
        self.app.toast(message, "success")
        return True

    def _mouse_progress(self, key, value):
        item = self.by_id.get(key)
        if self.work_mode != "progress" or not item or not item["is_leaf"]:
            return False
        try:
            with db.connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                before = self._snapshot_gantt_task(conn, key)
                if any(before[field] != item[field] for field in ("status", "progress_pct", "actual_start", "actual_end")):
                    raise ValueError("作業が変更されました。最新の行で進捗を更新してください。")
                actuals = wbs_review.task_actuals(dict(before, progress_pct=value), before, {"progress_pct"})
                if all(before[field] == new for field, new in actuals.items()):
                    return True
                records.update_work_item(conn, key, self.app.pm_id, actuals["progress_pct"], actuals["status"],
                                         actual_dates=(actuals["actual_start"], actuals["actual_end"]), notify_mode="none")
                wbs_review.record_execution(conn, self.app.project_id, key)
                after = self._snapshot_work_item(conn, key)
        except (ValueError, sqlite3.Error) as exc:
            self._show_error("進捗更新", str(exc), parent=self)
            self.refresh()
            return False
        self._record_history([dict(item_id=key, before=before, after=after)])
        if after["actual_end"] and not before["actual_end"]:
            self.timeline.keep_completed_row(key)
        self.refresh()
        self.app.refresh_header()
        self.app.toast(f"{item['name']} の進捗を {value}% に更新しました。", "success")
        return True

    def _update_progress(self, item):
        if (self.work_mode != "progress" or not item["is_leaf"]):
            return
        with db.connect() as conn:
            before = self._snapshot_work_item(conn, item["id"])
        dialog = UpdateWorkItemDialog(self, item)
        if dialog.show():
            with db.connect() as conn:
                after = self._snapshot_work_item(conn, item["id"])
            self._record_history([{"item_id": item["id"], "before": before, "after": after}])
            if ((after["actual_end"]) and (not before["actual_end"])):
                self.timeline.keep_completed_row(item["id"])
            self.refresh()
            self.app.refresh_header()

    def _import_xlsx(self):
        path = filedialog.askopenfilename(parent=self, title="Excelから取り込む", filetypes=[("Excel", "*.xlsx")])
        if not path:
            return
        try:
            sheet = xlsx.read_first_sheet(path)
            with db.connect() as conn:
                tasks, errors = excel_import.preview(conn, self.app.project_id, sheet)
        except (OSError, ValueError, sqlite3.Error) as exc:
            self.app.toast(f"Excelを開けませんでした。{exc}", "error")
            return
        dialog = Modal(self, "Excelの取込を確認", width=900, workspace=self)
        dialog.subtitle_label.configure(text=f"作業 {len(tasks)} 件　エラー {len(errors)} 件")
        table, tree = make_table(dialog.content, [
            {"key": "row", "label": "行", "width": 56},
            {"key": "text", "label": "作業・エラー", "width": 530, "stretch": True},
        ], height=min(12, max(3, len(tasks) + len(errors))))
        table.pack(fill="both", expand=True)
        for row, error in errors:
            tree.insert("", "end", values=(row or "—", error), tags=("blocked",))
        for task in tasks:
            tree.insert("", "end", values=(task["row"], f"{task['code']}　{task['name']}"))

        def apply():
            try:
                with db.connect() as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    current, problems = excel_import.preview(conn, self.app.project_id, sheet)
                    if problems:
                        raise ValueError("担当者や前提作業が変更されました。もう一度取り込んでください。")
                    before = records.capture_wbs_structure(conn, self.app.project_id, include_dependencies=True)
                    created = excel_import.append(conn, self.app.project_id, current, self.app.pm_id)
                    after = records.capture_wbs_structure(conn, self.app.project_id, include_dependencies=True)
            except (ValueError, sqlite3.Error) as exc:
                dialog.feedback(str(exc))
                return
            self._record_history([{"kind": "structure", "item_id": created[0], "before": before, "after": after}])
            dialog.destroy()
            self.app._refresh()
            self.app.toast(f"{len(created)} 件の作業を取り込みました。", "success")

        ttk.Button(dialog.footer, text="追加する", style="Primary.TButton", command=apply,
                   state="disabled" if errors else "normal").pack(side="right")

    def _print_html(self):
        path = filedialog.asksaveasfilename(
            parent=self, title="印刷用に出力", defaultextension=".html", filetypes=[("印刷用 HTML", "*.html")],
            initialfile=f"WBS_{self.app.project['code']}.html",
        )
        if not path:
            return
        try:
            items = [self.by_id[key] for key in self._visible_item_ids()]
            html = print_html.build_print_html(self.app.project["name"], items, self.timeline.ranges, self.timeline.calendar)
            destination = Path(path).resolve()
            destination.write_text(html, encoding="utf8")
        except (OSError, ValueError) as exc:
            self.app.toast(f"印刷用ファイルを保存できませんでした。{exc}", "error")
            return
        try:
            opened = webbrowser.open(destination.as_uri())
        except (OSError, webbrowser.Error):
            opened = False
        message = ("ブラウザの印刷から紙やPDFに出力できます。" if opened
                   else f"保存しました。ブラウザで開いて印刷してください。{destination}")
        self.app.toast(message, "success")

    def _export_xlsx(self):
        as_of = self.progress_reference_date
        with db.connect() as conn:
            headers, rows = repository.get_work_item_export_rows(
                conn, self.app.project_id, rollup_plan=True, rollup_actual=True, wbs_as_of=as_of)
            items = repository.get_work_items(
                conn, self.app.project_id, rollup_plan=True, rollup_actual=True, wbs_as_of=as_of)
            calendar_state = work_calendar.get_calendar(conn, self.app.project_id)
        gantt = self._gantt_export_sheet(items, calendar_state)
        widths = [8, 14, 38, 14, 24, 18, 18, 12, 12, 10, 14, 12, 12, 12, 14, 12, 14, 18, 14, 34]
        data = xlsx.build_xlsx_sheets(
            [
                {
                    "name": "WBS",
                    "headers": headers,
                    "rows": rows,
                    "widths": widths,
                    "auto_filter": True,
                },
                gantt,
            ]
        )
        self._save_export(f"WBS_{self.app.project['code']}.xlsx", data)

    def _gantt_export_sheet(self, items, calendar_state):
        start = calendar_state["display_start"]
        end = calendar_state["display_end"]
        if end < start:
            raise ValueError("ガント表示期間が正しくありません")
        days = [start + timedelta(days=index) for index in range((end - start).days + 1)]
        fixed_headers = [
            "項番", "タスク分類", "タスク", "種別", "前提タスク", "主担当", "副担当", "状態", "遅延",
            "進捗率", "計画開始", "計画日数", "計画完了", "実績開始", "実績日数", "実績完了", "備考",
        ]
        widths = [14, 28, 36, 16, 24, 18, 18, 12, 14, 10, 12, 10, 12, 12, 10, 12, 30]
        headers = fixed_headers + [day.strftime("%m/%d") for day in days]
        widths += [4.5] * len(days)
        today = clock.today()
        header_styles = [1] * len(fixed_headers)
        header_styles += [6 if day == today else (5 if day.weekday() in calendar_state["weekend_days"] else 1) for day in days]
        ranges = _gantt_ranges(items, rollup_actual=True)
        by_id = {item["id"]: item for item in items}
        rows = []
        cell_styles = []
        for item in items:
            plan_start, plan_end, actual_start, actual_end = ranges[item["id"]]
            if item.get("kind") == "milestone":
                plan_end = plan_end or plan_start
            parent = by_id.get(item.get("parent_id")) if item["is_leaf"] else None
            values = [
                item["code"],
                parent["name"] if parent else item["name"],
                item["name"] if parent else "",
                item["kind_label"],
                item.get("predecessor_text") or "",
                item.get("owner_name") or "",
                item.get("secondary_owner_name") or "",
                item["status_label"],
                item["delay_label"],
                item["rollup_pct"],
                common.date_text(plan_start),
                item.get("planned_duration"),
                common.date_text(plan_end),
                common.date_text(item["actual_start"]),
                item.get("actual_duration"),
                common.date_text(item["actual_end"]),
                item.get("notes") or "",
            ]
            styles = [0] * len(fixed_headers)
            for day in days:
                in_plan = bool(plan_start and plan_end and plan_start <= day <= plan_end)
                in_actual = bool(actual_start and actual_end and actual_start <= day <= actual_end)
                if item.get("kind") == "milestone" and (day == plan_end or day == actual_end):
                    values.append("◆")
                    styles.append(4)
                elif actual_end and not actual_start and day == actual_end:
                    values.append("実了")
                    styles.append(3)
                elif in_plan and in_actual:
                    values.append("計/実")
                    styles.append(7)
                elif in_actual:
                    values.append("実")
                    styles.append(3)
                elif in_plan:
                    values.append("計")
                    styles.append(2)
                elif day.weekday() in calendar_state["weekend_days"] or day.isoformat() in calendar_state["holidays"]:
                    values.append(None)
                    styles.append(5)
                else:
                    values.append(None)
                    styles.append(0)
            rows.append(values)
            cell_styles.append(styles)
        return {
            "name": "ガントチャート",
            "headers": headers,
            "rows": rows,
            "widths": widths,
            "header_styles": header_styles,
            "cell_styles": cell_styles,
            "freeze_rows": 1,
            "freeze_columns": len(fixed_headers),
            "auto_filter": False,
        }

    def _export_csv(self):
        with db.connect() as conn:
            headers, rows = repository.get_work_item_export_rows(
                conn, self.app.project_id, rollup_plan=True, rollup_actual=True,
                wbs_as_of=self.progress_reference_date)
        self._save_export(f"WBS_{self.app.project['code']}.csv", csvfile.build_csv(headers, rows))

    def _save_export(self, filename, data):
        path = common.save_bytes(self, filename, data, show_confirmation=False)
        if (path):
            self.app.toast(f"{filename} を保存しました。", "success")

class WBSShortcutHelpDialog(Modal):
    def __init__(self, view):
        super().__init__(view, "WBSのショートカット", width=1080, height=680, workspace=view)
        self.subtitle_label.configure(text="WBSHubの変更は自動保存されます。")
        table_frame, tree = make_table(
            self.content,
            [
                {"key": "excel_key", "label": "Excelのキー", "width": 180},
                {"key": "excel_action", "label": "Excelでの操作", "width": 250, "stretch": True},
                {"key": "wbs_action", "label": "WBSHubでの操作", "width": 430, "stretch": True},
                {"key": "support", "label": "対応", "width": 110, "anchor": "center"},
            ],
            height=18,
        )
        table_frame.pack(fill="both", expand=True)
        for index, row in enumerate(WBS_SHORTCUTS):
            tree.insert("", "end", iid=str(index), values=row)
        tree.insert("", 0, values=("Ctrl+I", "作業を追加", "ワークスペースに作業名を1行に1つ入力", "対応"))
        ttk.Button(self.footer, text="閉じる", style="Primary.TButton", command=self.cancel).pack(side="right")


class MemberCapacityDialog(Modal):
    def __init__(self, app, *, workspace):
        super().__init__(app.root, "担当者の稼働可能時間", width=560, height=310, workspace=workspace)
        self.app = app
        with db.connect() as conn:
            self.members = {
                row["name"]: dict(row) for row in conn.execute(
                    "SELECT id,name,daily_capacity_hours FROM members "
                    "WHERE project_id=? AND active=1 ORDER BY name,id", (app.project_id,)
                )
            }
        form = make_form(self.content)
        form.pack(fill="x")
        self.member = ttk.Combobox(form, state="readonly", values=list(self.members))
        form_row(form, 0, "担当者", self.member)
        self.hours = ttk.Entry(form)
        form_row(form, 1, "1稼働日の時間", self.hours, "空欄はプロジェクト共通の設定を使用します。")
        self.member.bind("<<ComboboxSelected>>", self._load_hours)
        if self.members:
            self.member.current(0)
            self._load_hours()
        ttk.Button(self.footer, text="閉じる", command=self.cancel).pack(side="right")
        ttk.Button(self.footer, text="保存", style="Primary.TButton", command=self._save,
                   state="normal" if self.members else "disabled").pack(side="right", padx=(0, 8))

    def _load_hours(self, _event=None):
        value = self.members[self.member.get()]["daily_capacity_hours"]
        self.hours.delete(0, "end")
        if value is not None:
            self.hours.insert(0, f"{value:g}")

    def _save(self):
        try:
            with db.connect() as conn:
                wbs_planning.set_member_capacity(
                    conn, self.app.project_id, self.members[self.member.get()]["id"], self.hours.get(),
                    actor=self.app.pm["name"] if self.app.pm else "PM",
                )
        except ValueError as exc:
            self.notify("稼働可能時間", str(exc))
            return
        self.result = True
        self.destroy()


class WorkColumnLayout(Modal):
    def __init__(self, view, column):
        super().__init__(view, "表示する列と順番", width=290, workspace=view)
        self.view = view
        self.visible = set(view._management_columns()) - view._hidden_column_widths.keys()
        self.drag = None
        self.show_names = tk.BooleanVar(master=self, value="name" not in view._hidden_column_widths)
        ttk.Checkbutton(self.content, text="タスク分類・タスクを表示", variable=self.show_names).pack(anchor="w")
        ttk.Label(self.content, text="表示欄をクリック。列名をドラッグして並べ替え。", wraplength=theme.px(245)).pack(
            anchor="w", pady=(6, 4))
        frame = ttk.Frame(self.content)
        frame.pack(fill="x")
        frame.columnconfigure(0, weight=1)
        self.columns = ttk.Treeview(frame, columns=("name",), show="tree headings", selectmode="browse", height=8)
        self.columns.heading("#0", text="表示")
        self.columns.column("#0", width=theme.px(45), minwidth=theme.px(45), stretch=False, anchor="center")
        self.columns.heading("name", text="管理の列")
        self.columns.column("name", width=theme.px(145))
        self.columns.grid(row=0, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(frame, orient="vertical", command=self.columns.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.columns.configure(yscrollcommand=scrollbar.set)
        for key in view._management_columns():
            self.columns.insert("", "end", iid=key, text="✓" if key in self.visible else "□",
                                values=(view._column_headings[key],))
        if column in self.columns.get_children():
            self.columns.selection_set(column)
            self.columns.focus(column)
            self.columns.see(column)
        self.columns.bind("<ButtonPress-1>", self._press)
        self.columns.bind("<B1-Motion>", self._move)
        self.columns.bind("<ButtonRelease-1>", self._release)
        self.columns.bind("<space>", self._toggle_focused)
        ttk.Button(self.footer, text="適用", style="Primary.TButton", command=self._apply).pack(side="right")

    def _press(self, event):
        row = self.columns.identify_row(event.y)
        if row:
            self.columns.selection_set(row)
            self.columns.focus(row)
            self.columns.focus_set()
            if self.columns.identify_column(event.x) == "#0":
                self._toggle_focused()
            else:
                self.drag = row, event.y
        return "break"

    def _toggle_focused(self, _event=None):
        row = self.columns.focus()
        if row:
            self.visible.symmetric_difference_update({row})
            self.columns.item(row, text="✓" if row in self.visible else "□")
        return "break"

    def _move(self, event):
        if self.drag:
            row, origin = self.drag
            target = self.columns.identify_row(event.y)
            if event.y < 0 or event.y >= self.columns.winfo_height():
                self.columns.yview_scroll(-1 if event.y < 0 else 1, "units")
            elif target and target != row and abs(event.y-origin) >= theme.px(3):
                self.columns.move(row, "", self.columns.index(target))
                self.columns.see(row)
        return "break"

    def _release(self, _event):
        self.drag = None
        return "break"

    def _apply(self):
        self.view._management_order = list(self.columns.get_children())
        visible = self.visible | ({"name"} if self.show_names.get() else set())
        self.view._set_visible_columns(visible)
        self.view._save_view_settings()
        self.destroy()


class UpdateWorkItemDialog(Modal):
    def __init__(self, view, item):
        super().__init__(view, f"WBS更新: {item['code']} {item['name']}", width=820, height=780, workspace=view)
        self.app = view.app
        self.item = item
        self.subtitle_label.configure(
            text=f"担当 {item['owner_name'] or '未割当'} / 期限 {common.date_text(item['planned_end'])}"
        )
        self._build()

    def _build(self):
        body = self.content
        meta = Card(body, padding=14)
        meta.pack(fill="x")
        grid = tk.Frame(meta.body, bg=theme.COLORS["panel"])
        grid.pack(fill="x")
        metadata = [("状態", self.item["status_label"]), ("現在の進捗", f"{self.item['rollup_pct']}%")]
        for index, (label, value) in enumerate(metadata):
            cell = tk.Frame(grid, bg=theme.COLORS["panel"])
            cell.grid(row=0, column=index, sticky="w", padx=(0, 26))
            tk.Label(cell, text=label, bg=theme.COLORS["panel"], fg=theme.COLORS["muted"], font=theme.FONT_TINY).pack(anchor="w")
            tk.Label(cell, text=value, bg=theme.COLORS["panel"], fg=theme.COLORS["text"], font=theme.FONT_BOLD).pack(anchor="w")

        form_card = Card(body, padding=18)
        form_card.pack(fill="x", pady=(10, 0))
        form = tk.Frame(form_card.body, bg=theme.COLORS["panel"])
        form.pack(fill="x")
        form.columnconfigure(1, weight=1)

        self.progress_var = tk.IntVar(value=self.item["progress_pct"])
        progress_holder = tk.Frame(form, bg=theme.COLORS["panel"])
        scale = tk.Scale(
            progress_holder,
            from_=0,
            to=100,
            orient="horizontal",
            variable=self.progress_var,
            bg=theme.COLORS["panel"],
            highlightthickness=0,
            troughcolor=theme.COLORS["line_soft"],
            activebackground=theme.COLORS["accent"],
            showvalue=False,
        )
        scale.pack(side="left", fill="x", expand=True)
        self.progress_label = tk.Label(progress_holder, text=f"{self.progress_var.get()}%", bg=theme.COLORS["panel"], fg=theme.COLORS["accent"], font=theme.FONT_BOLD, width=5)
        self.progress_label.pack(side="right")
        form_row(form, 0, "進捗", progress_holder)

        self.automatic_status = ttk.Label(form)
        form_row(form, 1, "状態", self.automatic_status)
        self.progress_var.trace_add("write", self._sync_progress)
        self._sync_progress()

        self.comment = tk.Text(form, height=4, wrap="word", bg=theme.COLORS["panel"], fg=theme.COLORS["text"], relief="solid", bd=1, padx=8, pady=6, font=theme.FONT)
        self.comment.grid(row=2, column=1, sticky="ew", pady=6)
        tk.Label(form, text="コメント", bg=theme.COLORS["panel"], fg=theme.COLORS["muted"], font=theme.FONT_SMALL).grid(row=2, column=0, sticky="ne", padx=(0, 12), pady=6)

        self.remaining_entry = ttk.Entry(form)
        if self.item.get("remaining_hours") is not None:
            self.remaining_entry.insert(0, str(self.item["remaining_hours"]))
        form_row(form, 3, "残工数（時間）", self.remaining_entry, "空欄は未設定。完了した項目は残工数0時間として集計します。")

        criteria_label = tk.Label(form, text=self.item.get("completion_criteria") or "未設定", bg=theme.COLORS["panel"], fg=theme.COLORS["text"],
                                  font=theme.FONT_SMALL, wraplength=530, justify="left", anchor="w")
        form_row(form, 5, "完了条件", criteria_label)
        form_row(form, 6, "確認メモの履歴", review_history(form, self.app.project_id, self.item["id"]))

        ttk.Button(self.footer, text="キャンセル", style="Secondary.TButton", command=self.cancel).pack(side="right")
        self.save_button = ttk.Button(self.footer, text="保存", style="Primary.TButton", command=self._save)
        self.save_button.pack(side="right", padx=(0, 8))

    def _sync_progress(self, *_args):
        progress = self.progress_var.get()
        self.progress_label.configure(text=f"{progress}%")
        actuals = wbs_review.task_actuals(dict(self.item, progress_pct=progress), self.item, {"progress_pct"})
        state, _ = wbs_review.task_state(dict(self.item, **actuals), self.workspace.progress_reference_date)
        self.automatic_status.configure(text=wbs_review.TASK_STATES[state])

    def _save(self):
        try:
            with db.connect() as conn:
                progress = self.progress_var.get()
                conn.execute("BEGIN IMMEDIATE")
                before = self.workspace._snapshot_gantt_task(conn, self.item["id"])
                if any(before[field] != self.item[field] for field in ("status", "progress_pct", "actual_start", "actual_end")):
                    raise ValueError("作業が変更されました。最新の行で進捗を更新してください。")
                actuals = wbs_review.task_actuals(dict(before, progress_pct=progress), before, {"progress_pct"})
                records.update_work_item(
                    conn,
                    self.item["id"],
                    self.app.pm_id,
                    actuals["progress_pct"],
                    actuals["status"],
                    self.comment.get("1.0", "end").strip(),
                    notify_mode="none",
                    remaining_hours=self.remaining_entry.get(),
                    actual_dates=(actuals["actual_start"], actuals["actual_end"]),
                )
                wbs_review.record_execution(conn, self.app.project_id, self.item["id"])
        except Exception as exc:
            self.notify("更新エラー", str(exc))
            return
        self.app.toast("進捗を保存しました。", "success")
        self.result = True
        self.destroy()


class ManagementCellPane(ttk.Frame):
    def __init__(self, view, item, index):
        super().__init__(view.detail_panel, padding=theme.px(10))
        self.view, self.item, self.index, self.mode = view, item, index, view.work_mode
        self.field = WBS_TABLE_FIELDS[index]
        column = view.tree["columns"][index]
        title = view._column_headings[column]
        ttk.Label(self, text=title, font=theme.FONT_BOLD).pack(anchor="w")
        ttk.Label(self, text=f"{item['code']}  {item['name']}", wraplength=theme.px(160)).pack(anchor="w", pady=(0, 8))
        reason = view._cell_lock_reason(item, self.field)
        value, self.mappings = view._cell_editor_options(item, index, editable=not reason)
        self.entry = None
        if reason:
            ttk.Label(self, text=value or "—", font=theme.FONT_BOLD).pack(anchor="w")
            ttk.Label(self, text=reason, wraplength=theme.px(160)).pack(anchor="w", pady=(6, 0))
            return
        if self.mappings:
            self.entry = ttk.Combobox(self, values=list(self.mappings), state="readonly", width=18)
            self.entry.set(value)
            self.entry.pack(fill="x")
        elif self.field in DATE_FIELDS:
            self.entry = DateEntry(self, item.get(self.field), view=view, title=title + "を選択", width=14)
            self.entry.container.pack(fill="x")
            ttk.Label(self, text="yyyy/mm/dd").pack(anchor="w")
        else:
            self.entry = ttk.Entry(self, width=18)
            self.entry.insert(0, value)
            self.entry.pack(fill="x")
        ttk.Button(self, text="保存", style="Primary.TButton", command=self.save).pack(anchor="e", pady=(8, 0))
        self.entry.bind("<Return>", self.save)

    def save(self, _event=None):
        if self.view._save_cell_value(self.item, self.field, self.entry.get().strip(), self.mappings):
            self.view.app.toast("保存しました。", "success")
        return "break"


class WorkItemDetailFields:
    item_only = False

    def _load_fields(self, app, item, view):
        self.app = app
        self.item = item or {}
        self.view = view
        self.result = None
        with db.connect() as conn:
            if not self.item_only:
                self.member_labels, self.member_map = view._assignment_options(conn)
            self.items = repository.get_work_items(conn, app.project_id)
        self.parent_labels = ["なし"]
        self.parent_map = {"なし": None}
        for work_item in self.items:
            if work_item["id"] == self.item.get("id"):
                continue
            self.parent_labels.append(f"{work_item['code']} {work_item['name']}")
            self.parent_map[self.parent_labels[-1]] = work_item["id"]
        self._build()

    def _build(self):
        scroll = ScrollableFrame(self.content, bg=theme.COLORS["bg"])
        scroll.pack(fill="both", expand=True)
        card = Card(scroll.body, padding=6 if self.embedded else 18)
        card.pack(fill="x")
        form = tk.Frame(card.body, bg=theme.COLORS["panel"])
        form.pack(fill="both", expand=True)
        form.columnconfigure(0 if self.embedded else 1, weight=1)
        item = self.item

        self.code_entry = ttk.Entry(form)
        self.code_entry.insert(0, item.get("code", self._suggest_code()))
        self._suggested_code = self.code_entry.get()
        self._form_row(form, 0, "WBSコード", self.code_entry)
        self.name_entry = ttk.Entry(form)
        self.name_entry.insert(0, item.get("name", ""))
        self._form_row(form, 1, "項目／タスク", self.name_entry)

        self.parent_combo = ttk.Combobox(form, state="readonly", values=self.parent_labels)
        common.set_combo_value(self.parent_combo, self.parent_map, item.get("parent_id"))
        self.parent_combo.bind("<<ComboboxSelected>>", self._parent_changed)
        self._form_row(form, 3, "親項目", self.parent_combo)

        self.kind_combo = ttk.Combobox(form, state="readonly", values=["タスク", "マイルストーン", "成果物"])
        kind_labels = {"タスク": "task", "マイルストーン": "milestone", "成果物": "deliverable"}
        common.set_combo_value(self.kind_combo, kind_labels, item.get("kind", "task"))
        self._form_row(form, 4, "種別", self.kind_combo)
        if self.item_only:
            self._finish_detail_form(scroll)
            return

        owner_row = tk.Frame(form, bg=theme.COLORS["panel"])
        self.owner_combo = ttk.Combobox(owner_row, state="readonly", values=self.member_labels, width=26)
        self.owner_combo.pack(side="left")
        tk.Label(owner_row, text="副担当", bg=theme.COLORS["panel"], fg=theme.COLORS["muted"], font=theme.FONT_SMALL).pack(side="left", padx=(14, 6))
        self.secondary_owner_combo = ttk.Combobox(owner_row, state="readonly", values=self.member_labels, width=26)
        self.secondary_owner_combo.pack(side="left")
        common.set_combo_value(self.owner_combo, self.member_map, item.get("owner_member_id"))
        common.set_combo_value(self.secondary_owner_combo, self.member_map, item.get("secondary_owner_member_id"))
        self._form_row(form, 5, "主担当", owner_row)

        status_row = tk.Frame(form, bg=theme.COLORS["panel"])
        ttk.Label(status_row, text=item.get("status_label", "計画未設定")).pack(side="left")
        tk.Label(status_row, text="進捗", bg=theme.COLORS["panel"], fg=theme.COLORS["muted"], font=theme.FONT_SMALL).pack(side="left", padx=(14, 6))
        self.progress_var = tk.StringVar(value=str(item.get("progress_pct", 0)))
        progress_spin = ttk.Spinbox(status_row, from_=0, to=100, textvariable=self.progress_var, width=7)
        progress_spin.pack(side="left")
        tk.Label(status_row, text="%", bg=theme.COLORS["panel"], fg=theme.COLORS["muted"], font=theme.FONT_SMALL).pack(side="left", padx=(4, 0))
        self._form_row(form, 6, "状態", status_row)

        plan_row = tk.Frame(form, bg=theme.COLORS["panel"])
        date_view = self.view
        self.planned_start_entry = DateEntry(
            plan_row, item.get("planned_start"), width=14, view=date_view, title="計画開始日を選択",
            apply=lambda day: self._choose_planned_date("planned_start", day))
        self.planned_start_entry.container.pack(side="left")
        tk.Label(plan_row, text="日数", bg=theme.COLORS["panel"], fg=theme.COLORS["muted"], font=theme.FONT_SMALL).pack(side="left", padx=(10, 5))
        self.planned_duration_entry = ttk.Entry(plan_row, width=7)
        if item.get("planned_duration") is not None:
            self.planned_duration_entry.insert(0, str(item["planned_duration"]))
        self.planned_duration_entry.pack(side="left")
        tk.Label(plan_row, text="計画完了", bg=theme.COLORS["panel"], fg=theme.COLORS["muted"], font=theme.FONT_SMALL).pack(side="left", padx=(10, 5))
        self.planned_end_entry = DateEntry(
            plan_row, item.get("planned_end"), width=14, view=date_view, title="計画完了日を選択",
            apply=lambda day: self._choose_planned_date("planned_end", day))
        self.planned_end_entry.container.pack(side="left")
        rollup_plan = (item.get("is_leaf") is False)
        if rollup_plan:
            for entry in (self.planned_start_entry, self.planned_duration_entry, self.planned_end_entry):
                entry.state(["disabled"])
        self._form_row(form, 7, "計画開始（子から集計）" if rollup_plan else "計画開始", plan_row,
                       "" if rollup_plan else "日付は yyyy/mm/dd。開始日と日数から稼働日カレンダーで完了日を計算します。")

        actual_row = tk.Frame(form, bg=theme.COLORS["panel"])
        self.actual_start_entry = DateEntry(actual_row, item.get("actual_start"), width=18, view=date_view,
                                            title="実績開始日を選択")
        self.actual_start_entry.container.pack(side="left")
        tk.Label(actual_row, text="実績完了", bg=theme.COLORS["panel"], fg=theme.COLORS["muted"], font=theme.FONT_SMALL).pack(side="left", padx=(14, 6))
        self.actual_end_entry = DateEntry(actual_row, item.get("actual_end"), width=18, view=date_view,
                                          title="実績完了日を選択")
        self.actual_end_entry.container.pack(side="left")
        self._form_row(form, 9, "実績開始", actual_row)

        self.predecessor_entry = ttk.Entry(form)
        self.predecessor_entry.insert(0, item.get("predecessor_text", ""))
        self._form_row(form, 10, "前提タスク", self.predecessor_entry, "WBSコードをカンマ区切りで入力（例: 2.1, 2.2）。循環依存は保存できません。")

        self.notes = tk.Text(form, height=5, wrap="word", bg=theme.COLORS["panel"], fg=theme.COLORS["text"], relief="solid", bd=1, padx=8, pady=6, font=theme.FONT)
        self.notes.insert("1.0", item.get("notes") or "")
        self._form_row(form, 13, "備考", self.notes)
        self.completion_criteria = tk.Text(form, height=3, wrap="word", bg=theme.COLORS["panel"],
                                           fg=theme.COLORS["text"], relief="solid", bd=1, padx=8, pady=6, font=theme.FONT)
        self.completion_criteria.insert("1.0", item.get("completion_criteria") or "")
        self._form_row(form, 14, "完了条件", self.completion_criteria)
        self.remaining_entry = ttk.Entry(form)
        if item.get("remaining_hours") is not None:
            self.remaining_entry.insert(0, str(item["remaining_hours"]))
        self._form_row(form, 15, "残工数（時間）", self.remaining_entry, "空欄は未設定。完了した項目は残工数0時間として集計します。")
        if self.view.work_mode == "structure":
            for widget in (progress_spin, self.actual_start_entry, self.actual_end_entry, self.remaining_entry):
                widget.state(["disabled"])
        if item.get("id"):
            self.review_history = review_history(form, self.app.project_id, item["id"])
            self._form_row(form, 17, "確認メモの履歴", self.review_history)
        self._finish_detail_form(scroll)

    def _finish_detail_form(self, scroll):
        if self.embedded:
            scroll.canvas.unbind("<Enter>")
            scroll.canvas.unbind("<Leave>")
            def scroll_fields(event):
                scroll._on_wheel(event)
                return "break"
            widgets = [scroll.body, scroll.canvas]
            while widgets:
                widget = widgets.pop()
                widget.bind("<MouseWheel>", scroll_fields)
                widgets.extend(widget.winfo_children())
        ttk.Button(self.footer, text="保存", style="Primary.TButton", command=self._save).pack(side="right", padx=(0, 8))

    def _suggest_code(self):
        codes = [str(item.get("code") or "") for item in self.items]
        roots = [int(code) for code in codes if code.isdigit()]
        return str(max(roots, default=0) + 1)

    def _parent_changed(self, _event=None):
        if self.item.get("id") or self.code_entry.get().strip() != self._suggested_code:
            return
        parent_id = self.parent_map.get(self.parent_combo.get())
        with db.connect() as conn:
            code = records.next_work_item_code(conn, self.app.project_id, parent_id)
        self.code_entry.delete(0, "end")
        self.code_entry.insert(0, code)
        self._suggested_code = code

    def _values(self):
        item_id = self.item.get("id")
        data = {
            "id": item_id,
            "code": self.code_entry.get().strip(),
            "name": self.name_entry.get().strip(),
            "parent_id": self.parent_map.get(self.parent_combo.get()),
            "kind": {"タスク": "task", "マイルストーン": "milestone", "成果物": "deliverable"}.get(self.kind_combo.get(), "task"),
        }
        if self.item_only:
            return data
        predecessors = [code.strip() for code in self.predecessor_entry.get().replace(";", ",").split(",") if code.strip()]
        data.update({
            "owner_member_id": self.member_map.get(self.owner_combo.get()),
            "secondary_owner_member_id": self.member_map.get(self.secondary_owner_combo.get()),
            "status": self.item.get("status", "not_started"),
            "progress_pct": self.progress_var.get(),
            "planned_start": self.planned_start_entry.get().strip(),
            "planned_duration": self.planned_duration_entry.get().strip(),
            "planned_end": self.planned_end_entry.get().strip(),
            "actual_start": self.actual_start_entry.get().strip(),
            "actual_end": self.actual_end_entry.get().strip(),
            "predecessor_codes": predecessors,
            "notes": self.notes.get("1.0", "end").strip(),
            "completion_criteria": self.completion_criteria.get("1.0", "end-1c"),
            "remaining_hours": self.remaining_entry.get(),
        })
        return data

    def _choose_planned_date(self, field, day):
        entry = self.planned_start_entry if field == "planned_start" else self.planned_end_entry
        if not entry.winfo_exists() or clock.parse_date(entry.get()) == day:
            return
        entry.delete(0, "end")
        entry.insert(0, clock.human_date(day))
        if field == "planned_end":
            self.planned_duration_entry.delete(0, "end")
        elif self.planned_duration_entry.get().strip():
            self.planned_end_entry.delete(0, "end")

    def _form_row(self, form, row, label, widget, note=""):
        if not self.embedded:
            form_row(form, row, label, widget, note)
            return
        ttk.Label(form, text=label).grid(row=row*2, column=0, sticky="w", pady=(5, 0))
        widget.grid(row=row*2+1, column=0, sticky="ew")
        if isinstance(widget, tk.Frame):
            for child in widget.pack_slaves():
                child.pack_configure(side="top", fill="x", padx=0, pady=0)
        elif isinstance(widget, tk.Text):
            widget.configure(width=1)

class WorkItemDetailPane(WorkItemDetailFields, ttk.Frame):
    embedded = True
    item_only = True

    def __init__(self, view, item, draft):
        super().__init__(view.detail_panel)
        self.source, self.mode = item, view.work_mode
        self.draft = draft if self.mode == "structure" else {}
        draft = self.draft
        self.footer = ttk.Frame(self)
        self.footer.pack(side="bottom", fill="x", pady=3)
        self.content = ttk.Frame(self)
        self.content.pack(fill="both", expand=True)
        values = dict(item, **draft)
        if "predecessor_codes" in draft:
            values["predecessor_text"] = ", ".join(draft["predecessor_codes"])
        self._load_fields(view.app, values, view)
        if self.mode != "structure":
            for field in (self.code_entry, self.name_entry, self.parent_combo, self.kind_combo):
                field.state(["disabled"])
            self.footer.pack_forget()
        self.initial = self._values()

    def changes(self):
        if self.mode != "structure":
            return {}
        changes = dict(self.draft)
        changes.update((key, value) for key, value in self._values().items() if value != self.initial[key])
        return changes

    def save_quietly(self):
        """Save pending edits without refreshing the sheet; return the error text when they cannot be saved."""
        changes = self.changes()
        if not changes:
            return None
        key = self.source["id"]
        try:
            with db.connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                before = self.view._snapshot_work_item(conn, key)
                if not before:
                    raise ValueError("作業項目が見つかりません")
                self.view._save_mode_values(conn, dict(before, **changes), before)
                after = self.view._snapshot_work_item(conn, key)
        except (ValueError, sqlite3.Error) as exc:
            return str(exc)
        self.view._record_history([{"item_id": key, "before": before, "after": after}])
        self.draft = {}
        self.initial = self._values()
        return None

    def _save(self):
        changes = self.changes()
        if not changes:
            return
        key = self.source["id"]
        try:
            with db.connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                before = self.view._snapshot_work_item(conn, key)
                if not before:
                    raise ValueError("作業項目が見つかりません")
                self.view._save_mode_values(conn, dict(before, **changes), before)
                after = self.view._snapshot_work_item(conn, key)
        except (ValueError, sqlite3.Error) as exc:
            self.view._show_error("作業の詳細", str(exc), parent=self)
            return
        view = self.view
        view._record_history([{"item_id": key, "before": before, "after": after}])
        self.draft = {}
        self.initial = self._values()
        view.refresh()
        view.app.refresh_header()
        view.app.toast("作業の詳細を保存しました。", "success")


class WorkItemDetailDialog(WorkItemDetailFields, Modal):
    embedded = True

    def __init__(self, parent, app, item, view):
        super().__init__(app.root, "WBS項目を編集" if item else "WBS項目を追加", width=900, height=900,
                         workspace=view)
        self.subtitle_label.configure(text="主・副担当、前提タスク、計画・実績日と稼働日数を管理します。")
        ttk.Button(self.footer, text="キャンセル", style="Secondary.TButton", command=self.cancel).pack(side="right")
        self._load_fields(app, item, view)

    def _save(self):
        data = self._values()
        item_id = data["id"]
        try:
            with db.connect() as conn:
                before = self.view._snapshot_work_item(conn, item_id) if item_id else None
                result = self.view._save_mode_values(conn, data, before)
        except Exception as exc:
            self.notify("WBS保存エラー", str(exc))
            return
        self.result = result
        self.destroy()


class WorkCalendarDialog(Modal):
    WEEKDAYS_JA = ["月", "火", "水", "木", "金", "土", "日"]

    def __init__(self, parent, app, view):
        super().__init__(app.root, "稼働日・ガント表示期間", width=820, height=780,
                         workspace=view)
        self.app = app
        self.view = view
        with db.connect() as conn:
            self.calendar = work_calendar.get_calendar(conn, app.project_id)
        self._build()

    def _build(self):
        card = Card(self.content, padding=18)
        card.pack(fill="both", expand=True)
        tk.Label(card.body, text="ガントチャートの表示期間", bg=theme.COLORS["panel"], fg=theme.COLORS["text"], font=theme.FONT_H3).pack(anchor="w")
        period = tk.Frame(card.body, bg=theme.COLORS["panel"])
        period.pack(fill="x", pady=(8, 14))
        self.start_entry = DateEntry(period, self.calendar["display_start"], width=12, view=self.workspace,
                                     title="ガント表示開始日を選択")
        self.start_entry.container.pack(side="left")
        tk.Label(period, text="から", bg=theme.COLORS["panel"], fg=theme.COLORS["muted"], font=theme.FONT_SMALL).pack(side="left", padx=8)
        self.end_entry = DateEntry(period, self.calendar["display_end"], width=12, view=self.workspace,
                                   title="ガント表示終了日を選択")
        self.end_entry.container.pack(side="left")

        tk.Label(card.body, text="週末", bg=theme.COLORS["panel"], fg=theme.COLORS["text"], font=theme.FONT_H3).pack(anchor="w")
        weekend_row = tk.Frame(card.body, bg=theme.COLORS["panel"])
        weekend_row.pack(fill="x", pady=(4, 14))
        self.weekend_vars = []
        for day, label in enumerate(self.WEEKDAYS_JA):
            variable = tk.BooleanVar(value=day in self.calendar["weekend_days"])
            self.weekend_vars.append(variable)
            ttk.Checkbutton(weekend_row, text=label, variable=variable).pack(side="left", padx=(0, 12))

        tk.Label(card.body, text="祝日・休日マスタ", bg=theme.COLORS["panel"], fg=theme.COLORS["text"], font=theme.FONT_H3).pack(anchor="w")
        tk.Label(card.body, text="1行に1件、yyyy/mm/dd,名称 の形式で入力します。", bg=theme.COLORS["panel"], fg=theme.COLORS["muted"], font=theme.FONT_TINY).pack(anchor="w", pady=(2, 6))
        self.holidays = tk.Text(card.body, height=12, wrap="none", bg=theme.COLORS["panel"], fg=theme.COLORS["text"], relief="solid", bd=1, padx=8, pady=6, font=theme.FONT_MONO)
        self.holidays.pack(fill="both", expand=True)
        lines = [f"{clock.human_date(day)},{name}" for day, name in sorted(self.calendar["holidays"].items())]
        self.holidays.insert("1.0", "\n".join(lines))
        ttk.Button(self.footer, text="キャンセル", style="Secondary.TButton", command=self.cancel).pack(side="right")
        ttk.Button(self.footer, text="保存", style="Primary.TButton", command=self._save).pack(side="right", padx=(0, 8))

    def _save(self):
        holidays = []
        for line_no, line in enumerate(self.holidays.get("1.0", "end").splitlines(), start=1):
            line = line.strip()
            if not line:
                continue
            date_text, separator, name = line.partition(",")
            if not separator:
                self.notify("休日マスタ", f"{line_no}行目: yyyy/mm/dd,名称 の形式で入力してください。")
                return
            holidays.append({"date": date_text.strip(), "name": name.strip()})
        weekend_days = [day for day, variable in enumerate(self.weekend_vars) if variable.get()]
        try:
            with db.connect() as conn:
                work_calendar.save_calendar(
                    conn,
                    self.app.project_id,
                    weekend_days,
                    self.start_entry.get().strip(),
                    self.end_entry.get().strip(),
                    holidays,
                )
        except Exception as exc:
            self.notify("カレンダー保存エラー", str(exc))
            return
        self.result = True
        self.destroy()
