"""Tests de Luna TUI (Textual) en mode headless."""
from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from textual.widgets import Button, Input, Static
from unittest import mock

from equipe.settings import Settings
from equipe.store import EquipeStore
from equipe.tui import LunaTUI


class TuiTests(unittest.IsolatedAsyncioTestCase):
    def _app(self, tmp: str, **kw) -> LunaTUI:
        settings = Settings(project_dir=tmp, dry_run=True, memory_enabled=False, git_enabled=False, **kw)
        app = LunaTUI(
            settings=settings, demo=True,
            env_overrides={"TEAM_MEMORY_ENABLED": "false", "TEAM_GIT_ENABLED": "false", "TEAM_CYCLE_PAUSE": "0.05"},
        )
        return app

    async def test_compose_commands_mode_help_chat_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = self._app(tmp)
            async with app.run_test(size=(140, 40)) as pilot:
                await pilot.pause()
                self.assertIsNotNone(app.query_one("#status_header", Static))
                inp = app.query_one("#prompt", Input)
                # Mode
                inp.value = "/mode cockpit"
                await pilot.press("enter")
                await pilot.pause()
                self.assertEqual((Path(tmp) / ".equipe" / "MODE").read_text(encoding="utf-8").strip(), "cockpit")
                self.assertEqual(app.mode, "cockpit")
                # Aide (aucune exception, onglet chat)
                inp.value = "/help"
                await pilot.press("enter")
                await pilot.pause()
                # Chat explicite
                inp.value = "/chat Bonjour coordinateur"
                await pilot.press("enter")
                await pilot.pause()
                store = EquipeStore(tmp)
                self.assertEqual(store.list_chat()[-1]["text"], "Bonjour coordinateur")
                # Changement de projet vers un nouveau répertoire
                new_proj = Path(tmp) / "autre-projet"
                inp.value = f"/project {new_proj}"
                await pilot.press("enter")
                await pilot.pause()
                self.assertEqual(app.project_dir, new_proj.resolve())
                self.assertTrue((new_proj / ".equipe" / "ETAT.md").exists())
                # Commande inconnue → pas de crash
                inp.value = "/inconnu"
                await pilot.press("enter")
                await pilot.pause()

    async def test_launch_demo_mission_from_prompt(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = self._app(tmp)
            async with app.run_test(size=(140, 40)) as pilot:
                await pilot.pause()
                inp = app.query_one("#prompt", Input)
                inp.value = "Démo Luna : construire deux modules et leur test d'intégration"
                await pilot.press("enter")
                store = EquipeStore(tmp)
                deadline = time.time() + 20
                mission = None
                while time.time() < deadline:
                    await pilot.pause(0.25)
                    if store.exists():
                        mission = store.read_etat().get("mission")
                        if mission == "TERMINEE" and app.proc is None:
                            break
                self.assertEqual(mission, "TERMINEE")
                self.assertTrue((Path(tmp) / "src" / "hello.py").exists())
                self.assertTrue((Path(tmp) / "tests" / "test_integration.py").exists())
                # Mode par défaut enregistré dans le projet
                self.assertIn((Path(tmp) / ".equipe" / "MODE").read_text(encoding="utf-8").strip(), ("atelier", "amiral", "cockpit"))

    async def test_github_toggle_and_new_project(self):
        import json

        with tempfile.TemporaryDirectory() as tmp:
            app = self._app(tmp)
            async with app.run_test(size=(140, 40)) as pilot:
                await pilot.pause()
                btn = app.query_one("#github_new", Button)
                self.assertIn("Local", str(btn.label))
                await pilot.click("#github_new")
                await pilot.pause()
                self.assertTrue(app.github_create)
                self.assertIn("GitHub", str(app.query_one("#github_new", Button).label))
                new_proj = Path(tmp) / "projet-github"
                gh_ok = {"ok": True, "url": "https://github.com/data-Twx/projet-github", "private": True,
                         "branch": "main", "pushed": True, "full_name": "data-Twx/projet-github"}
                with mock.patch("equipe.tui.github_tools.create_and_push", return_value=gh_ok) as mk:
                    inp = app.query_one("#prompt", Input)
                    inp.value = f"/project {new_proj}"
                    await pilot.press("enter")
                    await pilot.pause()
                    mk.assert_called_once()
                    args, kwargs = mk.call_args
                    self.assertEqual(Path(args[0]), new_proj.resolve())
                    self.assertTrue(kwargs.get("private"))
                self.assertFalse(app.github_create)
                self.assertIn("Local", str(app.query_one("#github_new", Button).label))
                self.assertFalse((new_proj / "opencode.json").exists())  # GitHub seul n'écrit pas de MCP
                # Échec GitHub : le projet local reste actif
                await pilot.click("#github_new")
                await pilot.pause()
                fail_proj = Path(tmp) / "projet-echec"
                with mock.patch("equipe.tui.github_tools.create_and_push", return_value={"ok": False, "error": "jeton absent"}):
                    inp.value = f"/project {fail_proj}"
                    await pilot.press("enter")
                    await pilot.pause()
                self.assertEqual(app.project_dir, fail_proj.resolve())
                self.assertTrue((fail_proj / ".equipe" / "ETAT.md").exists())
                self.assertFalse(app.github_create)

    async def test_mcp_commands_in_tui(self):
        import json

        with tempfile.TemporaryDirectory() as tmp:
            app = self._app(tmp)
            async with app.run_test(size=(140, 40)) as pilot:
                await pilot.pause()
                inp = app.query_one("#prompt", Input)
                inp.value = "/mcp add demo remote http://127.0.0.1:9999/mcp"
                await pilot.press("enter")
                await pilot.pause()
                cfg = json.loads((Path(tmp) / "opencode.json").read_text(encoding="utf-8"))
                self.assertEqual(cfg["mcp"]["demo"], {"type": "remote", "url": "http://127.0.0.1:9999/mcp", "enabled": True})
                inp.value = "/mcp add outil local /usr/bin/python3 /tmp/serveur.py --opt"
                await pilot.press("enter")
                await pilot.pause()
                cfg = json.loads((Path(tmp) / "opencode.json").read_text(encoding="utf-8"))
                self.assertEqual(cfg["mcp"]["outil"]["command"], ["/usr/bin/python3", "/tmp/serveur.py", "--opt"])
                inp.value = "/mcp add memoire"
                await pilot.press("enter")
                await pilot.pause()
                cfg = json.loads((Path(tmp) / "opencode.json").read_text(encoding="utf-8"))
                self.assertIn("memoire-partagee", cfg["mcp"])
                self.assertEqual(cfg["mcp"]["memoire-partagee"]["type"], "local")
                inp.value = "/mcp remove demo"
                await pilot.press("enter")
                await pilot.pause()
                cfg = json.loads((Path(tmp) / "opencode.json").read_text(encoding="utf-8"))
                self.assertNotIn("demo", cfg["mcp"])
                # /mcp sans argument ouvre l'onglet MCP et affiche modèles (dont memoire-partagee)
                inp.value = "/mcp"
                await pilot.press("enter")
                await pilot.pause()
                from textual.widgets import TabbedContent
                tabs = app.query_one("#tabs", TabbedContent)
                self.assertEqual(tabs.active, "mcp")
                log_text = str(app.query_one("#mcp_log").renderable_text() if hasattr(app.query_one("#mcp_log"), "renderable_text") else "\n".join(str(line.text) for line in app.query_one("#mcp_log").lines))
                self.assertIn("memoire-partagee", log_text)
                self.assertIn("agentswired", log_text)
                # Entrée invalide : pas de crash
                inp.value = "/mcp add mauvais remote pas-une-url"
                await pilot.press("enter")
                await pilot.pause()

    async def test_auto_resume_reopened_project_and_copy(self):
        import json

        with tempfile.TemporaryDirectory() as tmp:
            store = EquipeStore(tmp)
            store.ensure_structure()
            store.write_mission("Reprendre le projet existant")
            store.write_etat({"mission": "BLOQUEE", "phase": "BLOQUEE", "coordinateur": "bloque",
                              "cree_utc": "2026-01-01T00:00:00Z", "maj_utc": "2026-01-01T00:00:00Z"})
            # Un PID mort dans RUN_STATE ne doit pas bloquer la reprise
            store.path("RUN_STATE.json").write_text(json.dumps({"running": True, "pid": 999999}), encoding="utf-8")
            app = self._app(tmp)
            self.assertFalse(app._worker_alive())
            with mock.patch.object(app, "_start_mission") as start:
                async with app.run_test(size=(140, 40)) as pilot:
                    await pilot.pause(0.2)
                    start.assert_called_once_with("", fresh=False)
                    # Copie de l'onglet actif (Chat après /help) et de la sélection
                    inp = app.query_one("#prompt", Input)
                    inp.value = "/help"
                    await pilot.press("enter")
                    await pilot.pause()
                    with mock.patch.object(app, "copy_to_clipboard") as cp:
                        app.action_copy_tab()
                        cp.assert_called_once()
                        copied = cp.call_args[0][0]
                        self.assertIn("Commandes Luna TUI", copied)
                        self.assertIn("Ctrl+Y", copied)
                    with mock.patch.object(app, "copy_to_clipboard") as cp, \
                            mock.patch.object(app.screen, "get_selected_text", return_value="texte sélectionné"):
                        app.action_copy_selection()
                        cp.assert_called_once_with("texte sélectionné")
                    with mock.patch.object(app, "copy_to_clipboard") as cp, \
                            mock.patch.object(app.screen, "get_selected_text", return_value=None):
                        app.action_copy_selection()
                        cp.assert_not_called()
                    # Onglet Flux copiable aussi
                    app.action_show_tab("flow")
                    await pilot.pause()
                    with mock.patch.object(app, "copy_to_clipboard") as cp:
                        app.action_copy_tab()
                        cp.assert_called_once()
                        self.assertIn("coordinateur", cp.call_args[0][0])
                    # Les rafraîchissements ordinaires ne lancent pas git_status hors onglet Git
                    with mock.patch("equipe.tui.git_tools.git_status") as git_mock:
                        app.refresh_state()
                        git_mock.assert_not_called()
                        app.action_show_tab("git")
                        app.refresh_state(force=True)
                        git_mock.assert_called_once()
                    # Onglet Logs : affiche le log du runner et se copie
                    log_file = Path(tmp) / "runner-test.log"
                    log_file.write_text("ligne ok\nERREUR_TEST_LOG_42\n", encoding="utf-8")
                    app.proc_log = log_file
                    app.action_show_tab("logs")
                    app.refresh_state(force=True)
                    await pilot.pause()
                    with mock.patch.object(app, "copy_to_clipboard") as cp:
                        app.action_copy_tab()
                        cp.assert_called_once()
                        copied_log = cp.call_args[0][0]
                        self.assertIn("Logs du runner", copied_log)
                        self.assertIn("ERREUR_TEST_LOG_42", copied_log)
                    # Chat vers coordinateur sur mission non terminée sans runner : enregistre + relance
                    with mock.patch.object(app, "_start_mission") as start_chat:
                        app._send_chat("Message au coordinateur", resume=True)
                        self.assertIn("Message au coordinateur", (Path(tmp) / ".equipe" / "CHAT.jsonl").read_text(encoding="utf-8"))
                        start_chat.assert_called_once_with("", fresh=False)

    async def test_no_auto_resume_when_mission_terminated(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = EquipeStore(tmp)
            store.ensure_structure()
            store.write_mission("Mission déjà finie")
            store.write_etat({"mission": "TERMINEE", "phase": "FIN", "coordinateur": "inactif",
                              "cree_utc": "2026-01-01T00:00:00Z", "maj_utc": "2026-01-01T00:00:00Z"})
            app = self._app(tmp)
            with mock.patch.object(app, "_start_mission") as start:
                async with app.run_test(size=(140, 40)) as pilot:
                    await pilot.pause(0.2)
                    start.assert_not_called()

    async def test_approve_and_reject_commands(self):
        from equipe.store import TaskSheet

        with tempfile.TemporaryDirectory() as tmp:
            store = EquipeStore(tmp)
            store.ensure_structure()
            store.write_task(TaskSheet(id="T-0001", titre="Test approbation", statut="review", assigne_a="agentCodage1",
                                       fichiers_autorises=["README.md"], test_commande="true", objectif="test"))
            store.write_runtime("T-0001", {"test": {"commande": "true", "code": 0, "ok": True, "sortie": ""}})
            app = self._app(tmp)
            async with app.run_test(size=(140, 40)) as pilot:
                await pilot.pause()
                inp = app.query_one("#prompt", Input)
                inp.value = "/approve T-0001 OK humain"
                await pilot.press("enter")
                await pilot.pause()
                rt = store.read_runtime("T-0001")
                self.assertEqual(rt["approbation"]["decision"], "acceptee")
                self.assertEqual(rt["approbation"]["commentaire"], "OK humain")
                self.assertEqual(store.list_chat()[-1]["from"], "humain")
                self.assertIn("Validation T-0001", store.list_chat()[-1]["text"])
                inp.value = "/reject T-0001 pas conforme"
                await pilot.press("enter")
                await pilot.pause()
                rt = store.read_runtime("T-0001")
                self.assertEqual(rt["approbation"]["decision"], "refusee")
                self.assertEqual(rt["approbation"]["commentaire"], "pas conforme")

    async def test_git_commands_in_tui(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = self._app(tmp)
            async with app.run_test(size=(140, 40)) as pilot:
                await pilot.pause()
                inp = app.query_one("#prompt", Input)
                inp.value = "/git init"
                await pilot.press("enter")
                await pilot.pause(0.3)
                self.assertTrue((Path(tmp) / ".git").exists())
                (Path(tmp) / "f.txt").write_text("salut\n", encoding="utf-8")
                inp.value = "/git commit premier commit"
                await pilot.press("enter")
                await pilot.pause(0.3)
                import subprocess
                log = subprocess.run(["git", "log", "--oneline"], cwd=tmp, capture_output=True, text=True).stdout
                self.assertIn("premier commit", log)
                inp.value = "/git diff"
                await pilot.press("enter")
                await pilot.pause(0.2)


if __name__ == "__main__":
    unittest.main()
