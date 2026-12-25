"""Tests GitHub (sans réseau réel) : noms, jeton, API mockée, git local, push simulé."""
from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from equipe import git_tools, github_tools


class GithubToolsTests(unittest.TestCase):
    def test_repo_names(self):
        self.assertEqual(github_tools.repo_name_for_project("/tmp/Mon Projet Génial"), "mon-projet-genial")
        self.assertEqual(github_tools.clean_repo_name("", Path("/tmp/Projet Test")), "projet-test")
        self.assertEqual(github_tools.clean_repo_name("Mon_Repo.1", Path("/tmp/x")), "Mon_Repo.1")
        for bad in ("avec espace", "../evil", ".cache", "-x", "a" * 101, "a/b"):
            with self.assertRaises(ValueError, msg=bad):
                github_tools.clean_repo_name(bad, Path("/tmp/x"))

    def test_token_resolution_and_status(self):
        env = {"GITHUB_TOKEN": "", "GH_TOKEN": "", "GIT_KEY": "", "PATH": "/usr/bin:/bin"}
        with mock.patch.dict(os.environ, env, clear=False):
            os.environ.pop("GITHUB_TOKEN", None)
            os.environ.pop("GH_TOKEN", None)
            os.environ.pop("GIT_KEY", None)
            with mock.patch("equipe.github_tools.shutil.which", return_value=None):
                st = github_tools.status()
                self.assertFalse(st["configured"])
                self.assertIn("GITHUB_TOKEN", st["hint"])
                self.assertEqual(github_tools.resolve_token(), (None, None))
        with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "", "GH_TOKEN": "", "GIT_KEY": "tok-git-key-secret"}, clear=False):
            st = github_tools.status()
            self.assertTrue(st["configured"])
            self.assertEqual(st["source"], "GIT_KEY")
            self.assertNotIn("tok-git-key-secret", str(st))
            self.assertEqual(github_tools.resolve_token(), ("tok-git-key-secret", "GIT_KEY"))
        with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "tok-test-secret", "GH_TOKEN": "", "GIT_KEY": ""}, clear=False):
            st = github_tools.status()
            self.assertTrue(st["configured"])
            self.assertEqual(st["source"], "GITHUB_TOKEN")
            self.assertNotIn("tok-test-secret", str(st))
            self.assertEqual(github_tools.resolve_token(), ("tok-test-secret", "GITHUB_TOKEN"))
            self.assertEqual(github_tools.resolve_token("explicit"), ("explicit", "parametre"))

    def test_create_repo_payload(self):
        with mock.patch("equipe.github_tools._api_request", return_value={"full_name": "data-Twx/demo"}) as api:
            res = github_tools.create_repo("demo", True, "tok", description="desc")
            self.assertEqual(res["full_name"], "data-Twx/demo")
            api.assert_called_once_with("POST", "/user/repos", "tok",
                                        {"name": "demo", "private": True, "auto_init": False, "description": "desc"})
        with mock.patch("equipe.github_tools._api_request", return_value={}) as api:
            github_tools.create_repo("demo2", False, "tok")
            api.assert_called_once_with("POST", "/user/repos", "tok",
                                        {"name": "demo2", "private": False, "auto_init": False})

    def test_create_and_push_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "main.py").write_text("print('ok')\n", encoding="utf-8")
            repo_resp = {"full_name": "data-Twx/mon-projet", "html_url": "https://github.com/data-Twx/mon-projet",
                         "owner": {"login": "data-Twx"}, "default_branch": "main"}
            with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "tok-secret-123"}, clear=False), \
                    mock.patch("equipe.github_tools._api_request", return_value=repo_resp) as api, \
                    mock.patch("equipe.github_tools._push_with_token", return_value={"ok": True, "output": "pushed"}) as push:
                res = github_tools.create_and_push(tmp, repo_name="mon-projet", private=True)
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["url"], "https://github.com/data-Twx/mon-projet")
            self.assertEqual(res["branch"], "main")
            self.assertTrue(res["pushed"])
            self.assertTrue(res["private"])
            self.assertEqual(res["source_jeton"], "GITHUB_TOKEN")
            self.assertTrue(git_tools.is_own_repo(Path(tmp)))
            gs = git_tools.git_status(Path(tmp))
            self.assertEqual(gs["branch"], "main")
            self.assertGreaterEqual(len(gs["commits"]), 1)
            self.assertEqual(gs["remotes"][0]["name"], "origin")
            self.assertEqual(gs["remotes"][0]["url"], "https://github.com/data-Twx/mon-projet.git")
            self.assertNotIn("tok-secret-123", (Path(tmp) / ".git" / "config").read_text(encoding="utf-8"))
            tracked = subprocess.run(["git", "ls-files"], cwd=tmp, capture_output=True, text=True).stdout
            self.assertIn("main.py", tracked)
            self.assertNotIn(".equipe", tracked)
            push.assert_called_once()
            self.assertNotIn("tok-secret-123", str(res))

    def test_no_token_reports_auth_without_touching_git(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch("equipe.github_tools.resolve_token", return_value=(None, None)):
                res = github_tools.create_and_push(tmp, repo_name="demo", private=True)
            self.assertFalse(res["ok"])
            self.assertEqual(res["stage"], "auth")
            self.assertIn("GITHUB_TOKEN", res["error"])
            self.assertFalse((Path(tmp) / ".git").exists())

    def test_push_failure_is_partial_and_existing_origin_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "a.txt").write_text("x\n", encoding="utf-8")
            repo_resp = {"full_name": "data-Twx/echec", "html_url": "https://github.com/data-Twx/echec",
                         "owner": {"login": "data-Twx"}}
            with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "tok-x"}, clear=False), \
                    mock.patch("equipe.github_tools._api_request", return_value=repo_resp), \
                    mock.patch("equipe.github_tools._push_with_token", return_value={"ok": False, "output": "denied"}):
                res = github_tools.create_and_push(tmp, repo_name="echec", private=False)
            self.assertFalse(res["ok"])
            self.assertEqual(res["stage"], "push")
            self.assertFalse(res["private"])
            self.assertIn("https://github.com/data-Twx/echec", res["error"])
            self.assertEqual(git_tools.git_status(Path(tmp))["remotes"][0]["name"], "origin")
            # Un second appel refuse à cause du remote origin déjà présent
            with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "tok-x"}, clear=False), \
                    mock.patch("equipe.github_tools._api_request") as api:
                res2 = github_tools.create_and_push(tmp, repo_name="autre")
            self.assertFalse(res2["ok"])
            self.assertEqual(res2["stage"], "remote")
            api.assert_not_called()

    def test_initial_commit_empty_project_uses_allow_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            # projet vide (seul .equipe exclu)
            Path(tmp, ".equipe").mkdir()
            Path(tmp, ".equipe", "x.md").write_text("interne", encoding="utf-8")
            with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "tok-x"}, clear=False), \
                    mock.patch("equipe.github_tools._api_request", return_value={"full_name": "data-Twx/vide", "owner": {"login": "data-Twx"}}), \
                    mock.patch("equipe.github_tools._push_with_token", return_value={"ok": True, "output": "ok"}):
                res = github_tools.create_and_push(tmp, repo_name="vide")
            self.assertTrue(res["ok"], res)
            commits = git_tools.git_status(Path(tmp))["commits"]
            self.assertEqual(len(commits), 1)
            self.assertIn("initialiser", commits[0]["subject"])
            tracked = subprocess.run(["git", "ls-files"], cwd=tmp, capture_output=True, text=True).stdout.strip()
            self.assertEqual(tracked, "")


if __name__ == "__main__":
    unittest.main()
