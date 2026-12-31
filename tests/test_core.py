"""Core unit & integration tests for Unified Tool Launcher."""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from unittest.mock import patch
from pathlib import Path

import psutil

from src.models import (
    AppSettings,
    CategoryItem,
    ProfileAction,
    ProfileItem,
    ThemeConfig,
    ToolItem,
    ToolStatus,
    default_categories,
)
from src.process_manager import ProcessManager
from src.scanner import (
    detect_process_names_from_bat,
    discover_installed_shortcuts,
    is_excluded_name,
    parse_lnk_shortcut,
    parse_url_shortcut,
    scan_folder,
)
from src.storage import load_profiles, load_settings, load_tools, save_profiles, save_settings, save_tools
from src.theme_engine import BUILTIN_THEMES, ThemeEngine, generate_qss


class TestStorage(unittest.TestCase):
    def test_tools_profiles_settings_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            tool = ToolItem(
                id="t1",
                name="Zapret",
                category="dpi",
                entry_path="C:/zapret/general.bat",
                working_dir="C:/zapret",
                available_scripts=["C:/zapret/general.bat", "C:/zapret/general_alt.bat"],
                process_names=["winws.exe"],
                stop_mode="taskkill_tree",
                run_as_admin=True,
                auto_start_with_launcher=True,
            )
            save_tools([tool], d / "tools.json")
            loaded_tools = load_tools(d / "tools.json")
            self.assertEqual(len(loaded_tools), 1)
            self.assertEqual(loaded_tools[0].to_dict(), tool.to_dict())

            prof = ProfileItem(
                id="p1",
                name="Gaming",
                actions=[ProfileAction("t1", "start", 0), ProfileAction("t2", "start", 2000)],
            )
            save_profiles([prof], d / "profiles.json")
            loaded_profs = load_profiles(d / "profiles.json")
            self.assertEqual(len(loaded_profs), 1)
            self.assertEqual(loaded_profs[0].to_dict(), prof.to_dict())

            settings = AppSettings(
                active_theme_id="neon_cyberpunk",
                custom_theme={"border_radius": 20},
                minimize_to_tray_on_close=True,
                poll_interval_ms=2000,
            )
            save_settings(settings, d / "settings.json")
            loaded_settings = load_settings(d / "settings.json")
            self.assertEqual(loaded_settings.to_dict(), settings.to_dict())

    def test_corrupted_json_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "tools.json"
            bad.write_text("{not valid json", encoding="utf-8")
            self.assertEqual(load_tools(bad), [])


class TestScanner(unittest.TestCase):
    def test_exclusion_filter(self) -> None:
        self.assertTrue(is_excluded_name("unins000.exe"))
        self.assertTrue(is_excluded_name("DiscordSetup.exe"))
        self.assertTrue(is_excluded_name("app_uninstall.bat"))
        self.assertFalse(is_excluded_name("general.bat"))
        self.assertFalse(is_excluded_name("winws.exe"))

    def test_scan_folder_and_bat_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "zapret-discord-youtube"
            bin_dir = root / "bin"
            bin_dir.mkdir(parents=True)

            bat = root / "general.bat"
            bat.write_text(
                '@echo off\nrem comment ignored.exe\nstart "zapret" "%~dp0bin\\winws.exe" --wf-tcp=80,443\ntimeout /t 2\n',
                encoding="utf-8",
            )
            (root / "general_alt.bat").write_text('@echo off\n"%~dp0bin\\winws.exe"\n', encoding="utf-8")
            (root / "service_remove.bat").write_text("@echo off\nsc stop winws\n", encoding="utf-8")
            (root / "unins000.exe").write_bytes(b"fake")
            (bin_dir / "winws.exe").write_bytes(b"fake")

            detected = detect_process_names_from_bat(bat)
            self.assertEqual(detected, ["winws.exe"])

            scan = scan_folder(str(root))
            self.assertEqual(scan.suggested_category, "dpi")
            self.assertEqual(scan.suggested_entry, str(bat.resolve()))
            self.assertEqual(scan.suggested_process_names, ["winws.exe"])
            self.assertTrue(scan.suggested_stop_script.endswith("service_remove.bat"))
            names = {Path(p).name for p in scan.all_candidates}
            self.assertNotIn("unins000.exe", names)
            self.assertIn("general.bat", names)
            self.assertIn("general_alt.bat", names)
            self.assertIn("winws.exe", names)


class TestThemeEngine(unittest.TestCase):
    def test_builtin_presets_and_qss(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            eng = ThemeEngine(themes_dir=Path(tmp))
            themes = eng.list_themes()
            self.assertGreaterEqual(len(themes), 5)
            ids = {t.id for t in themes}
            for expected in ("soft_dark", "light_minimal", "neon_cyberpunk", "pastel_cozy", "high_contrast"):
                self.assertIn(expected, ids)
                qss = generate_qss(eng.get_theme(expected))
                self.assertIn("QFrame#ToolCard", qss)
                self.assertIn("QFrame#CardPopover", qss)

            custom = eng.apply_overrides(eng.get_theme("soft_dark"), {"accent": "#FF5500", "border_radius": 20})
            self.assertEqual(custom.accent, "#FF5500")
            self.assertEqual(custom.border_radius, 20)

            exp = Path(tmp) / "exported.json"
            eng.export_theme(custom, exp)
            imported = eng.import_theme(exp)
            self.assertEqual(imported.accent, "#FF5500")
            self.assertFalse(imported.is_builtin)

    def test_delete_custom_theme(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            themes_dir = Path(tmp)
            eng = ThemeEngine(themes_dir=themes_dir)

            # Built-in themes cannot be deleted
            self.assertFalse(eng.delete_custom_theme("soft_dark"))
            self.assertIn("soft_dark", {t.id for t in eng.list_themes()})

            custom = eng.apply_overrides(eng.get_theme("soft_dark"), {"accent": "#11AA22"})
            custom.id = "custom_del_test"
            custom.name = "Удаляемая"
            path = eng.save_custom_theme(custom)
            self.assertTrue(path.exists())
            self.assertIn(custom.id, {t.id for t in eng.list_themes()})

            os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
            from PyQt6.QtWidgets import QApplication
            from src.ui.settings_view import ThemePresetCard

            _ = QApplication.instance() or QApplication([])
            builtin_card = ThemePresetCard(eng.get_theme("soft_dark"), selected=False)
            custom_card = ThemePresetCard(custom, selected=True)
            self.assertFalse(hasattr(builtin_card, "delete_btn"))
            self.assertTrue(hasattr(custom_card, "delete_btn"))
            builtin_card.deleteLater()
            custom_card.deleteLater()

            self.assertTrue(eng.delete_custom_theme(custom.id))
            self.assertNotIn(custom.id, {t.id for t in eng.list_themes()})
            self.assertFalse(path.exists())


class TestProcessManager(unittest.TestCase):
    def test_bat_tree_start_and_kill(self) -> None:
        if os.name != "nt":
            self.skipTest("Windows-only test")
        with tempfile.TemporaryDirectory() as tmp:
            bat = Path(tmp) / "worker.bat"
            # Spawns a child ping process that lasts ~30 seconds
            bat.write_text("@echo off\necho HELLO_FROM_BAT\nping -n 30 127.0.0.1 >nul\n", encoding="utf-8")

            tool = ToolItem(
                id="bat_test",
                name="TestBat",
                category="other",
                entry_path=str(bat),
                working_dir=str(tmp),
                process_names=[],
                stop_mode="taskkill_tree",
                show_console=False,
            )

            pm = ProcessManager(poll_interval_ms=1000)
            pm.set_tools([tool])
            pm._start_tool_sync(tool, force_console=False)

            time.sleep(0.6)
            self.assertEqual(pm.get_status(tool.id), ToolStatus.RUNNING)
            tracked = list(pm._tracked_pids.get(tool.id, set()))
            self.assertTrue(tracked, "Expected tracked PID")

            # Collect child processes before killing
            children_pids: list[int] = []
            for pid in tracked:
                if psutil.pid_exists(pid):
                    for ch in psutil.Process(pid).children(recursive=True):
                        children_pids.append(ch.pid)

            pm._stop_tool_sync(tool)
            time.sleep(0.3)
            self.assertEqual(pm.get_status(tool.id), ToolStatus.STOPPED)
            for pid in tracked + children_pids:
                self.assertFalse(psutil.pid_exists(pid), f"Process {pid} should be dead after taskkill_tree")

            logs = "\n".join(pm.get_tool_logs(tool.id))
            self.assertIn("HELLO_FROM_BAT", logs)


class TestFlowLayout(unittest.TestCase):
    def test_cards_do_not_overlap(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication, QWidget
        from src.ui.flow_layout import FlowLayout
        from src.ui.tool_card import AddToolCard, ToolCard

        app = QApplication.instance() or QApplication([])
        host = QWidget()
        host.resize(800, 600)
        flow = FlowLayout(host, margin=14, h_spacing=22, v_spacing=22)

        theme = BUILTIN_THEMES[0]
        c1 = ToolCard(ToolItem(id="a", name="Tool A"), theme, host)
        c2 = ToolCard(ToolItem(id="b", name="Tool B"), theme, host)
        add = AddToolCard(theme, host)
        for w in (c1, c2, add):
            w.show()
            flow.addWidget(w)

        flow.invalidate()
        flow.activate()
        app.processEvents()

        r1, r2, r3 = c1.geometry(), c2.geometry(), add.geometry()
        self.assertFalse(r1.intersects(r2), f"c1 {r1} overlaps c2 {r2}")
        self.assertFalse(r1.intersects(r3), f"c1 {r1} overlaps add {r3}")
        self.assertFalse(r2.intersects(r3), f"c2 {r2} overlaps add {r3}")
        host.deleteLater()


class TestShortcuts(unittest.TestCase):
    def test_parse_url_shortcut_and_scan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            icon_file = root / "rust.ico"
            icon_file.write_bytes(b"icon")

            url_file = root / "Rust.url"
            url_file.write_text(
                f"[InternetShortcut]\nURL=steam://rungameid/252490\nIconFile={icon_file}\nIconIndex=0\n",
                encoding="utf-8",
            )
            lnk_file = root / "INCY.lnk"
            lnk_file.write_bytes(b"L\x00\x00\x00")

            parsed = parse_url_shortcut(url_file)
            self.assertEqual(parsed.get("url"), "steam://rungameid/252490")
            self.assertEqual(parsed.get("iconfile"), str(icon_file))

            scan = scan_folder(str(root))
            found_names = {Path(p).name for p in scan.all_candidates}
            self.assertIn("Rust.url", found_names)
            self.assertIn("INCY.lnk", found_names)

            rust_dir = root / "rust_only"
            rust_dir.mkdir()
            (rust_dir / "Rust.url").write_text(
                f"[InternetShortcut]\nURL=steam://rungameid/252490\nIconFile={icon_file}\nIconIndex=0\n",
                encoding="utf-8",
            )
            rust_scan = scan_folder(str(rust_dir))
            self.assertEqual(rust_scan.suggested_category, "games")

    def test_make_tool_from_url_steam_shortcut(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication
        from src.ui.dialogs import make_tool_from_single_file

        _ = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            icon_file = root / "game.ico"
            icon_file.write_bytes(b"icon")
            url_file = root / "MyGame.url"
            url_file.write_text(
                f"[InternetShortcut]\nURL=steam://rungameid/730\nIconFile={icon_file}\n",
                encoding="utf-8",
            )
            tool = make_tool_from_single_file(str(url_file))
            self.assertEqual(tool.name, "MyGame")
            self.assertEqual(tool.category, "games")
            self.assertEqual(tool.entry_path, str(url_file))
            self.assertEqual(tool.icon_path, str(icon_file))
            self.assertFalse(tool.run_as_admin)

    def test_discover_installed_shortcuts_dedup_and_exclude(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            user_desktop = root / "user_desktop"
            pub_desktop = root / "pub_desktop"
            start_menu = root / "start_menu"
            sub = start_menu / "INCY"
            user_desktop.mkdir()
            pub_desktop.mkdir()
            sub.mkdir(parents=True)

            (user_desktop / "Rust.url").write_text("[InternetShortcut]\nURL=steam://rungameid/252490\n", encoding="utf-8")
            (pub_desktop / "INCY.lnk").write_bytes(b"L\x00")
            (pub_desktop / "Uninstall INCY.lnk").write_bytes(b"L\x00")
            (sub / "INCY.lnk").write_bytes(b"L\x00")
            (sub / "ReadMe.lnk").write_bytes(b"L\x00")
            (sub / "MyApp.lnk").write_bytes(b"L\x00")

            apps = discover_installed_shortcuts(
                extra_roots=[
                    (user_desktop, "Рабочий стол", False),
                    (pub_desktop, "Рабочий стол", False),
                    (start_menu, "Меню Пуск", True),
                ]
            )
            by_name = {a.name: a for a in apps}
            self.assertEqual(set(by_name.keys()), {"Rust", "INCY", "MyApp"})
            # Desktop wins over Start Menu on dedup
            self.assertEqual(by_name["INCY"].source, "Рабочий стол")
            self.assertEqual(Path(by_name["INCY"].shortcut_path), pub_desktop / "INCY.lnk")
            self.assertEqual(by_name["MyApp"].source, "Меню Пуск")

    def test_parse_lnk_shortcut_with_args_and_icon(self) -> None:
        import struct

        def _enc(s: str) -> bytes:
            raw = s.encode("utf-16le")
            return struct.pack("<H", len(s)) + raw

        # Header: 76 bytes, magic 0x4C, flags: WorkingDir(0x10)|Args(0x20)|IconLoc(0x40)|Unicode(0x80)
        header = bytearray(76)
        struct.pack_into("<I", header, 0, 0x4C)
        struct.pack_into("<I", header, 20, 0x10 | 0x20 | 0x40 | 0x80)
        payload = (
            bytes(header)
            + _enc(r"C:\Apps\Wrapper")
            + _enc(r'--launch "C:\Apps\Antigravity\Antigravity.exe"')
            + _enc(r"C:\Apps\Antigravity\Antigravity.exe")
        )
        with tempfile.TemporaryDirectory() as tmp:
            lnk = Path(tmp) / "Antigravity.lnk"
            lnk.write_bytes(payload)
            parsed = parse_lnk_shortcut(lnk)
            self.assertEqual(parsed.get("working_dir"), r"C:\Apps\Wrapper")
            self.assertIn("Antigravity.exe", parsed.get("arguments", ""))
            self.assertEqual(parsed.get("icon_location"), r"C:\Apps\Antigravity\Antigravity.exe")


class TestCategories(unittest.TestCase):
    def test_settings_categories_roundtrip_and_legacy_fallback(self) -> None:
        import json

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.json"
            custom_cats = [
                CategoryItem("dpi", "DPI / Сеть", "Сетевые утилиты"),
                CategoryItem("cat_work", "Работа", "Рабочие программы"),
            ]
            settings = AppSettings(categories=custom_cats)
            save_settings(settings, path)
            loaded = load_settings(path)
            self.assertEqual([c.to_dict() for c in loaded.categories], [c.to_dict() for c in custom_cats])

            # Legacy settings without categories field
            legacy = {"active_theme_id": "soft_dark", "poll_interval_ms": 1500}
            path.write_text(json.dumps(legacy), encoding="utf-8")
            loaded_legacy = load_settings(path)
            self.assertEqual(
                [c.id for c in loaded_legacy.categories],
                [c.id for c in default_categories()],
            )

            # Filter out reserved "all" id and duplicates
            edge = AppSettings.from_dict(
                {
                    "categories": [
                        {"id": "all", "name": "Bad"},
                        {"id": "cat_1", "name": "First"},
                        {"id": "cat_1", "name": "Dup"},
                    ]
                }
            )
            self.assertEqual([(c.id, c.name) for c in edge.categories], [("cat_1", "First")])

    def test_sidebar_dynamic_categories(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication
        from src.ui.sidebar import Sidebar

        _ = QApplication.instance() or QApplication([])
        cats = [
            CategoryItem("dpi", "DPI / Сеть", ""),
            CategoryItem("cat_work", "Работа", "Офис"),
        ]
        sb = Sidebar(cats)
        self.assertIn("all", sb._buttons)
        self.assertIn("cat_work", sb._buttons)
        self.assertIn("profiles", sb._buttons)
        self.assertEqual(sb._category_buttons["cat_work"].text(), "Работа")

        sb.set_active("cat_work", emit=False)
        self.assertEqual(sb.current_key(), "cat_work")

        # Update category label while keeping ID -> active preserved
        renamed = [
            CategoryItem("dpi", "DPI / Сеть", ""),
            CategoryItem("cat_work", "Работа и код", "Dev"),
        ]
        sb.set_categories(renamed)
        self.assertEqual(sb.current_key(), "cat_work")
        self.assertEqual(sb._category_buttons["cat_work"].text(), "Работа и код")

        # Remove active category -> falls back to "all"
        sb.set_categories([CategoryItem("dpi", "DPI / Сеть", "")])
        self.assertEqual(sb.current_key(), "all")
        self.assertNotIn("cat_work", sb._buttons)
        self.assertIn("profiles", sb._buttons)
        sb.deleteLater()


class TestPaths(unittest.TestCase):
    def setUp(self) -> None:
        import src.paths as paths_mod

        self._paths_mod = paths_mod
        self._orig_cache = paths_mod._CACHED_DATA_DIR
        paths_mod._CACHED_DATA_DIR = None

    def tearDown(self) -> None:
        self._paths_mod._CACHED_DATA_DIR = self._orig_cache

    def test_defaults_to_portable_data_dir_and_honors_override(self) -> None:
        with tempfile.TemporaryDirectory() as app_tmp, tempfile.TemporaryDirectory() as override_tmp:
            app_dir = Path(app_tmp)
            with (
                patch.object(self._paths_mod, "get_app_dir", return_value=app_dir),
                patch.dict(os.environ, {"UTL_DATA_DIR": ""}, clear=False),
            ):
                data_dir = self._paths_mod.get_data_dir()
                expected = app_dir / "data"
                self.assertEqual(data_dir, expected)
                self.assertTrue((expected / "themes").is_dir())
                self.assertTrue((expected / "logs").is_dir())
                self.assertTrue((expected / "backups").is_dir())

            # UTL_DATA_DIR override takes precedence for isolated sandboxes
            with patch.dict(os.environ, {"UTL_DATA_DIR": override_tmp}, clear=False):
                self._paths_mod._CACHED_DATA_DIR = None
                data_dir2 = self._paths_mod.get_data_dir()
                self.assertEqual(data_dir2, Path(override_tmp))

    def test_uses_existing_portable_data_dir(self) -> None:
        with tempfile.TemporaryDirectory() as app_tmp, tempfile.TemporaryDirectory() as appdata_tmp:
            app_dir = Path(app_tmp)
            portable_dir = app_dir / "data"
            portable_dir.mkdir()
            with (
                patch.object(self._paths_mod, "get_app_dir", return_value=app_dir),
                patch.dict(os.environ, {"APPDATA": appdata_tmp, "UTL_DATA_DIR": ""}, clear=False),
            ):
                data_dir = self._paths_mod.get_data_dir()
                self.assertEqual(data_dir, portable_dir)
                self.assertTrue((portable_dir / "themes").is_dir())
                self.assertFalse((Path(appdata_tmp) / self._paths_mod.APP_NAME).exists())


class TestToolProcesses(unittest.TestCase):
    def test_get_tool_processes_and_ui_dialog(self) -> None:
        import sys

        exe_name = Path(sys.executable).name
        tool = ToolItem(
            id="proc_test",
            name="PythonSelf",
            category="other",
            process_names=[exe_name],
        )
        pm = ProcessManager(poll_interval_ms=1000)
        pm.set_tools([tool])

        procs = pm.get_tool_processes(tool)
        self.assertTrue(procs, "Expected at least current python process to match")
        cur_pid = os.getpid()
        matched = [p for p in procs if p["pid"] == cur_pid]
        self.assertEqual(len(matched), 1)
        for key in ("pid", "name", "memory_mb", "source", "exe"):
            self.assertIn(key, matched[0])

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication, QWidget
        from src.ui.card_popover import CardDropdownPopover
        from src.ui.dialogs import ToolProcessesDialog

        _ = QApplication.instance() or QApplication([])
        host = QWidget()
        popover = CardDropdownPopover(host)
        emitted: list[str] = []
        popover.open_processes_clicked.connect(emitted.append)
        popover.show_for_card(tool, ToolStatus.RUNNING, host, process_count=len(procs))
        self.assertEqual(popover.btn_processes.text(), f"Процессы ({len(procs)})")
        popover.btn_processes.click()
        self.assertEqual(emitted, [tool.id])

        dlg = ToolProcessesDialog(tool, pm, host)
        self.assertGreaterEqual(dlg.table.rowCount(), 1)
        self.assertGreaterEqual(dlg.table.columnWidth(0), 160)
        self.assertGreaterEqual(dlg.table.columnWidth(1), 80)
        self.assertGreaterEqual(dlg.table.columnWidth(2), 100)
        self.assertGreaterEqual(dlg.table.columnWidth(3), 145)
        dlg.done(0)
        dlg.deleteLater()
        popover.deleteLater()
        host.deleteLater()


class TestNetworkDiagnostics(unittest.TestCase):
    def test_net_doctor_backend_and_view(self) -> None:
        from src.net_doctor import advisor, history_store, system_actions

        sample = {
            "wifi": {
                "is_ethernet": False,
                "connected": True,
                "ssid": "TestNet",
                "bssid": "aa:bb:cc:dd:ee:ff",
                "band": "5 GHz",
                "channel": 56,
                "rssi_dbm": -55,
                "rssi_exact": True,
                "signal_percent": 85,
                "standard_name": "Wi-Fi 5 (802.11ac)",
                "adapter_desc": "Intel(R) Wi-Fi 7 BE200",
                "rx_rate_mbps": 866,
                "tx_rate_mbps": 866,
            },
            "network": {"gateway_ip": "192.168.1.1", "client_ip": "192.168.1.10"},
            "network_profile": {"category": "Private", "is_private": True, "is_public": False},
            "wlan_autoconfig": {"enabled": True, "is_applicable": True},
            "tcp_driver": {"autotuning_level": "normal", "autotuning_normal": True, "adapter_max_standard": "Wi-Fi 7 (802.11be)"},
            "neighbors": [
                {"ssid": "TestNet", "bssid": "aa:bb:cc:dd:ee:ff", "band": "5 GHz", "channel": 56, "rssi_dbm": -55, "signal_percent": 85, "rssi_source": "hardware", "vendor": "Intel"}
            ],
            "router_ports": [{"port": 80, "service": "HTTP", "is_open": True, "tag": "OK"}],
            "local_conns": {
                "total_active_connections": 200,
                "external_nat_connections": 40,
                "established_connections": 30,
                "top_user_nat_processes": [],
                "top_nat_processes": [("svchost.exe", 20)],
            },
            "lan_devices": [{"ip": "192.168.1.1", "mac": "aa:bb:cc:dd:ee:01", "vendor": "Router", "role": "Gateway"}],
            "gateway_health": {"target": "192.168.1.1", "avg_ms": 1.2, "min_ms": 0.8, "p95_ms": 2.0, "max_ms": 3.0, "jitter_ms": 0.4, "packet_loss_percent": 0.0, "packets_received": 25, "packets_sent": 25},
            "external_health": {"target": "1.1.1.1", "reachable": True, "avg_ms": 10.0, "min_ms": 8.0, "p95_ms": 12.0, "max_ms": 15.0, "loss_percent": 0.0, "packets_received": 25, "packets_sent": 25},
            "dns_benchmark": [{"name": "Cloudflare", "ip": "1.1.1.1", "latency_ms": 8.5, "fastest": True}],
            "bufferbloat": {"tested": True, "download_mbps": 250.0, "upload_mbps": 120.0, "grade": "A", "delta_ms": 8.0, "idle_latency_ms": 10.0, "download_latency_ms": 18.0, "upload_latency_ms": 15.0},
            "mtu": {"optimal_mtu": 1500, "note": "MTU 1500"},
            "channel_spectrum": {"best_channel_5": 36, "best_channel_24": 1},
        }
        analysis = advisor.analyze_network_data(sample)
        self.assertIn("score", analysis)

        script, valid = system_actions.build_batch_script(
            ["ENABLE_TCP_AUTOTUNING"],
            {"wifi": {"adapter_name": "Wi-Fi", "interface_index": 12}, "fastest_dns_ip": "1.1.1.1"},
        )
        self.assertEqual(valid, ["ENABLE_TCP_AUTOTUNING"])
        self.assertIn("autotuninglevel=normal", script)

        diff = history_store.compare_audits(
            {"score": 70, "lan_avg_ms": 5.0, "download_mbps": 100.0},
            {"score": 92, "lan_avg_ms": 1.2, "download_mbps": 250.0},
        )
        self.assertEqual(diff["verdict"], "improved")

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication
        from src.ui.net_diag_view import NetworkDiagnosticsView
        from src.ui.sidebar import Sidebar

        _ = QApplication.instance() or QApplication([])
        sb = Sidebar()
        self.assertIn("net_diag", sb._buttons)
        self.assertEqual(sb._buttons["net_diag"].text(), "Сеть")
        sb.deleteLater()

        view = NetworkDiagnosticsView(BUILTIN_THEMES[0])
        self.assertEqual(view.tabs.count(), 9)
        view.render_audit(sample, analysis)
        self.assertEqual(view.rf_table.rowCount(), 1)
        view.set_theme(BUILTIN_THEMES[1])
        view.cleanup()
        view.deleteLater()

    def test_history_speedtest_persistence_and_batch_validation(self) -> None:
        from src.net_doctor import history_store, system_actions

        with tempfile.TemporaryDirectory() as tmp, patch.object(
            history_store, "get_app_data_dir", return_value=tmp
        ):
            # Ignore failed / untested speedtest results
            self.assertIsNone(
                history_store.update_latest_with_speedtest(
                    {"tested": False, "download_mbps": 0.0, "upload_mbps": 0.0, "grade": "—"}
                )
            )
            self.assertEqual(history_store.load_history(), [])

            # Empty history creates standalone Speedtest entry
            s1 = history_store.update_latest_with_speedtest(
                {
                    "tested": True,
                    "download_mbps": 180.5,
                    "upload_mbps": 95.2,
                    "grade": "A",
                    "delta_ms": 9.0,
                    "idle_latency_ms": 12.0,
                    "timestamp": "2026-12-24 00:10:00",
                }
            )
            self.assertIsNotNone(s1)
            items = history_store.load_history()
            self.assertEqual(len(items), 1)
            self.assertTrue(items[0]["speedtest_done"])
            self.assertEqual(items[0]["download_mbps"], 180.5)
            self.assertEqual(items[0]["wan_avg_ms"], 12.0)

            # Second standalone speedtest inserts a new entry instead of overwriting
            history_store.update_latest_with_speedtest(
                {
                    "tested": True,
                    "download_mbps": 210.0,
                    "upload_mbps": 110.0,
                    "grade": "A+",
                    "delta_ms": 3.0,
                    "idle_latency_ms": 10.5,
                    "timestamp": "2026-12-24 00:12:00",
                }
            )
            items = history_store.load_history()
            self.assertEqual(len(items), 2)
            self.assertEqual(items[0]["download_mbps"], 210.0)
            self.assertEqual(items[1]["download_mbps"], 180.5)

            # Updating a specific saved audit updates score and issues_count in place
            saved_audit = history_store.save_audit(
                {
                    "wifi": {"ssid": "HomeWiFi", "is_ethernet": False},
                    "gateway_health": {"avg_ms": 1.5},
                    "external_health": {"avg_ms": 11.0},
                    "bufferbloat": {"tested": False},
                },
                {"score": 72, "total_issues": 3},
            )
            history_store.update_latest_with_speedtest(
                {
                    "tested": True,
                    "download_mbps": 320.0,
                    "upload_mbps": 200.0,
                    "grade": "A",
                    "delta_ms": 7.5,
                },
                audit_id=saved_audit["id"],
                score=88,
                issues_count=1,
            )
            items = history_store.load_history()
            self.assertEqual(len(items), 3)
            self.assertEqual(items[0]["id"], saved_audit["id"])
            self.assertEqual(items[0]["score"], 88)
            self.assertEqual(items[0]["issues_count"], 1)
            self.assertEqual(items[0]["download_mbps"], 320.0)

        # compare_audits ignores download_delta for verdict when speedtest wasn't run in both
        diff = history_store.compare_audits(
            {"score": 80, "lan_avg_ms": 2.0, "speedtest_done": False, "download_mbps": 0.0},
            {"score": 80, "lan_avg_ms": 2.0, "speedtest_done": True, "download_mbps": 200.0},
        )
        self.assertEqual(diff["verdict"], "unchanged")

        # build_batch_script skips adapter-bound actions when adapter/index is missing
        script, valid = system_actions.build_batch_script(
            ["SET_NETWORK_PRIVATE", "APPLY_FASTEST_DNS", "RESET_AUTO_DNS", "FLUSH_DNS"],
            {"wifi": {}, "fastest_dns_ip": "1.1.1.1"},
        )
        self.assertEqual(valid, ["FLUSH_DNS"])
        self.assertIn("flushdns", script)

    def test_net_diag_header_speedtest_and_selection(self) -> None:
        from PyQt6.QtWidgets import QApplication
        from src.net_doctor import advisor, history_store
        from src.ui.net_diag_view import NetworkDiagnosticsView

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        _ = QApplication.instance() or QApplication([])

        with tempfile.TemporaryDirectory() as tmp, patch.object(
            history_store, "get_app_data_dir", return_value=tmp
        ):
            view = NetworkDiagnosticsView(BUILTIN_THEMES[0])
            # Empty channel/band/standard should not render "(ch 0)" or trailing " • "
            sample_min = {
                "wifi": {
                    "is_ethernet": False,
                    "connected": True,
                    "ssid": "MGTS_GPON5_3CF3",
                    "band": "",
                    "channel": 0,
                    "standard_name": "",
                },
                "network": {"gateway_ip": "192.168.1.1", "client_ip": "192.168.1.3", "active_vpns": [{"name": "Radmin VPN"}]},
                "network_profile": {"category": "Public", "is_private": False, "is_public": True},
                "wlan_autoconfig": {"enabled": True, "is_applicable": True},
                "tcp_driver": {"autotuning_level": "normal", "autotuning_normal": True},
                "neighbors": [],
                "router_ports": [],
                "local_conns": {"total_active_connections": 0, "external_nat_connections": 0, "established_connections": 0, "top_nat_processes": []},
                "lan_devices": [],
                "gateway_health": {"target": "192.168.1.1", "avg_ms": 1.0, "min_ms": 1.0, "p95_ms": 1.0, "max_ms": 1.0, "jitter_ms": 0.1, "packet_loss_percent": 0.0, "packets_received": 10, "packets_sent": 10},
                "external_health": {"target": "1.1.1.1", "reachable": True, "avg_ms": 10.0, "min_ms": 9.0, "p95_ms": 12.0, "max_ms": 12.0, "loss_percent": 0.0, "packets_received": 10, "packets_sent": 10},
                "dns_benchmark": [{"name": "Zero", "ip": "1.1.1.1", "latency_ms": 0.0, "fastest": True}],
                "bufferbloat": {"tested": False},
                "mtu": {"optimal_mtu": 1500, "note": "MTU 1500"},
                "channel_spectrum": {},
            }
            analysis_min = advisor.analyze_network_data(sample_min)
            view.render_audit(sample_min, analysis_min)
            sub_txt = view.subtitle_label.text()
            self.assertNotIn("(ch", sub_txt)
            self.assertNotIn("• •", sub_txt)
            self.assertIn("GW\u00A0192.168.1.1", sub_txt)
            self.assertIn("IP\u00A0192.168.1.3", sub_txt)
            self.assertIn("VPN:\u00A0Radmin VPN", sub_txt)
            self.assertEqual(view.title_label.text(), "MGTS_GPON5_3CF3")

            # Unchecking a batchable action survives theme change
            if view._selected_actions:
                some_id = next(iter(view._selected_actions))
                view._toggle_action(some_id, False)
                view.set_theme(BUILTIN_THEMES[1])
                self.assertNotIn(some_id, view._selected_actions)

            # Standalone speedtest saves to history even without prior audit
            view._data = None
            view._on_speedtest_finished(
                {
                    "tested": True,
                    "download_mbps": 150.0,
                    "upload_mbps": 75.0,
                    "grade": "B",
                    "delta_ms": 20.0,
                    "idle_latency_ms": 11.0,
                    "download_latency_ms": 31.0,
                    "upload_latency_ms": 25.0,
                    "server": "speed.cloudflare.com",
                },
                "",
            )
            hist = history_store.load_history()
            self.assertEqual(len(hist), 1)
            self.assertEqual(hist[0]["download_mbps"], 150.0)
            self.assertIn("B", view.kpi_bloat_val.text())

            view.cleanup()
            view.deleteLater()


class TestDiskSweep(unittest.TestCase):
    def test_safety_guard_and_rules(self) -> None:
        from src.disk_sweep.models import CleanupRule, RiskLevel, SafetyVerdict, WhitelistConfig
        from src.disk_sweep.rules import RulesEngine, create_default_rules
        from src.disk_sweep.safety import SafetyGuard

        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "ds_data"
            guard = SafetyGuard(data_dir, WhitelistConfig(exact_paths=[str(Path(tmp) / "keep.tmp")]))

            # Hard blocklist
            self.assertEqual(guard.evaluate(r"C:\\").verdict, SafetyVerdict.BLOCKED_HARD_BLOCKLIST)
            self.assertEqual(guard.evaluate(r"C:\Windows\System32\cmd.exe").verdict, SafetyVerdict.BLOCKED_HARD_BLOCKLIST)
            self.assertEqual(guard.evaluate(r"C:\Temp\driver.sys").verdict, SafetyVerdict.BLOCKED_HARD_BLOCKLIST)
            self.assertEqual(guard.evaluate(str(data_dir / "config" / "rules.json")).verdict, SafetyVerdict.BLOCKED_HARD_BLOCKLIST)
            self.assertEqual(guard.evaluate(r"C:\Windows\Temp\..\System32\ntdll.dll").verdict, SafetyVerdict.BLOCKED_HARD_BLOCKLIST)
            # Whitelist
            self.assertEqual(guard.evaluate(str(Path(tmp) / "keep.tmp")).verdict, SafetyVerdict.BLOCKED_WHITELIST)
            # Elevated Windows subpaths
            self.assertEqual(
                guard.evaluate(r"C:\Windows\Temp\old.tmp", allow_elevated_system_subpaths=False).verdict,
                SafetyVerdict.BLOCKED_HARD_BLOCKLIST,
            )
            self.assertEqual(
                guard.evaluate(r"C:\Windows\Temp\old.tmp", allow_elevated_system_subpaths=True).verdict,
                SafetyVerdict.REQUIRES_ELEVATION,
            )

            # Fixed default rules: steam-cache and vs-cache should NOT contain Program Files (x86) or _Instances
            defaults = {r.id: r for r in create_default_rules()}
            self.assertIn("steam-cache", defaults)
            self.assertFalse(any("ProgramFiles" in p for p in defaults["steam-cache"].target_paths))
            self.assertIn("vs-cache", defaults)
            self.assertFalse(any("_Instances" in p for p in defaults["vs-cache"].target_paths))

            # Matching by age, size, include, exclude
            target = Path(tmp) / "cache"
            target.mkdir()
            rule = CleanupRule(
                id="r1",
                name="Test",
                category="Temp",
                risk_level=RiskLevel.SAFE,
                target_paths=[str(target)],
                include_patterns=["*.tmp"],
                exclude_patterns=["keep*.tmp"],
                min_age_days=1,
                min_size_bytes=100,
            )
            eng = RulesEngine([rule])
            now = time.time()
            self.assertIsNotNone(eng.match_file(str(target / "a.tmp"), 200, now - 2 * 86400, now_ts=now))
            self.assertIsNone(eng.match_file(str(target / "keep1.tmp"), 200, now - 2 * 86400, now_ts=now))
            self.assertIsNone(eng.match_file(str(target / "a.tmp"), 50, now - 2 * 86400, now_ts=now))
            self.assertIsNone(eng.match_file(str(target / "a.tmp"), 200, now, now_ts=now))

    def test_locks_scanner_quarantine_and_cleaner_pipeline(self) -> None:
        from src.disk_sweep.cleaner import CleanerService
        from src.disk_sweep.locks import LocksInspector
        from src.disk_sweep.models import CleanupActionMode, CleanupRule, RiskLevel, ScanProfile, ScanProfileKind
        from src.disk_sweep.quarantine import QuarantineManager
        from src.disk_sweep.rules import RulesEngine
        from src.disk_sweep.safety import SafetyGuard
        from src.disk_sweep.scanner import DiskScanner

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "ds_data"
            scan_dir = root / "workspace"
            scan_dir.mkdir()
            (scan_dir / "dup1.bin").write_bytes(b"A" * 4096)
            (scan_dir / "dup2.bin").write_bytes(b"A" * 4096)
            (scan_dir / "unique.tmp").write_bytes(b"B" * 2048)

            # Lock probe on an open exclusive file
            locked_file = scan_dir / "locked.tmp"
            locked_file.write_bytes(b"C" * 1024)
            locks = LocksInspector()
            if os.name == "nt":
                import ctypes
                k32 = ctypes.WinDLL("kernel32", use_last_error=True)
                k32.CreateFileW.restype = ctypes.c_void_p
                h = k32.CreateFileW(str(locked_file), 0xC0000000, 0, None, 3, 0, None)
                try:
                    self.assertTrue(locks.inspect_file(str(locked_file)).is_locked)
                finally:
                    if h and h != ctypes.c_void_p(-1).value:
                        k32.CloseHandle(ctypes.c_void_p(h))
            self.assertFalse(locks.inspect_file(str(scan_dir / "unique.tmp")).is_locked)

            guard = SafetyGuard(data_dir)
            rule = CleanupRule(
                id="tmp_rule",
                name="Tmp",
                category="Temp",
                risk_level=RiskLevel.SAFE,
                target_paths=[str(scan_dir)],
                include_patterns=["*.tmp"],
                min_size_bytes=512,
            )
            scanner = DiskScanner(guard, RulesEngine([rule]))
            prof = ScanProfile(
                id="test",
                name="Test",
                description="",
                kind=ScanProfileKind.DEEP_AUDIT,
                use_rules=True,
                build_directory_tree=True,
                find_duplicates=True,
                min_duplicate_bytes=1024,
            )
            scan_res = scanner.scan(prof, target_roots=[str(scan_dir)])
            self.assertEqual(len(scan_res.duplicate_groups), 1)
            self.assertEqual(len(scan_res.duplicate_groups[0].files), 2)
            self.assertGreaterEqual(len(scan_res.findings), 1)
            self.assertGreaterEqual(len(scan_res.top_files), 3)

            qm = QuarantineManager(data_dir / "quarantine", guard)
            cleaner = CleanerService(guard, locks, qm)
            target_item = next(f for f in scan_res.findings if f.file_name == "unique.tmp")
            plan = cleaner.build_dry_run_plan([target_item])
            self.assertEqual(len(plan.actionable_items), 1)

            exec_res = cleaner.execute_plan(plan, CleanupActionMode.QUARANTINE)
            self.assertEqual(exec_res.succeeded_count, 1)
            self.assertFalse((scan_dir / "unique.tmp").exists())

            sessions = qm.list_sessions()
            self.assertEqual(len(sessions), 1)
            entry = sessions[0].entries[0]

            # Conflict detection when file exists at original path
            (scan_dir / "unique.tmp").write_bytes(b"NEW")
            conflict = qm.restore_entry(sessions[0], entry.id, overwrite_existing=False)
            self.assertFalse(conflict.success)
            self.assertTrue(conflict.conflict_detected)

            # Rollback with overwrite
            restored = qm.restore_entry(sessions[0], entry.id, overwrite_existing=True)
            self.assertTrue(restored.success)
            self.assertEqual((scan_dir / "unique.tmp").read_bytes(), b"B" * 2048)

            # Retention purge
            ok, err = qm.purge_session(sessions[0])
            self.assertTrue(ok, err)
            self.assertEqual(qm.list_sessions(), [])

    def test_disk_sweep_view_and_sidebar(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication
        from src.disk_sweep.storage import DiskSweepStorage
        from src.ui.disk_sweep_view import DiskSweepView
        from src.ui.sidebar import Sidebar

        _ = QApplication.instance() or QApplication([])
        sb = Sidebar()
        self.assertIn("disks", sb._buttons)
        self.assertEqual(sb._buttons["disks"].text(), "Диски")
        self.assertIn("system_hub", sb._buttons)
        self.assertNotIn("logs", sb._buttons)
        self.assertNotIn("scheduler", sb._buttons)
        self.assertFalse(hasattr(sb, "extra_toggle_btn"))
        sb.deleteLater()

        with tempfile.TemporaryDirectory() as tmp:
            st = DiskSweepStorage(Path(tmp) / "ds")
            view = DiskSweepView(BUILTIN_THEMES[0], storage=st)
            self.assertEqual(view.tabs.count(), 6)
            view.set_theme(BUILTIN_THEMES[1])
            view.cleanup()
            view.deleteLater()


class TestDiskSweepMultiDrive(unittest.TestCase):
    def test_drive_helpers_defaults_and_recycle_bin(self) -> None:
        from unittest.mock import patch
        from src.disk_sweep import drives
        from src.disk_sweep.models import DriveInfo, DriveKind

        self.assertEqual(drives.normalize_drive("c"), "C:")
        self.assertEqual(drives.normalize_drive(r"d:\Games"), "D:")
        self.assertEqual(drives.normalize_drive(r"\\server\share"), "")
        self.assertTrue(drives.is_path_on_allowed_drives(r"C:\Temp\a.tmp", None))
        self.assertFalse(drives.is_path_on_allowed_drives(r"C:\Temp\a.tmp", []))
        self.assertTrue(drives.is_path_on_allowed_drives(r"D:\Cache\b.tmp", ["d:", "E:\\"]))
        self.assertFalse(drives.is_path_on_allowed_drives(r"C:\Temp\a.tmp", ["D:"]))

        self.assertTrue(DriveInfo("C:", "C:\\", kind=DriveKind.FIXED, is_system=True).default_selected)
        self.assertFalse(DriveInfo("Z:", "Z:\\", kind=DriveKind.REMOTE).default_selected)
        self.assertFalse(DriveInfo("E:", "E:\\", kind=DriveKind.CDROM).default_selected)

        # Known folders returns a valid Downloads path
        kf = drives.get_known_user_folders()
        self.assertIn("Downloads", kf)
        self.assertTrue(bool(kf["Downloads"]))

        # Verify empty_recycle_bin_for_drives skips empty drives and empties only specified non-empty ones
        emptied: list[str] = []

        def fake_query(root: str) -> tuple[int, int]:
            if root.upper().startswith("C:"):
                return 0, 0
            if root.upper().startswith("D:"):
                return 2048, 3
            return 4096, 5

        def fake_empty(_hwnd, root: str, _flags: int) -> int:
            emptied.append(root.upper())
            return 0

        with (
            patch("src.disk_sweep.drives.os.name", "nt"),
            patch("src.disk_sweep.drives.query_recycle_bin", side_effect=fake_query),
            patch("src.disk_sweep.drives.ctypes.windll") as mock_windll,
        ):
            mock_windll.shell32.SHEmptyRecycleBinW.side_effect = fake_empty
            freed, count, errors = drives.empty_recycle_bin_for_drives(["C:", "D:", "d:\\"])
            self.assertEqual(emptied, ["D:\\"])
            self.assertEqual(freed, 2048)
            self.assertEqual(count, 1)
            self.assertEqual(errors, [])

    def test_safety_guard_multidrive_and_skip_scan_dir(self) -> None:
        from src.disk_sweep.models import SafetyVerdict
        from src.disk_sweep.safety import SafetyGuard

        with tempfile.TemporaryDirectory() as tmp:
            guard = SafetyGuard(Path(tmp) / "data")
            for blocked in (
                r"D:\$Recycle.Bin\S-1-5-21\file.tmp",
                r"D:\System Volume Information\meta",
                r"E:\Recovery\WindowsRE\boot.sdi",
                r"D:\WindowsApps\pkg\app.dll",
                r"D:\found.000\FILE0000.CHK",
                r"D:\.disksweep_quarantine\session_1\blobs\x.qblob",
            ):
                self.assertEqual(guard.evaluate(blocked).verdict, SafetyVerdict.BLOCKED_HARD_BLOCKLIST, blocked)
                self.assertTrue(guard.should_skip_scan_dir(blocked), blocked)

            self.assertTrue(guard.should_skip_scan_dir(r"C:\Windows\System32", include_elevated=False))
            self.assertTrue(guard.should_skip_scan_dir(r"C:\Windows\System32", include_elevated=True))
            self.assertFalse(guard.should_skip_scan_dir(r"C:\Windows", include_elevated=True))
            self.assertFalse(guard.should_skip_scan_dir(r"C:\Windows\Temp", include_elevated=True))
            self.assertFalse(guard.should_skip_scan_dir(r"D:\Projects\my_app"))

    def test_allowed_drives_isolation_rules_scanner_cleaner(self) -> None:
        from src.disk_sweep.cleaner import CleanerService
        from src.disk_sweep.locks import LocksInspector
        from src.disk_sweep.models import CleanupActionMode, CleanupRule, RiskLevel, ScanItem, ScanProfile, ScanProfileKind
        from src.disk_sweep.quarantine import QuarantineManager
        from src.disk_sweep.rules import RulesEngine, create_default_rules
        from src.disk_sweep.safety import SafetyGuard
        from src.disk_sweep.scanner import DiskScanner

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cur_drv = os.path.splitdrive(str(root))[0].upper()
            other_drv = "Z:" if cur_drv != "Z:" else "Y:"

            # RulesEngine respects allowed_drives
            defaults = create_default_rules()
            eng = RulesEngine(defaults)
            roots_other = eng.get_active_rule_roots(include_elevated=False, allowed_drives=[other_drv])
            self.assertTrue(all(os.path.splitdrive(r)[0].upper() == other_drv for _, r in roots_other))
            roots_cur = eng.get_active_rule_roots(include_elevated=False, allowed_drives=[cur_drv])
            self.assertTrue(any("steamlibrary" in r.lower() for _, r in roots_cur))

            # Scanner skips roots on disallowed drives
            sample = root / "sample"
            sample.mkdir()
            f1 = sample / "a.tmp"
            f1.write_bytes(b"X" * 2048)

            guard = SafetyGuard(root / "ds_data")
            rule = CleanupRule(
                id="r_tmp",
                name="Tmp",
                category="Temp",
                risk_level=RiskLevel.SAFE,
                target_paths=[str(sample)],
                include_patterns=["*.tmp"],
                min_size_bytes=100,
            )
            scanner = DiskScanner(guard, RulesEngine([rule]))
            prof = ScanProfile("p", "P", "", kind=ScanProfileKind.QUICK_CLEAN, use_rules=True, build_directory_tree=False, find_duplicates=False)
            res_blocked = scanner.scan(prof, target_roots=[str(sample)], allowed_drives=[other_drv])
            self.assertEqual(res_blocked.findings, [])
            res_ok = scanner.scan(prof, target_roots=[str(sample)], allowed_drives=[cur_drv])
            self.assertEqual(len(res_ok.findings), 1)

            # Cleaner skips items outside allowed_drives in BOTH dry-run and execute
            qm = QuarantineManager(root / "q_central", guard)
            cleaner = CleanerService(guard, LocksInspector(), qm)
            item = ScanItem(path=str(f1), size_bytes=2048, risk_level=RiskLevel.SAFE)
            plan_blocked = cleaner.build_dry_run_plan([item], allowed_drives=[other_drv])
            self.assertEqual(len(plan_blocked.actionable_items), 0)
            self.assertEqual(len(plan_blocked.skipped_items), 1)

            plan_ok = cleaner.build_dry_run_plan([item], allowed_drives=[cur_drv])
            self.assertEqual(len(plan_ok.actionable_items), 1)
            exec_blocked = cleaner.execute_plan(plan_ok, CleanupActionMode.QUARANTINE, allowed_drives=[other_drv])
            self.assertEqual(exec_blocked.succeeded_count, 0)
            self.assertEqual(exec_blocked.skipped_count, 1)
            self.assertTrue(f1.exists())

    def test_per_drive_quarantine_dir_rollback_and_retention(self) -> None:
        from datetime import datetime, timedelta, timezone
        from src.disk_sweep.quarantine import QuarantineManager
        from src.disk_sweep.safety import SafetyGuard

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cur_drv = os.path.splitdrive(str(root))[0].upper()
            q_central = root / "q_central"
            q_drive_override = root / "q_drive_local"
            guard = SafetyGuard(root / "ds_data")
            qm = QuarantineManager(q_central, guard, drive_quarantine_roots={cur_drv: q_drive_override})

            # Directory quarantine + conflict + restore
            proj_nm = root / "proj" / "node_modules"
            (proj_nm / "pkg").mkdir(parents=True)
            (proj_nm / "pkg" / "index.js").write_bytes(b"console.log(1);" * 50)

            sess = qm.create_session()
            entry = qm.quarantine_directory(sess, str(proj_nm), rule_id="dev-artifact")
            self.assertTrue(entry.is_directory)
            self.assertFalse(proj_nm.exists())
            self.assertTrue(str(q_drive_override).lower() in entry.quarantine_path.lower())

            usage = qm.usage_by_drive()
            self.assertGreater(usage.get(cur_drv, 0), 0)

            # Conflict detection
            proj_nm.mkdir(parents=True)
            conflict = qm.restore_entry(sess, entry.id, overwrite_existing=False)
            self.assertFalse(conflict.success)
            self.assertTrue(conflict.conflict_detected)

            # Restore with overwrite
            restored = qm.restore_entry(sess, entry.id, overwrite_existing=True)
            self.assertTrue(restored.success)
            self.assertTrue((proj_nm / "pkg" / "index.js").exists())

            # Purge cleans up per-drive dir too
            ok, err = qm.purge_session(sess)
            self.assertTrue(ok, err)
            self.assertFalse((q_drive_override / sess.session_id).exists())

            # Auto-retention purges expired sessions
            old_file = root / "old.tmp"
            old_file.write_bytes(b"Z" * 1024)
            old_sess = qm.create_session()
            qm.quarantine_file(old_sess, str(old_file))
            old_sess.created_at = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
            qm.flush_manifest(old_sess)

            purged, reclaimed = qm.apply_auto_retention(max_age_days=14, max_total_bytes=10 * 1024 * 1024)
            self.assertEqual(purged, 1)
            self.assertEqual(reclaimed, 1024)
            self.assertEqual(qm.list_sessions(), [])

    def test_dev_artifacts_and_cross_drive_duplicate_strategy(self) -> None:
        from src.disk_sweep.models import DuplicateGroup, DuplicateKeepStrategy, ScanItem, ScanProfile, ScanProfileKind
        from src.disk_sweep.rules import RulesEngine
        from src.disk_sweep.safety import SafetyGuard
        from src.disk_sweep.scanner import DiskScanner, choose_duplicate_paths_to_remove

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old_ts = time.time() - 45 * 86400

            # Valid artifact: node_modules (old, big enough)
            proj1 = root / "webapp"
            nm = proj1 / "node_modules" / "lib"
            nm.mkdir(parents=True)
            nm_file = nm / "bundle.js"
            nm_file.write_bytes(b"J" * 4096)
            nm_dup = nm / "bundle_copy.js"
            nm_dup.write_bytes(b"J" * 4096)
            os.utime(nm_file, (old_ts, old_ts))
            os.utime(nm_dup, (old_ts, old_ts))
            os.utime(nm, (old_ts, old_ts))
            os.utime(proj1 / "node_modules", (old_ts, old_ts))

            # Context artifact WITH marker: build + package.json
            proj2 = root / "app_with_marker"
            (proj2 / "build").mkdir(parents=True)
            (proj2 / "package.json").write_text("{}", encoding="utf-8")
            bf = proj2 / "build" / "out.js"
            bf.write_bytes(b"B" * 4096)
            os.utime(bf, (old_ts, old_ts))
            os.utime(proj2 / "build", (old_ts, old_ts))

            # Context folder WITHOUT marker: plain 'build' folder should NOT be flagged
            proj3 = root / "plain_docs"
            (proj3 / "build").mkdir(parents=True)
            pf = proj3 / "build" / "notes.txt"
            pf.write_bytes(b"N" * 4096)
            os.utime(pf, (old_ts, old_ts))
            os.utime(proj3 / "build", (old_ts, old_ts))

            guard = SafetyGuard(root / "ds_data")
            scanner = DiskScanner(guard, RulesEngine([]))
            prof = ScanProfile(
                "dev",
                "Dev",
                "",
                kind=ScanProfileKind.DEV_ARTIFACTS,
                use_rules=False,
                build_directory_tree=True,
                find_duplicates=True,
                min_duplicate_bytes=1024,
                find_dev_artifacts=True,
                dev_artifact_min_age_days=30,
                dev_artifact_min_size_bytes=2048,
            )
            res = scanner.scan(prof, target_roots=[str(root)])
            art_names = sorted(Path(a.path).name for a in res.dev_artifacts)
            self.assertEqual(art_names, ["build", "node_modules"])
            self.assertTrue(all(a.is_directory for a in res.dev_artifacts))
            # Duplicate files inside node_modules should NOT pollute duplicate_groups
            self.assertEqual(res.duplicate_groups, [])

            # Cross-drive duplicate selection strategies
            grp = DuplicateGroup(
                group_id="g1",
                sha256="abc",
                file_size_bytes=1000,
                files=[
                    ScanItem(path=r"C:\Users\me\Downloads\iso.iso", size_bytes=1000, last_write_ts=100.0),
                    ScanItem(path=r"D:\Archive\iso.iso", size_bytes=1000, last_write_ts=200.0),
                ],
            )
            self.assertEqual(
                choose_duplicate_paths_to_remove([grp], DuplicateKeepStrategy.NON_SYSTEM_DRIVE, system_drive="C:"),
                {r"C:\Users\me\Downloads\iso.iso"},
            )
            self.assertEqual(
                choose_duplicate_paths_to_remove([grp], DuplicateKeepStrategy.SYSTEM_DRIVE, system_drive="C:"),
                {r"D:\Archive\iso.iso"},
            )
            self.assertEqual(
                choose_duplicate_paths_to_remove([grp], DuplicateKeepStrategy.OLDEST, system_drive="C:"),
                {r"D:\Archive\iso.iso"},
            )
            self.assertEqual(
                choose_duplicate_paths_to_remove([grp], DuplicateKeepStrategy.NEWEST, system_drive="C:"),
                {r"C:\Users\me\Downloads\iso.iso"},
            )
            # Restricting allowed_drives keeps disallowed disk untouched
            self.assertEqual(
                choose_duplicate_paths_to_remove(
                    [grp], DuplicateKeepStrategy.OLDEST, system_drive="C:", allowed_drives=["C:"]
                ),
                set(),
            )

    def test_disk_sweep_view_multidrive_controls(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication
        from src.disk_sweep.storage import DiskSweepStorage
        from src.ui.disk_sweep_view import DiskSweepView

        _ = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            st = DiskSweepStorage(Path(tmp) / "ds")
            view = DiskSweepView(BUILTIN_THEMES[0], storage=st)
            try:
                self.assertEqual(view.tabs.count(), 6)
                self.assertGreaterEqual(len(view._drive_cards), 1)
                self.assertTrue(len(view.get_selected_drives()) >= 1)
                # Switch presets
                view._apply_drive_preset("system")
                self.assertEqual(len(view.get_selected_drives()), 1)
                view._apply_drive_preset("local")
                # Verify drive filters & duplicate strategy combo exist
                self.assertGreaterEqual(view.findings_drive_filter.count(), 1)
                self.assertGreaterEqual(view.heavy_drive_filter.count(), 1)
                self.assertGreaterEqual(view.dup_drive_filter.count(), 2)
                self.assertEqual(view.dup_strategy_combo.count(), 4)
                # Custom folder field remains present
                view.target_edit.setText(tmp)
                self.assertEqual(view.target_edit.text(), tmp)
            finally:
                view.cleanup()
                view.deleteLater()


class TestGitHubInstallerAndUpdater(unittest.TestCase):
    def test_legacy_tool_migration_and_url_asset_parsing(self) -> None:
        from src.github_client import GitHubAsset, GitHubRelease, parse_github_repo_url, pick_best_windows_asset

        # Legacy tools.json entry without GitHub fields
        legacy = ToolItem.from_dict({"id": "old1", "name": "OldApp", "entry_path": "C:/app/app.exe"})
        self.assertEqual(legacy.source_type, "local")
        self.assertEqual(legacy.channel, "stable")
        self.assertEqual(legacy.installed_version, "")
        self.assertEqual(legacy.preserve_paths, [])
        self.assertFalse(legacy.auto_update)

        # Legacy AppSettings without catalog fields (and ignoring legacy github_token)
        old_settings = AppSettings.from_dict({"active_theme_id": "soft_dark", "github_token": "ghp_legacy"})
        self.assertFalse(hasattr(old_settings, "github_token"))
        self.assertIn("catalog.json", old_settings.catalog_url)
        self.assertEqual(old_settings.catalog_cache_ttl_min, 20)
        self.assertEqual(old_settings.github_check_interval_min, 30)
        self.assertEqual(AppSettings.from_dict({"catalog_cache_ttl_min": 5}).catalog_cache_ttl_min, 15)
        self.assertEqual(AppSettings.from_dict({"catalog_cache_ttl_min": 90}).catalog_cache_ttl_min, 30)

        # Repo URL parsing
        self.assertEqual(parse_github_repo_url("https://github.com/Flowseal/zapret-discord-youtube"), ("Flowseal", "zapret-discord-youtube"))
        self.assertEqual(parse_github_repo_url("https://github.com/owner/repo.git/releases"), ("owner", "repo"))
        self.assertEqual(parse_github_repo_url("owner/repo"), ("owner", "repo"))
        with self.assertRaises(ValueError):
            parse_github_repo_url("not-a-valid-url")

        # Best Windows asset selection
        rel = GitHubRelease(
            tag_name="v1.0.0",
            assets=[
                GitHubAsset("app-linux-x64.tar.gz", "https://example.com/linux.tar.gz", size=100),
                GitHubAsset("app-win-x64.zip", "https://example.com/win.zip", size=200),
                GitHubAsset("app-macos.dmg", "https://example.com/mac.dmg", size=150),
            ],
        )
        best = pick_best_windows_asset(rel)
        self.assertIsNotNone(best)
        self.assertEqual(best.name, "app-win-x64.zip")

    def test_etag_and_rate_limit_handling(self) -> None:
        import io
        import urllib.error
        from unittest.mock import patch
        from src.github_client import GitHubClient, GitHubRateLimitError

        client = GitHubClient()

        # 304 Not Modified via ETag (Atom feed, no REST API)
        err_304 = urllib.error.HTTPError("https://github.com/owner/repo/releases.atom", 304, "Not Modified", {"ETag": '"abc"'}, io.BytesIO(b""))
        with patch("urllib.request.urlopen", side_effect=err_304):
            rels, etag, not_mod = client.fetch_releases("owner", "repo", etag='"abc"')
            self.assertTrue(not_mod)
            self.assertIsNone(rels)
            self.assertEqual(etag, '"abc"')

        # 429 Rate Limit
        err_429 = urllib.error.HTTPError("https://github.com/owner/repo/releases.atom", 429, "Too Many Requests", {}, io.BytesIO(b""))
        with patch("urllib.request.urlopen", side_effect=err_429):
            with self.assertRaises(GitHubRateLimitError):
                client.fetch_releases("owner", "repo")

        # 403 Rate Limit
        err_403 = urllib.error.HTTPError(
            "https://github.com/owner/repo/releases.atom", 403, "Forbidden", {}, io.BytesIO(b"")
        )
        with patch("urllib.request.urlopen", side_effect=err_403):
            with self.assertRaises(GitHubRateLimitError):
                client.fetch_releases("owner", "repo")

    def test_catalog_client_ttl_etag_offline_and_sha256(self) -> None:
        import hashlib
        import io
        import json
        import urllib.error
        from unittest.mock import MagicMock, patch
        from src.catalog_client import CatalogClient

        sample_bytes = b"hello-catalog-binary"
        sample_sha = hashlib.sha256(sample_bytes).hexdigest()
        manifest_payload = {
            "schema_version": 1,
            "generated_at": "2026-12-29T20:00:00Z",
            "launcher": [
                {
                    "version": "2.1.0",
                    "channel": "stable",
                    "date": "2026-12-29T19:00:00Z",
                    "url": "https://example.com/UnifiedToolLauncher.exe",
                    "sha256": sample_sha,
                    "notes": "Newest release",
                },
                {
                    "version": "2.0.0",
                    "channel": "stable",
                    "date": "2026-12-01T10:00:00Z",
                    "url": "https://example.com/UnifiedToolLauncher-2.0.0.exe",
                    "sha256": "a" * 64,
                    "notes": "Older release",
                },
            ],
            "tools": [
                {
                    "id": "demo-tool",
                    "name": "Demo Tool",
                    "repo_url": "https://github.com/example/demo-tool",
                    "releases": [
                        {
                            "version": "1.2.0",
                            "channel": "stable",
                            "date": "2026-12-28T00:00:00Z",
                            "url": "https://example.com/demo-1.2.0.zip",
                            "sha256": sample_sha,
                            "archive_type": "zip",
                        },
                        {
                            "version": "1.1.0",
                            "channel": "stable",
                            "date": "2026-12-10T00:00:00Z",
                            "url": "https://example.com/demo-1.1.0.zip",
                            "sha256": "b" * 64,
                            "archive_type": "zip",
                        },
                    ],
                }
            ],
        }
        raw_json = json.dumps(manifest_payload).encode("utf-8")

        class _FakeResp:
            def __init__(self, data: bytes, headers: dict[str, str]):
                self._buf = io.BytesIO(data)
                self.headers = headers

            def read(self, n: int = -1) -> bytes:
                return self._buf.read(n)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp) / "cache"
            client = CatalogClient(
                catalog_url="https://example.com/catalog.json",
                cache_dir=cache_dir,
                ttl_minutes=20,
            )

            # 1. Fresh online fetch caches catalog.json & metadata
            with patch(
                "urllib.request.urlopen",
                return_value=_FakeResp(
                    raw_json,
                    {"ETag": '"etag-1"', "Last-Modified": "Tue, 29 Dec 2026 20:00:00 GMT"},
                ),
            ) as mock_open:
                res1 = client.fetch_catalog()
                self.assertIsNotNone(res1.manifest)
                self.assertFalse(res1.from_cache)
                self.assertFalse(res1.is_stale)
                self.assertEqual(mock_open.call_count, 1)
                self.assertEqual(len(res1.manifest.launcher), 2)
                self.assertEqual(len(res1.manifest.find_tool("demo-tool").releases), 2)

            # 2. Second fetch inside TTL uses disk cache with zero network requests
            with patch("urllib.request.urlopen", side_effect=AssertionError("Should not hit network")) as mock_open:
                res2 = client.fetch_catalog()
                self.assertIsNotNone(res2.manifest)
                self.assertTrue(res2.from_cache)
                self.assertFalse(res2.is_stale)
                self.assertEqual(mock_open.call_count, 0)

            # 3. Force refresh sends If-None-Match & If-Modified-Since and handles 304 Not Modified
            captured_headers: dict[str, str] = {}

            def _fake_304(req, timeout=15):
                captured_headers.update({k.lower(): v for k, v in req.header_items()})
                raise urllib.error.HTTPError(
                    req.full_url, 304, "Not Modified", {"ETag": '"etag-1"'}, io.BytesIO(b"")
                )

            with patch("urllib.request.urlopen", side_effect=_fake_304):
                res3 = client.fetch_catalog(force_refresh=True)
                self.assertTrue(res3.not_modified)
                self.assertTrue(res3.from_cache)
                self.assertFalse(res3.is_stale)
                self.assertEqual(captured_headers.get("if-none-match"), '"etag-1"')
                self.assertIn("if-modified-since", captured_headers)

            # 4. Offline error returns stale cache with warning instead of raising
            with patch("urllib.request.urlopen", side_effect=urllib.error.URLError("offline")):
                res4 = client.fetch_catalog(force_refresh=True)
                self.assertIsNotNone(res4.manifest)
                self.assertTrue(res4.from_cache)
                self.assertTrue(res4.is_stale)
                self.assertIn("кэша", res4.warning.lower())

            # 5. download_verified checks SHA-256 strictly and supports local file://
            src_file = Path(tmp) / "artifact.bin"
            src_file.write_bytes(sample_bytes)
            dst_ok = Path(tmp) / "out_ok.bin"
            got_sha = client.download_verified(src_file.as_uri(), dst_ok, expected_sha256=sample_sha)
            self.assertEqual(got_sha, sample_sha)
            self.assertEqual(dst_ok.read_bytes(), sample_bytes)

            with self.assertRaises(ValueError):
                client.download_verified(src_file.as_uri(), Path(tmp) / "out_no_sha.bin", expected_sha256="")

            with self.assertRaises(RuntimeError):
                client.download_verified(src_file.as_uri(), Path(tmp) / "out_bad.bin", expected_sha256="0" * 64)

            # 6. GitHub-hosted catalog URL returning HTTP 404 falls back to releases.atom & caches it
            gh_url = "https://raw.githubusercontent.com/bronza10a/unified-tool-launcher/gh-pages/catalog.json"
            gh_client = CatalogClient(catalog_url=gh_url, cache_dir=cache_dir / "gh_404", ttl_minutes=20)
            atom_sha = "d" * 64
            atom_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
            <feed xmlns="http://www.w3.org/2005/Atom">
              <entry>
                <id>tag:github.com,2008:Repository/1/v2.1.0</id>
                <updated>2026-12-29T18:00:00Z</updated>
                <link rel="alternate" type="text/html" href="https://github.com/bronza10a/unified-tool-launcher/releases/tag/v2.1.0"/>
                <title>v2.1.0</title>
                <content type="html">&lt;pre&gt;{atom_sha}  UnifiedToolLauncher.exe&lt;/pre&gt;</content>
              </entry>
              <entry>
                <id>tag:github.com,2008:Repository/1/tool-net-helper-v1.0.0</id>
                <updated>2026-12-20T12:00:00Z</updated>
                <link rel="alternate" type="text/html" href="https://github.com/bronza10a/unified-tool-launcher/releases/tag/tool-net-helper-v1.0.0"/>
                <title>tool-net-helper-v1.0.0</title>
                <content type="html">&lt;p&gt;Initial tool&lt;/p&gt;</content>
              </entry>
            </feed>
            """.encode("utf-8")
            requested_urls: list[str] = []

            def _fake_404_then_atom(req, timeout=15):
                requested_urls.append(req.full_url)
                self.assertNotIn("api.github.com", req.full_url)
                if req.full_url == gh_url:
                    raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, io.BytesIO(b""))
                if req.full_url.endswith("/releases.atom"):
                    return _FakeResp(atom_xml, {})
                raise AssertionError(f"Unexpected URL: {req.full_url}")

            with patch("urllib.request.urlopen", side_effect=_fake_404_then_atom):
                res_boot = gh_client.fetch_catalog()
                self.assertIsNotNone(res_boot.manifest)
                self.assertEqual(res_boot.error, "")
                self.assertFalse(res_boot.is_stale)
                self.assertEqual(len(res_boot.manifest.launcher), 1)
                self.assertEqual(res_boot.manifest.launcher[0].version, "v2.1.0")
                self.assertEqual(res_boot.manifest.launcher[0].sha256, atom_sha)
                self.assertEqual(len(res_boot.manifest.tools), 1)
                self.assertEqual(res_boot.manifest.tools[0].id, "net-helper")
                self.assertEqual(requested_urls[0], gh_url)
                self.assertTrue(requested_urls[1].endswith("/releases.atom"))

            # Subsequent call inside TTL uses cached bootstrapped manifest
            with patch("urllib.request.urlopen", side_effect=AssertionError("Should use TTL cache")):
                res_boot_cached = gh_client.fetch_catalog()
                self.assertTrue(res_boot_cached.from_cache)
                self.assertEqual(res_boot_cached.manifest.launcher[0].version, "v2.1.0")

    def test_atom_feed_direct_url_and_local_package(self) -> None:
        import zipfile
        from src.github_client import (
            is_direct_download_url,
            make_direct_url_release,
            parse_expanded_assets_html,
            parse_releases_atom,
        )
        from src.github_updater import install_local_package

        atom_xml = """<?xml version="1.0" encoding="UTF-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom">
          <title>Release notes</title>
          <entry>
            <id>tag:github.com,2008:Repository/1/v2.0.0-rc.1</id>
            <updated>2026-12-28T10:00:00Z</updated>
            <link rel="alternate" type="text/html" href="https://github.com/acme/tool/releases/tag/v2.0.0-rc.1"/>
            <title>v2.0.0-rc.1</title>
            <content type="html">&lt;p&gt;Beta notes&lt;/p&gt;</content>
          </entry>
          <entry>
            <id>tag:github.com,2008:Repository/1/v1.5.0</id>
            <updated>2026-12-15T10:00:00Z</updated>
            <link rel="alternate" type="text/html" href="https://github.com/acme/tool/releases/tag/v1.5.0"/>
            <title>Release 1.5.0</title>
            <content type="html">&lt;p&gt;Stable notes&lt;/p&gt;</content>
          </entry>
        </feed>
        """
        rels = parse_releases_atom(atom_xml, "acme", "tool")
        self.assertEqual(len(rels), 2)
        self.assertTrue(rels[0].prerelease)
        self.assertEqual(rels[0].tag_name, "v2.0.0-rc.1")
        self.assertFalse(rels[1].prerelease)
        self.assertTrue(rels[1].is_latest)
        self.assertEqual(rels[1].tag_name, "v1.5.0")
        self.assertIn("archive/refs/tags/v1.5.0.zip", rels[1].zipball_url)

        fake_sha = "f" * 64
        assets_html = f'''
        <li>
          <a href="/acme/tool/releases/download/v1.5.0/tool-win64.zip">tool-win64.zip</a>
          <span>sha256:{fake_sha}</span>
        </li>
        '''
        assets = parse_expanded_assets_html(assets_html, "acme", "tool")
        self.assertEqual(len(assets), 1)
        self.assertEqual(assets[0].name, "tool-win64.zip")
        self.assertEqual(assets[0].sha256, fake_sha)

        self.assertTrue(is_direct_download_url("https://example.com/files/app.zip"))
        self.assertTrue(is_direct_download_url("https://example.com/files/App.EXE?dl=1"))
        self.assertFalse(is_direct_download_url("https://github.com/acme/tool"))
        drel, dasset = make_direct_url_release("https://github.com/acme/tool/releases/download/v1.5.0/app-win64.zip")
        self.assertEqual(drel.tag_name, "v1.5.0")
        self.assertEqual(dasset.name, "app-win64.zip")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pkg = root / "pkg.zip"
            with zipfile.ZipFile(pkg, "w") as zf:
                zf.writestr("inner/run.bat", b"@echo ok\n")
            cur = install_local_package("local_t1", pkg, apps_dir=root / "apps")
            self.assertTrue((cur / "run.bat").is_file())

    def test_update_catalog_script_preserves_history(self) -> None:
        import hashlib
        from scripts.update_catalog import compute_sha256, update_catalog_data

        with tempfile.TemporaryDirectory() as tmp:
            art = Path(tmp) / "app.exe"
            art.write_bytes(b"binary-data-123")
            sha, size = compute_sha256(art)
            self.assertEqual(sha, hashlib.sha256(b"binary-data-123").hexdigest())
            self.assertEqual(size, len(b"binary-data-123"))

            cat: dict = {"schema_version": 1, "generated_at": "", "launcher": [], "tools": []}
            update_catalog_data(cat, kind="launcher", version="2.0.0", url="https://e/2.0.0.exe", sha256=sha, size=size)
            update_catalog_data(cat, kind="launcher", version="2.1.0", url="https://e/2.1.0.exe", sha256="a" * 64)
            self.assertEqual([r["version"] for r in cat["launcher"]], ["2.1.0", "2.0.0"])

            update_catalog_data(
                cat,
                kind="tool",
                tool_id="my-tool",
                tool_name="My Tool",
                version="1.0.0",
                url="https://e/t1.zip",
                sha256=sha,
                archive_type="zip",
            )
            update_catalog_data(
                cat,
                kind="tool",
                tool_id="my-tool",
                version="1.1.0",
                url="https://e/t2.zip",
                sha256="c" * 64,
                archive_type="zip",
            )
            self.assertEqual([r["version"] for r in cat["tools"][0]["releases"]], ["1.1.0", "1.0.0"])

    def test_no_rest_api_or_token_in_src(self) -> None:
        src_root = Path(__file__).resolve().parent.parent / "src"
        offenders: list[str] = []
        for py_file in src_root.rglob("*.py"):
            content = py_file.read_text(encoding="utf-8", errors="ignore")
            for forbidden in ("api.github.com", "github_token"):
                if forbidden in content:
                    offenders.append(f"{py_file.name}: {forbidden}")
        self.assertEqual(offenders, [], f"Forbidden REST API / token references found: {offenders}")

    def test_install_update_preserve_paths_stop_and_rollback(self) -> None:
        import hashlib
        import zipfile
        from unittest.mock import MagicMock
        from src.github_client import GitHubAsset, GitHubClient, GitHubRelease
        from src.github_updater import (
            has_rollback_backup,
            install_github_release,
            rollback_github_tool,
            update_github_tool,
        )

        def make_zip(path: Path, files: dict[str, bytes]) -> str:
            with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
                for name, content in files.items():
                    zf.writestr(f"topdir/{name}", content)
            return hashlib.sha256(path.read_bytes()).hexdigest()

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            apps_dir = root / "apps"
            z1 = root / "v1.zip"
            z2 = root / "v2.zip"
            z3 = root / "v3.zip"
            sha1 = make_zip(z1, {"general.bat": b"@echo v1\n", "lists/custom.txt": b"default_v1\n"})
            sha2 = make_zip(z2, {"general.bat": b"@echo v2\n", "lists/custom.txt": b"default_v2\n"})
            sha3 = make_zip(z3, {"general.bat": b"@echo v3\n", "lists/custom.txt": b"default_v3\n"})

            rel1 = GitHubRelease(tag_name="v1.0", assets=[GitHubAsset("app.zip", "local://v1", size=z1.stat().st_size, sha256=sha1)])
            rel2 = GitHubRelease(tag_name="v2.0", assets=[GitHubAsset("app.zip", "local://v2", size=z2.stat().st_size, sha256=sha2)])
            rel3 = GitHubRelease(tag_name="v3.0", assets=[GitHubAsset("app.zip", "local://v3", size=z3.stat().st_size, sha256=sha3)])

            fake_client = MagicMock(spec=GitHubClient)

            def fake_download(url, dest_path, expected_size=0, expected_sha256="", progress_cb=None, cancel_event=None):
                if url.endswith("v1"):
                    src = z1
                elif url.endswith("v2"):
                    src = z2
                else:
                    src = z3
                dest_path = Path(dest_path)
                dest_path.parent.mkdir(parents=True, exist_ok=True)
                dest_path.write_bytes(src.read_bytes())
                return hashlib.sha256(dest_path.read_bytes()).hexdigest()

            fake_client.download_file.side_effect = fake_download

            # 1. Initial install leaves only current/ (no downloads/, versions/, or .tmp_*)
            managed_dir = apps_dir / "gh_tool"
            cur_dir, _ = install_github_release("gh_tool", rel1, rel1.assets[0], fake_client, apps_dir=apps_dir)
            self.assertEqual((cur_dir / "general.bat").read_bytes(), b"@echo v1\n")
            self.assertEqual(sorted(p.name for p in managed_dir.iterdir()), ["current"])

            # Simulate user editing preserved file
            (cur_dir / "lists" / "custom.txt").write_bytes(b"USER_CUSTOM_LIST\n")

            # Simulate legacy downloads/ and versions/ folders left from older launcher versions
            (managed_dir / "downloads").mkdir(parents=True, exist_ok=True)
            (managed_dir / "downloads" / "old.zip").write_bytes(b"legacy")
            (managed_dir / "versions" / "v1.0").mkdir(parents=True, exist_ok=True)
            (managed_dir / "versions" / "v1.0" / "old.txt").write_bytes(b"legacy")

            tool = ToolItem(
                id="gh_tool",
                name="ZapretGH",
                entry_path=str(cur_dir / "general.bat"),
                working_dir=str(cur_dir),
                available_scripts=[str(cur_dir / "general.bat")],
                source_type="github_releases",
                repo_url="https://github.com/owner/repo",
                installed_version="v1.0",
                latest_available_version="v2.0",
                preserve_paths=["lists/custom.txt"],
                install_root=str(managed_dir),
            )

            # 2. Update v1 -> v2 with mock ProcessManager verifying stop was called
            fake_pm = MagicMock()
            ok, msg = update_github_tool(tool, rel2, rel2.assets[0], fake_client, process_manager=fake_pm, apps_dir=apps_dir)
            self.assertTrue(ok, msg)
            fake_pm._stop_tool_sync.assert_called_once_with(tool)
            self.assertEqual(tool.installed_version, "v2.0")
            self.assertEqual(tool.latest_available_version, "")
            self.assertEqual((cur_dir / "general.bat").read_bytes(), b"@echo v2\n")
            self.assertEqual((cur_dir / "lists" / "custom.txt").read_bytes(), b"USER_CUSTOM_LIST\n")
            self.assertTrue(has_rollback_backup(tool, apps_dir=apps_dir))
            self.assertEqual(sorted(p.name for p in managed_dir.iterdir()), ["backups", "current"])

            # 3. Update v2 -> v3 prunes older backup so only 1 backup (v2.0) remains
            ok2, msg2 = update_github_tool(tool, rel3, rel3.assets[0], fake_client, process_manager=fake_pm, apps_dir=apps_dir)
            self.assertTrue(ok2, msg2)
            self.assertEqual(tool.installed_version, "v3.0")
            self.assertEqual((cur_dir / "general.bat").read_bytes(), b"@echo v3\n")
            self.assertEqual((cur_dir / "lists" / "custom.txt").read_bytes(), b"USER_CUSTOM_LIST\n")
            self.assertEqual(sorted(p.name for p in managed_dir.iterdir()), ["backups", "current"])
            backup_dirs = list((managed_dir / "backups").iterdir())
            self.assertEqual(len(backup_dirs), 1)
            self.assertTrue(backup_dirs[0].name.endswith("_v2.0"))

            # 4. Rollback restores v2.0 while keeping preserve_paths and removes empty backups/
            ok_rb, prev_ver, rb_msg = rollback_github_tool(tool, process_manager=fake_pm, apps_dir=apps_dir)
            self.assertTrue(ok_rb, rb_msg)
            self.assertEqual(prev_ver, "v2.0")
            self.assertEqual((cur_dir / "general.bat").read_bytes(), b"@echo v2\n")
            self.assertEqual((cur_dir / "lists" / "custom.txt").read_bytes(), b"USER_CUSTOM_LIST\n")
            self.assertFalse(has_rollback_backup(tool, apps_dir=apps_dir))
            self.assertFalse((managed_dir / "backups").exists())

    def test_update_badge_and_popover_github_controls(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication, QWidget
        from src.ui.card_popover import CardDropdownPopover
        from src.ui.tool_card import ToolCard

        _ = QApplication.instance() or QApplication([])
        tool = ToolItem(
            id="gh_ui",
            name="GH App",
            source_type="github_releases",
            repo_url="https://github.com/owner/repo",
            installed_version="v1.0",
            latest_available_version="v1.2",
            auto_update=True,
        )
        host = QWidget()
        local_card = ToolCard(ToolItem(id="loc_ui", name="Local App"), BUILTIN_THEMES[0], host)
        self.assertTrue(local_card.update_badge.isHidden())
        self.assertTrue(local_card.check_update_btn.isHidden())
        local_card.deleteLater()

        card = ToolCard(tool, BUILTIN_THEMES[0], host)
        self.assertFalse(card.update_badge.isHidden())
        self.assertFalse(card.check_update_btn.isHidden())
        self.assertEqual(card.update_badge.property("gh_state"), "update_available")
        self.assertIn("v1.2", card.update_badge.text())
        self.assertIn("Обн", card.check_update_btn.text())

        checked_ids: list[str] = []
        card.check_update_requested.connect(checked_ids.append)
        card.check_update_btn.click()
        self.assertEqual(checked_ids, [tool.id])

        card.set_checking_update(True)
        self.assertFalse(card.check_update_btn.isEnabled())
        self.assertEqual(card.update_badge.property("gh_state"), "checking")
        self.assertIn("Проверка", card.update_badge.text())
        card.set_checking_update(False)
        self.assertTrue(card.check_update_btn.isEnabled())
        self.assertEqual(card.update_badge.property("gh_state"), "update_available")

        # Up-to-date, updating, error, and idle visual states
        tool.latest_available_version = ""
        card.update_tool(tool)
        self.assertEqual(card.update_badge.property("gh_state"), "idle")
        self.assertIn("v1.0", card.update_badge.text())
        self.assertIn("Git", card.check_update_btn.text())

        card.apply_github_visual_state("up_to_date", "v1.0")
        self.assertEqual(card.update_badge.property("gh_state"), "up_to_date")
        self.assertIn("Актуально", card.update_badge.text())

        card.set_updating_progress(True, "45%")
        self.assertFalse(card.check_update_btn.isEnabled())
        self.assertEqual(card.update_badge.property("gh_state"), "updating")
        self.assertIn("45%", card.update_badge.text())
        card.set_updating_progress(False)

        card.apply_github_visual_state("error", "rate limit")
        self.assertEqual(card.update_badge.property("gh_state"), "error")
        self.assertIn("Ошибка", card.update_badge.text())
        self.assertIn("rate limit", card.update_badge.toolTip())

        tool.latest_available_version = "v1.2"
        popover = CardDropdownPopover(host)
        popover.show_for_card(tool, ToolStatus.STOPPED, host, has_rollback=True)
        self.assertFalse(popover.gh_box.isHidden())
        self.assertFalse(popover.btn_gh_update.isHidden())
        self.assertFalse(popover.btn_gh_check.isHidden())
        self.assertTrue(popover.btn_gh_rollback.isEnabled())
        self.assertTrue(popover.chk_gh_auto.isChecked())
        pop_checked: list[str] = []
        popover.check_update_clicked.connect(pop_checked.append)
        popover.btn_gh_check.click()
        self.assertEqual(pop_checked, [tool.id])
        popover.deleteLater()
        card.deleteLater()
        host.deleteLater()

    def test_scripts_select_all_and_manage_dialog(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import QApplication, QWidget
        from src.scanner import scan_folder
        from src.ui.card_popover import CardDropdownPopover
        from src.ui.dialogs import AddFolderToolDialog, ManageScriptsDialog

        _ = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            s1 = root / "general.bat"
            s2 = root / "general_alt2.bat"
            s3 = root / "general_alt3.bat"
            for f in (s1, s2, s3):
                f.write_text("@echo off\n", encoding="utf-8")

            scan = scan_folder(str(root))
            add_dlg = AddFolderToolDialog(scan)
            self.assertGreaterEqual(add_dlg.scripts_list.count(), 3)
            add_dlg._set_all_scripts_checked(False)
            self.assertTrue(
                all(add_dlg.scripts_list.item(i).checkState() == Qt.CheckState.Unchecked for i in range(add_dlg.scripts_list.count()))
            )
            add_dlg._set_all_scripts_checked(True)
            self.assertTrue(
                all(add_dlg.scripts_list.item(i).checkState() == Qt.CheckState.Checked for i in range(add_dlg.scripts_list.count()))
            )
            add_dlg.deleteLater()

            tool = ToolItem(
                id="scripts_t",
                name="ZapretScripts",
                entry_path=str(s1),
                working_dir=str(root),
                available_scripts=[str(s1)],
            )
            ms_dlg = ManageScriptsDialog(tool)
            self.assertGreaterEqual(ms_dlg.scripts_list.count(), 3)
            ms_dlg._set_all_checked(True)
            ms_dlg._accept()
            self.assertEqual(len(ms_dlg.result_scripts or []), 3)
            ms_dlg._set_all_checked(False)
            ms_dlg._accept()
            # Entry path stays in list
            self.assertEqual(ms_dlg.result_scripts, [str(s1)])
            ms_dlg.deleteLater()

            host = QWidget()
            popover = CardDropdownPopover(host)
            emitted: list[str] = []
            popover.manage_scripts_clicked.connect(emitted.append)
            popover.show_for_card(tool, ToolStatus.STOPPED, host)
            popover.btn_manage_scripts.click()
            self.assertEqual(emitted, [tool.id])
            popover.deleteLater()
            host.deleteLater()


class TestUIDesignAndWindowMechanics(unittest.TestCase):
    def test_glass_and_start_maximized_settings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.json"
            s = AppSettings(glass_enabled=True, glass_opacity=0.65, start_maximized=True)
            save_settings(s, path)
            loaded = load_settings(path)
            self.assertTrue(loaded.glass_enabled)
            self.assertAlmostEqual(loaded.glass_opacity, 0.65, places=2)
            self.assertTrue(loaded.start_maximized)

            # Clamping bounds
            low = AppSettings.from_dict({"glass_opacity": 0.05})
            high = AppSettings.from_dict({"glass_opacity": 2.5})
            self.assertEqual(low.glass_opacity, 0.35)
            self.assertEqual(high.glass_opacity, 0.98)

            # Glass QSS uses translucent rgba surfaces and polished slider/tooltip/spinbox rules
            qss = generate_qss(BUILTIN_THEMES[0], glass_enabled=True, glass_opacity=0.72)
            self.assertIn("rgba(", qss)
            self.assertIn("QToolTip", qss)
            self.assertIn("min-height: 24px", qss)
            self.assertIn("QSpinBox::up-arrow", qss)
            self.assertIn("QSpinBox::down-arrow", qss)
            self.assertIn("QComboBox::down-arrow", qss)

    def test_frameless_cursor_and_edge_mechanics(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtCore import QPoint, Qt
        from PyQt6.QtWidgets import QApplication
        from src.ui.frameless_window import FramelessBaseWindow, SHADOW_MARGIN

        _ = QApplication.instance() or QApplication([])
        win = FramelessBaseWindow("Test")
        win.resize(1000, 650)

        # Edge hit testing
        self.assertEqual(win._hit_test_edge(QPoint(SHADOW_MARGIN, SHADOW_MARGIN)), "tl")
        self.assertEqual(win._hit_test_edge(QPoint(1000 - SHADOW_MARGIN, 300)), "r")
        self.assertEqual(win._hit_test_edge(QPoint(500, 300)), "")

        # Hover cursor sets and unsets cleanly (never gets stuck)
        win._update_hover_cursor(QPoint(SHADOW_MARGIN, 300))
        self.assertEqual(win.cursor().shape(), Qt.CursorShape.SizeHorCursor)
        win._update_hover_cursor(QPoint(500, 300))
        self.assertEqual(win.cursor().shape(), Qt.CursorShape.ArrowCursor)

        # Glass mode & hideEvent reset
        win.set_glass_mode(True, 0.7)
        win._resize_edge = "r"
        win.setCursor(Qt.CursorShape.SizeHorCursor)
        win._sync_maximized_state()
        self.assertEqual(win._resize_edge, "")
        self.assertEqual(win.cursor().shape(), Qt.CursorShape.ArrowCursor)

        # Titlebar buttons use pointing hand cursor
        self.assertEqual(win.title_bar.min_btn.cursor().shape(), Qt.CursorShape.PointingHandCursor)
        self.assertEqual(win.title_bar.max_btn.cursor().shape(), Qt.CursorShape.PointingHandCursor)
        self.assertEqual(win.title_bar.close_btn.cursor().shape(), Qt.CursorShape.PointingHandCursor)
        win.deleteLater()

    def test_toggle_switch_slider_and_dialogs_smoke(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication
        from src.ui.dialogs import CategoryEditDialog, ManageCategoriesDialog
        from src.ui.github_dialogs import GitHubInstallDialog
        from src.ui.widgets import SmoothSlider, ToggleSwitch

        _ = QApplication.instance() or QApplication([])
        sw = ToggleSwitch("Glass")
        sw.set_theme_colors("#6C8CFF", "#323846", "#E6E9F0")
        self.assertFalse(sw.isChecked())
        sw.setChecked(True)
        self.assertTrue(sw.isChecked())
        sw.deleteLater()

        sl = SmoothSlider()
        sl.setRange(35, 98)
        sl.setValue(78)
        self.assertEqual(sl.value(), 78)
        self.assertGreaterEqual(sl.minimumHeight(), 24)
        from PyQt6.QtCore import QPoint, QPointF, Qt
        from PyQt6.QtGui import QWheelEvent
        ev = QWheelEvent(
            QPointF(10, 10),
            QPointF(10, 10),
            QPoint(0, 120),
            QPoint(0, 120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        sl.wheelEvent(ev)
        self.assertFalse(ev.isAccepted())
        self.assertEqual(sl.value(), 78)
        sl.deleteLater()

        for dlg in (
            CategoryEditDialog(),
            ManageCategoriesDialog(default_categories()),
            GitHubInstallDialog(),
        ):
            self.assertIsNotNone(dlg)
            dlg.deleteLater()


if __name__ == "__main__":
    unittest.main()
