import tempfile
import unittest
from pathlib import Path
from unittest import mock

from equipe.memory_cleanup import analyze_memory, load_report, write_report
from equipe.schemas import MemoryCleanupDecision, MemoryCleanupSuggestion
from equipe.settings import Settings


class MemoryCleanupTests(unittest.TestCase):
    def test_analysis_excludes_possible_secrets_and_rejects_unknown_refs(self):
        settings = Settings(project_dir="/tmp/memory-cleanup-test", dry_run=True)
        decision = MemoryCleanupDecision(
            summary="Une entrée possiblement temporaire.",
            suggestions=[
                MemoryCleanupSuggestion(ref="M-000001", reason="Note temporaire.", confidence="medium"),
                MemoryCleanupSuggestion(ref="M-999999", reason="Référence inventée.", confidence="high"),
            ],
        )
        with mock.patch("equipe.memory_cleanup._call_structured", return_value=decision) as call:
            report = analyze_memory(settings, [
                {"ref": "M-000001", "content": "Note temporaire sans valeur durable.", "scope": "project"},
                {"ref": "M-000002", "content": "clé sk-abcdefghijklmnopqrstuvwxyz0123456789"},
            ], "/tmp/projet")

        self.assertEqual(report["analyzed"], 1)
        self.assertEqual(report["withheld_possible_secrets"], ["M-000002"])
        self.assertEqual([x["ref"] for x in report["suggestions"]], ["M-000001"])
        self.assertIn("no database changes", report["policy"])
        self.assertNotIn("sk-abcdefghijklmnopqrstuvwxyz", call.call_args.kwargs["description"])

    def test_secret_only_input_does_not_call_llm(self):
        with mock.patch("equipe.memory_cleanup._call_structured") as call:
            report = analyze_memory(Settings(project_dir="/tmp/memory-cleanup-test"), [
                {"ref": "M-000003", "content": "ghp_abcdefghijklmnopqrstuvwxyz0123456789"},
            ], "/tmp/projet")
        call.assert_not_called()
        self.assertEqual(report["suggestions"], [])
        self.assertEqual(report["withheld_possible_secrets"], ["M-000003"])

    def test_report_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".equipe" / "MEMORY_CLEANUP.json"
            report = {"suggestions": [], "policy": "recommendations_only"}
            write_report(path, report)
            self.assertEqual(load_report(path), report)
            self.assertFalse(path.with_name(path.name + ".tmp").exists())


if __name__ == "__main__":
    unittest.main()
