"""Dashboard FastAPI temps réel pour l'équipe CrewAI (Luna Command Center).

Le dashboard est indépendant du répertoire depuis lequel on le lance : il expose un
sélecteur de projet (parcourir / créer un répertoire) et peut démarrer une mission
dans le répertoire choisi.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

from .settings import BASE_DIR, Settings
from .store import ROLE_LABELS, EquipeStore

WEB_INDEX = Path(__file__).resolve().parent / "web" / "index.html"


class StartRequest(BaseModel):
    mission: str | None = None
    fresh: bool = False
    demo: bool | None = None
    project_dir: str | None = None
    create_project: bool = True


class ProjectSelectRequest(BaseModel):
    path: str
    create: bool = False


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
        "run": run_state, "stop_requested": stop_requested,
        "files": store.project_tree(max_entries=40) if store.exists() else [],
    }


def create_app(settings: Settings) -> FastAPI:
    app = FastAPI(title="Équipe CrewAI — Luna Command Center", docs_url="/api/docs", redoc_url=None)
    app.state.settings = settings
    app.state.proc: subprocess.Popen | None = None
    app.state.last_exit: dict[str, Any] = {}

    def cfg() -> Settings:
        return app.state.settings

    def set_project(path: Path) -> None:
        app.state.settings = replace(app.state.settings, project_dir=path.resolve())
        app.state.last_exit = {}

    def log_path() -> Path:
        return EquipeStore(cfg().project_dir).path("runner.log")

    def proc_running() -> bool:
        proc = app.state.proc
        return proc is not None and proc.poll() is None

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

    @app.post("/api/project/select")
    def project_select(req: ProjectSelectRequest) -> JSONResponse:
        poll_proc()
        if proc_running():
            raise HTTPException(status_code=409, detail="Arrêtez la mission en cours avant de changer de répertoire.")
        raw = (req.path or "").strip()
        try:
            existed = _resolve_user_path(raw).exists()
            path = _prepare_project_dir(raw, create=req.create)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        store = EquipeStore(path)
        store.ensure_structure()
        set_project(path)
        return JSONResponse({"project_dir": str(path), "created": not existed, "selected": True,
                             "has_mission": bool(store.read_mission_text().strip()) and "<à remplir>" not in store.read_mission_text()})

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
