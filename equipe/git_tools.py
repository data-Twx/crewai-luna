"""Opérations Git sûres pour le dashboard et le runner (dépôt propre au répertoire projet).

Toutes les commandes sont lancées sans shell (liste d'arguments), avec timeout.
Aucune opération destructive : pas de reset --hard, pas de force push, pas de checkout forcé.
"""
from __future__ import annotations

import os
import re
import subprocess
import time
import unicodedata
from pathlib import Path
from typing import Any

GIT_TIMEOUT = 30
MAX_DIFF_CHARS = 60000
EXCLUDES = (".equipe/", ".equipe.archive-*/", "__pycache__/", "*.pyc", ".pytest_cache/")
BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,80}$")


def _git(project: Path, args: list[str], timeout: int = GIT_TIMEOUT) -> dict[str, Any]:
    try:
        proc = subprocess.run(
            ["git", *args], cwd=str(project), capture_output=True, text=True, errors="replace", timeout=timeout,
        )
        out = (proc.stdout or "") + (("\n" if proc.stdout and proc.stderr else "") + (proc.stderr or "") if proc.stderr else "")
        return {"ok": proc.returncode == 0, "code": proc.returncode, "output": out.strip()[:8000], "stdout": proc.stdout or ""}
    except FileNotFoundError:
        return {"ok": False, "code": 127, "output": "git introuvable", "stdout": ""}
    except subprocess.TimeoutExpired:
        return {"ok": False, "code": 124, "output": f"git timeout ({timeout}s)", "stdout": ""}
    except Exception as exc:  # pragma: no cover
        return {"ok": False, "code": 125, "output": f"{type(exc).__name__}: {exc}", "stdout": ""}


def repo_toplevel(project: Path) -> str | None:
    project = project.resolve()
    res = _git(project, ["rev-parse", "--show-toplevel"])
    if not res["ok"]:
        return None
    try:
        top = Path(res["stdout"].strip()).resolve()
    except Exception:
        return None
    return str(top) if top == project else None


def is_own_repo(project: Path) -> bool:
    return repo_toplevel(project) is not None


def _has_head(project: Path) -> bool:
    return _git(project, ["rev-parse", "--verify", "HEAD"]).get("ok", False)


def ensure_identity(project: Path) -> None:
    if not _git(project, ["config", "user.name"]).get("stdout", "").strip():
        _git(project, ["config", "user.name", "Luna Team"])
    if not _git(project, ["config", "user.email"]).get("stdout", "").strip():
        _git(project, ["config", "user.email", "luna@crewai.local"])


def ensure_excludes(project: Path) -> None:
    exclude = project / ".git" / "info" / "exclude"
    try:
        exclude.parent.mkdir(parents=True, exist_ok=True)
        current = exclude.read_text(encoding="utf-8", errors="replace") if exclude.exists() else ""
        lines = current.splitlines()
        missing = [p for p in EXCLUDES if p not in lines]
        if missing:
            text = current
            if text and not text.endswith("\n"):
                text += "\n"
            text += "# Coordination / artefacts locaux (Luna)\n" + "\n".join(missing) + "\n"
            exclude.write_text(text, encoding="utf-8")
    except OSError:
        pass


def init_repo(project: Path, initial_commit: bool = False) -> dict[str, Any]:
    project = project.resolve()
    if is_own_repo(project):
        ensure_identity(project)
        ensure_excludes(project)
        return {"ok": True, "created": False, "output": "Dépôt Git déjà initialisé."}
    if (project / ".git").exists():
        return {"ok": False, "created": False, "output": "Un fichier .git existe déjà mais n'est pas un dépôt valide ici."}
    project.mkdir(parents=True, exist_ok=True)
    res = _git(project, ["init", "-b", "main"])
    if not res["ok"]:
        res = _git(project, ["init"])  # vieux git sans -b
    if not res["ok"]:
        return {"ok": False, "created": False, "output": res["output"]}
    ensure_identity(project)
    ensure_excludes(project)
    message = "Dépôt Git initialisé."
    if initial_commit:
        _git(project, ["add", "-A"])
        if _has_head(project) or _git(project, ["diff", "--cached", "--quiet"]).get("code") == 1:
            c = _git(project, ["commit", "-m", "État initial"])
            message += " Commit initial créé." if c["ok"] else f" Commit initial impossible : {c['output']}"
    return {"ok": True, "created": True, "output": message}


def _clean_branch(name: str) -> str:
    name = (name or "").strip()
    if not BRANCH_RE.match(name) or ".." in name or name.endswith("/") or name.endswith(".lock") or "//" in name:
        raise ValueError("Nom de branche invalide (lettres/chiffres . _ - / uniquement, sans '..').")
    return name


def _current_branch(project: Path) -> str:
    res = _git(project, ["symbolic-ref", "--short", "HEAD"])
    if res["ok"] and res["stdout"].strip():
        return res["stdout"].strip()
    res = _git(project, ["rev-parse", "--abbrev-ref", "HEAD"])
    return res["stdout"].strip() if res["ok"] else ""


def _sanitize_remote(url: str) -> str:
    return re.sub(r"(https?://)[^@/]+@", r"\1***@", url)


def remote_names(project: Path) -> list[str]:
    res = _git(project, ["remote"])
    return [line.strip() for line in res["stdout"].splitlines() if line.strip()] if res["ok"] else []


def git_status(project: Path) -> dict[str, Any]:
    project = project.resolve()
    if not is_own_repo(project):
        return {"is_repo": False, "branch": "", "clean": True, "changed": [], "branches": [], "commits": [],
                "remotes": [], "has_head": False, "project_dir": str(project)}
    branch = _current_branch(project)
    has_head = _has_head(project)
    changed: list[dict[str, str]] = []
    res = _git(project, ["status", "--porcelain=v1", "-uall"])
    if res["ok"]:
        for line in res["stdout"].splitlines():
            if len(line) < 4:
                continue
            code = line[:2]
            path = line[3:].strip()
            if " -> " in path:
                path = path.split(" -> ", 1)[1]
            path = path.strip('"')
            changed.append({"status": code.strip() or "?", "path": path})
    branches = []
    res = _git(project, ["for-each-ref", "--format=%(refname:short)|%(objectname:short)|%(subject)", "refs/heads"])
    if res["ok"]:
        for line in res["stdout"].splitlines():
            parts = line.split("|", 2)
            if len(parts) >= 2:
                branches.append({"name": parts[0], "sha": parts[1], "subject": parts[2] if len(parts) > 2 else "", "current": parts[0] == branch})
    commits = []
    if has_head:
        res = _git(project, ["log", "--max-count=25", "--date=iso-strict", "--pretty=format:%h|%ad|%an|%s"])
        if res["ok"]:
            for line in res["stdout"].splitlines():
                parts = line.split("|", 3)
                if len(parts) == 4:
                    commits.append({"sha": parts[0], "date": parts[1], "author": parts[2], "subject": parts[3]})
    remotes = []
    res = _git(project, ["remote", "-v"])
    if res["ok"]:
        seen = set()
        for line in res["stdout"].splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[0] not in seen:
                seen.add(parts[0])
                remotes.append({"name": parts[0], "url": _sanitize_remote(parts[1])})
    return {
        "is_repo": True, "branch": branch, "clean": not changed, "changed": changed, "branches": branches,
        "commits": commits, "remotes": remotes, "has_head": has_head, "project_dir": str(project),
    }


def git_diff(project: Path, commit: str | None = None) -> dict[str, Any]:
    project = project.resolve()
    if not is_own_repo(project):
        return {"ok": False, "output": "Pas un dépôt Git.", "diff": ""}
    if commit:
        if not re.fullmatch(r"[0-9a-fA-F]{4,40}", commit):
            return {"ok": False, "output": "Référence de commit invalide.", "diff": ""}
        res = _git(project, ["show", "--no-color", "--format=fuller", "--stat", "--patch", commit])
    else:
        res = _git(project, ["diff", "--no-color", "HEAD"]) if _has_head(project) else _git(project, ["diff", "--no-color", "--cached"])
    diff = res.get("stdout", "") or res.get("output", "")
    truncated = len(diff) > MAX_DIFF_CHARS
    return {"ok": res["ok"], "output": res["output"] if not res["ok"] else "", "diff": diff[:MAX_DIFF_CHARS], "truncated": truncated}


def git_commit(project: Path, message: str, add_all: bool = True) -> dict[str, Any]:
    project = project.resolve()
    if not is_own_repo(project):
        return {"ok": False, "output": "Pas un dépôt Git (initialise-le d'abord)."}
    message = (message or "").strip()
    if not message:
        return {"ok": False, "output": "Message de commit vide."}
    ensure_identity(project)
    if add_all:
        _git(project, ["add", "-A"])
    if _git(project, ["diff", "--cached", "--quiet"]).get("code") == 0:
        return {"ok": False, "output": "Rien à committer."}
    res = _git(project, ["commit", "-m", message[:200]])
    sha = _git(project, ["rev-parse", "--short", "HEAD"]).get("stdout", "").strip() if res["ok"] else ""
    return {"ok": res["ok"], "output": res["output"], "sha": sha}


def git_create_branch(project: Path, name: str) -> dict[str, Any]:
    project = project.resolve()
    if not is_own_repo(project):
        return {"ok": False, "output": "Pas un dépôt Git."}
    try:
        branch = _clean_branch(name)
    except ValueError as exc:
        return {"ok": False, "output": str(exc)}
    ensure_identity(project)
    res = _git(project, ["checkout", "-b", branch])
    return {"ok": res["ok"], "output": res["output"], "branch": branch if res["ok"] else ""}


def git_checkout(project: Path, branch: str) -> dict[str, Any]:
    project = project.resolve()
    if not is_own_repo(project):
        return {"ok": False, "output": "Pas un dépôt Git."}
    try:
        branch = _clean_branch(branch)
    except ValueError as exc:
        return {"ok": False, "output": str(exc)}
    res = _git(project, ["checkout", branch])
    return {"ok": res["ok"], "output": res["output"], "branch": branch if res["ok"] else ""}


def git_merge(project: Path, branch: str) -> dict[str, Any]:
    project = project.resolve()
    if not is_own_repo(project):
        return {"ok": False, "output": "Pas un dépôt Git."}
    try:
        branch = _clean_branch(branch)
    except ValueError as exc:
        return {"ok": False, "output": str(exc)}
    if not _has_head(project):
        return {"ok": False, "output": "Aucun commit sur la branche courante."}
    ensure_identity(project)
    res = _git(project, ["merge", "--no-edit", branch])
    if not res["ok"]:
        conflict = _git(project, ["diff", "--name-only", "--diff-filter=U"]).get("stdout", "").strip()
        return {"ok": False, "output": res["output"], "conflict": conflict or "(conflit éventuel — voir sortie)"}
    sha = _git(project, ["rev-parse", "--short", "HEAD"]).get("stdout", "").strip()
    return {"ok": True, "output": res["output"], "sha": sha}


def git_merge_abort(project: Path) -> dict[str, Any]:
    res = _git(project, ["merge", "--abort"])
    return {"ok": res["ok"], "output": res["output"]}


def git_revert_last(project: Path) -> dict[str, Any]:
    project = project.resolve()
    if not is_own_repo(project) or not _has_head(project):
        return {"ok": False, "output": "Pas de commit à annuler."}
    ensure_identity(project)
    res = _git(project, ["revert", "--no-edit", "HEAD"])
    sha = _git(project, ["rev-parse", "--short", "HEAD"]).get("stdout", "").strip() if res["ok"] else ""
    return {"ok": res["ok"], "output": res["output"], "sha": sha}


def git_revert_abort(project: Path) -> dict[str, Any]:
    res = _git(project, ["revert", "--abort"])
    return {"ok": res["ok"], "output": res["output"]}


def git_push(project: Path, branch: str | None = None, remote: str = "origin") -> dict[str, Any]:
    project = project.resolve()
    if not is_own_repo(project):
        return {"ok": False, "output": "Pas un dépôt Git."}
    if remote not in remote_names(project):
        return {"ok": False, "output": f"Remote '{remote}' absent. Ajoute un remote (git remote add origin URL) d'abord."}
    branch = _clean_branch(branch) if branch else _current_branch(project)
    if not branch:
        return {"ok": False, "output": "Branche courante introuvable."}
    res = _git(project, ["push", "-u", remote, branch], timeout=60)
    return {"ok": res["ok"], "output": res["output"], "branch": branch, "remote": remote}


# ---------------------------------------------------------------------- runner helpers
def mission_slug(title: str, limit: int = 28) -> str:
    folded = unicodedata.normalize("NFKD", title or "mission").encode("ascii", "ignore").decode("ascii").lower()
    s = re.sub(r"[^a-z0-9]+", "-", folded).strip("-")
    return (s or "mission")[:limit].strip("-") or "mission"


def ensure_mission_branch(project: Path, title: str, fresh: bool = False) -> dict[str, Any]:
    """Prépare le dépôt et une branche mission/<slug>-<horodatage> ; ne bloque jamais le runner."""
    project = project.resolve()
    try:
        if not is_own_repo(project):
            init_res = init_repo(project)
            if not init_res["ok"]:
                return {"ok": False, "output": init_res["output"], "branch": ""}
        ensure_identity(project)
        ensure_excludes(project)
        current = _current_branch(project)
        if not fresh and current.startswith("mission/"):
            return {"ok": True, "branch": current, "created": False, "output": f"Branche de mission existante : {current}"}
        stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
        base = f"mission/{mission_slug(title)}-{stamp}"
        branches = {b["name"] for b in git_status(project)["branches"]}
        name = base
        n = 2
        while name in branches:
            name = f"{base}-{n}"
            n += 1
        res = git_create_branch(project, name)
        return {"ok": res["ok"], "branch": name if res["ok"] else "", "created": res["ok"], "output": res["output"]}
    except Exception as exc:  # pragma: no cover
        return {"ok": False, "branch": "", "output": f"{type(exc).__name__}: {exc}"}


def commit_task_files(project: Path, files: list[str], message: str) -> dict[str, Any]:
    """Commit uniquement les fichiers fournis (ceux écrits par une tranche acceptée)."""
    project = project.resolve()
    try:
        if not is_own_repo(project):
            return {"ok": False, "skipped": True, "output": "Pas un dépôt Git."}
        ensure_identity(project)
        ensure_excludes(project)
        existing = []
        for rel in files or []:
            rel = str(rel).replace("\\", "/").lstrip("./")
            if rel.startswith(".equipe/") or not rel:
                continue
            if (project / rel).exists():
                existing.append(rel)
        if not existing:
            return {"ok": False, "skipped": True, "output": "Aucun fichier existant à committer."}
        _git(project, ["add", "--", *existing])
        if _git(project, ["diff", "--cached", "--quiet"]).get("code") == 0:
            return {"ok": False, "skipped": True, "output": "Aucun changement indexé pour ces fichiers."}
        res = _git(project, ["commit", "-m", message[:200]])
        sha = _git(project, ["rev-parse", "--short", "HEAD"]).get("stdout", "").strip() if res["ok"] else ""
        return {"ok": res["ok"], "skipped": False, "output": res["output"], "sha": sha, "files": existing}
    except Exception as exc:  # pragma: no cover
        return {"ok": False, "skipped": False, "output": f"{type(exc).__name__}: {exc}"}
