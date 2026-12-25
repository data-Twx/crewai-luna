"""Dashboard FastAPI temps réel pour l'équipe CrewAI (Luna Command Center)."""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

from .settings import BASE_DIR, Settings
from .store import AGENTS, ROLE_LABELS, EquipeStore

WEB_INDEX = Path(__file__).resolve().parent / "web" / "index.html"


class StartRequest(BaseModel):
    mission: str | None = None
    fresh: bool = False
    demo: bool | None = None


def _read_json(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _tail(path: Path, lines: int = 40, max_chars: int = 4000) -> str:
    try:
        data = path.read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join(data[-lines:])[-max_chars:]
    except Exception:
        return ""


def build_state(settings: Settings) -> dict[str, Any]:
    store = EquipeStore(settings.project_dir)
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
    active = [t for t in tasks if t["statut"] in ("doing", "todo", "review")]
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
        "project_name": settings.project_dir.name,
        "settings": settings.display(),
        "mission": {"title": store.mission_title() if store.exists() else "—", "text": mission_text[:4000],
                    "is_template": is_template},
        "etat": etat or {"mission": "A_INITIALISER", "phase": "INIT"},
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

    def log_path() -> Path:
        return EquipeStore(settings.project_dir).path("runner.log")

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
        return {"status": "ok", "project": str(settings.project_dir), "model": settings.model}

    @app.get("/api/state")
    def state() -> JSONResponse:
        poll_proc()
        return JSONResponse(build_state(settings))

    @app.get("/api/run/status")
    def run_status() -> JSONResponse:
        poll_proc()
        store = EquipeStore(settings.project_dir)
        rs = _read_json(store.path("RUN_STATE.json"))
        proc = app.state.proc
        return JSONResponse({
            "managed": {"attached": proc is not None, "running": proc_running(),
                         "pid": proc.pid if proc is not None else None,
                         "returncode": proc.poll() if proc is not None else None},
            "last_exit": app.state.last_exit,
            "run_state": rs, "worker_alive": rs.get("running", False),
            "stop_requested": store.path("STOP").exists(),
            "log_tail": _tail(log_path(), lines=60),
            "log_path": str(log_path()),
        })

    @app.post("/api/run/start")
    def run_start(req: StartRequest) -> JSONResponse:
        poll_proc()
        if proc_running():
            raise HTTPException(status_code=409, detail="Une mission tourne déjà (processus géré par le dashboard).")
        store = EquipeStore(settings.project_dir)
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
                raise HTTPException(status_code=400, detail="Aucune mission : saisissez une mission ou renseignez .equipe/MISSION.md.")
        # Réinitialise l'état d'arrêt/erreur précédent sans toucher aux tâches.
        for marker in ("STOP", "BLOCAGE.md"):
            try:
                store.path(marker).unlink()
            except FileNotFoundError:
                pass
        cmd = [sys.executable, "-u", str(BASE_DIR / "main.py"), "run", "--project", str(settings.project_dir)]
        if mission:
            cmd += ["--mission", mission]
        demo_flag = settings.dry_run if req.demo is None else req.demo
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
        return JSONResponse({"started": True, "pid": proc.pid, "demo": demo_flag, "log_path": str(lp)})

    @app.post("/api/run/stop")
    def run_stop() -> JSONResponse:
        poll_proc()
        store = EquipeStore(settings.project_dir)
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
        return JSONResponse({"stop_requested": True, "managed": proc is not None, "running": proc_running() if proc is not None else None})

    return app


def run_dashboard(settings: Settings) -> None:
    import uvicorn

    app = create_app(settings)
    print(f"Dashboard Luna : http://{settings.dashboard_host}:{settings.dashboard_port}  (projet: {settings.project_dir})")
    uvicorn.run(app, host=settings.dashboard_host, port=settings.dashboard_port, log_level="info")
