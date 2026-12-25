"""Boucle d'orchestration CrewAI : coordinateur → deux codeurs → revue → clôture.

- mode réel : agents CrewAI (LLM gpt-6-luna via endpoint compatible OpenAI, sans clé OpenAI)
- mode démo (--demo) : cerveau déterministe local pour visualiser le dashboard sans LLM
"""
from __future__ import annotations

import concurrent.futures
import fnmatch
import json
import os
import re
import shutil
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from dataclasses import replace
from typing import Any

from .demo_brain import demo_coder, demo_coordinator
from .git_tools import commit_task_files, ensure_mission_branch, git_status, init_repo
from .memory_store import MemoryStore
from .memory_cleanup import analyze_memory, write_report
from .schemas import (
    CoderResult,
    CoordinatorDecision,
    FileChange,
    NewTaskSpec,
    RunState,
)
from .settings import Settings
from .store import AGENTS, EquipeStore, TaskSheet, now_utc

MAX_TENTATIVES = 3
MAX_CREATIONS_PAR_CYCLE = 8

FORBIDDEN_COMMANDS = [
    (r"\bsudo\b", "sudo interdit"),
    (r"\bsu\s+-", "changement d'utilisateur interdit"),
    (r"\brm\s+-[a-zA-Z]*[rf][a-zA-Z]*\s+(/|~|\$HOME|\*)", "suppression récursive dangereuse interdite"),
    (r"\bmkfs\b", "formatage interdit"),
    (r"\bdd\s+if=", "dd interdit"),
    (r"\b(shutdown|reboot|poweroff|halt)\b", "arrêt système interdit"),
    (r"\bchmod\s+(-R\s+)?777\s+/", "chmod 777 sur / interdit"),
    (r":\s*\(\)\s*\{", "fork bomb interdite"),
    (r"\b(curl|wget)\b[^|]*\|\s*(sh|bash|zsh)\b", "téléchargement piped vers shell interdit"),
    (r">\s*/etc/", "écriture dans /etc interdite"),
    (r"\bgit\s+push\b", "git push interdit sans autorisation"),
    (r"\bgit\s+reset\s+--hard\b", "git reset --hard interdit"),
    (r"\bgit\s+clean\s+-[a-zA-Z]*f", "git clean -f interdit"),
]


def normalize_test_command(command: str) -> str:
    """Remplace un `python ...` initial par `python3 ...` si `python` est absent de l'environnement."""
    cmd = (command or "").strip()
    if not cmd or not re.match(r"^python(\s|$)", cmd):
        return cmd
    if shutil.which("python") is None and shutil.which("python3"):
        return re.sub(r"^python(?=\s|$)", "python3", cmd, count=1)
    return cmd


def command_is_forbidden(command: str) -> str | None:
    for pattern, reason in FORBIDDEN_COMMANDS:
        if re.search(pattern, command or "", re.IGNORECASE):
            return reason
    return None


def run_project_command(command: str, project_dir: Path, timeout: int, redact: str = "") -> dict[str, Any]:
    """Exécute une commande dans la racine du projet, avec garde-fous et timeout."""
    command = (command or "").strip()
    if not command:
        return {"commande": "", "code": 0, "sortie": "", "ok": True, "refusee": False}
    reason = command_is_forbidden(command)
    if reason:
        return {"commande": command, "code": 126, "sortie": f"Commande refusée par la garde : {reason}", "ok": False, "refusee": True}
    try:
        proc = subprocess.run(
            command,
            shell=True,
            cwd=str(project_dir),
            capture_output=True,
            text=True,
            errors="replace",
            timeout=max(1, timeout),
            executable="/bin/bash" if Path("/bin/bash").exists() else None,
        )
        out = (proc.stdout or "") + (("\n" if proc.stdout and proc.stderr else "") + (proc.stderr or "") if proc.stderr else "")
        code = proc.returncode
    except subprocess.TimeoutExpired:
        out = f"Timeout après {timeout} s"
        code = 124
    except Exception as exc:  # pragma: no cover - garde-fou
        out = f"Erreur d'exécution : {type(exc).__name__}: {exc}"
        code = 125
    if redact:
        out = out.replace(redact, "***")
    out = out.strip()
    if len(out) > 4000:
        out = out[:4000] + "\n…[sortie tronquée]"
    return {"commande": command, "code": code, "sortie": out, "ok": code == 0, "refusee": False}


def patterns_overlap(a: list[str], b: list[str]) -> bool:
    """Détection conservatrice de chevauchement entre deux listes de fichiers autorisés."""
    def prefix(pattern: str) -> str:
        p = pattern.replace("\\", "/").strip()
        while p.startswith("./"):
            p = p[2:]
        cut = len(p)
        for ch in "*?[":
            idx = p.find(ch)
            if idx != -1:
                cut = min(cut, idx)
        return p[:cut]

    for pa in a:
        for pb in b:
            pa_n, pb_n = pa.replace("\\", "/"), pb.replace("\\", "/")
            if pa_n == pb_n:
                return True
            if fnmatch.fnmatchcase(pb_n, pa_n) or fnmatch.fnmatchcase(pa_n, pb_n):
                return True
            pre_a, pre_b = prefix(pa_n), prefix(pb_n)
            if not pre_a or not pre_b:
                return True
            if pre_a.startswith(pre_b) or pre_b.startswith(pre_a):
                return True
    return False


class TeamRunner:
    def __init__(self, settings: Settings, store: EquipeStore | None = None, demo: bool = False):
        self.settings = settings
        self.store = store or EquipeStore(settings.project_dir)
        self.demo = demo or settings.dry_run
        self.state = RunState(
            running=False,
            mode="demo" if self.demo else "crewai",
            model=settings.model,
            cycle=0,
            max_cycles=settings.max_cycles,
            pid=os.getpid(),
            started_utc=now_utc(),
            updated_utc=now_utc(),
            memory_enabled=bool(settings.memory_enabled),
            memory_context_chars=0,
        )
        self.memory_block = ""

    # ------------------------------------------------------------------ state
    @property
    def state_path(self) -> Path:
        return self.store.path("RUN_STATE.json")

    @property
    def stop_path(self) -> Path:
        return self.store.path("STOP")

    def save_state(self, **fields: Any) -> None:
        for k, v in fields.items():
            if hasattr(self.state, k):
                setattr(self.state, k, v)
        self.state.updated_utc = now_utc()
        try:
            self.store.root.mkdir(parents=True, exist_ok=True)
            self.state_path.write_text(self.state.model_dump_json(indent=2), encoding="utf-8")
        except Exception:
            pass

    def stop_requested(self) -> bool:
        return self.stop_path.exists()

    # ------------------------------------------------------------------ mémoire partagée
    def _memory_store(self) -> MemoryStore | None:
        if not self.settings.memory_enabled:
            return None
        try:
            return MemoryStore(self.settings.memory_db, default_project=str(self.store.project_dir.resolve()))
        except Exception as exc:
            self.store.append_journal("coordinateur", "memoire-indisponible", f"{type(exc).__name__}: {str(exc)[:180]}")
            return None

    def load_memory_context(self) -> str:
        ms = self._memory_store()
        if ms is None:
            return ""
        mission = self.store.read_mission_text()
        query = (self.store.mission_title() + " " + mission[:700]).strip()
        try:
            block = ms.context(query, project=str(self.store.project_dir.resolve()),
                               limit=self.settings.memory_limit, max_chars=self.settings.memory_context_chars)
        except Exception as exc:
            self.store.append_journal("coordinateur", "memoire-erreur", f"lecture : {type(exc).__name__}: {str(exc)[:160]}")
            return ""
        if not block or block.startswith("Aucune mémoire"):
            return ""
        self.store.append_journal("coordinateur", "memoire-chargee", f"{len(block)} caractères de mémoire pertinente injectés")
        return block

    def _save_memory(self, content: str, summary: str = "", tags: list[str] | None = None, kind: str = "note",
                     importance: int = 3, scope: str = "project") -> str:
        ms = self._memory_store()
        if ms is None:
            return ""
        try:
            rec = ms.save(content, summary=summary, tags=tags or [], scope=scope,
                          project=str(self.store.project_dir.resolve()), source="crewai-runner",
                          kind=kind, importance=importance)
            ref = rec.get("ref", "")
            if ref:
                self.store.append_journal("coordinateur", "memoire", f"{ref} ({rec.get('kind')}) — {str(summary or content)[:160]}")
                self.state.memory_last_ref = ref
            return ref
        except ValueError as exc:
            self.store.append_journal("coordinateur", "memoire-refusee", str(exc)[:200])
            return ""
        except Exception as exc:
            self.store.append_journal("coordinateur", "memoire-erreur", f"écriture : {type(exc).__name__}: {str(exc)[:160]}")
            return ""

    def _maintain_memory(self, cycle: int) -> None:
        """Périodiquement, demande des suggestions de ménage sans toucher à la base."""
        if (self.demo or not self.settings.memory_enabled or not self.settings.memory_cleanup_enabled
                or cycle % self.settings.memory_cleanup_interval != 0):
            return
        ms = self._memory_store()
        if ms is None:
            return
        project = str(self.store.project_dir.resolve())
        try:
            report = analyze_memory(self.settings, ms.recent(limit=100, project=project), project)
            report["cycle"] = cycle
            report["generated_utc"] = now_utc()
            report_path = write_report(self.store.path("MEMORY_CLEANUP.json"), report)
            count = len(report.get("suggestions", []))
            self.store.append_journal(
                "coordinateur", "memoire-nettoyage",
                f"Analyse terminée : {report.get('analyzed', 0)} entrée(s), {count} suggestion(s); "
                f"aucune modification de la base. Rapport : {report_path.name}",
            )
        except Exception as exc:
            self.store.append_journal(
                "coordinateur", "memoire-nettoyage-erreur",
                f"{type(exc).__name__}: {str(exc)[:180]}",
            )

    def _consignes_en_attente(self) -> tuple[str, int]:
        try:
            msgs, total = self.store.pending_human_chat()
        except Exception:
            return "", 0
        if not msgs:
            return "", total
        text = "\n".join(f"- [{m.get('ts', '')}] humain : {str(m.get('text', ''))[:1000]}" for m in msgs[-10:])
        return text, total

    def wait_if_paused(self) -> None:
        """Pause coopérative : tant que `.equipe/PAUSE` existe, le runner attend (sans tuer le process)."""
        pause_path = self.store.path("PAUSE")
        if not pause_path.exists():
            return
        previous_phase = self.store.read_etat().get("phase", "EXECUTION")
        self.save_state(paused=True, last_action="Pause — en attente de consignes humaines")
        self.store.append_journal("coordinateur", "pause", "Pause demandée — en attente de consignes/reprise")
        try:
            self.store.update_etat(phase="PAUSE")
        except Exception:
            pass
        while pause_path.exists() and not self.stop_requested():
            time.sleep(0.4)
        self.save_state(paused=False)
        if self.stop_requested():
            return
        self.store.append_journal("coordinateur", "reprise", "Reprise après pause")
        try:
            self.store.update_etat(phase=previous_phase if previous_phase != "PAUSE" else "EXECUTION")
        except Exception:
            pass

    # ------------------------------------------------------------------ LLM wrappers
    def _call_coordinator(self, cycle: int, consignes_humaines: str = "") -> CoordinatorDecision:
        if self.demo:
            return demo_coordinator(self.store)
        from .crew import run_coordinator
        return run_coordinator(self.settings, self.store, cycle, memoire=self.memory_block, consignes_humaines=consignes_humaines)

    def _call_coder(self, task: TaskSheet, agent: str, attempt: int, feedback: str) -> CoderResult:
        if self.demo:
            return demo_coder(self.store, task, agent)
        from .crew import run_coder
        return run_coder(self.settings, self.store, task, agent, attempt=attempt, feedback=feedback, memoire=self.memory_block)

    # ------------------------------------------------------------------ mission start / reset
    def recover_previous_run(self) -> None:
        # Tâches laissées "doing" par un arrêt brutal : on les remet dans la file.
        for t in self.store.list_tasks():
            if t.statut == "doing":
                t.statut = "todo"
                t.debut_utc = ""
                self.store.write_task(t)
                lock = self.store.verrous_dir / f"{t.id}.lock"
                if lock.exists():
                    try:
                        lock.rmdir()
                    except OSError:
                        pass
                self.store.append_journal("coordinateur", "reprise", f"{t.id} remise en todo (tâche interrompue)")
                self.store.send_message("coordinateur", t.assigne_a, "information", t.id,
                                        "Tâche remise dans ta file après une interruption : reprends-la normalement.")

    # ------------------------------------------------------------------ coordinator decision
    def apply_coordinator_decision(self, decision: CoordinatorDecision) -> None:
        store = self.store
        etat = store.read_etat()
        # 1. Revues
        for review in decision.revues:
            task = store.get_task(review.task_id)
            if not task or task.statut != "review":
                continue
            rt = store.read_runtime(task.id)
            test = rt.get("test") or {}
            report_ok = (store.recu_dir / f"{task.id}.{task.assigne_a}.md").exists()
            accept = review.decision == "acceptee" and bool(test.get("ok")) and bool(test.get("commande")) and report_ok
            if accept and self.settings.require_approval:
                appr = rt.get("approbation") or {}
                human_decision = appr.get("decision")
                if human_decision == "acceptee":
                    rt.pop("en_attente_approbation", None)
                    rt.pop("approbation", None)
                elif human_decision == "refusee":
                    review.decision = "refusee"
                    review.commentaire = f"Refusée par validation humaine : {appr.get('commentaire') or 'sans motif'}"
                    rt.pop("en_attente_approbation", None)
                    rt.pop("approbation", None)
                    accept = False
                else:
                    if not rt.get("en_attente_approbation"):
                        rt["en_attente_approbation"] = True
                        store.write_runtime(task.id, rt)
                        store.append_journal("coordinateur", "approbation-attente",
                                             f"{task.id} prête — validation humaine requise")
                        store.send_message("coordinateur", task.assigne_a, "information", task.id,
                                           f"{task.id} est prête ; en attente de validation humaine avant d'être terminée.")
                    continue
            if accept:
                task.statut = "done"
                task.fin_utc = now_utc()
                store.write_task(task)
                rt["revue"] = {"decision": "acceptee", "commentaire": review.commentaire, "utc": now_utc()}
                store.write_runtime(task.id, rt)
                store.append_journal("coordinateur", "review-ok", f"{task.id} acceptée — {review.commentaire[:200]}")
                store.send_message("coordinateur", task.assigne_a, "revue", task.id,
                                   f"{task.id} acceptée. {review.commentaire}".strip())
                if self.settings.git_enabled and self.settings.git_auto_commit:
                    files = rt.get("fichiers") or []
                    commit = commit_task_files(self.store.project_dir, files, f"{task.id} — {task.titre}")
                    if commit.get("ok"):
                        self.state.git_last_commit = commit.get("sha", "")
                        store.append_journal("coordinateur", "git-commit",
                                             f"{task.id} → commit {commit.get('sha')} ({len(commit.get('files', []))} fichier(s))")
                    elif not commit.get("skipped"):
                        store.append_journal("coordinateur", "git-erreur", f"{task.id} : {str(commit.get('output', ''))[:200]}")
            else:
                reason = review.commentaire
                if review.decision == "acceptee":
                    if not report_ok:
                        reason = "Rapport manquant : tâche refusée."
                    elif not test.get("commande"):
                        reason = "Aucune commande de test exécutée : tâche refusée."
                    else:
                        reason = (
                            f"Test en échec (code {test.get('code', '?')}) : {str(test.get('sortie', ''))[:500]}. "
                            "Corrige et renvoie la tâche."
                        )
                note = f"[{now_utc()}] {reason or 'Refusée par le coordinateur.'}"
                task.retour_revue = ((task.retour_revue + "\n") if task.retour_revue else "") + note
                attempts = int(rt.get("tentatives", 0) or 0)
                if attempts >= MAX_TENTATIVES:
                    task.statut = "blocked"
                    store.write_task(task)
                    self._write_blocked_note(task, f"Tâche refusée {attempts} fois : {reason}")
                    store.append_journal("coordinateur", "blocage", f"{task.id} bloquée après {attempts} tentatives")
                    store.send_message("coordinateur", task.assigne_a, "blocage", task.id,
                                       f"{task.id} passe en blocked après {attempts} échecs : {reason}")
                else:
                    task.statut = "todo"
                    task.debut_utc = ""
                    task.fin_utc = ""
                    store.write_task(task)
                    store.append_journal("coordinateur", "review-refus", f"{task.id} renvoyée au codeur — {reason[:200]}")
                    store.send_message("coordinateur", task.assigne_a, "revue", task.id,
                                       f"{task.id} refusée — {reason} Reprends la fiche et corrige.")
                rt["revue"] = {"decision": "refusee", "commentaire": reason, "utc": now_utc()}
                store.write_runtime(task.id, rt)

        # 2. Annulations demandées
        for task_id in decision.taches_a_annuler:
            task = store.get_task(task_id)
            if task and task.statut in ("todo", "blocked", "doing"):
                task.statut = "cancelled"
                task.fin_utc = now_utc()
                store.write_task(task)
                store.append_journal("coordinateur", "annulation", f"{task_id} annulée")
                store.send_message("coordinateur", task.assigne_a, "information", task_id,
                                   f"{task_id} annulée par le coordinateur : ne la traite plus.")

        # 3. Réassignations (une tâche blocked est débloquée et remise en todo, même vers le même agent)
        valid_agents = set(AGENTS)
        for reass in decision.reassignations:
            task = store.get_task(reass.task_id)
            if not task or reass.assigne_a not in valid_agents or task.statut not in ("todo", "blocked"):
                continue
            old_agent = task.assigne_a
            changed = old_agent != reass.assigne_a
            was_blocked = task.statut == "blocked"
            if not changed and not was_blocked:
                continue
            reason = ""
            if was_blocked:
                note = store.bloquees_dir / f"{task.id}.md"
                try:
                    raw = note.read_text(encoding="utf-8", errors="replace")
                    m = re.search(r"## Raison\s*\n(.*?)(?:\n## |\Z)", raw, re.S)
                    reason = re.sub(r"\s+", " ", (m.group(1) if m else raw)).strip()[:400]
                    note.unlink()
                except OSError:
                    pass
                task.statut = "todo"
                task.debut_utc = ""
                task.fin_utc = ""
                task.retour_revue = ("Tâche débloquée et remise en file. " + (f"Raison du blocage précédent : {reason}. " if reason else "")
                                     + "Reprends la fiche ; les fichiers de référence sont fournis en lecture seule.")
                store.append_journal("coordinateur", "reprise", f"{task.id} débloquée → todo pour {reass.assigne_a}")
            if changed:
                task.assigne_a = reass.assigne_a
                store.append_journal("coordinateur", "reassignation", f"{task.id} {old_agent} → {task.assigne_a}")
            store.write_task(task)
            store.send_message("coordinateur", task.assigne_a, "information", task.id,
                               f"Tranche {'réassignée' if changed else 'débloquée'} : {task.id} — {task.titre}. Lis la fiche et exécute-la.")

        # 4. Création de tâches
        existing = {t.id for t in store.list_tasks()}
        used_ids = set(existing)

        def alloc_id(raw: str | None) -> str:
            candidate = (raw or "").strip()
            if re.fullmatch(r"T-\d{4}", candidate) and candidate not in used_ids:
                used_ids.add(candidate)
                return candidate
            n = 1
            for eid in used_ids:
                m = re.match(r"T-(\d+)$", eid)
                if m:
                    n = max(n, int(m.group(1)) + 1)
            while f"T-{n:04d}" in used_ids:
                n += 1
            new_id = f"T-{n:04d}"
            used_ids.add(new_id)
            return new_id

        created_ids: set[str] = set()
        for spec in decision.taches_a_creer[:MAX_CREATIONS_PAR_CYCLE]:
            files = [store.normalize_rel(f) for f in spec.fichiers_autorises if str(f).strip()]
            files = [f for f in files if f and ".." not in Path(f).parts]
            if not files:
                store.append_journal("coordinateur", "tache-rejetee", f"{spec.titre} : aucun fichier autorisé valide")
                continue
            new_id = alloc_id(spec.id)
            # Dépendances acceptées uniquement vers des tâches existantes ou créées dans ce lot.
            deps = [d for d in spec.depend_de if d in existing or d in used_ids]
            deps = [d for d in deps if d != new_id]
            priority = spec.priorite if spec.priorite in ("P0", "P1", "P2") else "P0"
            task = TaskSheet(
                id=new_id, titre=spec.titre[:120], statut="todo", assigne_a=spec.assigne_a,
                priorite=priority, taille="S", depend_de=deps,
                serialize_avec=[s for s in spec.serialize_avec if s in existing or s in used_ids],
                fichiers_autorises=files[:5], test_commande=normalize_test_command(spec.test_commande or ""),
                objectif=spec.objectif or spec.titre,
                contexte=spec.contexte, etapes=list(spec.etapes), livrable=spec.livrable,
                criteres=list(spec.criteres),
            )
            store.write_task(task)
            created_ids.add(new_id)
            store.append_journal("coordinateur", "creation", f"{new_id} créée pour {task.assigne_a} — {task.titre}")
            store.send_message("coordinateur", task.assigne_a, "information", task.id,
                               f"Nouvelle tranche assignée : {new_id} — {task.titre}. Lis .equipe/taches/{new_id}.md.")

        # 5. Messages
        for msg in decision.messages:
            store.send_message("coordinateur", msg.destinataire, msg.type or "information", msg.task_id, msg.corps)

        # 5 bis. Mémoire durable proposée par le coordinateur (max 5 par cycle, refus des secrets)
        for note in decision.memoires[:5]:
            self._save_memory(note.content, summary=note.summary, tags=note.tags, kind=note.kind,
                              importance=note.importance, scope=note.scope)

        # 5 ter. Réponse du coordinateur au chat humain
        if (decision.reponse_humain or "").strip():
            store.add_chat("coordinateur", decision.reponse_humain.strip())

        # 6. État / note
        if decision.objectif_court:
            etat["objectif_court"] = decision.objectif_court[:150]
        if decision.phase in ("INIT", "EXECUTION", "INTEGRATION"):
            etat["phase"] = decision.phase
            store.write_etat(etat)
        if decision.note:
            store.append_journal("coordinateur", "note", decision.note[:300])
        if decision.terminer_mission:
            tasks = store.list_tasks()
            active = [t for t in tasks if t.statut in ("todo", "doing", "review", "blocked")]
            done = [t for t in tasks if t.statut == "done"]
            if not active and done:
                self.finalize_mission()
            else:
                store.append_journal(
                    "coordinateur", "fin-refusee",
                    f"terminer_mission ignoré : {len(active)} tâche(s) active(s), {len(done)} terminée(s)",
                )

    # ------------------------------------------------------------------ coders
    def _write_blocked_note(self, task: TaskSheet, raison: str) -> None:
        path = self.store.bloquees_dir / f"{task.id}.md"
        path.write_text(
            f"# Blocage — {task.id}\n\n- Date UTC : {now_utc()}\n- Agent : {task.assigne_a}\n"
            f"- Titre : {task.titre}\n\n## Raison\n{raison}\n\n## Suite\nLe coordinateur décide : réassigner, annuler ou découper.\n",
            encoding="utf-8",
        )

    def _ready_tasks(self) -> list[TaskSheet]:
        tasks = self.store.list_tasks()
        done_ids = {t.id for t in tasks if t.statut == "done"}
        ready = [t for t in tasks if t.statut == "todo" and all(d in done_ids for d in t.depend_de)]
        rank = {"P0": 0, "P1": 1, "P2": 2}
        ready.sort(key=lambda t: (rank.get(t.priorite, 9), t.id))
        return ready

    def _select_for_coders(self) -> dict[str, TaskSheet]:
        selected: dict[str, TaskSheet] = {}
        taken_patterns: list[str] = []
        taken_ids: list[str] = []
        for task in self._ready_tasks():
            agent = task.assigne_a
            if agent in selected or agent not in AGENTS:
                continue
            if any(ser in taken_ids for ser in task.serialize_avec):
                continue
            if patterns_overlap(task.fichiers_autorises, taken_patterns):
                continue
            selected[agent] = task
            taken_patterns.extend(task.fichiers_autorises)
            taken_ids.append(task.id)
        return selected

    def _prepare_and_run_one(self, task: TaskSheet, agent: str) -> tuple[TaskSheet, CoderResult | None, str | None]:
        store = self.store
        rt = store.read_runtime(task.id)
        attempt = int(rt.get("tentatives", 0) or 0) + 1
        rt["tentatives"] = attempt
        rt["agent"] = agent
        store.write_runtime(task.id, rt)

        task.statut = "doing"
        task.debut_utc = now_utc()
        store.write_task(task)
        lock = store.verrous_dir / f"{task.id}.lock"
        try:
            lock.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        store.append_journal(agent, "prise", f"{task.id} — {task.titre} (tentative {attempt})")

        feedback_parts = []
        if task.retour_revue:
            feedback_parts.append("Retour de revue :\n" + task.retour_revue)
        prev_test = rt.get("test") or {}
        if prev_test and not prev_test.get("ok", True):
            feedback_parts.append(
                f"Dernier test (code {prev_test.get('code')}) : {prev_test.get('commande')}\n{str(prev_test.get('sortie', ''))[:2000]}"
            )
        feedback = "\n\n".join(feedback_parts)
        try:
            result = self._call_coder(task, agent, attempt, feedback)
            return task, result, None
        except Exception as exc:
            return task, None, f"{type(exc).__name__}: {exc}"

    def _apply_coder_result(self, task: TaskSheet, agent: str, result: CoderResult | None, error: str | None) -> None:
        store = self.store
        rt = store.read_runtime(task.id)
        attempt = int(rt.get("tentatives", 0) or 1)
        lock = store.verrous_dir / f"{task.id}.lock"
        violations: list[str] = []
        written: list[str] = []
        command_results: list[dict[str, Any]] = []

        if error is not None or result is None:
            cmd = {"commande": "(appel agent)", "code": 1, "sortie": error or "Erreur inconnue", "ok": False, "refusee": False}
            rt["test"] = cmd
            rt["violations"] = ["appel agent en échec"]
            store.write_runtime(task.id, rt)
            store.write_report(agent, task, "echec", f"Échec de l'agent : {error}", [], [cmd], list(task.criteres),
                               limites="L'agent n'a pas produit de sortie exploitable.")
            task.statut = "review"
            task.fin_utc = now_utc()
            store.write_task(task)
            store.append_journal(agent, "echec", f"{task.id} — erreur agent : {str(error)[:200]}")
            store.send_message(agent, "coordinateur", "blocage", task.id, f"Échec de l'agent sur {task.id} : {str(error)[:400]}")
            try:
                lock.rmdir()
            except OSError:
                pass
            return

        if result.statut == "bloque":
            store.write_report(agent, task, "bloque", result.resume or "Tâche bloquée",
                               [], [], list(task.criteres), limites=result.blocage or result.limites or "Blocage signalé")
            rt["test"] = {"commande": task.test_commande, "code": 3, "sortie": "Tâche bloquée par l'agent.", "ok": False, "refusee": False}
            store.write_runtime(task.id, rt)
            task.statut = "blocked"
            task.fin_utc = now_utc()
            store.write_task(task)
            self._write_blocked_note(task, result.blocage or result.resume or "Blocage signalé par l'agent.")
            store.append_journal(agent, "blocage", f"{task.id} — {str(result.blocage or result.resume)[:200]}")
            store.send_message(agent, "coordinateur", "blocage", task.id,
                               f"{task.id} bloquée : {str(result.blocage or result.resume)[:500]}")
            try:
                lock.rmdir()
            except OSError:
                pass
            return

        # Validation des fichiers (tout ou rien)
        planned: list[tuple[str, str, Path]] = []
        for fc in result.fichiers:
            rel = store.normalize_rel(fc.chemin)
            if not store.path_allowed(rel, task.fichiers_autorises):
                violations.append(f"écriture hors périmètre refusée : {fc.chemin}")
                continue
            try:
                target = store.safe_project_path(rel)
            except ValueError as exc:
                violations.append(str(exc))
                continue
            if len(fc.contenu) > self.settings.max_file_chars:
                violations.append(f"fichier trop volumineux ({len(fc.contenu)} caractères) : {rel}")
                continue
            planned.append((rel, fc.contenu, target))

        if violations:
            cmd = {"commande": "(écritures)", "code": 126, "sortie": " ; ".join(violations)[:1500], "ok": False, "refusee": True}
            rt["test"] = cmd
            rt["violations"] = violations
            store.write_runtime(task.id, rt)
            store.write_report(agent, task, "termine", result.resume or "Écritures rejetées", [], [cmd],
                               list(task.criteres), limites=" ; ".join(violations)[:1000])
            task.statut = "review"
            task.fin_utc = now_utc()
            store.write_task(task)
            store.append_journal(agent, "termine", f"{task.id} — écritures rejetées (périmètre/validation)")
            store.send_message(agent, "coordinateur", "information", task.id,
                               f"{task.id} prête pour revue mais écritures rejetées : {' ; '.join(violations)[:400]}")
            try:
                lock.rmdir()
            except OSError:
                pass
            return

        for rel, contenu, target in planned:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(contenu, encoding="utf-8")
            written.append(rel)

        # Commandes demandées par le coder (max 3)
        for command in result.commandes[:3]:
            res = run_project_command(command, self.store.project_dir, self.settings.command_timeout, self.settings.api_key)
            command_results.append(res)
            if not res["ok"]:
                break
        # Commande de test obligatoire de la fiche
        if task.test_commande:
            test_res = run_project_command(task.test_commande, self.store.project_dir, self.settings.command_timeout, self.settings.api_key)
        else:
            test_res = {"commande": "", "code": 127, "sortie": "Aucune commande de test fournie dans la fiche.", "ok": False, "refusee": False}
        all_results = command_results + [test_res]
        rt["test"] = test_res
        rt["violations"] = []
        rt["fichiers"] = written
        store.write_runtime(task.id, rt)

        limites = result.limites or ""
        if not written:
            limites = ("Aucun fichier fourni. " + limites).strip()
        store.write_report(agent, task, "termine", result.resume, written, all_results, result.criteres or list(task.criteres),
                           limites=limites)
        task.statut = "review"
        task.fin_utc = now_utc()
        store.write_task(task)
        ok = "OK" if test_res["ok"] else f"ÉCHEC code {test_res['code']}"
        store.append_journal(agent, "termine", f"{task.id} — {len(written)} fichier(s), test {ok}")
        store.send_message(agent, "coordinateur", "information", task.id,
                           f"{task.id} prête pour revue. Test {ok}. Rapport : .equipe/recu/{task.id}.{agent}.md")
        try:
            lock.rmdir()
        except OSError:
            pass

    def dispatch_coders(self) -> None:
        selected = self._select_for_coders()
        if not selected:
            return
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            futures = {pool.submit(self._prepare_and_run_one, task, agent): (task.id, agent)
                       for agent, task in selected.items()}
            outcomes = []
            for fut in concurrent.futures.as_completed(futures):
                task_id, agent = futures[fut]
                try:
                    outcomes.append(fut.result())
                except Exception as exc:  # pragma: no cover
                    outcomes.append((self.store.get_task(task_id), None, f"{type(exc).__name__}: {exc}"))
        # Application séquentielle dans l'ordre des IDs pour des rapports déterministes.
        outcomes.sort(key=lambda o: o[0].id if o[0] else "")
        for task, result, error in outcomes:
            if task is None:
                continue
            self._apply_coder_result(task, task.assigne_a, result, error)
        self.store.refresh_views()

    # ------------------------------------------------------------------ clôture
    def finalize_mission(self) -> None:
        store = self.store
        tasks = store.list_tasks()
        counts: dict[str, int] = {}
        for t in tasks:
            counts[t.statut] = counts.get(t.statut, 0) + 1
            store.send_message("coordinateur", t.assigne_a, "fin", t.id,
                               f"Mission terminée. Ta tâche {t.id} est {'terminée' if t.statut == 'done' else t.statut}. Merci, tu peux t'arrêter.")
        lines = [
            "# Rapport final de mission",
            "",
            f"- **Mission** : {store.mission_title()}",
            f"- **Date de début (UTC)** : {self.state.started_utc}",
            f"- **Date de fin (UTC)** : {now_utc()}",
            f"- **Mode** : {'démo déterministe (sans LLM)' if self.demo else 'CrewAI — modèle ' + self.settings.model}",
            f"- **Cycles utilisés** : {self.state.cycle} / {self.settings.max_cycles}",
            f"- **Projet** : `{self.settings.project_dir}`",
            "", "## Résultat", f"Mission terminée : {counts.get('done', 0)} tâche(s) terminée(s), {counts.get('cancelled', 0)} annulée(s).",
            "", "## Livrables et fichiers clés", "",
        ]
        seen_files: list[str] = []
        for t in tasks:
            rpt = store.read_report(t.id, t.assigne_a)
            m = re.search(r"## Fichiers modifiés ou créés\s*\n(.*?)(?=\n## |\Z)", rpt, re.S)
            if m:
                for line in m.group(1).strip().splitlines():
                    f = line.strip().lstrip("- ").strip()
                    if f and f != "(aucun)" and f not in seen_files:
                        seen_files.append(f)
        lines += [f"- `{f}`" for f in seen_files] or ["- (voir les rapports de tâches)"]
        lines += ["", "## Tâches et vérifications", "", "| ID | Agent | Statut | Test final |", "| --- | --- | --- | --- |"]
        for t in tasks:
            rt = store.read_runtime(t.id)
            test = rt.get("test") or {}
            badge = "OK" if test.get("ok") else f"échec (code {test.get('code', '?')})"
            lines.append(f"| {t.id} | {t.assigne_a} | {t.statut} | {badge} |")
        lines += [
            "", "## Limites et points non faits", "",
            "- Résultat produit par des agents IA : relire le code et les tests avant tout usage réel.",
            "- Aucun paiement réel, aucune donnée réelle, aucun secret n'a été utilisé.",
            "- Les commandes de test sont exécutées dans la racine du projet avec timeout et garde-fous.",
            "- L'API OpenAI n'est pas utilisée ; le modèle configuré est `" + self.settings.model + "` via LLM_BASE_URL.",
            "", "## Sécurité", "",
            "- Aucun secret écrit dans `.equipe/` ni dans le projet par l'orchestrateur.",
            "- Écritures limitées aux `fichiers_autorises` de chaque fiche de tâche.",
            "",
        ]
        # 6. Capitalisation automatique en mémoire partagée (projet)
        memory_ref = ""
        if self.settings.memory_enabled:
            task_lines = "; ".join(f"{t.id}:{t.statut}" for t in tasks[:12])
            tests_ok = sum(1 for t in tasks if (store.read_runtime(t.id).get("test") or {}).get("ok"))
            mission_short = store.read_mission_text()[:500].replace("\n", " ")
            memory_content = (
                f"Mission CrewAI terminée : « {store.mission_title()} ». "
                f"Demande : {mission_short} "
                f"Tâches : {counts.get('done', 0)} terminée(s)/{len(tasks)} ({task_lines}). "
                f"Tests OK : {tests_ok}/{len(tasks)}. Livrables : {', '.join(seen_files[:15]) or 'voir rapports'}. "
                f"Modèle : {self.settings.model}."
            )
            tags = ["crewai", "mission", re.sub(r"[^a-z0-9]+", "-", self.store.project_dir.name.lower()).strip("-") or "projet"]
            memory_ref = self._save_memory(memory_content, summary=f"Bilan mission : {store.mission_title()}"[:200],
                                           tags=tags, kind="mission", importance=4, scope="project")
        if memory_ref:
            lines += ["", "## Mémoire partagée", "",
                      f"- Bilan enregistré dans la mémoire partagée : `{memory_ref}` (base `{self.settings.memory_db}`)."]
        if self.settings.git_enabled:
            gs = git_status(self.settings.project_dir)
            if gs.get("is_repo"):
                last_sha = (gs.get("commits") or [{}])[0].get("sha", "—")
                lines += ["", "## Git", "",
                          f"- Branche : `{gs.get('branch', '')}` · dernier commit : `{last_sha}` · modifications non commitées : {len(gs.get('changed', []))}"]
        store.path("RAPPORT_FINAL.md").write_text("\n".join(lines), encoding="utf-8")
        store.append_journal("coordinateur", "fin", f"Mission TERMINEE — {counts.get('done', 0)} tâche(s) terminée(s)")
        etat = store.read_etat()
        etat.update({"mission": "TERMINEE", "phase": "TERMINEE", "coordinateur": "termine"})
        store.write_etat(etat)
        store.refresh_views()
        etat = store.read_etat()
        etat.update({"mission": "TERMINEE", "phase": "TERMINEE", "coordinateur": "termine"})
        store.write_etat(etat)
        self.save_state(running=False, paused=False, exit_reason="terminee", last_action="Mission terminée")

    def stop_mission(self, raison: str = "Arrêt demandé par l'utilisateur") -> None:
        store = self.store
        try:
            self.stop_path.unlink()
        except FileNotFoundError:
            pass
        store.append_journal("coordinateur", "arret", raison)
        try:
            self.store.path("PAUSE").unlink()
        except FileNotFoundError:
            pass
        for agent in AGENTS:
            store.send_message("coordinateur", agent, "fin", "MISSION", f"Arrêt de la mission : {raison}. Termine proprement ton tour.")
        etat = store.read_etat()
        etat.update({"mission": "ANNULEE", "phase": "ANNULEE", "coordinateur": "inactif"})
        store.write_etat(etat)
        store.refresh_views()
        etat = store.read_etat()
        etat.update({"mission": "ANNULEE", "phase": "ANNULEE", "coordinateur": "inactif"})
        store.write_etat(etat)
        self.save_state(running=False, paused=False, exit_reason="stop", last_action=raison)

    def block_mission(self, raison: str, detail: str = "", exit_reason: str = "bloquee") -> None:
        store = self.store
        try:
            store.path("PAUSE").unlink()
        except FileNotFoundError:
            pass
        store.path("BLOCAGE.md").write_text(
            f"# Blocage externe\n\n- Statut : BLOCAGE ACTIF\n- Date UTC : {now_utc()}\n- Raison : {raison}\n\n"
            f"## Détail\n{detail[:3000] or '(aucun)'}\n\n## Suite\nCorriger la cause puis relancer la mission (elle reprendra).\n",
            encoding="utf-8",
        )
        store.append_journal("coordinateur", "blocage", f"{raison} — {detail[:300]}")
        if self.settings.memory_enabled:
            self._save_memory(
                f"Mission CrewAI bloquée : « {store.mission_title()} » — raison : {raison}. Détail : {detail[:600]}. "
                f"À reprendre après résolution (projet {self.store.project_dir}).",
                summary=f"Piège/blocage mission : {raison}"[:200],
                tags=["crewai", "blocage", re.sub(r"[^a-z0-9]+", "-", self.store.project_dir.name.lower()).strip("-") or "projet"],
                kind="piege", importance=3, scope="project",
            )
        for agent in AGENTS:
            store.send_message("coordinateur", agent, "fin", "MISSION", f"Mission en pause : {raison}. Termine proprement ton tour.")
        etat = store.read_etat()
        etat.update({"mission": "BLOQUEE", "phase": "BLOQUEE", "coordinateur": "bloque"})
        store.write_etat(etat)
        store.refresh_views()
        etat = store.read_etat()
        etat.update({"mission": "BLOQUEE", "phase": "BLOQUEE", "coordinateur": "bloque"})
        store.write_etat(etat)
        self.save_state(running=False, paused=False, exit_reason=exit_reason, last_action=raison, last_error=detail[:1000])

    # ------------------------------------------------------------------ run
    def run(self, mission: str | None = None, fresh: bool = False, mission_file: str | None = None) -> int:
        store = self.store
        if mission_file:
            mission = Path(mission_file).expanduser().read_text(encoding="utf-8")
        existing_etat = store.read_etat() if store.exists() else {}
        already_done = existing_etat.get("mission") == "TERMINEE" and not fresh and not mission
        mode_label = "demo" if self.demo else "crewai"
        store.prepare_mission(mission, fresh=fresh, mode_label=mode_label)
        # Mode d'équipe : fichier .equipe/MODE prioritaire (local|github), sinon .equipe/GITHUB_TOKEN (rétrocompat).
        mode = "local"
        try:
            mode_file = store.path("MODE")
            if mode_file.exists():
                m = mode_file.read_text(encoding="utf-8", errors="replace").strip().lower()
                if m in ("local", "github"):
                    mode = m
                elif store.path("GITHUB_TOKEN").exists():
                    mode = "github"
            elif store.path("GITHUB_TOKEN").exists():
                mode = "github"
        except Exception:
            pass
        # Mettre à jour les réglages git en fonction du mode
        self.settings = replace(self.settings, git_enabled=(mode == "github"),
                                git_auto_branch=(mode == "github"),
                                git_auto_commit=(mode == "github"))
        self.state.team_mode = mode
        if already_done:
            print("Mission déjà TERMINEE (utilisez --fresh pour recommencer).")
            return 0
        if self.stop_path.exists():
            self.stop_path.unlink()
        try:
            store.path("PAUSE").unlink()
        except FileNotFoundError:
            pass
        try:
            store.path("BLOCAGE.md").unlink()
        except FileNotFoundError:
            pass
        self.recover_previous_run()
        self.memory_block = self.load_memory_context()
        if self.settings.git_enabled:
            if self.settings.git_auto_branch:
                gi = ensure_mission_branch(store.project_dir, store.mission_title(), fresh=fresh)
                if gi.get("ok"):
                    self.state.git_branch = gi.get("branch", "")
                    store.append_journal("coordinateur", "git",
                                         f"Branche {gi.get('branch') or '?'} ({'créée' if gi.get('created') else 'réutilisée'})")
                else:
                    store.append_journal("coordinateur", "git-erreur", str(gi.get("output", ""))[:220])
            else:
                ir = init_repo(store.project_dir)
                if ir.get("ok"):
                    gs = git_status(store.project_dir)
                    self.state.git_branch = gs.get("branch", "")
                    store.append_journal("coordinateur", "git",
                                         f"Dépôt prêt (branche {gs.get('branch') or '?'}) — Git manuel, aucun commit automatique")
                else:
                    store.append_journal("coordinateur", "git-erreur", str(ir.get("output", ""))[:220])
        etat = store.read_etat()
        etat.update({"mission": "EN_COURS", "coordinateur": "actif"})
        store.write_etat(etat)
        store.append_journal("coordinateur", "init", f"Run {'démo' if self.demo else 'CrewAI'} démarré — modèle {self.settings.model}")
        self.state.started_utc = now_utc()
        self.state.cycle = 0
        self.state.max_cycles = self.settings.max_cycles
        self.state.memory_enabled = bool(self.settings.memory_enabled)
        self.state.memory_context_chars = len(self.memory_block or "")
        self.save_state(running=True, paused=False, exit_reason="", last_error="", last_action="Initialisation")

        try:
            for cycle in range(self.settings.max_cycles):
                self.state.cycle = cycle + 1
                self.save_state(cycle=self.state.cycle, running=True, last_action=f"Cycle {cycle + 1} — consultation du coordinateur")
                self.wait_if_paused()
                if self.stop_requested():
                    self.stop_mission()
                    return 0
                consignes_text, total_humains = self._consignes_en_attente()
                if consignes_text:
                    self.save_state(last_action=f"Cycle {cycle + 1} — consignes humaines en cours d'analyse")
                decision = self._call_coordinator(cycle, consignes_text)
                if consignes_text:
                    store.mark_human_chat_seen(total_humains)
                    store.append_journal("coordinateur", "consignes-humaines", f"{consignes_text.count(chr(10)) + 1} message(s) humain(s) traité(s)")
                self.apply_coordinator_decision(decision)
                store.refresh_views()
                etat = store.read_etat()
                if etat.get("mission") == "TERMINEE":
                    return 0
                if self.stop_requested():
                    self.stop_mission()
                    return 0
                self.wait_if_paused()
                if self.stop_requested():
                    self.stop_mission()
                    return 0
                self.save_state(last_action=f"Cycle {cycle + 1} — exécution des codeurs")
                self.dispatch_coders()
                store.refresh_views()
                self.save_state(cycle=self.state.cycle, last_action=f"Cycle {cycle + 1} — revue des résultats au cycle suivant")
                self._maintain_memory(cycle + 1)
                if self.stop_requested():
                    self.stop_mission()
                    return 0
                if self.settings.cycle_pause > 0:
                    time.sleep(min(self.settings.cycle_pause, 2.0))
            self.block_mission(
                f"Budget de cycles atteint ({self.settings.max_cycles})",
                "La mission n'a pas atteint `TERMINEE` dans le nombre de cycles autorisés. Augmentez TEAM_MAX_CYCLES, "
                "vérifiez les tâches bloquées et le journal, puis relancez.",
                exit_reason="max_cycles",
            )
            return 2
        except KeyboardInterrupt:
            self.stop_mission("Interruption clavier")
            return 130
        except Exception as exc:
            detail = f"{type(exc).__name__}: {exc}"
            try:
                self.block_mission("Erreur d'exécution de l'orchestrateur", detail, exit_reason="erreur")
            except Exception:
                pass
            raise
