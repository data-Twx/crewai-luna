"""Tests du dashboard FastAPI (état, page, lancement géré en mode démo)."""
from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from equipe.dashboard import create_app
from equipe.runner import TeamRunner
from equipe.settings import Settings
from equipe.store import EquipeStore


class DashboardTests(unittest.TestCase):
    def _run_demo(self, tmp: str) -> Settings:
        settings = Settings(project_dir=tmp, dry_run=True, max_cycles=12, cycle_pause=0)
        code = TeamRunner(settings, EquipeStore(tmp), demo=True).run(
            mission="Démo Luna : construire deux modules et leur test d'intégration", fresh=True
        )
        self.assertEqual(code, 0)
        return settings

    def test_state_and_page(self):
        from fastapi.testclient import TestClient

        with tempfile.TemporaryDirectory() as tmp:
            settings = self._run_demo(tmp)
            app = create_app(settings)
            client = TestClient(app)
            home = client.get("/")
            self.assertEqual(home.status_code, 200)
            self.assertIn("Luna Command Center", home.text)
            state = client.get("/api/state").json()
            self.assertEqual(state["etat"]["mission"], "TERMINEE")
            self.assertEqual(state["counts"]["done"], 3)
            self.assertEqual(len(state["tasks"]), 3)
            self.assertEqual(state["progress"], 100)
            self.assertEqual(len(state["agents"]), 3)
            self.assertEqual(state["settings"]["model"], "gpt-6-luna")
            status = client.get("/api/run/status")
            self.assertEqual(status.status_code, 200)
            health = client.get("/api/health").json()
            self.assertEqual(health["status"], "ok")

    def test_start_managed_demo_run(self):
        from fastapi.testclient import TestClient

        with tempfile.TemporaryDirectory() as tmp:
            settings = Settings(project_dir=tmp, dry_run=True, max_cycles=12, cycle_pause=0, dashboard_host="127.0.0.1", dashboard_port=0)
            app = create_app(settings)
            with TestClient(app) as client:
                resp = client.post("/api/run/start", json={"mission": "Démo Luna : construire deux modules et leur test d'intégration", "fresh": True, "demo": True})
                self.assertEqual(resp.status_code, 200, resp.text)
                self.assertTrue(resp.json()["started"])
                deadline = time.time() + 25
                mission = None
                while time.time() < deadline:
                    time.sleep(0.3)
                    state = client.get("/api/state").json()
                    mission = state["etat"].get("mission")
                    if mission == "TERMINEE" and state["counts"].get("done", 0) == 3:
                        break
                self.assertEqual(mission, "TERMINEE")
                log_txt = ""
                status = {}
                deadline_log = time.time() + 8
                while time.time() < deadline_log:
                    status = client.get("/api/run/status").json()
                    log_txt = status.get("log_tail", "")
                    if "Mission:" in log_txt:
                        break
                    time.sleep(0.2)
                self.assertTrue(status["managed"]["running"] or status["managed"]["returncode"] == 0)
                self.assertIn("Mission:", log_txt)


if __name__ == "__main__":
    unittest.main()
