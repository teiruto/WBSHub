import sqlite3
import tkinter as tk
from tkinter import ttk
from tkinter.scrolledtext import ScrolledText

from .. import db
from ..services import wbs_assignees, wbs_planning
from . import theme
from .widgets import Modal, make_table

# A WBS mostly needs who does the work and how many hours a day they have; the rest stays one click away.
BASIC_COLUMNS = ("name", "role", "capacity")
DETAIL_COLUMNS = (*wbs_assignees.FIELDS, "capacity")
CAPACITY_HEADER = "1日の稼働時間"


def capacity_text(hours):
    return "共通設定" if hours is None else f"{hours:g}時間"


class AssigneesDialog(Modal):
    def __init__(self, app):
        super().__init__(app.root, "担当者を管理", width=700, workspace=app.view)
        self.app = app
        self.project_id = app.project_id
        self.changed = False
        actions = ttk.Frame(self.content)
        actions.pack(fill="x", pady=(0, 6))
        ttk.Button(actions, text="行を追加", command=self._edit).pack(side="left")
        self.edit_button = ttk.Button(actions, text="行を編集", command=self._edit_selected, state="disabled")
        self.edit_button.pack(side="left", padx=4)
        ttk.Button(actions, text="テキスト貼り付け", command=self._paste).pack(side="left")
        self.details_button = ttk.Button(actions, text="詳細を表示", style="Ghost.TButton", command=self._toggle_details)
        self.details_button.pack(side="right")
        columns = [dict(key=key, label=label, width=width, stretch=key == "name")
                   for key, label, width in zip(DETAIL_COLUMNS, (*wbs_assignees.HEADERS, CAPACITY_HEADER),
                                                (65, 146, 94, 140, 135, 102, 110))]
        frame, self.table = make_table(self.content, columns)
        frame.pack(fill="both", expand=True)
        self.table.configure(displaycolumns=BASIC_COLUMNS)
        self._grid_lines = []
        self._grid_job = None
        for axis in ("x", "y"):
            option = f"{axis}scrollcommand"
            callback = self.table.cget(option)
            self.table.configure(**{option: lambda first, last, command=callback: self._scroll_grid(command, first, last)})
        self.table.bind("<Configure>", self._queue_grid, add="+")
        self.table.bind("<B1-Motion>", self._queue_grid, add="+")
        self.table.bind("<<TreeviewSelect>>", self._selection_changed)
        self.table.bind("<Double-1>", self._edit_selected)
        self.table.bind("<Return>", self._edit_selected)
        self.table.bind("<Control-v>", self._paste)
        self.table.bind("<Control-V>", self._paste)
        self._refresh()

    def _toggle_details(self):
        detailed = tuple(self.table["displaycolumns"]) != BASIC_COLUMNS
        self.table.configure(displaycolumns=BASIC_COLUMNS if detailed else DETAIL_COLUMNS)
        self.details_button.configure(text="詳細を表示" if detailed else "詳細を隠す")
        self._queue_grid()

    def _scroll_grid(self, command, first, last):
        self.table.tk.call(command, first, last)
        self._queue_grid()

    def _queue_grid(self, _event=None):
        if self._grid_job is None:
            self._grid_job = self.after_idle(self._draw_grid)

    def _draw_grid(self):
        self._grid_job = None
        tree = self.table
        width, height = tree.winfo_width(), tree.winfo_height()
        first = next((row for y in range(height) if (row := tree.identify_row(y))), "")
        positions = []
        if box := tree.bbox(first) if first else ():
            top = max(0, box[1])
            row = first
            while row and (box := tree.bbox(row)) and box[1] < height:
                bottom = box[1] + box[3] - 1
                if 0 <= bottom < height:
                    positions.append((0, bottom, width, 1))
                row = tree.next(row)
            for column in tree["displaycolumns"]:
                box = tree.bbox(first, column)
                if box and 0 < (right := box[0] + box[2] - 1) < width:
                    positions.append((right, top, 1, max(1, height - top)))
        for index, (x, y, w, h) in enumerate(positions):
            if index == len(self._grid_lines):
                self._grid_lines.append(tk.Frame(tree, borderwidth=0, highlightthickness=0))
            line = self._grid_lines[index]
            line.configure(bg=theme.COLORS["line"])
            line.place(x=x, y=y, width=w, height=h)
        for line in self._grid_lines[len(positions):]:
            line.place_forget()

    def _refresh(self, member_id=None):
        with db.connect() as conn:
            self.members = {member["id"]: member for member in wbs_assignees.get_assignees(conn, self.project_id)}
        self.table.delete(*self.table.get_children())
        for key, member in self.members.items():
            self.table.insert("", "end", iid=str(key), values=[
                *(member[field] for field in wbs_assignees.FIELDS), capacity_text(member["capacity"])])
        if member_id is not None:
            row = str(member_id)
            self.table.selection_set(row)
            self.table.focus(row)
            self.table.see(row)
        self._selection_changed()
        self._queue_grid()

    def _selection_changed(self, _event=None):
        self.edit_button.state(["!disabled"] if self.table.selection() else ["disabled"])

    def _edit_selected(self, event=None):
        selection = self.table.selection()
        if event is not None and event.type == tk.EventType.ButtonPress:
            row = self.table.identify_row(event.y)
            selection = (row,) if row else ()
        if selection:
            self._edit(self.members[int(selection[0])])
        return "break"

    def _edit(self, member=None):
        title = "担当者を編集" if member else "担当者を追加"
        editor = Modal(self.app.root, title, width=390, workspace=self.workspace)
        editor.subtitle_label.configure(text="氏名を入力します。役割を省略すると「担当」になります。")
        row = member or {"affiliation": "社内", "role": "担当"}
        labels = dict(zip(wbs_assignees.FIELDS, wbs_assignees.HEADERS))
        inputs = {}

        def field(parent, key, label):
            ttk.Label(parent, text=label).pack(anchor="w", pady=(4, 1))
            variable = inputs[key] = tk.StringVar(master=editor.content, value=row.get(key, "") or "")
            if key == "affiliation":
                widget = ttk.Combobox(parent, textvariable=variable, state="readonly",
                                      values=tuple(wbs_assignees.AFFILIATIONS))
            elif key == "role":
                widget = ttk.Combobox(parent, textvariable=variable, values=wbs_assignees.ROLES)
            else:
                widget = ttk.Entry(parent, textvariable=variable)
            widget.pack(fill="x")
            return widget

        name_entry = field(editor.content, "name", labels["name"])
        role_combo = field(editor.content, "role", "役割")
        hours = row.get("capacity")
        capacity = tk.StringVar(master=editor.content, value="" if hours is None else f"{hours:g}")
        ttk.Label(editor.content, text=f"{CAPACITY_HEADER}（空欄は共通設定）").pack(anchor="w", pady=(4, 1))
        ttk.Entry(editor.content, textvariable=capacity).pack(fill="x")
        details = ttk.Frame(editor.content)
        shown = tk.BooleanVar(master=editor.content, value=False)

        def toggle_details():
            if shown.get():
                details.pack(fill="x", pady=(4, 0))
            else:
                details.pack_forget()

        ttk.Checkbutton(editor.content, text="詳細（区分・会社名・連絡先）", variable=shown,
                        command=toggle_details).pack(anchor="w", pady=(8, 0))
        for key in ("affiliation", "company", "email", "phone"):
            field(details, key, labels[key])
        editor.details_toggle = shown
        name_entry.focus_set()

        def role_choices(*_args):
            roles = dict.fromkeys(wbs_assignees.ROLES)
            roles.update(dict.fromkeys(member["role"] for member in self.members.values()
                                       if member["affiliation"] == inputs["affiliation"].get()))
            role_combo.configure(values=tuple(roles))

        inputs["affiliation"].trace_add("write", role_choices)
        role_choices()

        def save():
            data = {key: value.get() for key, value in inputs.items()}
            data["role"] = data["role"].strip() or "担当"
            data["affiliation"] = data["affiliation"] or "社内"
            self._save_rows(editor, [data], member_id=row.get("id"), capacity=capacity.get())

        ttk.Button(editor.footer, text="保存", style="Primary.TButton", command=save).pack(side="right")

    def _paste(self, _event=None):
        editor = Modal(self.app.root, "担当者をテキストから登録", width=540, workspace=self.workspace)
        editor.subtitle_label.configure(text="区分、役割・グループ名称、会社名、氏名、メールアドレス、電話番号の順です。"
                                             "タブ区切りまたはCSVを1人1行で貼り付けてください。末尾の空欄は省略できます。")
        text = ScrolledText(editor.content, width=1, height=8, wrap="none", font=theme.FONT)
        text.pack(fill="both", expand=True)
        try:
            text.insert("1.0", self.clipboard_get())
        except tk.TclError:
            pass

        def import_rows():
            try:
                rows = wbs_assignees.parse_text(text.get("1.0", "end-1c"))
            except ValueError as exc:
                editor.feedback(str(exc))
                return
            self._save_rows(editor, rows)

        ttk.Button(editor.footer, text="取り込む", style="Primary.TButton", command=import_rows).pack(side="right")
        text.focus_set()
        return "break"

    def _save_rows(self, editor, rows, *, member_id=None, capacity=None):
        try:
            with db.connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                saved = [wbs_assignees.save_assignee(conn, self.project_id, row, member_id=member_id, actor_id=self.app.pm_id)
                         for row in rows]
                if capacity is not None:
                    wbs_planning.set_member_capacity(conn, self.project_id, saved[0], capacity)
        except (sqlite3.Error, ValueError) as exc:
            editor.feedback(str(exc))
            return
        self.changed = True
        self._refresh(saved[0])
        editor.destroy()
        self.app.toast(f"{len(saved)}行を保存しました。", "success")

    def cancel(self):
        self.result = self.changed
        self.destroy()

    def destroy(self):
        if self._grid_job is not None:
            self.after_cancel(self._grid_job)
            self._grid_job = None
        super().destroy()
