"""Test d'intégration réel : CrewAI + LangChain contre un faux endpoint compatible OpenAI."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from equipe.llm import langchain_preflight
from equipe.runner import TeamRunner
from equipe.settings import Settings
from equipe.store import EquipeStore
from tests.fake_llm_server import FakeLLMServer


class CrewAIEndToEndTests(unittest.TestCase):
    def test_langchain_preflight_and_crewai_run(self):
        try:
            import crewai  # noqa: F401
            import langchain_openai  # noqa: F401
        except Exception as exc:  # pragma: no cover
            self.skipTest(f"dépendances CrewAI/LangChain absentes : {exc}")

        with FakeLLMServer() as server, tempfile.TemporaryDirectory() as tmp:
            settings = Settings(
                project_dir=tmp, model="gpt-6-luna", provider="openai",
                base_url=server.base_url, api_key="", temperature=0, max_tokens=1024,
                max_retries=0, max_cycles=6, cycle_pause=0, memory_enabled=False, git_enabled=False,
            )
            self.assertEqual(langchain_preflight(settings), "OK")
            runner = TeamRunner(settings, EquipeStore(tmp), demo=False)
            code = runner.run(mission="Créer hello.txt et luna.txt avec leurs vérifications", fresh=True)
            self.assertEqual(code, 0)
            store = EquipeStore(tmp)
            self.assertEqual(store.read_etat()["mission"], "TERMINEE")
            self.assertEqual((Path(tmp) / "hello.txt").read_text(encoding="utf-8").strip(), "hello luna")
            self.assertEqual((Path(tmp) / "luna.txt").read_text(encoding="utf-8").strip(), "gpt-6-luna")
            self.assertTrue(store.path("RAPPORT_FINAL.md").exists())
            tasks = store.list_tasks()
            self.assertEqual(len(tasks), 2)
            self.assertTrue(all(t.statut == "done" for t in tasks))


if __name__ == "__main__":
    unittest.main()
