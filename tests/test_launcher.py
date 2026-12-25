"""Test du lanceur `crewai` (commande globale → Luna TUI)."""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class LauncherTests(unittest.TestCase):
    def test_crewai_launcher_help(self):
        wrapper = ROOT / "crewai"
        self.assertTrue(wrapper.exists(), "lanceur crewai manquant")
        if not (ROOT / ".venv" / "bin" / "python").exists():
            self.skipTest("venv projet absent (bash install.sh non exécuté)")
        with tempfile.TemporaryDirectory() as tmp:
            res = subprocess.run([str(wrapper), "--help"], cwd=tmp, capture_output=True, text=True, timeout=40)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("--demo", res.stdout)
            self.assertIn("--project", res.stdout)

    def test_crewai_launcher_routes_subcommands(self):
        wrapper = ROOT / "crewai"
        if not (ROOT / ".venv" / "bin" / "python").exists():
            self.skipTest("venv projet absent")
        # `crewai dashboard --help` doit router vers main.py dashboard (pas tui)
        with tempfile.TemporaryDirectory() as tmp:
            res = subprocess.run([str(wrapper), "dashboard", "--help"], cwd=tmp, capture_output=True, text=True, timeout=40)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("dashboard", res.stdout.lower())
            res_key = subprocess.run([str(wrapper), "set-key", "--help"], cwd=tmp, capture_output=True, text=True, timeout=40)
            self.assertEqual(res_key.returncode, 0, res_key.stderr)
            self.assertIn("--from-env", res_key.stdout)


if __name__ == "__main__":
    unittest.main()
