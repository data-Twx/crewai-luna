"""Tests des modes interactifs : Git auto du runner, chat humain/coordinateur, pause coopérative, API dashboard."""
from __future__ import annotations

import json
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

from unittest import mock

from equipe import git_tools
from equipe.dashboard import create_app
from equipe.prompts import coordinator_description
from equipe.runner import TeamRunner
from equipe.schemas import CoordinatorDecision
from equipe.settings import Settings
from equipe.store import EquipeStore, TaskSheet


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

    def test_mode_cockpit_git_manual_no_auto_commits(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = Settings(project_dir=tmp, dry_run=True, max_cycles=12, cycle_pause=0,
                                memory_enabled=False, git_enabled=True, mode="cockpit")
            code = TeamRunner(settings, EquipeStore(tmp), demo=True).run(
                mission="Démo Luna : construire deux modules et leur test d'intégration", fresh=True)
            self.assertEqual(code, 0)
            gs = git_tools.git_status(Path(tmp))
            self.assertTrue(gs["is_repo"])
            self.assertEqual(gs["branch"], "main")
            self.assertEqual(gs["commits"], [])
            self.assertFalse(gs["clean"])
            events = [j for j in EquipeStore(tmp).read_journal()]
            self.assertTrue(any("Git manuel" in j["detail"] or "Git manuel" in (j.get("event") or "") for j in events) or any(j["event"] == "git" for j in events))

    def test_mode_amiral_requires_human_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = Settings(project_dir=tmp, dry_run=True, max_cycles=16, cycle_pause=0.25,
                                memory_enabled=False, git_enabled=False, mode="amiral")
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
            approved: list[str] = []
            deadline = time.time() + 25
            while time.time() < deadline and th.is_alive():
                time.sleep(0.05)
                for t in store.list_tasks():
                    if t.statut != "review":
                        continue
                    rt = store.read_runtime(t.id)
                    if rt.get("en_attente_approbation") and not rt.get("approbation") and t.id not in approved:
                        rt["approbation"] = {"decision": "acceptee", "commentaire": "OK humain", "utc": "2026-01-01T00:00:00Z"}
                        store.write_runtime(t.id, rt)
                        approved.append(t.id)
                rs_path = Path(tmp) / ".equipe" / "RUN_STATE.json"
                if rs_path.exists():
                    try:
                        rs = json.loads(rs_path.read_text(encoding="utf-8"))
                        if not rs.get("running"):
                            break
                    except Exception:
                        pass
            th.join(timeout=10)
            self.assertFalse(th.is_alive(), "le runner aurait dû terminer après validations")
            self.assertEqual(result.get("code"), 0, result)
            self.assertEqual(len(approved), 3, approved)
            self.assertEqual(store.read_etat()["mission"], "TERMINEE")
            self.assertTrue(all(t.statut == "done" for t in store.list_tasks()))
            events = [j["event"] for j in store.read_journal()]
            self.assertIn("approbation-attente", events)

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
                # Modes d'équipe : cockpit / atelier / amiral
                self.assertEqual(client.post("/api/mode", json={"mode": "inconnu"}).status_code, 400)
                r = client.post("/api/mode", json={"mode": "cockpit"})
                self.assertTrue(r.json()["ok"], r.text)
                st = client.get("/api/state").json()
                self.assertEqual(st["settings"]["mode"], "cockpit")
                self.assertFalse(st["settings"]["git_auto_branche"])
                r = client.post("/api/mode", json={"mode": "amiral"})
                self.assertTrue(r.json()["ok"], r.text)
                st = client.get("/api/state").json()
                self.assertEqual(st["settings"]["mode"], "amiral")
                self.assertTrue(st["settings"]["validation_humaine"])
                self.assertEqual((Path(tmp) / ".equipe" / "MODE").read_text(encoding="utf-8").strip(), "amiral")
                # Validation humaine d'une tâche en revue
                store = EquipeStore(tmp)
                store.ensure_structure()
                task = TaskSheet(id="T-0001", titre="Test approbation", statut="review", assigne_a="agentCodage1",
                                 fichiers_autorises=["README.md"], test_commande="true", objectif="test")
                store.write_task(task)
                store.write_runtime("T-0001", {"test": {"commande": "true", "code": 0, "ok": True, "sortie": ""}})
                self.assertEqual(client.post("/api/tasks/T-9999/approval", json={"decision": "acceptee"}).status_code, 404)
                r = client.post("/api/tasks/T-0001/approval", json={"decision": "acceptee", "commentaire": "OK humain"})
                self.assertTrue(r.json()["ok"], r.text)
                st = client.get("/api/state").json()
                tstate = next(t for t in st["tasks"] if t["id"] == "T-0001")
                self.assertEqual(tstate["approbation"]["decision"], "acceptee")
                self.assertEqual(tstate["approbation"]["commentaire"], "OK humain")

    def test_mcp_api_and_github_project_creation(self):
        from fastapi.testclient import TestClient

        with tempfile.TemporaryDirectory() as base, tempfile.TemporaryDirectory() as other:
            settings = Settings(project_dir=base, dry_run=True, memory_enabled=False, git_enabled=False)
            app = create_app(settings)
            with TestClient(app) as client:
                # Statut GitHub (sans réseau)
                r = client.get("/api/github/status", params={"probe": "false"})
                self.assertEqual(r.status_code, 200)
                self.assertIn("configured", r.json())
                # MCP : liste initiale vide + modèles disponibles
                r = client.get("/api/mcp")
                self.assertTrue(r.json()["ok"], r.text)
                self.assertEqual(r.json()["servers"], [])
                self.assertIn("agentswired", [d["name"] for d in r.json()["defaults"]])
                # Ajout remote + local
                r = client.post("/api/mcp", json={"name": "demo", "type": "remote", "url": "http://127.0.0.1:10240/mcp"})
                self.assertTrue(r.json()["ok"], r.text)
                r = client.post("/api/mcp", json={"name": "outil", "type": "local", "command": "/usr/bin/python3 /tmp/serveur.py --mode test"})
                self.assertTrue(r.json()["ok"], r.text)
                cfg = json.loads((Path(base) / "opencode.json").read_text(encoding="utf-8"))
                self.assertIn("demo", cfg["mcp"])
                self.assertEqual(cfg["mcp"]["outil"]["command"], ["/usr/bin/python3", "/tmp/serveur.py", "--mode", "test"])
                # Modèle prêt + erreurs
                r = client.post("/api/mcp", json={"default": "agentswired"})
                self.assertTrue(r.json()["ok"], r.text)
                self.assertEqual(client.post("/api/mcp", json={"name": "x", "type": "remote", "url": "pas-une-url"}).status_code, 400)
                self.assertEqual(client.post("/api/mcp", json={"default": "inconnu"}).status_code, 400)
                # Suppression
                r = client.delete("/api/mcp/demo")
                self.assertTrue(r.json()["ok"], r.text)
                self.assertNotIn("demo", [s["name"] for s in client.get("/api/mcp").json()["servers"]])
                # Création d'un nouveau projet + GitHub (mock API/push)
                new_proj = Path(base) / "projet-github"
                github_ok = {"ok": True, "url": "https://github.com/data-Twx/projet-github", "private": True,
                             "full_name": "data-Twx/projet-github", "branch": "main", "pushed": True}
                with mock.patch("equipe.dashboard.github_tools.create_and_push", return_value=github_ok) as mk:
                    r = client.post("/api/project/select", json={"path": str(new_proj), "create": True,
                                                                 "github": True, "github_private": True})
                    self.assertEqual(r.status_code, 200, r.text)
                    data = r.json()
                    self.assertTrue(data["created"])
                    self.assertEqual(data["github"]["url"], "https://github.com/data-Twx/projet-github")
                    mk.assert_called_once()
                    call_args, call_kwargs = mk.call_args
                    self.assertEqual(Path(call_args[0]), new_proj.resolve())
                    self.assertTrue(call_kwargs.get("private"))
                self.assertEqual(Path(client.get("/api/state").json()["project_dir"]), new_proj.resolve())
                # Un dossier existant sélectionné sans création n'appelle jamais GitHub
                existing = Path(other) / "existant"
                existing.mkdir()
                with mock.patch("equipe.dashboard.github_tools.create_and_push") as mk2:
                    r = client.post("/api/project/select", json={"path": str(existing), "create": False, "github": True})
                    self.assertEqual(r.status_code, 200, r.text)
                    self.assertNotIn("github", r.json())
                    mk2.assert_not_called()
                # Échec GitHub : le projet local reste créé et sélectionné
                fail_proj = Path(base) / "projet-echec"
                with mock.patch("equipe.dashboard.github_tools.create_and_push",
                                return_value={"ok": False, "error": "jeton manquant"}):
                    r = client.post("/api/project/select", json={"path": str(fail_proj), "create": True, "github": True})
                    self.assertEqual(r.status_code, 200, r.text)
                    self.assertTrue(r.json()["selected"])
                    self.assertFalse(r.json()["github"]["ok"])
                    self.assertTrue(fail_proj.is_dir())


if __name__ == "__main__":
    unittest.main()
