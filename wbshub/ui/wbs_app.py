import sqlite3
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from .. import clock, config, db, repository
from ..services import progress, project_files, wbs_brief, wbs_demo, wbs_planning, wbs_review
from .risk_workspace import RiskWorkspace
from .wbs_assignees import AssigneesDialog
from .wbs_date_picker import calendar_button
from . import theme
from .tooltip import add_tooltip
from .views.wbs import WBSView
from .widgets import Modal, TextDialog


class WBSHubApp:
    def __init__(self, root, project, *, defer_initial_column_fit=False):
        self.root = root
        self.view = None
        self.empty_view = None
        with db.connect() as conn:
            appearance = conn.execute("SELECT value FROM app_meta WHERE key='wbs_hub_theme'").fetchone()
        self.dark_theme = tk.BooleanVar(master=root, value=appearance is not None and appearance["value"] == "dark")
        self._apply_theme()
        colors = theme.COLORS
        root.configure(bg=colors["bg"])
        width = min(theme.px(1150), root.winfo_screenwidth() - theme.px(40))
        height = min(theme.px(790), root.winfo_screenheight() - theme.px(80))
        root.geometry(f"{width}x{height}")
        root.bind("<F5>", self._refresh)
        root.bind("<Control-i>", self._add_task)
        root.bind("<Control-I>", self._add_task)
        root.bind("<Escape>", self._close_workspace_tool)
        for key, action in {
            "z": "_undo", "y": "_redo", "c": "_copy_rows", "v": "_paste_rows",
            "d": "_duplicate_selected", "f": "_focus_search", "a": "_select_all_visible", "s": "_auto_saved_shortcut",
            "t": "_reveal_now",
        }.items():
            for letter in (key, key.upper()):
                root.bind(f"<Control-{letter}>", lambda event, method=action: self._sheet_shortcut(event, method))
        for key in ("equal", "plus", "KP_Add"):
            root.bind(f"<Control-Alt-{key}>", lambda _event: self.view.change_zoom(10) if self.view else None)
        for key in ("minus", "KP_Subtract"):
            root.bind(f"<Control-Alt-{key}>", lambda _event: self.view.change_zoom(-10) if self.view else None)
        if project:
            self._open_project(project, defer_initial_column_fit=defer_initial_column_fit)
        else:
            self._show_empty_project_list()

    def _apply_theme(self):
        previous = theme.COLORS.copy()
        theme.apply_theme(self.root, dark=self.dark_theme.get())
        colors = theme.COLORS
        classic = {
            "Text": {"background": colors["white"], "foreground": colors["text"], "insertBackground": colors["text"],
                     "selectBackground": colors["accent_soft"], "selectForeground": colors["text"]},
            "Listbox": {"background": colors["white"], "foreground": colors["text"],
                        "selectBackground": colors["accent_soft"], "selectForeground": colors["text"]},
            "Menu": {"background": colors["panel"], "foreground": colors["text"],
                     "activeBackground": colors["accent_soft"], "activeForeground": colors["text"],
                     "disabledForeground": colors["faint"], "selectColor": colors["accent"]},
        }
        for widget_class, options in classic.items():
            for option, color in options.items():
                self.root.option_add(f"*{widget_class}.{option}", color)
        replacements = {old.lower(): colors[key] for key, old in previous.items()}
        widgets = list(self.root.winfo_children())
        while widgets:
            widget = widgets.pop()
            widgets.extend(widget.winfo_children())
            options = classic.get(widget.winfo_class(), {})
            if options:
                widget.configure({option.lower(): color for option, color in options.items()})
            elif not isinstance(widget, ttk.Widget):
                for option in ("background", "foreground", "highlightbackground", "highlightcolor"):
                    if option in widget.keys():
                        old = str(widget.cget(option)).lower()
                        if old in replacements:
                            widget.configure({option: replacements[old]})
        if self.view is not None:
            self.view.apply_wbs_colors()

    def _close_workspace_tool(self, _event=None):
        if self.view is None:
            return
        if self.view.column_filter_panel:
            self.view._close_workspace_filter()
            return "break"
        if self.view._workspace_forms:
            self.view._workspace_forms[-1][0].cancel()
            return "break"

    def change_theme(self):
        value = "dark" if self.dark_theme.get() else "light"
        with db.connect() as conn:
            conn.execute("INSERT INTO app_meta(key,value) VALUES('wbs_hub_theme',?) "
                         "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (value,))
        self._apply_theme()

    def _open_project(self, project, *, defer_initial_column_fit=False):
        if self.empty_view is not None:
            self.empty_view.destroy()
            self.empty_view = None
        if self.view is not None:
            self.view.destroy()
        self.project = project
        self.project_id = project["id"]
        with db.connect() as conn:
            self.pm = next((member for member in repository.get_members(conn, self.project_id) if member["is_pm"]), None)
            projects = conn.execute("SELECT id,name,code FROM projects ORDER BY id").fetchall()
            conn.execute(
                "INSERT INTO app_meta(key,value) VALUES('wbs_hub_project_id',?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(self.project_id),),
            )
        self.pm_id = self.pm["id"] if self.pm else None
        self.root.title(f"WBSHub — {project['name']}")
        colors = theme.COLORS
        self.view = WBSView(self.root, self,
                            defer_initial_column_fit=defer_initial_column_fit)
        self.view.pack(fill="both", expand=True, padx=theme.px(8), pady=theme.px(6))
        project_button = self.project_button = ttk.Menubutton(self.view.project_bar, text=project["name"])
        menu = self.project_menu = tk.Menu(project_button, tearoff=False)
        menu.add_command(label="プロジェクトを作成", command=self._new_project)
        menu.add_command(label="プロジェクトを編集", command=self._edit_project)
        menu.add_command(label="プロジェクトを削除", command=self._delete_project)
        self.project_switch_index = None
        if len(projects) > 1:
            menu.add_separator()
            for row in projects:
                menu.add_command(label=f"{row['name']} [{row['code']}]", command=lambda key=row["id"]: self._switch_project(key),
                                 state="disabled" if row["id"] == self.project_id else "normal")
                if row["id"] == self.project_id:
                    self.project_switch_index = menu.index("end")
        project_button.configure(menu=menu)
        project_button.pack(side="left")
        reference_label = ttk.Label(self.view.project_bar, text="進捗基準日")
        reference_label.pack(side="left", padx=(theme.px(10), theme.px(4)))
        add_tooltip(reference_label, "遅れ・期限超過の判定と、ガントの進捗線に使う日付です。"
                                     "「今日」を使うか、「手動」で日付を指定します。")
        self.progress_rule = tk.StringVar(master=self.root, value=self.view.progress_date_rule)
        self.progress_mode_label = tk.StringVar(master=self.root)
        self.progress_mode_button = ttk.Menubutton(self.view.project_bar, textvariable=self.progress_mode_label)
        menu_rules = self.progress_mode_menu = tk.Menu(self.progress_mode_button, tearoff=False)
        for rule, label in (("manual", "手動"), ("today", "今日")):
            menu_rules.add_radiobutton(label=label, variable=self.progress_rule, value=rule,
                                       command=self._set_progress_rule)
        self.progress_mode_button.configure(menu=menu_rules)
        self.progress_mode_button.pack(side="left", padx=(0, 3))
        self.progress_date_text = tk.StringVar(master=self.root)
        self.progress_date_entry = ttk.Entry(self.view.project_bar, width=12, textvariable=self.progress_date_text)
        self.progress_date_entry.pack(side="left")
        self.progress_date_entry.bind("<Return>", self._apply_progress_date)
        self.progress_date_entry.bind("<FocusOut>", self._apply_progress_date)
        self.progress_calendar_button = calendar_button(
            self.progress_date_entry, self.view, "進捗基準日を選択", self._set_progress_date)
        self.progress_calendar_button.pack(side="left", padx=(2, 0))
        # The layout choices live in 表示 → レイアウト, which keeps the header to two rows.
        self.view._build_table_actions()
        members_button = self.members_button = ttk.Button(self.view.filter_bar, text="担当者を管理",
                                                          style="Secondary.TButton", command=self._edit_members)
        members_button.pack(side="right")
        add_tooltip(members_button, lambda: "担当者の登録・変更は Plan（項目編集）で行えます。"
                    if members_button.instate(["disabled"]) else "担当者の名前と稼働時間を登録・変更します。")

        def sync_project_actions(_event=None):
            locked = self.view.work_mode != "structure"
            self._sync_progress_controls()
            members_button.state(["disabled"] if locked else ["!disabled"])
            menu.entryconfigure("プロジェクトを編集", state="disabled" if locked else "normal")

        self.view.bind("<<WBSModeChanged>>", sync_project_actions)
        self.risk_button = ttk.Button(self.view.filter_bar, style="Secondary.TButton", command=self._show_risks)
        self.risk_button.pack(side="right")
        add_tooltip(self.risk_button, "遅れ・期限超過・前提の問題がある作業を、理由付きで一覧にします。")
        self._filter_bar_wrapped = None
        self.view.filter_row = tk.Frame(self.view.filter_bar, bg=colors["bg"])
        self.view.filter_bar.bind("<Configure>", self._layout_filter_bar, add="+")
        sync_project_actions()
        self.overall_label = tk.Label(self.view.table_footer, bg=colors["bg"], fg=colors["accent"], font=theme.FONT_TINY)
        self.overall_label.pack(side="right", padx=(0, theme.px(12)))
        self.notice = tk.Label(self.view.table_footer, bg=colors["bg"], fg=colors["muted"], font=theme.FONT_TINY)
        self.notice.pack(side="left", padx=(theme.px(12), 0))
        # An optional one-click follow-up for the latest message, such as switching to the right mode.
        self.notice_action = ttk.Button(self.view.table_footer, style="Ghost.TButton")
        self.refresh_header(items=self.view.items)
        view = self.view
        view._progress_date_job = view.after(30_000, lambda: self._check_progress_reference_date(view))
        # Open on "now": the rows around the progress reference date instead of the first, finished tasks.
        revealed = []

        def reveal_now(_event=None):
            if not revealed and view.tree.winfo_ismapped():
                revealed.append(True)
                view.after_idle(view._reveal_now)

        view.tree.bind("<Map>", reveal_now, add="+")
        reveal_now()

    def _apply_progress_date(self, event):
        entry = self.progress_date_entry
        if event.widget is not entry:
            return
        view = self.view
        if view.progress_date_rule != "manual":
            return "break"
        value = entry.get().strip()
        date = clock.parse_date(value) if value else None
        if date is None:
            self.toast("進捗基準日は yyyy/mm/dd 形式で入力してください。")
        elif date != view.progress_reference_date:
            self._set_progress_date(date)
        self._sync_progress_controls()
        return "break"

    def _set_progress_date(self, date):
        view = self.view
        view.progress_date_rule = "manual"
        view.progress_date = date
        self._update_progress_reference_date()

    def _set_progress_rule(self):
        view = self.view
        rule = self.progress_rule.get()
        if rule == "manual" and view.progress_date is None:
            view.progress_date = view.progress_reference_date
        view.progress_date_rule = rule
        self._update_progress_reference_date()

    def _sync_progress_controls(self):
        view = self.view
        manual = view.progress_date_rule == "manual"
        self.progress_rule.set(view.progress_date_rule)
        self.progress_mode_label.set("手動" if manual else "今日")
        self._displayed_progress_date = view.progress_reference_date
        self.progress_date_text.set(clock.human_date(self._displayed_progress_date))
        self.progress_date_entry.state(["!readonly"] if manual else ["readonly"])
        self.progress_calendar_button.state(["!disabled"] if manual else ["disabled"])

    def _update_progress_reference_date(self, *, save=True):
        view = self.view
        if save:
            view._save_view_settings()
        self._sync_progress_controls()
        view.timeline.center_reference = True
        view.timeline.reveal_progress_date = True
        view.refresh(fit_columns=False)
        self.refresh_header(items=view.items)

    def _check_progress_reference_date(self, view):
        if view is self.view:
            if view.progress_reference_date != self._displayed_progress_date:
                self._update_progress_reference_date(save=False)
            view._progress_date_job = view.after(30_000, lambda: self._check_progress_reference_date(view))

    def save_project_file(self):
        path = filedialog.asksaveasfilename(
            parent=self.root, title="プロジェクトをファイルに保存", initialfile=self.project["code"] + ".wbshub",
            defaultextension=".wbshub", filetypes=[("WBSHub プロジェクト", "*.wbshub")],
        )
        if not path:
            return
        try:
            with db.connect() as conn:
                conn.execute("BEGIN")
                contents = project_files.export_project(conn, self.project_id)
            project_files.save_project_file(path, contents)
        except (OSError, ValueError, KeyError, sqlite3.Error) as exc:
            self.toast(f"保存できませんでした。{exc}", "error")
            return
        self.toast("プロジェクトをファイルに保存しました。", "success")

    def open_project_file(self):
        path = filedialog.askopenfilename(
            parent=self.root, title="ファイルから開く",
            filetypes=[("WBSHub プロジェクト", "*.wbshub"), ("すべて", "*.*")],
        )
        if not path:
            return
        try:
            contents = Path(path).read_text(encoding="utf-8-sig")
            with db.connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                project = project_files.import_project(conn, contents)
        except (OSError, ValueError, sqlite3.Error) as exc:
            if self.view is None:
                messagebox.showerror("ファイルを開けません", str(exc), parent=self.root)
            else:
                self.toast(f"ファイルを開けませんでした。{exc}", "error")
            return
        _show_project_with_progress(self.root, project, app=self)
        self.toast("新しいプロジェクトとして開きました。", "success")

    def _new_project(self):
        project = BriefDialog(self.root, workspace=self.view).show()
        if project:
            _show_project_with_progress(self.root, project, app=self)

    def _switch_project(self, project_id):
        with db.connect() as conn:
            project = repository.get_project_by_id(conn, project_id)
        if project:
            _show_project_with_progress(self.root, project, app=self)

    def _edit_project(self):
        project_id = self.project_id
        dialog = Modal(self.root, "プロジェクトを編集", width=680, height=470, workspace=self.view)
        ttk.Label(dialog.content, text="プロジェクト名").pack(anchor="w")
        name = ttk.Entry(dialog.content, width=24)
        name.insert(0, self.project["name"])
        name.pack(fill="x", pady=(2, 8))
        ttk.Label(dialog.content, text="スコープ").pack(anchor="w")
        scope = ScrolledText(dialog.content, wrap="word", font=theme.FONT, width=1, height=12)
        scope.pack(fill="both", expand=True)
        scope.insert("1.0", self.project["scope"])

        def save():
            try:
                with db.connect() as conn:
                    updated = wbs_brief.update_project(conn, project_id, name.get(), scope.get("1.0", "end-1c"))
            except (ValueError, sqlite3.Error) as exc:
                dialog.feedback(str(exc))
                return
            self.project = updated
            title = updated["name"]
            self.project_button.configure(text=title)
            self.root.title(f"WBSHub — {title}")
            if self.project_switch_index is not None:
                self.project_menu.entryconfigure(self.project_switch_index, label=f"{title} [{updated['code']}]")
            dialog.destroy()
            self.toast("プロジェクトを更新しました。", "success")

        ttk.Button(dialog.footer, text="保存", style="Primary.TButton", command=save).pack(side="right", padx=(0, 8))
        name.focus_set()

    def _delete_project(self):
        project_id = self.project_id
        dialog = Modal(self.root, "プロジェクトを削除", width=450, workspace=self.view)
        dialog.subtitle_label.configure(text=f"{self.project['name']} [{self.project['code']}]")
        ttk.Label(dialog.content, text="このプロジェクトの作業・進捗・履歴をまとめて削除します。削除後は元に戻せません。",
                  wraplength=theme.px(255), justify="left").pack(anchor="w")

        def delete():
            try:
                with db.connect() as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    next_project = wbs_brief.delete_project(conn, project_id)
            except (ValueError, sqlite3.Error) as exc:
                dialog.feedback(str(exc))
                return
            self.view.destroy(save_settings=False)
            self.view = None
            if next_project:
                _show_project_with_progress(self.root, next_project, app=self)
                self.toast("プロジェクトを削除しました。", "success")
            else:
                self._show_empty_project_list()

        ttk.Button(dialog.footer, text="キャンセル", command=dialog.cancel).pack(side="right")
        ttk.Button(dialog.footer, text="削除する", style="Danger.TButton", command=delete).pack(side="right", padx=(0, 8))

    def _show_empty_project_list(self):
        self.project = None
        self.project_id = None
        self.root.title("WBSHub")
        panel = self.empty_view = ttk.Frame(self.root, padding=theme.px(20))
        panel.pack(fill="both", expand=True)
        ttk.Label(panel, text="プロジェクトがありません。").pack(anchor="w", pady=(0, 10))
        ttk.Button(panel, text="プロジェクトを作成", style="Primary.TButton", command=self._new_project).pack(anchor="w")
        ttk.Button(panel, text="ファイルから開く…", command=self.open_project_file).pack(anchor="w", pady=(8, 0))

    def _add_task(self, event):
        if self.view is not None:
            return self.view._insert_quick_row(event)

    def _sheet_shortcut(self, event, method):
        if self.view is None or event.widget.winfo_class() in {
            "Entry", "TEntry", "TCombobox", "Spinbox", "TSpinbox", "Text", "Listbox",
        }:
            return
        return getattr(self.view, method)(event)

    def _show_risks(self):
        self.refresh_header()
        RiskWorkspace(self).show()

    def _refresh(self, _event=None):
        if self.view is None:
            return
        self.view.refresh()
        self.refresh_header(items=self.view.items)

    def refresh_header(self, *, items=None):
        with db.connect() as conn:
            if items is None:
                # Judge risks on the rows as shown (derived task states), not on a raw reload.
                items = self.view.items
            overall = progress.overall_progress(items)
            self.risks = wbs_planning.work_item_risks(conn, self.project_id, self.view.progress_reference_date, items=items)
            self.manual_risks = wbs_review.manual_risks(conn, self.project_id)
        self.overall_label.configure(text=f"総合進捗 {overall}%")
        count = len(self.risks) + len(self.manual_risks)
        self.risk_button.configure(text=f"リスク・課題 {count}件",
                                   style="Ghost.TButton" if count else "Secondary.TButton")
        self._layout_filter_bar()

    def _layout_filter_bar(self, _event=None):
        """Wrap the search and project buttons onto a second line when one line would push them out of view."""
        view = self.view
        bar = view.filter_bar
        width = bar.winfo_width()
        if width <= 1:
            return
        right = (view.filter_fields, self.members_button, self.risk_button)
        needed = view.project_bar.winfo_reqwidth() + sum(widget.winfo_reqwidth() for widget in right)
        wrapped = needed > width
        if wrapped == self._filter_bar_wrapped:
            return
        self._filter_bar_wrapped = wrapped
        for widget in (view.project_bar, *right, view.filter_row):
            widget.pack_forget()
        if wrapped:
            view.project_bar.pack(side="top", anchor="w")
            view.filter_row.pack(side="top", fill="x", pady=(theme.px(4), 0))
            # Buttons are placed first so a very narrow window trims the search fields, not the buttons.
            for widget, side in ((self.risk_button, "left"), (self.members_button, "left"), (view.filter_fields, "right")):
                widget.pack(in_=view.filter_row, side=side, padx=(0, theme.px(6)) if side == "left" else 0)
                # The row frame was created after these widgets, so raise them above it.
                widget.lift(view.filter_row)
        else:
            view.project_bar.pack(side="left")
            for widget in right:
                widget.pack(in_=bar, side="right")

    def toast(self, message, kind="info", *, action=None):
        color = {"success": "green", "error": "red", "info": "muted"}.get(kind, "muted")
        colors = theme.COLORS
        job = getattr(self, "_notice_job", None)
        if job is not None:
            self.root.after_cancel(job)
            self._notice_job = None
        if kind == "error":
            # Errors stand out as a band for a few seconds, then settle back into the status line.
            self.notice.configure(text=message, fg=colors["red"], bg=colors["red_soft"], padx=theme.px(8))
            self._notice_job = self.root.after(6000, self._settle_notice)
        else:
            self.notice.configure(text=message, fg=colors[color], bg=colors["bg"], padx=0)
        button = getattr(self, "notice_action", None)
        if button is None:
            return
        if action:
            label, callback = action

            def run():
                button.pack_forget()
                callback()

            button.configure(text=label, command=run)
            button.pack(side="left", padx=(theme.px(6), 0), after=self.notice)
        else:
            button.pack_forget()

    def _settle_notice(self):
        self._notice_job = None
        if self.notice.winfo_exists():
            self.notice.configure(bg=theme.COLORS["bg"], padx=0)

    def show_about(self):
        license_path = Path(__file__).resolve().parents[2] / "LICENSE"
        try:
            license_text = license_path.read_text(encoding="utf-8")
        except OSError:
            license_text = "MIT License\n\nCopyright (c) 2026 teiruto\n\nhttps://opensource.org/license/mit"
        TextDialog(self.root, "WBSHubについて", license_text, subtitle="発案者：teiruto",
                   width=540, workspace=self.view)

    def fill_layout_menu(self, menu, panes):
        selected = tk.StringVar(master=menu)

        def sync():
            selected.set(next((key for key, (_, layout) in panes.presets.items()
                               if panes.layout == layout and not panes.sizes), ""))

        menu.configure(postcommand=sync)
        for key, (label, _) in panes.presets.items():
            menu.add_radiobutton(label=label, value=key, variable=selected, image=panes.preset_images[key],
                                 compound="none", command=lambda preset=key: panes.apply_preset(preset))
        menu.add_separator()
        menu.add_checkbutton(label="手動配置（見出しをドラッグ）", variable=panes.arranging, command=panes.toggle_arranging)
        menu.add_separator()
        menu.add_command(label="標準のレイアウトに戻す", command=panes.reset_layout)
        self.layout_menu = menu

    def _edit_members(self):
        if AssigneesDialog(self).show():
            self._refresh()


class BriefDialog(Modal):
    def __init__(self, parent, *, workspace=None):
        super().__init__(parent, "概要からプロジェクトを作成", width=920, height=730, workspace=workspace)
        self.subtitle_label.configure(text="作業は1行ずつ入力します。1.1 や 1.2 は 1 の子作業になります。")
        self.previewed = None
        self.tabs = ttk.Notebook(self.content)
        self.tabs.pack(fill="both", expand=True)
        form = ttk.Frame(self.tabs, padding=12)
        self.tabs.add(form, text="概要")
        ttk.Label(form, text="プロジェクト名").pack(anchor="w")
        self.name = ttk.Entry(form)
        self.name.pack(fill="x", pady=(2, 10))
        ttk.Label(form, text="スコープ・成果物・対象外").pack(anchor="w")
        self.scope = ScrolledText(form, width=1 if workspace else 80, height=4, wrap="word", font=theme.FONT)
        self.scope.pack(fill="x", pady=(2, 10))
        ttk.Label(form, text="作業一覧（任意）").pack(anchor="w")
        ttk.Label(form, text="コード | 作業名 | 担当者 | 開始日 | 完了日 | 前提コード").pack(anchor="w")
        ttk.Label(form, text="例  1.2 | 動作確認 | 田中 | 2026/12/03 | 2026/12/04 | 1.1",
                  wraplength=theme.px(260) if workspace else 0).pack(anchor="w", pady=(0, 4))
        self.tasks = ScrolledText(form, width=1 if workspace else 80, height=8, wrap="word" if workspace else "none", font=theme.FONT)
        self.tasks.pack(fill="both", expand=True)
        self.preview_page = ttk.Frame(self.tabs)
        self.tabs.add(self.preview_page, text="プレビュー")
        self.preview = ScrolledText(self.preview_page, state="disabled", wrap="word", font=theme.FONT,
                                    width=1 if workspace else 80, height=12 if workspace else 24)
        self.preview.pack(fill="both", expand=True)
        if not workspace:
            ttk.Button(self.footer, text="キャンセル", command=self.cancel).pack(side="right")
        self.save_button = ttk.Button(self.footer, text="プロジェクトを作成", style="Primary.TButton",
                                      state="disabled", command=self._save)
        self.save_button.pack(side="right", padx=(0, 8))
        ttk.Button(self.footer, text="プレビュー", command=self._preview).pack(side="right", padx=(0, 8))
        self.name.focus_set()

    def _input(self):
        return self.name.get().strip(), self.scope.get("1.0", "end-1c").strip(), self.tasks.get("1.0", "end-1c").strip()

    def _preview(self):
        source = self._input()
        name, scope, text = source
        try:
            if not name:
                raise ValueError("プロジェクト名を入力してください。")
            tasks = wbs_brief.parse_tasks(text)
        except ValueError as exc:
            if self.workspace:
                self.feedback(str(exc))
            else:
                messagebox.showerror("概要を確認", str(exc), parent=self)
            return
        self.previewed = source
        self.parsed_tasks = tasks
        assignees = {task["assignee"].casefold() for task in tasks if task["assignee"]}
        lines = [name, f"作業 {len(tasks)}件／担当者 {len(assignees)}人", "", scope or "スコープ未入力", ""]
        for task in tasks:
            indent = "  " * task["code"].count(".")
            period = f"{clock.human_date(task['planned_start'])} ～ {clock.human_date(task['planned_end'])}"
            dependencies = "、".join(task["predecessor_codes"])
            line = f"{indent}{task['code']}  {task['name']}　{task['assignee'] or '未割当'}　{period}"
            lines.append(f"{line}　前提 {dependencies}" if dependencies else line)
        self.preview.configure(state="normal")
        self.preview.delete("1.0", "end")
        self.preview.insert("1.0", "\n".join(lines))
        self.preview.configure(state="disabled")
        self.tabs.select(self.preview_page)
        self.save_button.configure(state="normal")

    def _save(self):
        if self.previewed != self._input():
            self._preview()
            return
        try:
            with db.connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                project = wbs_brief.create_project(conn, self.previewed[0], self.previewed[1], self.parsed_tasks)
        except (ValueError, sqlite3.Error) as exc:
            if self.workspace:
                self.feedback(str(exc))
            else:
                messagebox.showerror("プロジェクトを作成", str(exc), parent=self)
            return
        self.result = project
        self.destroy()


def _show_project_with_progress(root, project, *, app=None):
    loading = tk.Toplevel(root)
    loading.withdraw()
    loading.title("WBSHub を読み込み中")
    loading.resizable(False, False)
    loading.attributes("-topmost", True)
    panel = ttk.Frame(loading, padding=theme.px(18))
    panel.pack(fill="both", expand=True)
    ttk.Label(panel, text=project["name"], font=theme.FONT_BOLD, wraplength=theme.px(320)).pack(anchor="w")
    status = ttk.Label(panel, text="作業項目を読み込んでいます…")
    status.pack(anchor="w", pady=(theme.px(10), theme.px(6)))
    bar = ttk.Progressbar(panel, mode="determinate", length=theme.px(320))
    bar.pack(fill="x")
    loading.update_idletasks()
    x = (root.winfo_screenwidth() - loading.winfo_reqwidth()) // 2
    y = (root.winfo_screenheight() - loading.winfo_reqheight()) // 2
    loading.geometry(f"+{x}+{y}")
    loading.deiconify()

    def report(done, total):
        status.configure(text=f"表示を準備しています  {done:,} / {total:,} 行")
        bar.configure(maximum=max(total, 1), value=done if total else 1)
        loading.update_idletasks()

    try:
        loading.wait_visibility()
        loading.update_idletasks()
        if app is None:
            app = WBSHubApp(root, project, defer_initial_column_fit=True)
            root.deiconify()
        else:
            app._open_project(project, defer_initial_column_fit=True)
        root.update_idletasks()
        report(0, len(app.view.items))
        app.view._fit_columns_to_content(on_progress=report)
    finally:
        loading.destroy()
    return app


def main(*, demo=False):
    theme.enable_dpi_awareness()
    config.ensure_dirs()
    db.init_db()
    with db.connect() as conn:
        wbs_demo.shorten_existing_demo_task_names(conn)
        selected = conn.execute("SELECT value FROM app_meta WHERE key='wbs_hub_project_id'").fetchone()
        project = (repository.get_project_by_id(conn, selected["value"]) if selected else {}) or repository.get_project(conn)
        if not project and demo:
            conn.execute("BEGIN IMMEDIATE")
            project = wbs_demo.create_demo_project(conn)

    root = tk.Tk()
    root.withdraw()
    root.title("WBSHub")
    theme.apply_theme(root)
    if project:
        _show_project_with_progress(root, project)
    else:
        WBSHubApp(root, None)
        root.deiconify()
    root.mainloop()
