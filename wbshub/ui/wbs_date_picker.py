from calendar import Calendar
from datetime import date
import tkinter as tk
from tkinter import ttk

from .. import clock
from . import theme
from .widgets import Modal


class WorkspaceDatePicker(Modal):
    def __init__(self, view, title, selected, apply):
        super().__init__(view, title, width=270, workspace=view)
        self.selected = selected
        self.month = (selected or clock.today()).replace(day=1)
        self.apply_date = apply
        nav = ttk.Frame(self.content)
        nav.pack(fill="x")
        self.previous = ttk.Button(nav, text="‹", width=3, command=lambda: self._step(-1))
        self.previous.pack(side="left")
        self.next = ttk.Button(nav, text="›", width=3, command=lambda: self._step(1))
        self.next.pack(side="right")
        self.caption = ttk.Label(nav, anchor="center", font=theme.FONT_BOLD)
        self.caption.pack(fill="x", expand=True)
        self.grid_days = ttk.Frame(self.content)
        self.grid_days.pack(fill="x", pady=(8, 0))
        for column, weekday in enumerate("月火水木金土日"):
            self.grid_days.columnconfigure(column, weight=1, uniform="calendar_day")
            ttk.Label(self.grid_days, text=weekday, anchor="center").grid(row=0, column=column, sticky="ew")
        self.days = {}
        ttk.Button(self.footer, text="今日", command=lambda: self.choose(clock.today())).pack(side="left")
        self._draw_month()
        self.days.get((selected or clock.today()).day, self.next).focus_set()

    def _step(self, delta):
        offset = (self.month.year-1)*12 + self.month.month-1 + delta
        if 0 <= offset < 9999*12:
            year, month = divmod(offset, 12)
            self.month = date(year+1, month+1, 1)
            self._draw_month()

    def _draw_month(self):
        self.caption.configure(text=f"{self.month.year:04d}/{self.month.month:02d}")
        self.previous.state(["disabled"] if self.month == date.min else ["!disabled"])
        self.next.state(["disabled"] if self.month == date(9999, 12, 1) else ["!disabled"])
        for button in self.days.values():
            button.destroy()
        self.days.clear()
        for row, week in enumerate(Calendar().monthdayscalendar(self.month.year, self.month.month), 1):
            for column, number in enumerate(week):
                if number:
                    day = self.month.replace(day=number)
                    button = self.days[number] = ttk.Button(
                        self.grid_days, text=str(number), width=2, padding=1,
                        style="Primary.TButton" if day == self.selected else "TButton",
                        command=lambda value=day: self.choose(value),
                    )
                    button.grid(row=row, column=column, sticky="ew", padx=1, pady=1)

    def choose(self, value):
        self.destroy()
        self.apply_date(value)


def calendar_button(entry, view, title, apply=None):
    def show(_event=None):
        if entry.instate(["!disabled", "!readonly"]):
            WorkspaceDatePicker(view, title, clock.parse_date(entry.get()), apply or assign)
        return "break"

    def assign(day):
        if entry.winfo_exists():
            entry.delete(0, "end")
            entry.insert(0, clock.human_date(day))

    entry.bind("<Alt-Down>", show)
    if not hasattr(view, "calendar_icon"):
        view.calendar_icon = tk.PhotoImage(master=view, width=theme.px(14), height=theme.px(14))
        color_calendar_icon(view.calendar_icon)
    button = ttk.Button(entry.master, image=view.calendar_icon, padding=2, command=show)
    button.bind("<Enter>", lambda _event: view.app.toast(title))
    return button


def color_calendar_icon(icon):
    icon.blank()
    for rectangle in ((1, 3, 13, 4), (1, 3, 2, 13), (12, 3, 13, 13), (1, 12, 13, 13),
                      (1, 6, 13, 7), (4, 1, 5, 5), (9, 1, 10, 5),
                      (4, 8, 6, 10), (8, 8, 10, 10)):
        icon.put(theme.COLORS["text"], to=tuple(map(theme.px, rectangle)))


class DateEntry(ttk.Entry):
    def __init__(self, parent, value, *, view=None, title="日付を選択", apply=None, **options):
        self.container = ttk.Frame(parent)
        super().__init__(self.container, **options)
        self.insert(0, clock.human_date(value, default=""))
        self.pack(side="left", fill="x", expand=True)
        self.date_button = calendar_button(self, view, title, apply) if view else None
        if self.date_button:
            self.date_button.pack(side="right")

    def state(self, statespec=None):
        if self.date_button and statespec is not None:
            self.date_button.state(statespec)
        return super().state(statespec)
