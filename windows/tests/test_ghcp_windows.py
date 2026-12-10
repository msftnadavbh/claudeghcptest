"""Offline tests for the Windows GitHub Copilot switch. Never touch the real profile or the real gh."""
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import ghcp_windows as g  # noqa: E402

MSIX = r"C:\Program Files\WindowsApps\Claude_18.1.0.0_x64__pzs8sxrjxfjjc\app\claude.exe"
CLI = r"D:\tools\.local\bin\claude.exe"
FOREIGN = "11111111-1111-4111-8111-111111111111"


class SwitchTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        real = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        environment = mock.patch.dict(os.environ, {
            "LOCALAPPDATA": str(self.root / "Local"), "GHCP_TEST_FORBID_REAL_HOME": "1",
            "GHCP_REAL_LOCALAPPDATA": real, "OneDrive": "", "OneDriveCommercial": "", "OneDriveConsumer": ""})
        environment.start()
        self.addCleanup(environment.stop)
        self.library = self.root / "Local" / "Claude-3p" / "configLibrary"
        self.gh = self.fake_gh(0)
        self.running = []
        self.policy = []
        for name, value in (("processes", lambda: self.running), ("policy_sources", lambda: self.policy)):
            patch = mock.patch.object(g, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def fake_gh(self, code):
        if os.name == "nt":
            path = self.root / ("gh%d.cmd" % code)
            path.write_text("@exit /b %d\n" % code)
        else:
            path = self.root / ("gh%d" % code)
            path.write_text("#!/bin/sh\nexit %d\n" % code)
            path.chmod(0o755)
        return path

    def run_switch(self, *args, gh=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = g.main([*args, "--gh", str(gh or self.gh)] if args[0] in ("on", "status") else list(args))
        return code, out.getvalue() + err.getvalue()

    def seed_foreign(self, mode="1p"):
        self.library.mkdir(parents=True)
        (self.library / (FOREIGN + ".json")).write_text('{"inferenceProvider": "gateway"}\n')
        meta = {"appliedId": FOREIGN, "entries": [{"id": FOREIGN, "name": "Default"}]}
        (self.library / "_meta.json").write_text(json.dumps(meta))
        (self.library.parent / g.DESKTOP_CONFIG).write_text(json.dumps({"deploymentMode": mode, "preferences": {"x": 1}}))
        return meta

    def settings(self):
        return json.loads((self.library.parent / g.DESKTOP_CONFIG).read_text())

    def meta(self):
        return json.loads((self.library / "_meta.json").read_text())

    def snapshot(self):
        base = self.root / "Local"
        return {p: p.read_bytes() for p in base.rglob("*") if p.is_file()} if base.exists() else {}

    def test_on_off_toggles_and_restores_previous_selection(self):
        original = self.seed_foreign()
        foreign_bytes = (self.library / (FOREIGN + ".json")).read_bytes()

        code, output = self.run_switch("on")
        self.assertEqual(code, 0, output)
        meta = self.meta()
        own = meta["appliedId"]
        self.assertNotEqual(own, FOREIGN)
        self.assertEqual([e["id"] for e in meta["entries"]], [FOREIGN, own])
        config = json.loads((self.library / (own + ".json")).read_text())
        self.assertEqual(config["inferenceCredentialHelper"], str(self.gh))
        self.assertEqual(config["managedMcpServers"][0]["headersHelperArgs"][-1], str(self.gh))
        self.assertTrue(list(self.library.parent.glob("configLibrary.backup-*")))
        self.assertIn("Default", output)
        self.assertEqual(self.settings(), {"deploymentMode": "3p", "preferences": {"x": 1}})

        code, output = self.run_switch("off")
        self.assertEqual(code, 0, output)
        self.assertEqual(self.meta()["appliedId"], FOREIGN)
        self.assertEqual(self.settings()["deploymentMode"], "1p")
        self.assertEqual((self.library / (FOREIGN + ".json")).read_bytes(), foreign_bytes)
        self.assertIn("OFF (entry installed)", self.run_switch("status")[1])

        self.assertEqual(self.run_switch("on")[0], 0)
        self.assertEqual(self.meta()["appliedId"], own)
        self.assertEqual(len(list(self.library.parent.glob("configLibrary.backup-*"))), 1)

        code, output = self.run_switch("uninstall")
        self.assertEqual(code, 0, output)
        self.assertEqual(self.meta(), original)
        self.assertEqual(self.settings(), {"deploymentMode": "1p", "preferences": {"x": 1}})
        self.assertFalse((self.library / g.STATE).exists())
        self.assertFalse((self.library / (own + ".json")).exists())

    def test_state_without_mode_keys_switches_first_party_desktop(self):
        self.seed_foreign()
        self.assertEqual(self.run_switch("on")[0], 0)
        state = json.loads((self.library / g.STATE).read_text())
        for key in g.MODE_KEYS:
            del state[key]
        (self.library / g.STATE).write_text(json.dumps(state))
        settings = self.settings()
        settings["deploymentMode"] = "1p"
        (self.library.parent / g.DESKTOP_CONFIG).write_text(json.dumps(settings))
        self.assertIn("first-party mode", self.run_switch("status")[1])

        code, output = self.run_switch("on")
        self.assertEqual(code, 0, output)
        self.assertIn("1p -> 3p", output)
        self.assertEqual(self.settings()["deploymentMode"], "3p")
        self.assertIn("GitHub Copilot : ON", self.run_switch("status")[1])
        self.assertEqual(self.run_switch("off")[0], 0)
        self.assertEqual(self.settings()["deploymentMode"], "1p")
        self.assertEqual(self.meta()["appliedId"], FOREIGN)

    def test_off_keeps_third_party_mode_that_was_already_on(self):
        self.seed_foreign(mode="3p")
        self.run_switch("on")
        self.run_switch("on")
        self.assertEqual(self.run_switch("off")[0], 0)
        self.assertEqual(self.settings()["deploymentMode"], "3p")

    def test_running_desktop_blocks_but_claude_code_cli_does_not(self):
        self.seed_foreign()
        self.running = [(10, CLI)]
        self.assertEqual(self.run_switch("on")[0], 0)
        before = self.snapshot()
        self.running = [(10, CLI), (20, MSIX)]
        code, output = self.run_switch("off")
        self.assertEqual(code, 1)
        self.assertIn("Quit", output)
        self.assertEqual(self.snapshot(), before)

    def test_dry_run_writes_nothing(self):
        self.seed_foreign()
        before = self.snapshot()
        self.running = [(20, MSIX)]
        code, output = self.run_switch("on", "--dry-run")
        self.assertEqual(code, 0, output)
        self.assertEqual(json.loads(output)["previousSelection"], "Default (" + FOREIGN + ")")
        self.assertEqual(self.snapshot(), before)

    def test_off_keeps_a_later_manual_selection(self):
        self.seed_foreign()
        self.run_switch("on")
        meta = self.meta()
        meta["appliedId"] = FOREIGN
        (self.library / "_meta.json").write_text(json.dumps(meta))
        code, output = self.run_switch("off")
        self.assertEqual(code, 0)
        self.assertIn("already OFF", output)
        self.assertEqual(self.meta(), meta)

    def test_off_when_previous_entry_was_deleted(self):
        self.seed_foreign()
        self.run_switch("on")
        meta = self.meta()
        meta["entries"] = [e for e in meta["entries"] if e["id"] != FOREIGN]
        (self.library / "_meta.json").write_text(json.dumps(meta))
        (self.library / (FOREIGN + ".json")).unlink()
        code, output = self.run_switch("off")
        self.assertEqual(code, 0)
        self.assertIn("no longer exists", output)
        self.assertNotIn("appliedId", self.meta())

    def test_uninstall_removes_library_it_created(self):
        self.assertEqual(self.run_switch("on")[0], 0)
        self.assertEqual(self.run_switch("uninstall")[0], 0)
        self.assertFalse(self.library.exists())

    def test_refuses_managed_policy_and_signed_out_gh(self):
        self.seed_foreign()
        before = self.snapshot()
        self.policy = [r"HKLM\SOFTWARE\Policies\Claude"]
        self.assertEqual(self.run_switch("on")[0], 1)
        self.policy = []
        code, output = self.run_switch("on", gh=self.fake_gh(1))
        self.assertEqual(code, 1)
        self.assertIn("not signed in", output)
        self.assertEqual(self.snapshot(), before)

    def test_test_guard_refuses_real_localappdata(self):
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": os.environ["GHCP_REAL_LOCALAPPDATA"]}):
            with self.assertRaisesRegex(ValueError, "test guard"):
                g.library_path()

    def test_desktop_detection_matches_install_locations_only(self):
        self.running = [(1, MSIX), (2, CLI),
                        (3, r"D:\profile\AppData\Local\AnthropicClaude\app-1.2.3\claude.exe")]
        self.assertEqual(g.desktop_pids(), [1, 3])


if __name__ == "__main__":
    unittest.main()
