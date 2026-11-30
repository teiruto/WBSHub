import sqlite3
import tkinter as tk
from tkinter import ttk
from tkinter.scrolledtext import ScrolledText

from .. import clock, db
from ..services import wbs_assignees, wbs_review
from . import theme
from .wbs_date_picker import DateEntry
from .widgets import Modal, make_table


def _review_status(note):
    if not note["acted_at"]:
        if note["review_group"] and not note["strategy"]:
            return "確認を記録"
        if note["approved_at"]:
            return "方針確定"
        if note["strategy"] == "monitor":
            return "経過観察"
        return "対応が必要" if note["needs_action"] else "対応不要"
    if not note["action_id"]:
        return "対応済み"
    if note["action_archived"]:
        return "改善作業は削除済み"
    status = wbs_review.TASK_STATES.get(note["action_status"], "確認中")
    return f"改善作業 {note['action_code']} {note['action_name']}（{status}）"


def review_history(parent, project_id, item_id):
    history = ScrolledText(parent, width=1, height=5, font=theme.FONT_SMALL, wrap="word")
    with db.connect() as conn:
        notes = wbs_review.reviews(conn, project_id, item_id)
    groups = {}
    for note in notes:
        groups.setdefault(note["review_group"] or note["id"], []).append(note)
    for entries in groups.values():
        note = entries[0]
        timestamp = clock.human_dt(note["checked_at"])
        if note["review_group"]:
            history.insert("end", timestamp + "\n")
            scopes = (wbs_review.IMPACT_SCOPES.get(key, key) for key in note["impact_scopes"].split(",") if key)
            if note["impact_scopes"]:
                history.insert("end", "影響範囲　" + "／".join(scopes) + "\n")
            for entry in entries:
                method = wbs_review.STRATEGIES.get(entry["strategy"], entry["strategy"])
                detail = f"対応手法　{method}　" if method else ""
                history.insert("end", f"{detail}［{_review_status(entry)}］\n")
        else:
            history.insert("end", f"{timestamp}　{_review_status(note)}\n")
            if note["strategy"]:
                history.insert("end", f"対応手法　{wbs_review.STRATEGIES.get(note['strategy'], note['strategy'])}\n")
        if note["observation"]:
            history.insert("end", note["observation"] + "\n")
        if note["context"]:
            history.insert("end", note["context"] + "\n")
        history.insert("end", "\n")
    if not notes:
        history.insert("end", "確認メモはありません。")
    history.configure(state="disabled")
    return history


class CheckReviewFields:
    def _build_check_fields(self):
        view, item = self.view, self.item
        impact = wbs_review.schedule_impact(view.by_id, item["id"], view.progress_reference_date)
        self.context = self._context(*impact)
        summary = ScrolledText(self.content, width=1, height=7, font=theme.FONT_SMALL, wrap="word")
        summary.insert("1.0", self.context)
        summary.configure(state="disabled")
        summary.pack(fill="x", pady=(0, 6))
        self._impact_table(impact[2])
        choices = ttk.Frame(self.content)
        choices.pack(fill="x", pady=(6, 6))
        self.strategy_vars = self._checklist(choices, "対策候補", wbs_review.STRATEGIES, {"none"})
        self.impact_vars = self._checklist(choices, "影響範囲", wbs_review.IMPACT_SCOPES, wbs_review.EXCLUSIVE_SCOPES)

    def _record_check(self, conn, note):
        strategies = [key for key, value in self.strategy_vars.items() if value.get()]
        scopes = [key for key, value in self.impact_vars.items() if value.get()]
        return wbs_review.record_checklist(
            conn, self.view.app.project_id, self.item["id"], note, self.context,
            strategies, scopes, execution_id=self.execution_id,
        )

    def _impact_table(self, successors):
        ttk.Label(self.content, text="依存関係上の未完了の後続作業・マイルストーン").pack(anchor="w")
        frame, self.successors = make_table(self.content, [
            {"key": "code", "label": "項番", "width": 78},
            {"key": "kind", "label": "区分", "width": 112},
            {"key": "name", "label": "作業名", "width": 230, "stretch": True},
            {"key": "due", "label": "計画完了", "width": 105},
        ], height=min(5, max(1, len(successors))), grid_lines=True)
        frame.pack(fill="x")
        for row in successors:
            kind = "マイルストーン" if row["kind"] == "milestone" else "作業"
            self.successors.insert("", "end", iid=str(row["id"]), values=(
                row["code"], kind, row["name"], clock.human_date(row["planned_end"]),))
        if not successors:
            ttk.Label(self.content, text="未完了の後続作業はありません。").pack(anchor="w")

    @staticmethod
    def _checklist(parent, title, options, exclusive):
        group = ttk.LabelFrame(parent, text=title, padding=(6, 3))
        group.pack(side="left", fill="both", expand=True, padx=(0, 6))
        variables = {key: tk.BooleanVar(group) for key in options}

        def select(key):
            if variables[key].get():
                for other in (variables.keys() - {key}) if key in exclusive else exclusive:
                    variables[other].set(False)

        for key, label in options.items():
            ttk.Checkbutton(group, text=label, variable=variables[key],
                            command=lambda value=key: select(value)).pack(anchor="w")
        return variables

    def _context(self, start_lag, end_lag, successors):
        app, item = self.view.app, self.item
        risk = next((risk for risk in app.risks if risk["id"] == item["id"]), {})
        as_of = self.view.progress_reference_date

        def period(first, last):
            return " ～ ".join(clock.human_date(item.get(key), default="未設定") for key in (first, last))

        def days(value):
            return f"{value}日" if value is not None else "計画未設定"

        milestones = sum(row["kind"] == "milestone" for row in successors)
        return "\n".join((
            f"進捗基準日　{clock.human_date(as_of)}",
            f"計画　{period('planned_start', 'planned_end')}",
            f"実績　{period('actual_start', 'actual_end')}",
            f"遅れ（暦日）　開始 {days(start_lag)} ／ 完了 {days(end_lag)}",
            f"未完了の後続作業　{len(successors) - milestones}件 ／ 未完了の後続マイルストーン　{milestones}件",
            f"状態　{item['status_label']}　進捗 {item['rollup_pct']}%",
            "完了条件　" + (item.get("completion_criteria") or "未設定"),
            "前提作業　" + (item.get("predecessor_text") or "なし"),
            "リスク　" + ("／".join(risk.get("reasons", [])) or "検出なし"),
        ))

class ReviewMemoDialog(CheckReviewFields, Modal):
    def __init__(self, view, item, execution_id=None):
        check = view.work_mode == "check"
        super().__init__(view, "チェック" if check else "確認メモを残す", width=700 if check else 440, workspace=view)
        self.view, self.item = view, item
        self.check_mode = check
        self.execution_id = execution_id
        self.subtitle_label.configure(text=f"{item['code']}　{item['name']}")
        self.context = ""
        if check:
            if not execution_id:
                self.subtitle_label.configure(text=f"{item['code']}　{item['name']}  ｜  実績はDoで確認できます")
            self._build_check_fields()
        ttk.Label(self.content, text="確認メモ（任意）" if check else "確認メモ").pack(anchor="w")
        self.note = ScrolledText(self.content, width=1, height=3 if check else 6, font=theme.FONT, wrap="word")
        self.note.pack(fill="x")
        self.needs_action = tk.BooleanVar(self)
        if check:
            ttk.Label(self.content, text="確認履歴").pack(anchor="w", pady=(6, 0))
            review_history(self.content, view.app.project_id, item["id"]).pack(fill="both", expand=True)
        else:
            ttk.Checkbutton(self.content, text="対応が必要", variable=self.needs_action).pack(anchor="w", pady=6)
        ttk.Button(self.footer, text="保存", style="Primary.TButton", command=self.save).pack(side="right")
        self.note.focus_set()

    def save(self):
        project_id, item_id = self.view.app.project_id, self.item["id"]
        note = self.note.get("1.0", "end-1c")
        try:
            with db.connect() as conn:
                if self.check_mode:
                    conn.execute("BEGIN IMMEDIATE")
                    self.result = self._record_check(conn, note)
                else:
                    self.result = wbs_review.record_check(conn, project_id, item_id, note, self.needs_action.get())
        except (ValueError, sqlite3.Error) as exc:
            self.feedback(str(exc))
            return
        self.destroy()
        self.view.app.toast("確認メモを保存しました。", "success")


class ActDialog(Modal):
    def __init__(self, view, selected=None):
        self.planning = view.work_mode == "structure"
        title = "Plan　対策から改善作業を追加" if self.planning else "Act　対応方針を確定"
        super().__init__(view, title, width=680, workspace=view)
        self.view = view
        self.project_id = view.app.project_id
        with db.connect() as conn:
            if self.planning:
                rows = [row for row in wbs_review.reviews(conn, self.project_id, pending=True) if row["strategy"]]
                labels, self.members = wbs_assignees.member_options(conn, self.project_id)
                hint = ("元の作業と同じ階層に改善作業を追加します。" if rows else
                        "対策候補や対応方針がここに表示されます。作業だけを追加する場合は「作業を追加」を使えます。")
            else:
                candidate_ids = {row["id"] for row in wbs_review.policy_choices(conn, self.project_id)}
                rows = [row for row in wbs_review.reviews(conn, self.project_id) if row["id"] in candidate_ids]
                rows.sort(key=lambda row: not row["needs_action"])
                hint = ("採用する対応手法を選ぶか、作業の方針を直接決めます。" if rows else
                        "WBSで作業を1件選ぶと、対応方針を直接決められます。")
        if not self.planning and selected:
            def direct():
                self.destroy()
                DirectPolicyDialog(view, selected)

            self.direct_button = ttk.Button(self.footer, text="選択作業の方針を直接決める", command=direct)
            self.direct_button.pack(side="left")
        self.reviews = {str(row["id"]): row for row in rows}
        self.subtitle_label.configure(text=hint)
        if not rows:
            return
        frame, self.table = make_table(self.content, [
            {"key": "code", "label": "項番", "width": 70},
            {"key": "name", "label": "元の作業", "width": 120},
            {"key": "strategy", "label": "対応手法", "width": 155},
            {"key": "note", "label": "確認メモ", "width": 195, "stretch": True},
        ], height=5)
        frame.pack(fill="both", expand=True)
        for key, row in self.reviews.items():
            method = wbs_review.STRATEGIES.get(row["strategy"], row["strategy"] or "手法未記録")
            self.table.insert("", "end", iid=key, values=(row["code"], row["name"], method, row["observation"]))

        preferred = next((row for row in rows if selected and row["source_id"] == selected["id"]), rows[0])
        self.table.selection_set(str(preferred["id"]))
        self.table.focus(str(preferred["id"]))
        self.table.see(str(preferred["id"]))
        if not self.planning:
            ttk.Button(self.footer, text="方針を確定", style="Primary.TButton", command=self.save).pack(side="right")
            return

        form = ttk.Frame(self.content)
        form.pack(fill="x", pady=(6, 0))
        form.columnconfigure(1, weight=1)
        self.name = ttk.Entry(form)
        self.member = ttk.Combobox(form, values=labels, state="readonly")
        self.day = DateEntry(form, clock.today(), view=view, title="改善作業の実施日")
        for index, (label, widget) in enumerate((
            ("改善作業名", self.name), ("担当", self.member), ("実施日", self.day.container),
        )):
            ttk.Label(form, text=label).grid(row=index, column=0, sticky="w", padx=(0, 6))
            widget.grid(row=index, column=1, sticky="ew", pady=2)
        self.table.bind("<<TreeviewSelect>>", self._select_review)
        self._select_review()
        ttk.Button(self.footer, text="WBSに追加", style="Primary.TButton", command=self.save).pack(side="right")

    def _select_review(self, _event=None):
        selection = self.table.selection()
        if selection:
            review = self.reviews[selection[0]]
            owner = review["owner_member_id"]
            self.member.set(next((label for label, key in self.members.items() if key == owner), "未割当"))

    def save(self):
        selection = self.table.selection()
        if not selection:
            return
        try:
            with db.connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                if self.planning:
                    task_id = wbs_review.create_action(conn, self.project_id, int(selection[0]), self.name.get(),
                                                       self.members.get(self.member.get()), self.day.get(), self.view.app.pm_id)
                else:
                    wbs_review.approve_policy(conn, self.project_id, int(selection[0]))
        except (ValueError, sqlite3.Error) as exc:
            self.feedback(str(exc))
            return
        self.destroy()
        if not self.planning:
            selected = self.reviews[selection[0]]
            next_step = "必要に応じてPlanで計画を見直してください。" if selected["needs_action"] else ""
            self.view.app.toast("対応方針を確定しました。" + next_step, "success")
            return
        self.view.refresh()
        if self.view.tree.exists(str(task_id)):
            self.view._select_operation_rows([task_id], task_id)
            self.view.tree.see(str(task_id))
        self.view.app.refresh_header()
        self.view.app.toast(f"改善作業 {self.view.by_id[task_id]['code']} をWBSに追加しました。", "success")


class DirectPolicyDialog(Modal):
    def __init__(self, view, item):
        super().__init__(view, "Act　対応方針を入力", width=500, workspace=view)
        self.view, self.item = view, item
        self.subtitle_label.configure(text=f"{item['code']}　{item['name']}")
        self.methods = {label: key for key, label in wbs_review.STRATEGIES.items()}
        ttk.Label(self.content, text="対応手法").pack(anchor="w")
        self.method = ttk.Combobox(self.content, values=list(self.methods), state="readonly")
        self.method.pack(fill="x")
        ttk.Label(self.content, text="方針メモ（任意）").pack(anchor="w", pady=(6, 0))
        self.note = ScrolledText(self.content, width=1, height=4, font=theme.FONT, wrap="word")
        self.note.pack(fill="x")
        ttk.Button(self.footer, text="方針を保存", style="Primary.TButton", command=self.save).pack(side="right")
        self.method.focus_set()

    def save(self):
        try:
            with db.connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                wbs_review.record_policy(conn, self.view.app.project_id, self.item["id"],
                                         self.methods.get(self.method.get()), self.note.get("1.0", "end-1c"))
        except (ValueError, sqlite3.Error) as exc:
            self.feedback(str(exc))
            return
        self.destroy()
        self.view.app.toast("対応方針を保存しました。", "success")
