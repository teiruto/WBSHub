import ctypes
import tkinter as tk
from tkinter import ttk

LIGHT_COLORS = {
    "bg": "#F2F4F7",
    "panel": "#FFFFFF",
    "panel_alt": "#F8FAFC",
    "sidebar": "#15202B",
    "sidebar_hover": "#1F2D3C",
    "sidebar_active": "#26384B",
    "sidebar_text": "#AEBAC7",
    "sidebar_bright": "#FFFFFF",
    "text": "#1F2933",
    "muted": "#66717E",
    "faint": "#8A94A0",
    "line": "#DCE2E8",
    "line_soft": "#EAEEF2",
    "accent": "#2563EB",
    "accent_dark": "#1D4ED8",
    "accent_soft": "#E8F0FE",
    "teal": "#0F766E",
    "teal_soft": "#E6F4F1",
    "green": "#15803D",
    "green_soft": "#E9F6EC",
    "amber": "#B45309",
    "amber_soft": "#FDF3E1",
    "red": "#B91C1C",
    "red_soft": "#FBEAEA",
    "purple": "#6D28D9",
    "purple_soft": "#F1ECFB",
    "slate_soft": "#EEF2F6",
    "white": "#FFFFFF",
    "task_text": "#111111",
    "completed_row": "#E0E5EB", "completed_text": "#475469",
    "inactive_cell": "#F0F2F5", "inactive_text": "#626E7D",
    "row_selected": "#CEE1FF",
}
COLORS = LIGHT_COLORS.copy()
DARK_COLORS = {
    **LIGHT_COLORS,
    "bg": "#171B22", "panel": "#202630", "panel_alt": "#252C38", "white": "#1C222C",
    "text": "#E9EFF7", "muted": "#B3C1D2", "faint": "#95A5BA",
    "task_text": "#EDF2F8", "row_selected": "#344C72",
    "completed_row": "#141922", "completed_text": "#B9C6D7",
    "inactive_cell": "#282F3A", "inactive_text": "#A7B1BF",
    "line": "#485669", "line_soft": "#333E50", "slate_soft": "#2B3544",
    "accent": "#83AEFF", "accent_dark": "#AEC9FF", "accent_soft": "#334D76",
    "teal": "#78D7C5", "teal_soft": "#183A35", "green": "#86D49A", "green_soft": "#253E33",
    "amber": "#F6CB85", "amber_soft": "#493521", "red": "#FFA9AE", "red_soft": "#4C2933",
    "purple": "#D0B3FF", "purple_soft": "#382D4D",
}

FONT_FAMILY = "Yu Gothic UI"
FONT = (FONT_FAMILY, 10)
FONT_SMALL = (FONT_FAMILY, 9)
FONT_TINY = (FONT_FAMILY, 8)
FONT_BOLD = (FONT_FAMILY, 10, "bold")
FONT_H1 = (FONT_FAMILY, 19, "bold")
FONT_H2 = (FONT_FAMILY, 13, "bold")
FONT_H3 = (FONT_FAMILY, 11, "bold")
FONT_STAT = (FONT_FAMILY, 24, "bold")
FONT_BRAND = (FONT_FAMILY, 15, "bold")
FONT_MONO = ("Consolas", 10)

# Category background, text and rules, and Gantt progress fill.
LIGHT_WBS_DEPTH_COLORS = (
    ("#D4DFEA", "#30465E", "#99AFC4"),
    ("#DEE5F2", "#3C4D70", "#ACB8D3"),
    ("#E7E8F3", "#525078", "#BABBD5"),
    ("#EEECF5", "#5E527A", "#C8BED8"),
    ("#F5F2F8", "#6D5A79", "#D2C5DA"),
)
DARK_WBS_DEPTH_COLORS = (
    ("#344457", "#BDCEE2", "#566D87"),
    ("#303B52", "#B8C7E4", "#505F80"),
    ("#2C344B", "#C3C7E8", "#4C5379"),
    ("#2B2D43", "#CDC5E5", "#504A70"),
    ("#282638", "#D7C6DF", "#524568"),
)
WBS_DEPTH_COLORS = LIGHT_WBS_DEPTH_COLORS


def wbs_depth_color_index(depth):
    return min(depth, len(WBS_DEPTH_COLORS) - 1)


def ellipsize(text, width, measure):
    if measure(text) <= width:
        return text
    if measure("…") > width:
        return ""
    first, last = 0, len(text)
    while first < last:
        middle = (first + last + 1) // 2
        if measure(text[:middle] + "…") <= width:
            first = middle
        else:
            last = middle - 1
    return text[:first] + "…"

SCALE = 1.0
_INDICATOR_IMAGES = []


def px(value):
    return int(round(value * SCALE))


def _indicator_images(root):
    size = max(14, px(13))
    gap = px(8)
    width = size + gap
    border = max(1, px(1))
    off = tk.PhotoImage(master=root, width=width, height=size)
    off.put(COLORS["white"], to=(0, 0, size, size))
    off.put(COLORS["line"], to=(0, 0, size, border))
    off.put(COLORS["line"], to=(0, size - border, size, size))
    off.put(COLORS["line"], to=(0, 0, border, size))
    off.put(COLORS["line"], to=(size - border, 0, size, size))
    on = off.copy()
    start = (size * 0.24, size * 0.52)
    middle = (size * 0.43, size * 0.70)
    end = (size * 0.76, size * 0.32)
    thickness = max(2, px(2))
    for point_a, point_b in ((start, middle), (middle, end)):
        steps = max(abs(point_b[0] - point_a[0]), abs(point_b[1] - point_a[1]))
        for step in range(int(steps) + 1):
            ratio = step / steps if steps else 0
            x = int(point_a[0] + (point_b[0] - point_a[0]) * ratio)
            y = int(point_a[1] + (point_b[1] - point_a[1]) * ratio)
            on.put(COLORS["accent"], to=(x, y, min(width, x + thickness), min(size, y + thickness)))
    radio_off = tk.PhotoImage(master=root, width=width, height=size)
    center = size / 2
    radius = size / 2 - border / 2
    for y in range(size):
        for x in range(size):
            distance = ((x - center + 0.5) ** 2 + (y - center + 0.5) ** 2) ** 0.5
            if distance <= radius - border:
                radio_off.put(COLORS["white"], to=(x, y, x + 1, y + 1))
            elif distance <= radius:
                radio_off.put(COLORS["line"], to=(x, y, x + 1, y + 1))
    radio_on = radio_off.copy()
    dot_radius = size * 0.24
    for y in range(size):
        for x in range(size):
            distance = ((x - center + 0.5) ** 2 + (y - center + 0.5) ** 2) ** 0.5
            if distance <= dot_radius:
                radio_on.put(COLORS["accent"], to=(x, y, x + 1, y + 1))
    _INDICATOR_IMAGES.extend([off, on, radio_off, radio_on])
    return off, on, radio_off, radio_on


def _install_indicators(style, root, dark):
    check = "PM.Dark.Checkbutton.indicator" if dark else "PM.Checkbutton.indicator"
    radio = "PM.Dark.Radiobutton.indicator" if dark else "PM.Radiobutton.indicator"
    if check not in style.element_names():
        off, on, radio_off, radio_on = _indicator_images(root)
        style.element_create(check, "image", str(off), ("selected", str(on)), ("disabled", str(off)))
        style.element_create(radio, "image", str(radio_off), ("selected", str(radio_on)), ("disabled", str(radio_off)))
    style.layout(
        "TCheckbutton",
        [
            (
                "Checkbutton.padding",
                {
                    "sticky": "nswe",
                    "children": [
                        (check, {"side": "left", "sticky": ""}),
                        (
                            "Checkbutton.focus",
                            {
                                "side": "left",
                                "sticky": "w",
                                "children": [("Checkbutton.label", {"sticky": "nswe"})],
                            },
                        ),
                    ],
                },
            )
        ],
    )
    style.layout(
        "TRadiobutton",
        [
            (
                "Radiobutton.padding",
                {
                    "sticky": "nswe",
                    "children": [
                        (radio, {"side": "left", "sticky": ""}),
                        (
                            "Radiobutton.focus",
                            {
                                "side": "left",
                                "sticky": "w",
                                "children": [("Radiobutton.label", {"sticky": "nswe"})],
                            },
                        ),
                    ],
                },
            )
        ],
    )


def enable_dpi_awareness():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def apply_theme(root, *, dark=False):
    global SCALE, WBS_DEPTH_COLORS
    COLORS.update(DARK_COLORS if dark else LIGHT_COLORS)
    WBS_DEPTH_COLORS = DARK_WBS_DEPTH_COLORS if dark else LIGHT_WBS_DEPTH_COLORS
    SCALE = max(1.0, root.winfo_fpixels("1i") / 96.0)
    root.configure(bg=COLORS["bg"])
    root.option_add("*Font", FONT)
    root.option_add("*TCombobox*Listbox.font", FONT)
    root.option_add("*Text.font", FONT)
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(".", background=COLORS["bg"], foreground=COLORS["text"], font=FONT)
    style.configure("TFrame", background=COLORS["bg"])
    style.configure("Panel.TFrame", background=COLORS["panel"])
    style.configure("Soft.TFrame", background=COLORS["panel_alt"])
    style.configure("Sidebar.TFrame", background=COLORS["sidebar"])
    style.configure("TLabel", background=COLORS["bg"], foreground=COLORS["text"], font=FONT)
    style.configure("Panel.TLabel", background=COLORS["panel"], foreground=COLORS["text"])
    style.configure("Soft.TLabel", background=COLORS["panel_alt"], foreground=COLORS["text"])
    style.configure("Muted.TLabel", background=COLORS["bg"], foreground=COLORS["muted"], font=FONT_SMALL)
    style.configure("PanelMuted.TLabel", background=COLORS["panel"], foreground=COLORS["muted"], font=FONT_SMALL)
    style.configure("Faint.TLabel", background=COLORS["panel"], foreground=COLORS["faint"], font=FONT_TINY)
    style.configure("H1.TLabel", background=COLORS["bg"], foreground=COLORS["text"], font=FONT_H1)
    style.configure("H2.TLabel", background=COLORS["panel"], foreground=COLORS["text"], font=FONT_H2)
    style.configure("H3.TLabel", background=COLORS["panel"], foreground=COLORS["text"], font=FONT_H3)
    style.configure("Stat.TLabel", background=COLORS["panel"], foreground=COLORS["text"], font=FONT_STAT)
    style.configure("Accent.TLabel", background=COLORS["panel"], foreground=COLORS["accent"], font=FONT_BOLD)
    style.configure("Danger.TLabel", background=COLORS["panel"], foreground=COLORS["red"], font=FONT_BOLD)
    style.configure("SidebarTitle.TLabel", background=COLORS["sidebar"], foreground=COLORS["sidebar_bright"], font=FONT_BRAND)
    style.configure("Sidebar.TLabel", background=COLORS["sidebar"], foreground=COLORS["sidebar_text"], font=FONT_SMALL)
    style.configure("SidebarBright.TLabel", background=COLORS["sidebar"], foreground=COLORS["sidebar_bright"], font=FONT_BOLD)
    style.configure("TButton", background=COLORS["slate_soft"], foreground=COLORS["text"], padding=(px(12), px(6)), borderwidth=0, focusthickness=0, font=FONT)
    style.map("TButton", background=[("active", COLORS["accent_soft"]), ("disabled", COLORS["bg"])], foreground=[("disabled", COLORS["faint"])])
    style.configure("Primary.TButton", background=COLORS["accent"], foreground=COLORS["white"], padding=(px(14), px(7)), font=FONT_BOLD)
    style.map("Primary.TButton", background=[("active", COLORS["accent_dark"]), ("disabled", COLORS["line"] if dark else "#9DB8F5")])
    style.configure("Secondary.TButton", background=COLORS["panel"], foreground=COLORS["text"], padding=(px(12), px(6)))
    style.map("Secondary.TButton", background=[("active", COLORS["slate_soft"])])
    style.configure("Ghost.TButton", background=COLORS["panel"], foreground=COLORS["accent"], padding=(px(8), px(4)))
    style.map("Ghost.TButton", background=[("active", COLORS["accent_soft"])])
    style.configure("Danger.TButton", background=COLORS["red_soft"], foreground=COLORS["red"], padding=(px(12), px(6)))
    style.map("Danger.TButton", background=[("active", COLORS["line"] if dark else "#F6D5D5")])
    style.configure("TEntry", fieldbackground=COLORS["white"], foreground=COLORS["text"], bordercolor=COLORS["line"], lightcolor=COLORS["line"], darkcolor=COLORS["line"], padding=(px(7), px(5)))
    style.map("TEntry", bordercolor=[("focus", COLORS["accent"])], lightcolor=[("focus", COLORS["accent"])],
              foreground=[("disabled", COLORS["faint"])])
    style.configure("TCombobox", fieldbackground=COLORS["white"], background=COLORS["white"], foreground=COLORS["text"], arrowcolor=COLORS["muted"], bordercolor=COLORS["line"], padding=(px(6), px(4)))
    style.map("TCombobox", fieldbackground=[("readonly", COLORS["white"])], bordercolor=[("focus", COLORS["accent"])],
              foreground=[("disabled", COLORS["faint"])])
    style.configure("TSpinbox", fieldbackground=COLORS["white"], bordercolor=COLORS["line"], padding=(px(6), px(4)))
    style.configure("TNotebook", background=COLORS["bg"], borderwidth=0)
    style.configure("TNotebook.Tab", background=COLORS["slate_soft"], foreground=COLORS["muted"], padding=(px(16), px(7)), font=FONT)
    style.map("TNotebook.Tab", background=[("selected", COLORS["panel"])], foreground=[("selected", COLORS["text"])], expand=[("selected", (0, 0, 0, 0))])
    style.configure("Treeview", background=COLORS["white"], fieldbackground=COLORS["white"], foreground=COLORS["text"], rowheight=px(31), borderwidth=0, font=FONT)
    style.map("Treeview", background=[("selected", COLORS["accent_soft"])], foreground=[("selected", COLORS["text"])])
    style.configure("Treeview.Heading", background=COLORS["slate_soft"] if dark else "#EDF1F5", foreground=COLORS["muted"], relief="flat", padding=(px(7), px(7)), font=(FONT_FAMILY, 9, "bold"))
    style.map("Treeview.Heading", background=[("active", COLORS["accent_soft"] if dark else "#E3E9EF")])
    trough = COLORS["line_soft"] if dark else "#E4E9EF"
    style.configure("Horizontal.TProgressbar", troughcolor=trough, background=COLORS["accent"], borderwidth=0, thickness=px(8))
    style.configure("Success.Horizontal.TProgressbar", troughcolor=trough, background=COLORS["green"], borderwidth=0, thickness=px(8))
    style.configure("TCheckbutton", background=COLORS["panel"], foreground=COLORS["text"], font=FONT)
    style.configure("TRadiobutton", background=COLORS["panel"], foreground=COLORS["text"], font=FONT)
    style.configure("Toolbar.TCheckbutton", background=COLORS["bg"], foreground=COLORS["text"], font=FONT)
    style.configure("Toolbar.TRadiobutton", background=COLORS["bg"], foreground=COLORS["text"], font=FONT)
    style.configure("TSeparator", background=COLORS["line"])
    style.configure("TLabelframe", background=COLORS["panel"], bordercolor=COLORS["line"], borderwidth=1, relief="solid")
    style.configure("TLabelframe.Label", background=COLORS["panel"], foreground=COLORS["muted"], font=FONT_SMALL)
    style.configure("TScrollbar", troughcolor=COLORS["bg"], arrowcolor=COLORS["text"], bordercolor=COLORS["line"])
    style.map("TScrollbar", background=[("active", COLORS["line"])])
    style.configure("TMenubutton", arrowcolor=COLORS["text"])
    _install_indicators(style, root, dark)
    return style


def configure_tree_tags(tree):
    tree.tag_configure("muted", foreground=COLORS["muted"])
    tree.tag_configure("done", foreground=COLORS["green"])
    tree.tag_configure("faint", foreground=COLORS["faint"])
    tree.tag_configure("overdue", foreground=COLORS["red"])
    tree.tag_configure("blocked", foreground=COLORS["amber"])
    tree.tag_configure("high", foreground=COLORS["red"])
    tree.tag_configure("medium", foreground=COLORS["amber"])
    tree.tag_configure("low", foreground=COLORS["muted"])
    tree.tag_configure("parent", font=FONT_BOLD)
    tree.tag_configure("milestone", foreground=COLORS["purple"])
    tree.tag_configure("accent", foreground=COLORS["accent"])
    tree.tag_configure("today", background=COLORS["amber_soft"])




