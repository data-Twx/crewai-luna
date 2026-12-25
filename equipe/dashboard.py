"""Dashboard FastAPI temps réel pour l'équipe CrewAI (Luna Command Center).

Le dashboard est indépendant du répertoire depuis lequel on le lance : il expose un
sélecteur de projet (parcourir / créer un répertoire) et peut démarrer une mission
dans le répertoire choisi.
"""
from __future__ import annotations

import asyncio
import fcntl
import json
import os
import pty
import shutil
import signal
import struct
import subprocess
import sys
import termios
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import git_tools, github_tools, mcp_tools
from .settings import BASE_DIR, Settings
from .store import ROLE_LABELS, EquipeStore

WEB_INDEX = Path(__file__).resolve().parent / "web" / "index.html"
WEB_SHELL = Path(__file__).resolve().parent / "web" / "shell.html"
WEB_VENDOR = Path(__file__).resolve().parent / "web" / "vendor"
BLOCKED_EDITOR_DIRS = {".equipe", ".git", ".venv", "venv", "node_modules", "__pycache__", "dist", "build"}


def editor_target(project_dir: Path, rel: str) -> tuple[Path, str]:
    """Valide un chemin éditable dans le projet et retourne (chemin absolu, chemin relatif normalisé)."""
    rel_norm = (rel or "").replace("\\", "/").strip()
    while rel_norm.startswith("./"):
        rel_norm = rel_norm[2:]
    if not rel_norm:
        raise ValueError("Chemin vide.")
    p = Path(rel_norm)
    if p.is_absolute() or ".." in p.parts:
        raise ValueError("Chemin invalide (relatif au projet, sans '..').")
    if any(part in BLOCKED_EDITOR_DIRS or part.startswith(".equipe.archive") for part in p.parts):
        raise ValueError("Ce dossier n'est pas éditable (.equipe/.git/dépendances exclus).")
    root = project_dir.resolve()
    target = (root / p).resolve()
    if target == root or root not in target.parents:
        raise ValueError("Chemin hors du projet.")
    if target.exists() and target.is_dir():
        raise ValueError("Le chemin est un répertoire, pas un fichier.")
    return target, target.relative_to(root).as_posix()


def _set_pty_winsize(fd: int, cols: int, rows: int) -> None:
    cols = max(20, min(int(cols), 320))
    rows = max(5, min(int(rows), 120))
    try:
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
    except OSError:
        pass


def _terminate_pty_child(pid: int) -> None:
    """Termine le nano lancé dans le PTY (SIGHUP puis SIGKILL si nécessaire) et recollecte le zombie."""
    for _ in range(3):
        try:
            res, _ = os.waitpid(pid, os.WNOHANG)
            if res:
                return
        except ChildProcessError:
            return
        time.sleep(0.05)
    try:
        os.kill(pid, signal.SIGHUP)
    except ProcessLookupError:
        return
    deadline = time.time() + 1.2
    while time.time() < deadline:
        try:
            res, _ = os.waitpid(pid, os.WNOHANG)
            if res:
                return
        except ChildProcessError:
            return
        time.sleep(0.05)
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    try:
        os.waitpid(pid, 0)
    except ChildProcessError:
        pass


async def _wait_for_websocket_tasks(*tasks: asyncio.Task) -> None:
    """Attend la première tâche WebSocket puis annule et récupère proprement les autres."""
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        # gather(return_exceptions=True) consomme aussi asyncio.CancelledError,
        # qui hérite de BaseException depuis Python 3.8.
        await asyncio.gather(*tasks, return_exceptions=True)


class StartRequest(BaseModel):
    mission: str | None = None
    fresh: bool = False
    demo: bool | None = None
    project_dir: str | None = None
    create_project: bool = True


class ProjectSelectRequest(BaseModel):
    path: str
    create: bool = False
    github: bool = False
    github_repo: str | None = None
    github_private: bool = True


class ChatRequest(BaseModel):
    message: str


class GitInitRequest(BaseModel):
    initial_commit: bool = False


class GitCommitRequest(BaseModel):
    message: str
    add_all: bool = True


class GitBranchRequest(BaseModel):
    name: str


class GitCheckoutRequest(BaseModel):
    branch: str


class GitMergeRequest(BaseModel):
    branch: str


class GitPushRequest(BaseModel):
    branch: str | None = None
    remote: str = "origin"
    confirm: bool = False


class ModeRequest(BaseModel):
    mode: str = "local"


class ApprovalRequest(BaseModel):
    decision: Literal["acceptee", "refusee"]
    commentaire: str = ""


class MCPServerRequest(BaseModel):
    name: str = ""
    type: str = "local"
    command: str | list[str] | None = None
    url: str = ""
    enabled: bool = True
    default: str | None = None
    description: str = ""


def _read_json(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _tail(path: Path, lines: int = 60, max_chars: int = 4000) -> str:
    try:
        data = path.read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join(data[-lines:])[-max_chars:]
    except Exception:
        return ""


def _resolve_user_path(raw: str) -> Path:
    """Résout un chemin utilisateur : ~ accepté ; un chemin relatif part du dossier personnel."""
    raw = (raw or "").strip()
    if not raw:
        raise ValueError("Chemin vide.")
    p = Path(raw).expanduser()
    if not p.is_absolute():
        p = Path.home() / p
    return p.resolve()


def _prepare_project_dir(raw: str, create: bool = False) -> Path:
    path = _resolve_user_path(raw)
    if path.exists():
        if not path.is_dir():
            raise ValueError(f"Le chemin existe mais n'est pas un répertoire : {path}")
        return path
    if not create:
        raise FileNotFoundError(f"Le répertoire n'existe pas : {path}")
    path.mkdir(parents=True, exist_ok=True)
    return path.resolve()


def browse_directories(raw_path: str | None = None) -> dict[str, Any]:
    """Liste les sous-répertoires d'un dossier pour le sélecteur (aucun contenu de fichier lu)."""
    base = Path(raw_path).expanduser() if raw_path else Path.cwd()
    if not base.is_absolute():
        base = Path.home() / base
    base = base.resolve()
    if not base.exists() or not base.is_dir():
        raise FileNotFoundError(f"Répertoire introuvable : {base}")
    try:
        entries = sorted(base.iterdir(), key=lambda p: p.name.lower())
    except PermissionError:
        raise PermissionError(f"Accès refusé : {base}")
    dirs: list[dict[str, Any]] = []
    for child in entries:
        if not child.is_dir() or child.name.startswith("."):
            continue
        try:
            has_equipe = (child / ".equipe" / "ETAT.md").exists()
            try:
                is_empty = not any(child.iterdir())
            except Exception:
                is_empty = False
        except Exception:
            continue
        dirs.append({"name": child.name, "path": str(child), "has_equipe": has_equipe, "is_empty": is_empty})
    parent = str(base.parent) if base.parent != base else None
    return {"path": str(base), "parent": parent, "home": str(Path.home()), "dirs": dirs}


def build_state(settings: Settings) -> dict[str, Any]:
    store = EquipeStore(settings.project_dir)
    project_exists = settings.project_dir.exists()
    etat = store.read_etat() if store.exists() else {}
    tasks = []
    counts = {"todo": 0, "doing": 0, "review": 0, "done": 0, "blocked": 0, "cancelled": 0}
    tasks_raw = store.list_tasks() if store.exists() else []
    for t in tasks_raw:
        rt = store.read_runtime(t.id) if store.exists() else {}
        test = rt.get("test") or {}
        counts[t.statut] = counts.get(t.statut, 0) + 1
        tasks.append({
            "id": t.id, "titre": t.titre, "statut": t.statut, "assigne_a": t.assigne_a,
            "priorite": t.priorite, "depend_de": t.depend_de, "fichiers_autorises": t.fichiers_autorises,
            "test_commande": t.test_commande, "objectif": t.objectif, "debut_utc": t.debut_utc,
            "fin_utc": t.fin_utc, "retour_revue": t.retour_revue,
            "dernier_test": {"ok": bool(test.get("ok")), "code": test.get("code"),
                             "commande": test.get("commande", ""), "sortie": str(test.get("sortie", ""))[:800] if test else ""},
            "tentatives": int(rt.get("tentatives", 0) or 0),
            "a_un_rapport": (store.recu_dir / f"{t.id}.{t.assigne_a}.md").exists() if store.exists() else False,
            "attente_approbation": bool(rt.get("en_attente_approbation")),
            "approbation": rt.get("approbation"),
        })
    agents = []
    for role, label in ROLE_LABELS.items():
        current = next((t for t in tasks if t["assigne_a"] == role and t["statut"] == "doing"), None)
        review = next((t for t in tasks if t["assigne_a"] == role and t["statut"] == "review"), None)
        todo = next((t for t in tasks if t["assigne_a"] == role and t["statut"] == "todo"), None)
        if role == "coordinateur":
            status = etat.get("coordinateur", "attente")
            task_txt = etat.get("phase", "—")
            tone = "working" if etat.get("mission") == "EN_COURS" else "idle"
            if etat.get("mission") == "TERMINEE":
                tone = "done"
            if etat.get("mission") == "BLOQUEE":
                tone = "blocked"
        else:
            status = etat.get(role, "attente")
            if current:
                task_txt = f"{current['id']} · {current['titre']}"
                tone = "working"
            elif review:
                task_txt = f"{review['id']} · en revue"
                tone = "review"
            elif todo:
                task_txt = f"{todo['id']} · prête"
                tone = "ready"
            else:
                task_txt = "en attente d'une tranche"
                tone = "idle"
        agents.append({"role": role, "label": label, "status": status, "task": task_txt, "tone": tone,
                       "current_id": (current or review or todo or {}).get("id", "")})
    journal = store.read_journal(limit=80) if store.exists() else []
    messages = store.list_messages(limit=40) if store.exists() else []
    mission_text = store.read_mission_text() if store.exists() else ""
    is_template = not mission_text.strip() or "<à remplir>" in mission_text
    run_state = _read_json(store.path("RUN_STATE.json")) if store.exists() else {}
    stop_requested = store.path("STOP").exists() if store.exists() else False
    total = counts["done"] + counts["todo"] + counts["doing"] + counts["review"] + counts["blocked"]
    return {
        "generated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "project_dir": str(settings.project_dir),
        "project_name": settings.project_dir.name or str(settings.project_dir),
        "project_exists": project_exists,
        "home": str(Path.home()),
        "settings": settings.display(),
        "mission": {"title": store.mission_title() if store.exists() else "—", "text": mission_text[:4000],
                    "is_template": is_template},
        "etat": etat or {"mission": "A_INITIALISER" if project_exists else "A_CREER", "phase": "INIT"},
        "tasks": tasks, "counts": counts, "total": total,
        "progress": round((counts["done"] / total) * 100) if total else 0,
        "agents": agents, "journal": list(reversed(journal)), "messages": messages,
        "chat": store.list_chat(limit=120) if store.exists() else [],
        "run": run_state, "stop_requested": stop_requested,
        "pause_requested": store.path("PAUSE").exists() if store.exists() else False,
        "paused": bool(run_state.get("paused")) or (store.path("PAUSE").exists() if store.exists() else False),
        "github": github_tools.status(probe_gh=False),
        "files": store.project_tree(max_entries=40) if store.exists() else [],
    }


def create_app(settings: Settings) -> FastAPI:
    app = FastAPI(title="Équipe CrewAI — Luna Command Center", docs_url="/api/docs", redoc_url=None)
    if WEB_VENDOR.exists():
        app.mount("/vendor", StaticFiles(directory=str(WEB_VENDOR)), name="vendor")
    app.state.proc: subprocess.Popen | None = None
    app.state.last_exit: dict[str, Any] = {}

    def cfg() -> Settings:
        return app.state.settings

    def _mode_from_disk(path: Path) -> str:
        """Retourne 'local' ou 'github' selon .equipe/MODE puis .equipe/GITHUB_TOKEN (rétrocompat)."""
        try:
            mf = path / ".equipe" / "MODE"
            if mf.exists():
                m = mf.read_text(encoding="utf-8", errors="replace").strip().lower()
                if m in ("local", "github"):
                    return m
        except Exception:
            pass
        try:
            if (path / ".equipe" / "GITHUB_TOKEN").exists():
                return "github"
        except Exception:
            pass
        return "local"

    _initial_mode = _mode_from_disk(settings.project_dir)
    app.state.settings = replace(settings, git_enabled=(_initial_mode == "github"),
                                  git_auto_branch=(_initial_mode == "github"),
                                  git_auto_commit=(_initial_mode == "github"))

    def set_project(path: Path) -> None:
        mode = _mode_from_disk(path)
        # Mise à jour des réglages git selon le mode
        settings = replace(cfg(), project_dir=path.resolve())
        if mode == "github":
            settings = replace(settings, git_enabled=True, git_auto_branch=True, git_auto_commit=True)
        else:
            settings = replace(settings, git_enabled=False, git_auto_branch=False, git_auto_commit=False)
        app.state.settings = settings
        app.state.last_exit = {}

    def log_path() -> Path:
        return EquipeStore(cfg().project_dir).path("runner.log")

    def proc_running() -> bool:
        proc = app.state.proc
        return proc is not None and proc.poll() is None

    def worker_alive() -> bool:
        poll_proc()
        if proc_running():
            return True
        try:
            store = EquipeStore(cfg().project_dir)
            if store.exists():
                return bool(_read_json(store.path("RUN_STATE.json")).get("running"))
        except Exception:
            pass
        return False

    def _git_guard() -> None:
        if worker_alive():
            raise HTTPException(status_code=409, detail="Mission en cours : arrête-la ou attends la fin avant les opérations Git manuelles.")

    def poll_proc() -> None:
        proc = app.state.proc
        if proc is not None and proc.poll() is not None and not app.state.last_exit:
            app.state.last_exit = {"returncode": proc.returncode, "ended_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        try:
            html = WEB_INDEX.read_text(encoding="utf-8")
        except FileNotFoundError:
            html = "<h1>Dashboard introuvable</h1>"
        return HTMLResponse(html)

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "project": str(cfg().project_dir), "model": cfg().model}

    @app.get("/api/state")
    def state() -> JSONResponse:
        poll_proc()
        return JSONResponse(build_state(cfg()))

    @app.get("/api/projects/browse")
    def projects_browse(path: str | None = Query(default=None)) -> JSONResponse:
        default = path
        if not default:
            cur = cfg().project_dir
            default = str(cur) if cur.exists() else str(Path.home())
        try:
            return JSONResponse(browse_directories(default))
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/github/status")
    def github_status_endpoint(probe: bool = Query(default=True)) -> JSONResponse:
        return JSONResponse(github_tools.status(probe_gh=probe))

    # ------------------------------------------------------------------ MCP (opencode.json du projet)
    @app.get("/api/mcp")
    def mcp_list_endpoint() -> JSONResponse:
        project = cfg().project_dir
        try:
            servers = mcp_tools.list_servers(project)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return JSONResponse({"ok": True, "servers": servers, "defaults": mcp_tools.available_defaults(project),
                             "config_path": str(project / "opencode.json")})

    @app.post("/api/mcp")
    def mcp_add_endpoint(req: MCPServerRequest) -> JSONResponse:
        project = cfg().project_dir
        try:
            if req.default:
                res = mcp_tools.add_default(project, req.default, enabled=req.enabled)
            else:
                res = mcp_tools.add_server(project, req.name, req.type, command=req.command, url=req.url,
                                           enabled=req.enabled, description=req.description)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        store = EquipeStore(project)
        if store.exists():
            store.append_journal("humain", "mcp", f"Ajout MCP « {res['name']} » ({res['server']['type']})")
        return JSONResponse(res)

    @app.delete("/api/mcp/{name}")
    def mcp_delete_endpoint(name: str) -> JSONResponse:
        project = cfg().project_dir
        try:
            res = mcp_tools.remove_server(project, name)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        if res.get("ok"):
            store = EquipeStore(project)
            if store.exists():
                store.append_journal("humain", "mcp", f"Retrait MCP « {name} »")
        return JSONResponse(res)

    @app.post("/api/project/select")
    def project_select(req: ProjectSelectRequest) -> JSONResponse:
        poll_proc()
        if proc_running():
            raise HTTPException(status_code=409, detail="Arrêtez la mission en cours avant de changer de répertoire.")
        raw = (req.path or "").strip()
        existed_before = False
        try:
            existed_before = _resolve_user_path(raw).exists()
            path = _prepare_project_dir(raw, create=req.create)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        store = EquipeStore(path)
        store.ensure_structure()
        set_project(path)
        github_result: dict[str, Any] | None = None
        if req.github and req.create and not existed_before:
            github_result = github_tools.create_and_push(
                path, repo_name=req.github_repo, private=req.github_private,
            )
            if github_result.get("ok"):
                store.append_journal("humain", "github", f"Dépôt GitHub créé : {github_result.get('url', '')} ({'privé' if github_result.get('private') else 'public'})")
            else:
                store.append_journal("humain", "github-erreur", str(github_result.get("error", ""))[:200])
        response: dict[str, Any] = {"project_dir": str(path), "created": not existed_before, "selected": True,
                                     "has_mission": bool(store.read_mission_text().strip()) and "<à remplir>" not in store.read_mission_text()}
        if github_result is not None:
            response["github"] = github_result
        return JSONResponse(response)

    @app.get("/api/run/status")
    def run_status() -> JSONResponse:
        poll_proc()
        store = EquipeStore(cfg().project_dir)
        rs = _read_json(store.path("RUN_STATE.json")) if store.exists() else {}
        proc = app.state.proc
        return JSONResponse({
            "managed": {"attached": proc is not None, "running": proc_running(),
                         "pid": proc.pid if proc is not None else None,
                         "returncode": proc.poll() if proc is not None else None},
            "last_exit": app.state.last_exit,
            "run_state": rs, "worker_alive": rs.get("running", False),
            "stop_requested": store.path("STOP").exists() if store.exists() else False,
            "log_tail": _tail(log_path(), lines=60),
            "log_path": str(log_path()),
        })

    @app.post("/api/run/start")
    def run_start(req: StartRequest) -> JSONResponse:
        poll_proc()
        if proc_running():
            raise HTTPException(status_code=409, detail="Une mission tourne déjà (processus géré par le dashboard).")
        # 1. Choisir / créer le répertoire du projet si fourni.
        if req.project_dir:
            try:
                path = _prepare_project_dir(req.project_dir, create=req.create_project)
            except FileNotFoundError as exc:
                raise HTTPException(status_code=404, detail=str(exc))
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc))
            set_project(path)
        project = cfg().project_dir
        if not project.exists():
            try:
                project = _prepare_project_dir(str(project), create=True)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc))
            set_project(project)
        store = EquipeStore(project)
        # Mode d'équipe : .equipe/MODE (local|github) sinon .equipe/GITHUB_TOKEN (rétrocompat)
        mode = _mode_from_disk(project)
        settings = replace(cfg())
        settings = replace(settings, git_enabled=(mode == "github"),
                           git_auto_branch=(mode == "github"),
                           git_auto_commit=(mode == "github"))
        app.state.settings = settings
        mission = (req.mission or "").strip()
        if req.fresh:
            if not mission:
                raise HTTPException(status_code=400, detail="Mission requise pour repartir de zéro (fresh).")
            store.archive_existing()
            store.ensure_structure()
        else:
            store.ensure_structure()
            existing = store.read_mission_text()
            if not mission and (not existing.strip() or "<à remplir>" in existing):
                raise HTTPException(status_code=400, detail="Aucune mission : saisissez une mission pour ce projet.")
        store.path("MODE").write_text(mode + "\n", encoding="utf-8")
        # Réinitialise l'état d'arrêt/erreur précédent sans toucher aux tâches.
        for marker in ("STOP", "BLOCAGE.md"):
            try:
                store.path(marker).unlink()
            except FileNotFoundError:
                pass
        cmd = [sys.executable, "-u", str(BASE_DIR / "main.py"), "run", "--project", str(project)]
        if mission:
            cmd += ["--mission", mission]
        demo_flag = cfg().dry_run if req.demo is None else req.demo
        if demo_flag:
            cmd += ["--demo"]
        lp = log_path()
        fh = lp.open("a", encoding="utf-8")
        fh.write(f"\n=== {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} démarrage mission (demo={demo_flag}) ===\n")
        fh.flush()
        proc = subprocess.Popen(cmd, cwd=str(BASE_DIR), stdout=fh, stderr=subprocess.STDOUT, start_new_session=True)
        fh.close()
        app.state.proc = proc
        app.state.last_exit = {}
        return JSONResponse({"started": True, "pid": proc.pid, "demo": demo_flag,
                             "project_dir": str(project), "log_path": str(lp)})

    @app.post("/api/mode")
    def set_mode(req: ModeRequest) -> JSONResponse:
        mode = (req.mode or "local").strip().lower()
        if mode not in ("local", "github"):
            raise HTTPException(status_code=400, detail="Mode inconnu (local ou github).")
        if worker_alive():
            raise HTTPException(status_code=409, detail="Mission en cours : le mode local/GitHub ne peut être changé qu'à l'arrêt.")
        store = EquipeStore(cfg().project_dir)
        store.ensure_structure()
        store.path("MODE").write_text(mode + "\n", encoding="utf-8")
        # Mise à jour des réglages : activer/désactiver git selon le mode
        settings = cfg()
        if mode == "github":
            settings = replace(settings, git_enabled=True, git_auto_branch=True, git_auto_commit=True)
        else:
            settings = replace(settings, git_enabled=False, git_auto_branch=False, git_auto_commit=False)
        app.state.settings = settings
        journal_label = "GitHub" if mode == "github" else "Local"
        store.append_journal("humain", "mode", f"Mode d'équipe réglé sur « {journal_label} »")
        return JSONResponse({"ok": True, "mode": mode, "label": journal_label, "settings": cfg().display()})

    @app.post("/api/tasks/{task_id}/approval")
    def task_approval(task_id: str, req: ApprovalRequest) -> JSONResponse:
        store = EquipeStore(cfg().project_dir)
        store.ensure_structure()
        task = store.get_task(task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="Tâche introuvable.")
        if task.statut != "review":
            raise HTTPException(status_code=409, detail="La tâche n'est pas en revue (validation humaine inutile).")
        rt = store.read_runtime(task_id)
        comment = (req.commentaire or "").strip()[:500]
        rt["approbation"] = {"decision": req.decision, "commentaire": comment, "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        store.write_runtime(task_id, rt)
        store.append_journal("humain", "approbation", f"{task_id} : {req.decision}" + (f" — {comment[:120]}" if comment else ""))
        store.add_chat("humain", f"[Validation {task_id}] {req.decision}" + (f" — {comment}" if comment else ""))
        return JSONResponse({"ok": True, "task_id": task_id, "decision": req.decision})

    @app.get("/api/chat")
    def chat_list() -> JSONResponse:
        store = EquipeStore(cfg().project_dir)
        return JSONResponse({"messages": store.list_chat(limit=200) if store.exists() else []})

    @app.post("/api/chat")
    def chat_post(req: ChatRequest) -> JSONResponse:
        store = EquipeStore(cfg().project_dir)
        store.ensure_structure()
        message = (req.message or "").strip()
        if not message:
            raise HTTPException(status_code=400, detail="Message vide.")
        try:
            entry = store.add_chat("humain", message)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        store.append_journal("humain", "chat", message[:160])
        return JSONResponse({"ok": True, "entry": entry, "messages": store.list_chat(limit=200)})

    @app.post("/api/run/pause")
    def run_pause() -> JSONResponse:
        poll_proc()
        if not worker_alive():
            raise HTTPException(status_code=409, detail="Aucune mission en cours à mettre en pause.")
        store = EquipeStore(cfg().project_dir)
        store.ensure_structure()
        store.path("PAUSE").write_text(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), encoding="utf-8")
        store.append_journal("humain", "pause-demande", "Pause demandée depuis le dashboard")
        return JSONResponse({"paused_requested": True})

    @app.post("/api/run/resume")
    def run_resume() -> JSONResponse:
        store = EquipeStore(cfg().project_dir)
        if store.exists():
            try:
                store.path("PAUSE").unlink()
            except FileNotFoundError:
                pass
            store.append_journal("humain", "reprise-demande", "Reprise demandée depuis le dashboard")
        return JSONResponse({"paused_requested": False})

    # ------------------------------------------------------------------ Git (manuel, lecture + ops sûres)
    @app.get("/api/git")
    def git_state() -> JSONResponse:
        return JSONResponse(git_tools.git_status(cfg().project_dir))

    @app.get("/api/git/diff")
    def git_diff_endpoint(commit: str | None = Query(default=None)) -> JSONResponse:
        return JSONResponse(git_tools.git_diff(cfg().project_dir, commit))

    @app.post("/api/git/init")
    def git_init_endpoint(req: GitInitRequest) -> JSONResponse:
        _git_guard()
        return JSONResponse(git_tools.init_repo(cfg().project_dir, initial_commit=req.initial_commit))

    @app.post("/api/git/commit")
    def git_commit_endpoint(req: GitCommitRequest) -> JSONResponse:
        _git_guard()
        return JSONResponse(git_tools.git_commit(cfg().project_dir, req.message, add_all=req.add_all))

    @app.post("/api/git/branch")
    def git_branch_endpoint(req: GitBranchRequest) -> JSONResponse:
        _git_guard()
        return JSONResponse(git_tools.git_create_branch(cfg().project_dir, req.name))

    @app.post("/api/git/checkout")
    def git_checkout_endpoint(req: GitCheckoutRequest) -> JSONResponse:
        _git_guard()
        return JSONResponse(git_tools.git_checkout(cfg().project_dir, req.branch))

    @app.post("/api/git/merge")
    def git_merge_endpoint(req: GitMergeRequest) -> JSONResponse:
        _git_guard()
        return JSONResponse(git_tools.git_merge(cfg().project_dir, req.branch))

    @app.post("/api/git/merge-abort")
    def git_merge_abort_endpoint() -> JSONResponse:
        _git_guard()
        return JSONResponse(git_tools.git_merge_abort(cfg().project_dir))

    @app.post("/api/git/revert-last")
    def git_revert_endpoint() -> JSONResponse:
        _git_guard()
        return JSONResponse(git_tools.git_revert_last(cfg().project_dir))

    @app.post("/api/git/revert-abort")
    def git_revert_abort_endpoint() -> JSONResponse:
        _git_guard()
        return JSONResponse(git_tools.git_revert_abort(cfg().project_dir))

    @app.post("/api/git/push")
    def git_push_endpoint(req: GitPushRequest) -> JSONResponse:
        _git_guard()
        if not req.confirm:
            raise HTTPException(status_code=400, detail="Confirmation requise pour pousser (confirm=true).")
        return JSONResponse(git_tools.git_push(cfg().project_dir, branch=req.branch, remote=req.remote))

    @app.get("/api/files")
    def files_list() -> JSONResponse:
        project = cfg().project_dir
        project_exists = project.exists()
        files: list[dict[str, Any]] = []
        if project_exists:
            store = EquipeStore(project)
            for rel in store.project_tree(max_entries=800):
                p = project / rel
                try:
                    st = p.stat()
                except OSError:
                    continue
                files.append({"path": rel, "size": st.st_size, "mtime": int(st.st_mtime),
                              "ext": p.suffix.lower().lstrip(".")})
        return JSONResponse({"project_dir": str(project), "exists": project_exists, "files": files,
                             "count": len(files), "nano_disponible": bool(shutil.which(os.environ.get("LUNA_NANO_BIN", "nano")))})

    @app.get("/api/file")
    def file_content(path: str = Query(default="")) -> JSONResponse:
        project = cfg().project_dir
        if not project.exists():
            raise HTTPException(status_code=404, detail="Répertoire de projet introuvable.")
        try:
            target, rel = editor_target(project, path)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        if not target.exists() or not target.is_file():
            raise HTTPException(status_code=404, detail="Fichier introuvable.")
        raw = target.read_bytes()[:200_000]
        binary = b"\x00" in raw[:4096]
        content = "" if binary else raw.decode("utf-8", errors="replace")
        return JSONResponse({"path": rel, "size": target.stat().st_size, "binary": binary,
                             "truncated": target.stat().st_size > len(raw), "content": content})

    @app.websocket("/ws/nano")
    async def nano_websocket(websocket: WebSocket, path: str = Query(default="")) -> None:
        """Session nano embarquée : PTY réel + WebSocket (sortie binaire, entrées/redimensionnement JSON)."""
        project = cfg().project_dir
        try:
            if not project.exists():
                raise ValueError("Répertoire de projet introuvable.")
            target, rel = editor_target(project, path)
        except ValueError as exc:
            await websocket.close(code=4400, reason=str(exc)[:110])
            return
        if not target.exists() or not target.is_file():
            await websocket.close(code=4404, reason="Fichier introuvable")
            return
        nano_bin = shutil.which(os.environ.get("LUNA_NANO_BIN", "nano"))
        if not nano_bin:
            await websocket.close(code=4404, reason="nano introuvable sur le serveur")
            return
        await websocket.accept()
        env = os.environ.copy()
        env["TERM"] = "xterm-256color"
        env.setdefault("LANG", "C.UTF-8")
        try:
            pid, master_fd = pty.fork()
        except OSError as exc:
            await websocket.close(code=1011, reason=f"PTY indisponible : {exc}"[:110])
            return
        if pid == 0:  # processus fils : devient nano en mode lecture seule (--view) dans le PTY
            try:
                os.chdir(str(project))
                os.execvpe(nano_bin, [nano_bin, "--view", rel], env)
            except Exception:
                os._exit(127)
        _set_pty_winsize(master_fd, 100, 30)
        os.set_blocking(master_fd, False)
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[bytes | None] = asyncio.Queue()

        def _on_readable() -> None:
            try:
                chunk = os.read(master_fd, 65536)
            except (BlockingIOError, InterruptedError):
                return
            except OSError:
                chunk = b""
            if not chunk:
                try:
                    loop.remove_reader(master_fd)
                except Exception:
                    pass
                queue.put_nowait(None)
            else:
                queue.put_nowait(chunk)

        loop.add_reader(master_fd, _on_readable)

        async def _sender() -> None:
            while True:
                chunk = await queue.get()
                if chunk is None:
                    break
                try:
                    await websocket.send_bytes(chunk)
                except Exception:
                    break

        async def _receiver() -> None:
            while True:
                try:
                    msg = await websocket.receive()
                except WebSocketDisconnect:
                    break
                except Exception:
                    break
                if msg.get("type") == "websocket.disconnect":
                    break
                text = msg.get("text")
                if text is None:
                    continue
                try:
                    obj = json.loads(text)
                except Exception:
                    continue
                kind = obj.get("type")
                if kind == "input":
                    data = str(obj.get("data", ""))
                    if data:
                        try:
                            os.write(master_fd, data.encode("utf-8", errors="ignore"))
                        except OSError:
                            break
                elif kind == "resize":
                    try:
                        _set_pty_winsize(master_fd, int(obj.get("cols", 100)), int(obj.get("rows", 30)))
                    except Exception:
                        pass
                elif kind == "close":
                    break

        sender_task = asyncio.create_task(_sender())
        receiver_task = asyncio.create_task(_receiver())
        try:
            await _wait_for_websocket_tasks(sender_task, receiver_task)
        finally:
            try:
                loop.remove_reader(master_fd)
            except Exception:
                pass
            try:
                os.close(master_fd)
            except OSError:
                pass
            await loop.run_in_executor(None, _terminate_pty_child, pid)
            try:
                await websocket.close()
            except Exception:
                pass

    @app.get("/shell", response_class=HTMLResponse)
    def shell_page() -> HTMLResponse:
        try:
            return HTMLResponse(WEB_SHELL.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return HTMLResponse("<h1>Page shell introuvable</h1>", status_code=404)

    @app.websocket("/ws/shell")
    async def shell_websocket(websocket: WebSocket) -> None:
        """Terminal bash interactif dans le répertoire du projet (fenêtre séparée)."""
        project = cfg().project_dir
        if not project.exists():
            await websocket.close(code=4404, reason="Répertoire de projet introuvable")
            return
        shell_bin = os.environ.get("LUNA_SHELL") or shutil.which("bash") or "/bin/sh"
        await websocket.accept()
        env = os.environ.copy()
        env["TERM"] = "xterm-256color"
        env.setdefault("LANG", "C.UTF-8")
        env["PS1"] = "\\[\\e[1;32m\\]luna\\[\\e[0m\\]:\\[\\e[1;34m\\]\\w\\[\\e[0m\\]\\$ "
        env["HISTFILE"] = "/dev/null"
        env["LUNA_PROJECT"] = str(project)
        try:
            pid, master_fd = pty.fork()
        except OSError as exc:
            await websocket.close(code=1011, reason=f"PTY indisponible : {exc}"[:110])
            return
        if pid == 0:
            try:
                os.chdir(str(project))
                os.execvpe(shell_bin, [shell_bin], env)
            except Exception:
                os._exit(127)
        _set_pty_winsize(master_fd, 110, 32)
        os.set_blocking(master_fd, False)
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[bytes | None] = asyncio.Queue()

        def _on_readable() -> None:
            try:
                chunk = os.read(master_fd, 65536)
            except (BlockingIOError, InterruptedError):
                return
            except OSError:
                chunk = b""
            if not chunk:
                try:
                    loop.remove_reader(master_fd)
                except Exception:
                    pass
                queue.put_nowait(None)
            else:
                queue.put_nowait(chunk)

        loop.add_reader(master_fd, _on_readable)

        async def _sender() -> None:
            while True:
                chunk = await queue.get()
                if chunk is None:
                    break
                try:
                    await websocket.send_bytes(chunk)
                except Exception:
                    break

        async def _receiver() -> None:
            while True:
                try:
                    msg = await websocket.receive()
                except WebSocketDisconnect:
                    break
                except Exception:
                    break
                if msg.get("type") == "websocket.disconnect":
                    break
                text = msg.get("text")
                if text is None:
                    continue
                try:
                    obj = json.loads(text)
                except Exception:
                    continue
                kind = obj.get("type")
                if kind == "input":
                    data = str(obj.get("data", ""))
                    if data:
                        try:
                            os.write(master_fd, data.encode("utf-8", errors="ignore"))
                        except OSError:
                            break
                elif kind == "resize":
                    try:
                        _set_pty_winsize(master_fd, int(obj.get("cols", 110)), int(obj.get("rows", 32)))
                    except Exception:
                        pass
                elif kind == "close":
                    break

        sender_task = asyncio.create_task(_sender())
        receiver_task = asyncio.create_task(_receiver())
        try:
            await _wait_for_websocket_tasks(sender_task, receiver_task)
        finally:
            try:
                loop.remove_reader(master_fd)
            except Exception:
                pass
            try:
                os.close(master_fd)
            except OSError:
                pass
            await loop.run_in_executor(None, _terminate_pty_child, pid)
            try:
                await websocket.close()
            except Exception:
                pass

    @app.post("/api/run/stop")
    def run_stop() -> JSONResponse:
        poll_proc()
        project = cfg().project_dir
        if not project.exists():
            raise HTTPException(status_code=404, detail="Aucun répertoire de projet actif.")
        store = EquipeStore(project)
        store.ensure_structure()
        store.path("STOP").write_text(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), encoding="utf-8")
        proc = app.state.proc
        if proc is not None and proc.poll() is None:
            try:
                os.kill(proc.pid, signal.SIGINT)
            except ProcessLookupError:
                pass
            deadline = time.time() + 6
            while time.time() < deadline and proc.poll() is None:
                time.sleep(0.15)
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
        return JSONResponse({"stop_requested": True, "managed": proc is not None,
                             "running": proc_running() if proc is not None else None})

    return app


def run_dashboard(settings: Settings) -> None:
    import uvicorn

    app = create_app(settings)
    print(f"Dashboard Luna : http://{settings.dashboard_host}:{settings.dashboard_port}  (projet initial: {settings.project_dir})")
    print("Projet modifiable/créable directement depuis le dashboard (bouton « Projet »).")
    uvicorn.run(app, host=settings.dashboard_host, port=settings.dashboard_port, log_level="info")
