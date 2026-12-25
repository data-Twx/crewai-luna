"""Tests du dashboard FastAPI (état, page, lancement géré en mode démo)."""
from __future__ import annotations

import asyncio
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from equipe.dashboard import _wait_for_websocket_tasks, create_app, editor_target
from equipe.runner import TeamRunner
from equipe.settings import Settings
from equipe.store import EquipeStore


class DashboardTests(unittest.TestCase):
    def _run_demo(self, tmp: str) -> Settings:
        settings = Settings(project_dir=tmp, dry_run=True, max_cycles=12, cycle_pause=0, memory_enabled=False, git_enabled=False)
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
            self.assertIn('id="modeToggle"', home.text)
            self.assertNotIn('value="cockpit"', home.text)
            self.assertNotIn('value="atelier"', home.text)
            self.assertNotIn('value="amiral"', home.text)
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

    def test_dashboard_mode_toggle_local_github(self):
        from fastapi.testclient import TestClient

        with tempfile.TemporaryDirectory() as tmp:
            app = create_app(Settings(project_dir=tmp, memory_enabled=False, git_enabled=False))
            with TestClient(app) as client:
                state = client.get("/api/state").json()
                self.assertEqual(state["settings"]["mode"], "local")
                github = client.post("/api/mode", json={"mode": "github"})
                self.assertEqual(github.status_code, 200, github.text)
                self.assertEqual(github.json()["mode"], "github")
                self.assertTrue(client.get("/api/state").json()["settings"]["git_actif"])
                local = client.post("/api/mode", json={"mode": "local"})
                self.assertEqual(local.status_code, 200, local.text)
                self.assertEqual(client.get("/api/state").json()["settings"]["mode"], "local")
                self.assertEqual(client.post("/api/mode", json={"mode": "atelier"}).status_code, 400)

    def test_files_api_readonly_guards_and_vendor_assets(self):
        from fastapi.testclient import TestClient

        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "src").mkdir()
            Path(tmp, "src", "hello.py").write_text("def hello():\n    return 'salut'\n", encoding="utf-8")
            Path(tmp, "notes.txt").write_text("bonjour nano\n", encoding="utf-8")
            Path(tmp, ".equipe").mkdir()
            Path(tmp, ".equipe", "ETAT.md").write_text("secret de coordination", encoding="utf-8")
            settings = Settings(project_dir=tmp, dry_run=True, memory_enabled=False, git_enabled=False)
            app = create_app(settings)
            client = TestClient(app)
            # Liste des fichiers : le dossier .equipe est exclu
            r = client.get("/api/files")
            self.assertEqual(r.status_code, 200)
            data = r.json()
            paths = [f["path"] for f in data["files"]]
            self.assertIn("src/hello.py", paths)
            self.assertIn("notes.txt", paths)
            self.assertNotIn(".equipe/ETAT.md", paths)
            self.assertTrue(data["nano_disponible"])
            # Lecture d'un fichier + gardes de chemin
            r = client.get("/api/file", params={"path": "src/hello.py"})
            self.assertEqual(r.status_code, 200)
            self.assertIn("return 'salut'", r.json()["content"])
            self.assertEqual(client.get("/api/file", params={"path": ".equipe/ETAT.md"}).status_code, 400)
            self.assertEqual(client.get("/api/file", params={"path": "../secret.txt"}).status_code, 400)
            self.assertEqual(client.get("/api/file", params={"path": "inconnu.txt"}).status_code, 404)
            # Gardes de l'éditeur intégré (lecture seule)
            with self.assertRaises(ValueError):
                editor_target(Path(tmp), ".equipe/ETAT.md")
            with self.assertRaises(ValueError):
                editor_target(Path(tmp), "../evasion.txt")
            with self.assertRaises(ValueError):
                editor_target(Path(tmp), "src")
            target, rel = editor_target(Path(tmp), "src/hello.py")
            self.assertEqual(rel, "src/hello.py")
            self.assertEqual(target.name, "hello.py")
            # Assets xterm.js servis localement (aucun CDN externe)
            for asset in ("/vendor/xterm.js", "/vendor/xterm.css", "/vendor/addon-fit.js"):
                resp = client.get(asset)
                self.assertEqual(resp.status_code, 200, asset)
                self.assertGreater(len(resp.content), 500)

    def test_start_managed_demo_run(self):
        from fastapi.testclient import TestClient

        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"TEAM_MEMORY_ENABLED": "false", "TEAM_GIT_ENABLED": "false"}, clear=False):
            settings = Settings(project_dir=tmp, dry_run=True, max_cycles=12, cycle_pause=0, dashboard_host="127.0.0.1", dashboard_port=0, memory_enabled=False, git_enabled=False)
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

    def test_browse_select_create_project_and_run_elsewhere(self):
        from fastapi.testclient import TestClient

        with tempfile.TemporaryDirectory() as base_tmp, tempfile.TemporaryDirectory() as elsewhere_tmp, \
                mock.patch.dict(os.environ, {"TEAM_MEMORY_ENABLED": "false", "TEAM_GIT_ENABLED": "false", "MEMOIRE_DB": str(Path(elsewhere_tmp) / "test-memoire.db")}, clear=False):
            base = Path(base_tmp)
            (base / "projet-existant").mkdir()
            (base / "projet-existant" / "README.md").write_text("x", encoding="utf-8")
            settings = Settings(project_dir=base, dry_run=True, max_cycles=12, cycle_pause=0, memory_enabled=False, git_enabled=False)
            app = create_app(settings)
            with TestClient(app) as client:
                # Parcourir un répertoire arbitraire
                r = client.get("/api/projects/browse", params={"path": str(base)})
                self.assertEqual(r.status_code, 200, r.text)
                data = r.json()
                self.assertEqual(data["path"], str(base.resolve()))
                self.assertIn("projet-existant", [d["name"] for d in data["dirs"]])
                # Créer un nouveau répertoire imbriqué et le sélectionner
                new_path = base / "mes-projets" / "calculatrice"
                r = client.post("/api/project/select", json={"path": str(new_path), "create": True})
                self.assertEqual(r.status_code, 200, r.text)
                self.assertTrue(r.json()["created"])
                self.assertTrue(new_path.is_dir())
                self.assertTrue((new_path / ".equipe" / "ETAT.md").exists())
                state = client.get("/api/state").json()
                self.assertEqual(Path(state["project_dir"]), new_path.resolve())
                self.assertTrue(state["project_exists"])
                # Un fichier ne peut pas être sélectionné comme répertoire de projet
                bad = client.post("/api/project/select", json={"path": str(base / "projet-existant" / "README.md"), "create": False})
                self.assertEqual(bad.status_code, 400)
                # Lancer une mission dans un autre répertoire créé à la volée
                target = Path(elsewhere_tmp) / "ailleurs" / "demo"
                r = client.post("/api/run/start", json={
                    "mission": "Démo Luna : construire deux modules et leur test d'intégration",
                    "fresh": True, "demo": True, "project_dir": str(target), "create_project": True,
                })
                self.assertEqual(r.status_code, 200, r.text)
                self.assertEqual(Path(r.json()["project_dir"]), target.resolve())
                deadline = time.time() + 25
                mission = None
                while time.time() < deadline:
                    time.sleep(0.3)
                    st = client.get("/api/state").json()
                    mission = st["etat"].get("mission")
                    if mission == "TERMINEE" and st["counts"].get("done", 0) == 3:
                        break
                self.assertEqual(mission, "TERMINEE")
                self.assertTrue((target / "src" / "hello.py").exists())
                self.assertEqual(Path(client.get("/api/state").json()["project_dir"]), target.resolve())


class DashboardWebSocketCleanupTests(unittest.IsolatedAsyncioTestCase):
    async def test_pending_websocket_task_cancellation_is_consumed(self):
        async def completed():
            return None

        async def blocked():
            await asyncio.Event().wait()

        sender = asyncio.create_task(completed())
        receiver = asyncio.create_task(blocked())
        await _wait_for_websocket_tasks(sender, receiver)
        self.assertTrue(sender.done())
        self.assertTrue(receiver.cancelled())


if __name__ == "__main__":
    unittest.main()
