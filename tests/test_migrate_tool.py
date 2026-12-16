import json
import os
import tempfile
import unittest
from unittest.mock import patch

import migrate_tool as mt


class TestMigrateTool(unittest.TestCase):
    def test_export_and_import_roundtrip_and_wrong_password_fails(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            src_app = os.path.join(tmpdir, "src_appdata")
            dst_app = os.path.join(tmpdir, "dst_appdata")
            os.makedirs(src_app, exist_ok=True)

            secret_payload = json.dumps(
                {"GITHUB_PAT": "dummy_pat_value", "GROK_WEBHOOK_URL": "https://example.com/wh"},
                ensure_ascii=False,
            )
            hist_payload = '{"ticker":"6862.HK","verdict":"VETO"}\n'
            with open(os.path.join(src_app, "secrets.json"), "w", encoding="utf-8") as f:
                f.write(secret_payload)
            with open(os.path.join(src_app, "grok_decisions_history.jsonl"), "w", encoding="utf-8") as f:
                f.write(hist_payload)

            enc_file = os.path.join(tmpdir, "backup.enc")
            exp_res = mt.export_encrypted_bundle("MyStrongPass123!", out_path=enc_file, appdata_dir=src_app)
            self.assertTrue(exp_res["ok"])
            self.assertEqual(exp_res["file_count"], 2)

            with open(enc_file, "r", encoding="utf-8") as f:
                enc_raw = f.read()
            self.assertNotIn("dummy_pat_value", enc_raw)
            self.assertNotIn("6862.HK", enc_raw)

            with self.assertRaises(ValueError):
                mt.import_encrypted_bundle(enc_file, "WrongPass999!", appdata_dir=dst_app, install_schedules=False)

            # 竄改密文一個位元組亦必須被 HMAC 驗簽攔截
            tampered_file = os.path.join(tmpdir, "tampered.enc")
            with open(enc_file, "r", encoding="utf-8") as f:
                env_obj = json.load(f)
            orig_ct = env_obj["ct"]
            env_obj["ct"] = ("A" if orig_ct[0] != "A" else "B") + orig_ct[1:]
            with open(tampered_file, "w", encoding="utf-8") as f:
                json.dump(env_obj, f)
            with self.assertRaises(ValueError):
                mt.import_encrypted_bundle(tampered_file, "MyStrongPass123!", appdata_dir=dst_app, install_schedules=False)

            imp_res = mt.import_encrypted_bundle(enc_file, "MyStrongPass123!", appdata_dir=dst_app, install_schedules=False)
            self.assertTrue(imp_res["ok"])
            self.assertEqual(imp_res["restored_files"], ["grok_decisions_history.jsonl", "secrets.json"])

            with open(os.path.join(dst_app, "secrets.json"), "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), secret_payload)
            with open(os.path.join(dst_app, "grok_decisions_history.jsonl"), "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), hist_payload)

    def test_offboard_dry_run_preserves_and_live_wipes_appdata_and_cache(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            app_dir = os.path.join(tmpdir, "appdata")
            ws_dir = os.path.join(tmpdir, "workspace")
            os.makedirs(app_dir, exist_ok=True)
            os.makedirs(ws_dir, exist_ok=True)

            sec_p = os.path.join(app_dir, "secrets.json")
            brief_p = os.path.join(ws_dir, "local_brief.txt")
            cache_p = os.path.join(ws_dir, "scan_cache.json")
            kept_p = os.path.join(ws_dir, "daily_scanner.py")
            desk_bat = os.path.join(tmpdir, "start_stock_radar.bat")

            for p, content in (
                (sec_p, '{"key":"secret"}'),
                (brief_p, "brief"),
                (cache_p, "{}"),
                (kept_p, "# tracked code"),
                (desk_bat, "@echo off"),
            ):
                with open(p, "w", encoding="utf-8") as f:
                    f.write(content)

            dry_res = mt.offboard_this_pc(
                appdata_dir=app_dir,
                workspace_dir=ws_dir,
                desktop_launcher_paths=[desk_bat],
                dry_run=True,
                skip_system_calls=True,
            )
            self.assertTrue(dry_res["dry_run"])
            self.assertEqual(dry_res["appdata_files"], ["secrets.json"])
            self.assertTrue(os.path.exists(sec_p))
            self.assertTrue(os.path.exists(brief_p))

            live_res = mt.offboard_this_pc(
                appdata_dir=app_dir,
                workspace_dir=ws_dir,
                desktop_launcher_paths=[desk_bat],
                dry_run=False,
                skip_system_calls=True,
            )
            self.assertTrue(live_res["ok"])
            self.assertEqual(live_res["wiped_appdata_files"], ["secrets.json"])
            self.assertFalse(os.path.exists(app_dir))
            self.assertFalse(os.path.exists(brief_p))
            self.assertFalse(os.path.exists(cache_p))
            self.assertFalse(os.path.exists(desk_bat))
            self.assertTrue(os.path.exists(kept_p))
            self.assertGreaterEqual(len(live_res["revocation_checklist"]), 3)

    def test_offboard_cli_requires_exact_confirm(self):
        with patch("builtins.input", return_value="yes"), patch.object(mt, "offboard_this_pc") as mock_off:
            rc = mt.main(["--offboard"])
        self.assertEqual(rc, 1)
        mock_off.assert_not_called()

        with patch("builtins.input", return_value="CONFIRM"), patch.object(
            mt,
            "offboard_this_pc",
            return_value={
                "ok": True,
                "removed_schedules": [],
                "wiped_appdata_files": ["secrets.json"],
                "wiped_cache_files": [],
                "removed_launchers": [],
            },
        ) as mock_off2:
            rc2 = mt.main(["--offboard"])
        self.assertEqual(rc2, 0)
        mock_off2.assert_called_once_with(dry_run=False)

    def test_find_desktop_dir_and_create_desktop_start_launcher(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            desk = os.path.join(tmpdir, "OneDrive", "Desktop")
            ws = os.path.join(desk, "Antigravity", "stock-radar")
            os.makedirs(ws, exist_ok=True)
            self.assertEqual(os.path.normpath(mt.find_desktop_dir(ws)), os.path.normpath(desk))

            created_bat = mt.create_desktop_start_launcher(workspace_dir=ws, desktop_dir=desk)
            self.assertTrue(os.path.isfile(created_bat))
            with open(created_bat, "r", encoding="ascii") as f:
                bat_txt = f.read()
            self.assertIn("%~dp0", bat_txt)
            self.assertIn("start_radar.bat", bat_txt)

            # 即使倉庫放於桌面以外位置，find_desktop_launchers 亦能於指定桌面找到 Start + Export + Health_Check 捷徑
            exp_bat = os.path.join(desk, "Export_Stock_Radar_Backup.bat")
            with open(exp_bat, "w", encoding="ascii") as f:
                f.write("@echo off\n")
            hc_bat = os.path.join(desk, "Health_Check_Stock_Radar.bat")
            with open(hc_bat, "w", encoding="ascii") as f:
                f.write("@echo off\n")
            found = mt.find_desktop_launchers(ws)
            self.assertEqual(
                {os.path.basename(p) for p in found},
                {"Start_Stock_Radar.bat", "Export_Stock_Radar_Backup.bat", "Health_Check_Stock_Radar.bat"},
            )
            self.assertTrue(os.path.isfile(os.path.join(mt.PROJECT_DIR, "health_check.bat")))

    def test_export_pick_dir_and_import_gui_cli_flows(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            src_app = os.path.join(tmpdir, "src_app")
            dst_app = os.path.join(tmpdir, "dst_app")
            pick_out_dir = os.path.join(tmpdir, "picked_out")
            os.makedirs(src_app, exist_ok=True)
            os.makedirs(pick_out_dir, exist_ok=True)
            with open(os.path.join(src_app, "secrets.json"), "w", encoding="utf-8") as f:
                f.write('{"GITHUB_PAT":"dummy"}')

            with patch.object(mt, "LOCAL_APPDATA_DIR", src_app), patch.object(
                mt, "pick_directory_gui", return_value=pick_out_dir
            ):
                rc_exp = mt.main(["--export", "--pick-dir", "--no-open", "--password", "PassWord123!"])
            self.assertEqual(rc_exp, 0)
            expected_enc = os.path.join(pick_out_dir, "stock_radar_backup.enc")
            self.assertTrue(os.path.isfile(expected_enc))

            fake_desk = os.path.join(tmpdir, "NewDesktop")
            with patch.object(mt, "LOCAL_APPDATA_DIR", dst_app), patch.object(
                mt, "pick_backup_file_gui", return_value=expected_enc
            ), patch.object(mt, "ensure_runtime_packages", return_value=[]), patch.object(
                mt, "create_desktop_start_launcher", return_value=os.path.join(fake_desk, "Start_Stock_Radar.bat")
            ) as mock_desk, patch.object(mt, "print_bridge_status", return_value=0):
                rc_imp = mt.main(["--import-gui", "--no-schedule", "--password", "PassWord123!"])
            self.assertEqual(rc_imp, 0)
            mock_desk.assert_called_once()
            self.assertTrue(os.path.isfile(os.path.join(dst_app, "secrets.json")))


if __name__ == "__main__":
    unittest.main()
