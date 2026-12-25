"""Tests d'intégration de la mémoire partagée dans le runner CrewAI."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from equipe.memory_store import MemoryStore
from equipe.runner import TeamRunner
from equipe.schemas import CoordinatorDecision, MemoryNote
from equipe.settings import Settings
from equipe.store import EquipeStore


class MemoryIntegrationTests(unittest.TestCase):
    def test_demo_run_saves_mission_summary_and_reloads_context(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as dbtmp:
            db = Path(dbtmp) / "memoire.db"
            project = Path(tmp).resolve()
            settings = Settings(project_dir=tmp, dry_run=True, max_cycles=12, cycle_pause=0,
                                memory_enabled=True, memory_db=db, git_enabled=False)
            runner = TeamRunner(settings, EquipeStore(tmp), demo=True)
            code = runner.run(mission="Démo Luna : construire deux modules et leur test d'intégration", fresh=True)
            self.assertEqual(code, 0)
            self.assertTrue(db.exists())
            ms = MemoryStore(db)
            entries = ms.recent(limit=20, project=str(project))
            missions = [e for e in entries if e["kind"] == "mission"]
            self.assertEqual(len(missions), 1)
            content = missions[0]["content"]
            self.assertIn("Démo Luna", content)
            self.assertIn("src/hello.py", content)
            self.assertIn("tests/test_integration.py", content)
            self.assertIn("Tests OK : 3/3", content)
            report = (Path(tmp) / ".equipe" / "RAPPORT_FINAL.md").read_text(encoding="utf-8")
            self.assertIn("## Mémoire partagée", report)
            self.assertIn(missions[0]["ref"], report)
            # Un autre projet ne voit pas cette mémoire (portée projet)
            self.assertEqual(ms.recent(limit=10, project="/autre/projet"), [])
            # Une nouvelle session sur le même projet retrouve le contexte mémoire
            settings2 = Settings(project_dir=tmp, dry_run=True, max_cycles=2, cycle_pause=0,
                                 memory_enabled=True, memory_db=db, git_enabled=False)
            runner2 = TeamRunner(settings2, EquipeStore(tmp), demo=True)
            block = runner2.load_memory_context()
            self.assertIn("Mémoire partagée", block)
            self.assertIn(missions[0]["ref"], block)

    def test_coordinator_memory_notes_saved_and_secrets_rejected(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as dbtmp:
            db = Path(dbtmp) / "memoire.db"
            store = EquipeStore(tmp)
            store.write_mission("Mission de test mémoire")
            store.write_etat({"mission": "EN_COURS", "phase": "EXECUTION", "objectif_court": "test", "maj_utc": "2026-01-01T00:00:00Z"})
            settings = Settings(project_dir=tmp, dry_run=True, max_cycles=3, cycle_pause=0,
                                memory_enabled=True, memory_db=db, git_enabled=False)
            runner = TeamRunner(settings, store, demo=True)
            decision = CoordinatorDecision(memoires=[
                MemoryNote(content="Convention : les tests utilisent unittest sans dépendance externe.",
                           summary="Tests unittest", tags=["tests", "convention"], kind="convention", importance=4),
                MemoryNote(content="token " + "sk-" + "a1B2" * 8, kind="note"),
            ])
            runner.apply_coordinator_decision(decision)
            entries = MemoryStore(db).recent(limit=10, project=str(Path(tmp).resolve()))
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0]["kind"], "convention")
            self.assertEqual(entries[0]["tags"], ["tests", "convention"])
            self.assertEqual(entries[0]["importance"], 4)
            events = [j["event"] for j in store.read_journal()]
            self.assertIn("memoire", events)
            self.assertIn("memoire-refusee", events)
            self.assertEqual(runner.state.memory_last_ref, entries[0]["ref"])

    def test_memory_disabled_creates_no_database(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as dbtmp:
            db = Path(dbtmp) / "ne-doit-pas-exister.db"
            settings = Settings(project_dir=tmp, dry_run=True, max_cycles=12, cycle_pause=0,
                                memory_enabled=False, memory_db=db, git_enabled=False)
            code = TeamRunner(settings, EquipeStore(tmp), demo=True).run(
                mission="Démo Luna : construire deux modules et leur test d'intégration", fresh=True)
            self.assertEqual(code, 0)
            self.assertFalse(db.exists())


if __name__ == "__main__":
    unittest.main()
