"""Unit & smoke tests for Unified Tool Launcher v2.0 features (A-N, P1-P12)."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

from src.action_journal import ActionJournal
from src.hotkey_manager import parse_hotkey
from src.i18n import build_problem_report_zip, set_language, tr
from src.logger import init_logging, shutdown_logging
from src.models import AppSettings, ToolItem
from src.safety_center import export_data_zip, import_data_zip
from src.scheduler import TaskScheduler
from src.self_updater import inspect_update_binary
from src.storage import atomic_write_json, read_json_safe
from src.task_runner import run_subprocess_safe
from src.theme_engine import BUILTIN_THEMES
from src.ui.command_palette import CommandPaletteDialog, PaletteEntry, fuzzy_score


class TestV2CoreAndStability(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def test_storage_bak_recovery_and_corrupt_repair(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "settings.json"
            atomic_write_json(p, {"version": 1})
            atomic_write_json(p, {"version": 2})
            self.assertTrue(p.with_name("settings.json.bak").exists())

            # Corrupt primary -> should recover from .bak
            p.write_text("{broken json", encoding="utf-8")
            recovered = read_json_safe(p, {"default": True}, repair_on_corrupt=True)
            self.assertEqual(recovered, {"version": 1})

            # Corrupt both -> should recreate default
            p.write_text("{broken1", encoding="utf-8")
            p.with_name("settings.json.bak").write_text("{broken2", encoding="utf-8")
            recreated = read_json_safe(p, {"default": True}, repair_on_corrupt=True)
            self.assertEqual(recreated, {"default": True})

    def test_action_journal_append_and_undo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            j = ActionJournal(Path(tmp) / "actions.jsonl")
            state = {"restored": None}
            j.register_undo_handler("test_undo", lambda payload: (state.__setitem__("restored", payload["val"]) or True, "OK"))
            entry = j.log("edit", "Change X", "details", undo_kind="test_undo", undo_payload={"val": 42})
            loaded = j.load_entries()
            self.assertEqual(len(loaded), 1)
            self.assertTrue(j.can_undo(loaded[0]))
            ok, msg = j.undo(entry.id)
            self.assertTrue(ok, msg)
            self.assertEqual(state["restored"], 42)
            # Cannot undo twice
            ok2, _ = j.undo(entry.id)
            self.assertFalse(ok2)

    def test_subprocess_timeout_and_cancel(self) -> None:
        if sys.platform != "win32":
            self.skipTest("Windows only")
        with self.assertRaises(subprocess.TimeoutExpired):
            run_subprocess_safe([sys.executable, "-c", "import time; time.sleep(10)"], timeout=0.6)

        ev = threading.Event()
        timer = threading.Timer(0.25, ev.set)
        timer.start()
        try:
            with self.assertRaises(InterruptedError):
                run_subprocess_safe([sys.executable, "-c", "import time; time.sleep(10)"], timeout=5.0, cancel_event=ev)
        finally:
            timer.cancel()

    def test_command_palette_fuzzy_and_hotkey_parser(self) -> None:
        self.assertGreater(fuzzy_score("мон", "Открыть: Мониторинг системы"), 0)
        self.assertGreater(fuzzy_score("mon", "Open: System Monitor"), 0)
        self.assertEqual(fuzzy_score("zzzz", "Диагностика сети"), 0)
        self.assertIsNotNone(parse_hotkey("Ctrl+Alt+Space"))
        self.assertIsNone(parse_hotkey("invalid-key"))

        dlg = CommandPaletteDialog(
            [PaletteEntry("1", "Test Tool", "sub", "Инструмент", "kw", lambda: None)]
        )
        self.assertEqual(dlg.results.count(), 1)
        dlg.deleteLater()

    def test_i18n_and_problem_report(self) -> None:
        set_language("en")
        self.assertEqual(tr("nav.monitor"), "System Monitor")
        set_language("ru")
        self.assertEqual(tr("nav.monitor"), "Мониторинг")
        with tempfile.TemporaryDirectory() as tmp:
            zp = build_problem_report_zip(Path(tmp))
            self.assertTrue(zp.exists())
            with zipfile.ZipFile(zp, "r") as zf:
                self.assertIn("system_info.json", zf.namelist())

    def test_safety_center_export_import(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d1 = Path(tmp) / "data1"
            d2 = Path(tmp) / "data2"
            d1.mkdir()
            d2.mkdir()
            atomic_write_json(d1 / "settings.json", AppSettings(language="en").to_dict())
            out_zip = Path(tmp) / "backup.zip"
            ok, msg, cnt = export_data_zip(out_zip, data_dir=d1)
            self.assertTrue(ok, msg)
            self.assertGreaterEqual(cnt, 1)
            ok2, msg2 = import_data_zip(out_zip, data_dir=d2)
            self.assertTrue(ok2, msg2)
            self.assertTrue((d2 / "settings.json").exists())

    def test_self_updater_binary_inspection(self) -> None:
        info = inspect_update_binary(sys.executable)
        self.assertTrue(info.pe_valid)
        self.assertEqual(len(info.sha256), 64)
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "bad.exe"
            fake.write_bytes(b"NOT_PE")
            self.assertFalse(inspect_update_binary(fake).pe_valid)

    def test_scheduler_prevents_overlap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sched = TaskScheduler(Path(tmp) / "sched.json")
            started = threading.Event()
            release = threading.Event()

            def _slow(_ev: threading.Event) -> tuple[bool, str]:
                started.set()
                release.wait(timeout=3.0)
                return True, "done"

            sched.register_handler("disk_space_check", _slow)
            self.assertTrue(sched.run_job_now("disk_space_check"))
            self.assertTrue(started.wait(timeout=1.0))
            # Second concurrent run must be rejected
            self.assertFalse(sched.run_job_now("disk_space_check"))
            self.assertFalse(sched.run_job_now("network_health_check"))
            release.set()
            time.sleep(0.2)
            self.assertFalse(sched.is_job_running("disk_space_check"))
            sched.stop()

    def test_tool_arguments_roundtrip(self) -> None:
        t = ToolItem(name="Cmd", entry_path="cmd.exe", arguments="/c echo hi")
        loaded = ToolItem.from_dict(t.to_dict())
        self.assertEqual(loaded.arguments, "/c echo hi")

    def test_logger_and_new_views_smoke(self) -> None:
        from src.ui.disk_health_view import DiskHealthView
        from src.ui.journal_view import JournalView
        from src.ui.scheduler_view import SchedulerView
        from src.ui.software_view import SoftwareView
        from src.ui.startup_view import StartupView
        from src.ui.system_monitor_view import SystemMonitorView

        with tempfile.TemporaryDirectory() as tmp:
            log = init_logging("DEBUG", Path(tmp))
            log.error("smoke error")
            shutdown_logging()
            err_log = Path(tmp) / "errors.log"
            self.assertTrue(err_log.exists())
            init_logging("INFO")

            theme = BUILTIN_THEMES[0]
            sched = TaskScheduler(Path(tmp) / "sched.json")
            views = [
                JournalView(theme),
                SystemMonitorView(theme),
                StartupView(theme),
                SoftwareView(theme),
                DiskHealthView(theme),
                SchedulerView(sched, theme),
            ]
            for v in views:
                self.assertIsNotNone(v)
                if hasattr(v, "cleanup"):
                    v.cleanup()
                v.deleteLater()
            sched.stop()

    def test_qss_styles_qtableview_and_inputs(self) -> None:
        from src.theme_engine import generate_qss

        qss = generate_qss(BUILTIN_THEMES[0])
        self.assertIn("QTableView", qss)
        self.assertIn("QTableView::item", qss)
        self.assertIn("QTabBar QToolButton", qss)
        self.assertIn("QMessageBox", qss)
        self.assertIn("min-width: 108px;", qss)
        self.assertIn("padding: 6px 30px 6px 10px;", qss)

    def test_sys_monitor_preserves_selected_pid(self) -> None:
        from PyQt6.QtCore import QItemSelectionModel

        from src.ui.system_monitor_view import SystemMonitorView

        QApplication.instance() or QApplication([])
        theme = BUILTIN_THEMES[0]
        view = SystemMonitorView(theme)
        sample_a = [
            {"pid": 101, "name": "alpha.exe", "cpu": 2.0, "ram_mb": 50.0, "user": "me", "exe": "C:\\alpha.exe"},
            {"pid": 202, "name": "beta.exe", "cpu": 1.0, "ram_mb": 40.0, "user": "me", "exe": "C:\\beta.exe"},
        ]
        sample_b = [
            {"pid": 303, "name": "gamma.exe", "cpu": 9.0, "ram_mb": 80.0, "user": "me", "exe": "C:\\gamma.exe"},
            {"pid": 202, "name": "beta.exe", "cpu": 5.0, "ram_mb": 42.0, "user": "me", "exe": "C:\\beta.exe"},
            {"pid": 101, "name": "alpha.exe", "cpu": 0.5, "ram_mb": 50.0, "user": "me", "exe": "C:\\alpha.exe"},
        ]
        view._on_sample_ready(None, sample_a)
        idx = view.model.index(1, 0)
        view.table.selectionModel().select(
            idx,
            QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows,
        )
        view.table.setCurrentIndex(idx)
        self.assertEqual(view._selected_pid, 202)
        view._on_sample_ready(None, sample_b)
        self.assertEqual(view._selected_pid, 202)
        sel_proc = view._selected_process()
        self.assertIsNotNone(sel_proc)
        self.assertEqual(sel_proc["pid"], 202)
        view.cleanup()
        view.deleteLater()

    def test_scheduler_view_live_running_state(self) -> None:
        from src.ui.scheduler_view import SchedulerView

        with tempfile.TemporaryDirectory() as tmp:
            sched = TaskScheduler(Path(tmp) / "sched.json")
            started = threading.Event()
            release = threading.Event()

            def _slow(ev: threading.Event) -> tuple[bool, str]:
                started.set()
                while not release.is_set() and not ev.is_set():
                    time.sleep(0.02)
                return True, "ok"

            app = QApplication.instance() or QApplication([])
            sched.register_handler("disk_space_check", _slow)
            view = SchedulerView(sched, BUILTIN_THEMES[0])
            self.assertTrue(sched.run_job_now("disk_space_check"))
            self.assertTrue(started.wait(timeout=1.0))
            app.processEvents()
            _chk, _spin, status_lbl, btn_run, btn_cancel = view._rows["disk_space_check"]
            self.assertIn("выполняется", status_lbl.text())
            self.assertFalse(btn_run.isEnabled())
            self.assertTrue(btn_cancel.isEnabled())
            release.set()
            deadline = time.monotonic() + 2.0
            while sched.is_job_running("disk_space_check") and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(0.02)
            app.processEvents()
            self.assertTrue(btn_run.isEnabled())
            self.assertFalse(btn_cancel.isEnabled())
            view.deleteLater()
            sched.stop()

    def test_all_new_views_buttons_and_fields_layout(self) -> None:
        from PyQt6.QtGui import QFontMetrics
        from PyQt6.QtWidgets import QComboBox, QPushButton, QSpinBox

        from src.theme_engine import generate_qss
        from src.ui.disk_health_view import DiskHealthView
        from src.ui.disk_sweep_view import DiskSweepView
        from src.ui.journal_view import JournalView
        from src.ui.net_advanced_widget import NetAdvancedToolsWidget
        from src.ui.scheduler_view import SchedulerView
        from src.ui.settings_view import SettingsView
        from src.ui.software_view import SoftwareView
        from src.ui.startup_view import StartupView
        from src.ui.system_monitor_view import SystemMonitorView
        from src.disk_sweep.storage import DiskSweepStorage
        from src.models import AppSettings
        from src.theme_engine import ThemeEngine

        app = QApplication.instance() or QApplication([])
        theme = BUILTIN_THEMES[0]
        app.setStyleSheet(generate_qss(theme))

        with tempfile.TemporaryDirectory() as tmp:
            sched = TaskScheduler(Path(tmp) / "sched.json")
            te = ThemeEngine(Path(tmp) / "themes")
            ds_view = DiskSweepView(theme, storage=DiskSweepStorage(Path(tmp) / "ds"))
            views = {
                "sys_monitor": SystemMonitorView(theme),
                "startup": StartupView(theme),
                "software": SoftwareView(theme),
                "disk_health": DiskHealthView(theme),
                "disk_sweep": ds_view,
                "net_adv": NetAdvancedToolsWidget(theme),
                "scheduler": SchedulerView(sched, theme),
                "journal": JournalView(theme),
                "settings": SettingsView(te, AppSettings()),
            }
            for name, v in views.items():
                v.resize(980, 720)
                v.show()
                app.processEvents()
                if name == "disk_sweep":
                    # On scan tab 0, top panel is visible and can be toggled
                    v.tabs.setCurrentIndex(0)
                    app.processEvents()
                    self.assertTrue(v.ctrl_card.isVisible())
                    v.btn_toggle_ctrl.click()
                    app.processEvents()
                    self.assertFalse(v.ctrl_card.isVisible())
                    v.btn_toggle_ctrl.click()
                    app.processEvents()
                    self.assertTrue(v.ctrl_card.isVisible())
                    # On Quarantine and History tabs, top panel auto-hides so tables get generous vertical space
                    v.tabs.setCurrentIndex(3)  # Карантин
                    app.processEvents()
                    self.assertFalse(v.ctrl_card.isVisible())
                    self.assertGreaterEqual(v.sessions_table.height(), 110)
                    self.assertGreaterEqual(v.entries_table.height(), 160)
                    v.tabs.setCurrentIndex(4)  # История операций
                    app.processEvents()
                    self.assertGreaterEqual(v.history_table.height(), 360)
                for btn in v.findChildren(QPushButton):
                    if not btn.isVisible() or btn.objectName() in ("ThemePresetDeleteBtn",):
                        continue
                    has_action = btn.receivers(btn.clicked) > 0 or btn.menu() is not None
                    self.assertTrue(has_action, f"{name}: button '{btn.text()}' has no handler")
                    txt = btn.text().strip()
                    if txt:
                        fm = QFontMetrics(btn.font())
                        self.assertGreaterEqual(
                            btn.width(),
                            fm.horizontalAdvance(txt),
                            f"{name}: button '{txt}' width {btn.width()} < text {fm.horizontalAdvance(txt)}",
                        )
                for sp in v.findChildren(QSpinBox):
                    if not sp.isVisible():
                        continue
                    fm = QFontMetrics(sp.font())
                    sample = sp.specialValueText() if (sp.value() == sp.minimum() and sp.specialValueText()) else f"{sp.value()}{sp.suffix()}"
                    self.assertGreaterEqual(
                        sp.width(),
                        fm.horizontalAdvance(sample) + 26,
                        f"{name}: QSpinBox '{sample}' width {sp.width()} too narrow",
                    )
                for cb in v.findChildren(QComboBox):
                    if not cb.isVisible():
                        continue
                    txt = cb.currentText()
                    if txt:
                        fm = QFontMetrics(cb.font())
                        self.assertGreaterEqual(
                            cb.width(),
                            min(200, fm.horizontalAdvance(txt)) + 26,
                            f"{name}: QComboBox '{txt}' width {cb.width()} too narrow",
                        )
                if hasattr(v, "cleanup"):
                    v.cleanup()
                v.close()
                v.deleteLater()
            sched.stop()

    def test_clean_child_env_strips_pyi_leakage(self) -> None:
        from src.win_utils import clean_child_env

        fake_env = {
            "PATH": r"C:\Windows\System32",
            "SYSTEMROOT": r"C:\Windows",
            "_PYI_APPLICATION_HOME_DIR": r"C:\Temp\_MEI1234",
            "_PYI_ARCHIVE_FILE": r"C:\launcher\UnifiedToolLauncher.exe",
            "_PYI_PARENT_PROCESS_LEVEL": "1",
            "_MEIPASS2": r"C:\Temp\_MEI1234",
            "QT_PLUGIN_PATH": r"C:\Temp\_MEI1234\PyQt6\Qt6\plugins",
        }
        cleaned = clean_child_env(fake_env)
        self.assertEqual(cleaned.get("PATH"), r"C:\Windows\System32")
        self.assertEqual(cleaned.get("SYSTEMROOT"), r"C:\Windows")
        for bad in (
            "_PYI_APPLICATION_HOME_DIR",
            "_PYI_ARCHIVE_FILE",
            "_PYI_PARENT_PROCESS_LEVEL",
            "_MEIPASS2",
            "QT_PLUGIN_PATH",
        ):
            self.assertNotIn(bad, cleaned)

    def test_data_dir_portable_custom_and_dialog(self) -> None:
        from unittest.mock import patch

        import src.paths as paths_mod
        from src.ui.data_dir_dialog import DataDirDialog

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as app_tmp, tempfile.TemporaryDirectory() as custom_tmp, tempfile.TemporaryDirectory() as appdata_tmp:
            app_dir = Path(app_tmp)
            custom_dir = Path(custom_tmp) / "my_utl_data"
            appdata_dir = Path(appdata_tmp)
            orig_cache = paths_mod._CACHED_DATA_DIR
            orig_flag = paths_mod._PORTABLE_EXISTED_AT_STARTUP
            try:
                paths_mod._CACHED_DATA_DIR = None
                paths_mod._PORTABLE_EXISTED_AT_STARTUP = None
                with (
                    patch.object(paths_mod, "get_app_dir", return_value=app_dir),
                    patch.object(paths_mod, "is_frozen", return_value=True),
                    patch.dict(os.environ, {"UTL_DATA_DIR": "", "APPDATA": str(appdata_dir)}, clear=False),
                ):
                    info0 = paths_mod.get_data_dir_info()
                    self.assertTrue(info0["portable_exists"])
                    self.assertEqual(info0["mode"], "portable")
                    for sub in ("themes", "logs", "backups", "scripts", "cache", "disk_sweep", "net_doctor"):
                        self.assertTrue((app_dir / "data" / sub).is_dir(), f"missing subdir {sub}")

                    # Switch to custom path
                    ok_c, _msg_c = paths_mod.set_custom_data_dir(custom_dir)
                    self.assertTrue(ok_c)
                    info2 = paths_mod.get_data_dir_info()
                    self.assertEqual(info2["mode"], "custom")
                    self.assertEqual(info2["current_dir"], custom_dir.resolve())

                    # Smoke-open DataDirDialog
                    dlg = DataDirDialog()
                    dlg.show()
                    app.processEvents()
                    self.assertTrue(dlg.btn_reset_custom.isEnabled())
                    dlg.close()
                    dlg.deleteLater()

                    # Clear custom pointer
                    paths_mod.set_custom_data_dir(None)

                # Non-portable locations (Desktop / Downloads / Program Files) fall back to %APPDATA%
                fake_desktop = Path(app_tmp) / "Desktop"
                fake_downloads = Path(app_tmp) / "Downloads"
                fake_desktop.mkdir(exist_ok=True)
                fake_downloads.mkdir(exist_ok=True)
                for bad_dir in (fake_desktop, fake_downloads):
                    paths_mod._CACHED_DATA_DIR = None
                    paths_mod._PORTABLE_EXISTED_AT_STARTUP = None
                    with (
                        patch.object(paths_mod, "get_app_dir", return_value=bad_dir),
                        patch.object(paths_mod, "is_frozen", return_value=True),
                        patch.dict(
                            os.environ,
                            {"UTL_DATA_DIR": "", "APPDATA": str(appdata_dir), "USERPROFILE": str(app_tmp)},
                            clear=False,
                        ),
                    ):
                        info_bad = paths_mod.get_data_dir_info()
                        self.assertEqual(info_bad["mode"], "appdata", f"expected appdata for {bad_dir}")
                        self.assertFalse((bad_dir / "data").exists(), f"should not create data\\ in {bad_dir}")
            finally:
                paths_mod._CACHED_DATA_DIR = orig_cache
                paths_mod._PORTABLE_EXISTED_AT_STARTUP = orig_flag

    def test_management_sections_toggle_settings_sidebar_and_runtime(self) -> None:
        from PyQt6.QtGui import QFontMetrics
        from PyQt6.QtWidgets import QComboBox, QPushButton, QSpinBox

        from src.models import TOGGLEABLE_SECTION_IDS
        from src.theme_engine import ThemeEngine, generate_qss
        from src.ui.settings_view import SETTINGS_SECTIONS, SettingsView
        from src.ui.sidebar import Sidebar

        # 1. Backward compatibility & sanitization in AppSettings
        legacy = AppSettings.from_dict({"active_theme_id": "soft_dark"})
        self.assertEqual(legacy.disabled_sections, [])
        self.assertTrue(legacy.check_launcher_updates_on_start)
        self.assertEqual(legacy.sidebar_cat_height, 200)

        sanitized = AppSettings.from_dict(
            {
                "disabled_sections": ["disks", "settings", "unknown_xyz", "disks", "system_hub", "logs"],
                "check_launcher_updates_on_start": False,
                "sidebar_cat_height": 340,
            }
        )
        self.assertEqual(sanitized.disabled_sections, ["disks", "system_hub"])
        self.assertTrue(sanitized.is_section_enabled("settings"))
        self.assertFalse(sanitized.is_section_enabled("disks"))
        self.assertFalse(sanitized.check_launcher_updates_on_start)
        self.assertEqual(sanitized.sidebar_cat_height, 340)

        clamped = AppSettings.from_dict({"sidebar_cat_height": 10})
        self.assertEqual(clamped.sidebar_cat_height, 72)

        app = QApplication.instance() or QApplication([])
        theme = BUILTIN_THEMES[0]
        app.setStyleSheet(generate_qss(theme))

        # Verify liquid glass mode produces matte high-opacity QMenu background
        glass_qss = generate_qss(theme, glass_enabled=True, glass_opacity=0.60)
        self.assertIn("QMenu {", glass_qss)
        self.assertIn("rgba(", glass_qss)
        self.assertIn("QSplitter#SidebarSplitter::handle:vertical", glass_qss)

        # 2. Sidebar visibility, splitter, fallback, and persistent check menu
        from PyQt6.QtCore import QPointF, Qt
        from PyQt6.QtGui import QMouseEvent
        from src.ui.sidebar import _PersistentCheckMenu

        sb = Sidebar(disabled_sections=["system_hub", "disks"], sidebar_cat_height=260)
        self.assertTrue(hasattr(sb, "_splitter"))
        self.assertTrue(sb._section_buttons["system_hub"].isHidden())
        self.assertTrue(sb._section_buttons["disks"].isHidden())
        self.assertFalse(sb._section_buttons["settings"].isHidden())
        self.assertFalse(sb._section_buttons["profiles"].isHidden())
        self.assertNotIn("logs", sb._section_buttons)
        self.assertNotIn("scheduler", sb._section_buttons)
        sb.set_active("profiles", emit=False)
        sb.set_disabled_sections(["profiles", "system_hub", "disks"])
        self.assertEqual(sb.current_key(), "all")
        self.assertTrue(sb._section_buttons["profiles"].isHidden())
        sb.set_disabled_sections([])
        self.assertFalse(sb._section_buttons["profiles"].isHidden())

        # Persistent menu keeps open when triggering checkable action and paints matte surface
        app.setProperty(
            "_utl_menu_style",
            {"bg_hex": theme.bg_card, "border_hex": theme.border_color, "radius": 10, "glass_enabled": True, "is_light": False},
        )
        menu = _PersistentCheckMenu(sb)
        act = menu.addAction("Test Check")
        act.setCheckable(True)
        act.setChecked(True)
        menu.show()
        app.processEvents()
        pix = menu.grab()
        self.assertGreaterEqual(pix.toImage().pixelColor(pix.width() - 4, 4).alpha(), 200)
        rect = menu.actionGeometry(act)
        ev = QMouseEvent(
            QMouseEvent.Type.MouseButtonRelease,
            QPointF(rect.center()),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
        menu.mouseReleaseEvent(ev)
        self.assertFalse(act.isChecked())
        self.assertTrue(menu.isVisible())
        menu.close()
        menu.deleteLater()
        sb.deleteLater()

        # 3. SettingsView 6-section tabs (with embedded Scheduler), switch sync, and layout check
        from src.scheduler import TaskScheduler

        with tempfile.TemporaryDirectory() as tmp:
            te = ThemeEngine(Path(tmp) / "themes")
            sched = TaskScheduler(path=Path(tmp) / "sched.json")
            sv = SettingsView(te, AppSettings(disabled_sections=["journal"]), scheduler=sched)
            sv.resize(1080, 760)
            sv.show()
            app.processEvents()

            emitted: list[list[str]] = []
            sv.disabled_sections_changed.connect(lambda lst: emitted.append(list(lst)))

            self.assertEqual(list(sv.section_buttons.keys()), [k for k, _ in SETTINGS_SECTIONS])
            self.assertIn("scheduler", sv.section_buttons)
            self.assertIsNotNone(sv._scheduler_view)
            for sec_key, _lbl in SETTINGS_SECTIONS:
                sv.set_active_section(sec_key)
                app.processEvents()
                self.assertEqual(sv.current_section(), sec_key)

                for btn in sv.findChildren(QPushButton):
                    if not btn.isVisible() or btn.objectName() in ("ThemePresetDeleteBtn",):
                        continue
                    has_action = btn.receivers(btn.clicked) > 0 or btn.menu() is not None
                    self.assertTrue(has_action, f"settings[{sec_key}]: button '{btn.text()}' has no handler")
                    txt = btn.text().strip()
                    if txt:
                        fm = QFontMetrics(btn.font())
                        self.assertGreaterEqual(
                            btn.width(),
                            fm.horizontalAdvance(txt),
                            f"settings[{sec_key}]: button '{txt}' width {btn.width()} < text {fm.horizontalAdvance(txt)}",
                        )
                for sp in sv.findChildren(QSpinBox):
                    if not sp.isVisible():
                        continue
                    fm = QFontMetrics(sp.font())
                    sample = (
                        sp.specialValueText()
                        if (sp.value() == sp.minimum() and sp.specialValueText())
                        else f"{sp.value()}{sp.suffix()}"
                    )
                    self.assertGreaterEqual(
                        sp.width(),
                        fm.horizontalAdvance(sample) + 26,
                        f"settings[{sec_key}]: QSpinBox '{sample}' width {sp.width()} too narrow",
                    )
                for cb in sv.findChildren(QComboBox):
                    if not cb.isVisible():
                        continue
                    txt = cb.currentText()
                    if txt:
                        fm = QFontMetrics(cb.font())
                        self.assertGreaterEqual(
                            cb.width(),
                            min(200, fm.horizontalAdvance(txt)) + 26,
                            f"settings[{sec_key}]: QComboBox '{txt}' width {cb.width()} too narrow",
                        )

            # Toggling switches emits disabled_sections_changed
            sv.set_active_section("sections")
            app.processEvents()
            self.assertFalse(sv._section_switches["journal"].isChecked())
            self.assertTrue(sv._section_switches["disks"].isChecked())
            sv._section_switches["disks"].setChecked(False)
            self.assertTrue(emitted)
            self.assertIn("disks", emitted[-1])
            self.assertIn("journal", emitted[-1])

            # Silent sync does not emit and updates internal _pos
            prev_len = len(emitted)
            sv.sync_disabled_sections(list(TOGGLEABLE_SECTION_IDS))
            self.assertEqual(len(emitted), prev_len)
            self.assertFalse(sv._section_switches["profiles"].isChecked())
            self.assertEqual(sv._section_switches["profiles"]._pos, 0.0)
            sv.sync_disabled_sections([])
            self.assertTrue(sv._section_switches["profiles"].isChecked())
            self.assertEqual(sv._section_switches["profiles"]._pos, 1.0)

            sv.close()
            sv.deleteLater()

        # 4. Hub views lazy loading & theme/cleanup forwarding
        from src.ui.hub_views import DisksHubView, SystemHubView

        disks_hub = DisksHubView(theme)
        self.assertEqual(disks_hub.tabs.count(), 2)
        self.assertIsNotNone(disks_hub.get_view("disk_sweep"))
        self.assertIsNone(disks_hub.get_view("disk_health"))
        disks_hub.open_tab("disk_health")
        self.assertIsNotNone(disks_hub.get_view("disk_health"))
        disks_hub.set_theme(BUILTIN_THEMES[1])
        disks_hub.cleanup()
        disks_hub.deleteLater()

        sys_hub = SystemHubView(theme)
        self.assertEqual(sys_hub.tabs.count(), 3)
        self.assertIsNotNone(sys_hub.get_view("sys_monitor"))
        self.assertIsNone(sys_hub.get_view("startup"))
        sys_hub.open_tab("startup")
        self.assertIsNotNone(sys_hub.get_view("startup"))
        sys_hub.open_tab("software")
        self.assertIsNotNone(sys_hub.get_view("software"))
        sys_hub.set_window_active(False)
        sys_hub.set_poll_interval(2000)
        sys_hub.set_theme(BUILTIN_THEMES[1])
        sys_hub.cleanup()
        sys_hub.deleteLater()

        # 5. clean_child_env strips _MEI* segments from PATH and PYTHONHOME/PYTHONPATH
        from src.win_utils import clean_child_env

        dirty_env = {
            "PATH": r"C:\Windows\System32;C:\Users\u\AppData\Local\Temp\_MEI12345;C:\Tools",
            "PYTHONPATH": r"C:\Users\u\AppData\Local\Temp\_MEI12345\lib",
            "_MEIPASS2": r"C:\Users\u\AppData\Local\Temp\_MEI12345",
            "_PYI_APPLICATION_HOME_DIR": r"C:\Users\u\AppData\Local\Temp\_MEI12345",
            "KEEP_ME": "ok",
        }
        cleaned = clean_child_env(dirty_env)
        self.assertNotIn("_MEIPASS2", cleaned)
        self.assertNotIn("_PYI_APPLICATION_HOME_DIR", cleaned)
        self.assertNotIn("PYTHONPATH", cleaned)
        self.assertNotIn("_MEI12345", cleaned["PATH"])
        self.assertIn(r"C:\Windows\System32", cleaned["PATH"])
        self.assertEqual(cleaned["KEEP_ME"], "ok")

    def test_launcher_github_self_updater(self) -> None:
        from unittest.mock import MagicMock

        from src.github_client import GitHubAsset, GitHubRelease
        from src.self_updater import (
            LAUNCHER_GITHUB_OWNER,
            LAUNCHER_GITHUB_REPO,
            check_launcher_github_update,
            compute_file_sha256,
            download_launcher_github_update,
            is_newer_launcher_version,
        )

        # Version comparison
        self.assertTrue(is_newer_launcher_version("v2.1.0", "2.0.0"))
        self.assertTrue(is_newer_launcher_version("v2.0.1", "2.0.0"))
        self.assertTrue(is_newer_launcher_version("2.0.0", "2.0.0-rc.1"))
        self.assertFalse(is_newer_launcher_version("v2.0.0", "2.0.0"))
        self.assertFalse(is_newer_launcher_version("v1.9.9", "2.0.0"))
        self.assertFalse(is_newer_launcher_version("v2.0.0-rc.1", "2.0.0"))
        self.assertFalse(is_newer_launcher_version("latest", "2.0.0"))

        # Check up-to-date
        same_rel = GitHubRelease(tag_name="v2.0.0", name="v2.0.0", html_url="https://example.com/v2.0.0")
        client = MagicMock()
        client.fetch_releases.return_value = ([same_rel], "etag-1", False)
        res_same = check_launcher_github_update(client, current_version="2.0.0")
        client.fetch_releases.assert_called_with(LAUNCHER_GITHUB_OWNER, LAUNCHER_GITHUB_REPO, etag="")
        self.assertFalse(res_same.update_available)
        self.assertEqual(res_same.latest_version, "v2.0.0")

        # Check newer release with SHA-256 in body
        real_exe = Path(sys.executable)
        real_sha = compute_file_sha256(real_exe)
        exe_asset = GitHubAsset(
            name="UnifiedToolLauncher.exe",
            download_url="https://example.com/UnifiedToolLauncher.exe",
            size=real_exe.stat().st_size,
        )
        new_rel = GitHubRelease(
            tag_name="v2.1.0",
            name="v2.1.0",
            html_url="https://example.com/v2.1.0",
            body=f"Release notes\n{real_sha}  UnifiedToolLauncher.exe\n",
            assets=[exe_asset],
        )
        pre_rel = GitHubRelease(tag_name="v3.0.0-alpha.1", name="alpha", prerelease=True)
        client.fetch_releases.return_value = ([pre_rel, new_rel], "etag-2", False)
        res_new = check_launcher_github_update(client, current_version="2.0.0", etag="etag-1")
        self.assertTrue(res_new.update_available)
        self.assertEqual(res_new.latest_version, "v2.1.0")
        self.assertEqual(res_new.expected_sha256, real_sha)
        self.assertIsNotNone(res_new.exe_asset)

        # Download valid PE binary
        import shutil

        with tempfile.TemporaryDirectory() as tmp:
            dl_client = MagicMock()

            def _copy_valid(_url, dest, **_kw):
                shutil.copy2(real_exe, dest)
                return real_sha

            dl_client.download_file.side_effect = _copy_valid
            ok, out_path, info, err = download_launcher_github_update(
                new_rel,
                exe_asset,
                dl_client,
                dest_dir=Path(tmp),
                expected_sha256=real_sha,
            )
            self.assertTrue(ok, err)
            self.assertIsNotNone(out_path)
            self.assertTrue(out_path.exists())
            self.assertTrue(info.pe_valid)
            self.assertEqual(info.sha256, real_sha)

            # Reject corrupted/non-PE binary
            def _write_bad(_url, dest, **_kw):
                Path(dest).write_bytes(b"NOT_A_PE")
                return "0" * 64

            dl_client.download_file.side_effect = _write_bad
            ok_bad, out_bad, _info_bad, err_bad = download_launcher_github_update(
                new_rel,
                exe_asset,
                dl_client,
                dest_dir=Path(tmp),
                expected_sha256="",
            )
            self.assertFalse(ok_bad)
            self.assertIsNone(out_bad)
            self.assertTrue(bool(err_bad))


        # Check launcher catalog updater + offline backup staging
        import json

        from src.catalog_client import CatalogClient, CatalogLauncherRelease
        from src.self_updater import (
            check_launcher_catalog_update,
            download_launcher_catalog_release,
            get_launcher_backup_info,
            stage_current_launcher_backup,
        )

        with tempfile.TemporaryDirectory() as tmp:
            cat_file = Path(tmp) / "catalog.json"
            cat_file.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "launcher": [
                            {
                                "version": "2.1.0",
                                "channel": "stable",
                                "date": "2026-12-29T00:00:00Z",
                                "url": real_exe.as_uri(),
                                "sha256": real_sha,
                                "notes": "New version",
                            },
                            {
                                "version": "1.9.0",
                                "channel": "stable",
                                "date": "2026-11-01T00:00:00Z",
                                "url": real_exe.as_uri(),
                                "sha256": real_sha,
                                "notes": "Older version for rollback",
                            },
                        ],
                        "tools": [],
                    }
                ),
                encoding="utf-8",
            )
            cat_client = CatalogClient(catalog_url=cat_file.as_uri(), cache_dir=Path(tmp) / "cache", ttl_minutes=20)
            cat_res = check_launcher_catalog_update(cat_client, current_version="2.0.0")
            self.assertTrue(cat_res.update_available)
            self.assertEqual(cat_res.latest_version, "2.1.0")
            self.assertEqual(len(cat_res.all_releases), 2)

            old_rel = CatalogLauncherRelease(version="1.9.0", url=real_exe.as_uri(), sha256=real_sha)
            ok_cat, out_cat, info_cat, err_cat = download_launcher_catalog_release(
                old_rel, cat_client, dest_dir=Path(tmp) / "dl"
            )
            self.assertTrue(ok_cat, err_cat)
            self.assertIsNotNone(out_cat)
            self.assertTrue(info_cat.pe_valid)
            self.assertEqual(info_cat.sha256, real_sha)

            bak_path = stage_current_launcher_backup(exe_path=real_exe, version="2.0.0", data_dir=Path(tmp) / "data")
            self.assertIsNotNone(bak_path)
            binfo = get_launcher_backup_info(data_dir=Path(tmp) / "data")
            self.assertIsNotNone(binfo)
            self.assertEqual(binfo["version"], "2.0.0")

    def test_hybrid_installer_assets_backup_cleanup_and_helper(self) -> None:
        import json
        from unittest.mock import MagicMock, patch

        from src.catalog_client import CatalogLauncherRelease, parse_catalog_dict
        from src.github_client import GitHubAsset, GitHubRelease
        from src.self_updater import (
            backup_user_configs_before_update,
            cleanup_stale_update_files,
            compute_file_sha256,
            download_launcher_catalog_release,
            is_installer_path,
            launch_installer_self_update,
            pick_launcher_exe_asset,
            pick_launcher_setup_asset,
        )

        # Asset selection keeps Setup.exe separate from portable .exe
        a_exe = GitHubAsset(name="UnifiedToolLauncher.exe", download_url="https://ex/app.exe", size=10)
        a_setup = GitHubAsset(name="UnifiedToolLauncher_Setup.exe", download_url="https://ex/setup.exe", size=20)
        rel = GitHubRelease(tag_name="v2.2.0", name="v2.2.0", html_url="https://ex", assets=[a_setup, a_exe])
        self.assertIs(pick_launcher_exe_asset(rel), a_exe)
        self.assertIs(pick_launcher_setup_asset(rel), a_setup)
        self.assertTrue(is_installer_path("UnifiedToolLauncher_Setup_2.2.0.exe"))
        self.assertFalse(is_installer_path("UnifiedToolLauncher_2.2.0.exe"))

        # Backward-compatible catalog parsing (with and without installer fields)
        manifest = parse_catalog_dict(
            {
                "schema_version": 1,
                "launcher": [
                    {
                        "version": "2.2.0",
                        "url": "https://ex/UnifiedToolLauncher.exe",
                        "sha256": "a" * 64,
                        "installer_url": "https://ex/UnifiedToolLauncher_Setup.exe",
                        "installer_sha256": "b" * 64,
                        "installer_size": 12345,
                    },
                    {
                        "version": "2.1.0",
                        "url": "https://ex/UnifiedToolLauncher.exe",
                        "sha256": "c" * 64,
                    },
                ],
                "tools": [],
            }
        )
        self.assertEqual(manifest.launcher[0].installer_size, 12345)
        self.assertEqual(len(manifest.launcher[0].to_github_release().assets), 2)
        self.assertEqual(manifest.launcher[1].installer_url, "")
        self.assertEqual(len(manifest.launcher[1].to_github_release().assets), 1)

        real_exe = Path(sys.executable)
        real_sha = compute_file_sha256(real_exe)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            data_dir = tmp_path / "data"
            updates_dir = tmp_path / "updates"
            logs_dir = tmp_path / "logs"
            (data_dir / "scripts").mkdir(parents=True)
            updates_dir.mkdir(parents=True)
            logs_dir.mkdir(parents=True)
            (data_dir / "settings.json").write_text('{"theme":"dark"}', encoding="utf-8")
            (data_dir / "scripts" / "net_fix.bat").write_text("@echo off\n", encoding="utf-8")

            # Config backup before update
            bdir = backup_user_configs_before_update(data_dir=data_dir, version="2.1.1")
            self.assertIsNotNone(bdir)
            self.assertTrue((bdir / "settings.json").is_file())
            manifest_json = json.loads((bdir / "manifest.json").read_text(encoding="utf-8"))
            self.assertIn("net_fix.bat", manifest_json["scripts"])

            # Prefer Setup.exe download when available
            from src.catalog_client import CatalogClient

            cat_client = CatalogClient(catalog_url="https://ex/catalog.json", cache_dir=tmp_path / "cache")
            cat_rel = CatalogLauncherRelease(
                version="2.2.0",
                url=real_exe.as_uri(),
                sha256=real_sha,
                installer_url=real_exe.as_uri(),
                installer_sha256=real_sha,
            )
            ok_dl, dl_path, dl_info, dl_err = download_launcher_catalog_release(
                cat_rel, cat_client, dest_dir=updates_dir, prefer_installer=True
            )
            self.assertTrue(ok_dl, dl_err)
            self.assertIsNotNone(dl_path)
            self.assertTrue(is_installer_path(dl_path))
            self.assertEqual(dl_info.sha256, real_sha)

            # Generate helper .cmd without executing Setup.exe
            captured_cmds: list[list[str]] = []

            def _fake_popen(cmd, **_kw):
                captured_cmds.append(list(cmd))
                return MagicMock()

            with (
                patch("src.self_updater.is_frozen", return_value=True),
                patch("src.self_updater.get_updates_dir", return_value=updates_dir),
                patch("src.self_updater.get_update_logs_dir", return_value=logs_dir),
                patch("src.self_updater.stage_current_launcher_backup", return_value=None),
                patch("src.self_updater.backup_user_configs_before_update", return_value=bdir),
                patch("src.self_updater.subprocess.Popen", side_effect=_fake_popen),
                patch("src.self_updater.get_action_journal", return_value=MagicMock()),
            ):
                ok_upd, _msg = launch_installer_self_update(dl_path, app_dir=tmp_path / "App Dir")
            self.assertTrue(ok_upd)
            self.assertEqual(len(captured_cmds), 1)
            cmd_file = Path(captured_cmds[0][2])
            self.assertTrue(cmd_file.is_file())
            cmd_text = cmd_file.read_text(encoding="utf-8")
            self.assertIn("/SILENT", cmd_text)
            self.assertIn("/CLOSEAPPLICATIONS", cmd_text)
            self.assertIn(f'/DIR="{(tmp_path / "App Dir").resolve()}"', cmd_text)

            # Cleanup stale update files
            removed = cleanup_stale_update_files(updates_dir=updates_dir)
            self.assertGreaterEqual(removed, 2)
            self.assertFalse(dl_path.exists())
            self.assertFalse(cmd_file.exists())


if __name__ == "__main__":
    unittest.main()
