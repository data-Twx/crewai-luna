"""Tests des modes interactifs : Git auto du runner, chat humain/coordinateur, pause coopérative, API dashboard."""
from __future__ import annotations

import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

from equipe import git_tools
from equipe.dashboard import create_app
from equipe.prompts import coordinator_description
from equipe.runner import TeamRunner
from equipe.schemas import CoordinatorDecision
from equipe.settings import Settings
from equipe.store import EquipeStore


class RunnerModesTests(unittest.TestCase):
    def test_git_auto_branch_and_commits_per_task(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = Settings(project_dir=tmp, dry_run=True, max_cycles=12, cycle_pause=0,
                                memory_enabled=False, git_enabled=True, git_auto_branch=True, git_auto_commit=True)
            code = TeamRunner(settings, EquipeStore(tmp), demo=True).run(
                mission="Démo Luna : construire deux modules et leur test d'intégration", fresh=True)
            self.assertEqual(code, 0)
            gs = git_tools.git_status(Path(tmp))
            self.assertTrue(gs["is_repo"])
            self.assertTrue(gs["branch"].startswith("mission/"), gs["branch"])
            subjects = [c["subject"] for c in gs["commits"]]
            self.assertGreaterEqual(len(subjects), 3)
            self.assertTrue(any(s.startswith("T-0001") for s in subjects), subjects)
            self.assertTrue(any(s.startswith("T-0002") for s in subjects), subjects)
            tracked = subprocess.run(["git", "ls-files"], cwd=tmp, capture_output=True, text=True).stdout
            self.assertIn("src/hello.py", tracked)
            self.assertIn("tests/test_integration.py", tracked)
            self.assertNotIn(".equipe", tracked)
            self.assertTrue(gs["clean"])
            events = [j["event"] for j in EquipeStore(tmp).read_journal()]
            self.assertIn("git", events)
            self.assertIn("git-commit", events)
            report = (Path(tmp) / ".equipe" / "RAPPORT_FINAL.md").read_text(encoding="utf-8")
            self.assertIn("## Git", report)

    def test_chat_prompt_reply_and_seen(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = EquipeStore(tmp)
            store.write_mission("Mission chat test")
            store.write_etat({"mission": "EN_COURS", "phase": "EXECUTION", "objectif_court": "chat", "maj_utc": "2026-01-01T00:00:00Z"})
            settings = Settings(project_dir=tmp, dry_run=True, max_cycles=2, cycle_pause=0,
                                memory_enabled=False, git_enabled=False)
            runner = TeamRunner(settings, store, demo=True)
            store.add_chat("humain", "Utilise pytest plutôt qu'unittest.")
            pending, total = store.pending_human_chat()
            self.assertEqual(len(pending), 1)
            self.assertEqual(total, 1)
            consignes, total2 = runner._consignes_en_attente()
            self.assertIn("pytest", consignes)
            self.assertEqual(total2, 1)
            desc = coordinator_description(store, settings, 0, consignes_humaines=consignes)
            self.assertIn("CONSIGNES HUMAINES PRIORITAIRES", desc)
            self.assertIn("pytest", desc)
            # Le coordinateur répond dans le chat
            runner.apply_coordinator_decision(CoordinatorDecision(reponse_humain="Bien reçu : pytest sera utilisé."))
            chat = store.list_chat()
            self.assertEqual(chat[-1]["from"], "coordinateur")
            self.assertIn("pytest", chat[-1]["text"])
            store.mark_human_chat_seen(total)
            pending2, _ = store.pending_human_chat()
            self.assertEqual(pending2, [])

    def test_pause_resume_while_running(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = Settings(project_dir=tmp, dry_run=True, max_cycles=12, cycle_pause=0.4,
                                memory_enabled=False, git_enabled=False)
            store = EquipeStore(tmp)
            runner = TeamRunner(settings, store, demo=True)
            result = {}

            def target():
                try:
                    result["code"] = runner.run(mission="Démo Luna : construire deux modules et leur test d'intégration", fresh=True)
                except Exception as exc:  # pragma: no cover
                    result["error"] = f"{type(exc).__name__}: {exc}"

            th = threading.Thread(target=target, daemon=True)
            th.start()
            # Attendre le démarrage puis demander la pause
            deadline = time.time() + 6
            while time.time() < deadline:
                rs_path = Path(tmp) / ".equipe" / "RUN_STATE.json"
                if rs_path.exists():
                    break
                time.sleep(0.05)
            (Path(tmp) / ".equipe" / "PAUSE").write_text("test", encoding="utf-8")
            paused = False
            deadline = time.time() + 8
            while time.time() < deadline and th.is_alive():
                time.sleep(0.05)
                try:
                    import json
                    rs = json.loads((Path(tmp) / ".equipe" / "RUN_STATE.json").read_text(encoding="utf-8"))
                    if rs.get("paused"):
                        paused = True
                        break
                except Exception:
                    pass
            self.assertTrue(paused, "le runner aurait dû passer en pause")
            # Consigne humaine déposée pendant la pause
            store.add_chat("humain", "Consigne pendant la pause : garde le style simple.")
            (Path(tmp) / ".equipe" / "PAUSE").unlink()
            th.join(timeout=20)
            self.assertFalse(th.is_alive(), "le runner aurait dû reprendre et terminer")
            self.assertEqual(result.get("code"), 0, result)
            store = EquipeStore(tmp)
            self.assertEqual(store.read_etat()["mission"], "TERMINEE")
            events = [j["event"] for j in store.read_journal()]
            self.assertIn("pause", events)
            self.assertIn("reprise", events)
            chat = store.list_chat()
            self.assertTrue(any(c["from"] == "humain" and "Consigne pendant la pause" in c["text"] for c in chat))


class DashboardModesApiTests(unittest.TestCase):
    def test_git_chat_shell_endpoints(self):
        from fastapi.testclient import TestClient

        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "README.md").write_text("# Projet\n", encoding="utf-8")
            settings = Settings(project_dir=tmp, dry_run=True, memory_enabled=False, git_enabled=False)
            app = create_app(settings)
            with TestClient(app) as client:
                # Shell page séparée
                r = client.get("/shell")
                self.assertEqual(r.status_code, 200)
                self.assertIn("Luna Shell", r.text)
                # Git : hors dépôt → init → commit
                g = client.get("/api/git").json()
                self.assertFalse(g["is_repo"])
                r = client.post("/api/git/init", json={"initial_commit": True})
                self.assertTrue(r.json()["ok"], r.text)
                g = client.get("/api/git").json()
                self.assertTrue(g["is_repo"])
                self.assertTrue(g["commits"])
                (Path(tmp) / "notes.txt").write_text("salut\n", encoding="utf-8")
                r = client.post("/api/git/commit", json={"message": "Ajout notes"})
                self.assertTrue(r.json()["ok"], r.text)
                r = client.post("/api/git/branch", json={"name": "feature/ui"})
                self.assertTrue(r.json()["ok"], r.text)
                self.assertEqual(client.get("/api/git").json()["branch"], "feature/ui")
                r = client.post("/api/git/checkout", json={"branch": "main"})
                self.assertTrue(r.json()["ok"], r.text)
                d = client.get("/api/git/diff").json()
                self.assertTrue(d["ok"])
                # Push sans confirmation → 400 ; confirmé sans remote → ok=false lisible
                self.assertEqual(client.post("/api/git/push", json={}).status_code, 400)
                push = client.post("/api/git/push", json={"confirm": True}).json()
                self.assertFalse(push["ok"])
                self.assertIn("absent", push["output"])
                # Révert sans HEAD sûr : juste vérifier l'endpoint répond un JSON
                rev = client.post("/api/git/revert-last").json()
                self.assertIn("ok", rev)
                # Chat humain
                r = client.post("/api/chat", json={"message": "Applique pytest partout."})
                self.assertTrue(r.json()["ok"])
                state = client.get("/api/state").json()
                self.assertEqual(state["chat"][-1]["from"], "humain")
                self.assertIn("pytest", state["chat"][-1]["text"])
                self.assertIn("paused", state)
                # Pause sans mission en cours → 409 propre
                r = client.post("/api/run/pause")
                self.assertEqual(r.status_code, 409)


if __name__ == "__main__":
    unittest.main()
