import tkinter as tk
from tkinter import messagebox, ttk

from . import theme


class ScrollableFrame(tk.Frame):
    def __init__(self, parent, bg=None, padding=0):
        bg = bg or theme.COLORS["bg"]
        super().__init__(parent, bg=bg)
        self.canvas = tk.Canvas(self, bg=bg, highlightthickness=0, bd=0)
        self.scrollbar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.body = tk.Frame(self.canvas, bg=bg, padx=padding, pady=padding)
        self.window = self.canvas.create_window((0, 0), window=self.body, anchor="nw")
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.scrollbar.pack(side="right", fill="y")
        self.body.bind("<Configure>", self._on_body)
        self.canvas.bind("<Configure>", self._on_canvas)
        self.canvas.bind("<Enter>", self._bind_wheel)
        self.canvas.bind("<Leave>", self._unbind_wheel)

    def _on_body(self, _event=None):
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _on_canvas(self, event):
        self.canvas.itemconfigure(self.window, width=event.width)

    def _bind_wheel(self, _event=None):
        self.canvas.bind_all("<MouseWheel>", self._on_wheel)

    def _unbind_wheel(self, _event=None):
        self.canvas.unbind_all("<MouseWheel>")

    def _on_wheel(self, event):
        self.canvas.yview_scroll(int(-event.delta / 120), "units")

    def clear(self):
        for child in self.body.winfo_children():
            child.destroy()



class Card(tk.Frame):
    def __init__(self, parent, bg=None, padding=16, border=True):
        bg = bg or theme.COLORS["panel"]
        super().__init__(
            parent,
            bg=bg,
            bd=0,
            highlightthickness=1 if border else 0,
            highlightbackground=theme.COLORS["line"],
            highlightcolor=theme.COLORS["line"],
        )
        self.body = tk.Frame(self, bg=bg)
        self.body.pack(fill="both", expand=True, padx=padding, pady=padding)






def make_table(parent, columns, height=12, selectmode="browse", *, grid_lines=False,
               style="Treeview", draw_cells=None):
    frame = ttk.Frame(parent)
    tree = ttk.Treeview(frame, columns=[col["key"] for col in columns], show="headings",
                        height=height, selectmode=selectmode, style=style)
    for col in columns:
        tree.heading(col["key"], text=col["label"], anchor=col.get("heading_anchor", "center"))
        tree.column(
            col["key"],
            width=theme.px(col.get("width", 120)),
            minwidth=theme.px(col.get("minwidth", 50)),
            anchor=col.get("anchor", "w"),
            stretch=col.get("stretch", False),
        )
    yscroll = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
    xscroll = ttk.Scrollbar(frame, orient="horizontal", command=tree.xview)
    tree.configure(yscrollcommand=yscroll.set, xscrollcommand=xscroll.set)
    tree.grid(row=0, column=0, sticky="nsew")
    yscroll.grid(row=0, column=1, sticky="ns")
    xscroll.grid(row=1, column=0, sticky="ew")
    frame.rowconfigure(0, weight=1)
    frame.columnconfigure(0, weight=1)
    frame.tree = tree
    theme.configure_tree_tags(tree)
    if grid_lines:
        _add_table_grid(tree, xscroll, yscroll, draw_cells)
    return frame, tree


def _add_table_grid(tree, xscroll, yscroll, draw_cells):
    lines = []
    job = None

    def update():
        nonlocal job
        job = None
        if not tree.winfo_ismapped():
            return
        width, height = tree.winfo_width(), tree.winfo_height()
        rectangles = []
        rows = []
        row = tree.identify_row(0)
        y = 0
        while not row and y < height:
            y += 1
            row = tree.identify_row(y)
        first_box = tree.bbox(row) if row else ()
        if first_box:
            header = first_box[1]
            for column in tree["columns"]:
                box = tree.bbox(row, column)
                if box and 0 < box[0]+box[2] < width-2:
                    rectangles.append((box[0]+box[2]-1, 2, 1, height-4))
            while row:
                box = tree.bbox(row)
                if not box or box[1] >= height:
                    break
                rows.append(row)
                bottom = box[1]+box[3]-1
                if 0 < bottom < height:
                    rectangles.append((2, bottom, width-4, 1))
                row = tree.next(row)
            if header > 2:
                rectangles.append((2, header-1, width-4, 1))
        if draw_cells is not None:
            draw_cells(rows)
        for index, (x, y, w, h) in enumerate(rectangles):
            if index == len(lines):
                line = tk.Frame(tree, borderwidth=0, highlightthickness=0, bg=theme.COLORS["line"])
                for sequence in ("<Button-1>", "<ButtonRelease-1>", "<MouseWheel>"):
                    def forward(event, event_name=sequence):
                        tree.event_generate(event_name, x=event.x_root-tree.winfo_rootx(),
                                            y=event.y_root-tree.winfo_rooty(), state=event.state, **({"delta": event.delta} if event_name == "<MouseWheel>" else {}))
                    line.bind(sequence, forward)
                lines.append(line)
            lines[index].place(x=x, y=y, width=max(1, w), height=max(1, h))
            lines[index].lift()
        for line in lines[len(rectangles):]:
            line.place_forget()

    def queue(*_args):
        nonlocal job
        if job is None:
            job = tree.after_idle(update)

    def scroll(bar, first, last):
        bar.set(first, last)
        queue()

    def cancel(_event):
        if job is not None:
            tree.after_cancel(job)

    tree.configure(xscrollcommand=lambda a, b: scroll(xscroll, a, b),
                   yscrollcommand=lambda a, b: scroll(yscroll, a, b))
    tree.bind("<Configure>", queue, add="+")
    tree.bind("<Map>", queue, add="+")
    if draw_cells is not None:
        tree.bind("<<TreeviewSelect>>", queue, add="+")
    tree.bind("<Destroy>", cancel, add="+")
    queue()






class Modal(tk.Toplevel, tk.Pack):
    def __init__(self, parent, title, width=760, height=700, resizable=(True, True), *, workspace=None):
        self.workspace = workspace
        self.result = None
        if workspace is None:
            super().__init__(parent)
            self.title(title)
            self.configure(bg=theme.COLORS["bg"])
            self.transient(parent.winfo_toplevel())
            self.resizable(*resizable)
            self.protocol("WM_DELETE_WINDOW", self.cancel)
            window_width = min(theme.px(width), self.winfo_screenwidth() - theme.px(40))
            window_height = min(theme.px(height), self.winfo_screenheight() - theme.px(100))
            self.geometry(f"{window_width}x{window_height}")
            self.after(20, self._center)
            self.grab_set()
        else:
            tk.BaseWidget.__init__(self, workspace.detail_panel, "frame", {"bg": theme.COLORS["bg"]})
        self.bind("<Escape>", lambda _event: self.cancel())
        padx = 10 if workspace is not None else 22
        pady = 6 if workspace is not None else 16
        self.header = tk.Frame(self, bg=theme.COLORS["panel"], padx=padx, pady=pady)
        self.header.pack(fill="x")
        if workspace is not None:
            ttk.Button(self.header, text="閉じる", style="Ghost.TButton", command=self.cancel).pack(side="right")
        self.title_label = tk.Label(self.header, text=title, bg=theme.COLORS["panel"], fg=theme.COLORS["text"], font=theme.FONT_H2,
                                    justify="left")
        self.title_label.pack(anchor="w", fill="x" if workspace is not None else "none")
        self.subtitle_label = tk.Label(self.header, text="", bg=theme.COLORS["panel"], fg=theme.COLORS["muted"], font=theme.FONT_SMALL)
        self.subtitle_label.pack(anchor="w", pady=(3, 0))
        if workspace is None:
            self.content = tk.Frame(self, bg=theme.COLORS["bg"])
            self.content.pack(fill="both", expand=True, padx=padx, pady=18)
        self.footer = tk.Frame(self, bg=theme.COLORS["panel"], padx=padx, pady=pady)
        self.footer.pack(fill="x", side="bottom")
        ttk.Separator(self, orient="horizontal").pack(fill="x", side="bottom")
        if workspace is not None:
            self.status = tk.Label(self, bg=theme.COLORS["bg"], justify="left", anchor="w")
            self.content = self._workspace_content(padx, pady)
            self.bind("<Configure>", self._wrap_workspace_text, add="+")
            self.content.bind("<Configure>", lambda _event: workspace._queue_detail_fit(), add="+")
            workspace._open_workspace_form(self, theme.px(min(width, 340)))

    def _workspace_content(self, padx, pady):
        area = ttk.Frame(self)
        area.pack(fill="both", expand=True, padx=padx, pady=pady)
        area.columnconfigure(0, weight=1)
        area.rowconfigure(0, weight=1)
        canvas = tk.Canvas(area, bg=theme.COLORS["bg"], highlightthickness=0)
        canvas.grid(row=0, column=0, sticky="nsew")
        vertical = ttk.Scrollbar(area, orient="vertical", command=canvas.yview)
        horizontal = ttk.Scrollbar(area, orient="horizontal", command=canvas.xview)
        canvas.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        content = tk.Frame(canvas, bg=theme.COLORS["bg"])
        window = canvas.create_window(0, 0, window=content, anchor="nw")

        def resize(_event=None):
            width = max(canvas.winfo_width(), content.winfo_reqwidth())
            height = max(canvas.winfo_height(), content.winfo_reqheight())
            canvas.itemconfigure(window, width=width, height=height)
            canvas.configure(scrollregion=(0, 0, width, height))
            if width > canvas.winfo_width():
                horizontal.grid(row=1, column=0, sticky="ew")
            else:
                horizontal.grid_remove()
            if height > canvas.winfo_height():
                vertical.grid(row=0, column=1, sticky="ns")
            else:
                vertical.grid_remove()

        canvas.bind("<Configure>", resize)
        content.bind("<Configure>", resize)
        return content

    def _wrap_workspace_text(self, event):
        width = max(60, event.width-theme.px(24))
        self.title_label.configure(wraplength=max(60, width-theme.px(70)))
        self.subtitle_label.configure(wraplength=width, justify="left")
        self.status.configure(wraplength=width)

    def feedback(self, message, kind="error"):
        self.status.configure(text=message, fg=theme.COLORS["red" if kind == "error" else "muted"])
        self.status.pack(side="bottom", fill="x", padx=10, pady=(2, 4))

    def notify(self, title, message, *, kind="error"):
        if self.workspace is not None:
            self.feedback(message, kind)
        else:
            show = messagebox.showerror if kind == "error" else messagebox.showinfo
            show(title, message, parent=self)

    def _center(self):
        self.update_idletasks()
        parent = self.master.winfo_toplevel()
        width = self.winfo_width()
        height = self.winfo_height()
        x = max(0, parent.winfo_x() + (parent.winfo_width() - width) // 2)
        y = max(0, parent.winfo_y() + (parent.winfo_height() - height) // 2)
        self.geometry(f"+{x}+{y}")

    def cancel(self):
        self.result = None
        self.destroy()

    def destroy(self):
        super().destroy()
        if self.workspace is not None:
            self.workspace._close_workspace_form(self)

    def show(self):
        self.wait_window()
        return self.result


class TextDialog(Modal):
    def __init__(self, parent, title, text, subtitle="", width=820, height=680, *, workspace=None):
        super().__init__(parent, title, width=width, height=height, workspace=workspace)
        self.subtitle_label.configure(text=subtitle)
        body = tk.Frame(self.content, bg=theme.COLORS["panel"])
        body.pack(fill="both", expand=True)
        text_widget = tk.Text(body, wrap="word", bg=theme.COLORS["panel"], fg=theme.COLORS["text"], relief="flat", padx=14, pady=12, font=theme.FONT)
        if workspace is not None:
            text_widget.configure(width=1, height=10)
        scroll = ttk.Scrollbar(body, orient="vertical", command=text_widget.yview)
        text_widget.configure(yscrollcommand=scroll.set)
        text_widget.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        text_widget.insert("1.0", text)
        text_widget.configure(state="disabled")
        ttk.Button(self.footer, text="コピー", style="Secondary.TButton", command=lambda: copy_text(self, text)).pack(side="left")
        ttk.Button(self.footer, text="閉じる", style="Primary.TButton", command=self.cancel).pack(side="right")






def copy_text(widget, text):
    widget.clipboard_clear()
    widget.clipboard_append(text)
    try:
        widget.update_idletasks()
    except Exception:
        pass


def notification_summary(results):
    if not results:
        return "通知は作成されませんでした。"
    lines = []
    for result in results:
        label = {
            "sent": "送信済み",
            "simulated": "模擬送信（data/outbox）",
            "queued": "送信待ち",
            "failed": "失敗",
            "skipped": "スキップ",
        }.get(result["status"], result["status"])
        lines.append(f"- {result['member_name']}（{result['channel']}）: {label}")
    return "\n".join(lines)


def show_result(parent, title, results, extra=""):
    text = notification_summary(results)
    if extra:
        text = extra + "\n\n" + text
    TextDialog(parent, title, text, width=640, height=420).show()


def form_row(parent, row, label, widget, note="", columnspan=1):
    tk.Label(parent, text=label, bg=theme.COLORS["panel"], fg=theme.COLORS["muted"], font=theme.FONT_SMALL).grid(
        row=row, column=0, sticky="ne", padx=(0, 12), pady=6
    )
    widget.grid(row=row, column=1, sticky="ew", pady=6, columnspan=columnspan)
    if note:
        tk.Label(parent, text=note, bg=theme.COLORS["panel"], fg=theme.COLORS["faint"], font=theme.FONT_TINY, justify="left").grid(
            row=row + 1, column=1, sticky="w", pady=(0, 4)
        )


def make_form(parent):
    frame = tk.Frame(parent, bg=theme.COLORS["panel"], padx=18, pady=16)
    frame.columnconfigure(1, weight=1)
    return frame




