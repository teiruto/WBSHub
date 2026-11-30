import tkinter as tk
from tkinter import ttk

from .. import theme
from ..tooltip import add_tooltip


class WBSPanes:
    titles = {"items": "項目", "workspace": "ワークスペース", "management": "管理", "gantt": "ガントチャート"}
    presets = {
        "standard": ("標準｜横並び", ("h", *titles)),
        "left_stack": ("左を上下に分割｜右に管理・ガント", ("h", ("v", "items", "workspace"), "management", "gantt")),
        "wide_gantt": ("下段にガントを全幅表示", ("v", ("h", "items", "workspace", "management"), "gantt")),
    }
    standard_layout = presets["standard"][1]

    def __init__(self, view, table):
        self.view, self.table = view, table
        self.layout = self.presets["standard"][1]
        self.sizes = {}
        self.legacy_size_paths = set()
        self._open_ratios = {}
        self.locked = set()
        self.minimized = set()
        self.workspace_content = None
        self.workspace_width = 0
        self.workspace_sizes = {}
        self.detached = set()
        self.tabs = ttk.Notebook(table.master, height=1)
        self.tab_layout = ttk.Frame(self.tabs)
        self.tabs.add(self.tab_layout, text="レイアウト")
        self.tabbed = {}
        self.active_tab = None
        self.tabs.bind("<<NotebookTabChanged>>", self._tab_changed)
        self.maximized = None
        self.workspace_needed = True
        self.workspace_open = False
        self.arranging = tk.BooleanVar(master=table)
        self.hosts, self.bodies, self.headings = {}, {}, {}
        self.headers, self.buttons, self.rails = {}, {}, {}
        self.popup_scrollbars = {}
        self.splitters = []
        self._drag = None
        self._resize = None
        self.locations = {}
        self.dividers = []
        self.icons = {key: self._icon(key) for key in
                      ("lock", "unlock", "minimize", "detach", "dock", "maximize", "restore", "layout", "tab")}
        self.preset_images = {key: tk.PhotoImage(master=table, width=theme.px(156), height=theme.px(74))
                              for key in self.presets}
        for key, title in self.titles.items():
            host = self.hosts[key] = tk.Frame(table, width=1, height=1)
            host.pack_propagate(False)
            for sequence in self.view.app.root.bind():
                if sequence.startswith("<Control-") or sequence in ("<F5>", "<Escape>"):
                    host.bind(sequence, self.view.app.root.bind(sequence))
            header = self.headers[key] = tk.Frame(host, height=theme.px(26))
            header.pack(fill="x")
            header.pack_propagate(False)
            label = self.headings[key] = tk.Label(header, text=title, anchor="w", padx=theme.px(5),
                                                   font=theme.FONT_BOLD, highlightthickness=1)
            label.place(relwidth=1, relheight=1)
            buttons = self.buttons[key] = {}
            for name, action, help_text in (
                ("maximize", self.toggle_maximize, "最大化／元に戻す"),
                ("tab", self.toggle_tab, "別タブで表示／レイアウトへ戻す"),
                ("detach", self.toggle_detach, "別ウィンドウ化／枠に戻す"),
                ("minimize", self.minimize, "最小化"),
                ("lock", self.toggle_lock, "レイアウトのロック／解除"),
            ):
                button = buttons[name] = ttk.Button(header, image=self.icons[name], style="WBSPane.TButton",
                                                     command=lambda k=key, fn=action: fn(k))
                button.pack(side="right", padx=(0, 1), pady=1)
                add_tooltip(button, help_text)
            label.bind("<ButtonPress-1>", lambda event, k=key: self._start_move(event, k))
            label.bind("<B1-Motion>", self._move)
            label.bind("<ButtonRelease-1>", self._end_move)
            body = self.bodies[key] = ttk.Frame(host)
            body.pack(fill="both", expand=True)
            body.columnconfigure(0, weight=1)
            body.rowconfigure(0, weight=1)
            rail = self.rails[key] = ttk.Button(table, text="+", width=2, style="WBSPane.TButton",
                                               command=lambda k=key: self.expand(k))
            add_tooltip(rail, f"{title}を表示")
        self.drop_indicator = tk.Frame(table)
        for index in range(3):
            grip = tk.Frame(table, width=theme.px(6), cursor="sb_h_double_arrow")
            grip.bind("<ButtonPress-1>", lambda event, i=index: self._start_resize(event, i))
            grip.bind("<B1-Motion>", self._resize_panes)
            grip.bind("<ButtonRelease-1>", self._end_resize)
            self.splitters.append(grip)
        self.apply_theme()
        table.bind("<Configure>", lambda _event: self.reflow(), add="+")

    def _icon(self, name):
        paths = {
            "lock": ((2, 5, 10, 10), (3, 2, 9, 3), (3, 2, 4, 6), (8, 2, 9, 6)),
            "unlock": ((2, 5, 10, 10), (5, 2, 10, 3), (5, 2, 6, 5), (9, 2, 10, 4)),
            "minimize": ((2, 7, 10, 9),),
            "detach": ((1, 4, 3, 11), (1, 9, 8, 11), (6, 1, 11, 3), (9, 1, 11, 6), (6, 4, 8, 6), (7, 3, 9, 5)),
            "dock": ((1, 1, 11, 3), (1, 2, 3, 10), (9, 2, 11, 10), (1, 9, 11, 11), (4, 5, 8, 7)),
            "maximize": ((1, 1, 11, 3), (1, 2, 3, 11), (9, 2, 11, 11), (1, 9, 11, 11)),
            "restore": ((4, 1, 11, 2), (10, 1, 11, 8), (1, 4, 8, 5), (1, 4, 2, 11), (7, 4, 8, 11), (1, 10, 8, 11)),
            "layout": ((1, 1, 11, 2), (1, 10, 11, 11), (1, 1, 2, 11), (10, 1, 11, 11),
                       (4, 2, 5, 10), (7, 2, 8, 10)),
            "tab": ((1, 4, 11, 5), (1, 10, 11, 11), (1, 4, 2, 11), (10, 4, 11, 11),
                    (2, 2, 7, 3), (2, 2, 3, 5), (6, 2, 7, 5)),
        }
        image = tk.PhotoImage(master=self.table, width=theme.px(12), height=theme.px(12))
        for rect in paths[name]:
            image.put(theme.COLORS["text"], to=tuple(map(theme.px, rect)))
        return image

    def apply_theme(self):
        style = ttk.Style(self.table)
        style.configure("WBSPane.TButton", padding=(theme.px(3), theme.px(1)))
        for key in self.icons:
            self.icons[key].tk.call(str(self.icons[key]), "blank")
            icon = self._icon(key)
            self.icons[key].tk.call(str(self.icons[key]), "copy", str(icon))
        for key, image in self.preset_images.items():
            self._draw_preset_image(image, self.presets[key][1])
        for key, label in self.headings.items():
            label.configure(bg=theme.COLORS["slate_soft"], fg=theme.COLORS["text"],
                            highlightbackground=theme.COLORS["line"])
            self.headers[key].configure(bg=theme.COLORS["slate_soft"])
        self._highlight(None)

    def _draw_preset_image(self, image, layout):
        colors = theme.COLORS
        title_colors = {"items": "slate_soft", "workspace": "purple_soft",
                        "management": "teal_soft", "gantt": "accent_soft"}
        weights = {"items": 4, "workspace": 3, "management": 3, "gantt": 6}

        def fill(color, left, top, right, bottom):
            image.put(colors[color], to=tuple(map(theme.px, (left, top, right, bottom))))

        def draw(node, x, y, width, height):
            if not isinstance(node, str):
                horizontal = node[0] == "h"
                children = node[1:]
                units = [max(weights[key] for key in self._keys(child)) if horizontal else 1 for child in children]
                total_units = sum(units)
                available = (width if horizontal else height) - 3*(len(children)-1)
                used = 0
                cursor = x if horizontal else y
                for unit, child in zip(units, children):
                    length = round(available*(used+unit)/total_units) - round(available*used/total_units)
                    if horizontal:
                        draw(child, cursor, y, length, height)
                    else:
                        draw(child, x, cursor, width, length)
                    cursor += length + 3
                    used += unit
                return
            fill("muted", x, y, x+width, y+height)
            fill("panel", x+1, y+1, x+width-1, y+height-1)
            fill(title_colors[node], x+1, y+1, x+width-1, y+8)
            for row, top in enumerate(range(y+12, y+height-5, 8)):
                if node == "gantt":
                    start = x+4 + row*(width-12)//12
                    fill("accent", start, top, min(x+width-4, start+width//3), top+3)
                elif node == "workspace":
                    fill("line", x+4, top, x+width-4, top+4)
                else:
                    fill("line", x+4, top, x+width-4, top+1)
        fill("bg", 0, 0, 156, 74)
        draw(layout, 4, 4, 148, 66)

    def restore(self, settings):
        def read(node):
            if isinstance(node, str) and node in self.titles:
                return node
            if isinstance(node, list) and len(node) >= 3 and node[0] in ("h", "v"):
                children = tuple(read(child) for child in node[1:])
                if all(children):
                    return (node[0], *children)
            return None

        node = read(settings.get("pane_layout"))
        if node and sorted(self._keys(node)) == sorted(self.titles):
            self.layout = node
        self.workspace_open = settings.get("pane_workspace_open") is True
        sizes = settings.get("pane_sizes")
        for path, ratios in sizes.items() if isinstance(sizes, dict) else ():
            if (isinstance(ratios, list) and all(isinstance(r, (int, float)) and 0 <= r <= 1 for r in ratios)
                    and sum(ratios) > 0):
                total = sum(ratios)
                self.sizes[path] = [ratio/total for ratio in ratios]
        legacy_paths = settings.get("pane_legacy_sizes")
        self.legacy_size_paths = set(self.sizes) if legacy_paths is None else {
            path for path in self.sizes if isinstance(legacy_paths, list) and path in legacy_paths
        }
        panes = settings.get("pane_tabs")
        if isinstance(panes, list):
            for key in panes:
                if isinstance(key, str) and key in self.titles and key not in self.tabbed:
                    self._add_tab(key)
            key = settings.get("pane_active_tab")
            self._select_tab(key if isinstance(key, str) and key in self.tabbed else None)
        self.reflow()

    def _visible(self, key):
        if self.active_tab is not None:
            return key == self.active_tab
        return (key not in self.minimized and key not in self.detached and key not in self.tabbed
                and (key != "workspace" or self.workspace_needed or self.workspace_open))

    def _width(self, key):
        if key == "items":
            return self.view._fixed_items_width()
        if key == "workspace":
            return self.view.detail_panel.winfo_reqwidth()
        if key == "management":
            # Enough for the shown columns, so state, delay and owner are readable without scrolling.
            tree = self.view.tree
            return sum(tree.column(column, "width") for column in tree["displaycolumns"]) + theme.px(18)
        return theme.px(90)

    def management_floor(self, total):
        """Width kept for the management pane so its columns stay readable, at most 40% of the sheet."""
        if not self._visible("management"):
            return 0
        return min(self._width("management"), int(total * .4))

    def _keys(self, node):
        if isinstance(node, str):
            return [node]
        return [key for child in node[1:] for key in self._keys(child)]

    @property
    def order(self):
        return self._keys(self.layout)

    def _minimum(self, node, horizontal):
        if isinstance(node, str):
            if not self._visible(node):
                return theme.px(25)
            return theme.px(92 if horizontal else 83)
        lengths = [self._minimum(child, horizontal) for child in node[1:]]
        return sum(lengths) + theme.px(6)*(len(lengths)-1) if (node[0] == "h") == horizontal else max(lengths)

    def _preferred_width(self, node):
        if isinstance(node, str):
            return self._width(node) if self._visible(node) else theme.px(25)
        widths = [self._preferred_width(child) for child in node[1:]]
        return sum(widths) + theme.px(6)*(len(widths)-1) if node[0] == "h" else max(widths)

    @staticmethod
    def _allocate(total, minimums, weights):
        floors = minimums if total >= sum(minimums) else [0] * len(minimums)
        weights = weights if total >= sum(minimums) else minimums
        remaining = total - sum(floors)
        total_weight = sum(weights)
        result = []
        for floor, weight in zip(floors, weights):
            extra = round(remaining * weight/total_weight) if total_weight else 0
            result.append(floor + extra)
        result[-1] += total - sum(result)
        return result

    @classmethod
    def _allocate_ratios(cls, total, minimums, ratios, compact):
        if sum(minimums) >= total:
            return cls._allocate(total, minimums, minimums)
        sizes = minimums.copy()
        active = {index for index, fixed in enumerate(compact) if not fixed}
        available = total - sum(size for index, size in enumerate(sizes) if index not in active)
        while active:
            indices = sorted(active)
            weights = [ratios[index] for index in indices]
            if not any(weights):
                weights = [1] * len(indices)
            weight_total = sum(weights)
            constrained = {index for index, weight in zip(indices, weights)
                           if available * weight < minimums[index] * weight_total}
            if not constrained:
                for index, size in zip(indices, cls._allocate(available, [0]*len(indices), weights)):
                    sizes[index] = size
                break
            available -= sum(minimums[index] for index in constrained)
            active -= constrained
        return sizes

    def _divide(self, node, path, x, y, width, height):
        if isinstance(node, str):
            self.locations[node] = (x, y, width, height)
            return
        horizontal = node[0] == "h"
        children = node[1:]
        grip = theme.px(6)
        total = max(0, (width if horizontal else height) - grip*(len(children)-1))
        minimums = [self._minimum(child, horizontal) for child in children]
        base_sizes = minimums.copy()
        # Compact panes reserve only enough room for the + control.
        fixed = [isinstance(child, str) and not self._visible(child) for child in children]
        temporary = self.workspace_sizes.get(path)
        ratios = temporary or self.sizes.get(path, ())
        saved = len(ratios) == len(children)
        legacy = temporary is None and path in self.legacy_size_paths
        if saved:
            weights = [ratio if not compact else 0 for ratio, compact in zip(ratios, fixed)]
        elif horizontal:
            weights = []
            for index, child in enumerate(children):
                keys = self._keys(child)
                if fixed[index]:
                    weights.append(0)
                elif "management" in keys or "gantt" in keys:
                    weights.append(int("management" in keys) + 2*int("gantt" in keys))
                else:
                    minimums[index] = max(minimums[index], self._preferred_width(child))
                    weights.append(0)
        else:
            weights = [0 if compact else 1 for compact in fixed]
        if not any(weights):
            weights[-1] = 1
        if saved and not legacy:
            lengths = self._allocate_ratios(total, minimums, ratios, fixed)
        else:
            lengths = self._allocate(total, minimums, weights)
            if horizontal and "management" in children and "gantt" in children:
                # Give the management columns room to be read, taken from the Gantt's share only.
                manage, gantt = children.index("management"), children.index("gantt")
                need = self.management_floor(total) - lengths[manage]
                spare = lengths[gantt] - max(minimums[gantt], theme.px(160))
                moved = max(0, min(need, spare))
                lengths[manage] += moved
                lengths[gantt] -= moved
        all_open = all(self._visible(key) for key in self._keys(node))
        if all_open and total > sum(base_sizes):
            self._open_ratios[path] = [length/total for length in lengths]
            if saved and legacy:
                self.sizes[path] = self._open_ratios[path]
                self.legacy_size_paths.discard(path)
        if horizontal and temporary is None and self.workspace_width and self._visible("workspace"):
            lengths = self._fit_workspace(children, lengths, base_sizes, fixed)
        cursor = x if horizontal else y
        for index, (child, length) in enumerate(zip(children, lengths)):
            rect = (cursor, y, length, height) if horizontal else (x, cursor, width, length)
            self._divide(child, f"{path}/{index}", *rect)
            cursor += length
            if index < len(children)-1:
                rect = (cursor, y, grip, height) if horizontal else (x, cursor, width, grip)
                also_locked = self.locked.intersection(self._keys(child) + self._keys(children[index+1]))
                enabled = not (fixed[index] or fixed[index+1] or also_locked)
                self.dividers.append((rect, horizontal, path, index, lengths, base_sizes, fixed, children, enabled))
                cursor += grip

    def reflow(self):
        if not hasattr(self.view, "timeline"):
            return
        self.locations.clear()
        self.dividers.clear()
        width = max(1, self.table.winfo_width() - self.view.sheet_scrollbar.winfo_reqwidth())
        height = max(1, self.table.winfo_height())
        self._divide(self.active_tab or self.maximized or self.layout, "", 0, 0, width, height)
        for key in self.titles:
            host, rail = self.hosts[key], self.rails[key]
            rect = self.locations.get(key)
            if rect and self._visible(key):
                self._place(host, rect)
                rail.place_forget()
            else:
                if key not in self.detached:
                    host.place_forget()
                if rect:
                    x, y, w, h = rect
                    rail.configure(text="↗" if key in self.tabbed else "+")
                    self._place(rail, (x, y, min(w, theme.px(25)), min(h, theme.px(25))))
                else:
                    rail.place_forget()
            self._update_buttons(key)
        for index, splitter in enumerate(self.splitters):
            if index >= len(self.dividers):
                splitter.place_forget()
                continue
            rect, horizontal, _, _, _, _, _, _, enabled = self.dividers[index]
            self._place(splitter, rect)
            splitter.configure(bg=theme.COLORS["line"],
                               cursor=("sb_h_double_arrow" if horizontal else "sb_v_double_arrow") if enabled else "")
        self.view.sheet_scrollbar.place(relx=1, x=0, y=theme.px(26), anchor="ne", relheight=1, height=-theme.px(26))
        self.view._queue_cell_outline()
        self.view.timeline.redraw()

    @staticmethod
    def _place(widget, rect):
        x, y, width, height = rect
        widget.place(x=x, y=y, width=max(1, width), height=max(1, height))

    def set_workspace_needed(self, needed, *, reveal=False):
        self.workspace_needed = needed
        if reveal:
            self.minimized.discard("workspace")
            if self.active_tab is not None or "workspace" in self.tabbed:
                self._select_tab("workspace" if "workspace" in self.tabbed else None)
            if self.maximized and self.maximized != "workspace":
                self.maximized = None
        self.reflow()

    def _update_buttons(self, key):
        buttons = self.buttons[key]
        locked = key in self.locked
        detached = key in self.detached
        buttons["lock"].configure(image=self.icons["lock" if locked else "unlock"])
        buttons["detach"].configure(image=self.icons["dock" if detached else "detach"])
        buttons["tab"].configure(image=self.icons["dock" if key in self.tabbed else "tab"])
        zoomed = self.table.tk.call("wm", "state", self.hosts[key]) == "zoomed" if detached else self.maximized == key
        buttons["maximize"].configure(image=self.icons["restore" if zoomed else "maximize"])
        for name in ("minimize", "detach", "maximize", "tab"):
            buttons[name].state(["disabled"] if locked or (key in self.tabbed and name in ("minimize", "maximize"))
                                else ["!disabled"])

    def toggle_lock(self, key):
        if key in self.locked:
            self.locked.remove(key)
        else:
            self.locked.add(key)
        if key in self.detached:
            resizable = int(key not in self.locked)
            self.table.tk.call("wm", "resizable", self.hosts[key], resizable, resizable)
        self.reflow()

    def set_workspace_content(self, panel, width):
        if panel is not self.workspace_content:
            self.workspace_content = panel
            self.workspace_sizes.clear()
        self.workspace_width = width
        self.reflow()

    def _fit_workspace(self, children, lengths, minimums, fixed):
        keys = [self._keys(child) for child in children]
        index = next((i for i, group in enumerate(keys) if "workspace" in group), None)
        if index is None or self.locked.intersection(keys[index]):
            return lengths
        companions = {"items": 200, "management": 120, "gantt": 160}
        target = max([self.workspace_width] + [
            self._width(key) for key in keys[index] if key != "workspace" and self._visible(key)
        ])
        others = [i for i in range(len(children)) if i != index]
        limits = []
        for i in others:
            floor = max([minimums[i]] + [
                theme.px(companions[key]) for key in keys[i] if key in companions and self._visible(key)
            ])
            locked = fixed[i] or self.locked.intersection(keys[i])
            limits.append(lengths[i] if locked else min(lengths[i], floor))
        total = sum(lengths)
        width = min(max(target, minimums[index]), total - sum(limits))
        if width == lengths[index]:
            return lengths
        weights = [lengths[i] for i in others]
        compact = [fixed[i] or bool(self.locked.intersection(keys[i])) for i in others]
        if all(compact):
            return lengths
        resized = self._allocate_ratios(total - width, limits, weights, compact)
        resized.insert(index, width)
        return resized

    def minimize(self, key):
        if key in self.locked:
            return
        if key in self.detached:
            self._dock(key)
        self.minimized.add(key)
        if self.maximized == key:
            self.maximized = None
        self.reflow()

    def expand(self, key):
        if key in self.tabbed:
            self._select_tab(key)
            self.reflow()
            return
        if key in self.detached:
            self.table.tk.call("wm", "deiconify", self.hosts[key])
            self.hosts[key].lift()
            return
        self.minimized.discard(key)
        if key == "workspace":
            self.workspace_open = True
            self.view._sync_detail_panel(self.view.tree.selection())
        self.reflow()

    def toggle_maximize(self, key):
        if key in self.locked:
            return
        if key in self.detached:
            host = self.hosts[key]
            zoomed = self.table.tk.call("wm", "state", host) == "zoomed"
            self.table.tk.call("wm", "state", host, "normal" if zoomed else "zoomed")
            self._update_buttons(key)
        else:
            self.maximized = None if self.maximized == key else key
            self.reflow()

    def toggle_detach(self, key):
        if key in self.locked:
            return
        if key in self.detached:
            self._dock(key)
            self.reflow()
            return
        if key in self.tabbed:
            self._remove_tab(key)
        host = self.hosts[key]
        width = max(theme.px(320), host.winfo_width())
        height = max(theme.px(250), host.winfo_height())
        self.maximized = None
        host.place_forget()
        tk_call = self.table.tk.call
        tk_call("wm", "manage", host)
        self.detached.add(key)
        tk_call("wm", "title", host, f"WBSHub — {self.titles[key]}")
        tk_call("wm", "geometry", host, f"{width}x{height}")
        tk_call("wm", "minsize", host, theme.px(185), theme.px(140))
        tk_call("wm", "protocol", host, "WM_DELETE_WINDOW", host.register(lambda: self.toggle_detach(key)))
        if key != "workspace":
            if key not in self.popup_scrollbars:
                self.popup_scrollbars[key] = ttk.Scrollbar(host, orient="vertical", command=self.view._sheet_yview)
            scrollbar = self.popup_scrollbars[key]
            scrollbar.set(*self.view.tree.yview())
            scrollbar.place(relx=1, y=theme.px(26), anchor="ne", relheight=1, height=-theme.px(26))
            scrollbar.lift()
        tk_call("wm", "deiconify", host)
        self.reflow()

    def _add_tab(self, key):
        page = self.tabbed[key] = ttk.Frame(self.tabs)
        self.tabs.add(page, text=self.titles[key])
        if len(self.tabbed) == 1:
            self.tabs.pack(side="top", fill="x", before=self.table)

    def _select_tab(self, key):
        self.active_tab = key
        self.tabs.select(self.tabbed.get(key, self.tab_layout))

    def _remove_tab(self, key):
        if self.active_tab == key:
            self._select_tab(None)
        page = self.tabbed.pop(key)
        self.tabs.forget(page)
        page.destroy()
        if not self.tabbed:
            self.tabs.pack_forget()

    def _tab_changed(self, _event=None):
        selected = self.tabs.select()
        key = next((key for key, page in self.tabbed.items() if str(page) == selected), None)
        if key != self.active_tab:
            self.active_tab = key
            self.reflow()
            self.view._save_view_settings()

    def toggle_tab(self, key):
        if key in self.locked:
            return
        if key in self.tabbed:
            self._remove_tab(key)
        else:
            if key in self.detached:
                self._dock(key)
            self.minimized.discard(key)
            self._add_tab(key)
            self._select_tab(key)
        self.maximized = None
        self.reflow()
        self.view._save_view_settings()

    def _dock(self, key):
        host = self.hosts[key]
        host.update_idletasks()
        command = self.table.tk.call("wm", "protocol", host, "WM_DELETE_WINDOW")
        self.table.tk.call("wm", "forget", host)
        if command:
            host.deletecommand(command)
        if key in self.popup_scrollbars:
            self.popup_scrollbars[key].place_forget()
        self.detached.remove(key)

    def _start_resize(self, event, index):
        if index >= len(self.dividers):
            return
        _, horizontal, path, index, sizes, minimums, compact, children, enabled = self.dividers[index]
        if enabled:
            origin = event.x_root if horizontal else event.y_root
            self._resize = horizontal, path, index, sizes, minimums, compact, children, origin

    def _resize_panes(self, event):
        if not self._resize:
            return
        horizontal, path, index, sizes, minimums, compact, children, origin = self._resize
        if sum(sizes) <= sum(minimums):
            return
        position = event.x_root if horizontal else event.y_root
        updated = sizes.copy()
        delta = max(minimums[index]-sizes[index], min(sizes[index+1]-minimums[index+1], position-origin))
        updated[index] += delta
        updated[index+1] -= delta
        temporary = horizontal and self.workspace_content is not None
        previous = self.workspace_sizes.get(path) if temporary else self.sizes.get(path)
        if not temporary and path in self.legacy_size_paths:
            previous = self._open_ratios.get(path)
        previous = previous or self._open_ratios.get(path)
        if not previous:
            nominal = [(self._width(child) if horizontal else sum(sizes)/len(sizes)) if fixed else size
                       for child, size, fixed in zip(children, sizes, compact)]
            previous = [size/sum(nominal) for size in nominal]
        visible_length = sum(length for length, fixed in zip(updated, compact) if not fixed)
        visible_share = 1 - sum(ratio for ratio, fixed in zip(previous, compact) if fixed)
        destination = self.workspace_sizes if temporary else self.sizes
        destination[path] = [ratio if fixed else visible_share*length/visible_length
                             for length, ratio, fixed in zip(updated, previous, compact)]
        if not temporary:
            self.legacy_size_paths.discard(path)
        self.reflow()

    def _end_resize(self, _event):
        if self._resize:
            self.view._save_view_settings()
        self._resize = None

    def apply_preset(self, key):
        label, layout = self.presets[key]
        for pane in tuple(self.detached):
            self.table.tk.call("wm", "resizable", self.hosts[pane], 1, 1)
            self._dock(pane)
        for pane in tuple(self.tabbed):
            self._remove_tab(pane)
        self.layout = layout
        self.sizes.clear()
        self.legacy_size_paths.clear()
        self._open_ratios.clear()
        self.workspace_sizes.clear()
        self.locked.clear()
        self.minimized.clear()
        self.maximized = None
        self.workspace_open = key != "standard"
        self._resize = None
        if self.arranging.get():
            self.arranging.set(False)
            self.toggle_arranging()
        self.view._sync_detail_panel(self.view.tree.selection())
        self.reflow()
        self.view._save_view_settings()
        self.view.app.toast(f"レイアウトを「{label}」に変更しました。", "success")

    def reset_layout(self):
        self.apply_preset("standard")

    def toggle_arranging(self):
        if self.arranging.get() and self.active_tab is not None:
            self._select_tab(None)
            self.reflow()
        self._drag = None
        self.drop_indicator.place_forget()
        self._highlight(None)
        for label in self.headings.values():
            label.configure(cursor="fleur" if self.arranging.get() else "")
        self.view.app.toast("見出しをドラッグして枠を並べ替え" if self.arranging.get() else "レイアウト変更を終了")

    def _start_move(self, _event, key):
        if self.arranging.get() and not self.maximized and key not in self.locked and self._visible(key):
            self._drag = key

    def _destination(self, x, y):
        if self._drag is None:
            return None
        origin = self.order.index(self._drag)
        x -= self.table.winfo_rootx()
        y -= self.table.winfo_rooty()
        for index, key in enumerate(self.order):
            left, top, width, height = self.locations.get(key, (0, 0, 0, 0))
            if left <= x < left+width and top <= y < top+height:
                first, last = sorted((origin, index))
                if key != self._drag and not (self.locked | self.detached).intersection(self.order[first:last+1]):
                    if left+.23*width <= x < left+.77*width:
                        if y >= top+.72*height:
                            return key, "v", False
                        if y < top+.24*height:
                            return key, "v", True
                    return key, "h", x < left+width/2
        return None

    def _highlight(self, key):
        for name, label in self.headings.items():
            label.configure(bg=theme.COLORS["accent_soft" if name == key else "slate_soft"])

    def _move(self, event):
        destination = self._destination(event.x_root, event.y_root)
        self.drop_indicator.place_forget()
        self._highlight(destination[0] if destination else None)
        if destination:
            key, axis, before = destination
            x, y, width, height = self.locations[key]
            size = theme.px(4)
            if axis == "h":
                rect = x if before else x+width-size, y, size, height
            else:
                rect = x, y if before else y+height-size, width, size
            self.drop_indicator.configure(bg=theme.COLORS["accent"])
            self._place(self.drop_indicator, rect)
            self.drop_indicator.lift()

    def _end_move(self, event):
        key, destination = self._drag, self._destination(event.x_root, event.y_root)
        self._drag = None
        self.drop_indicator.place_forget()
        self._highlight(None)
        if key and destination:
            target, axis, before = destination
            self.layout = self._move_node(self.layout, key, target, axis, before)
            self.sizes.clear()
            self.legacy_size_paths.clear()
            self._open_ratios.clear()
            self.workspace_sizes.clear()
            self.reflow()
            self.view._save_view_settings()

    @classmethod
    def _move_node(cls, node, source, target, axis, before):
        if isinstance(node, str):
            if node == source:
                return None
            if node == target:
                return (axis, source, node) if before else (axis, node, source)
            return node
        direction = node[0]
        children = []
        for child in node[1:]:
            moved = cls._move_node(child, source, target, axis, before)
            if isinstance(moved, tuple) and moved[0] == direction:
                children.extend(moved[1:])
            elif moved:
                children.append(moved)
        return (direction, *children) if len(children) > 1 else children[0] if children else None
