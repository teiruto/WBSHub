import tkinter as tk
from tkinter import font
from datetime import timedelta
from calendar import monthrange
from itertools import pairwise

from ... import clock
from ...services import progress
from .. import theme
from ..tooltip import add_tooltip

BAR_TOP = .52
BAR_BOTTOM = .84
CATEGORY_SPAN = .66
LEAD_IN_DAYS = 3
TIMELINE_SCALES = {"day": "日", "week": "週", "month": "月"}
DAY_PIXELS = {"day": 36, "week": 8, "month": 2}
WEEKDAYS_JA = "月火水木金土日"


class WorkTimeline(tk.Canvas):
    """The date columns of the WBS sheet. The tree owns row geometry and selection."""

    def __init__(self, parent, view):
        super().__init__(parent, width=1, height=1, bg=theme.COLORS["white"], highlightthickness=0)
        self.view = view
        self.calendar = {}
        self.ranges = {}
        self.baseline_ranges = {}
        self.initial_position = True
        self.reveal_progress_date = False
        self.center_reference = False
        self.scale_anchor = None
        self.followed_selection = ()
        self.period_anchor = None
        self._period_job = None
        self.recently_completed = set()
        self.completion_scroll_x = None
        self.pending = None
        self.drag = None
        self.row_boxes = {}
        self.date_menu = tk.Menu(self, tearoff=False)
        self.date_picker_menu = tk.Menu(self.date_menu, tearoff=False)
        self.bind("<Configure>", self.redraw)
        self.bind("<Map>", self.redraw)
        self.bind("<MouseWheel>", view._fixed_mousewheel)
        self.bind("<ButtonPress-1>", self.press)
        self.bind("<Motion>", self.hover)
        self.bind("<Leave>", lambda _event: self._set_hover(None))
        self._hover_mode = None
        self.bind("<B1-Motion>", self.motion)
        self.bind("<ButtonRelease-1>", self.release)
        self.bind("<Button-3>", self.show_date_menu)
        self.bind("<Escape>", self.cancel_drag)
        self.bind("<Double-1>", self.open_row)
        add_tooltip(self, lambda: "日表示で編集できます" if self.view.gantt_scale != "day" else "")

    def on_scroll(self, bar):
        def update(first, last):
            bar.set(first, last)
            self.redraw()
        return update

    def redraw(self, _event=None):
        if self.pending is None:
            self.pending = self.after_idle(self.draw)

    def destroy(self):
        for job in (self.pending, self._period_job):
            if job is not None:
                self.after_cancel(job)
        super().destroy()

    @property
    def day_width(self):
        return self.view._sheet_px(DAY_PIXELS[self.view.gantt_scale])

    def x_for(self, day):
        return (day - self.calendar["display_start"]).days * self.day_width

    def day_at(self, x):
        count = (self.calendar["display_end"] - self.calendar["display_start"]).days
        offset = max(0, min(count, int(self.canvasx(x) // self.day_width)))
        return self.calendar["display_start"] + timedelta(days=offset)

    def keep_completed_row(self, key):
        self._expire_completed_rows()
        self.completion_scroll_x = self.canvasx(0)
        self.recently_completed.add(key)

    def _expire_completed_rows(self):
        if self.recently_completed and self.canvasx(0) != self.completion_scroll_x:
            self.recently_completed.clear()

    def period_ids(self, candidates):
        self._expire_completed_rows()
        first, last = self.day_at(0), self.day_at(self.winfo_width()-1)
        completion = {}
        children = {}
        visible = set()
        for item in sorted(self.view.items, key=lambda item: item["depth"], reverse=True):
            key = item["id"]
            child_ids = children.get(key, ())
            status = item.get("wbs_state", item["status"])
            planned_end = self.ranges[key][1]
            active = status == "blocked" or (status == "in_progress" and (planned_end is None or first <= planned_end))
            if child_ids:
                done = all(completion[child][0] for child in child_ids)
                dates = [completion[child][1] for child in child_ids]
                finished = max(dates) if done and all(dates) else None
                show = any(child in visible for child in child_ids)
                if done:
                    show = show or finished is None or first <= finished <= last
                else:
                    show = show or active
            else:
                done = status == "done"
                finished = clock.parse_date(item["actual_end"]) if done else None
                day = finished if done else clock.parse_date(item["planned_start"])
                show = active if status in ("in_progress", "blocked") else day is None or first <= day <= last
            completion[key] = done, finished
            if key in candidates and (show or (done and key in self.recently_completed)):
                visible.add(key)
            if item["parent_id"]:
                children.setdefault(item["parent_id"], []).append(key)
        return visible

    def _draw_date_columns(self, first, last, header, height, reference):
        scale = self.view.gantt_scale
        start, end = self.calendar["display_start"], self.calendar["display_end"]
        colors = theme.COLORS
        day = first
        while day <= last:
            if scale == "day":
                period_start, length = day, 1
                label = f"{day.month}/{day.day}\n{WEEKDAYS_JA[day.weekday()]}"
            elif scale == "week":
                period_start, length = day - timedelta(days=day.weekday()), 7
                label = f"{period_start.month}/{period_start.day}"
            else:
                period_start, length = day.replace(day=1), monthrange(day.year, day.month)[1]
                label = f"{day.year}/{day.month}"
            period_end = period_start + timedelta(days=min(length - 1, (end - period_start).days))
            x1 = self.x_for(max(period_start, start))
            x2 = self.x_for(period_end) + self.day_width
            if scale == "day" and (day.weekday() in self.calendar["weekend_days"] or
                                   day.isoformat() in self.calendar["holidays"]):
                self.create_rectangle(x1, header, x2, height, fill=colors["bg"], outline="")
            self.create_line(x1, header, x1, height, fill=colors["line_soft"], tags=("date_grid",))
            self.create_rectangle(x1, 0, x2, header, fill=colors["slate_soft"], outline=colors["line"])
            self.create_text((x1+x2)/2, header/2, text=label,
                             justify="center",
                             fill=colors["purple"] if scale == "day" and day == reference else colors["text"],
                             font=self.view._sheet_font(theme.FONT_TINY), tags=("date_column",))
            if period_end >= last:
                break
            day = period_end + timedelta(days=1)
        today = clock.today()
        if start <= today <= end:
            x = self.x_for(today)
            self.create_line(x, 0, x, height, fill=colors["red"], dash=(2, 2), tags=("today_line",))
        if start <= reference <= end:
            x = self.x_for(reference) + self.day_width/2
            self.create_line(x, header-4, x, header, fill=colors["purple"], width=2, tags=("reference_marker",))

    def draw(self):
        self.pending = None
        if not self.calendar or not self.winfo_ismapped():
            return
        tree = self.view.tree
        start, end = self.calendar["display_start"], self.calendar["display_end"]
        reference_date = self.view.progress_reference_date
        progress_date = reference_date if self.view.work_mode != "structure" else None
        w = self.day_width
        height = self.winfo_height()
        viewport = self.winfo_width()
        width = (1 + (end - start).days) * w
        center = round(self.x_for(reference_date) + (w-viewport)/2)
        left = min(0, center) if self.center_reference else 0
        right = max(width, center+viewport) if self.center_reference else width
        region = f"{left} 0 {right} {height}"
        if self.cget("scrollregion") != region:
            self.configure(scrollregion=region)
        selection = tree.selection()
        if self.period_anchor and selection != (str(self.period_anchor[0]),):
            self.period_anchor = None
        if viewport > 1:
            if len(selection) == 1 and selection != self.followed_selection and not self.drag:
                dates = self.ranges.get(int(selection[0]))
                if dates and dates[0] and start <= dates[0] <= end:
                    self.xview_moveto((max(0, self.x_for(dates[0]) - LEAD_IN_DAYS*w)-left) / (right-left))
                    self.initial_position = False
            self.followed_selection = selection
            if self.initial_position:
                self.initial_position = False
                # Open on the progress reference date ("now"); fall back to the first scheduled task.
                anchor = reference_date if start <= reference_date <= end else next(
                    (dates[0] for dates in self.ranges.values() if dates[0] and start <= dates[0] <= end), None)
                if anchor:
                    self.xview_moveto((max(0, self.x_for(anchor) - LEAD_IN_DAYS*w)-left) / (right-left))
            if self.scale_anchor is not None:
                anchor = self.x_for(self.scale_anchor) + (w-viewport)/2
                self.xview_moveto((anchor-left) / (right-left))
                self.scale_anchor = None
            if self.reveal_progress_date:
                self.reveal_progress_date = False
                self.xview_moveto((center-left) / (right-left))
        if self._period_rows_due() and self.period_ids(self.view._filtered_ids()) != self.view.rendered_ids:
            # Swap rows once scrolling settles, so the table does not flicker on every scroll step.
            if self._period_job is not None:
                self.after_cancel(self._period_job)
            self._period_job = self.after(self.PERIOD_DELAY_MS, self.apply_period_rows)
        self.delete("all")
        rows, header = self.view._sheet_rows(tree, height)
        self.row_boxes = rows
        colors = theme.COLORS
        first = self.day_at(0)
        last = self.day_at(self.winfo_width())
        self._draw_date_columns(first, last, header, height, reference_date)
        selected = set(selection)
        left_edge = self.canvasx(0)
        right_edge = left_edge + self.winfo_width()
        completed = {key for key in rows if self.view.by_id[key]["wbs_state"] == "done"}
        for key in completed:
            top, row_height = rows[key]
            self.create_rectangle(left_edge, top, right_edge, top+row_height, fill=colors["completed_row"],
                                  outline="", tags=("completed_row_bg",))
        if completed:
            self.tag_raise("date_grid", "completed_row_bg")
            self.tag_raise("today_line")
        preview = self._progress_preview()
        self._show_table_progress(preview)
        label_fonts = {}
        boundaries = []
        nested_categories = {key for key in rows if self.view.by_id[key]["depth"] and
                             self.view._display_cell(key, "name") == "name"}
        open_edges = {edge for key in nested_categories for top, h in (rows[key],) for edge in (top, top+h)}
        for key, (top, h) in rows.items():
            item = self.view.by_id[key]
            row = str(key)
            if not item["depth"] or top not in open_edges:
                boundaries.append((row, top, item["depth"], *self.view._row_boundary(row)))
            category = self.view._display_cell(key, "name") == "name"
            nested_category = key in nested_categories
            if category:
                tint, accent, progress_color = theme.WBS_DEPTH_COLORS[theme.wbs_depth_color_index(item["depth"])]
            else:
                tint, accent = colors["accent_soft"], colors["accent"]
                progress_color = accent
            label_x = left_edge+6
            label_y = top+h*(.5 if category and not nested_category else .25)
            label_at_start = False
            label_over_bar = False
            preview_progress = None
            if top+h not in open_edges:
                self.create_line(left_edge, top+h-1, right_edge, top+h-1, fill=colors["line"], tags=("row_grid",))
            a, b, actual, finished = self.ranges[key]
            baseline = self.baseline_ranges.get(key)
            dragging = self.drag and self.drag["key"] == key and self.drag["moved"]
            if dragging and self.drag["mode"] != "progress":
                a, b = self.drag["preview"]
            if a or b:
                x1, x2 = self.x_for(a or b), self.x_for(b or a)+w
                if x2 > left_edge and x1 < right_edge - 12:
                    label_x = max(left_edge, x1)+6
                    label_at_start = a is not None and x1 >= left_edge
                    label_over_bar = not nested_category and x1 < left_edge and label_x < x2 and item["kind"] != "milestone"
                if category:
                    bar_top, bar_end = top+1, top+h*.78 if baseline else top+h-1
                else:
                    bar_top, bar_end = top+h*BAR_TOP, top+h*BAR_BOTTOM
                if item["kind"] == "milestone":
                    cx, cy, r = x2-w/2, (bar_top+bar_end)/2, min(h*.17, (bar_end-bar_top)/2)
                    self.create_polygon(cx, cy-r, cx+r, cy, cx, cy+r, cx-r, cy, fill=accent)
                elif nested_category:
                    y = top+h*CATEGORY_SPAN
                    thickness = max(1, self.view._sheet_px(1))
                    self.create_line(x1, y, x2, y, fill=accent, width=thickness, tags=("category_span",))
                    fraction = preview.get(key, item["rollup_pct"])/100
                    if fraction:
                        self.create_line(x1, y, x1+(x2-x1)*fraction, y, fill=progress_color,
                                         width=max(2, self.view._sheet_px(3)), tags=("category_progress",))
                    for x in (x1, x2):
                        self.create_line(x, top+h*.48, x, top+h*.86, fill=accent, width=thickness, tags=("category_span_cap",))
                else:
                    self.create_rectangle(x1, bar_top, x2, bar_end, fill=tint, outline=accent,
                                          tags=("category_bar",) if category else ("task_plan",))
                    percent = preview.get(key, item["rollup_pct"])
                    fraction = percent/100
                    if fraction:
                        inset = min(1, (x2-x1)/4)
                        filled_end = x1+inset + (x2-x1-2*inset)*fraction
                        self.create_rectangle(x1+inset, bar_top+1, filled_end, bar_end-1,
                                              fill=progress_color, outline="",
                                              tags=("category_progress",) if category else ("task_progress",))
                    if self.view.gantt_scale == "day" and self.view.work_mode == "progress" and item["is_leaf"]:
                        handle = x1 + (x2-x1)*fraction
                        self.create_line(handle, bar_top-2, handle, bar_end+2, fill=colors["accent_dark"], width=3)
                        if dragging and category:
                            self.create_text(self.canvasx(self.drag["pointer"]), top+h*.80, text=f"{percent}%",
                                             fill=colors["accent_dark"], font=self.view._sheet_font(theme.FONT_BOLD))
                        elif dragging:
                            preview_progress = percent
                    elif self.view.work_mode != "structure" and not item["is_leaf"] and x2-x1 >= 12:
                        self.create_image(x2-8, (bar_top+bar_end)/2, image=self.view.lock_icon)
            if baseline:
                first, last = baseline
                first, last = max(start, first or last), min(end, last or first)
                if first <= last:
                    y = top+h*.86
                    self.create_line(self.x_for(first), y, self.x_for(last)+w, y,
                                     fill=colors["amber"], width=self.view._sheet_px(2), tags=("baseline_plan",))
            if actual or finished:
                self.create_line(self.x_for(actual or finished), top+h*.91, self.x_for(finished or actual)+w,
                                 top+h*.91, fill=accent, width=self.view._sheet_px(2), tags=("task_actual",))
            label = f"{item['code']}  {item['name']}"
            if preview_progress is not None:
                label = f"{preview_progress}%  {label}"
            size = max(7, 10-item["depth"]) if nested_category else 11 if category else 7
            font_key = size, category
            if font_key not in label_fonts:
                style = (theme.FONT_FAMILY, size, "bold" if category else "normal")
                scaled = self.view._sheet_font(style)
                label_font = (scaled[0], max(7 if category else 4, scaled[1]), scaled[2])
                label_fonts[font_key] = label_font, font.Font(root=self, font=label_font)
            label_font, metrics = label_fonts[font_key]
            label_width = max(0, right_edge-label_x-6)
            label = theme.ellipsize(label, label_width, metrics.measure)
            if label and (not category or (label_at_start and not nested_category)):
                half_height = metrics.metrics("linespace") / 2
                label_bg = tint if category else colors["completed_row" if key in completed else "white"]
                self.create_rectangle(label_x-3, label_y-half_height, label_x+metrics.measure(label)+3,
                                      label_y+half_height, fill=label_bg, outline="", tags=("task_label_bg",))
            label_color = accent if category and not label_over_bar else colors["task_text"]
            self.create_text(label_x, label_y, text=label, anchor="w", fill=label_color,
                             font=label_font, tags=("task_label",))
        # Only dependencies touching a selected row are shown.
        for key, (top, h) in rows.items():
            for dependency in self.view.by_id[key].get("predecessors", []):
                pred = dependency["predecessor_id"]
                if pred not in rows or not ({str(pred), str(key)} & selected):
                    continue
                a, b = self.ranges[pred][1], self.ranges[key][0]
                if a and b:
                    py, ph = rows[pred]
                    self.create_line(self.x_for(a)+w, py+ph/2, self.x_for(b), top+h/2,
                                     arrow="last", dash=(3, 2), fill=colors["muted"])
        for _, top, _, color, thickness in boundaries:
            y = top + thickness / 2
            self.create_line(left_edge, y, right_edge, y, fill=color, width=thickness, tags=("group_boundary",))
        if progress_date and start <= progress_date <= end and header < height:
            self._draw_progress_line(rows, progress_date, header, height, preview)
        self.tag_raise("task_label_bg")
        self.tag_raise("task_label")
        thickness = max(2, self.view._sheet_px(2))
        for key, (top, h) in rows.items():
            if str(key) in selected:
                for y in (top, top+h-thickness):
                    self.create_rectangle(left_edge, y, right_edge, y+thickness, fill=colors["accent"], outline="",
                                          tags=("selected_row",))

    def _progress_preview(self):
        drag = self.drag
        if not drag or drag["mode"] != "progress" or not drag["moved"]:
            return {}
        items = self.view.items
        key, percent = drag["key"], drag["percent"]
        if drag.get("preview_percent") != percent or drag.get("preview_items") is not items:
            values = progress.rollup([dict(item, progress_pct=percent) if item["id"] == key else item for item in items])
            preview = {}
            while key in values and key not in preview:
                preview[key] = values[key]
                key = self.view.by_id[key]["parent_id"]
            drag.update(preview_percent=percent, preview_items=items, progress_rollups=preview)
        return drag["progress_rollups"]

    def _show_table_progress(self, values):
        tree = self.view.tree
        for key, percent in values.items():
            row, text = str(key), f"{percent}%"
            if tree.exists(row) and tree.set(row, "progress") != text:
                tree.set(row, "progress", text)
                self.view._queue_cell_outline()

    def _draw_progress_line(self, rows, day, header, height, preview):
        baseline = self.x_for(day) + self.day_width/2
        points = [(baseline, header)]
        for key, (top, h) in rows.items():
            item = self.view.by_id[key]
            category = self.view._display_cell(key, "name") == "name"
            y = top + h * (.5 if category or item["kind"] == "milestone" else (BAR_TOP+BAR_BOTTOM)/2)
            if y < height:
                x = self._progress_point_x(key, item, day, preview)
                points.append((baseline if x is None or abs(x-baseline) <= .5 else x, y))
        points.append((baseline, height))
        self.create_line(*points, fill=theme.COLORS["purple"], width=1,
                         tags=("progress_line",))
        # Keep the diagonal through the date line and color only its late side.
        delayed = []
        segment = []
        for (x1, y1), (x2, y2) in pairwise(points):
            if x1 < baseline <= x2 or x2 < baseline <= x1:
                crossing = (baseline, y1 + (y2-y1) * (baseline-x1) / (x2-x1))
                if x2 < baseline:
                    segment = [crossing, (x2, y2)]
                else:
                    segment.append(crossing)
                    delayed.append(segment)
            elif x2 < baseline:
                segment.append((x2, y2))
        for segment in delayed:
            self.create_line(*segment, fill=theme.COLORS["red"], width=1, tags=("delayed_progress_line",))

    def _progress_point_x(self, key, item, day, preview):
        start, end, _, finished = self.ranges[key]
        if not item["is_leaf"] or not start or not end:
            return None
        percent = preview.get(key, item["rollup_pct"])
        if item.get("wbs_state", item["status"]) == "done" and (key not in preview or percent == 100):
            if not finished or not finished <= day < end:
                return None
            percent = 100
        if not percent and start > day:
            return None
        if item["kind"] == "milestone":
            return self.x_for(end) + self.day_width/2
        return self.x_for(start) + ((end-start).days+1) * self.day_width * percent/100

    PERIOD_DELAY_MS = 250

    def _period_rows_due(self):
        view = self.view
        return (view.work_mode == "progress" and view.period_filter
                and not (self.drag or view._row_drag or view._inline_editor))

    def apply_period_rows(self):
        if self._period_job is not None:
            self.after_cancel(self._period_job)
            self._period_job = None
        if not self._period_rows_due() or not self.winfo_ismapped():
            return
        visible = self.period_ids(self.view._filtered_ids())
        if visible != self.view.rendered_ids:
            self.replace_period_rows(visible, self.view.tree.selection())
            self.redraw()

    def replace_period_rows(self, visible, selection):
        tree = self.view.tree
        before = self.view._visible_item_ids()
        blanks = tree.tag_has("period_padding")
        prefix = sum(row.startswith("period_top_") for row in blanks)
        old_count = len(before) + len(blanks)
        first, last = tree.yview()
        top_index = round(first * old_count) - prefix
        anchor = before[top_index] if 0 <= top_index < len(before) else None
        slot = 0
        page_rows = 0
        selected_key = None
        if len(selection) == 1:
            key = int(selection[0])
            box = tree.bbox(selection[0])
            if key in visible and key in before and box:
                anchor = selected_key = key
                slot = before.index(key) - top_index
                _, y, _, row_height = box
                page_rows = round((last-first) * old_count) if last-first < 1 else (
                    tree.winfo_height() - (y-slot*row_height)) // row_height
                if self.period_anchor:
                    previous_key, previous_slot, previous_first = self.period_anchor
                    if key == previous_key and first == previous_first:
                        slot = previous_slot
        self.view._render(visible)
        after = self.view._visible_item_ids()
        self.period_anchor = None
        if after:
            top = after.index(anchor) - slot if anchor in after else min(top_index, len(after)-1)
            above = max(0, -top) if selected_key in after else 0
            top = max(0, top + above)
            below = max(0, top + page_rows - len(after) - above)
            for pane in (tree, self.view.fixed_tree):
                for i in range(above):
                    pane.insert("", i, iid=f"period_top_{i}", tags=("period_padding",))
                for i in range(below):
                    pane.insert("", "end", iid=f"period_bottom_{i}", tags=("period_padding",))
            tree.yview_moveto(top / (len(after) + above + below))
            if selected_key in after:
                self.period_anchor = (selected_key, slot, tree.yview()[0])
        self.view._update_active_cell_hint()

    def show_date_menu(self, event):
        mode = self.view.work_mode
        if mode not in ("structure", "progress") or self.view.gantt_scale != "day" or not self.calendar:
            return
        if not 0 <= self.canvasx(event.x) < self.x_for(self.calendar["display_end"]) + self.day_width:
            return
        row = self._row_at(event.y)
        item = self.view.by_id.get(int(row)) if row.isdigit() else None
        if not item or not item["is_leaf"]:
            return
        day = self.day_at(event.x)
        self._select_row(row)
        menu = self.date_menu
        menu.delete(0, "end")
        menu.add_command(label=clock.human_date(day), state="disabled")
        menu.add_separator()
        if mode == "structure":
            start, end = self.ranges[item["id"]][:2]
            expected = start, end
            start_label = "計画開始"
            if start:
                start_label = "計画開始解除（完了も解除）" if end else "計画開始解除"
            menu.add_command(
                label=start_label,
                command=lambda: self.view._set_gantt_plan_dates(item["id"], expected, None if start else day, None),
            )
            menu.add_command(
                label="計画完了解除" if end else "計画完了",
                state="normal" if start else "disabled",
                command=lambda: self.view._set_gantt_plan_dates(item["id"], expected, start, None if end else day),
            )
            picker_fields = (("planned_start", "計画開始日", True), ("planned_end", "計画完了日", bool(start)))
        else:
            for field, label in (("actual_start", "開始"), ("actual_end", "完了")):
                recorded = bool(item[field])
                value = None if recorded else day.isoformat()
                menu.add_command(
                    label=label + ("解除" if recorded else ""),
                    command=lambda field=field, value=value: self.view._set_actual_date(item, field, value),
                )
            picker_fields = (("actual_start", "実績開始日", True), ("actual_end", "実績完了日", True))
        self.date_picker_menu.delete(0, "end")
        for field, label, available in picker_fields:
            self.date_picker_menu.add_command(
                label=label, state="normal" if available else "disabled",
                command=lambda chosen=field: self.view._pick_task_date(item, chosen, day),
            )
        menu.add_separator()
        menu.add_cascade(label="カレンダーから日付を選ぶ", menu=self.date_picker_menu)
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
        return "break"

    def _select_row(self, row):
        # Keep the dates under the pointer stable when selecting from the timeline.
        self.followed_selection = (row,)
        self.view.tree.selection_set(row)
        self.view.tree.focus(row)
        self.view._selection_mode = "rows"
        self.view._cell_anchor = self.view._cell_end = None
        self.focus_set()

    def _row_at(self, y):
        return next((str(key) for key, (top, height) in self.row_boxes.items() if top <= y < top + height), "")

    HOVER = {
        "progress": ("sb_h_double_arrow", "左右にドラッグして進捗率を変更"),
        "start": ("sb_h_double_arrow", "ドラッグで開始日を変更"),
        "end": ("sb_h_double_arrow", "ドラッグで完了日を変更"),
        "move": ("fleur", "ドラッグで期間を移動"),
        "create": ("crosshair", "ドラッグで計画期間を設定"),
    }

    def hover_mode(self, event):
        """What a press at this point would start, mirroring press(), without changing anything."""
        view = self.view
        if self.drag or not self.calendar or view.gantt_scale != "day":
            return None
        row = self._row_at(event.y)
        if not row.isdigit() or int(row) not in view.by_id:
            return None
        key = int(row)
        item = view.by_id[key]
        if view.work_mode == "progress" and item["is_leaf"] and item["kind"] != "milestone":
            a, b, _, _ = self.ranges.get(key, (None, None, None, None))
            top, h = self.row_boxes[key]
            category = view._display_cell(key, "name") == "name"
            hit_top, hit_bottom = (top, top+h) if category else (top+h*BAR_TOP-2, top+h*BAR_BOTTOM+2)
            if (a or b) and hit_top <= event.y <= hit_bottom:
                left, right = self.x_for(a or b), self.x_for(b or a)+self.day_width
                if left-2 <= self.canvasx(event.x) <= right+2:
                    return "progress"
            return None
        if (view.work_mode != "structure" or not item["is_leaf"]
                or not 0 <= self.canvasx(event.x) < self.x_for(self.calendar["display_end"]) + self.day_width):
            return None
        day = self.day_at(event.x)
        a, b = (clock.parse_date(item[k]) for k in ("planned_start", "planned_end"))
        if a and b:
            if not a <= day <= b:
                return None
            return "end" if day == b else "start" if day == a else "move"
        return "create"

    def hover(self, event):
        self._set_hover(self.hover_mode(event))

    def _set_hover(self, mode):
        if mode == self._hover_mode or self.drag:
            return
        self._hover_mode = mode
        cursor, hint = self.HOVER.get(mode, ("", ""))
        self.configure(cursor=cursor)
        if hint:
            self.view.app.toast(hint)

    def press(self, event):
        if self.drag:
            self.cancel_drag()
        row = self._row_at(event.y)
        if not row.isdigit() or not self.calendar:
            return
        key = int(row)
        self._select_row(row)
        if self.view.gantt_scale != "day":
            return
        item = self.view.by_id[key]
        if self.view.work_mode == "progress" and item["is_leaf"] and item["kind"] != "milestone":
            a, b, _, _ = self.ranges[key]
            top, h = self.row_boxes[key]
            category = self.view._display_cell(key, "name") == "name"
            hit_top, hit_bottom = (top, top+h) if category else (top+h*BAR_TOP-2, top+h*BAR_BOTTOM+2)
            if (a or b) and hit_top <= event.y <= hit_bottom:
                left, right = self.x_for(a or b), self.x_for(b or a)+self.day_width
                if left-2 <= self.canvasx(event.x) <= right+2:
                    self.drag = dict(mode="progress", key=key, left=left, right=right, press_x=event.x,
                                     percent=item["progress_pct"], pointer=event.x, moved=False)
            return
        if (self.view.work_mode != "structure" or not item["is_leaf"]
                or not 0 <= self.canvasx(event.x) < self.x_for(self.calendar["display_end"]) + self.day_width):
            return
        day = self.day_at(event.x)
        a, b = (clock.parse_date(item[k]) for k in ("planned_start", "planned_end"))
        if a and b:
            if not a <= day <= b:
                return
            mode = "end" if day == b else "start" if day == a else "move"
        else:
            mode = "create"
        self.drag = dict(key=key, origin=day, press_x=event.x, start=a, end=b, mode=mode, preview=(a,b), moved=False)

    def motion(self, event):
        drag = self.drag
        if not drag:
            return
        if drag["mode"] == "progress":
            ratio = (self.canvasx(event.x)-drag["left"]) / (drag["right"]-drag["left"])
            drag.update(percent=max(0, min(100, round(100*ratio))), pointer=event.x,
                        moved=drag["moved"] or abs(event.x-drag["press_x"]) >= theme.px(3))
            self.redraw()
            return
        day = self.day_at(event.x)
        delta = day - drag["origin"]
        if drag["mode"] == "create":
            dates = sorted((day, drag["origin"]))
        elif drag["mode"] == "end":
            dates = (drag["start"], max(day, drag["start"]))
        elif drag["mode"] == "start":
            dates = (min(day, drag["end"]), drag["end"])
        else:
            dates = (drag["start"]+delta, drag["end"]+delta)
        moved = bool(delta) or (drag["mode"] == "create" and abs(event.x - drag["press_x"]) >= theme.px(5))
        drag.update(preview=dates, moved=moved)
        self.redraw()

    def cancel_drag(self, _event=None):
        if self.drag:
            by_id = self.view.by_id
            self._show_table_progress({key: by_id[key]["rollup_pct"]
                                       for key in self.drag.get("progress_rollups", {}) if key in by_id})
        self.drag = None
        self.redraw()

    def release(self, event):
        self.motion(event)
        drag = self.drag
        self.cancel_drag()
        if drag and drag["mode"] == "progress":
            if drag["moved"]:
                self.view._mouse_progress(drag["key"], drag["percent"])
            return
        if not drag or not drag["moved"] or self.view.work_mode != "structure":
            return
        self.view._set_gantt_plan_dates(drag["key"], (drag["start"], drag["end"]), *drag["preview"])

    def open_row(self, event):
        self.press(event)
        self.cancel_drag()
        row = self._row_at(event.y)
        if row.isdigit() and self.view.work_mode == "progress":
            self.view._update_progress(self.view.by_id[int(row)])
        return "break"
