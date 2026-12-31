"""Comprehensive QA suite for Unified Tool Launcher.

Covers:
1. Corrupted/empty configs & missing external files/resources.
2. GUI smoke test across all sidebar tabs in an isolated data directory.
3. Network module (timeouts, error codes, UAC cancel, WlanGameModeGuard rollback, socket close).
4. Memory/process/disk safety (invalid & protected PIDs, repeated cycles handle/RSS dynamics).
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import psutil
from PyQt6.QtWidgets import QApplication

from src import paths
from src.disk_sweep.cleaner import CleanerService
from src.disk_sweep.locks import LocksInspector
from src.disk_sweep.models import ScanItem
from src.disk_sweep.quarantine import QuarantineManager
from src.disk_sweep.safety import SafetyGuard
from src.disk_sweep.storage import DiskSweepStorage
from src.models import AppSettings, ToolItem, ToolStatus
from src.net_doctor import history_store, scanner, speedtest_engine, system_actions
from src.process_manager import ProcessManager
from src.storage import load_profiles, load_settings, load_theme_files, load_tools
from src.ui.main_window import MainWindow, build_fallback_app_icon


_QAPP: QApplication | None = None


def _get_qapp() -> QApplication:
    global _QAPP
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    _QAPP = app
    return app


class TestCorruptedConfigsAndMissingFiles(unittest.TestCase):
    def test_empty_and_malformed_launcher_configs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            themes_dir = d / "themes"
            themes_dir.mkdir(parents=True, exist_ok=True)

            payloads = ["", "   ", "{bad json", "[]", "null", '{"poll_interval_ms": "oops", "categories": "bad"}']
            for idx, body in enumerate(payloads):
                (d / "tools.json").write_text(body, encoding="utf-8")
                (d / "profiles.json").write_text(body, encoding="utf-8")
                (d / "settings.json").write_text(body, encoding="utf-8")
                (themes_dir / f"bad_{idx}.json").write_text(body, encoding="utf-8")

                self.assertEqual(load_tools(d / "tools.json"), [])
                self.assertEqual(load_profiles(d / "profiles.json"), [])
                settings = load_settings(d / "settings.json")
                self.assertIsInstance(settings, AppSettings)
                self.assertTrue(len(settings.categories) > 0)
                self.assertIsInstance(load_theme_files(themes_dir), list)

    def test_empty_and_malformed_disk_sweep_configs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            storage = DiskSweepStorage(base_dir=Path(tmp) / "disk_sweep")
            for body in (
                "",
                "{broken",
                "123",
                '{"max_entries": "not_an_int"}',
                '[{"timestamp": "bad", "removed_count": "NaN"}]',
            ):
                storage.rules_path.write_text(body, encoding="utf-8")
                storage.whitelist_path.write_text(body, encoding="utf-8")
                storage.settings_path.write_text(body, encoding="utf-8")
                storage.history_path.write_text(body, encoding="utf-8")

                self.assertTrue(len(storage.load_rules()) > 0)
                self.assertIsNotNone(storage.load_whitelist())
                self.assertIsNotNone(storage.load_settings())
                self.assertIsInstance(storage.load_history(), list)

    def test_empty_and_malformed_net_doctor_configs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"UTL_DATA_DIR": tmp}, clear=False):
                nd_dir = Path(history_store.get_app_data_dir())
                self.assertEqual(nd_dir, Path(tmp) / "net_doctor")

                for body in ("", "{broken", "not-json", "123"):
                    (nd_dir / "history.json").write_text(body, encoding="utf-8")
                    (nd_dir / "settings.json").write_text(body, encoding="utf-8")

                    self.assertEqual(history_store.load_history(), [])
                    cfg = history_store.load_settings()
                    self.assertIn(cfg.get("theme"), ("dark", "light", "auto"))
                    self.assertIn(cfg.get("lang"), ("ru", "en"))

    def test_missing_entry_and_stop_script_paths(self) -> None:
        _get_qapp()
        pm = ProcessManager()
        missing_dir = Path(tempfile.gettempdir()) / "__nonexistent_utl_qa__"
        tool = ToolItem(
            id="missing_tool",
            name="Missing Tool",
            entry_path=str(missing_dir / "missing.bat"),
            working_dir=str(missing_dir),
            stop_mode="stop_script",
            stop_script_path=str(missing_dir / "missing_stop.bat"),
            process_names=[],
        )
        pm.set_tools([tool])
        pm._start_tool_sync(tool, False)
        self.assertEqual(pm.get_status(tool.id), ToolStatus.ERROR)

        # Stopping with a missing stop script should complete cleanly without raising
        pm._stop_tool_sync(tool)
        self.assertEqual(pm.get_status(tool.id), ToolStatus.STOPPED)
        pm.stop_monitoring()

    def test_fallback_app_icon_when_ico_missing(self) -> None:
        _get_qapp()
        fake_missing = Path(tempfile.gettempdir()) / "__no_such_app_icon__.ico"
        with patch("src.ui.main_window.get_resource_path", return_value=fake_missing):
            icon = build_fallback_app_icon("#6C8CFF")
            self.assertFalse(icon.isNull())
            self.assertFalse(icon.pixmap(32, 32).isNull())


class TestGuiSmokeIsolated(unittest.TestCase):
    def test_main_window_tab_switching_and_clean_quit(self) -> None:
        app = _get_qapp()
        with tempfile.TemporaryDirectory() as tmp:
            old_cached = paths._CACHED_DATA_DIR
            paths._CACHED_DATA_DIR = Path(tmp)
            try:
                with patch.dict(os.environ, {"UTL_DATA_DIR": tmp}, clear=False):
                    win = MainWindow()
                    try:
                        # Switch through all category, hub, and management tabs
                        for key in (
                            "all",
                            "dpi",
                            "apps",
                            "games",
                            "other",
                            "profiles",
                            "disks",
                            "disk_sweep",
                            "disk_health",
                            "net_diag",
                            "system_hub",
                            "sys_monitor",
                            "startup",
                            "software",
                            "journal",
                            "scheduler",
                            "settings",
                            "all",
                        ):
                            win.sidebar.set_active(key)
                            win._on_nav_changed(key)
                            app.processEvents()

                        # Verify clean quit stops background monitoring and hides tray
                        win._quit_app()
                        app.processEvents()
                        self.assertTrue(win._force_quit)
                    finally:
                        win._cleanup_all_services()
                        win.deleteLater()
                        app.processEvents()
            finally:
                paths._CACHED_DATA_DIR = old_cached


class TestNetworkModuleQA(unittest.TestCase):
    def test_run_cmd_ex_missing_binary_timeout_and_nonzero(self) -> None:
        rc, _, err = scanner.run_cmd_ex(["__utl_nonexistent_cmd_qa__"], timeout=3)
        self.assertEqual(rc, -1)
        self.assertTrue(bool(err))

        rc_nz, _, _ = scanner.run_cmd_ex(["cmd.exe", "/c", "exit", "7"], timeout=5)
        self.assertEqual(rc_nz, 7)

        with patch("src.net_doctor.scanner.subprocess.run", side_effect=subprocess.TimeoutExpired(cmd="ping", timeout=1)):
            rc_to, out_to, err_to = scanner.run_cmd_ex(["ping", "127.0.0.1"], timeout=1)
            self.assertEqual(rc_to, -1)
            self.assertEqual(out_to, "")
            self.assertTrue(bool(err_to))

    def test_apply_batch_fixes_uac_cancelled_and_error(self) -> None:
        with patch("src.net_doctor.system_actions.run_elevated_powershell", return_value=(False, "Запрос прав Администратора (UAC) был отклонён.")):
            res = system_actions.apply_batch_fixes(["FLUSH_DNS"], {})
            self.assertFalse(res["ok"])
            self.assertTrue(res["uac_cancelled"])
            self.assertEqual(res["failed"], ["FLUSH_DNS"])

        with patch("src.net_doctor.system_actions.run_elevated_powershell", return_value=(False, "Превышен таймаут выполнения (25с).")):
            res = system_actions.apply_batch_fixes(["FLUSH_DNS"], {})
            self.assertFalse(res["ok"])
            self.assertFalse(res["uac_cancelled"])
            self.assertIn("таймаут", res["message"].lower())

        res_empty = system_actions.apply_batch_fixes([], {})
        self.assertFalse(res_empty["ok"])
        self.assertEqual(res_empty["applied"], [])

    def test_wlan_game_mode_guard_enable_rollback_and_restore(self) -> None:
        guard = system_actions.WlanGameModeGuard()

        # Case 1: verification fails -> disabled_by_us stays False
        with (
            patch("src.net_doctor.system_actions.run_elevated_powershell", return_value=(True, "")),
            patch("src.net_doctor.scanner.get_wlan_autoconfig_status", return_value={"enabled": True}),
        ):
            ok, err = guard.enable_game_mode("Wi-Fi", timer_minutes=60)
            self.assertFalse(ok)
            self.assertTrue(bool(err))
            self.assertFalse(guard.status()["active_by_us"])

        # Case 2: enable succeeds -> restore_on_exit restores WLAN AutoConfig
        calls: list[str] = []

        def fake_run(script: str, timeout_sec: int = 25):
            calls.append(script)
            return True, ""

        with (
            patch("src.net_doctor.system_actions.run_elevated_powershell", side_effect=fake_run),
            patch("src.net_doctor.system_actions.is_admin", return_value=False),
            patch("src.net_doctor.scanner.get_wlan_autoconfig_status", return_value={"enabled": False}),
        ):
            ok, err = guard.enable_game_mode("Wi-Fi", timer_minutes=60)
            self.assertTrue(ok)
            self.assertEqual(err, "")
            self.assertTrue(guard.status()["active_by_us"])

            guard.restore_on_exit()
            self.assertFalse(guard.status()["active_by_us"])
            self.assertTrue(any("enabled=yes" in c for c in calls))

        # Case 3: explicit disable_game_mode
        calls.clear()
        with (
            patch("src.net_doctor.system_actions.run_elevated_powershell", side_effect=fake_run),
            patch("src.net_doctor.scanner.get_wlan_autoconfig_status", return_value={"enabled": False}),
        ):
            ok, _ = guard.enable_game_mode("Wi-Fi", timer_minutes=0)
            self.assertTrue(ok)
            ok_dis, _ = guard.disable_game_mode()
            self.assertTrue(ok_dis)
            self.assertFalse(guard.status()["active_by_us"])
            self.assertTrue(any("enabled=yes" in c for c in calls))

    def test_speedtest_safe_close_handles_errors_and_none(self) -> None:
        speedtest_engine._safe_close(None)

        bad_conn = MagicMock()
        bad_conn.close.side_effect = OSError("socket already closed")
        speedtest_engine._safe_close(bad_conn)
        bad_conn.close.assert_called_once()


class TestMemoryAndProcessSafetyQA(unittest.TestCase):
    def test_kill_pid_rejects_invalid_and_protected_pids(self) -> None:
        pm = ProcessManager()
        for bad_pid in (0, -1, -999):
            ok, msg = pm.kill_pid(bad_pid)
            self.assertFalse(ok)
            self.assertIn("Некорректный", msg)

        for protected_pid in (4, os.getpid()):
            ok, msg = pm.kill_pid(protected_pid)
            self.assertFalse(ok)
            self.assertIn("Защищённый", msg)

        # Mocked protected system process names
        for sys_name in ("lsass.exe", "csrss.exe", "services.exe"):
            fake_proc = MagicMock()
            fake_proc.name.return_value = sys_name
            with patch("src.process_manager.psutil.Process", return_value=fake_proc):
                ok, msg = pm.kill_pid(123456)
                self.assertFalse(ok)
                self.assertIn(sys_name, msg.lower())

        # Non-existent PID returns cleanly
        ok_missing, _ = pm.kill_pid(99999999)
        self.assertTrue(ok_missing)

    def test_repeated_cycles_handle_and_memory_stability(self) -> None:
        pm = ProcessManager()
        tool = ToolItem(id="qa_probe", name="Probe", process_names=["__nonexistent_utl_proc__.exe"])
        pm.set_tools([tool])

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            quarantine_dir = root / "quarantine"
            sample_dir = root / "samples"
            sample_dir.mkdir(parents=True, exist_ok=True)
            files = []
            for i in range(5):
                fp = sample_dir / f"temp_{i}.tmp"
                fp.write_bytes(b"x" * 1024)
                files.append(fp)

            safety = SafetyGuard(data_root_path=root / "data")
            locks = LocksInspector()
            quarantine = QuarantineManager(quarantine_root=quarantine_dir, safety_guard=safety)
            cleaner = CleanerService(safety, locks, quarantine)
            scan_items = [
                ScanItem(
                    path=str(fp),
                    size_bytes=fp.stat().st_size,
                    last_write_ts=fp.stat().st_mtime,
                    rule_id="qa_tmp",
                    category="temp",
                )
                for fp in files
            ]

            me = psutil.Process(os.getpid())
            # Warmup cycle
            pm.get_tool_processes(tool)
            cleaner.build_dry_run_plan(scan_items)
            for fp in files:
                locks.inspect_file(str(fp))

            start_handles = me.num_handles() if hasattr(me, "num_handles") else 0
            start_rss_mb = me.memory_info().rss / (1024 * 1024)

            for _ in range(6):
                procs = pm.get_tool_processes(tool)
                self.assertEqual(procs, [])
                plan = cleaner.build_dry_run_plan(scan_items)
                self.assertEqual(len(plan.actionable_items), len(files))
                for fp in files:
                    res = locks.inspect_file(str(fp))
                    self.assertFalse(res.is_locked)

            end_handles = me.num_handles() if hasattr(me, "num_handles") else 0
            end_rss_mb = me.memory_info().rss / (1024 * 1024)

            pm.stop_monitoring()
            if start_handles > 0:
                self.assertLessEqual(end_handles - start_handles, 30)
            self.assertLessEqual(end_rss_mb - start_rss_mb, 50.0)


if __name__ == "__main__":
    unittest.main()
