import tkinter as tk

from . import theme


class Tooltip:
    """Show a short explanation after the pointer rests on a widget.

    The text may be a callable, so a disabled button can explain why it is disabled at that moment.
    """

    DELAY_MS = 450

    def __init__(self, widget, text):
        self.widget = widget
        self.text = text
        self._job = None
        self._window = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self.hide, add="+")
        widget.bind("<ButtonPress>", self.hide, add="+")
        widget.bind("<Destroy>", self.hide, add="+")

    def current_text(self):
        return self.text() if callable(self.text) else self.text

    def _schedule(self, _event=None):
        self.hide()
        self._job = self.widget.after(self.DELAY_MS, self.show)

    def show(self):
        self._job = None
        text = self.current_text()
        if not text or not self.widget.winfo_exists() or not self.widget.winfo_ismapped():
            return
        colors = theme.COLORS
        window = self._window = tk.Toplevel(self.widget)
        window.wm_overrideredirect(True)
        try:
            window.attributes("-topmost", True)
        except tk.TclError:
            pass
        tk.Label(window, text=text, justify="left", bg=colors["sidebar"], fg=colors["sidebar_bright"],
                 font=theme.FONT_SMALL, padx=8, pady=4, wraplength=theme.px(320)).pack()
        x = self.widget.winfo_rootx() + theme.px(8)
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + theme.px(4)
        window.wm_geometry(f"+{x}+{y}")

    def hide(self, _event=None):
        if self._job is not None:
            try:
                self.widget.after_cancel(self._job)
            except tk.TclError:
                pass
            self._job = None
        if self._window is not None:
            try:
                self._window.destroy()
            except tk.TclError:
                pass
            self._window = None


def add_tooltip(widget, text):
    widget._tooltip = Tooltip(widget, text)
    return widget._tooltip
