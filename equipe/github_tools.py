"""Création d'un dépôt GitHub pour un projet local (API REST + push HTTPS éphémère).

Jeton attendu (jamais journalisé ni stocké dans le projet) :
- variable d'environnement `GITHUB_TOKEN`, `GH_TOKEN` ou `GIT_KEY` (scope `repo`), ou
- CLI `gh` authentifiée (`gh auth token`) si le binaire existe.
La création locale reste toujours faite ; GitHub peut échouer sans bloquer le projet local.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import unicodedata
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from . import git_tools

GITHUB_API = "https://api.github.com"
REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")


class GithubError(RuntimeError):
    pass


def resolve_token(explicit: str | None = None) -> tuple[str | None, str | None]:
    """Retourne (jeton, source) sans jamais exposer la valeur dans les erreurs."""
    if explicit and explicit.strip():
        return explicit.strip(), "parametre"
    for name in ("GITHUB_TOKEN", "GH_TOKEN", "GIT_KEY"):
        value = (os.environ.get(name) or "").strip()
        if value:
            return value, name
    gh = shutil.which("gh")
    if gh:
        try:
            proc = subprocess.run([gh, "auth", "token"], capture_output=True, text=True, timeout=8)
            tok = (proc.stdout or "").strip()
            if proc.returncode == 0 and tok:
                return tok, "gh auth token"
        except Exception:
            pass
    return None, None


def status(probe_gh: bool = False) -> dict[str, Any]:
    env_source = None
    for name in ("GITHUB_TOKEN", "GH_TOKEN", "GIT_KEY"):
        if (os.environ.get(name) or "").strip():
            env_source = name
            break
    gh_installed = bool(shutil.which("gh"))
    configured = bool(env_source)
    source = env_source
    if not configured and probe_gh and gh_installed:
        tok, src = resolve_token()
        if tok:
            configured, source = True, src
    hint = None
    if not configured:
        hint = "Définis GITHUB_TOKEN (ou GH_TOKEN / GIT_KEY, scope repo) dans l'environnement/.env" + (" ou authentifie gh (`gh auth login`)." if gh_installed else ".")
    return {"configured": configured, "source": source, "gh_installed": gh_installed, "hint": hint}


def repo_name_for_project(project_dir: Path | str) -> str:
    name = Path(project_dir).name or "projet"
    folded = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii").lower()
    slug = re.sub(r"[^a-z0-9._-]+", "-", folded).strip("-._")
    slug = re.sub(r"-{2,}", "-", slug)
    return (slug[:80] or "projet-luna")


def clean_repo_name(name: str | None, project_dir: Path) -> str:
    candidate = (name or "").strip() or repo_name_for_project(project_dir)
    if not REPO_RE.match(candidate):
        raise ValueError(
            "Nom de dépôt GitHub invalide (lettres/chiffres . _ - uniquement, 1 à 100 caractères, sans espace)."
        )
    return candidate


def _api_request(method: str, path: str, token: str, payload: dict[str, Any] | None = None, timeout: int = 40) -> dict[str, Any]:
    url = f"{GITHUB_API}{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url, data=data, method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "luna-crewai-equipe",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")[:500]
        except Exception:
            pass
        message = body
        try:
            parsed = json.loads(body)
            message = parsed.get("message") or body
            errors = parsed.get("errors")
            if errors:
                message += " — " + "; ".join(str(e.get("message") or e) for e in errors if isinstance(e, dict))[:300]
        except Exception:
            pass
        if exc.code == 401:
            message = "jeton GitHub invalide ou expiré (401)"
        elif exc.code == 403:
            message = "accès refusé ou quota/scope insuffisant (403) — le jeton doit avoir le scope « repo »"
        elif exc.code == 422:
            message = f"nom de dépôt déjà utilisé ou paramètres invalides (422) : {message}"
        raise GithubError(f"API GitHub {exc.code} : {message}") from exc
    except urllib.error.URLError as exc:
        raise GithubError(f"GitHub injoignable : {exc.reason}") from exc
    except TimeoutError:
        raise GithubError("GitHub API : délai dépassé")


def fetch_user(token: str) -> dict[str, Any]:
    return _api_request("GET", "/user", token)


def create_repo(name: str, private: bool, token: str, description: str = "") -> dict[str, Any]:
    if not REPO_RE.match(name):
        raise ValueError("Nom de dépôt GitHub invalide.")
    payload: dict[str, Any] = {"name": name, "private": bool(private), "auto_init": False}
    if description.strip():
        payload["description"] = description.strip()[:250]
    return _api_request("POST", "/user/repos", token, payload)


def _has_head(project: Path) -> bool:
    return git_tools._git(project, ["rev-parse", "--verify", "HEAD"]).get("ok", False)


def _ensure_initial_commit(project: Path) -> dict[str, Any]:
    git_tools.ensure_identity(project)
    git_tools.ensure_excludes(project)
    if _has_head(project):
        return {"ok": True, "created": False, "output": "Commit initial déjà présent."}
    git_tools._git(project, ["add", "-A"])
    staged = git_tools._git(project, ["diff", "--cached", "--quiet"]).get("code") == 1
    msg = "chore: état initial du projet" if staged else "chore: initialiser le projet"
    args = ["commit", "-m", msg] if staged else ["commit", "--allow-empty", "-m", msg]
    res = git_tools._git(project, args)
    if not res.get("ok"):
        return {"ok": False, "created": False, "output": str(res.get("output", ""))[:400]}
    sha = git_tools._git(project, ["rev-parse", "--short", "HEAD"]).get("stdout", "").strip()
    return {"ok": True, "created": True, "sha": sha, "output": res.get("output", "")}


def _push_with_token(project: Path, token: str, branch: str) -> dict[str, Any]:
    """Pousse via HTTPS sans persister le jeton (GIT_ASKPASS éphémère, dossier temporaire 700)."""
    with tempfile.TemporaryDirectory(prefix="luna-git-") as tmp:
        askpass = Path(tmp) / "askpass.sh"
        askpass.write_text(
            "#!/bin/sh\n"
            "case \"$1\" in\n"
            "  *[Uu]sername*) printf '%s\\n' \"${LUNA_GIT_USER:-x-access-token}\" ;;\n"
            "  *) printf '%s\\n' \"${LUNA_GIT_TOKEN:-}\" ;;\n"
            "esac\n",
            encoding="utf-8",
        )
        os.chmod(askpass, 0o700)
        env = os.environ.copy()
        env.update({
            "GIT_ASKPASS": str(askpass),
            "GIT_TERMINAL_PROMPT": "0",
            "LUNA_GIT_TOKEN": token,
            "LUNA_GIT_USER": "x-access-token",
        })
        try:
            proc = subprocess.run(
                ["git", "push", "-u", "origin", branch], cwd=str(project), env=env,
                capture_output=True, text=True, errors="replace", timeout=90,
            )
        except subprocess.TimeoutExpired:
            return {"ok": False, "output": "git push : délai dépassé (90 s)"}
        except Exception as exc:
            return {"ok": False, "output": f"git push : {type(exc).__name__}: {exc}"}
        out = ((proc.stdout or "") + ("\n" if proc.stdout and proc.stderr else "") + (proc.stderr or "")).strip()
        out = out.replace(token, "***")
        return {"ok": proc.returncode == 0, "output": out[:1200]}


def create_and_push(project_dir: Path | str, repo_name: str | None = None, private: bool = True,
                    token: str | None = None, description: str = "", timeout_seconds: int = 120) -> dict[str, Any]:
    """Crée un dépôt GitHub pour le projet local, ajoute origin et pousse la branche courante.

    Retourne toujours un dict {ok, ...} ; en cas d'échec GitHub, le projet local reste intact.
    """
    project = Path(project_dir).expanduser().resolve()
    try:
        name = clean_repo_name(repo_name, project)
    except ValueError as exc:
        return {"ok": False, "stage": "validation", "error": str(exc), "repo": repo_name or ""}
    if not project.exists() or not project.is_dir():
        return {"ok": False, "stage": "local", "error": f"Répertoire projet introuvable : {project}"}
    tok, source = resolve_token(token)
    if not tok:
        return {
            "ok": False, "stage": "auth",
            "error": "Aucun jeton GitHub trouvé. Définis GITHUB_TOKEN (ou GH_TOKEN / GIT_KEY, scope « repo ») dans .env/environnement, ou authentifie gh (gh auth login).",
        }
    # 1. Dépôt local + commit initial (avant l'appel API pour ne rien créer à distance si git échoue)
    init_res = git_tools.init_repo(project, initial_commit=False)
    if not init_res.get("ok"):
        return {"ok": False, "stage": "git-local", "error": str(init_res.get("output", "Initialisation Git impossible"))[:500]}
    commit_res = _ensure_initial_commit(project)
    if not commit_res.get("ok"):
        return {"ok": False, "stage": "git-commit", "error": str(commit_res.get("output", "Commit initial impossible"))[:500]}
    gs = git_tools.git_status(project)
    if any(r.get("name") == "origin" for r in gs.get("remotes", [])):
        return {"ok": False, "stage": "remote", "error": "Un remote « origin » existe déjà dans ce projet : création GitHub annulée (utilise /git push)."}
    branch = gs.get("branch") or "main"
    # 2. Création du dépôt sur GitHub
    try:
        repo = create_repo(name, private, tok, description=description or f"Projet créé avec CrewAI Luna — {project.name}")
    except GithubError as exc:
        return {"ok": False, "stage": "github-api", "error": str(exc), "repo": name}
    except ValueError as exc:
        return {"ok": False, "stage": "validation", "error": str(exc), "repo": name}
    full_name = repo.get("full_name") or f"{repo.get('owner', {}).get('login', '')}/{name}".strip("/")
    html_url = repo.get("html_url") or (f"https://github.com/{full_name}" if full_name else "")
    owner = (repo.get("owner") or {}).get("login") or (full_name.split("/")[0] if "/" in full_name else "")
    remote_url = f"https://github.com/{full_name}.git" if full_name else f"https://github.com/{name}.git"
    add = git_tools._git(project, ["remote", "add", "origin", remote_url])
    if not add.get("ok"):
        return {"ok": False, "stage": "remote", "error": str(add.get("output", "Ajout du remote impossible"))[:400],
                "repo": name, "full_name": full_name, "url": html_url, "owner": owner, "private": private}
    # 3. Push HTTPS avec jeton éphémère
    push = _push_with_token(project, tok, branch)
    result: dict[str, Any] = {
        "ok": bool(push.get("ok")), "stage": "done" if push.get("ok") else "push",
        "owner": owner, "repo": name, "full_name": full_name, "url": html_url,
        "private": bool(private), "branch": branch, "pushed": bool(push.get("ok")),
        "source_jeton": source, "commit_initial": bool(commit_res.get("created")),
        "output": str(push.get("output", ""))[:800],
    }
    if not push.get("ok"):
        result["error"] = f"Dépôt GitHub créé ({html_url}) mais push échoué : {str(push.get('output', ''))[:400]}"
    return result
