import os
import io
import csv
import json
import secrets
import stat
import shutil
import tempfile
import unittest
import socket
import threading
import zipfile
import xml.etree.ElementTree as ET
from email.message import EmailMessage
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from types import SimpleNamespace

TEST_HOME = Path(tempfile.mkdtemp(prefix="wbshub-tests-"))
os.environ["WBSHUB_HOME"] = str(TEST_HOME)
os.environ["WBSHUB_DATA_DIR"] = str(TEST_HOME / "data")
os.environ["WBSHUB_DB"] = str(TEST_HOME / "data" / "wbshub.db")
os.environ["WBSHUB_SETTINGS"] = str(TEST_HOME / "data" / "settings.json")
os.environ["WBSHUB_OUTBOX"] = str(TEST_HOME / "data" / "outbox")
os.environ["WBSHUB_REPORTS"] = str(TEST_HOME / "data" / "reports")
os.environ["WBSHUB_BACKUPS"] = str(TEST_HOME / "data" / "backups")

from wbshub import clock, config, db, repository
from wbshub.services import records, wbs_brief, wbs_planning, work_calendar
from wbshub.ui.views import common
from wbshub.ui.views.wbs import WBS_SHORTCUTS, WBSView, _autofill_values, _column_filter_matches, _column_filter_value, _deadline_tag, _row_drop_description, _sort_wbs_siblings


def remove_tree(path):
    path = Path(path)
    if not path.exists():
        return

    def onerror(function, failed_path, _exc_info):
        os.chmod(failed_path, stat.S_IWRITE | stat.S_IREAD)
        function(failed_path)

    shutil.rmtree(path, onerror=onerror)



def scroll_gantt_to(window, timeline, day):
    """The Gantt opens on the progress reference date; tests about early tasks scroll back to them first."""
    days = (timeline.calendar["display_end"] - timeline.calendar["display_start"]).days + 1
    left = max(0, timeline.x_for(clock.parse_date(day)) - 3 * timeline.day_width)
    timeline.xview_moveto(left / (timeline.day_width * days))
    window.update()


class WbsHubTestCase(unittest.TestCase):
    def setUp(self):
        remove_tree(config.REPOSITORY_DIR)
        config.ensure_dirs()
        db.reset()
        with db.connect() as conn:
            self.project_id = wbs_brief.create_project(conn, "テスト用プロジェクト", tasks=wbs_brief.parse_tasks(
                "1 | 設計\n1.1 | 画面\n2 | 実装"))["id"]

    @classmethod
    def tearDownClass(cls):
        remove_tree(TEST_HOME)

    def test_wbs_demo_shortens_generated_names_and_preserves_user_edits(self):
        from wbshub.services import wbs_demo

        with db.connect() as conn:
            demo = wbs_demo.create_demo_project(conn)
            rows = {row["code"]: row for row in repository.get_work_items(conn, demo["id"])}
            self.assertEqual(len(rows), 1000)
            self.assertEqual(rows["4.1"]["name"], "入出荷機能")
            self.assertEqual(rows["4.1.1"]["name"], "基本設計を読み合わせる")
            self.assertEqual(rows["4.9.10"]["name"], "実装着手承認")
            edited_name = "入出荷機能　例外を追記する"
            legacy_name = "入出荷機能　基本設計を読み合わせる"
            conn.executemany("UPDATE work_items SET name=? WHERE id=?", [
                (legacy_name, rows["4.1.1"]["id"]), (edited_name, rows["4.1.2"]["id"]),
            ])
            other = wbs_brief.create_project(conn, wbs_demo.PROJECT_NAME, "独自の計画", wbs_brief.parse_tasks(
                f"4 | 詳細設計・開発準備\n4.1 | 入出荷機能\n4.1.1 | {legacy_name}"))
            wbs_demo.shorten_existing_demo_task_names(conn)
            wbs_demo.shorten_existing_demo_task_names(conn)
            current = {row["code"]: row for row in repository.get_work_items(conn, demo["id"])}
            self.assertEqual(current["4.1.1"]["name"], rows["4.1.1"]["name"])
            self.assertEqual(current["4.1.2"]["name"], edited_name)
            self.assertEqual(current["4.1.1"]["planned_start"], rows["4.1.1"]["planned_start"])
            self.assertEqual(repository.get_work_items(conn, other["id"])[-1]["name"], legacy_name)

    def test_baseline_overlay_defaults_to_latest_and_can_select_an_earlier_plan(self):
        import tkinter as tk
        from tkinter import ttk
        from wbshub.ui.wbs_app import WBSHubApp

        with db.connect() as conn:
            project = wbs_brief.create_project(conn, "基準の表示", tasks=wbs_brief.parse_tasks(
                "1 | 作業 | | 2026-10-01 | 2026-10-02",
            ))
            project_id = project["id"]
            work_calendar.save_calendar(conn, project_id, [5, 6], "2026-10-01", "2026-11-01", [])
            wbs_planning.capture_baseline(conn, project_id, name="最初の計画")
            conn.execute("UPDATE work_items SET planned_start='2026-10-05',planned_end='2026-10-06' WHERE project_id=?",
                         (project_id,))
            wbs_planning.capture_baseline(conn, project_id, name="二回目の計画")
            conn.execute("UPDATE work_items SET planned_start='2026-10-08',planned_end='2026-10-09' WHERE project_id=?",
                         (project_id,))
        root = tk.Tk()
        self.addCleanup(root.destroy)
        hub = WBSHubApp(root, project)
        view = hub.view
        root.update()
        timeline = view.timeline
        button = next(widget for child in view.action_bar.winfo_children() for widget in child.winfo_children()
                      if isinstance(widget, ttk.Menubutton) and widget.cget("text") == "表示")
        menu = button.nametowidget(str(button.cget("menu")))

        def assert_baseline(first, last):
            root.update()
            mark, = timeline.find_withtag("baseline_plan")
            coords = timeline.coords(mark)
            self.assertEqual(coords[0::2], [timeline.x_for(clock.parse_date(first)),
                                           timeline.x_for(clock.parse_date(last)) + timeline.day_width])
            bar, = timeline.find_withtag("category_bar")
            self.assertGreater(coords[1], timeline.coords(bar)[3])
            self.assertTrue(view.baseline_legend.winfo_ismapped())

        self.assertFalse(timeline.find_withtag("baseline_plan"))
        menu.invoke("基準計画を表示")
        assert_baseline("2026-10-05", "2026-10-06")
        menu.invoke("表示する基準計画を選ぶ…")
        dialog = view._workspace_forms[-1][0]
        choice = next(widget for widget in dialog.content.winfo_children() if isinstance(widget, ttk.Combobox))
        choice.current(2)
        apply = next(widget for widget in dialog.footer.winfo_children() if widget.cget("text") == "表示する")
        apply.invoke()
        assert_baseline("2026-10-01", "2026-10-02")
        menu.invoke("基準計画を表示")
        root.update()
        self.assertFalse(timeline.find_withtag("baseline_plan"))
        menu.invoke("基準計画を表示")
        hub._open_project(project)
        view, timeline = hub.view, hub.view.timeline
        assert_baseline("2026-10-01", "2026-10-02")

    def test_print_export_uses_visible_rows_and_opens_a3_html(self):
        import tkinter as tk
        from tkinter import ttk
        from wbshub.ui.views import wbs
        from wbshub.ui.wbs_app import WBSHubApp

        with db.connect() as conn:
            project = wbs_brief.create_project(conn, "印刷 <計画>", tasks=wbs_brief.parse_tasks(
                "1 | 出す <作業> & 確認 | 佐藤 | 2026-10-01 | 2026-10-02\n"
                "2 | 隠す作業 | | 2026-10-05 | 2026-10-06",
            ))
        root = tk.Tk()
        self.addCleanup(root.destroy)
        view = WBSHubApp(root, project).view
        view.search_var.set("出す")
        root.update()
        button = next(widget for child in view.action_bar.winfo_children() for widget in child.winfo_children()
                      if isinstance(widget, ttk.Menubutton) and widget.cget("text") == "ファイル")
        menu = button.nametowidget(str(button.cget("menu")))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "印刷.html"
            with (patch.object(wbs.filedialog, "asksaveasfilename", return_value=str(path)),
                  patch.object(wbs.webbrowser, "open", return_value=True) as open_browser):
                menu.invoke("印刷用に出力…")
            open_browser.assert_called_once_with(path.resolve().as_uri())
            page = path.read_text(encoding="utf8")
        self.assertIn("@page { size: A3 landscape;", page)
        self.assertIn("table-header-group", page)
        self.assertIn("break-inside: avoid", page)
        self.assertIn("印刷 &lt;計画&gt;", page)
        self.assertIn("出す &lt;作業&gt; &amp; 確認", page)
        self.assertIn("<td>佐藤</td>", page)
        self.assertIn("<td>2026/10/01</td>", page)
        self.assertIn('class="bar"', page)
        self.assertNotIn("隠す作業", page)

    def test_gantt_scales_share_date_positions_and_store_each_project_setting(self):
        import tkinter as tk
        from tkinter import ttk
        from wbshub.ui.wbs_app import WBSHubApp

        today, reference = map(clock.parse_date, ("2026-10-02", "2026-10-06"))
        with db.connect() as conn:
            project = wbs_brief.create_project(conn, "表示単位", tasks=wbs_brief.parse_tasks(
                "1 | 作業 | | 2026-10-01 | 2026-10-12",
            ))
            work_calendar.save_calendar(conn, project["id"], [5, 6], "2026-10-01", "2027-03-31", [])
            other = repository.get_project_by_id(conn, self.project_id)
        root = tk.Tk()
        self.addCleanup(root.destroy)
        with patch.object(clock, "today", return_value=today):
            hub = WBSHubApp(root, project)
            view = hub.view
            view.period_filter = False
            view.mode_choice.set("progress")
            view._switch_mode()
            hub._set_progress_date(reference)
            root.update()
            timeline = view.timeline
            display_button = next(widget for child in view.action_bar.winfo_children() for widget in child.winfo_children()
                                  if isinstance(widget, ttk.Menubutton) and widget.cget("text") == "表示")
            display = display_button.nametowidget(str(display_button.cget("menu")))
            scales = display.nametowidget(str(display.entrycget("ガントの表示単位", "menu")))

            def assert_markers():
                today_line, = timeline.find_withtag("today_line")
                marker, = timeline.find_withtag("reference_marker")
                progress_line, = timeline.find_withtag("progress_line")
                self.assertAlmostEqual(timeline.coords(today_line)[0], timeline.x_for(today))
                x = timeline.x_for(reference) + timeline.day_width / 2
                self.assertAlmostEqual(timeline.coords(marker)[0], x)
                self.assertAlmostEqual(timeline.coords(progress_line)[0], x)

            assert_markers()
            scroll_gantt_to(root, timeline, today)
            daily_labels = [timeline.itemcget(key, "text") for key in timeline.find_withtag("date_column")]
            self.assertIn("10/2\n金", daily_labels)
            self.assertIn("10/3\n土", daily_labels)
            self.assertIn("10/4\n日", daily_labels)
            self.assertIn("10/6\n火", daily_labels)
            widths = [timeline.day_width]
            for label, scale, menu in (("週", "week", view.gantt_scale_menu), ("月", "month", scales)):
                menu.invoke(label)
                root.update()
                self.assertEqual(view.gantt_scale, scale)
                self.assertEqual(view.gantt_scale_label.get(), label)
                self.assertEqual(timeline._tooltip.current_text(), "日表示で編集できます")
                self.assertLess(timeline.day_width, widths[-1])
                self.assertTrue(all("\n" not in timeline.itemcget(key, "text") for key in timeline.find_withtag("date_column")))
                widths.append(timeline.day_width)
                assert_markers()
                row, = view.items
                top, height = timeline.row_boxes[row["id"]]
                timeline.press(SimpleNamespace(x=10, y=top + height // 2))
                self.assertIsNone(timeline.drag)
            self.assertIn("2026/10", [timeline.itemcget(key, "text") for key in timeline.find_withtag("date_column")])
            hub._open_project(other)
            self.assertEqual(hub.view.gantt_scale, "day")
            hub._open_project(project)
            self.assertEqual(hub.view.gantt_scale, "month")

    def test_successor_shift_previews_four_dependencies_and_undoes_as_one(self):
        import tkinter as tk
        from tkinter import ttk
        from wbshub.ui.wbs_app import WBSHubApp

        with db.connect() as conn:
            project = wbs_brief.create_project(conn, "後続の日程調整", tasks=wbs_brief.parse_tasks(
                "1 | 前提 | | 2026-10-01 | 2026-10-02\n2 | 後続グループ\n"
                "2.1 | FS後続 | | 2026-10-01 | 2026-10-02 | 1\n"
                "2.2 | SS後続 | | 2026-10-01 | 2026-10-02 | 2.1\n"
                "2.3 | FF後続 | | 2026-10-01 | 2026-10-02 | 2.2\n"
                "2.4 | SF後続 | | 2026-10-02 | 2026-10-02 | 2.3\n"
                "3 | 対象外 | | 2026-10-02 | 2026-10-02\n",
            ))
            project_id = project["id"]
            keys = {row["code"]: row["id"] for row in repository.get_work_items(conn, project_id)}
            for code, kind, lag in (("2.1", "FS", 1), ("2.2", "SS", 2), ("2.3", "FF", 1), ("2.4", "SF", -1)):
                conn.execute("UPDATE work_item_dependencies SET dependency_type=?,lag_days=? WHERE successor_id=?",
                             (kind, lag, keys[code]))
            work_calendar.save_calendar(conn, project_id, [5, 6], "2026-10-01", "2026-11-01",
                                        [{"date": "2026-10-05", "name": "休み"}])
        root = tk.Tk()
        self.addCleanup(root.destroy)
        hub = WBSHubApp(root, project)
        view = hub.view
        root.update()
        self.assertEqual(view.mode_choice.get(), "structure")

        def dates(code):
            row = view.by_id[keys[code]]
            return (row["planned_start"], row["planned_end"], row["planned_duration"])

        original = {code: dates(code) for code in keys}
        expected = {
            "2.1": ("2026-10-06", "2026-10-07", 2), "2.2": ("2026-10-08", "2026-10-09", 2),
            "2.3": ("2026-10-09", "2026-10-12", 2), "2.4": ("2026-10-08", "2026-10-08", 1),
        }
        button = next(widget for child in view.action_bar.winfo_children() for widget in child.winfo_children()
                      if isinstance(widget, ttk.Menubutton) and widget.cget("text") == "計画・分析")
        menu = button.nametowidget(str(button.cget("menu")))
        menu.invoke("前提に合わせて後続をずらす")
        dialog = view._workspace_forms[-1][0]
        self.assertIn("4 件", dialog.subtitle_label.cget("text"))
        self.assertEqual({code: dates(code) for code in keys}, original)
        apply = next(widget for widget in dialog.footer.winfo_children() if widget.cget("text") == "変更する")
        apply.invoke()
        self.assertEqual({code: dates(code) for code in expected}, expected)
        self.assertEqual(dates("1"), original["1"])
        self.assertEqual(dates("3"), original["3"])
        self.assertEqual(dates("2")[:2], ("2026-10-06", "2026-10-12"))
        with db.connect() as conn:
            self.assertEqual(wbs_planning.analyze_schedule(conn, project_id)["dependency_issues"], [])
        root.update()
        view.tree.focus_force()
        root.update()
        self.assertIs(root.focus_get(), view.tree)
        view.tree.event_generate("<Control-z>")
        root.update()
        self.assertEqual(hub.notice.cget("text"), "操作を取り消しました。")
        self.assertEqual({code: dates(code) for code in keys}, original)

    def test_excel_import_previews_errors_and_appends_a_hierarchy(self):
        import tkinter as tk
        from datetime import date
        from tkinter import ttk
        from wbshub.adapters import xlsx
        from wbshub.ui.views import wbs
        from wbshub.ui.wbs_app import WBSHubApp

        with db.connect() as conn:
            project = repository.get_project_by_id(conn, self.project_id)
        root = tk.Tk()
        self.addCleanup(root.destroy)
        view = WBSHubApp(root, project).view
        root.update()
        start = date(2026, 10, 6)
        serial = (start - date(1899, 12, 30)).days
        headers = ["作業項目", "WBSコード", "担当者", "計画開始", "終了日", "前提"]
        rows = [["調査", 1, "", None, None, None],
                ["聞き取り", "1.1", "佐藤", serial, "2026/10/07", "2"],
                ["集計", "1.2", "佐藤", "2026/10/08", "2026/10/09", "1.1"]]
        btn = next(widget for child in view.action_bar.winfo_children() for widget in child.winfo_children()
                   if isinstance(widget, ttk.Menubutton) and widget.cget("text") == "ファイル")
        menu = btn.nametowidget(str(btn.cget("menu")))

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "作業.xlsx"
            for bad in (True, False):
                path.write_bytes(xlsx.build_xlsx_sheets([
                    {"name": "作業", "headers": headers,
                     "rows": rows + ([["項番なし", "", None, None, None, None]] if bad else [])},
                    {"name": "無視", "headers": ["別のシート"], "rows": [["読み込まない"]]},
                ]))
                with patch.object(wbs.filedialog, "askopenfilename", return_value=str(path)):
                    menu.invoke("Excelから取り込む…")
                dialog = view._workspace_forms[-1][0]
                self.assertEqual(dialog.subtitle_label.cget("text"), f"作業 3 件　エラー {int(bad)} 件")
                apply = next(widget for widget in dialog.footer.winfo_children()
                             if isinstance(widget, ttk.Button) and widget.cget("text") == "追加する")
                self.assertEqual(apply.instate(["disabled"]), bad)
                if bad:
                    dialog.cancel()
                    self.assertEqual(len(view.items), 3)
                else:
                    apply.invoke()
        self.assertEqual(len(view.items), 6)
        by_name = {row["name"]: row for row in view.items}
        parent, child, finish = (by_name[name] for name in ("調査", "聞き取り", "集計"))
        self.assertEqual((parent["code"], child["code"], finish["code"]), ("3", "3.1", "3.2"))
        self.assertEqual(child["parent_id"], parent["id"])
        self.assertEqual(child["planned_start"], start.isoformat())
        self.assertEqual(child["planned_end"], "2026-10-07")
        self.assertEqual(child["owner_member_id"], finish["owner_member_id"])
        self.assertEqual(child["owner_name"], "佐藤")
        self.assertEqual(child["predecessor_codes"], ["2"])
        self.assertEqual(finish["predecessor_codes"], ["3.1"])
        self.assertEqual(xlsx.excel_date(0, True), date(1904, 1, 1))

    def test_project_file_round_trip_through_file_menu(self):
        import tkinter as tk
        from wbshub.services import project_files, wbs_review
        from wbshub.ui import wbs_app

        with db.connect() as conn:
            project = wbs_brief.create_project(conn, "保存テスト", "説明", wbs_brief.parse_tasks(
                "1 | 設計\n1.1 | 画面 | 田中 | 2026-10-02 | 2026-10-05\n"
                "2 | 実装 | 佐藤 | 2026-10-06 | 2026-10-09 | 1.1",
            ))
            project_id = project["id"]
            items = {row["code"]: row for row in repository.get_work_items(conn, project_id)}
            first = items["1.1"]["id"]
            second = items["2"]["id"]
            records.update_work_item(conn, first, None, 40, comment="画面を作成",
                                     actual_dates=("2026-10-01", None))
            conn.execute("UPDATE work_items SET secondary_owner_member_id=? WHERE id=?",
                         (items["2"]["owner_member_id"], first))
            conn.execute("UPDATE work_item_dependencies SET dependency_type='FF',lag_days=2 WHERE successor_id=?", (second,))
            work_calendar.save_calendar(conn, project_id, [4, 5], "2026-10-01", "2026-12-15",
                                        [{"date": "2026-10-12", "name": "休み", "source": "manual"}])
            wbs_planning.capture_baseline(conn, project_id, name="最初の計画")
            conn.execute("UPDATE work_items SET planned_end='2026-10-13' WHERE id=?", (second,))
            wbs_review.record_check(conn, project_id, first, "要確認", True)
        window = tk.Tk()
        self.addCleanup(window.destroy)
        hub = wbs_app.WBSHubApp(window, project)
        window.update()
        view = hub.view
        button = next(widget for child in view.action_bar.winfo_children() for widget in child.winfo_children()
                      if isinstance(widget, tk.ttk.Menubutton) and widget.cget("text") == "ファイル")
        menu = button.nametowidget(str(button.cget("menu")))

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "計画.wbshub"
            with patch.object(wbs_app.filedialog, "asksaveasfilename", return_value=str(path)):
                menu.invoke("プロジェクトをファイルに保存…")
            exported = path.read_text(encoding="utf8")
            with (patch.object(wbs_app.filedialog, "askopenfilename", return_value=str(path)),
                  patch.object(wbs_app, "_show_project_with_progress",
                               side_effect=lambda root, project, app: app._open_project(project))):
                menu.invoke("ファイルから開く…")
        self.assertNotEqual(project_id, hub.project_id)
        with db.connect() as conn:
            self.assertEqual(project_files.export_project(conn, hub.project_id), exported)
            self.assertEqual(project_files.export_project(conn, project_id), exported)
        file_data = json.loads(exported)
        self.assertEqual(file_data["links"][0]["dependency_type"], "FF")
        self.assertEqual(file_data["links"][0]["lag_days"], 2)
        self.assertEqual(file_data["reviews"][0]["observation"], "要確認")
        self.assertEqual(file_data["baselines"][0]["name"], "最初の計画")

        # Reject invalid relationships without keeping a partially imported project.
        file_data["links"][0]["successor_id"] = 9999
        with db.connect() as conn:
            count = conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0]
            with self.assertRaises(ValueError):
                project_files.import_project(conn, json.dumps(file_data))
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0], count)

    def test_schema_preserves_legacy_tables_and_their_linked_records(self):
        with db.connect() as conn:
            tables = {row["name"] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertNotIn("phases", tables)
            self.assertNotIn("deliverables", tables)
            self.assertIn("wbs_reviews", tables)
            item_id = conn.execute(
                "SELECT id FROM work_items WHERE project_id=? AND code='2'", (self.project_id,)
            ).fetchone()["id"]
            # Older PM Hub databases can have this table without a link to WBS.
            conn.execute("CREATE TABLE governance_conditions (id INTEGER PRIMARY KEY)")
            conn.execute("CREATE TABLE deliverables (work_item_id INTEGER, name TEXT NOT NULL)")
            conn.execute("INSERT INTO deliverables VALUES(?, '旧成果物')", (item_id,))
            conn.execute("ALTER TABLE wbs_reviews DROP COLUMN strategy")
            conn.execute("INSERT INTO wbs_reviews(source_id,checked_at,observation,context,needs_action) VALUES(?,?,?,?,?)",
                         (item_id, clock.iso(), "旧確認メモ", "", 1))
        db.init_db()
        with db.connect() as conn:
            self.assertEqual(conn.execute("SELECT name FROM deliverables").fetchone()["name"], "旧成果物")
            review = conn.execute("SELECT observation,strategy FROM wbs_reviews WHERE source_id=?", (item_id,)).fetchone()
            self.assertEqual(tuple(review), ("旧確認メモ", ""))
            self.assertIsNone(records.work_item_record_label(conn, item_id + 1))
            self.assertEqual(records.remove_work_items(conn, self.project_id, [item_id]), (0, 1))
            self.assertEqual(conn.execute("SELECT archived FROM work_items WHERE id=?", (item_id,)).fetchone()[0], 1)

    def test_standalone_wbs_modes_lock_cells_paste_shortcuts_and_history(self):
        from wbshub.ui.wbs_app import WBSHubApp
        import tkinter as tk
        window = tk.Tk()
        self.addCleanup(window.destroy)
        errors = []
        window.report_callback_exception = lambda *error: errors.append(str(error[1]))
        with db.connect() as conn:
            project = dict(conn.execute("SELECT * FROM projects WHERE id=?", (self.project_id,)).fetchone())
            key = records.save_work_item(conn, self.project_id, {"code": "UNDATED", "name": "日付未入力"})["item_id"]
        hub = WBSHubApp(window, project)
        view = hub.view
        window.update()
        item = view.by_id[key]
        self.assertEqual(view.work_mode, "structure")
        self.assertFalse(hasattr(view, "notebook"))
        view.tree.selection_set(str(key))
        window.update()
        editor = view.detail_editor
        self.assertEqual(editor.source["id"], key)
        view.tree.focus_force()
        view.tree.event_generate("<Control-Alt-equal>")
        window.update()
        self.assertEqual(view.zoom, 110)
        view.fixed_tree.event_generate("<Control-MouseWheel>", delta=-120)
        window.update()
        self.assertEqual(view.zoom, 100)
        self.assertTrue(view.fixed_tree.winfo_rootx() < editor.winfo_rootx() < view.tree.winfo_rootx())
        self.assertFalse(hasattr(editor, "remaining_entry"))
        self.assertFalse(hasattr(editor, "owner_combo"))
        editor.name_entry.insert("end", "（変更）")
        another = next(i["id"] for i in view.items if i["id"] != key)
        view.tree.selection_set(str(another))
        window.update()
        view.tree.selection_set(str(key))
        window.update()
        self.assertEqual(view.detail_editor.name_entry.get(), item["name"] + "（変更）")
        view.detail_editor._save()
        window.update()
        item = view.by_id[key]
        self.assertTrue(item["name"].endswith("（変更）"))
        self.assertEqual(window.tk.splitlist(view.tree.heading("progress", "image")), (str(view.lock_icon),))
        self.assertEqual(window.tk.splitlist(view.fixed_tree.heading("name", "image")), (str(view.unlocked_heading_icon),))
        view._begin_cell_edit(key, "#4")
        self.assertIsNone(view._inline_editor)
        view.mode_choice.set("progress")
        view._switch_mode()
        # Do keeps the workspace and shows how to update progress there.
        self.assertTrue(view.detail_panel.winfo_manager())
        self.assertIn("進捗を更新", view.detail_placeholder.cget("text"))
        self.assertEqual(window.tk.splitlist(view.tree.heading("progress", "image")), (str(view.unlocked_heading_icon),))
        self.assertEqual(window.tk.splitlist(view.fixed_tree.heading("name", "image")), (str(view.lock_icon),))
        self.assertIn("locked", view.fixed_tree.item(str(key), "tags"))
        view._begin_cell_edit(key, "#2")
        self.assertIsNone(view._inline_editor)
        with patch.object(view, "_add_tasks_form") as prompt:
            view._insert_quick_row()
            prompt.assert_not_called()
        view._select_cells(key, 1)
        with patch.object(view, "_show_error") as error:
            view._paste_rows(_text="変更禁止")
            error.assert_called_once()
        view._select_cells(key, 2)
        with patch.object(view, "_show_error") as error:
            view._paste_rows(_text="進行中\t45")
            error.assert_called_once()
        view._select_cells(key, 3)
        with patch.object(view, "_show_error") as error:
            view._paste_rows(_text="45")
            error.assert_not_called()
        self.assertEqual(view.by_id[key]["progress_pct"], 45)
        self.assertEqual(view.by_id[key]["name"], item["name"])
        view.mode_choice.set("structure")
        view._switch_mode()
        view._undo()
        self.assertEqual(view.by_id[key]["progress_pct"], 45)
        view.mode_choice.set("progress")
        view._switch_mode()
        view._undo()
        self.assertEqual(view.by_id[key]["progress_pct"], item["progress_pct"])
        self.assertFalse(errors)

    def test_wbs_context_menu_saves_review_memo_and_displays_history(self):
        import tkinter as tk
        from types import SimpleNamespace
        from wbshub.ui.wbs_app import WBSHubApp
        from wbshub.services import wbs_brief, wbs_review

        with db.connect() as conn:
            project = wbs_brief.create_project(conn, "確認メモ", tasks=wbs_brief.parse_tasks("1 | 設計 | 田中"))
        window = tk.Tk()
        self.addCleanup(window.destroy)
        view = WBSHubApp(window, project).view
        window.update()
        item, = view.items
        with db.connect() as conn:
            # Earlier review records remain visible in the same history.
            old = wbs_review.record_check(conn, project["id"], item["id"], "以前の確認", True, "旧記録")
            conn.execute("UPDATE wbs_reviews SET acted_at=? WHERE id=?", (clock.iso(), old))
        iid = str(item["id"])
        x, y, _, height = view.fixed_tree.bbox(iid, "#0")
        event = SimpleNamespace(widget=view.fixed_tree, x=x+2, y=y+height//2, x_root=0, y_root=0)
        with patch.object(tk.Menu, "tk_popup", autospec=True) as popup:
            view._show_row_menu(event)
        menu = popup.call_args.args[0]
        index = next(i for i in range(menu.index("end") + 1)
                     if menu.type(i) == "command" and menu.entrycget(i, "label") == "確認メモを残す")
        menu.invoke(index)
        dialog = view._workspace_forms[-1][0]
        dialog.note.insert("1.0", "レビュー待ち")
        dialog.needs_action.set(True)
        dialog.save()
        window.update()
        with db.connect() as conn:
            memo, legacy = wbs_review.reviews(conn, project["id"], item["id"])
            self.assertEqual((memo["observation"], memo["needs_action"]), ("レビュー待ち", 1))
            self.assertEqual(legacy["id"], old)
        from wbshub.ui.views.wbs import WorkItemDetailDialog
        detail = WorkItemDetailDialog(view, view.app, view.by_id[item["id"]], view)
        history = detail.review_history.get("1.0", "end")
        detail.cancel()
        self.assertIn("対応が必要\nレビュー待ち", history)
        self.assertIn("対応済み\n以前の確認\n旧記録", history)

    def test_wbs_pdca_allows_steps_out_of_order(self):
        import tkinter as tk
        from wbshub.services import wbs_review
        from wbshub.ui.wbs_app import WBSHubApp

        with db.connect() as conn:
            project = wbs_brief.create_project(conn, "PDCA", tasks=wbs_brief.parse_tasks(
                "1 | 設計\n1.1 | 画面 | 田中 | 2026/10/01 | 2026/10/05\n"
                "1.2 | 設計承認 | | 2026/10/09 | 2026/10/09 | 1.1\n"
                "1.3 | 開発準備 | | 2026/10/13 | 2026/10/13 | 1.2"))
            _, legacy, milestone, downstream = repository.get_work_items(conn, project["id"])
            conn.execute("UPDATE work_items SET kind='milestone' WHERE id=?", (milestone["id"],))
            wbs_review.record_check(conn, project["id"], legacy["id"], "既存の対応待ち", True)
        window = tk.Tk()
        self.addCleanup(window.destroy)
        hub = WBSHubApp(window, project)
        view = hub.view
        view.progress_date_rule = "manual"
        view.progress_date = clock.parse_date("2026/10/08")
        def switch(mode):
            view.mode_choice.set(mode)
            view._switch_mode()
            window.update()

        switch("check")
        self.assertFalse(view._field_allowed("name"))
        self.assertFalse(view._field_allowed("actual_end"))
        self.assertFalse(view.period_toggle.winfo_ismapped())
        view._select_operation_rows([legacy["id"]], legacy["id"])
        window.update()
        self.assertEqual(view.review_button.cget("text"), "チェック")
        view.review_button.invoke()
        partial = view._workspace_forms[-1][0]
        self.assertIn("実績はDoで確認", partial.subtitle_label.cget("text"))
        partial.save()
        self.assertFalse(view._workspace_forms)
        with db.connect() as conn:
            snapshot = wbs_review.reviews(conn, project["id"], legacy["id"])[0]
            self.assertEqual((snapshot["strategy"], snapshot["impact_scopes"]), ("", ""))
            self.assertIsNone(snapshot["execution_id"])
        view.review_button.invoke()
        check = view._workspace_forms[-1][0]
        self.assertIn("2026/10/01", check.context)
        self.assertIn("進捗基準日", check.context)
        self.assertIn("開始 7日 ／ 完了 3日", check.context)
        self.assertIn("未完了の後続マイルストーン　1件", check.context)
        self.assertEqual(check.successors.get_children(), (str(milestone["id"]), str(downstream["id"])))
        self.assertEqual(check.successors.set(str(milestone["id"]), "kind"), "マイルストーン")
        self.assertEqual(check.successors.set(str(downstream["id"]), "kind"), "作業")
        check.note.insert("1.0", "設計ルールの見直し")
        for key in ("efficiency", "unblock", "monitor"):
            check.strategy_vars[key].set(True)
        for key in ("successors", "resources"):
            check.impact_vars[key].set(True)
        check.save()
        self.assertFalse(view._workspace_forms)
        with db.connect() as conn:
            review, other, old = wbs_review.reviews(conn, project["id"], legacy["id"], pending=True)
            self.assertEqual(old["observation"], "既存の対応待ち")
            self.assertEqual(review["context"], check.context)
            self.assertEqual(review["strategy"], "efficiency")
            self.assertEqual(other["strategy"], "unblock")
            self.assertEqual(review["review_group"], other["review_group"])
            self.assertEqual(review["impact_scopes"], "successors,resources")

        switch("progress")
        view._select_operation_rows([legacy["id"]], legacy["id"])
        view.confirm_execution_button.invoke()
        switch("structure")
        with db.connect() as conn:
            before = view._snapshot_work_item(conn, legacy["id"])
            view._save_mode_values(conn, dict(before, name="方針確定前の変更"), before)
            self.assertIsNone(wbs_review.current_execution_id(conn, project["id"], legacy["id"]))
        view._insert_wbs_rows(None, ["新規タスク"], "追加")
        child_scope = next(row["id"] for row in view.items if row["name"] == "新規タスク")
        view._insert_wbs_rows(child_scope, ["子タスク"], "追加")
        self.assertTrue(any(row["name"] == "子タスク" and row["parent_id"] == child_scope for row in view.items))

        from wbshub.ui.wbs_review import ActDialog
        action = ActDialog(view, view.by_id[legacy["id"]])
        self.assertEqual(action.table.selection(), (str(review["id"]),))
        self.assertEqual(action.table.set(str(review["id"]), "strategy"), wbs_review.STRATEGIES["efficiency"])
        action.name.insert(0, "ルールを更新する")
        action.day.delete(0, "end")
        action.day.insert(0, "2026/10/09")
        action.save()
        self.assertFalse(view._workspace_forms)
        switch("act")
        view._select_operation_rows([legacy["id"]], legacy["id"])
        view.review_button.invoke()
        policy = view._workspace_forms[-1][0]
        self.assertEqual(policy.table.selection(), (str(review["id"]),))
        policy.save()
        self.assertFalse(view._workspace_forms)
        view._select_operation_rows([downstream["id"]], downstream["id"])
        view.review_button.invoke()
        view._workspace_forms[-1][0].direct_button.invoke()
        direct = view._workspace_forms[-1][0]
        direct.method.set(wbs_review.STRATEGIES["reschedule"])
        direct.save()
        self.assertFalse(view._workspace_forms)
        with db.connect() as conn:
            saved = {row["strategy"]: row for row in wbs_review.reviews(conn, project["id"], legacy["id"])}
            created = view.by_id[saved["efficiency"]["action_id"]]
            self.assertEqual((created["code"], created["parent_id"], created["owner_member_id"]),
                             ("1.4", legacy["parent_id"], legacy["owner_member_id"]))
            self.assertEqual((created["planned_start"], created["planned_end"]), ("2026-10-09", "2026-10-09"))
            self.assertTrue(saved["efficiency"]["approved_at"])
            self.assertEqual(saved["monitor"]["needs_action"], 0)
            direct_review, = wbs_review.reviews(conn, project["id"], downstream["id"])
            self.assertEqual(direct_review["strategy"], "reschedule")
            self.assertTrue(direct_review["approved_at"])
            self.assertIsNone(direct_review["execution_id"])
            with self.assertRaises(ValueError):
                wbs_review.create_action(conn, project["id"], review["id"], "重複", None, "2026/10/09")
            from wbshub.services import project_files
            exported = project_files.export_project(conn, project["id"])
            imported = project_files.import_project(conn, exported)
            restored = next(row for row in wbs_review.reviews(conn, imported["id"]) if row["strategy"] == "efficiency")
            self.assertEqual(restored["action_code"], "1.4")
            self.assertEqual(restored["impact_scopes"], "successors,resources")
            self.assertEqual(restored["approved_at"], saved["efficiency"]["approved_at"])
        hub._open_project(project)
        self.assertEqual(hub.view.work_mode, "act")

    def test_wbs_project_menu_edits_and_deletes_the_current_project(self):
        import tkinter as tk
        from tkinter import ttk
        from wbshub.services import wbs_brief
        from wbshub.ui import theme
        from wbshub.ui.wbs_app import WBSHubApp

        with db.connect() as conn:
            tasks = wbs_brief.parse_tasks("1 | 設計 | 佐藤\n2 | 検証 | 佐藤 | | | 1")
            first = wbs_brief.update_project(conn, self.project_id, "初期名", "元のスコープ")
            second = wbs_brief.create_project(conn, "別のプロジェクト", tasks=tasks)
        window = tk.Tk()
        self.addCleanup(window.destroy)
        theme.apply_theme(window)
        app = WBSHubApp(window, first)
        window.update()
        self.assertEqual([app.project_menu.entrycget(index, "label") for index in range(3)],
                         ["プロジェクトを作成", "プロジェクトを編集", "プロジェクトを削除"])

        app.project_menu.invoke(1)
        editor = app.view._workspace_forms[-1][0]
        name = next(widget for widget in editor.content.winfo_children() if isinstance(widget, ttk.Entry))
        name.delete(0, "end")
        editor.footer.winfo_children()[0].invoke()
        self.assertEqual(app.project_button.cget("text"), "初期名")
        self.assertTrue(editor.status.cget("text"))
        name.insert(0, "変更後")
        editor.footer.winfo_children()[0].invoke()
        self.assertEqual(app.project_button.cget("text"), "変更後")
        self.assertIn("変更後", window.title())
        self.assertIn("変更後", app.project_menu.entrycget(app.project_switch_index, "label"))

        app.project_menu.invoke(2)
        confirmation = app.view._workspace_forms[-1][0]
        self.assertIs(confirmation.master, app.view.detail_panel)
        self.assertIn("変更後", confirmation.subtitle_label.cget("text"))
        confirmation.cancel()
        with db.connect() as conn:
            self.assertEqual(repository.get_project_by_id(conn, first["id"])["name"], "変更後")

        def delete_current():
            app.project_menu.invoke(2)
            confirmation = app.view._workspace_forms[-1][0]
            button = next(widget for widget in confirmation.footer.winfo_children() if widget.cget("text") == "削除する")
            button.invoke()
            window.update()

        delete_current()
        self.assertEqual(app.project_id, second["id"])
        self.assertEqual(len(app.view.items), 2)
        with db.connect() as conn:
            self.assertFalse(repository.get_project_by_id(conn, first["id"]))
            self.assertFalse(repository.get_work_items(conn, first["id"]))
            self.assertEqual(conn.execute("SELECT value FROM app_meta WHERE key='wbs_hub_project_id'").fetchone()[0],
                             str(second["id"]))
        delete_current()
        self.assertIsNone(app.view)
        self.assertTrue(app.empty_view.winfo_ismapped())
        self.assertTrue(any(widget.cget("text") == "プロジェクトを作成" for widget in app.empty_view.winfo_children()))

    def test_wbs_shortcuts_work_after_context_delete_and_from_non_editor_controls(self):
        import tkinter as tk
        from wbshub.services import wbs_brief
        from wbshub.ui import theme
        from wbshub.ui.wbs_app import WBSHubApp

        with db.connect() as conn:
            project = wbs_brief.create_project(conn, "ショートカット", tasks=wbs_brief.parse_tasks("1 | 設計\n2 | 試験"))
        window = tk.Tk()
        self.addCleanup(window.destroy)
        theme.apply_theme(window)
        app = WBSHubApp(window, project)
        view = app.view
        window.update()
        row = view.items[0]["id"]
        # The header wraps instead of pushing the risk button out of a narrow window.
        self.assertTrue(app.risk_button.winfo_ismapped())
        app.risk_button.focus_force()
        window.update()

        def choose_delete(menu, *_args):
            index = next(index for index in range(menu.index("end")+1)
                         if menu.type(index) == "command" and menu.entrycget(index, "label") == "この行を削除")
            menu.invoke(index)
            app.risk_button.focus_set()

        x, y, width, height = view.fixed_tree.bbox(str(row), "#0")
        with patch.object(tk.Menu, "tk_popup", choose_delete):
            view.fixed_tree.event_generate("<Button-3>", x=x+width//2, y=y+height//2)
        window.update()
        self.assertNotIn(row, view.by_id)
        self.assertIs(window.focus_get(), view.tree)
        window.focus_get().event_generate("<Control-z>")
        self.assertIn(row, view.by_id)

        app.risk_button.focus_set()
        window.update()
        app.risk_button.event_generate("<Control-y>")
        self.assertNotIn(row, view.by_id)
        app.risk_button.event_generate("<Control-f>")
        window.update()
        self.assertIs(window.focus_get(), view.search_entry)
        view.search_entry.event_generate("<Control-z>")
        self.assertNotIn(row, view.by_id)
        app.risk_button.focus_set()
        window.update()
        app.risk_button.event_generate("<Control-z>")
        self.assertIn(row, view.by_id)

    def test_wbs_workspace_forms_add_multiple_tasks_with_ctrl_i_and_restore_the_editor(self):
        import tkinter as tk
        from tkinter import ttk
        from wbshub.services import wbs_brief
        from wbshub.ui import theme
        from wbshub.ui.wbs_app import WBSHubApp
        from wbshub.ui.widgets import TextDialog

        with db.connect() as conn:
            project = wbs_brief.create_project(conn, "作業入力", tasks=wbs_brief.parse_tasks("1 | 設計\n1.1 | 画面"))
        window = tk.Tk()
        self.addCleanup(window.destroy)
        theme.apply_theme(window)
        view = WBSHubApp(window, project).view
        window.update()
        parent, task = [str(item["id"]) for item in view.items]
        view.tree.selection_set(task)
        view.tree.focus_force()
        window.update()
        view.detail_editor.name_entry.insert("end", "（編集中）")

        view.tree.event_generate("<Control-i>")
        window.update()
        panel = view._workspace_forms[-1][0]
        self.assertIs(panel.master, view.detail_panel)
        self.assertEqual(panel.winfo_class(), "Frame")
        self.assertTrue(panel.winfo_ismapped())
        self.assertIsNone(window.grab_current())
        self.assertIs(window.focus_get(), panel.task_entry)
        panel.task_entry.insert("1.0", "一覧\n\n検索")
        view._column_visibility_dialog()
        window.update()
        self.assertFalse(panel.winfo_ismapped())
        view._workspace_forms[-1][0].cancel()
        window.update()
        self.assertTrue(panel.winfo_ismapped())
        add = next(widget for widget in panel.footer.winfo_children()
                   if isinstance(widget, ttk.Button) and widget.cget("text") == "追加")
        add.invoke()
        window.update()
        self.assertFalse(view._workspace_forms)
        # Selecting the added rows leaves the edited row, so its detail edit is saved, not kept as a draft.
        self.assertEqual([view.by_id[int(key)]["name"] for key in view.tree.get_children(parent)],
                         ["画面（編集中）", "一覧", "検索"])
        self.assertIn("自動保存", view.app.notice.cget("text"))
        view.tree.selection_set(task)
        window.update()
        self.assertEqual(view.detail_editor.name_entry.get(), "画面（編集中）")
        self.assertFalse(view.detail_editor.changes())
        view._insert_child_row()
        window.update()
        child_panel = view._workspace_forms[-1][0]
        self.assertEqual(child_panel.title_label.cget("text"), "子作業を追加")
        child_panel.task_entry.insert("1.0", "仕様\n設計")
        child_panel.footer.winfo_children()[0].invoke()
        window.update()
        self.assertEqual([view.by_id[int(key)]["name"] for key in view.tree.get_children(task)], ["仕様", "設計"])

        view.tree.selection_set(task)
        view._bulk_edit_dialog()
        window.update()
        bulk = view._workspace_forms[-1][0]
        self.assertEqual(bulk.title_label.cget("text"), "WBS一括変更")
        self.assertTrue(bulk.winfo_ismapped())
        bulk.cancel()

        # Do derives the task state, so it offers no bulk edit that could only report "nothing to change".
        view.mode_choice.set("progress")
        view._switch_mode()

        def menubuttons(widget):
            for child in widget.winfo_children():
                if isinstance(child, ttk.Menubutton):
                    yield child
                yield from menubuttons(child)

        labels = [menu.entrycget(index, "label") for button in menubuttons(view)
                  for menu in [button.nametowidget(button.cget("menu"))]
                  for index in range((menu.index("end") or -1) + 1) if menu.type(index) == "command"]
        self.assertTrue(labels)
        self.assertNotIn("一括変更", labels)
        dialog = TextDialog(view, "変更履歴", "テスト", workspace=view)
        window.update()
        self.assertTrue(view.detail_panel.winfo_ismapped())
        dialog.cancel()
        window.update()
        # Closing the tool returns the workspace to the Do guide instead of collapsing it.
        self.assertTrue(view.detail_panel.winfo_ismapped())
        self.assertTrue(view.detail_placeholder.winfo_ismapped())

    def test_wbs_workspace_fits_its_content_without_overwriting_layout(self):
        import tkinter as tk
        from tkinter import ttk
        from wbshub.ui.wbs_app import WBSHubApp
        from wbshub.ui.wbs_date_picker import WorkspaceDatePicker
        from wbshub.ui.widgets import Modal

        with db.connect() as conn:
            project = repository.get_project_by_id(conn, self.project_id)
        window = tk.Tk()
        self.addCleanup(window.destroy)
        view = WBSHubApp(window, project).view
        window.geometry("1700x800")
        window.update()
        panes = view.sheet_panes
        panes.sizes[""] = [.3, .2, .2, .3]
        panes.reflow()
        window.update()
        workspace = panes.hosts["workspace"]
        original = workspace.winfo_width()

        tool = Modal(view, "一覧", width=400, workspace=view)
        ttk.Frame(tool.content, width=680, height=120).pack()
        window.update()
        wide = workspace.winfo_width()
        self.assertGreater(wide, original)
        self.assertGreaterEqual(wide, tool.content.winfo_reqwidth())
        self.assertTrue(panes.hosts["management"].winfo_ismapped())
        self.assertTrue(panes.hosts["gantt"].winfo_ismapped())

        picker = WorkspaceDatePicker(view, "日付を選択", clock.today(), lambda _value: None)
        window.update()
        self.assertLess(workspace.winfo_width(), wide)
        picker.cancel()
        window.update()
        self.assertEqual(workspace.winfo_width(), wide)

        window.geometry("940x650")
        window.update()
        self.assertLess(workspace.winfo_width(), wide)
        self.assertTrue(panes.hosts["items"].winfo_ismapped())
        self.assertTrue(panes.hosts["gantt"].winfo_ismapped())
        tool.cancel()
        window.geometry("1700x800")
        window.update()
        self.assertEqual(workspace.winfo_width(), original)
        self.assertEqual(panes.sizes[""], [.3, .2, .2, .3])

    def test_wbs_management_cells_switch_workspace_editor_and_show_inactive_colors(self):
        import tkinter as tk
        from tkinter import ttk
        from types import SimpleNamespace
        from wbshub.ui import theme
        from wbshub.ui.wbs_app import WBSHubApp

        with db.connect() as conn:
            project = wbs_brief.create_project(conn, "セルの編集", tasks=wbs_brief.parse_tasks(
                "1 | 設計 | 田中 | 2026/10/01 | 2026/10/05\n2 | 確認 | | 2026/10/07 | 2026/10/09"))
            done, active = [row["id"] for row in repository.get_work_items(conn, project["id"])]
            records.update_work_item(conn, done, None, 100, actual_dates=("2026/10/01", "2026/10/05"), notify_mode="none")
        window = tk.Tk()
        self.addCleanup(window.destroy)
        view = WBSHubApp(window, project).view
        window.geometry("1600x750")
        view._set_visible_columns(("name", "status", "progress", "owner", "due"))
        window.update()
        tree = view.tree
        columns = tree["columns"]
        self.assertEqual(str(tree.tag_configure("done", "background")), theme.COLORS["completed_row"])
        self.assertIn("done", view.fixed_tree.item(str(done), "tags"))
        self.assertNotIn("done", view.fixed_tree.item(str(active), "tags"))
        self.assertTrue(view.timeline.find_withtag("completed_row_bg"))
        self.assertTrue(any(
            label.winfo_ismapped() and label.cget("bg") == theme.COLORS["inactive_cell"]
            for label in view._inactive_cells
        ))

        view._select_cells(active, columns.index("name"))
        self.assertIsNotNone(view.detail_editor)
        self.assertFalse(hasattr(view.detail_editor, "owner_combo"))
        view._select_cells(active, columns.index("progress"))
        self.assertIsNone(view.detail_editor)
        self.assertIsNone(view.management_editor.entry)
        view._select_operation_rows([active], active)
        window.update()
        self.assertTrue(view.timeline.find_withtag("selected_row"))
        view._select_cells(active, columns.index("owner"))
        window.update()
        self.assertEqual(tree.selection(), ())
        self.assertEqual(view.fixed_tree.selection(), ())
        self.assertFalse(view.timeline.find_withtag("selected_row"))
        self.assertFalse(any(line.winfo_ismapped() for line in view._selected_row_lines[view.fixed_tree]))
        self.assertIsInstance(view.management_editor.entry, ttk.Combobox)
        view._move_selected_rows("Up")
        self.assertEqual(tree.get_children(), (str(done), str(active)))
        x, y, width, height = tree.bbox(str(active), "owner")
        with patch.object(tk.Menu, "tk_popup", autospec=True) as popup:
            view._show_row_menu(SimpleNamespace(widget=tree, x=x+width//2, y=y+height//2, x_root=0, y_root=0))
        menu = popup.call_args.args[0]
        self.assertEqual([menu.entrycget(i, "label") for i in range(menu.index("end")+1)], ["コピー", "貼り付け"])
        owner = next(label for label, member in view.management_editor.mappings.items() if member is not None)
        view.management_editor.entry.set(owner)
        view.management_editor.save()
        self.assertIsNotNone(view.by_id[active]["owner_member_id"])

        window.update()
        tree.focus_force()
        x, y, width, height = tree.bbox(str(active), "owner")
        view._on_tree_double_click(SimpleNamespace(widget=tree, x=x+width//2, y=y+height//2))
        combo = view._inline_editor["widget"]
        window.update()
        self.assertIsInstance(combo, ttk.Combobox)
        popdown = window.tk.call("ttk::combobox::PopdownWindow", combo)
        self.assertTrue(window.tk.getboolean(window.tk.call("winfo", "ismapped", popdown)))
        current_owner = view.by_id[active]["owner_member_id"]
        window.tk.call("event", "generate", popdown, "<ButtonPress-1>", "-x", -12, "-y", -12)
        window.update()
        self.assertIsNone(view._inline_editor)
        self.assertEqual(view.by_id[active]["owner_member_id"], current_owner)
        view._on_tree_double_click(SimpleNamespace(widget=tree, x=x+width//2, y=y+height//2))
        combo = view._inline_editor["widget"]
        window.update()
        popdown = window.tk.call("ttk::combobox::PopdownWindow", combo)
        listbox = f"{popdown}.f.l"
        window.tk.call(listbox, "selection", "clear", 0, "end")
        window.tk.call(listbox, "selection", "set", list(combo["values"]).index("未割当"))
        window.tk.call("event", "generate", listbox, "<Return>")
        window.update()
        self.assertIsNone(view._inline_editor)
        self.assertIsNone(view.by_id[active]["owner_member_id"])

        x, y, width, height = tree.bbox(str(active), "due")
        view._on_tree_double_click(SimpleNamespace(widget=tree, x=x+width//2, y=y+height//2))
        inline = view._inline_editor["widget"]
        inline.delete(0, "end")
        inline.insert(0, "2026/10/12")
        view._commit_inline_edit()
        self.assertTrue(view._inline_commit_ok)
        self.assertEqual(view.by_id[active]["planned_end"], "2026-10-12")
        view._undo()
        window.update()
        self.assertEqual(tree.selection(), ())
        self.assertEqual(view.management_editor.field, "planned_end")
        self.assertEqual(view.by_id[active]["planned_end"], "2026-10-09")

        view.mode_choice.set("progress")
        view._switch_mode()
        view.period_filter = False
        view.refresh()
        window.update()
        view._select_cells(active, columns.index("owner"))
        self.assertIsNone(view.management_editor.entry)
        view._select_cells(active, columns.index("progress"))
        self.assertIsInstance(view.management_editor.entry, ttk.Entry)
        view.management_editor.entry.delete(0, "end")
        view.management_editor.entry.insert(0, "25")
        view.management_editor.save()
        self.assertEqual(view.by_id[active]["progress_pct"], 25)
        view._select_cells(active, columns.index("name"))
        self.assertTrue(view.detail_editor.name_entry.instate(["disabled"]))

    def test_wbs_column_filter_uses_workspace_in_plan_and_do(self):
        import tkinter as tk
        from tkinter import ttk
        from wbshub.services import wbs_brief
        from wbshub.ui import theme
        from wbshub.ui.wbs_app import WBSHubApp

        with db.connect() as conn:
            project = wbs_brief.create_project(conn, "フィルタ", tasks=wbs_brief.parse_tasks(
                "1 | 設計\n1.1 | 画面\n1.2 | データ\n1.3 | 新画面\n1.4 | 画面仕様\n2 | 画面"))
        window = tk.Tk()
        self.addCleanup(window.destroy)
        theme.apply_theme(window)
        hub = WBSHubApp(window, project)
        view = hub.view
        view.tree.selection_set(str(view.items[1]["id"]))
        window.update()
        view.detail_editor.name_entry.insert("end", "（編集中）")

        def filter_button(label):
            return next(button for section in view.column_filter_panel.winfo_children()
                        for button in section.winfo_children()
                        if isinstance(button, ttk.Button) and button.cget("text") == label)

        view._show_column_filter("name")
        window.update()
        self.assertIs(view.column_filter_panel.master, view.detail_panel)
        self.assertTrue(view.column_filter_panel.winfo_ismapped())
        self.assertIsNone(view.detail_editor)
        self.assertIsNone(window.grab_current())
        filter_button("閉じる").invoke()
        window.update()
        self.assertEqual(view.detail_editor.name_entry.get(), "画面（編集中）")

        view.mode_choice.set("progress")
        view._switch_mode()
        view._show_column_filter("name")
        window.update()
        self.assertTrue(view.column_filter_panel.winfo_ismapped())
        search = next(widget for widget in view.column_filter_panel.winfo_children() if isinstance(widget, ttk.Entry))
        search.insert(0, "画面")
        filter_button("適用").invoke()
        window.update()
        self.assertIsNone(view.column_filter_panel)
        # Do keeps the workspace in place and shows what to do there instead of the filter.
        self.assertTrue(view.detail_panel.winfo_ismapped())
        self.assertIn("進捗を更新", view.detail_placeholder.cget("text"))
        self.assertEqual(view._column_filters["name"]["query"], "画面")
        self.assertEqual({view.by_id[key]["code"] for key in view.rendered_ids}, {"1", "1.1", "1.3", "1.4", "2"})
        for match, expected in (("前方一致", {"1", "1.1", "1.4"}), ("完全一致", {"1", "1.1"})):
            view._show_column_filter("name")
            options = next(section for section in view.column_filter_panel.winfo_children()
                           if section.winfo_children() and isinstance(section.winfo_children()[0], ttk.Combobox))
            mode, depth = options.winfo_children()
            mode.set(match)
            depth.set("第2階層")
            filter_button("適用").invoke()
            window.update()
            self.assertEqual({view.by_id[key]["code"] for key in view.rendered_ids}, expected)
        view._show_column_filter("name")
        filter_button("条件解除").invoke()
        window.update()
        self.assertNotIn("name", view._column_filters)
        self.assertFalse(view.clear_filters_button.winfo_ismapped())
        self.assertFalse(view.clear_sort_button.winfo_ismapped())

        view._show_column_filter("name")
        filter_button("降順").invoke()
        self.assertNotEqual([item["code"] for item in view.items], ["1", "1.1", "1.2", "1.3", "1.4", "2"])
        view.search_var.set("画面")
        window.update()
        self.assertTrue(view.clear_sort_button.winfo_ismapped())
        self.assertTrue(view.clear_filters_button.winfo_ismapped())
        view.clear_sort_button.invoke()
        window.update()
        self.assertIsNone(view._sort_column)
        self.assertEqual([item["code"] for item in view.items], ["1", "1.1", "1.2", "1.3", "1.4", "2"])
        self.assertEqual(view.search_var.get(), "画面")
        self.assertFalse(view.clear_sort_button.winfo_ismapped())
        self.assertTrue(view.clear_filters_button.winfo_ismapped())

        view._show_column_filter("name")
        filter_button("降順").invoke()
        view._show_column_filter("name")
        options = next(section for section in view.column_filter_panel.winfo_children()
                       if section.winfo_children() and isinstance(section.winfo_children()[0], ttk.Combobox))
        options.winfo_children()[1].set("第2階層")
        filter_button("適用").invoke()
        self.assertEqual(view._depth_filter, 1)
        view.status_combo.set("進行中")
        view.refresh()
        window.update()
        view.clear_filters_button.invoke()
        window.update()
        self.assertEqual(view._sort_column, "name")
        self.assertIsNone(view._depth_filter)
        self.assertFalse(view._column_filters)
        self.assertEqual((view.search_var.get(), view.status_combo.get()), ("", "すべて"))
        self.assertTrue(view.clear_sort_button.winfo_ismapped())
        self.assertFalse(view.clear_filters_button.winfo_ismapped())

    def test_wbs_group_boundaries_align_across_items_management_and_gantt(self):
        import tkinter as tk
        from wbshub.services import wbs_brief
        from wbshub.ui import theme
        from wbshub.ui.wbs_app import WBSHubApp

        with db.connect() as conn:
            tasks = wbs_brief.parse_tasks(
                "1 | 設計\n1.1 | 画面\n1.1.1 | 一覧\n1.1.1.1 | 詳細\n1.1.2 | ヒアリング\n"
                "1.2 | データ\n1.2.1 | 登録\n1.2.2 | 検索\n2 | 実装\n2.1 | 動作確認\n3 | リリース"
            )
            project = wbs_brief.create_project(conn, "階層の境目", tasks=tasks)
        window = tk.Tk()
        self.addCleanup(window.destroy)
        theme.apply_theme(window)
        view = WBSHubApp(window, project).view
        window.update()
        rows = {item["code"]: str(item["id"]) for item in view.items}

        def assert_boundaries(codes, depths):
            tops = [view.tree.bbox(rows[code])[1] for code in codes]
            thickness = [theme.px(1 if depth else 2) for depth in depths]
            for pane, pool in view._group_boundary_lines.items():
                lines = [line for line in pool if line.winfo_ismapped()]
                self.assertEqual([line.winfo_y() for line in lines], tops)
                self.assertEqual([line.winfo_height() for line in lines], thickness)
                offsets = []
                for code, depth in zip(codes, depths):
                    offset = 0
                    if pane is view.fixed_tree and depth:
                        x, _, width, _ = pane.bbox(rows[code], "name")
                        offset = view._category_guide_x(x, width, depth)
                    offsets.append(offset)
                self.assertEqual([line.winfo_x() for line in lines], offsets)
                self.assertEqual([line.winfo_width() for line in lines], [pane.winfo_width()-offset for offset in offsets])
            lines = view.timeline.find_withtag("group_boundary")
            open_edges = {edge for code, depth in zip(codes, depths)
                          if depth and view._display_cell(int(rows[code]), "name") == "name"
                          for _, top, _, height in (view.tree.bbox(rows[code]),) for edge in (top, top+height)}
            self.assertEqual([view.timeline.coords(line)[1] for line in lines],
                             [top + height / 2 for top, height, depth in zip(tops, thickness, depths)
                              if not depth or top not in open_edges])

        assert_boundaries(["1", "1.1", "1.1.1", "1.1.1.1", "1.1.2", "1.2", "1.2.1", "1.2.2", "2", "2.1", "3"],
                          [0, 1, 2, 3, 2, 1, 2, 2, 0, 1, 0])
        return_top = view.tree.bbox(rows["1.1.2"])[1]
        return_color = theme.WBS_DEPTH_COLORS[2][1]
        for pool in view._group_boundary_lines.values():
            line, = [line for line in pool if line.winfo_ismapped() and line.winfo_y() == return_top]
            self.assertEqual(line.cget("bg"), return_color)
        line, = [line for line in view.timeline.find_withtag("group_boundary")
                 if view.timeline.coords(line)[1] == return_top + theme.px(1)/2]
        self.assertEqual(view.timeline.itemcget(line, "fill"), return_color)
        self.assertEqual(view._row_boundary(rows["1.2"])[0], theme.WBS_DEPTH_COLORS[1][1])
        self.assertEqual(view._row_boundary(rows["1.2.2"])[0], theme.COLORS["line"])
        view.tree.selection_set(rows["1.2"])
        window.update()
        for pane, markers in view._selected_row_lines.items():
            _, top, _, height = pane.bbox(rows["1.2"])
            lines = [line for line in markers if line.winfo_ismapped()]
            self.assertEqual([line.winfo_y() for line in lines], [top, top+height-lines[0].winfo_height()])
            self.assertTrue(all(line.cget("bg") == theme.COLORS["accent"] for line in lines))
        label = next(label for label in view._category_labels
                     if label.winfo_ismapped() and label.cget("text") == "データ")
        self.assertEqual(label.cget("bg"), theme.WBS_DEPTH_COLORS[1][0])
        for line in view.timeline.find_withtag("selected_row"):
            self.assertEqual(view.timeline.itemcget(line, "fill"), theme.COLORS["accent"])
        view.tree.selection_remove(rows["1.2"])
        window.update()
        view.fixed_tree.item(rows["1.1.1"], open=False)
        self.assertEqual(view._row_boundary(rows["1.1.2"])[0], theme.COLORS["line"])
        view.fixed_tree.item(rows["1.1.1"], open=True)
        from datetime import timedelta
        yesterday = (clock.today() - timedelta(days=1)).isoformat()
        soon = (clock.today() + timedelta(days=2)).isoformat()
        category_item = dict(view.by_id[int(rows["1.2"])], planned_end=yesterday, is_overdue=True)
        self.assertEqual(view._work_row_tags(category_item), ["parent", "depth_1"])
        task = view.by_id[int(rows["1.2.1"])]
        self.assertEqual(view._work_row_tags(dict(task, planned_end=yesterday, is_overdue=True)), ["overdue", "task_plain"])
        self.assertEqual(view._work_row_tags(dict(task, planned_end=soon)), ["deadline_soon_text", "task_plain"])
        pane = view.fixed_tree
        guides = {edge.winfo_y(): edge for edge, _ in view._category_guides if edge.winfo_ismapped()}
        root_box = pane.bbox(rows["1"], "name")
        x, y, width, height = pane.bbox(rows["1.2"], "name")
        left = guides[y]
        self.assertEqual(left.winfo_x(), x + view._sheet_px(11))
        self.assertEqual(left.winfo_x(), guides[pane.bbox(rows["1.1"], "name")[1]].winfo_x())
        self.assertGreater(left.winfo_x(), guides[root_box[1]].winfo_x())
        self.assertEqual(left.cget("bg"), theme.WBS_DEPTH_COLORS[1][1])
        _, last_top, _, last_height = pane.bbox(rows["1.2.2"])
        self.assertEqual(left.winfo_height(), last_top + last_height - y)
        self.assertEqual(guides[root_box[1]].winfo_height(), last_top + last_height - root_box[1])
        root_left, root_band = view._category_guides[0]
        child_left = guides[pane.bbox(rows["1.1"], "name")[1]]
        self.assertEqual(root_band.cget("bg"), theme.WBS_DEPTH_COLORS[0][0])
        self.assertEqual(root_band.winfo_y(), child_left.winfo_y())
        self.assertEqual(root_band.winfo_x(), root_left.winfo_x())
        self.assertEqual(root_band.winfo_x() + root_band.winfo_width(), child_left.winfo_x())
        self.assertNotIn(last_top, guides)
        category = rows["1.2"]
        long_name = "詳細設計と関連する画面仕様を整理"
        view.fixed_tree.set(category, "name", long_name)
        view.fixed_tree.column("name", width=60)
        view._draw_cell_outline()
        window.update()
        overlay_top = view.fixed_tree.bbox(category)[1] + theme.px(1)
        overlay, = [label for label in view._category_labels
                    if label.winfo_ismapped() and label.winfo_y() == overlay_top]
        self.assertTrue(long_name.startswith(overlay.cget("text").removesuffix("…")))
        view._set_tree_expanded(False)
        window.update()
        assert_boundaries(["1", "2", "3"], [0, 0, 0])
        self.assertEqual(sum(edge.winfo_ismapped() for edge, _ in view._category_guides), 3)
        left, band = view._category_guides[0]
        self.assertEqual(left.winfo_height(), pane.bbox(rows["1"])[3])
        self.assertFalse(band.winfo_ismapped())
        view._set_tree_expanded(True)
        window.geometry("1100x300")
        window.update()
        visible = view._visible_item_ids()
        view.tree.yview_moveto(visible.index(int(rows["1.2.1"]))/len(visible))
        window.update()
        self.assertFalse(pane.bbox(rows["1"]))
        self.assertTrue(pane.bbox(rows["1.2.1"]))
        # A category whose own row scrolled away still shows its guide from the first visible row.
        first_top = min(pane.bbox(key)[1] for key in rows.values() if pane.bbox(key))
        self.assertTrue(any(edge.winfo_ismapped() and edge.winfo_y() == first_top
                            for edge, _ in view._category_guides))
        self.assertTrue(any(band.winfo_ismapped() and band.winfo_y() == first_top
                            for _, band in view._category_guides))

    def test_wbs_narrow_and_wide_columns_keep_hierarchy_rules_and_bands_aligned(self):
        import tkinter as tk
        from wbshub.services import wbs_brief
        from wbshub.ui import theme
        from wbshub.ui.wbs_app import WBSHubApp

        with db.connect() as conn:
            tasks = wbs_brief.parse_tasks(
                "1 | 企画と業務要件\n1.1 | 現状\n1.1.1 | 調査\n1.1.1.1 | 課題\n"
                "1.1.1.1.1 | 詳細確認と関係部署のレビューを実施して記録を保存\n1.1.1.1.1.1 | 手順\n1.2 | 試験"
            )
            project = wbs_brief.create_project(conn, "列幅と階層", tasks=tasks)
        window = tk.Tk()
        self.addCleanup(window.destroy)
        theme.apply_theme(window)
        view = WBSHubApp(window, project).view
        window.update()
        pane = view.fixed_tree
        rows = {item["code"]: str(item["id"]) for item in view.items}
        root = rows["1"]
        self.assertEqual(str(pane.column("#0", "anchor")), "w")
        self.assertEqual(pane.bbox(rows["1.1.1"], "#0")[0] - pane.bbox(root, "#0")[0], 2*theme.px(6))

        def drag_heading(column, delta):
            x, top, width, _ = pane.bbox(root, column)
            y = top//2
            start = next(pos for pos in range(x+width-4, x+width+4)
                         if pane.identify_region(pos, y) == "separator")
            for event, target, state in (("<Button-1>", start, 0), ("<B1-Motion>", start+delta, 0x0100),
                                         ("<ButtonRelease-1>", start+delta, 0)):
                pane.event_generate(event, x=target, y=y, rootx=pane.winfo_rootx()+target,
                                    rooty=pane.winfo_rooty()+y, state=state)
                window.update()

        for column in ("#0", "name", "child_name"):
            for delta in (5000, -5000):
                drag_heading(column, delta)
                width = pane.column(column, "width")
                minimum = pane.column(column, "minwidth")
                if delta < 0:
                    self.assertEqual(width, minimum)
                else:
                    self.assertGreater(width, minimum)
                    self.assertTrue(view.timeline.winfo_width() > 1)
                guides = [(edge, band) for edge, band in view._category_guides if edge.winfo_ismapped()]
                self.assertEqual(len(guides), 5)
                offsets = [edge.winfo_x() for edge, _ in guides]
                self.assertTrue(all(left < right for left, right in zip(offsets, offsets[1:])))
                lines = {line.winfo_y(): line for line in view._group_boundary_lines[pane] if line.winfo_ismapped()}
                for (edge, band), next_x in zip(guides, offsets[1:]):
                    self.assertTrue(band.winfo_ismapped())
                    self.assertEqual(band.winfo_x() + band.winfo_width(), next_x)
                    self.assertEqual(lines[band.winfo_y()].winfo_x(), next_x)
                labels = [label for label in view._category_labels if label.winfo_ismapped()]
                for label in labels:
                    row = pane.identify_row(label.winfo_y() + label.winfo_height()//2)
                    x, _, width, _ = pane.bbox(row, "name")
                    self.assertGreaterEqual(label.winfo_x() + label.winfo_width(), min(x+width, pane.winfo_width()))
        self.assertTrue(any(label.cget("text").endswith("…") for label in labels))

    def test_wbs_management_columns_can_be_hidden_and_reordered_in_workspace_or_header(self):
        import tkinter as tk
        from wbshub.services import wbs_brief
        from wbshub.ui.wbs_app import WBSHubApp

        with db.connect() as conn:
            project = wbs_brief.create_project(conn, "管理列の順番", tasks=wbs_brief.parse_tasks("1 | 設計"))
        window = tk.Tk()
        self.addCleanup(window.destroy)
        hub = WBSHubApp(window, project)
        view = hub.view
        window.update()
        management = view.tree
        key = view.items[0]["id"]
        self.assertEqual(tuple(management["displaycolumns"]), ("status", "delay", "progress", "owner"))

        def header_position(column, fraction=.5):
            x, top, width, _ = management.bbox(str(key), column)
            return x+int(width*fraction), top//2

        def open_header_menu(column):
            x, y = header_position(column)
            with patch.object(tk.Menu, "tk_popup", autospec=True) as popup:
                management.event_generate("<Button-3>", x=x, y=y)
            return popup.call_args.args[0]

        view.sheet_panes.toggle_maximize("management")
        window.update()
        open_header_menu("delay").invoke(0)
        window.update()
        dialog = view._workspace_forms[-1][0]
        self.assertIs(dialog.master, view.detail_panel)
        columns = dialog.columns
        self.assertEqual(columns.focus(), "delay")
        columns.yview_moveto(0)
        window.update()
        x, top, _, height = columns.bbox("delay", "#0")
        columns.event_generate("<ButtonPress-1>", x=x+12, y=top+height//2)
        self.assertNotIn("delay", dialog.visible)
        x, top, _, height = columns.bbox("owner", "name")
        target_top = columns.bbox("status")[1]
        columns.event_generate("<ButtonPress-1>", x=x+12, y=top+height//2)
        columns.event_generate("<B1-Motion>", x=x+12, y=target_top+height//2)
        columns.event_generate("<ButtonRelease-1>", x=x+12, y=target_top+height//2)
        dialog._apply()
        window.update()
        self.assertEqual(tuple(management["displaycolumns"]), ("owner", "status", "progress"))

        view.sheet_panes.toggle_maximize("management")
        window.update()
        menu = open_header_menu("progress")
        self.assertEqual(menu.entrycget(1, "label"), "移動")
        menu.invoke(1)
        start_x, y = header_position("progress")
        end_x, _ = header_position("owner", .25)
        management.event_generate("<ButtonPress-1>", x=start_x, y=y)
        management.event_generate("<B1-Motion>", x=end_x, y=y)
        window.update()
        self.assertTrue(view._column_move_marker.winfo_ismapped())
        management.event_generate("<ButtonRelease-1>", x=end_x, y=y)
        window.update()
        self.assertEqual(tuple(management["displaycolumns"]), ("progress", "owner", "status"))
        view._select_cells(key, management["columns"].index("progress"))
        view._select_cells(key, management["columns"].index("status"), extend=True)
        self.assertEqual([management["columns"][index] for index in view._cell_rectangle()[1]],
                         ["progress", "owner", "status"])
        self.assertEqual(view._cancel_column_move(), "break")
        hub._open_project(project)
        window.update()
        self.assertEqual(tuple(hub.view.tree["displaycolumns"]), ("progress", "owner", "status"))

    def test_wbs_layout_resizes_minimizes_and_maximizes_live_panes(self):
        import tkinter as tk
        from wbshub.services import wbs_brief
        from wbshub.ui.wbs_app import WBSHubApp

        with db.connect() as conn:
            tasks = wbs_brief.parse_tasks("\n".join(f"{i} | タスク {i}" for i in range(1, 33)))
            project = wbs_brief.create_project(conn, "枠の配置", tasks=tasks)
        window = tk.Tk()
        self.addCleanup(window.destroy)
        hub = WBSHubApp(window, project)
        window.update()
        view = hub.view
        layout = view.sheet_panes
        gantt = layout.hosts["gantt"]
        management = layout.hosts["management"]
        width = management.winfo_width()
        timeline_width = gantt.winfo_width()
        divider = layout.splitters[2]

        def resize(delta):
            x, y = divider.winfo_rootx(), divider.winfo_rooty()+20
            divider.event_generate("<ButtonPress-1>", rootx=x, rooty=y, x=2, y=20)
            divider.event_generate("<B1-Motion>", rootx=x+delta, rooty=y, x=2+delta, y=20)
            divider.event_generate("<ButtonRelease-1>", rootx=x+delta, rooty=y, x=2, y=20)
            window.update()

        resize(28)
        self.assertAlmostEqual(management.winfo_width(), width + 28, delta=2)
        self.assertAlmostEqual(gantt.winfo_width(), timeline_width - 28, delta=2)
        normal_geometry = window.geometry()
        original_widths = [host.winfo_width() for host in layout.hosts.values()]
        width_ratios = [width/sum(original_widths) for width in original_widths]
        window.geometry("950x650")
        window.update()
        resized_widths = [host.winfo_width() for host in layout.hosts.values()]
        self.assertNotEqual(sum(resized_widths), sum(original_widths))
        for actual, ratio in zip(resized_widths, width_ratios):
            self.assertAlmostEqual(actual, ratio*sum(resized_widths), delta=2)
        window.geometry(normal_geometry)
        window.update()
        layout.buttons["management"]["minimize"].invoke()
        window.update()
        self.assertFalse(management.winfo_ismapped())
        plus = layout.rails["management"]
        self.assertEqual(plus.cget("text"), "+")
        self.assertTrue(plus.winfo_ismapped())
        plus.invoke()
        window.update()
        self.assertAlmostEqual(management.winfo_width(), width + 28, delta=2)

        layout.buttons["gantt"]["maximize"].invoke()
        window.update()
        self.assertGreater(gantt.winfo_width(), timeline_width)
        self.assertFalse(management.winfo_ismapped())
        self.assertTrue(view.timeline.row_boxes)
        layout.buttons["gantt"]["maximize"].invoke()

    def test_wbs_items_fill_the_pane_without_saving_the_extra_width(self):
        import json
        import tkinter as tk
        from wbshub.ui.wbs_app import WBSHubApp
        from wbshub.ui.widgets import Modal

        with db.connect() as conn:
            project = wbs_brief.create_project(conn, "列幅", tasks=wbs_brief.parse_tasks(
                "1 | 設計\n1.1 | 項目枠の末尾まで表示されることを確認する"))
        window = tk.Tk()
        self.addCleanup(window.destroy)
        view = WBSHubApp(window, project).view
        window.geometry("1600x750")
        window.update()
        panes = view.sheet_panes
        fixed = view.fixed_tree
        row = str(view.items[-1]["id"])
        natural = view._fixed_column_width("child_name")

        def fills_last_column(column="child_name"):
            window.update()
            x, _, width, _ = fixed.bbox(row, column)
            self.assertLessEqual(abs(fixed.winfo_width() - (x + width)), 2)
            self.assertAlmostEqual(fixed.xview()[1], 1)

        panes.sizes[""] = [.54, .16, .12, .18]
        panes.reflow()
        fills_last_column()
        self.assertGreater(fixed.column("child_name", "width"), natural)
        for mode in ("check", "structure", "act", "structure"):
            view.mode_choice.set(mode)
            view._switch_mode()
            fills_last_column()
        tool = Modal(view, "幅の調整", width=650, workspace=view)
        tk.Frame(tool.content, width=480, height=40).pack()
        fills_last_column()
        tool.cancel()
        fills_last_column()

        with db.connect() as conn:
            settings = conn.execute("SELECT settings_json FROM wbs_view_settings WHERE project_id=?", (project["id"],)).fetchone()
        self.assertEqual(json.loads(settings["settings_json"])["child_task_width"], natural)

        panes.sizes[""] = [.12, .25, .22, .41]
        panes.reflow()
        window.update()
        self.assertEqual(fixed.column("child_name", "width"), natural)
        self.assertLess(fixed.xview()[1], 1)
        panes.sizes[""] = [.54, .16, .12, .18]
        panes.reflow()
        fills_last_column()
        view._set_visible_columns(column for column in view.tree["columns"] if column != "name")
        fills_last_column("#0")

    def test_wbs_layout_resets_to_the_standard_arrangement(self):
        import tkinter as tk
        from wbshub.services import wbs_brief
        from wbshub.ui.wbs_app import WBSHubApp

        with db.connect() as conn:
            project = wbs_brief.create_project(conn, "レイアウトの初期化", tasks=wbs_brief.parse_tasks("1 | 設計"))
        window = tk.Tk()
        self.addCleanup(window.destroy)
        hub = WBSHubApp(window, project)
        window.update()
        panes = hub.view.sheet_panes
        panes.sizes[""] = [.2, .2, .2, .4]
        panes.minimize("workspace")
        panes.toggle_maximize("management")
        panes.reset_layout()
        window.update()
        self.assertEqual(panes.layout, panes.standard_layout)
        self.assertEqual(panes.sizes, {})
        self.assertFalse(panes.minimized)
        self.assertIsNone(panes.maximized)
        self.assertEqual(len({host.winfo_rooty() for host in panes.hosts.values()}), 1)

    def test_wbs_layout_presets_and_separate_tabs_are_restored(self):
        import tkinter as tk
        from wbshub.ui.wbs_app import WBSHubApp

        with db.connect() as conn:
            project = repository.get_project_by_id(conn, self.project_id)
        window = tk.Tk()
        self.addCleanup(window.destroy)
        hub = WBSHubApp(window, project)
        window.update()
        panes = hub.view.sheet_panes
        self.assertTrue(hub.layout_menu.entrycget(1, "image"))
        hub.layout_menu.invoke(1)
        window.update()
        self.assertEqual(panes.layout, panes.presets["left_stack"][1])
        self.assertGreater(panes.hosts["workspace"].winfo_y(), panes.hosts["items"].winfo_y())
        panes.buttons["gantt"]["tab"].invoke()
        window.update()
        self.assertEqual(panes.active_tab, "gantt")
        self.assertTrue(panes.hosts["gantt"].winfo_ismapped())
        self.assertFalse(panes.hosts["items"].winfo_ismapped())
        panes.tabs.select(panes.tab_layout)
        window.update()
        self.assertTrue(panes.hosts["items"].winfo_ismapped())
        self.assertFalse(panes.hosts["gantt"].winfo_ismapped())
        panes.tabs.select(panes.tabbed["gantt"])
        window.update()
        hub._open_project(project)
        window.update()
        panes = hub.view.sheet_panes
        self.assertEqual(panes.layout, panes.presets["left_stack"][1])
        self.assertEqual(panes.active_tab, "gantt")
        panes.reset_layout()
        window.update()
        self.assertEqual(panes.layout, panes.standard_layout)
        self.assertFalse(panes.tabbed)
        self.assertTrue(panes.hosts["gantt"].winfo_ismapped())
        panes.arranging.set(True)
        panes.toggle_arranging()
        panes._start_move(None, "gantt")
        x, y, width, height = panes.locations["items"]
        target = SimpleNamespace(x_root=panes.table.winfo_rootx() + x + width//2,
                                 y_root=panes.table.winfo_rooty() + y + height - 2)
        panes._end_move(target)
        self.assertEqual(panes.layout[1], ("v", "items", "gantt"))
        panes.buttons["gantt"]["detach"].invoke()
        window.update()
        self.assertIn("gantt", panes.detached)
        panes.buttons["gantt"]["detach"].invoke()
        self.assertFalse(panes.detached)
        view = hub.view
        view._set_visible_columns((*view._management_columns(), "code", "name"))
        view.items[-1]["predecessor_text"] = ", ".join(str(i) for i in range(100))
        view._fit_columns_to_content()
        self.assertLess(view.tree.column("predecessor", "width"), view._sheet_px(110))

    def test_wbs_grid_uses_same_row_boundaries_across_modes_and_zoom(self):
        import tkinter as tk
        from wbshub.services import wbs_brief
        from wbshub.ui.wbs_app import WBSHubApp

        with db.connect() as conn:
            tasks = wbs_brief.parse_tasks("\n".join(
                f"{index} | 分類 {index}\n{index}.1 | 子分類 {index}\n{index}.1.1 | タスク {index}"
                for index in range(1, 21)
            ))
            project = wbs_brief.create_project(conn, "罫線の位置", tasks=tasks)
        window = tk.Tk()
        self.addCleanup(window.destroy)
        hub = WBSHubApp(window, project)
        window.geometry("1150x370")
        hub.dark_theme.set(True)
        hub.change_theme()
        window.update()
        view = hub.view
        fixed, management = view.fixed_tree, view.tree
        for zoom, columns in ((50, ("code", "name", "status", "progress")), (200, ("code", "name"))):
            view.change_zoom(zoom - view.zoom)
            view._set_visible_columns(columns)
            for mode in ("structure", "progress"):
                with self.subTest(zoom=zoom, mode=mode):
                    view.mode_choice.set(mode)
                    view._switch_mode()
                    management.yview_moveto(.23)
                    window.update()
                    self.assertEqual(fixed.yview(), management.yview())
                    visible = [str(item["id"]) for item in view.items if management.bbox(str(item["id"]))]
                    self.assertTrue(visible)
                    for row in visible:
                        self.assertEqual(fixed.bbox(row)[1::2], management.bbox(row)[1::2])
                    for pane in (fixed, management):
                        lines = [line.winfo_y() for line in view._group_boundary_lines[pane] if line.winfo_ismapped()]
                        self.assertEqual(lines, [pane.bbox(row)[1] for row in visible])
                    open_edges = {edge for row in visible if view.by_id[int(row)]["depth"] and
                                  view._display_cell(int(row), "name") == "name"
                                  for _, top, _, height in (management.bbox(row),) for edge in (top, top+height)}
                    self.assertEqual(
                        [view.timeline.coords(line)[1] for line in view.timeline.find_withtag("group_boundary")],
                        [management.bbox(row)[1] + view._row_boundary(row)[1]/2 for row in visible
                         if not view.by_id[int(row)]["depth"] or management.bbox(row)[1] not in open_edges],
                    )

    def test_wbs_row_deletion_renumbers_following_rows_and_restores_codes_on_undo(self):
        import tkinter as tk
        from wbshub.services import wbs_brief
        from wbshub.ui import theme
        from wbshub.ui.wbs_app import WBSHubApp

        with db.connect() as conn:
            tasks = wbs_brief.parse_tasks(
                "1 | 削除する大項番\n2 | 作業分類\n2.1 | 削除する子\n2.2 | 設計\n2.3 | 検証\n"
                "2.3.1 | 試験 | | | | 2.2\n3 | 運用"
            )
            project = wbs_brief.create_project(conn, "削除後の項番", tasks=tasks)
        window = tk.Tk()
        self.addCleanup(window.destroy)
        theme.apply_theme(window)
        view = WBSHubApp(window, project).view
        window.update()
        keys = {item["code"]: item["id"] for item in view.items}

        def code(original):
            return view.by_id[keys[original]]["code"]

        view._delete_selected_row(view.by_id[keys["2.1"]])
        self.assertNotIn(keys["2.1"], view.by_id)
        self.assertEqual([code(key) for key in ("2.2", "2.3", "2.3.1", "3")], ["2.1", "2.2", "2.2.1", "3"])
        self.assertEqual(view.by_id[keys["2.3.1"]]["predecessor_codes"], ["2.1"])
        view._undo()
        self.assertEqual([code(key) for key in ("2.1", "2.2", "2.3.1")], ["2.1", "2.2", "2.3.1"])
        view._redo()
        self.assertEqual(code("2.2"), "2.1")

        view._delete_selected_row(view.by_id[keys["1"]])
        self.assertEqual([code(key) for key in ("2", "2.2", "2.3.1", "3")], ["1", "1.1", "1.2.1", "2"])
        self.assertEqual(view.fixed_tree.item(str(keys["2.3.1"]), "text"), "1.2.1")
        view._undo()
        self.assertEqual([code(key) for key in ("1", "2", "2.3.1", "3")], ["1", "2", "2.2.1", "3"])

    def test_wbs_multiple_selected_rows_delete_as_one_operation(self):
        import tkinter as tk
        from wbshub.services import wbs_brief
        from wbshub.ui import theme
        from wbshub.ui.wbs_app import WBSHubApp

        with db.connect() as conn:
            tasks = wbs_brief.parse_tasks(
                "1 | 親\n1.1 | 子\n1.1.1 | 選択外の孫\n1.2 | 選択外の子\n2 | 残す\n3 | 削除\n"
                "4 | 前提\n5 | 後続 | | | | 4\n"
            )
            project = wbs_brief.create_project(conn, "複数行削除", tasks=tasks)
        window = tk.Tk()
        self.addCleanup(window.destroy)
        theme.apply_theme(window)
        view = WBSHubApp(window, project).view
        window.update()
        keys = {item["code"]: item["id"] for item in view.items}
        selection = [keys[code] for code in ("1", "1.1", "3", "4")]

        def choose(menu, label):
            index = next(index for index in range(menu.index("end") + 1)
                         if menu.type(index) == "command" and menu.entrycget(index, "label") == label)
            menu.invoke(index)

        def delete_from_menu(selected, label):
            view._select_operation_rows(selected, selected[0])
            x, y, width, height = view.fixed_tree.bbox(str(selected[0]), "#0")
            with patch.object(tk.Menu, "tk_popup", lambda menu, *_args: choose(menu, label)):
                view.fixed_tree.event_generate("<Button-3>", x=x + width//2, y=y + height//2)

        with patch.object(records, "renumber_wbs", wraps=records.renumber_wbs) as renumber:
            delete_from_menu(selection, "選択行を削除（子作業も削除）")
        window.update()
        self.assertEqual(renumber.call_count, 1)
        self.assertEqual({item["id"]: item["code"] for item in view.items}, {keys["2"]: "1", keys["5"]: "2"})
        self.assertEqual(view.tree.selection(), (str(keys["2"]),))
        self.assertEqual(len(view._undo_stack), 1)
        with db.connect() as conn:
            states = dict(conn.execute("SELECT id,archived FROM work_items WHERE project_id=?", (project["id"],)))
        self.assertNotIn(keys["3"], states)
        self.assertTrue(all(states[keys[code]] for code in ("1", "1.1", "1.1.1", "1.2", "4")))

        view._undo()
        self.assertEqual({item["code"]: item["id"] for item in view.items}, keys)
        self.assertEqual(view.by_id[keys["5"]]["predecessor_codes"], ["4"])
        view._redo()
        self.assertEqual({item["id"] for item in view.items}, {keys["2"], keys["5"]})
        view._undo()
        view._select_cells(keys["2"], view.tree["columns"].index("status"))
        view.fixed_tree.focus_force()
        window.update()
        view.fixed_tree.event_generate("<Delete>")
        self.assertEqual({item["code"]: item["id"] for item in view.items}, keys)
        view._select_operation_rows(selection, selection[0])
        view.tree.focus_force()
        window.update()
        view.tree.event_generate("<Delete>")
        self.assertEqual({item["id"] for item in view.items}, {keys["2"], keys["5"]})
        view._undo()
        delete_from_menu(selection, "子作業を残して削除（1階層上げる）")
        promoted = {keys["1.1.1"]: "1", keys["1.2"]: "2", keys["2"]: "3", keys["5"]: "4"}
        self.assertEqual({item["id"]: item["code"] for item in view.items}, promoted)
        self.assertIsNone(view.by_id[keys["1.1.1"]]["parent_id"])
        self.assertIsNone(view.by_id[keys["1.2"]]["parent_id"])
        view._undo()
        self.assertEqual(view.by_id[keys["1.1.1"]]["parent_id"], keys["1.1"])
        view._redo()
        self.assertEqual({item["id"]: item["code"] for item in view.items}, promoted)
        view._undo()
        delete_from_menu([keys["1.1"]], "子作業を残して削除（1階層上げる）")
        remaining_child = view.by_id[keys["1.1.1"]]
        self.assertEqual((remaining_child["parent_id"], remaining_child["code"]), (keys["1"], "1.1"))
        self.assertEqual(view.by_id[keys["1.2"]]["code"], "1.2")

    def test_wbs_delete_transfers_children_to_a_sibling_category(self):
        import tkinter as tk
        from tkinter import ttk
        from wbshub.services import wbs_brief
        from wbshub.ui import theme
        from wbshub.ui.wbs_app import WBSHubApp

        with db.connect() as conn:
            tasks = wbs_brief.parse_tasks(
                "1 | 開発\n1.1 | 移動元A\n1.1.1 | 下位分類\n1.1.1.1 | 詳細タスク\n"
                "1.2 | 移し先\n1.2.1 | 既存タスク\n1.3 | 移動元B\n1.3.1 | 追加タスク\n"
                "1.4 | 単独タスク\n2 | 確認 | | | | 1.3\n"
            )
            project = wbs_brief.create_project(conn, "分類を付け替えて削除", tasks=tasks)
        window = tk.Tk()
        self.addCleanup(window.destroy)
        theme.apply_theme(window)
        view = WBSHubApp(window, project).view
        window.update()
        keys = {item["code"]: item["id"] for item in view.items}
        sources = [keys["1.1"], keys["1.3"]]
        target = keys["1.2"]

        def open_transfer(menu, *_args):
            index = next(index for index in range(menu.index("end") + 1) if menu.type(index) == "command"
                         and menu.entrycget(index, "label") == "子作業を別の分類へ移して削除")
            menu.invoke(index)

        view._select_operation_rows(sources, sources[0])
        x, y, width, height = view.fixed_tree.bbox(str(sources[0]), "#0")
        with patch.object(tk.Menu, "tk_popup", open_transfer):
            view.fixed_tree.event_generate("<Button-3>", x=x + width//2, y=y + height//2)
        dialog = view._workspace_forms[-1][0]
        listing = next(child.tree for child in dialog.content.winfo_children() if hasattr(child, "tree"))
        button = next(child for child in dialog.footer.winfo_children() if isinstance(child, ttk.Button))
        self.assertEqual(listing.get_children(), (str(target),))
        self.assertTrue(button.instate(["disabled"]))
        self.assertEqual(len(view._undo_stack), 0)
        listing.selection_set(str(target))
        window.update()
        button.invoke()
        window.update()

        def check_transferred():
            self.assertTrue(set(sources).isdisjoint(view.by_id))
            self.assertEqual(view.by_id[target]["code"], "1.1")
            self.assertEqual([view.by_id[keys[code]]["code"] for code in ("1.2.1", "1.1.1", "1.3.1")],
                             ["1.1.1", "1.1.2", "1.1.3"])
            self.assertEqual(view.by_id[keys["1.1.1.1"]]["parent_id"], keys["1.1.1"])

        self.assertFalse(view._workspace_forms)
        self.assertEqual(view.tree.selection(), (str(target),))
        self.assertEqual(len(view._undo_stack), 1)
        check_transferred()
        view._undo()
        self.assertEqual({item["code"]: item["id"] for item in view.items}, keys)
        self.assertEqual(view.by_id[keys["2"]]["predecessor_codes"], ["1.3"])
        view._redo()
        check_transferred()

    def test_wbs_keyboard_and_drag_move_multiple_rows(self):
        import tkinter as tk
        from wbshub.services import wbs_brief
        from wbshub.ui import theme
        from wbshub.ui.wbs_app import WBSHubApp

        with db.connect() as conn:
            tasks = wbs_brief.parse_tasks(
                "1 | 最初\n2 | 移動A\n2.1 | 子作業\n3 | 移動B\n"
                + "\n".join(f"{index} | 作業{index}" for index in range(4, 46)))
            project = wbs_brief.create_project(conn, "複数行移動", tasks=tasks)
        window = tk.Tk()
        self.addCleanup(window.destroy)
        theme.apply_theme(window)
        app = WBSHubApp(window, project)
        view = app.view
        window.update()
        ids = {item["code"]: item["id"] for item in view.items}
        rows = [ids["2"], ids["3"]]
        pane = view.fixed_tree

        def top_rows():
            return list(map(int, view.tree.get_children("")))

        def pointer(y):
            return SimpleNamespace(widget=pane, x=28, y=y, state=0,
                                   x_root=pane.winfo_rootx() + 28, y_root=pane.winfo_rooty() + y)

        view._select_operation_rows(rows, rows[0])
        pane.focus_force()
        window.update()
        pane.event_generate("<Alt-Down>")
        self.assertEqual(top_rows()[:5], [ids["1"], ids["4"], *rows, ids["5"]])
        view._move_selected_rows("Right")
        self.assertEqual(tuple(map(int, view.tree.get_children(str(ids["4"])))), tuple(rows))
        self.assertEqual(view.by_id[ids["2.1"]]["parent_id"], ids["2"])
        view._move_selected_rows("Left")
        self.assertEqual(top_rows()[:5], [ids["1"], ids["4"], *rows, ids["5"]])
        view._move_selected_rows("Up")
        self.assertEqual(top_rows()[:5], [ids["1"], *rows, ids["4"], ids["5"]])

        window.update()
        source_y = pane.bbox(str(rows[0]))[1] + 5
        x = 28
        pane.event_generate("<Button-1>", x=x, y=source_y)
        self.assertEqual(view._row_drag["item_ids"], rows)
        self.assertEqual(set(map(int, view.tree.selection())), set(rows))
        destination = pointer(pane.bbox(str(ids["5"]))[1] + 2)
        view._row_drag_motion(destination)
        self.assertEqual(top_rows()[:5], [ids["1"], ids["4"], *rows, ids["5"]])
        self.assertIn("2行", view._drop_hint.cget("text"))
        view._row_drag_end(destination)
        view._undo()
        self.assertEqual(top_rows()[:5], [ids["1"], *rows, ids["4"], ids["5"]])

        view._select_operation_rows(rows, rows[0])
        window.update()
        source_y = pane.bbox(str(rows[0]))[1] + 5
        view._row_drag_start(pointer(source_y))
        view._row_drag_motion(pointer(pane.winfo_height() - 2))
        state = view._row_drag
        self.assertIn("scroll_job", state)
        before_scroll = view.tree.yview()
        before_slots = tuple(state["slots"])
        view.after_cancel(state["scroll_job"])
        view._row_drag_scroll_tick(state)
        self.assertGreater(view.tree.yview()[0], before_scroll[0])
        self.assertNotEqual(tuple(state["slots"]), before_slots)
        view._cancel_row_drag()
        self.assertEqual(top_rows()[:5], [ids["1"], *rows, ids["4"], ids["5"]])
        view._sort_column = "name"
        view._row_drag_start(pointer(source_y))
        self.assertIsNone(view._row_drag)
        self.assertIn("並べ替えを解除", app.notice.cget("text"))

    def test_wbs_delete_key_clears_selected_cells_without_deleting_rows(self):
        import tkinter as tk
        from wbshub.services import wbs_brief
        from wbshub.ui import theme
        from wbshub.ui.wbs_app import WBSHubApp

        with db.connect() as conn:
            tasks = wbs_brief.parse_tasks(
                "1 | 設計 | 田中 | 2026-11-23 | 2026-11-27\n2 | 試験 | 山田 | 2026-11-30 | 2026-12-04")
            project = wbs_brief.create_project(conn, "セルのクリア", tasks=tasks)
        window = tk.Tk()
        self.addCleanup(window.destroy)
        theme.apply_theme(window)
        view = WBSHubApp(window, project).view
        window.update()
        first, second = [item["id"] for item in view.items]
        owner = view.tree["columns"].index("owner")
        view._select_cells(first, owner)
        view._select_cells(second, owner, extend=True)
        view.tree.focus_force()
        window.update()
        view.tree.event_generate("<Delete>")
        self.assertEqual([item["owner_name"] for item in view.items], [None, None])
        self.assertEqual(len(view._undo_stack), 1)
        view._undo()
        self.assertEqual([item["owner_name"] for item in view.items], ["田中", "山田"])
        view._set_visible_columns(view.tree["columns"])
        view._select_cells(first, view.tree["columns"].index("plan_start"))
        view.tree.event_generate("<Delete>")
        self.assertIsNone(view.by_id[first]["planned_start"])
        self.assertIsNone(view.by_id[first]["planned_end"])
        view._undo()
        self.assertEqual(view.by_id[first]["planned_end"], "2026-11-27")
        with db.connect() as conn:
            conn.execute("UPDATE work_items SET actual_start=?,actual_end=?,progress_pct=100,status='done' WHERE id=?",
                         ("2026-11-23", "2026-11-27", first))
        view.refresh()
        view.mode_choice.set("progress")
        view._switch_mode()
        view._select_cells(first, view.tree["columns"].index("progress"))
        view.tree.focus_force()
        window.update()
        view.tree.event_generate("<Delete>")
        self.assertEqual((view.by_id[first]["progress_pct"], view.by_id[first]["actual_end"]), (0, None))
        self.assertEqual(view.by_id[first]["actual_start"], "2026-11-23")
        view._undo()
        self.assertEqual((view.by_id[first]["progress_pct"], view.by_id[first]["actual_end"]), (100, "2026-11-27"))

    def test_wbs_delete_hides_rows_with_records_and_restores_them_from_a_list(self):
        import tkinter as tk
        from wbshub.services import wbs_brief, wbs_review
        from wbshub.ui import theme
        from wbshub.ui.wbs_app import WBSHubApp

        with db.connect() as conn:
            tasks = wbs_brief.parse_tasks(
                "1 | 設計\n1.1 | 画面\n1.2 | 帳票 | | | | 1.1\n1.3 | 不要\n2 | 実装\n2.1 | 一覧\n3 | 試験"
            )
            project = wbs_brief.create_project(conn, "削除と復元", tasks=tasks)
        window = tk.Tk()
        self.addCleanup(window.destroy)
        theme.apply_theme(window)
        view = WBSHubApp(window, project).view
        window.update()
        keys = {item["code"]: item["id"] for item in view.items}

        # Only one delete action remains; the drop zones no longer offer a separate archive.
        state = {"item_id": keys["2"], "y": 0}
        self.assertEqual([zone[0] for zone in view._workspace_zones(state)], ["promote", "delete"])
        self.assertTrue(view._workspace_zones(state)[-1][3])

        # A row without records is deleted outright.
        view._delete_selected_row(view.by_id[keys["1.3"]])
        with db.connect() as conn:
            self.assertIsNone(conn.execute("SELECT 1 FROM work_items WHERE id=?", (keys["1.3"],)).fetchone())

        # A row with a dependency is hidden, and the rows after it close the gap.
        view._delete_selected_row(view.by_id[keys["1.1"]])
        self.assertNotIn(keys["1.1"], view.by_id)
        self.assertEqual(view.by_id[keys["1.2"]]["code"], "1.1")
        with db.connect() as conn:
            hidden = conn.execute("SELECT code,archived FROM work_items WHERE id=?", (keys["1.1"],)).fetchone()
        self.assertEqual((records.hidden_code_label(hidden["code"]), hidden["archived"]), ("1.1", 1))
        with db.connect() as conn:
            risks = wbs_planning.work_item_risks(conn, project["id"])
        self.assertIn("前提 1.1 が削除済み", next(risk for risk in risks if risk["id"] == keys["1.2"])["reasons"])
        # The predecessor column shows the deleted row by its former number, and that text can be saved back.
        self.assertEqual(view.by_id[keys["1.2"]]["predecessor_text"], "1.1（削除済み）")
        self.assertEqual(view.tree.set(str(keys["1.2"]), "predecessor"), "1.1（削除済み）")
        with db.connect() as conn:
            before = view._snapshot_work_item(conn, keys["1.2"])
            view._save_mode_values(conn, dict(before, name="帳票（改）",
                                              predecessor_codes=["1.1（削除済み）", view.by_id[keys["3"]]["code"]]), before)
            linked = {row[0] for row in conn.execute(
                "SELECT predecessor_id FROM work_item_dependencies WHERE successor_id=?", (keys["1.2"],))}
        self.assertEqual(linked, {keys["1.1"], keys["3"]})

        # A parent is hidden with its children; the child's check record stays.
        with db.connect() as conn:
            wbs_review.record_check(conn, project["id"], keys["2.1"], "遅れ気味", True, "{}")
        view._delete_selected_row(view.by_id[keys["2"]], include_children=True)
        self.assertNotIn(keys["2"], view.by_id)
        self.assertNotIn(keys["2.1"], view.by_id)
        self.assertEqual(view.by_id[keys["3"]]["code"], "2")

        # The restore list shows the hidden rows by their former codes, and brings a branch back in place.
        view._restore_hidden_form()
        dialog = view._workspace_forms[-1][0]
        listing = dialog.listing
        self.assertEqual([listing.item(key, "text") for key in listing.get_children()], ["1.1", "2"])
        self.assertEqual(listing.get_children(str(keys["2"])), (str(keys["2.1"]),))
        listing.selection_set(str(keys["2"]))
        next(button for button in dialog.footer.winfo_children() if str(button.cget("text")) == "戻す").invoke()
        window.update()
        self.assertEqual((view.by_id[keys["2"]]["code"], view.by_id[keys["2.1"]]["code"], view.by_id[keys["3"]]["code"]),
                         ("2", "2.1", "3"))
        view._undo()
        self.assertNotIn(keys["2"], view.by_id)
        view._redo()
        self.assertIn(keys["2.1"], view.by_id)

        # Undoing the restore, the parent's hide and the first hide brings 1.1 back with its code.
        view._undo()
        view._undo()
        view._undo()
        self.assertEqual((view.by_id[keys["1.1"]]["code"], view.by_id[keys["1.2"]]["code"]), ("1.1", "1.2"))

    def test_wbs_operation_column_toggles_selects_copies_and_groups_rows(self):
        import tkinter as tk
        from wbshub.services import wbs_brief
        from wbshub.ui import theme
        from wbshub.ui.wbs_app import WBSHubApp

        with db.connect() as conn:
            tasks = wbs_brief.parse_tasks("1 | 設計\n1.1 | 一覧\n2 | 実装\n3 | リリース")
            project = wbs_brief.create_project(conn, "操作列", tasks=tasks)
        window = tk.Tk()
        self.addCleanup(window.destroy)
        theme.apply_theme(window)
        view = WBSHubApp(window, project).view
        window.update()
        lane = view.operation_column
        self.assertEqual(view.fixed_tree.winfo_rootx(), lane.winfo_rootx() + lane.winfo_width())
        keys = {item["code"]: str(item["id"]) for item in view.items}
        x, y, width, height = view.fixed_tree.bbox(keys["1"], "#0")
        elements = [view.fixed_tree.identify_element(px, y + height // 2) for px in range(x, x + width)]
        self.assertFalse(any(element.endswith("indicator") for element in elements))

        def pointer(sequence, code, state=0, *, button=True):
            _, top, _, height = view.tree.bbox(keys[code])
            x, y = lane.winfo_width()//2 if button else 2, top+height//2
            lane.event_generate(sequence, x=x, y=y, rootx=lane.winfo_rootx()+x, rooty=lane.winfo_rooty()+y, state=state)
            window.update()

        pointer("<ButtonPress-1>", "1")
        pointer("<ButtonRelease-1>", "1")
        self.assertFalse(view.tree.bbox(keys["1.1"]))
        pointer("<ButtonPress-1>", "1")
        pointer("<ButtonRelease-1>", "1")
        self.assertTrue(view.tree.bbox(keys["1.1"]))
        pointer("<ButtonPress-1>", "1", button=False)
        pointer("<B1-Motion>", "2", state=0x0100)
        self.assertEqual(view.tree.selection(), (keys["1"], keys["1.1"], keys["2"]))
        pointer("<ButtonRelease-1>", "2")
        self.assertEqual(view.tree.selection(), (keys["1"], keys["1.1"], keys["2"]))
        view._copy_rows()
        self.assertIn("一覧", window.clipboard_get())
        self.assertNotIn("リリース", window.clipboard_get())
        pointer("<ButtonPress-1>", "2", state=4)
        self.assertNotIn(keys["2"], view.tree.selection())
        pointer("<ButtonPress-1>", "2", state=1)
        self.assertEqual(view.tree.selection(), (keys["2"],))
        pointer("<ButtonPress-1>", "1", state=1)
        self.assertEqual(view.tree.selection(), (keys["1"], keys["1.1"], keys["2"]))
        with patch.object(view, "_ask_value", return_value="開発フェーズ"):
            view._group_selected_rows()
        group = next(str(item["id"]) for item in view.items if item["name"] == "開発フェーズ")
        self.assertEqual(view.tree.get_children(group), (keys["1"], keys["2"]))
        self.assertEqual(view.tree.parent(keys["1.1"]), keys["1"])
        self.assertEqual(view.tree.get_children(), (group, keys["3"]))
        view._undo()
        self.assertEqual(view.tree.get_children(), (keys["1"], keys["2"], keys["3"]))
        view._redo()
        self.assertEqual(view.tree.get_children(group), (keys["1"], keys["2"]))

    def test_wbs_clipboard_and_branch_duplicate_preserve_their_intended_scope(self):
        import tkinter as tk
        from wbshub.services import wbs_brief
        from wbshub.ui import theme
        from wbshub.ui.wbs_app import WBSHubApp

        with db.connect() as conn:
            tasks = wbs_brief.parse_tasks("1 | 実装\n1.1 | 一覧\n1.2 | 詳細 | | | | 1.1,2\n2 | 前提")
            project = wbs_brief.create_project(conn, "コピー", tasks=tasks)
            keys = {item["code"]: item["id"] for item in repository.get_work_items(conn, project["id"])}
            conn.execute("UPDATE work_item_dependencies SET dependency_type='SS',lag_days=2 WHERE predecessor_id=?",
                         (keys["1.1"],))
            conn.execute("UPDATE work_items SET status='done',progress_pct=100,actual_end=?,estimated_hours=4 WHERE id=?",
                         (clock.iso()[:10], keys["1.1"]))
        window = tk.Tk()
        self.addCleanup(window.destroy)
        theme.apply_theme(window)
        view = WBSHubApp(window, project).view
        window.update()

        def invoke_menu(label):
            def popup(menu, *_args):
                for index in range(menu.index("end")+1):
                    if menu.type(index) == "command" and menu.entrycget(index, "label") == label:
                        menu.invoke(index)
                        return
                self.fail(f"メニュー項目がありません: {label}")
            return patch.object(tk.Menu, "tk_popup", popup)

        def right_click(pane, key, column=None):
            box = pane.bbox(str(key), column) if column else view.tree.bbox(str(key))
            x, y = (box[0]+box[2]//2 if column else pane.winfo_width()//2), box[1]+box[3]//2
            pane.event_generate("<Button-3>", x=x, y=y, rootx=pane.winfo_rootx()+x, rooty=pane.winfo_rooty()+y)
            window.update()

        view._select_cells(keys["1.1"], 1)
        view._select_cells(keys["1.2"], 1, extend=True)
        window.update()
        with invoke_menu("コピー"):
            right_click(view.fixed_tree, keys["1.2"], "child_name")
        self.assertEqual(window.clipboard_get().splitlines(), ["一覧", "詳細"])

        window.clipboard_clear()
        window.clipboard_append("検索\n登録")
        with invoke_menu("作業名をまとめて追加"):
            right_click(view.operation_column, keys["1.1"])
        self.assertEqual([view.by_id[int(key)]["name"] for key in view.tree.get_children(str(keys["1"]))],
                         ["一覧", "検索", "登録", "詳細"])
        self.assertEqual(view.by_id[keys["1.2"]]["code"], "1.4")

        with invoke_menu("子作業を含めて複製"):
            right_click(view.operation_column, keys["1"])
        copy = next(item for item in view.items if item["name"] == "実装 (コピー)")
        self.assertEqual(view.tree.get_children()[:2], (str(keys["1"]), str(copy["id"])))
        self.assertEqual((copy["code"], view.by_id[keys["2"]]["code"]), ("2", "3"))
        children = [view.by_id[int(key)] for key in view.tree.get_children(str(copy["id"]))]
        self.assertEqual([item["name"] for item in children], ["一覧", "検索", "登録", "詳細"])
        self.assertTrue(all(item["code"].startswith(copy["code"] + ".") for item in children))
        self.assertEqual((children[0]["progress_pct"], children[0]["actual_end"], children[0]["estimated_hours"]), (0, None, 4))
        self.assertEqual({(edge["predecessor_id"], edge["dependency_type"], edge["lag_days"])
                          for edge in children[3]["predecessors"]},
                         {(children[0]["id"], "SS", 2), (keys["2"], "FS", 0)})
        view._undo()
        self.assertNotIn(copy["id"], view.by_id)
        view._redo()
        self.assertIn(copy["id"], view.by_id)
        self.assertEqual(view.by_id[children[3]["id"]]["predecessors"], children[3]["predecessors"])

        view.mode_choice.set("progress")
        view._switch_mode()
        window.update()
        window.clipboard_clear()
        window.clipboard_append("20\n40")
        with invoke_menu("貼り付け"):
            right_click(view.tree, children[0]["id"], "progress")
        self.assertEqual([view.by_id[item["id"]]["progress_pct"] for item in children[:2]], [20, 40])

    def test_wbs_plan_rows_paste_duplicate_and_group_where_they_are_shown(self):
        import tkinter as tk
        from wbshub.services import wbs_brief
        from wbshub.ui import theme
        from wbshub.ui.wbs_app import WBSHubApp

        with db.connect() as conn:
            tasks = wbs_brief.parse_tasks(
                "1 | 設計 | | 2026-08-03 | 2026-08-31\n1.1 | 画面 | | 2026-08-10 | 2026-08-12\n"
                "2 | 実装\n3 | 試験\n4 | 移行\n5 | リリース")
            project = wbs_brief.create_project(conn, "行操作", tasks=tasks)
            keys = {item["code"]: item["id"] for item in repository.get_work_items(conn, project["id"])}
            conn.execute("UPDATE work_items SET estimated_hours=6 WHERE id=?", (keys["2"],))
        window = tk.Tk()
        self.addCleanup(window.destroy)
        theme.apply_theme(window)
        view = WBSHubApp(window, project).view
        window.update()

        def select(*codes):
            view._select_operation_rows([keys[code] for code in codes], keys[codes[-1]])

        # Ctrl+D on a parent copies the whole branch right below it, with the dates it shows.
        select("1")
        view._duplicate_selected()
        copy = next(item for item in view.items if item["name"] == "設計 (コピー)")
        self.assertEqual((copy["code"], copy["planned_start"], copy["planned_end"]), ("2", "2026-08-10", "2026-08-12"))
        self.assertEqual([view.by_id[int(key)]["name"] for key in view.tree.get_children(str(copy["id"]))], ["画面"])
        view._undo()
        self.assertNotIn(copy["id"], view.by_id)

        # A single-row copy keeps its estimate, also after undo and redo.
        select("2")
        view._duplicate_selected()
        single = next(item for item in view.items if item["name"] == "実装 (コピー)")
        self.assertEqual((single["code"], single["estimated_hours"]), ("3", 6))
        view._undo()
        view._redo()
        self.assertEqual(view.by_id[single["id"]]["estimated_hours"], 6)
        view._undo()

        # Rows copied from the sheet are added below the selected row instead of being rejected.
        select("3")
        view._copy_rows()
        copied = window.clipboard_get()
        select("4")
        view._paste_rows(_text=copied)
        self.assertEqual([view.by_id[int(key)]["name"] for key in view.tree.get_children()],
                         ["設計", "実装", "試験", "移行", "試験", "リリース"])
        view._undo()

        # A heading row copied with the data is not added as a task.
        columns = [view._column_headings[view.tree["columns"][index]] for index in view._visible_column_indices()]
        select("4")
        view._paste_rows(_text="\t".join(columns[:2]) + "\n\t調整\n")
        self.assertEqual([view.by_id[int(key)]["name"] for key in view.tree.get_children()],
                         ["設計", "実装", "試験", "移行", "調整", "リリース"])
        view._undo()

        # Rows hidden by a filter between the selected rows stay outside the new group.
        view._depth_filter = 0
        view._column_filters["code"] = {"values": {"2", "3", "5"}, "query": ""}
        view.refresh()
        select("2", "3", "5")
        self.assertEqual(view._visible_item_ids(), [keys["2"], keys["3"], keys["5"]])
        with patch.object(view, "_ask_value", return_value="後工程"):
            view._group_selected_rows()
        view._clear_column_filters()
        group = next(item for item in view.items if item["name"] == "後工程")
        self.assertEqual(view.tree.get_children(str(group["id"])), (str(keys["2"]), str(keys["3"]), str(keys["5"])))
        self.assertEqual([view.by_id[int(key)]["name"] for key in view.tree.get_children()], ["設計", "後工程", "移行"])

        # Ctrl+click on the last selected row leaves nothing to copy.
        select("4")
        view._select_operation_rows([], keys["4"])
        self.assertEqual((view.tree.selection(), view.tree.focus()), ((), ""))

    def test_wbs_parent_plan_dates_follow_children_in_rows_details_and_gantt(self):
        import tkinter as tk
        from wbshub.services import wbs_brief
        from wbshub.ui import theme
        from wbshub.ui.wbs_app import WBSHubApp

        with db.connect() as conn:
            tasks = wbs_brief.parse_tasks(
                "1 | 開発 | | 2026-08-03 | 2026-08-31\n"
                "1.1 | 画面 | | 2026-08-03 | 2026-08-31\n"
                "1.1.1 | 一覧 | | 2026-08-10 | 2026-08-12\n"
                "1.1.2 | 詳細 | | 2026-08-11 | 2026-08-14\n"
                "1.2 | データ | | 2026-08-18\n"
                "1.3 | 未定\n"
                "2 | 試験"
            )
            project = wbs_brief.create_project(conn, "計画の集計", tasks=tasks)
        window = tk.Tk()
        self.addCleanup(window.destroy)
        theme.apply_theme(window)
        view = WBSHubApp(window, project).view
        window.update()
        keys = {item["code"]: item["id"] for item in view.items}

        def assert_dates(code, start, end):
            key = keys[code]
            self.assertEqual((view.by_id[key]["planned_start"], view.by_id[key]["planned_end"]), (start, end))
            self.assertEqual(view.timeline.ranges[key][:2], (clock.parse_date(start), clock.parse_date(end)))

        assert_dates("1", "2026-08-10", "2026-08-14")
        assert_dates("1.1", "2026-08-10", "2026-08-14")
        self.assertEqual(view.by_id[keys["1"]]["planned_duration"], 5)
        self.assertEqual(view.tree.set(str(keys["1"]), "due"), common.date_text("2026-08-14"))
        view.tree.selection_set(str(keys["1"]))
        window.update()
        editor = view.detail_editor
        editor.name_entry.insert("end", "（新）")
        editor._save()
        view._set_visible_columns((*view.tree["displaycolumns"], "name", "due"))
        planned_end = view.tree["columns"].index("due")
        view._select_cells(keys["1"], planned_end)
        self.assertEqual(view.management_editor.field, "planned_end")
        self.assertIsNone(view.management_editor.entry)
        with db.connect() as conn:
            stored = view._snapshot_work_item(conn, keys["1"])
            self.assertEqual((stored["planned_start"], stored["planned_end"], stored["planned_duration"]),
                             ("2026-08-10", "2026-08-14", 5))
            before = view._snapshot_work_item(conn, keys["1.1.2"])
            view._save_mode_values(conn, dict(before, planned_end="2026-08-21", planned_duration=None), before)
        view.refresh()
        window.update()
        assert_dates("1", "2026-08-10", "2026-08-21")
        assert_dates("1.1", "2026-08-10", "2026-08-21")
        self.assertEqual(view.tree.set(str(keys["1"]), "due"), "2026/08/21")
        self.assertIsNone(view.management_editor.entry)
        with db.connect() as conn:
            records.archive_work_item(conn, project["id"], keys["1.1.2"])
        view.refresh()
        window.update()
        assert_dates("1", "2026-08-10", "2026-08-12")
        assert_dates("1.1", "2026-08-10", "2026-08-12")
        with db.connect() as conn:
            records.archive_work_item(conn, project["id"], keys["1.1.1"])
        view.refresh()
        window.update()
        # A row that stops being a parent keeps the range it last showed, not its old typed dates.
        assert_dates("1.1", "2026-08-10", "2026-08-12")
        self.assertTrue(view.by_id[keys["1.1"]]["is_leaf"])

    def test_wbs_calendar_date_fields_display_and_accept_slashes(self):
        import tkinter as tk
        from wbshub.services import wbs_brief, work_calendar
        from wbshub.ui import theme
        from wbshub.ui.views.wbs import WorkCalendarDialog
        from wbshub.ui.wbs_app import WBSHubApp

        with db.connect() as conn:
            project = wbs_brief.create_project(conn, "稼働日の設定", tasks=[])
            work_calendar.save_calendar(conn, project["id"], [5, 6], "2026-11-01", "2026-11-30",
                                        [{"date": "2026-11-03", "name": "休日"}])
        window = tk.Tk()
        self.addCleanup(window.destroy)
        theme.apply_theme(window)
        hub = WBSHubApp(window, project)
        dialog = WorkCalendarDialog(window, hub, hub.view)
        self.assertEqual(dialog.start_entry.get(), "2026/11/01")
        self.assertEqual(dialog.end_entry.get(), "2026/11/30")
        self.assertEqual(dialog.holidays.get("1.0", "end-1c"), "2026/11/03,休日")
        dialog.end_entry.delete(0, "end")
        dialog.end_entry.insert(0, "2026/12/31")
        dialog._save()
        self.assertTrue(dialog.result)
        with db.connect() as conn:
            state = work_calendar.get_calendar(conn, project["id"])
        self.assertEqual(state["display_end"].isoformat(), "2026-12-31")
        self.assertIn("2026-11-03", state["holidays"])

    def test_wbs_workspace_calendar_selects_reference_and_task_dates(self):
        import tkinter as tk
        from wbshub.services import wbs_brief
        from wbshub.ui.wbs_app import WBSHubApp
        from wbshub.ui.wbs_date_picker import WorkspaceDatePicker

        with db.connect() as conn:
            project = wbs_brief.create_project(conn, "日付ピッカー", tasks=wbs_brief.parse_tasks(
                "1 | 設計 | | 2026-10-01 | 2026-10-05"
            ))
        window = tk.Tk()
        self.addCleanup(window.destroy)
        hub = WBSHubApp(window, project)
        view = hub.view
        window.update()

        def calendar():
            picker = view._workspace_forms[-1][0]
            self.assertIsInstance(picker, WorkspaceDatePicker)
            self.assertIs(picker.master, view.detail_panel)
            return picker

        hub._set_progress_date(clock.parse_date("2026/10/31"))
        self.assertEqual(hub.progress_calendar_button.cget("text"), "")
        self.assertTrue(hub.progress_calendar_button.cget("image"))
        hub.progress_calendar_button.invoke()
        picker = calendar()
        self.assertEqual(picker.caption.cget("text"), "2026/10")
        picker.next.invoke()
        picker.days[2].invoke()
        window.update()
        self.assertEqual(hub.progress_date_entry.get(), "2026/11/02")
        self.assertFalse(view._workspace_forms)

        item = view.items[0]
        view.tree.selection_set(str(item["id"]))
        window.update()
        editor = view.detail_editor
        editor.name_entry.insert("end", "（追記）")
        view._set_visible_columns((*view.tree["displaycolumns"], "name", "due"))
        view._select_cells(item["id"], view.tree["columns"].index("due"))
        window.update()
        manager = view.management_editor
        manager.entry.date_button.invoke()
        picker = calendar()
        picker.days[8].invoke()
        window.update()
        self.assertIs(view.management_editor, manager)
        self.assertEqual(manager.entry.get(), "2026/10/08")
        self.assertEqual(view.by_id[item["id"]]["name"], "設計（追記）")
        self.assertEqual(view.by_id[item["id"]]["planned_end"], "2026-10-05")
        manager.save()
        window.update()
        self.assertEqual(view.by_id[item["id"]]["planned_end"], "2026-10-08")

        hub._set_progress_date(clock.parse_date("2026/10/02"))
        view.mode_choice.set("progress")
        view._switch_mode()
        window.update()
        view._pick_task_date(view.by_id[item["id"]], "actual_start", clock.parse_date("2026/10/01"))
        calendar().days[2].invoke()
        window.update()
        self.assertEqual(view.by_id[item["id"]]["actual_start"], "2026-10-02")
        self.assertEqual(view.tree.set(str(item["id"]), "actual_start"), "2026/10/02")

    def test_wbs_progress_reference_date_schedules_and_centers_the_gantt(self):
        import tkinter as tk
        from datetime import date
        from wbshub.services import wbs_brief, wbs_review
        from wbshub.ui.wbs_app import WBSHubApp

        leap_day = date(2028, 2, 29)
        manual = date(2028, 4, 30)
        # The retired rules all fall back to today, even with a stored manual date.
        for rule in ("today", "month_start", "month_end", "next:1", "weekly:0"):
            self.assertEqual(wbs_review.progress_reference_date(rule, manual, today=leap_day), leap_day)
        self.assertEqual(wbs_review.progress_reference_date("manual", manual, today=leap_day), manual)
        with db.connect() as conn:
            project = wbs_brief.create_project(conn, "基準日のルール", tasks=wbs_brief.parse_tasks(
                "1 | 設計 | | 2028-02-28 | 2028-03-03"
            ))
        window = tk.Tk()
        self.addCleanup(window.destroy)
        with patch.object(clock, "today", return_value=leap_day):
            hub = WBSHubApp(window, project)
            view = hub.view
            window.update()
            timeline = view.timeline

            def assert_center(day):
                window.update()
                self.assertEqual(hub.progress_date_entry.get(), clock.human_date(day))
                self.assertAlmostEqual(timeline.x_for(day) + timeline.day_width/2 - timeline.canvasx(0),
                                       timeline.winfo_width()/2, delta=1)

            hub.progress_mode_menu.invoke(1)
            self.assertTrue(hub.progress_date_entry.instate(["readonly"]))
            self.assertTrue(hub.progress_calendar_button.instate(["disabled"]))
            assert_center(leap_day)
            hub.progress_mode_menu.invoke(0)
            self.assertFalse(hub.progress_date_entry.instate(["readonly"]))
            self.assertFalse(hub.progress_calendar_button.instate(["disabled"]))
            hub._set_progress_date(date(2028, 4, 30))
            assert_center(date(2028, 4, 30))
            view.mode_choice.set("structure")
            view._switch_mode()
            hub.progress_mode_menu.invoke(1)
            assert_center(leap_day)
            with db.connect() as conn:
                conn.execute("UPDATE wbs_view_settings SET settings_json=? WHERE project_id=?",
                             ('{"progress_date_rule": "month_end", "progress_date": "2028-04-30"}', project["id"]))
            hub._open_project(project)
            window.update()
            view = hub.view
            timeline = view.timeline
            self.assertEqual(view.progress_date_rule, "today")
            self.assertEqual(view.progress_date, date(2028, 4, 30))
            with patch.object(clock, "today", return_value=date(2028, 3, 1)):
                view.after_cancel(view._progress_date_job)
                hub._check_progress_reference_date(view)
                assert_center(date(2028, 3, 1))
                hub.progress_mode_menu.invoke(0)
                assert_center(date(2028, 4, 30))

    def test_wbs_modes_open_on_now_and_explain_their_filters_and_next_step(self):
        import tkinter as tk
        from types import SimpleNamespace
        from wbshub.services import wbs_brief, wbs_review
        from wbshub.ui import theme
        from wbshub.ui.wbs_app import WBSHubApp

        with db.connect() as conn:
            lines = [f"1.{index} | 完了{index} | | 2026-07-{index:02d} | 2026-07-{index:02d}" for index in range(1, 31)]
            tasks = wbs_brief.parse_tasks("\n".join([
                "1 | 過去", *lines, "2 | 現在", "2.1 | 進行中 | | 2026-10-01 | 2026-10-20",
                "2.2 | 遅れ | | 2026-09-20 | 2026-09-25", "3 | 未定", "3.1 | 日付なし",
            ]))
            project = wbs_brief.create_project(conn, "今を開く", tasks=tasks)
            keys = {row["code"]: row["id"] for row in conn.execute(
                "SELECT id,code FROM work_items WHERE project_id=?", (project["id"],))}
            conn.execute("UPDATE work_items SET status='done',progress_pct=100,actual_end=planned_end "
                         "WHERE project_id=? AND code LIKE '1.%'", (project["id"],))
            records.update_work_item(conn, keys["2.1"], None, 40, notify_mode="none")
        window = tk.Tk()
        self.addCleanup(window.destroy)
        theme.apply_theme(window)
        window.geometry("1400x520")
        with patch.object(clock, "today", return_value=clock.parse_date("2026-10-05")):
            hub = WBSHubApp(window, project)
            view = hub.view
            window.update()
            window.update()
            # Opens on "now": the in-progress task row and the reference date are in view.
            self.assertTrue(view.tree.bbox(str(keys["2.1"])))
            self.assertFalse(view.tree.bbox(str(keys["1.1"])))
            self.assertLessEqual(view.timeline.day_at(0), clock.parse_date("2026-10-05"))
            self.assertLessEqual(clock.parse_date("2026-10-05"), view.timeline.day_at(view.timeline.winfo_width() - 1))
            view.tree.yview_moveto(0)
            window.update()
            view._reveal_now()
            window.update()
            self.assertTrue(view.tree.bbox(str(keys["2.1"])))

            # Do: the period filter is visible and can be turned off.
            view.mode_choice.set("progress")
            view._switch_mode()
            window.update()
            self.assertTrue(view.period_toggle.winfo_ismapped())
            self.assertIn("表示期間の作業のみ", view.period_toggle.cget("text"))
            shown = len(view.rendered_ids)
            view.period_toggle.invoke()
            window.update()
            self.assertIn("すべての作業", view.period_toggle.cget("text"))
            self.assertEqual(len(view.rendered_ids), len(view.items))
            self.assertLess(shown, len(view.items))
            self.assertTrue(view.detail_panel.winfo_ismapped())
            self.assertIn("進捗を更新", view.detail_placeholder.cget("text"))
            self.assertEqual(str(view.progress_button.cget("style")), "Primary.TButton")

            view.mode_choice.set("structure")
            view._switch_mode()
            view._select_operation_rows([keys["2.2"]], keys["2.2"])
            view._move_selected_rows("Up")
            view.mode_choice.set("progress")
            view._switch_mode()
            window.update()
            view._undo()
            window.update()
            self.assertIn("Plan で行った", hub.notice.cget("text"))
            self.assertTrue(hub.notice_action.winfo_ismapped())
            hub.notice_action.invoke()
            window.update()
            self.assertEqual(view.work_mode, "structure")
            view._undo()
            self.assertEqual(view.by_id[keys["2.1"]]["code"], "2.1")

            # Plan: leaving a row saves its detail edits.
            view.tree.selection_set(str(keys["2.2"]))
            window.update()
            view.detail_editor.name_entry.insert("end", "（更新）")
            view.tree.selection_set(str(keys["2.1"]))
            window.update()
            window.update()
            self.assertEqual(view.by_id[keys["2.2"]]["name"], "遅れ（更新）")
            self.assertIn("自動保存", hub.notice.cget("text"))

            # The Gantt shows what dragging at the pointer would do.
            timeline = view.timeline
            view._reveal_now()
            window.update()
            _, top, _, height = view.tree.bbox(str(keys["2.1"]))
            x = int(timeline.x_for(clock.parse_date("2026-10-10")) - timeline.canvasx(0)) + 2
            self.assertEqual(timeline.hover_mode(SimpleNamespace(x=x, y=top + height // 2)), "move")
            timeline.hover(SimpleNamespace(x=x, y=top + height // 2))
            self.assertEqual(str(timeline.cget("cursor")), "fleur")

            # Disabled buttons explain why.
            view.mode_choice.set("progress")
            view._switch_mode()
            view.tree.selection_remove(*view.tree.selection())
            window.update()
            self.assertIn("1件選ぶ", view.progress_button._tooltip.current_text())
            self.assertIn("Plan", hub.members_button._tooltip.current_text())

    def test_wbs_risks_follow_shown_state_and_keep_panes_visible(self):
        import tkinter as tk
        from tkinter import ttk
        from wbshub.services import wbs_brief
        from wbshub.ui import theme
        from wbshub.ui.wbs_app import WBSHubApp

        with db.connect() as conn:
            tasks = wbs_brief.parse_tasks(
                "1 | 済み\n1.1 | 設計 | | 2026-09-01 | 2026-09-03\n"
                "2 | 遅れ\n2.1 | 少し遅れ | | 2026-09-25 | 2026-09-28\n2.2 | 大きく遅れ | | 2026-09-01 | 2026-09-05\n"
                "3 | 未定\n3.1 | 予定 | | 2026-11-01 | 2026-11-02")
            project = wbs_brief.create_project(conn, "リスクの判定", tasks=tasks)
            keys = {row["code"]: row["id"] for row in conn.execute(
                "SELECT id,code FROM work_items WHERE project_id=?", (project["id"],))}
            conn.execute("UPDATE work_items SET status='done',progress_pct=100,actual_start='2026-09-01',"
                         "actual_end='2026-09-03' WHERE id=?", (keys["1.1"],))
        window = tk.Tk()
        self.addCleanup(window.destroy)
        theme.apply_theme(window)
        window.geometry("1400x600")
        with patch.object(clock, "today", return_value=clock.parse_date("2026-10-05")):
            hub = WBSHubApp(window, project)
            view = hub.view
            window.update()
            # Risks use the shown state: a finished category is not overdue, and categories do not repeat tasks.
            ids = [risk["id"] for risk in hub.risks]
            self.assertNotIn(keys["1"], ids)
            self.assertNotIn(keys["1.1"], ids)
            self.assertNotIn(keys["2"], ids)
            self.assertEqual(ids[:2], [keys["2.2"], keys["2.1"]])  # the longest overdue comes first

            # The risk list shares the sheet with the management and Gantt panes.
            panes = view.sheet_panes
            from wbshub.ui.widgets import Modal
            with patch.object(Modal, "show", lambda dialog: None):  # keep the list open without waiting on it
                hub._show_risks()
            window.update()
            # Opening the list recomputes the risks; categories still stay out.
            self.assertNotIn(keys["2"], [risk["id"] for risk in hub.risks])
            dialog = view._workspace_forms[-1][0]
            self.assertTrue(panes.hosts["management"].winfo_ismapped())
            self.assertTrue(panes.hosts["gantt"].winfo_ismapped())
            self.assertEqual([child.cget("text") for child in dialog.footer.winfo_children()
                              if isinstance(child, ttk.Button)], ["リスクを追加", "選んだ作業を開く"])
            table = dialog.tree
            self.assertEqual(table["columns"], ("kind", "task", "overdue", "reason"))
            self.assertTrue(all(str(table.heading(col, "anchor")) == "w" for col in table["columns"]))
            first = table.get_children()[0]
            self.assertEqual(table.set(first, "kind"), "課題")
            cell = next(cell for cell in dialog.task_cells if cell.row == first)
            path, name = cell.find_all()
            self.assertIn("2.2　遅れ", cell.itemcget(path, "text"))
            self.assertEqual(cell.itemcget(name, "text"), "大きく遅れ")
            self.assertNotEqual(cell.itemcget(path, "font"), cell.itemcget(name, "font"))
            self.assertEqual(table.set(first, "overdue"), f"{hub.risks[0]['overdue_days']}日")
            self.assertLess(dialog.upper.winfo_rooty(), dialog.lower.winfo_rooty())
            grid = [line for line in table.winfo_children() if line.winfo_ismapped()]
            self.assertTrue(any(line.winfo_width() == 1 and line.winfo_height() > 1 for line in grid))
            self.assertTrue(any(line.winfo_height() == 1 and line.winfo_width() > 1 for line in grid))

            from wbshub.services import wbs_review

            table.selection_set(str(keys["2.2"]))
            window.update()
            panel = dialog.selected_review
            self.assertEqual(panel.item["id"], keys["2.2"])
            panel.strategy_vars["unblock"].set(True)
            panel.impact_vars["schedule"].set(True)
            panel.note.insert("1.0", "担当者と確認する")
            panel.save_check()
            self.assertEqual(len(panel.candidates), 1)
            panel.save_policy()
            table.selection_set(str(keys["2.1"]))
            window.update()
            panel = dialog.selected_review
            self.assertFalse(panel.candidates)
            panel.method.set(wbs_review.STRATEGIES["reschedule"])
            panel.save_policy(direct=True)
            with db.connect() as conn:
                approved = {row["source_id"]: row for row in wbs_review.reviews(conn, project["id"]) if row["approved_at"]}
            self.assertEqual(approved[keys["2.2"]]["impact_scopes"], "schedule")
            self.assertEqual(approved[keys["2.1"]]["strategy"], "reschedule")
            dialog._add_risk()
            editor = view._workspace_forms[-1][0]
            editor.task.set(next(label for label, key in editor.tasks.items() if key == keys["3.1"]))
            editor.description.insert("1.0", "調達が遅れる可能性")
            editor.save()
            window.update()
            manual = table.selection()[0]
            self.assertEqual(table.set(manual, "kind"), "リスク")
            self.assertEqual(table.set(manual, "reason"), "調達が遅れる可能性")
            self.assertEqual(dialog.selected_review.item["id"], keys["3.1"])
            self.assertIn("登録したリスク　調達が遅れる可能性", dialog.selected_review.context)
            from wbshub.services import project_files
            with db.connect() as conn:
                original, = wbs_review.manual_risks(conn, project["id"])
                imported = project_files.import_project(conn, project_files.export_project(conn, project["id"]))
                restored, = wbs_review.manual_risks(conn, imported["id"])
                self.assertEqual(restored["description"], original["description"])
                task = conn.execute("SELECT project_id,code FROM work_items WHERE id=?", (restored["task_id"],)).fetchone()
                self.assertEqual(tuple(task), (imported["id"], "3.1"))
            dialog.cancel()
            window.update()
            self.assertFalse({"management", "gantt"} & panes.minimized)

            # The status filter lists states in the order of work and filters the sheet as boxes change.
            view._show_column_filter("status")
            window.update()
            panel = view.column_filter_panel
            checks = [widget for frame in panel.winfo_children() for canvas in frame.winfo_children()
                      if isinstance(canvas, tk.Canvas) for inner in canvas.winfo_children()
                      for widget in inner.winfo_children() if isinstance(widget, ttk.Checkbutton)]
            labels = [widget.cget("text") for widget in checks]
            self.assertEqual(labels, sorted(labels, key=["未着手", "着手中", "完了", "計画未設定"].index))
            done = next(widget for widget in checks if widget.cget("text") == "完了")
            done.invoke()
            window.after(400)  # the sheet follows the change once typing or clicking settles
            window.update()
            self.assertNotIn(keys["1.1"], view.rendered_ids)
            self.assertIsNotNone(view.column_filter_panel)
            view._close_workspace_filter()
            view._clear_column_filters()


            # Errors stand out as a band.
            hub.toast("保存できませんでした", "error")
            self.assertEqual(str(hub.notice.cget("bg")), theme.COLORS["red_soft"])
            hub._settle_notice()
            self.assertEqual(str(hub.notice.cget("bg")), theme.COLORS["bg"])

    def test_wbs_progress_reference_date_draws_progress_line_in_do_mode(self):
        import tkinter as tk
        from types import SimpleNamespace
        from wbshub.services import wbs_brief
        from wbshub.ui import theme
        from wbshub.ui.wbs_app import WBSHubApp

        with db.connect() as conn:
            tasks = wbs_brief.parse_tasks(
                "1 | 開発\n1.1 | 遅れ | | 2026-10-01 | 2026-10-07\n"
                "1.2 | 先行 | | 2026-10-01 | 2026-10-07\n"
                "1.3 | 今後 | | 2026-10-20 | 2026-10-22\n"
                "1.4 | 完了 | | 2026-10-01 | 2026-10-02\n"
                "1.5 | 前倒し完了 | | 2026-10-01 | 2026-10-06\n"
                "1.6 | 基準日よりあとに完了 | | 2026-10-01 | 2026-10-08"
            )
            project = wbs_brief.create_project(conn, "稲妻線", tasks=tasks)
            another = wbs_brief.create_project(conn, "別プロジェクト", tasks=[])
            for code, percent in (("1.1", 20), ("1.2", 80), ("1.4", 100)):
                key = conn.execute("SELECT id FROM work_items WHERE project_id=? AND code=?",
                                   (project["id"], code)).fetchone()[0]
                records.update_work_item(conn, key, None, percent, notify_mode="none")
            for code, finished in (("1.5", "2026-10-03"), ("1.6", "2026-10-08")):
                conn.execute("UPDATE work_items SET status='done', progress_pct=100, actual_end=? "
                             "WHERE project_id=? AND code=?", (finished, project["id"], code))
        window = tk.Tk()
        self.addCleanup(window.destroy)
        theme.apply_theme(window)
        hub = WBSHubApp(window, project)
        view = hub.view
        timeline = view.timeline
        window.update()
        entry = hub.progress_date_entry
        self.assertGreater(entry.winfo_rootx(), hub.project_button.winfo_rootx())
        self.assertEqual(entry.get(), clock.human_date(clock.today()))
        self.assertTrue(entry.instate(["readonly"]))
        hub.progress_mode_menu.invoke(0)
        self.assertFalse(entry.instate(["readonly"]))
        day = clock.parse_date("2026-10-03")
        entry.delete(0, "end")
        entry.insert(0, day.isoformat())
        hub._apply_progress_date(SimpleNamespace(widget=entry))
        window.update()
        self.assertEqual(entry.get(), clock.human_date(day))
        self.assertFalse(timeline.find_withtag("progress_line"))
        with patch.object(hub, "toast") as toast:
            entry.delete(0, "end")
            entry.insert(0, "2026/13/03")
            hub._apply_progress_date(SimpleNamespace(widget=entry))
        self.assertIn("yyyy/mm/dd", toast.call_args.args[0])
        self.assertEqual(entry.get(), clock.human_date(day))

        baseline = timeline.x_for(day) + timeline.day_width/2
        plan_start = timeline.x_for(clock.parse_date("2026-10-01"))
        view.mode_choice.set("progress")
        view._switch_mode()
        window.update()
        line, = timeline.find_withtag("progress_line")
        self.assertEqual(timeline.coords(line)[0], baseline)
        coords = timeline.coords(line)
        points = list(zip(coords[::2], coords[1::2]))
        peaks = [x for x, _ in points if x != baseline]
        self.assertEqual(len(peaks), 3)
        self.assertAlmostEqual(peaks[0], plan_start + 7 * timeline.day_width * .2)
        self.assertAlmostEqual(peaks[1], plan_start + 7 * timeline.day_width * .8)
        self.assertEqual(peaks[2], plan_start + 6 * timeline.day_width)
        delayed, = timeline.find_withtag("delayed_progress_line")
        late_index = next(i for i, (x, _) in enumerate(points) if x == peaks[0])
        late_x, late_y = points[late_index]
        ahead_x, ahead_y = points[late_index + 1]
        self.assertEqual(ahead_x, peaks[1])
        crossing_y = late_y + (ahead_y - late_y) * (baseline - late_x) / (ahead_x - late_x)
        self.assertEqual(timeline.coords(delayed)[2:], [late_x, late_y, baseline, crossing_y])
        self.assertEqual(timeline.itemcget(delayed, "fill"), theme.COLORS["red"])
        self.assertEqual(float(timeline.itemcget(delayed, "width")), 1)
        self.assertEqual(float(timeline.itemcget(line, "width")), 1)

        with patch.object(type(view), "progress_reference_date", clock.parse_date("2026-10-06")):
            timeline.redraw()
            window.update()
            line, = timeline.find_withtag("progress_line")
            moved_baseline = timeline.coords(line)[0]
            self.assertEqual(len([x for x in timeline.coords(line)[::2] if x != moved_baseline]), 2)

        hub._open_project(another)
        window.update()
        self.assertEqual(hub.progress_date_entry.get(), clock.human_date(clock.today()))
        hub._open_project(project)
        window.update()
        self.assertEqual(hub.progress_date_entry.get(), clock.human_date(day))

    def test_wbs_task_state_and_delay_follow_dates_and_reference_day(self):
        import tkinter as tk
        from wbshub.services import wbs_brief
        from wbshub.ui.views.wbs import UpdateWorkItemDialog
        from wbshub.ui.wbs_app import WBSHubApp

        with db.connect() as conn:
            project = wbs_brief.create_project(conn, "状態と遅延", tasks=wbs_brief.parse_tasks(
                "1 | 計画なし\n2 | 未着手 | | 2026-10-04 | 2026-10-06\n"
                "3 | 開始が遅れた | | 2026-10-03 | 2026-10-06\n"
                "4 | 期限を過ぎた | | 2026-10-01 | 2026-10-02\n"
                "5 | 完了日あり | | 2026-10-01 | 2026-10-02"
            ))
            conn.execute("UPDATE work_items SET actual_start='2026-10-04' WHERE project_id=? AND code='3'", (project["id"],))
            conn.execute("UPDATE work_items SET actual_start='2026-10-01' WHERE project_id=? AND code='4'", (project["id"],))
            conn.execute("UPDATE work_items SET actual_end='2026-10-03' WHERE project_id=? AND code='5'", (project["id"],))
        window = tk.Tk()
        self.addCleanup(window.destroy)
        hub = WBSHubApp(window, project)
        view = hub.view
        hub._set_progress_date(clock.parse_date("2026-10-04"))
        window.update()
        keys = {item["code"]: item["id"] for item in view.items}

        def row(code):
            return tuple(view.tree.set(str(keys[code]), column) for column in ("status", "delay"))

        self.assertIn("delay", view.tree["displaycolumns"])
        self.assertEqual([row(code) for code in ("1", "2", "3", "4", "5")],
                         [("計画未設定", ""), ("未着手", "着手遅延"), ("着手中", "着手遅延"),
                          ("着手中", "完了遅延"), ("完了", "")])
        hub._set_progress_date(clock.parse_date("2026-10-07"))
        window.update()
        self.assertEqual(row("3"), ("着手中", "完了遅延"))
        view.status_combo.set("完了")
        self.assertEqual(view._filtered_ids(), {keys["5"]})
        view.status_combo.set("すべて")
        sheet = view._gantt_export_sheet(view.items, view.timeline.calendar)
        self.assertEqual(sheet["rows"][2][sheet["headers"].index("遅延")], "完了遅延")

        hub._set_progress_date(clock.parse_date("2026-10-04"))
        view.mode_choice.set("progress")
        view._switch_mode()
        window.update()
        view._begin_cell_edit(keys["2"], "#3")
        self.assertIsNone(view._inline_editor)
        view._begin_cell_edit(keys["2"], "#4")
        editor = view._inline_editor["widget"]
        editor.delete(0, "end")
        editor.insert(0, "30")
        with patch.object(clock, "today", return_value=clock.parse_date("2026-10-04")):
            view._commit_inline_edit()
        self.assertTrue(view._inline_commit_ok)
        self.assertEqual(view.by_id[keys["2"]]["actual_start"], "2026-10-04")
        self.assertEqual(row("2"), ("着手中", ""))
        dialog = UpdateWorkItemDialog(view, view.by_id[keys["2"]])
        self.assertFalse(hasattr(dialog, "status_combo"))
        with patch.object(clock, "today", return_value=clock.parse_date("2026-10-05")):
            dialog.progress_var.set(100)
            self.assertEqual(dialog.automatic_status.cget("text"), "完了")
            dialog._save()
        self.assertTrue(dialog.result)
        view.refresh()
        self.assertEqual(view.by_id[keys["2"]]["actual_end"], "2026-10-05")
        self.assertEqual(row("2"), ("完了", ""))

    def test_wbs_parent_actual_dates_follow_all_descendant_tasks(self):
        import tkinter as tk
        from wbshub.services import wbs_brief
        from wbshub.ui import theme
        from wbshub.ui.wbs_app import WBSHubApp

        with db.connect() as conn:
            tasks = wbs_brief.parse_tasks(
                "1 | 開発\n1.1 | 画面\n1.1.1 | 一覧 | | 2026-10-01 | 2026-10-05\n"
                "1.1.2 | 詳細 | | 2026-10-01 | 2026-10-05"
            )
            project = wbs_brief.create_project(conn, "実績日の集計", tasks=tasks)
            conn.execute("UPDATE work_items SET actual_start='2026-09-01', actual_end='2026-09-30' "
                         "WHERE project_id=? AND code IN ('1', '1.1')", (project["id"],))
        window = tk.Tk()
        self.addCleanup(window.destroy)
        theme.apply_theme(window)
        view = WBSHubApp(window, project).view
        window.update()
        keys = {item["code"]: item["id"] for item in view.items}
        view.mode_choice.set("progress")
        view._switch_mode()
        view._set_visible_columns(("code", "name", "status", "progress", "actual_start", "actual_end"))
        window.update()

        def assert_parent_dates(start, end):
            for code in ("1", "1.1"):
                key = keys[code]
                self.assertEqual((view.by_id[key]["actual_start"], view.by_id[key]["actual_end"]), (start, end))
                self.assertEqual(view.tree.set(str(key), "actual_start"), common.date_text(start))
                self.assertEqual(view.tree.set(str(key), "actual_end"), common.date_text(end))
                self.assertEqual(view.timeline.ranges[key][2], clock.parse_date(start))
                if end:
                    self.assertEqual(view.timeline.ranges[key][3], clock.parse_date(end))
            sheet = view._gantt_export_sheet(view.items, view.timeline.calendar)
            for row in sheet["rows"][:2]:
                self.assertEqual(row[sheet["headers"].index("実績完了")], common.date_text(end))

        def set_date(code, field, value):
            self.assertTrue(view._set_actual_date(view.by_id[keys[code]], field, value))
            window.update()

        assert_parent_dates(None, None)
        set_date("1.1.1", "actual_start", "2026-10-02")
        set_date("1.1.1", "actual_end", "2026-10-04")
        assert_parent_dates("2026-10-02", None)
        set_date("1.1.2", "actual_start", "2026-10-01")
        assert_parent_dates("2026-10-01", None)
        set_date("1.1.2", "actual_end", "2026-10-03")
        assert_parent_dates("2026-10-01", "2026-10-04")
        end_index = view.tree["columns"].index("actual_end")
        view._begin_cell_edit(str(keys["1"]), f"#{end_index + 1}")
        self.assertIsNone(view._inline_editor)
        set_date("1.1.2", "actual_end", None)
        assert_parent_dates("2026-10-01", None)
        set_date("1.1.2", "actual_start", None)
        assert_parent_dates("2026-10-02", None)

    def test_wbs_gantt_category_labels_have_background_at_visible_start_only(self):
        import tkinter as tk
        from wbshub.services import wbs_brief
        from wbshub.ui import theme
        from wbshub.ui.wbs_app import WBSHubApp

        with db.connect() as conn:
            tasks = wbs_brief.parse_tasks(
                "1 | 過去\n1.1 | 設計 | | 2026-10-01 | 2026-10-03\n"
                "2 | 継続\n2.1 | 実装 | | 2026-10-02 | 2026-11-20\n"
                "3 | 現在\n3.1 | 試験 | | 2026-10-19 | 2026-10-22\n"
                "4 | 未来\n4.1 | 移行 | | 2026-11-25 | 2026-11-26\n"
                "5 | 未定\n5.1 | 調査"
            )
            project = wbs_brief.create_project(conn, "ガントの分類名", tasks=tasks)
        window = tk.Tk()
        self.addCleanup(window.destroy)
        theme.apply_theme(window)
        view = WBSHubApp(window, project).view
        window.update()
        timeline = view.timeline
        view.tree.selection_remove(*view.tree.selection())
        scroll_gantt_to(window, timeline, "2026-10-01")

        def label(code):
            return next(item for item in timeline.find_withtag("task_label")
                        if timeline.itemcget(item, "text").startswith(f"{code}  "))

        def has_background(item):
            _, y = timeline.coords(item)
            return any(top < y < bottom for _, top, _, bottom in [
                timeline.coords(background) for background in timeline.find_withtag("task_label_bg")
            ])

        self.assertTrue(has_background(label("1")))
        days = (timeline.calendar["display_end"] - timeline.calendar["display_start"]).days + 1
        timeline.xview_moveto(timeline.x_for(clock.parse_date("2026-10-16")) / (timeline.day_width * days))
        window.update()
        for code in ("1", "2", "4", "5"):
            with self.subTest(code=code):
                self.assertEqual(timeline.coords(label(code))[0], timeline.canvasx(0)+6)
                self.assertFalse(has_background(label(code)))
        self.assertTrue(has_background(label("3")))
        _, y = timeline.coords(label("2"))
        self.assertTrue(any(x < timeline.canvasx(0) < right and top < y < bottom
                            for x, top, right, bottom in map(timeline.coords, timeline.find_withtag("category_bar"))))

    def test_wbs_gantt_context_menu_sets_and_clears_plan_dates(self):
        import tkinter as tk
        from wbshub.services import wbs_brief
        from wbshub.ui.wbs_app import WBSHubApp

        with db.connect() as conn:
            project = wbs_brief.create_project(conn, "ガントの計画日", tasks=wbs_brief.parse_tasks(
                "1 | 設計\n1.1 | 実装\n2 | 移行 | | 2026-10-01 | 2026-10-31"
            ))
        window = tk.Tk()
        self.addCleanup(window.destroy)
        view = WBSHubApp(window, project).view
        window.update()
        timeline = view.timeline
        key = next(item["id"] for item in view.items if item["code"] == "1.1")
        parent = view.by_id[key]["parent_id"]
        menu = timeline.date_menu
        start, end = "2026-10-02", "2026-10-03"

        def right_click(item_id, day):
            _, y, _, height = view.tree.bbox(str(item_id))
            x = int(timeline.x_for(clock.parse_date(day)) - timeline.canvasx(0)) + 2
            with patch.object(tk.Menu, "tk_popup") as popup:
                timeline.event_generate("<Button-3>", x=x, y=y+height//2)
            return popup.called

        def assert_plan(begin, finish):
            window.update()
            task = view.by_id[key]
            self.assertEqual((task["planned_start"], task["planned_end"], task["actual_start"], task["actual_end"]),
                             (begin, finish, None, None))
            self.assertEqual(timeline.ranges[key][:2], (clock.parse_date(begin), clock.parse_date(finish)))
            self.assertEqual(view.tree.set(str(key), "plan_start"), clock.human_date(begin))
            self.assertEqual(view.tree.set(str(key), "due"), clock.human_date(finish))
            self.assertEqual(view.by_id[parent]["planned_end"], finish)

        self.assertFalse(right_click(parent, start))
        self.assertTrue(right_click(key, start))
        self.assertEqual(menu.entrycget(0, "label"), "2026/10/02")
        self.assertEqual(menu.entrycget(2, "label"), "計画開始")
        self.assertEqual(menu.entrycget(3, "state"), "disabled")
        menu.invoke(2)
        assert_plan(start, None)
        self.assertTrue(right_click(key, end))
        self.assertEqual(menu.entrycget(3, "label"), "計画完了")
        menu.invoke(3)
        assert_plan(start, end)
        self.assertTrue(right_click(key, end))
        self.assertEqual(menu.entrycget(3, "label"), "計画完了解除")
        menu.invoke(3)
        assert_plan(start, None)
        view._undo()
        assert_plan(start, end)
        self.assertTrue(right_click(key, start))
        self.assertEqual(menu.entrycget(2, "label"), "計画開始解除（完了も解除）")
        menu.invoke(2)
        assert_plan(None, None)

    def test_wbs_gantt_context_menu_sets_and_clears_actual_dates(self):
        import tkinter as tk
        from wbshub.services import wbs_brief
        from wbshub.ui import theme
        from wbshub.ui.wbs_app import WBSHubApp

        with db.connect() as conn:
            tasks = wbs_brief.parse_tasks(
                "1 | 設計\n1.1 | 実装 | | 2026-10-02 | 2026-10-03\n"
                "2 | 移行 | | 2026-11-20 | 2026-11-20"
            )
            project = wbs_brief.create_project(conn, "ガントの実績日", tasks=tasks)
        window = tk.Tk()
        self.addCleanup(window.destroy)
        theme.apply_theme(window)
        view = WBSHubApp(window, project).view
        window.update()
        timeline = view.timeline
        scroll_gantt_to(window, timeline, "2026-10-02")
        key = next(item["id"] for item in view.items if item["code"] == "1.1")
        parent = view.by_id[key]["parent_id"]
        menu = timeline.date_menu

        def right_click(item_id, day):
            _, y, _, h = view.tree.bbox(str(item_id))
            x = int(timeline.x_for(clock.parse_date(day)) - timeline.canvasx(0)) + 3
            self.assertTrue(0 <= x < timeline.winfo_width())
            with patch.object(tk.Menu, "tk_popup") as popup:
                timeline.event_generate("<Button-3>", x=x, y=y+h//2)
            return popup.called

        def open_menu(day, start, finish):
            self.assertTrue(right_click(key, day))
            self.assertEqual(view.tree.selection(), (str(key),))
            self.assertEqual(menu.entrycget(0, "label"), clock.human_date(day))
            self.assertEqual(menu.entrycget(2, "label"), start)
            self.assertEqual(menu.entrycget(3, "label"), finish)

        def assert_values(start, end, status, progress):
            with db.connect() as conn:
                row = conn.execute(
                    "SELECT actual_start, actual_end, status, progress_pct, planned_start, planned_end "
                    "FROM work_items WHERE id=?", (key,),
                ).fetchone()
            self.assertEqual(tuple(row), (start, end, status, progress, "2026-10-02", "2026-10-03"))
            self.assertEqual(view.tree.set(str(key), "actual_start"), clock.human_date(start))
            self.assertEqual(view.tree.set(str(key), "actual_end"), clock.human_date(end))

        def edit_actual_cell(field, value):
            index = view.tree["columns"].index(field)
            view._begin_cell_edit(str(key), f"#{index + 1}")
            editor = view._inline_editor["widget"]
            self.assertEqual(editor.get(), clock.human_date(view.by_id[key][field], default=""))
            editor.delete(0, "end")
            editor.insert(0, value)
            view._commit_inline_edit()
            self.assertTrue(view._inline_commit_ok)
            window.update()

        start, end = "2026-10-03", "2026-10-04"
        view.mode_choice.set("structure")
        view._switch_mode()
        window.update()
        # Plan offers planning dates. Actual dates are available in Do.
        open_menu(start, "計画開始解除（完了も解除）", "計画完了解除")
        view.mode_choice.set("progress")
        view._switch_mode()
        view._set_visible_columns(("code", "name", "status", "progress", "actual_start", "actual_end"))
        window.update()
        width = timeline.x_for(timeline.calendar["display_end"]) + timeline.day_width
        timeline.xview_moveto(timeline.x_for(clock.parse_date("2026-10-02")) / width)
        window.update()
        self.assertFalse(right_click(parent, start))
        open_menu(start, "開始", "完了")
        menu.invoke(2)
        window.update()
        assert_values(start, None, "in_progress", 0)
        open_menu("2026-10-02", "開始解除", "完了")
        with patch.object(view, "_show_error") as error:
            menu.invoke(3)
        error.assert_called_once()
        window.update()
        assert_values(start, None, "in_progress", 0)
        open_menu(end, "開始解除", "完了")
        menu.invoke(3)
        window.update()
        assert_values(start, end, "done", 100)
        open_menu(end, "開始解除", "完了解除")
        menu.invoke(3)
        window.update()
        assert_values(start, None, "in_progress", 0)
        open_menu(start, "開始解除", "完了")
        menu.invoke(2)
        window.update()
        assert_values(None, None, "not_started", 0)
        self.assertFalse(timeline.find_withtag("task_actual"))

        edit_actual_cell("actual_start", start)
        open_menu(start, "開始解除", "完了")
        assert_values(start, None, "in_progress", 0)
        edit_actual_cell("actual_end", end.replace("-", "/"))
        open_menu(end, "開始解除", "完了解除")
        assert_values(start, end, "done", 100)
        _, y, _, height = view.tree.bbox(str(key))
        line, = [timeline.coords(tag) for tag in timeline.find_withtag("task_actual")
                 if y < timeline.coords(tag)[1] < y + height]
        self.assertEqual(line[::2], [timeline.x_for(clock.parse_date(start)),
                                     timeline.x_for(clock.parse_date(end)) + timeline.day_width])
        edit_actual_cell("actual_end", "")
        open_menu(end, "開始解除", "完了")
        assert_values(start, None, "in_progress", 0)

    def test_wbs_gantt_drag_previews_average_progress_for_all_ancestors(self):
        import tkinter as tk
        from wbshub.services import wbs_brief
        from wbshub.ui.wbs_app import WBSHubApp

        with db.connect() as conn:
            project = wbs_brief.create_project(conn, "進捗ドラッグ", tasks=wbs_brief.parse_tasks(
                "1 | 計画\n1.1 | 設計\n1.1.1 | 画面 | | 2026-10-01 | 2026-10-03\n"
                "1.1.2 | 帳票 | | 2026-10-01 | 2026-10-03\n1.2 | 確認 | | 2026-10-01 | 2026-10-03"
            ))
            conn.execute("ALTER TABLE work_items ADD COLUMN weight REAL NOT NULL DEFAULT 1")
            # Legacy weights are ignored; siblings count equally.
            for code, weight, percent in (("1.1", 2, 0), ("1.1.2", 3, 20), ("1.2", 1, 40)):
                conn.execute("UPDATE work_items SET weight=?, progress_pct=? WHERE project_id=? AND code=?",
                             (weight, percent, project["id"], code))
        window = tk.Tk()
        self.addCleanup(window.destroy)
        view = WBSHubApp(window, project).view
        view.mode_choice.set("progress")
        view._switch_mode()
        window.update()
        timeline = view.timeline
        tree = view.tree
        rows = {item["code"]: str(item["id"]) for item in view.items}
        root, parent, task = (rows[code] for code in ("1", "1.1", "1.1.1"))
        _, top, _, height = tree.bbox(task)
        y = top + 2 * height // 3
        start = timeline.x_for(clock.parse_date("2026-10-01"))
        width = timeline.day_width * 3
        x = round(start - timeline.canvasx(0))

        def point(fraction):
            return x + round(width * fraction)

        def assert_progress(expected):
            self.assertEqual(tuple(tree.set(row, "progress") for row in (root, parent, task)),
                             tuple(f"{value}%" for value in expected))
            for row, percent in zip((root, parent), expected):
                _, top, _, height = tree.bbox(row)
                bar, = [timeline.coords(tag) for tag in timeline.find_withtag("category_progress")
                        if top < timeline.coords(tag)[1] < top + height]
                expected_end = start+1+(width-2)*percent/100 if row == root else start+width*percent/100
                self.assertAlmostEqual(bar[2], expected_end)

        assert_progress((25, 10, 0))
        timeline.event_generate("<ButtonPress-1>", x=x+2, y=y)
        timeline.event_generate("<B1-Motion>", x=point(.8), y=y)
        window.update()
        assert_progress((45, 50, 80))
        with db.connect() as conn:
            self.assertEqual(conn.execute("SELECT progress_pct FROM work_items WHERE id=?", (int(task),)).fetchone()[0], 0)
        timeline.focus_force()
        timeline.event_generate("<Escape>")
        window.update()
        assert_progress((25, 10, 0))
        timeline.event_generate("<ButtonPress-1>", x=x+2, y=y)
        timeline.event_generate("<B1-Motion>", x=point(.4), y=y)
        window.update()
        assert_progress((35, 30, 40))
        timeline.event_generate("<ButtonRelease-1>", x=point(.4), y=y)
        window.update()
        assert_progress((35, 30, 40))
        self.assertEqual(view.by_id[int(task)]["progress_pct"], 40)

    def test_wbs_gantt_keeps_newly_completed_rows_until_horizontal_scroll(self):
        import tkinter as tk
        from wbshub.services import wbs_brief
        from wbshub.ui import theme
        from wbshub.ui.wbs_app import WBSHubApp

        with db.connect() as conn:
            project = wbs_brief.create_project(conn, "ガントの進捗更新", tasks=wbs_brief.parse_tasks(
                "1 | 設計\n1.1 | 画面 | | 2026-10-01 | 2026-10-03\n"
                "1.2 | 帳票 | | 2026-10-01 | 2026-10-03\n"
                "2 | 移行 | | 2026-11-20 | 2026-11-20"
            ))
        window = tk.Tk()
        self.addCleanup(window.destroy)
        theme.apply_theme(window)
        view = WBSHubApp(window, project).view
        window.update()
        timeline = view.timeline
        rows = {item["code"]: str(item["id"]) for item in view.items}
        parent, tasks = rows["1"], (rows["1.1"], rows["1.2"])
        view.mode_choice.set("progress")
        view._switch_mode()
        scroll_gantt_to(window, timeline, "2026-10-01")
        timeline.apply_period_rows()
        window.update()
        end_date = clock.parse_date("2026-11-20")
        self.assertGreater(end_date, timeline.day_at(timeline.winfo_width()-1))

        with patch.object(clock, "today", return_value=end_date):
            for row in tasks:
                _, top, _, height = view.tree.bbox(row)
                y = top + 2 * height // 3
                left = int(timeline.x_for(clock.parse_date("2026-10-01")) - timeline.canvasx(0))
                right = left + 3 * timeline.day_width
                timeline.event_generate("<ButtonPress-1>", x=left+3, y=y)
                timeline.event_generate("<B1-Motion>", x=right, y=y)
                timeline.event_generate("<ButtonRelease-1>", x=right, y=y)
                window.update()
                self.assertEqual(view.by_id[int(row)]["progress_pct"], 100)
                self.assertEqual(view.by_id[int(row)]["actual_end"], end_date.isoformat())
                self.assertEqual(view.tree.selection(), (row,))
        self.assertTrue(all(view.tree.exists(row) for row in (parent, *tasks)))

        initial_day = timeline.day_at(0)
        width = timeline.x_for(timeline.calendar["display_end"]) + timeline.day_width
        timeline.xview_moveto((timeline.canvasx(0) + 1) / width)
        window.update()
        # Rows are swapped once scrolling settles, not on every scroll step.
        timeline.apply_period_rows()
        window.update()
        self.assertEqual(timeline.day_at(0), initial_day)
        self.assertFalse(any(view.tree.exists(row) for row in (parent, *tasks)))
        timeline.xview_moveto(timeline.x_for(end_date) / width)
        window.update()
        timeline.apply_period_rows()
        window.update()
        self.assertTrue(all(view.tree.exists(row) for row in (parent, *tasks)))

    def test_unified_timeline_edits_the_selected_wbs_row(self):
        import tkinter as tk
        from wbshub.ui.wbs_app import WBSHubApp
        from wbshub.services import wbs_brief

        from wbshub.ui import theme
        window = tk.Tk()
        theme.apply_theme(window)
        self.addCleanup(window.destroy)
        errors = []
        window.report_callback_exception = lambda *error: errors.append(str(error[1]))
        with db.connect() as conn:
            project = wbs_brief.create_project(conn, "工程表", tasks=wbs_brief.parse_tasks("2 | 設計\n2.1 | 画面\n2.1.1 | 実装"))
            work_calendar.save_calendar(conn, project["id"], [5, 6], "2026-10-01", "2026-12-31", [])
        hub = WBSHubApp(window, project)
        view = hub.view
        window.update()
        timeline = view.timeline
        hub.dark_theme.set(True)
        hub.change_theme()
        window.update()
        self.assertEqual(timeline.cget("background"), theme.DARK_COLORS["white"])
        self.assertEqual(str(view.tree.tag_configure("depth_0", "background")), theme.DARK_WBS_DEPTH_COLORS[0][0])
        with db.connect() as conn:
            self.assertEqual(conn.execute("SELECT value FROM app_meta WHERE key='wbs_hub_theme'").fetchone()[0], "dark")
        hub.dark_theme.set(False)
        hub.change_theme()
        window.update()
        self.assertEqual(timeline.cget("background"), theme.LIGHT_COLORS["white"])
        self.assertTrue(timeline.winfo_ismapped())
        self.assertFalse(hasattr(view, "notebook"))
        key = view.items[2]["id"]
        self.assertEqual(view.fixed_tree.item(str(key), "text"), "2.1.1")
        self.assertEqual(view.fixed_tree.item(str(view.items[1]["id"]), "values"), ("　画面", ""))
        self.assertEqual(view.fixed_tree.item(str(key), "values"), ("", "実装"))
        self.assertEqual(view.fixed_tree.item(str(view.items[0]["id"]), "values"), ("設計", ""))
        self.assertEqual(view.fixed_tree.heading("name", "text").split()[0], "タスク分類")
        self.assertEqual(view.fixed_tree.heading("child_name", "text").split()[0], "タスク")
        for pane, title in ((view.fixed_tree, "項目"), (view.detail_panel, "ワークスペース"),
                            (view.tree, "管理"), (timeline, "ガントチャート")):
            heading = view.group_headings[pane]
            self.assertEqual(heading.cget("text"), title)
            gutter = view.operation_column.winfo_width() if pane is view.fixed_tree else 0
            self.assertEqual(heading.winfo_rootx(), pane.winfo_rootx() - gutter)
            self.assertEqual(heading.winfo_width(), pane.winfo_width() + gutter)
            self.assertLess(heading.winfo_rooty(), pane.winfo_rooty())
        category_key = str(view.items[0]["id"])
        category_width = view.fixed_tree.column("name", "width")
        long_category = "設計レビューと業務要件の取りまとめ"
        with db.connect() as conn:
            conn.execute("UPDATE work_items SET name=? WHERE id=?", (long_category, int(category_key)))
        view.refresh()
        window.update()
        # A long category name overflows into the empty task cell, so the column does not push task names right.
        self.assertEqual(view.fixed_tree.column("name", "width"), category_width)
        view._draw_cell_outline()
        window.update()
        self.assertTrue(any(label.winfo_ismapped() and label.cget("text").startswith("設計レビュー")
                            for label in view._category_labels))
        with db.connect() as conn:
            conn.execute("UPDATE work_items SET name=? WHERE id=?", ("設計", int(category_key)))
        view.refresh()
        window.update()
        view.fixed_tree.set(category_key, "name", long_category)
        view.fixed_tree.column("name", width=60)
        view._draw_cell_outline()
        window.update()
        overlay_top = view.fixed_tree.bbox(category_key)[1] + theme.px(2)
        overlay, = [label for label in view._category_labels
                    if label.winfo_ismapped() and label.winfo_y() == overlay_top]
        self.assertTrue(long_category.startswith(overlay.cget("text").removesuffix("…")))
        self.assertGreater(overlay.winfo_width(), 60)
        overlay.event_generate("<Button-1>", x=8, y=8, rootx=overlay.winfo_rootx()+8, rooty=overlay.winfo_rooty()+8)
        self.assertEqual(view._row_drag["item_id"], int(category_key))
        view._cancel_row_drag()
        self.assertFalse(any(label.winfo_ismapped() and label.cget("text") == "実装"
                             for label in view._category_labels))
        view.fixed_tree.column("name", width=category_width)
        view.fixed_tree.set(category_key, "name", "設計")
        view._draw_cell_outline()
        self.assertIn("task_plain", view.fixed_tree.item(str(key), "tags"))
        labels = [timeline.itemcget(tag, "text") for tag in timeline.find_withtag("task_label")]
        self.assertCountEqual(labels, ["2  設計", "2.1  画面", "2.1.1  実装"])
        sizes = {
            timeline.itemcget(tag, "text"): int(timeline.tk.splitlist(timeline.itemcget(tag, "font"))[1])
            for tag in timeline.find_withtag("task_label")
        }
        self.assertGreater(sizes["2  設計"], sizes["2.1  画面"])
        self.assertGreater(sizes["2.1  画面"], sizes["2.1.1  実装"])
        self.assertEqual(sizes["2.1.1  実装"], 7)
        gantt = view._gantt_export_sheet(view.items, timeline.calendar)
        self.assertEqual(gantt["headers"][:3], ["項番", "タスク分類", "タスク"])
        self.assertEqual(gantt["rows"][2][:3], ["2.1.1", "画面", "実装"])
        self.assertNotIn("フェーズ", gantt["headers"])
        self.assertFalse(hasattr(view, "phase_combo"))
        self.assertFalse(hasattr(view.detail_editor, "phase_combo"))
        visible_columns = list(view.fixed_tree["displaycolumns"]) + list(view.tree["displaycolumns"])
        view._set_visible_columns(view.tree["columns"])
        self.assertNotIn("phase", view.tree["displaycolumns"])
        view._set_visible_columns(visible_columns)
        window.update()
        # The Gantt opens on the progress reference date; this drag is measured from the first day shown.
        timeline.xview_moveto(0)
        window.update()
        _, y, _, height = view.tree.bbox(str(key))
        y += height // 2
        w = timeline.day_width
        def drag(begin, end):
            timeline.event_generate("<ButtonPress-1>", x=begin*w+w//2, y=y)
            timeline.event_generate("<B1-Motion>", x=end*w+w//2, y=y)
            timeline.event_generate("<ButtonRelease-1>", x=end*w+w//2, y=y)
            window.update()
        drag(1, 3)
        task_label, = [tag for tag in timeline.find_withtag("task_label")
                       if timeline.itemcget(tag, "text") == "2.1.1  実装"]
        task_x, task_y = timeline.coords(task_label)
        _, row_top, _, row_height = view.tree.bbox(str(key))
        self.assertEqual(task_x, w + 6)
        plan, = timeline.find_withtag("task_plan")
        self.assertEqual(timeline.itemcget(plan, "fill"), theme.COLORS["accent_soft"])
        self.assertEqual(timeline.itemcget(plan, "outline"), theme.COLORS["accent"])
        _, plan_top, _, plan_bottom = timeline.coords(plan)
        self.assertLess(task_y, row_top + row_height / 2)
        self.assertGreater(plan_top, row_top + row_height / 2)
        self.assertLess(timeline.bbox(task_label)[3], plan_top)
        self.assertEqual(len(timeline.find_withtag("selected_row")), 2)
        category_bar, = timeline.find_withtag("category_bar")
        _, top, _, bottom = timeline.coords(category_bar)
        self.assertAlmostEqual(bottom - top, height - 2)
        self.assertEqual(timeline.itemcget(category_bar, "outline"), theme.WBS_DEPTH_COLORS[0][1])
        category_span, = timeline.find_withtag("category_span")
        left, span_y, right, span_end_y = timeline.coords(category_span)
        self.assertEqual(span_y, span_end_y)
        nested_row = str(view.items[1]["id"])
        _, nested_top, _, nested_height = view.tree.bbox(nested_row)
        self.assertGreater(span_y, nested_top+nested_height/2)
        self.assertEqual(timeline.itemcget(category_span, "fill"), theme.WBS_DEPTH_COLORS[1][1])
        caps = [timeline.coords(cap) for cap in timeline.find_withtag("category_span_cap")]
        self.assertEqual([cap[::2] for cap in caps], [[left, left], [right, right]])
        self.assertTrue(all(nested_top < a < span_y < b < nested_top+nested_height for _, a, _, b in caps))
        self.assertTrue(all(timeline.coords(line)[1] not in (nested_top-1, nested_top+nested_height-1)
                            for line in timeline.find_withtag("row_grid")))
        self.assertEqual(view.tree.selection(), (str(key),))
        self.assertEqual(view.by_id[key]["planned_start"], timeline.day_at(w).isoformat())
        self.assertEqual(view.by_id[key]["planned_end"], timeline.day_at(3*w).isoformat())
        drag(3, 4)
        self.assertEqual(view.by_id[key]["planned_end"], timeline.day_at(4*w).isoformat())
        view.mode_choice.set("progress")
        view._switch_mode()
        window.update()
        with patch.object(clock, "today", return_value=timeline.day_at(w)):
            drag(4, 5)
        self.assertEqual(view.by_id[key]["planned_end"], timeline.day_at(4*w).isoformat())
        self.assertEqual(view.by_id[key]["progress_pct"], 100)
        plan, = timeline.find_withtag("task_plan")
        filled, = timeline.find_withtag("task_progress")
        self.assertEqual(timeline.itemcget(filled, "fill"), theme.COLORS["accent"])
        self.assertEqual([timeline.itemcget(bar, "fill") for bar in timeline.find_withtag("category_progress")],
                         [fill for _, _, fill in theme.WBS_DEPTH_COLORS[:2]])
        self.assertEqual(timeline.coords(filled), [value + inset for value, inset in zip(timeline.coords(plan), (1, 1, -1, -1))])
        self.assertEqual(view.by_id[key]["status"], "done")
        drag(3, 2)
        self.assertTrue(0 < view.by_id[key]["progress_pct"] < 100)
        self.assertEqual(view.by_id[key]["status"], "in_progress")
        self.assertEqual(view.by_id[key]["planned_start"], timeline.day_at(w).isoformat())
        start_day = clock.add_days(timeline.calendar["display_start"], 10)
        later = clock.add_days(start_day, 45)
        with db.connect() as conn:
            conn.execute("UPDATE work_items SET planned_start=?, planned_end=? WHERE id=?",
                         (start_day.isoformat(), later.isoformat(), key))
        view.refresh()
        view.tree.selection_remove(str(key))
        window.update()
        view.tree.selection_set(str(key))
        window.update()
        self.assertEqual(timeline.day_at(0), clock.add_days(start_day, -3))
        with db.connect() as conn:
            for code, values in (
                ("3", {"status": "done", "actual_end": later}),
                ("4", {"planned_start": later, "planned_end": later}),
                ("5", {}),
                ("6", {"status": "in_progress", "planned_start": start_day, "planned_end": start_day}),
            ):
                records.save_work_item(conn, project["id"], dict(values, code=code, name=code))
        view.refresh()
        window.update()
        by_code = {item["code"]: str(item["id"]) for item in view.items}
        for code in ("2", "2.1", "2.1.1", "5", "6"):
            self.assertTrue(view.tree.exists(by_code[code]))
        for code in ("3", "4"):
            self.assertFalse(view.tree.exists(by_code[code]))
        total_days = (timeline.calendar["display_end"] - timeline.calendar["display_start"]).days + 1
        timeline.xview_moveto((later - timeline.calendar["display_start"]).days / total_days)
        window.update()
        timeline.apply_period_rows()  # Rows follow the scroll once it settles.
        window.update()
        for code in ("2.1.1", "3", "4", "5"):
            self.assertTrue(view.tree.exists(by_code[code]))
        self.assertFalse(view.tree.exists(by_code["6"]))
        timeline.xview_moveto(0)
        window.update()
        timeline.apply_period_rows()
        window.update()
        self.assertFalse(view.tree.exists(by_code["3"]))
        # Plan shows the full schedule.
        view.mode_choice.set("structure")
        view._switch_mode()
        window.update()
        self.assertTrue(view.tree.exists(by_code["3"]))
        self.assertTrue(view.tree.exists(by_code["4"]))
        view.mode_choice.set("progress")
        view._switch_mode()
        window.update()
        self.assertFalse(view.tree.exists(by_code["3"]))
        with db.connect() as conn:
            for offset in range(32):
                code = str(10 + offset)
                records.save_work_item(conn, project["id"], {"code": code, "name": code})
            parent = records.save_work_item(conn, project["id"], {"code": "1", "name": "先行作業"})["item_id"]
            for offset in range(12):
                code = f"1.{offset + 1}"
                data = {"code": code, "name": code, "parent_id": parent}
                if offset % 2 == 0:
                    data["planned_start"] = timeline.calendar["display_start"]
                records.save_work_item(conn, project["id"], data)
        view.refresh()
        window.update()
        timeline.xview_moveto(0)
        window.update()
        rows = view._visible_item_ids()
        view.tree.yview_moveto((rows.index(key) - 4) / len(rows))
        window.update()
        old_y = view.tree.bbox(str(key))[1]
        def scroll_gantt(fraction):
            timeline.xview_moveto(fraction)
            window.update()
            timeline.apply_period_rows()  # Rows follow the scroll once it settles.
            window.update()

        scroll_gantt((later - timeline.calendar["display_start"]).days / total_days)
        self.assertEqual(view.tree.selection(), (str(key),))
        self.assertEqual(view.tree.bbox(str(key))[1], old_y)
        scroll_gantt(0)
        self.assertEqual(view.tree.bbox(str(key))[1], old_y)
        view.tree.yview_moveto(0)
        window.update()
        original_y = view.tree.bbox(str(key))[1]
        scroll_gantt((later - timeline.calendar["display_start"]).days / total_days)
        self.assertEqual(view.tree.yview()[0], 0.0)
        self.assertEqual(view.tree.selection(), (str(key),))
        self.assertEqual(view.tree.bbox(str(key))[1], original_y)
        self.assertTrue(any(row.startswith("period_top_") for row in view.tree.tag_has("period_padding")))
        scroll_gantt(0)
        self.assertEqual(view.tree.bbox(str(key))[1], original_y)
        matching = {key, int(by_code["2"]), int(by_code["2.1"])}
        with patch.object(timeline, "period_ids", return_value=matching):
            timeline.replace_period_rows(matching, (str(key),))
            window.update()
        self.assertEqual(view.tree.bbox(str(key))[1], original_y)
        self.assertTrue(any(row.startswith("period_bottom_") for row in view.tree.tag_has("period_padding")))
        self.assertEqual(view._visible_item_ids(), [int(by_code["2"]), int(by_code["2.1"]), key])
        view.mode_choice.set("structure")
        view._switch_mode()
        view.refresh()
        pane = view.fixed_tree
        pane.see(by_code["4"])
        view.tree.see(by_code["4"])
        window.update()
        _, source_top, _, source_height = pane.bbox(by_code["4"])
        _, target_top, _, target_height = pane.bbox(by_code["3"])
        def pointer(x, y):
            return SimpleNamespace(widget=pane, x=x, y=y,
                                   x_root=pane.winfo_rootx() + x, y_root=pane.winfo_rooty() + y)
        def workspace_pointer(index):
            workspace = view.detail_panel
            top, height = view._workspace_target_band(view._row_drag)
            zones = len(view._workspace_zones(view._row_drag))
            return pointer(workspace.winfo_rootx() - pane.winfo_rootx() + workspace.winfo_width() * (2*index+1) // (2*zones),
                           workspace.winfo_rooty() - pane.winfo_rooty() + top + height // 2)
        for column in ("name", "child_name"):
            x, y, width, height = pane.bbox(by_code["4"], column)
            view._row_drag_start(pointer(x + width//2, y + height//2))
            self.assertEqual(view._row_drag["item_id"], int(by_code["4"]))
            view._cancel_row_drag()
        view._row_drag_start(pointer(25, source_top + source_height // 2))
        top_edge = pointer(27 + theme.px(24), target_top + 2)
        self.assertEqual(view._row_preview_destination(top_edge, view._row_drag), (int(by_code["3"]), False, False))
        view._row_drag_motion(pointer(27 + theme.px(24), target_top + target_height // 2))
        self.assertEqual(pane.parent(by_code["4"]), by_code["3"])
        self.assertEqual(view.tree.parent(by_code["4"]), by_code["3"])
        proposed_code = pane.item(by_code["4"], "text")
        self.assertTrue(proposed_code.endswith(".1"))
        self.assertIn(f"子にする　→　{proposed_code}", view._drop_hint.cget("text"))
        self.assertIn("タスク分類になります", view._drop_hint.cget("text"))
        window.update()
        self.assertTrue(all(edge.winfo_ismapped() for edge in view._drag_source_outline))
        outside = pointer(pane.winfo_width() + 2, target_top + target_height // 2)
        view._row_drag_motion(outside)
        self.assertEqual(pane.parent(by_code["4"]), "")
        self.assertEqual(pane.item(by_code["4"], "text"), "4")
        view._row_drag_end(outside)
        with db.connect() as conn:
            self.assertIsNone(conn.execute("SELECT parent_id FROM work_items WHERE id=?", (int(by_code["4"]),)).fetchone()[0])
        view.tree.see(str(key))
        pane.see(str(key))
        window.update()
        _, leaf_top, _, leaf_height = pane.bbox(str(key))
        leaf_y = leaf_top + leaf_height // 2
        view._row_drag_start(pointer(theme.px(24) + 4, leaf_y))
        self.assertTrue(view.group_headings[view.detail_panel].winfo_ismapped())
        promote = workspace_pointer(0)
        view._row_drag_motion(promote)
        self.assertEqual(view.workspace_drop.winfo_manager(), "place")
        self.assertLessEqual(int(view.workspace_drop.place_info()["height"]), theme.px(64))
        band_top, _ = view._workspace_target_band(view._row_drag)
        outside_band = pointer(promote.x, view.detail_panel.winfo_rooty() - pane.winfo_rooty() + band_top - 1)
        self.assertIsNone(view._workspace_drop_action(outside_band, view._row_drag))
        self.assertEqual(pane.parent(str(key)), by_code["2"])
        self.assertIn("移動後の項番", view.workspace_drop.cget("text"))
        view._cancel_row_drag()
        self.assertEqual(pane.parent(str(key)), by_code["2.1"])
        self.assertFalse(view.workspace_drop.winfo_manager())
        view.tree.see(by_code["4"])
        pane.see(by_code["4"])
        window.update()
        _, source_top, _, source_height = pane.bbox(by_code["4"])
        _, target_top, _, target_height = pane.bbox(by_code["3"])
        view._row_drag_start(pointer(25, source_top + source_height // 2))
        drop = pointer(27 + theme.px(24), target_top + target_height // 2)
        view._row_drag_motion(drop)
        view._row_drag_end(drop)
        self.assertEqual(view.by_id[int(by_code["4"])]["code"], proposed_code)
        window.update()
        def drag_row(row, zone):
            view.tree.see(row)
            pane.see(row)
            window.update()
            x, y, width, height = pane.bbox(row, "name")
            view._row_drag_start(pointer(x+width//2, y+height//2))
            drop = workspace_pointer(zone)
            view._row_drag_motion(drop)
            view._row_drag_end(drop)
            window.update()
        # Dropping on 子作業ごと削除 removes the rows at once and can be undone.
        target = by_code["6"]
        with patch("tkinter.messagebox.askyesno") as confirm:
            drag_row(target, 1)
            confirm.assert_not_called()
        self.assertFalse(pane.exists(target))
        view._undo()
        self.assertTrue(pane.exists(target))
        view._redo()
        self.assertFalse(pane.exists(target))
        removable = next(str(item["id"]) for item in view.items if item["name"] == "10")
        drag_row(removable, 1)
        self.assertFalse(pane.exists(removable))
        view._undo()
        self.assertTrue(pane.exists(removable))
        # A row with a check record is hidden instead of refused.
        menu_row = next(str(item["id"]) for item in view.items if item["name"] == "1.4")
        from wbshub.services import wbs_review
        with db.connect() as conn:
            wbs_review.record_check(conn, project["id"], int(menu_row), "確認済み", False, "")
        with patch.object(view, "_show_error") as error:
            view._delete_selected_row(item_ids=[int(menu_row)])
            error.assert_not_called()
        self.assertFalse(pane.exists(menu_row))
        with db.connect() as conn:
            self.assertEqual(conn.execute("SELECT archived FROM work_items WHERE id=?", (int(menu_row),)).fetchone()[0], 1)
        self.assertFalse(errors)

    def test_wbs_hub_manages_assignees_and_saves_progress_locally(self):
        import tkinter as tk
        from tkinter.scrolledtext import ScrolledText

        from wbshub.services import wbs_assignees
        from wbshub.services.wbs_brief import create_project
        from wbshub.ui.wbs_app import AssigneesDialog, WBSHubApp
        from wbshub.ui.views.wbs import UpdateWorkItemDialog

        with db.connect() as conn:
            project = create_project(conn, "独立したWBS")
        root = tk.Tk()
        def close():
            for job in root.tk.call("after", "info"):
                root.tk.call("after", "cancel", job)
            root.destroy()
        self.addCleanup(close)
        app = WBSHubApp(root, project)
        assignees = AssigneesDialog(app)
        # Every field is kept, but the table starts with what a WBS needs: name, role and daily hours.
        self.assertEqual([assignees.table.heading(key, "text") for key in assignees.table["columns"]],
                         [*wbs_assignees.HEADERS, "1日の稼働時間"])
        self.assertEqual(tuple(assignees.table["displaycolumns"]), ("name", "role", "capacity"))
        assignees.details_button.invoke()
        self.assertEqual(len(assignees.table["displaycolumns"]), len(wbs_assignees.HEADERS) + 1)
        clipboard = "\t".join(wbs_assignees.HEADERS) + "\n社内\t開発\t\t開発担当\n取引先\tPM\n"
        with patch.object(assignees, "clipboard_get", return_value=clipboard):
            assignees._paste()
        editor = app.view._workspace_forms[-1][0]
        text = next(widget for frame in editor.content.winfo_children() for widget in frame.winfo_children()
                    if isinstance(widget, ScrolledText))
        button = editor.footer.winfo_children()[0]
        button.invoke()
        self.assertIn("3行目", editor.status.cget("text"))
        self.assertFalse(assignees.table.get_children())
        text.delete("1.0", "end")
        text.insert("1.0", clipboard.split("取引先")[0] + "社内\t開発\t\t別担当\t\t090-0000-0000\nお客様\tPM")
        button.invoke()
        member_ids = assignees.table.get_children()
        self.assertEqual(len(member_ids), 3, editor.status.cget("text") if editor.winfo_exists() else "")
        self.assertEqual(assignees.table.item(member_ids[1], "values"),
                         ("社内", "開発", "", "別担当", "", "090-0000-0000", "共通設定"))
        self.assertEqual(assignees.table.item(member_ids[2], "values"), ("お客様", "PM", "", "", "", "", "共通設定"))
        root.update()
        self.assertTrue(any(line.winfo_ismapped() and line.winfo_height() == 1 for line in assignees._grid_lines))
        self.assertTrue(any(line.winfo_ismapped() and line.winfo_width() == 1 for line in assignees._grid_lines))
        self.assertEqual(wbs_assignees.parse_text('お客様,リーダー,"テスト,株式会社",山田')[0]["company"], "テスト,株式会社")
        with db.connect() as conn:
            member_id = int(member_ids[0])
            self.assertEqual(wbs_assignees.member_options(conn, project["id"])[1]["開発担当"], member_id)
            item_id = records.save_work_item(conn, project["id"], {
                "code": "1", "name": "実装", "owner_member_id": member_id,
            })["item_id"]
        assignees._edit_selected()
        editor = app.view._workspace_forms[-1][0]
        entries = [widget for widget in editor.content.winfo_children() if widget.winfo_class() == "TEntry"]
        # The form starts with the name, then the daily hours; the other fields sit under 詳細.
        entries[0].delete(0, "end")
        entries[0].insert(0, "開発担当（更新）")
        entries[1].insert(0, "6")
        editor.footer.winfo_children()[0].invoke()
        self.assertEqual(assignees.table.set(str(member_id), "capacity"), "6時間")
        assignees.cancel()
        app.view.refresh()
        item = app.view.by_id[item_id]
        self.assertEqual((item["owner_member_id"], item["owner_name"]), (member_id, "開発担当（更新）"))
        dialog = UpdateWorkItemDialog(app.view, item)
        self.assertFalse(hasattr(dialog, "notification_options"))
        self.assertEqual(dialog.save_button.cget("text"), "保存")
        dialog.progress_var.set(60)
        dialog.save_button.invoke()
        with db.connect() as conn:
            row = conn.execute("SELECT progress_pct FROM work_items WHERE id=?", (item_id,)).fetchone()
        self.assertEqual(row["progress_pct"], 60)

    def test_wbs_brief_creates_project_and_flags_unfinished_dependencies(self):
        import tkinter as tk
        from datetime import date
        from wbshub.services import wbs_brief, wbs_planning
        from wbshub.ui import theme
        from wbshub.ui.wbs_app import BriefDialog, WBSHubApp

        window = tk.Tk()
        self.addCleanup(window.destroy)
        errors = []
        window.report_callback_exception = lambda *error: errors.append(str(error[1]))
        theme.apply_theme(window)
        with db.connect() as conn:
            project = dict(conn.execute("SELECT * FROM projects WHERE id=?", (self.project_id,)).fetchone())
        hub = WBSHubApp(window, project)
        dialog = BriefDialog(window, workspace=hub.view)
        dialog.name.insert(0, "新しい案件")
        dialog.scope.insert("1.0", "社内向けの導入。外部公開は対象外。")
        dialog.tasks.insert("1.0", (
            "1 | 導入\n"
            "1.2 | 動作確認 | 田中 | 2026/11/23 | 2026/11/25 | 1.1\n"
            "1.1 | 構築 | 田中 | 2026-11-20 | 2026-11-24"
        ))
        dialog._preview()
        self.assertIn("作業 3件／担当者 1人", dialog.preview.get("1.0", "end"))
        self.assertIn("2026/11/23 ～ 2026/11/25", dialog.preview.get("1.0", "end"))
        dialog.save_button.invoke()
        project = dialog.result
        self.assertNotEqual(project["id"], self.project_id)
        self.assertIn("外部公開は対象外", project["scope"])
        with db.connect() as conn:
            items = {row["code"]: row for row in repository.get_work_items(conn, project["id"])}
            self.assertEqual(items["1.2"]["parent_id"], items["1"]["id"])
            self.assertEqual(items["1.2"]["predecessor_codes"], ["1.1"])
            self.assertEqual(items["1.2"]["owner_member_id"], items["1.1"]["owner_member_id"])
            records.update_work_item(conn, items["1.1"]["id"], None, status="blocked", notify_mode="none")
            risks = {row["code"]: row["reasons"] for row in wbs_planning.work_item_risks(conn, project["id"], date(2026, 11, 24))}
            self.assertIn("ブロック中", risks["1.1"])
            self.assertIn("前提 1.1 が未完了", risks["1.2"])
            self.assertTrue(any(reason.startswith("日程矛盾") for reason in risks["1.2"]))
        with self.assertRaisesRegex(ValueError, "循環"):
            wbs_brief.parse_tasks("1 | A | | | | 2\n2 | B | | | | 1")
        self.assertFalse(errors)

