"""Tests des opérations Git du dashboard (dépôt local, branches, merge, revert, push)."""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

from equipe import git_tools


class GitToolsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.project = Path(self.tmp.name) / "projet"
        self.project.mkdir()
        (self.project / "README.md").write_text("# Projet\n", encoding="utf-8")
        (self.project / "src").mkdir()
        (self.project / "src" / "a.txt").write_text("un\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_init_commit_status_diff_excludes(self):
        self.assertFalse(git_tools.is_own_repo(self.project))
        res = git_tools.init_repo(self.project)
        self.assertTrue(res["ok"])
        self.assertTrue(res["created"])
        self.assertTrue(git_tools.is_own_repo(self.project))
        exclude = (self.project / ".git" / "info" / "exclude").read_text(encoding="utf-8")
        self.assertIn(".equipe/", exclude)
        st = git_tools.git_status(self.project)
        self.assertTrue(st["is_repo"])
        self.assertFalse(st["clean"])
        self.assertIn("README.md", [c["path"] for c in st["changed"]])
        self.assertEqual(git_tools.git_commit(self.project, ""), {"ok": False, "output": "Message de commit vide."})
        c = git_tools.git_commit(self.project, "État initial")
        self.assertTrue(c["ok"], c)
        self.assertTrue(c["sha"])
        st = git_tools.git_status(self.project)
        self.assertTrue(st["clean"])
        self.assertEqual(st["commits"][0]["subject"], "État initial")
        self.assertFalse(git_tools.git_commit(self.project, "Rien")["ok"])
        # Diff d'une modification
        (self.project / "src" / "a.txt").write_text("un\ndeux\n", encoding="utf-8")
        d = git_tools.git_diff(self.project)
        self.assertTrue(d["ok"])
        self.assertIn("+deux", d["diff"])
        # Le dossier .equipe n'est jamais suivi
        (self.project / ".equipe").mkdir()
        (self.project / ".equipe" / "x.md").write_text("interne", encoding="utf-8")
        git_tools.git_commit(self.project, "Modif src")
        files = subprocess.run(["git", "ls-files"], cwd=self.project, capture_output=True, text=True).stdout.splitlines()
        self.assertIn("src/a.txt", files)
        self.assertFalse(any(f.startswith(".equipe") for f in files))

    def test_branches_merge_revert_validation(self):
        git_tools.init_repo(self.project)
        git_tools.git_commit(self.project, "initial")
        b = git_tools.git_create_branch(self.project, "feature/test")
        self.assertTrue(b["ok"], b)
        self.assertEqual(git_tools.git_status(self.project)["branch"], "feature/test")
        (self.project / "feature.txt").write_text("feature\n", encoding="utf-8")
        self.assertTrue(git_tools.git_commit(self.project, "ajout feature")["ok"])
        self.assertTrue(git_tools.git_checkout(self.project, "main")["ok"])
        self.assertTrue(git_tools.git_merge(self.project, "feature/test")["ok"])
        self.assertTrue((self.project / "feature.txt").exists())
        # Revert d'un commit normal (pas le merge)
        (self.project / "temp.txt").write_text("temp\n", encoding="utf-8")
        self.assertTrue(git_tools.git_commit(self.project, "ajout temp")["ok"])
        rev = git_tools.git_revert_last(self.project)
        self.assertTrue(rev["ok"], rev)
        self.assertFalse((self.project / "temp.txt").exists())
        # Noms de branche invalides refusés
        for bad in ("../evil", "a b", "test.lock", "-x", "a//b"):
            self.assertFalse(git_tools.git_create_branch(self.project, bad)["ok"], bad)
            self.assertFalse(git_tools.git_checkout(self.project, bad)["ok"], bad)
        # Push sans remote → refus propre
        push = git_tools.git_push(self.project)
        self.assertFalse(push["ok"])
        self.assertIn("absent", push["output"])

    def test_push_to_bare_remote(self):
        bare = Path(self.tmp.name) / "remote.git"
        subprocess.run(["git", "init", "--bare", "-b", "main", str(bare)], check=True, capture_output=True)
        git_tools.init_repo(self.project)
        git_tools.git_commit(self.project, "initial")
        subprocess.run(["git", "remote", "add", "origin", str(bare)], cwd=self.project, check=True, capture_output=True)
        st = git_tools.git_status(self.project)
        self.assertTrue(st["remotes"])
        push = git_tools.git_push(self.project)
        self.assertTrue(push["ok"], push)
        refs = subprocess.run(["git", "--git-dir", str(bare), "show-ref"], capture_output=True, text=True).stdout
        self.assertIn("refs/heads/main", refs)

    def test_mission_branch_and_commit_files(self):
        gi = git_tools.ensure_mission_branch(self.project, "Ma super mission", fresh=True)
        self.assertTrue(gi["ok"], gi)
        self.assertTrue(gi["created"])
        self.assertTrue(gi["branch"].startswith("mission/ma-super-mission-"))
        self.assertEqual(git_tools.git_status(self.project)["branch"], gi["branch"])
        # Un nouveau lancement sans fresh réutilise la branche mission
        gi2 = git_tools.ensure_mission_branch(self.project, "Ma super mission", fresh=False)
        self.assertTrue(gi2["ok"])
        self.assertFalse(gi2["created"])
        self.assertEqual(gi2["branch"], gi["branch"])
        # Commit ciblé des fichiers d'une tranche
        (self.project / "out.txt").write_text("ok\n", encoding="utf-8")
        c = git_tools.commit_task_files(self.project, ["out.txt", ".equipe/interdit.md"], "T-0001 — test")
        self.assertTrue(c["ok"], c)
        self.assertEqual(c["files"], ["out.txt"])
        tracked = subprocess.run(["git", "show", "--name-only", "--pretty=format:", "HEAD"], cwd=self.project, capture_output=True, text=True).stdout
        self.assertIn("out.txt", tracked)
        self.assertNotIn(".equipe", tracked)
        # Rien de nouveau → skipped
        again = git_tools.commit_task_files(self.project, ["out.txt"], "T-0001 bis")
        self.assertFalse(again["ok"])
        self.assertTrue(again["skipped"])


if __name__ == "__main__":
    unittest.main()
