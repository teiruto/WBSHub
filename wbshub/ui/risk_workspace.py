import sqlite3
import tkinter as tk
from tkinter import font, ttk
from tkinter.scrolledtext import ScrolledText

from .. import clock, db
from ..services import wbs_review
from . import theme
from .wbs_review import CheckReviewFields, review_history
from .widgets import Modal, ScrollableFrame, make_table


class RiskWorkspace(Modal):
    def __init__(self, app):
        super().__init__(app.root, "リスク・課題", width=990, height=570, workspace=app.view)
        self.app, self.view = app, app.view
        self.rows = {}
        self.task_cells = []
        self.selected_review = None
        self.selected_row = None
        self.drafts = {}
        self.split = ttk.Panedwindow(self.content, orient="vertical", width=theme.px(560), height=theme.px(340))
        self.split.pack(fill="both", expand=True)
        self.upper = ttk.Frame(self.split, height=theme.px(165))
        self.lower = ttk.Frame(self.split, height=theme.px(165))
        for pane in (self.upper, self.lower):
            pane.grid_propagate(False)
            pane.rowconfigure(0, weight=1)
            pane.columnconfigure(0, weight=1)
            self.split.add(pane, weight=1)
        style = "RiskList.Treeview"
        ttk.Style(self).configure(style, rowheight=theme.px(43))
        columns = [
            {"key": "kind", "label": "区分", "width": 65},
            {"key": "task", "label": "タスク", "width": 285},
            {"key": "overdue", "label": "超過", "width": 60, "anchor": "e"},
            {"key": "reason", "label": "内容", "width": 360, "stretch": True},
        ]
        for column in columns:
            column["heading_anchor"] = "w"
        frame, self.tree = make_table(self.upper, columns, grid_lines=True, style=style,
                                      draw_cells=self._draw_task_cells)
        frame.grid(row=0, column=0, sticky="nsew")
        self.placeholder = ttk.Label(self.lower, text="上の一覧から作業を選んでください。", padding=theme.px(8))
        self.placeholder.grid(row=0, column=0, sticky="nw")
        self.tree.bind("<<TreeviewSelect>>", self._show_review, add="+")
        self.tree.bind("<Double-1>", self._open_item)
        self.tree.bind("<Return>", self._open_item)
        ttk.Button(self.footer, text="リスクを追加", command=self._add_risk).pack(side="left")
        self.open_button = ttk.Button(self.footer, text="選んだ作業を開く", style="Primary.TButton",
                                      command=self._open_item)
        self.open_button.pack(side="right")
        self._populate()

    def _populate(self, selected=None):
        self.tree.delete(*self.tree.get_children())
        self.rows.clear()
        for risk in self.app.manual_risks:
            self._insert_row(f"risk_{risk['id']}", risk["task_id"], "リスク", "", risk["description"], False)
        for issue in self.app.risks:
            overdue = f"{issue['overdue_days']}日" if issue.get("overdue_days") else ""
            reasons = [reason.split("（", 1)[0] if reason.startswith("期限超過") else reason for reason in issue["reasons"]]
            self._insert_row(str(issue["id"]), issue["id"], "課題", overdue, "、".join(reasons), issue["urgent"])
        self.subtitle_label.configure(text=(
            "課題は自動検出されます。リスクは「リスクを追加」から登録できます。"
            if self.rows else "表示するリスク・課題はありません。"
        ))
        self.open_button.state(["!disabled"] if self.rows else ["disabled"])
        if selected in self.rows:
            self.tree.selection_set(selected)
            self.tree.focus(selected)
            self.tree.see(selected)

    def _insert_row(self, row, task_id, kind, overdue, reason, urgent):
        item = self.view.by_id[task_id]
        ancestors = []
        parent = self.view.by_id.get(item["parent_id"])
        while parent is not None:
            ancestors.append(parent["name"])
            parent = self.view.by_id.get(parent["parent_id"])
        path = " › ".join(reversed(ancestors))
        location = f"{item['code']}　{path}" if path else item["code"]
        self.rows[row] = task_id, location
        tags = ("blocked",) if urgent else ()
        self.tree.insert("", "end", iid=row, tags=tags, values=(kind, item["name"], overdue, " ".join(reason.splitlines())))

    def _draw_task_cells(self, rows):
        tree = self.tree
        selected = set(tree.selection())
        colors = theme.COLORS
        used = 0
        small = font.Font(root=tree, font=theme.FONT_TINY)
        normal = font.Font(root=tree, font=theme.FONT)
        for row in rows:
            box = tree.bbox(row, "task")
            if not box:
                continue
            x, y, width, height = box
            left, right = max(x, 2), min(x+width-1, tree.winfo_width()-2)
            if right <= left:
                continue
            if used == len(self.task_cells):
                cell = tk.Canvas(tree, bd=0, highlightthickness=0)

                def select(event):
                    current = event.widget.row
                    tree.selection_set(current)
                    tree.focus(current)
                    tree.focus_set()

                cell.bind("<Button-1>", select)
                cell.bind("<Double-1>", self._open_item)
                cell.bind("<MouseWheel>", lambda event: tree.event_generate("<MouseWheel>", delta=event.delta))
                self.task_cells.append(cell)
            cell = self.task_cells[used]
            used += 1
            cell.row = row
            cell.delete("all")
            cell.configure(bg=colors["accent_soft" if row in selected else "white"])
            offset = x-left+theme.px(5)
            available = max(0, right-left-offset-theme.px(3))
            location = theme.ellipsize(self.rows[row][1], available, small.measure)
            title = theme.ellipsize(tree.set(row, "task"), available, normal.measure)
            fg = colors["amber"] if row not in selected and "blocked" in tree.item(row, "tags") else colors["text"]
            cell.create_text(offset, height//2-1, text=location, anchor="sw", font=theme.FONT_TINY, fill=colors["muted"])
            cell.create_text(offset, height//2+1, text=title, anchor="nw", font=theme.FONT, fill=fg)
            cell.place(x=left, y=y, width=right-left, height=height-1)
            tk.Misc.lift(cell)
        for cell in self.task_cells[used:]:
            cell.place_forget()

    def _add_risk(self):
        selection = self.tree.selection()
        task_id = self.rows[selection[0]][0] if selection else None
        if task_id is None:
            item = self.view._selected()
            task_id = item["id"] if item else None
        AddRiskDialog(self, task_id)

    def _risk_added(self, risk_id):
        self.app.refresh_header()
        self._populate(f"risk_{risk_id}")

    def _show_review(self, _event=None):
        selection = self.tree.selection()
        row = selection[0] if selection else None
        item = self.view.by_id.get(self.rows[row][0]) if row in self.rows else None
        current = self.selected_review
        if current is not None and row == self.selected_row:
            return
        if current is not None:
            self.drafts[self.selected_row] = current.draft()
            current.destroy()
            self.selected_review = None
        self.selected_row = row
        if item is None:
            self.placeholder.grid()
            return
        self.placeholder.grid_remove()
        manual_risk = self.tree.set(row, "reason") if row.startswith("risk_") else ""
        self.selected_review = RiskReviewPanel(self.lower, self, item, self.drafts.get(row, {}), manual_risk)
        self.selected_review.grid(row=0, column=0, sticky="nsew")

    def _open_item(self, _event=None):
        selection = self.tree.selection()
        if not selection:
            return
        self.destroy()
        item_id = str(self.rows[selection[0]][0])
        view = self.view
        if not view.tree.exists(item_id) and view.work_mode == "progress":
            view.mode_choice.set("structure")
            view._switch_mode()
        if not view.tree.exists(item_id):
            view._reset_filters()
        if view.tree.exists(item_id):
            view._select_operation_rows([int(item_id)], int(item_id))
            view.tree.see(item_id)
            view.fixed_tree.see(item_id)


class AddRiskDialog(Modal):
    def __init__(self, dialog, task_id):
        super().__init__(dialog, "リスクを追加", width=440, workspace=dialog.view)
        self.dialog = dialog
        self.tasks = {f"{item['code']}　{item['name']}": item["id"] for item in dialog.view.items}
        ttk.Label(self.content, text="対象のタスク").pack(anchor="w")
        self.task = ttk.Combobox(self.content, values=list(self.tasks), state="readonly")
        self.task.pack(fill="x")
        self.task.set(next((label for label, key in self.tasks.items() if key == task_id), ""))
        ttk.Label(self.content, text="リスクの内容").pack(anchor="w", pady=(8, 0))
        self.description = ScrolledText(self.content, width=1, height=4, wrap="word", font=theme.FONT)
        self.description.pack(fill="x")
        ttk.Button(self.footer, text="追加", style="Primary.TButton", command=self.save).pack(side="right")
        self.description.focus_set()

    def save(self):
        try:
            with db.connect() as conn:
                risk_id = wbs_review.add_manual_risk(
                    conn, self.dialog.app.project_id, self.tasks.get(self.task.get()),
                    self.description.get("1.0", "end-1c"),
                )
        except (ValueError, sqlite3.Error) as exc:
            self.feedback(str(exc))
            return
        self.destroy()
        self.dialog._risk_added(risk_id)


class RiskReviewPanel(CheckReviewFields, ttk.Frame):
    def __init__(self, parent, dialog, item, draft, manual_risk):
        super().__init__(parent, padding=(4, 4))
        self.dialog, self.view, self.item = dialog, dialog.view, item
        self.manual_risk = manual_risk
        self.project_id = self.view.app.project_id
        with db.connect() as conn:
            self.execution_id = wbs_review.current_execution_id(conn, self.project_id, item["id"])
        ttk.Label(self, text=f"{item['code']}　{item['name']}", font=theme.FONT_BOLD).pack(anchor="w", pady=(0, 3))
        tabs = ttk.Notebook(self, height=1)
        tabs.pack(fill="both", expand=True)
        check, act = ttk.Frame(tabs, padding=5), ttk.Frame(tabs, padding=5)
        tabs.add(check, text="Check 確認")
        tabs.add(act, text="Act 対応方針")

        footer = ttk.Frame(check)
        footer.pack(side="bottom", fill="x")
        ttk.Button(footer, text="確認を保存", style="Primary.TButton", command=self.save_check).pack(side="right")
        scroll = ScrollableFrame(check, bg=theme.COLORS["bg"])
        scroll.canvas.configure(height=1, width=1)
        scroll.pack(fill="both", expand=True)
        self.content = scroll.body
        self._build_check_fields()
        ttk.Label(self.content, text="確認メモ（任意）").pack(anchor="w")
        self.note = ScrolledText(self.content, width=1, height=3, wrap="word")
        self.note.pack(fill="x")
        ttk.Label(self.content, text="確認履歴").pack(anchor="w")
        self.history = None
        self._refresh_history()

        footer = ttk.Frame(act)
        footer.pack(side="bottom", fill="x")
        self.approve_button = ttk.Button(footer, text="候補を確定", command=self.save_policy)
        self.approve_button.pack(side="left")
        ttk.Button(footer, text="方針を保存", style="Primary.TButton",
                   command=lambda: self.save_policy(direct=True)).pack(side="right")
        scroll = ScrollableFrame(act, bg=theme.COLORS["bg"])
        scroll.canvas.configure(height=1, width=1)
        scroll.pack(fill="both", expand=True)
        body = scroll.body
        ttk.Label(body, text="Checkで保存した対策候補").pack(anchor="w")
        self.candidate = ttk.Combobox(body, state="readonly")
        self.candidate.pack(fill="x")
        ttk.Separator(body).pack(fill="x", pady=6)
        ttk.Label(body, text="対応手法を直接選ぶ").pack(anchor="w")
        self.methods = {label: key for key, label in wbs_review.STRATEGIES.items()}
        self.method = ttk.Combobox(body, values=list(self.methods), state="readonly")
        self.method.pack(fill="x")
        ttk.Label(body, text="方針メモ（任意）").pack(anchor="w")
        self.policy_note = ScrolledText(body, width=1, height=3, wrap="word")
        self.policy_note.pack(fill="x")
        self._refresh_candidates()
        for variables, keys in ((self.strategy_vars, draft.get("strategies", ())),
                                (self.impact_vars, draft.get("scopes", ()))):
            for key in keys:
                variables[key].set(True)
        self.note.insert("1.0", draft.get("note", ""))
        self.method.set(draft.get("method", ""))
        self.policy_note.insert("1.0", draft.get("policy_note", ""))

    def _context(self, start_lag, end_lag, successors):
        context = super()._context(start_lag, end_lag, successors)
        return f"登録したリスク　{self.manual_risk}\n{context}" if self.manual_risk else context

    def draft(self):
        return dict(strategies=[key for key, var in self.strategy_vars.items() if var.get()],
                    scopes=[key for key, var in self.impact_vars.items() if var.get()],
                    note=self.note.get("1.0", "end-1c"), method=self.method.get(),
                    policy_note=self.policy_note.get("1.0", "end-1c"))

    def _refresh_history(self):
        if self.history is not None:
            self.history.destroy()
        self.history = review_history(self.content, self.project_id, self.item["id"])
        self.history.pack(fill="x")

    def _refresh_candidates(self):
        with db.connect() as conn:
            reviews = wbs_review.reviews(conn, self.project_id, self.item["id"])
        current = self.candidate.get()
        self.candidates = {
            f"{wbs_review.STRATEGIES[row['strategy']]}  ｜  {clock.human_dt(row['checked_at'])}  #{row['id']}": row["id"]
            for row in reviews
            if row["strategy"] in wbs_review.STRATEGIES and not row["approved_at"]
        }
        self.candidate.configure(values=list(self.candidates), state="readonly" if self.candidates else "disabled")
        self.candidate.set(current if current in self.candidates else next(iter(self.candidates), ""))
        self.approve_button.state(["!disabled"] if self.candidates else ["disabled"])

    def save_check(self):
        try:
            with db.connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                self._record_check(conn, self.note.get("1.0", "end-1c"))
        except (ValueError, sqlite3.Error) as exc:
            self.dialog.feedback(str(exc))
            return
        self._refresh_history()
        self._refresh_candidates()
        self.dialog.feedback("確認を保存しました。", "info")

    def save_policy(self, *, direct=False):
        try:
            with db.connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                if direct:
                    wbs_review.record_policy(conn, self.project_id, self.item["id"], self.methods.get(self.method.get()),
                                             self.policy_note.get("1.0", "end-1c"))
                else:
                    review_id = self.candidates.get(self.candidate.get())
                    if review_id is None:
                        raise ValueError("対策候補を選んでください。")
                    wbs_review.approve_policy(conn, self.project_id, review_id)
        except (ValueError, sqlite3.Error) as exc:
            self.dialog.feedback(str(exc))
            return
        self._refresh_history()
        self._refresh_candidates()
        self.dialog.feedback("対応方針を保存しました。", "info")
