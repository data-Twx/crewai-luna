"""Protocole fichier `.equipe/` : mission, état, tâches, rapports, messages, journal.

Le dossier `.equipe/` est la source de vérité de l'équipe. Aucun secret n'y est écrit.
"""
from __future__ import annotations

import fnmatch
import json
import re
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

AGENTS = ("agentCodage1", "agentCodage2")
ROLE_LABELS = {"coordinateur": "Coordinateur", "agentCodage1": "Agent de codage 1", "agentCodage2": "Agent de codage 2"}
JOURNAL_HEADER = """# Journal de l'équipe (append only — ne rien supprimer)

Format : `| horodatage UTC | agent | événement | détail |`

| Horodatage UTC | Agent | Événement | Détail |
| --- | --- | --- | --- |
"""


def now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _stamp_compact() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%M-%S-%fZ")


def _slug(text: str, limit: int = 40) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "-", text.strip().lower()).strip("-")
    return (s or "message")[:limit]


def _parse_list(value: str) -> list[str]:
    value = (value or "").strip()
    if not value:
        return []
    if value.startswith("[") and value.endswith("]"):
        inner = value[1:-1].strip()
        if not inner:
            return []
        return [p.strip().strip("'\"") for p in inner.split(",") if p.strip()]
    return [p.strip() for p in value.split(",") if p.strip()]


def _format_list(values: Iterable[str]) -> str:
    items = [str(v).strip() for v in values if str(v).strip()]
    return "[" + ", ".join(items) + "]"


@dataclass
class TaskSheet:
    id: str
    titre: str
    statut: str = "todo"
    assigne_a: str = "agentCodage1"
    priorite: str = "P0"
    taille: str = "S"
    depend_de: list[str] = field(default_factory=list)
    serialize_avec: list[str] = field(default_factory=list)
    fichiers_autorises: list[str] = field(default_factory=list)
    test_commande: str = ""
    cree_utc: str = ""
    debut_utc: str = ""
    fin_utc: str = ""
    objectif: str = ""
    contexte: str = ""
    etapes: list[str] = field(default_factory=list)
    livrable: str = ""
    criteres: list[str] = field(default_factory=list)
    retour_revue: str = ""

    def __post_init__(self) -> None:
        if not self.cree_utc:
            self.cree_utc = now_utc()

    def render(self) -> str:
        lines = [
            f"# {self.id} — {self.titre}",
            f"- statut: {self.statut}",
            f"- assigne_a: {self.assigne_a}",
            f"- priorite: {self.priorite}",
            f"- taille: {self.taille}",
            f"- depend_de: {_format_list(self.depend_de)}",
            f"- serialize_avec: {_format_list(self.serialize_avec)}",
            "- fichiers_autorises:",
        ]
        lines += [f"  - {p}" for p in self.fichiers_autorises] or ["  - (aucun)"]
        lines += [
            f"- test_commande: {self.test_commande}",
            f"- cree_utc: {self.cree_utc}",
            f"- debut_utc: {self.debut_utc}",
            f"- fin_utc: {self.fin_utc}",
            "",
            "## Objectif",
            self.objectif or self.titre,
            "",
            "## Contexte et références",
            self.contexte or "(aucun)",
            "",
            "## Étapes suggérées",
        ]
        lines += [f"{i + 1}. {e}" for i, e in enumerate(self.etapes)] or ["1. (aucune)"]
        lines += ["", "## Livrable", self.livrable or "(voir objectif)", "", "## Critères d'acceptation"]
        lines += [f"- [ ] {c}" for c in self.criteres] or ["- [ ] (aucun)"]
        lines += ["", "## Retour de revue", self.retour_revue or "(en attente)"]
        return "\n".join(lines) + "\n"

    @classmethod
    def parse(cls, text: str) -> "TaskSheet":
        text = text.replace("\r\n", "\n")
        m = re.search(r"^#\s+(T-\d{4})\s+—\s+(.*)$", text, re.M)
        task_id = m.group(1) if m else "T-0000"
        titre = (m.group(2).strip() if m else "Sans titre")
        meta: dict[str, str] = {}
        lines = text.split("\n")
        fichiers: list[str] = []
        in_files = False
        for line in lines:
            if line.startswith("## "):
                break
            mf = re.match(r"^- ([a-zA-Z_]+):\s?(.*)$", line)
            if mf:
                key, value = mf.group(1), mf.group(2)
                if key == "fichiers_autorises":
                    if value.strip():
                        fichiers = _parse_list(value)
                    in_files = True
                else:
                    meta[key] = value.strip()
                    in_files = False
            elif in_files:
                ms = re.match(r"^\s+-\s+(.*)$", line)
                if ms and ms.group(1).strip() != "(aucun)":
                    fichiers.append(ms.group(1).strip())

        def section(name: str) -> str:
            mm = re.search(rf"^## {re.escape(name)}\s*\n(.*?)(?=^## |\Z)", text, re.M | re.S)
            return (mm.group(1).strip() if mm else "").strip()

        objectif = section("Objectif")
        contexte = section("Contexte et références")
        livrable = section("Livrable")
        retour = section("Retour de revue")
        if retour in ("(en attente)",):
            retour = ""
        etapes_raw = section("Étapes suggérées")
        etapes = []
        for l in etapes_raw.split("\n"):
            me = re.match(r"^\d+\.\s*(.*)$", l.strip())
            if me and me.group(1) != "(aucune)":
                etapes.append(me.group(1))
        crit_raw = section("Critères d'acceptation")
        criteres = []
        for l in crit_raw.split("\n"):
            mc = re.match(r"^- \[[ xX]\]\s*(.*)$", l.strip())
            if mc and mc.group(1) != "(aucun)":
                criteres.append(mc.group(1))
        assigne = meta.get("assigne_a", "agentCodage1")
        if assigne not in AGENTS:
            assigne = "agentCodage1"
        return cls(
            id=task_id,
            titre=titre,
            statut=meta.get("statut", "todo") or "todo",
            assigne_a=assigne,
            priorite=meta.get("priorite", "P0") or "P0",
            taille="S",
            depend_de=_parse_list(meta.get("depend_de", "")),
            serialize_avec=_parse_list(meta.get("serialize_avec", "")),
            fichiers_autorises=fichiers,
            test_commande=meta.get("test_commande", ""),
            cree_utc=meta.get("cree_utc", "") or now_utc(),
            debut_utc=meta.get("debut_utc", ""),
            fin_utc=meta.get("fin_utc", ""),
            objectif="" if objectif == titre else objectif,
            contexte="" if contexte == "(aucun)" else contexte,
            etapes=etapes,
            livrable="" if livrable == "(voir objectif)" else livrable,
            criteres=criteres,
            retour_revue="" if retour == "(aucun)" else retour,
        )


class EquipeStore:
    def __init__(self, project_dir: str | Path):
        self.project_dir = Path(project_dir).expanduser().resolve()
        self.root = self.project_dir / ".equipe"
        self.tasks_dir = self.root / "taches"
        self.recu_dir = self.root / "recu"
        self.messages_dir = self.root / "messages"
        self.verrous_dir = self.root / "verrous"
        self.bloquees_dir = self.root / "bloquees"
        self.archive_dir = self.root / "archive"
        self.runtime_dir = self.root / ".runtime"

    # ------------------------------------------------------------------ structure
    def exists(self) -> bool:
        return (self.root / "ETAT.md").exists()

    def ensure_structure(self) -> None:
        self.project_dir.mkdir(parents=True, exist_ok=True)
        for d in (self.root, self.tasks_dir, self.recu_dir, self.verrous_dir, self.bloquees_dir,
                  self.archive_dir, self.runtime_dir, self.messages_dir / "coordinateur" / "traites",
                  self.messages_dir / "agentCodage1" / "traites", self.messages_dir / "agentCodage2" / "traites"):
            d.mkdir(parents=True, exist_ok=True)
        if not self.path("JOURNAL.md").exists():
            self.path("JOURNAL.md").write_text(JOURNAL_HEADER, encoding="utf-8")
        if not self.path("BACKLOG.md").exists():
            self.path("BACKLOG.md").write_text("# Backlog des tranches\n\n", encoding="utf-8")
        if not self.path("RECURRENCE.md").exists():
            self.path("RECURRENCE.md").write_text("# Tâches récurrentes du coordinateur\n", encoding="utf-8")
        if not self.path("EQUIPE_WIRE.md").exists():
            self.path("EQUIPE_WIRE.md").write_text(
                "# Mapping AgentsWired (sans clés)\n\n- Statut MCP AgentsWired : non utilisé par l'orchestrateur CrewAI.\n",
                encoding="utf-8",
            )
        if not self.path("RAPPORT_FINAL.md").exists():
            self.path("RAPPORT_FINAL.md").write_text("# Rapport final de mission\n\n(en attente)\n", encoding="utf-8")
        if not self.path("MISSION.md").exists():
            self.path("MISSION.md").write_text("# Mission de l'équipe\n\n<à remplir>\n", encoding="utf-8")
        if not self.path("ETAT.md").exists():
            self.write_etat({
                "mission": "A_INITIALISER", "phase": "INIT", "cree_utc": now_utc(), "maj_utc": now_utc(),
                "objectif_court": "—", "agentCodage1": "attente", "agentCodage2": "attente",
                "coordinateur": "attente", "taches": "todo=0 doing=0 review=0 done=0 blocked=0 cancelled=0",
                "points_bloquants": "aucun", "dernier_rapport": "aucun",
            })

    def archive_existing(self) -> str | None:
        """Déplace un `.equipe` existant vers un dossier d'archive daté (pour --fresh)."""
        if not self.root.exists():
            return None
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        dest = self.project_dir / f".equipe.archive-{stamp}"
        n = 1
        while dest.exists():
            dest = self.project_dir / f".equipe.archive-{stamp}-{n}"
            n += 1
        shutil.move(str(self.root), str(dest))
        return dest.name

    def path(self, rel: str) -> Path:
        return self.root / rel

    # ------------------------------------------------------------------ mission / etat
    def prepare_mission(self, mission: str | None, fresh: bool = False, mode_label: str = "crewai") -> None:
        if fresh and self.root.exists():
            self.archive_existing()
        self.ensure_structure()
        mission = (mission or "").strip()
        current = self.read_mission_text()
        is_template = "<à remplir>" in current or not current.strip()
        if mission and (is_template or fresh):
            self.write_mission(mission)
        elif not self.read_mission_text().strip() or "<à remplir>" in self.read_mission_text():
            raise ValueError("Mission absente : fournissez --mission, --mission-file ou remplissez .equipe/MISSION.md")
        etat = self.read_etat()
        if etat.get("mission") in ("A_INITIALISER", "", "ANNULEE", "BLOQUEE", "EN_COURS", "EN_PAUSE") or fresh:
            etat.update({
                "mission": "EN_COURS", "phase": "INIT", "cree_utc": now_utc(), "maj_utc": now_utc(),
                "mode": mode_label,
            })
            self.write_etat(etat)

    def write_mission(self, mission: str) -> None:
        self.ensure_structure()
        first = next((l.strip() for l in mission.splitlines() if l.strip()), "Mission")
        title = first.lstrip("# ").strip()[:100] or "Mission"
        content = f"# Mission de l'équipe\n\n- objectif_court: {title}\n- cree_utc: {now_utc()}\n\n## Demande\n\n{mission.strip()}\n"
        self.path("MISSION.md").write_text(content, encoding="utf-8")

    def read_mission_text(self) -> str:
        p = self.path("MISSION.md")
        if not p.exists():
            return ""
        text = p.read_text(encoding="utf-8", errors="replace")
        m = re.search(r"^## Demande\s*\n(.*)$", text, re.M | re.S)
        return (m.group(1).strip() if m else text.strip())

    def mission_title(self) -> str:
        p = self.path("MISSION.md")
        if p.exists():
            m = re.search(r"^- objectif_court:\s*(.+)$", p.read_text(encoding="utf-8", errors="replace"), re.M)
            if m:
                return m.group(1).strip()
        return self.read_etat().get("objectif_court", "Mission")

    def read_etat(self) -> dict[str, str]:
        p = self.path("ETAT.md")
        etat: dict[str, str] = {}
        if not p.exists():
            return etat
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            m = re.match(r"^- ([a-zA-Z_0-9]+):\s?(.*)$", line)
            if m:
                value = m.group(2).strip()
                value = re.sub(r"\s{2,}#.*$", "", value).strip()
                etat[m.group(1)] = value
        return etat

    def write_etat(self, etat: dict[str, str]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        ordered = ["mission", "phase", "cree_utc", "maj_utc", "objectif_court", "agentCodage1", "agentCodage2",
                   "coordinateur", "taches", "prochaine_recurrence", "points_bloquants", "dernier_rapport", "mode", "cycle"]
        lines = ["# État de la mission", ""]
        used = set()
        for key in ordered:
            if key in etat:
                lines.append(f"- {key}: {etat[key]}")
                used.add(key)
        for key, value in etat.items():
            if key not in used:
                lines.append(f"- {key}: {value}")
        self.path("ETAT.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def update_etat(self, **fields: Any) -> dict[str, str]:
        etat = self.read_etat()
        for k, v in fields.items():
            if v is not None:
                etat[k] = str(v)
        etat["maj_utc"] = now_utc()
        self.write_etat(etat)
        return etat

    # ------------------------------------------------------------------ tasks
    def list_tasks(self) -> list[TaskSheet]:
        tasks = []
        if self.tasks_dir.exists():
            for p in sorted(self.tasks_dir.glob("T-*.md")):
                try:
                    tasks.append(TaskSheet.parse(p.read_text(encoding="utf-8", errors="replace")))
                except Exception:
                    continue
        tasks.sort(key=lambda t: t.id)
        return tasks

    def get_task(self, task_id: str) -> TaskSheet | None:
        for t in self.list_tasks():
            if t.id == task_id:
                return t
        return None

    def write_task(self, task: TaskSheet) -> None:
        self.tasks_dir.mkdir(parents=True, exist_ok=True)
        (self.tasks_dir / f"{task.id}.md").write_text(task.render(), encoding="utf-8")

    def next_task_id(self) -> str:
        mx = 0
        for t in self.list_tasks():
            m = re.match(r"T-(\d+)$", t.id)
            if m:
                mx = max(mx, int(m.group(1)))
        return f"T-{mx + 1:04d}"

    def journal_path(self) -> Path:
        return self.path("JOURNAL.md")

    def append_journal(self, agent: str, event: str, detail: str) -> None:
        self.ensure_structure()
        detail = re.sub(r"\s+", " ", str(detail)).replace("|", "/").strip()
        line = f"| {now_utc()} | {agent} | {event} | {detail[:500]} |\n"
        with self.journal_path().open("a", encoding="utf-8") as fh:
            fh.write(line)

    def read_journal(self, limit: int = 80) -> list[dict[str, str]]:
        p = self.journal_path()
        if not p.exists():
            return []
        rows = []
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("|") and "Horodatage" not in line and "---" not in line and "| Agent |" not in line:
                parts = [x.strip() for x in line.strip().strip("|").split("|")]
                if len(parts) >= 4:
                    rows.append({"ts": parts[0], "agent": parts[1], "event": parts[2], "detail": " | ".join(parts[3:])})
        return rows[-limit:]

    # ------------------------------------------------------------------ runtime / reports
    def runtime_path(self, task_id: str) -> Path:
        return self.runtime_dir / f"{task_id}.json"

    def read_runtime(self, task_id: str) -> dict[str, Any]:
        p = self.runtime_path(task_id)
        if p.exists():
            try:
                return json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                return {}
        return {}

    def write_runtime(self, task_id: str, data: dict[str, Any]) -> None:
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        self.runtime_path(task_id).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def write_report(self, agent: str, task: TaskSheet, statut: str, resume: str, fichiers: list[str],
                     commandes: list[dict[str, Any]], criteres: list[str], limites: str = "", diff_note: str = "") -> None:
        self.recu_dir.mkdir(parents=True, exist_ok=True)
        lines = [
            f"# Rapport — {task.id} ({agent})",
            f"- Tache: {task.id}",
            f"- Statut: {statut}",
            f"- Debut_utc: {task.debut_utc or task.cree_utc}",
            f"- Fin_utc: {now_utc()}",
            f"- Objectif atteint: {'oui' if statut == 'termine' else 'non'}",
            "",
            "## Résumé",
            resume or "(aucun résumé)",
            "",
            "## Fichiers modifiés ou créés",
        ]
        lines += [f"- {f}" for f in fichiers] or ["- (aucun)"]
        lines += ["", "## Commandes exécutées et résultats"]
        for c in commandes:
            out = (c.get("sortie", "") or "").replace("\n", " ")[:600]
            lines.append(f"- `{c.get('commande', '')}` → code {c.get('code', '?')} ; {out}")
        if not commandes:
            lines.append("- (aucune)")
        lines += ["", "## Critères d'acceptation"]
        lines += [f"- [ ] {c}" for c in criteres] or ["- (aucun)"]
        lines += ["", "## Limites, risques, suites proposées", limites or "(aucune)", ""]
        if diff_note:
            lines += ["## Différence par rapport à la fiche", diff_note, ""]
        (self.recu_dir / f"{task.id}.{agent}.md").write_text("\n".join(lines), encoding="utf-8")

    def read_report(self, task_id: str, agent: str) -> str:
        p = self.recu_dir / f"{task_id}.{agent}.md"
        return p.read_text(encoding="utf-8", errors="replace") if p.exists() else ""

    # ------------------------------------------------------------------ messages
    def send_message(self, sender: str, recipient: str, type_: str, task_id: str, corps: str) -> str:
        self.ensure_structure()
        box = self.messages_dir / recipient
        box.mkdir(parents=True, exist_ok=True)
        base = f"{_stamp_compact()}_{sender}_{_slug(task_id or type_)}"
        fname = base + ".md"
        n = 2
        while (box / fname).exists():
            fname = f"{base}-{n}.md"
            n += 1
        content = (
            f"De: {sender}\nA: {recipient}\nType: {type_}\nTache: {task_id}\nCorps: {corps.strip()}\n"
        )
        (box / fname).write_text(content, encoding="utf-8")
        return fname

    def _parse_message_file(self, path: Path, traite: bool) -> dict[str, str]:
        txt = path.read_text(encoding="utf-8", errors="replace")
        fields: dict[str, str] = {}
        for line in txt.splitlines():
            m = re.match(r"^(De|A|Type|Tache|Corps):\s?(.*)$", line)
            if m and m.group(1) not in fields:
                fields[m.group(1)] = m.group(2).strip()
        return {"de": fields.get("De", ""), "a": fields.get("A", ""), "type": fields.get("Type", ""),
                "tache": fields.get("Tache", ""), "corps": fields.get("Corps", ""), "fichier": path.name,
                "traite": traite, "ts": path.stat().st_mtime}

    def list_messages(self, recipient: str | None = None, limit: int = 60) -> list[dict[str, Any]]:
        recipients = [recipient] if recipient else ["coordinateur", *AGENTS]
        msgs: list[dict[str, Any]] = []
        for r in recipients:
            box = self.messages_dir / r
            if not box.exists():
                continue
            for p in sorted(box.glob("*.md")):
                msgs.append(self._parse_message_file(p, False))
            for p in sorted((box / "traites").glob("*.md")):
                msgs.append(self._parse_message_file(p, True))
        msgs.sort(key=lambda m: m.get("ts", 0), reverse=True)
        return msgs[:limit]

    def process_inbox(self, recipient: str) -> list[dict[str, str]]:
        """Lit puis déplace les messages non traités vers `traites/`."""
        box = self.messages_dir / recipient
        if not box.exists():
            return []
        traites = box / "traites"
        traites.mkdir(parents=True, exist_ok=True)
        out = []
        for p in sorted(box.glob("*.md")):
            msg = self._parse_message_file(p, False)
            out.append(msg)
            try:
                shutil.move(str(p), str(traites / p.name))
            except Exception:
                pass
        return out

    # ------------------------------------------------------------------ chat humain ↔ coordinateur
    def chat_path(self) -> Path:
        return self.path("CHAT.jsonl")

    def add_chat(self, sender: str, text: str) -> dict[str, Any]:
        self.ensure_structure()
        text = (text or "").strip()
        if not text:
            raise ValueError("Message vide.")
        if len(text) > 4000:
            text = text[:4000]
        entry = {"ts": now_utc(), "from": sender, "text": text}
        with self.chat_path().open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return entry

    def list_chat(self, limit: int = 120) -> list[dict[str, Any]]:
        p = self.chat_path()
        if not p.exists():
            return []
        entries: list[dict[str, Any]] = []
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                obj = json.loads(line)
                if isinstance(obj, dict) and obj.get("text"):
                    entries.append(obj)
            except Exception:
                continue
        return entries[-limit:]

    def _read_seen_human(self) -> int:
        p = self.runtime_dir / "chat_seen.json"
        try:
            return int(json.loads(p.read_text(encoding="utf-8")).get("human_seen", 0))
        except Exception:
            return 0

    def pending_human_chat(self) -> tuple[list[dict[str, Any]], int]:
        """Retourne (nouveaux messages humains non vus, total de messages humains)."""
        humans = [e for e in self.list_chat(limit=10000) if e.get("from") == "humain"]
        seen = max(0, self._read_seen_human())
        return humans[seen:], len(humans)

    def mark_human_chat_seen(self, total_humans: int) -> None:
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        (self.runtime_dir / "chat_seen.json").write_text(json.dumps({"human_seen": int(total_humans), "updated_utc": now_utc()}), encoding="utf-8")

    # ------------------------------------------------------------------ paths / views
    def refresh_views(self) -> dict[str, str]:
        tasks = self.list_tasks()
        counts = {k: 0 for k in ("todo", "doing", "review", "done", "blocked", "cancelled")}
        for t in tasks:
            counts[t.statut] = counts.get(t.statut, 0) + 1
        etat = self.read_etat()
        etat["taches"] = " ".join(f"{k}={counts.get(k, 0)}" for k in ("todo", "doing", "review", "done", "blocked", "cancelled"))
        for agent in AGENTS:
            doing = next((t for t in tasks if t.assigne_a == agent and t.statut in ("doing", "todo")), None)
            active = next((t for t in tasks if t.assigne_a == agent and t.statut == "doing"), None)
            review = next((t for t in tasks if t.assigne_a == agent and t.statut == "review"), None)
            if active:
                etat[agent] = f"actif — {active.id}"
            elif review:
                etat[agent] = f"revue — {review.id}"
            elif doing:
                etat[agent] = "attente"
            else:
                etat[agent] = "attente"
        mission = etat.get("mission", "EN_COURS")
        if etat.get("coordinateur") not in ("bloque", "termine"):
            etat["coordinateur"] = "actif" if mission == "EN_COURS" else ("termine" if mission == "TERMINEE" else mission.lower())
        blocked = [t.id for t in tasks if t.statut == "blocked"]
        etat["points_bloquants"] = ", ".join(blocked) if blocked else "aucun"
        etat["maj_utc"] = now_utc()
        self.write_etat(etat)
        self._write_backlog(tasks, counts)
        return etat

    def _write_backlog(self, tasks: list[TaskSheet], counts: dict[str, int]) -> None:
        lines = ["# Backlog des tranches", "", "## En cours"]
        doing = [t for t in tasks if t.statut == "doing"]
        lines.append("| ID | Priorité | Assigné à | Titre | Depuis (UTC) |" if doing else "| — | — | — | — | — |")
        lines.append("| --- | --- | --- | --- | --- |")
        for t in doing:
            lines.append(f"| {t.id} | {t.priorite} | {t.assigne_a} | {t.titre} | {t.debut_utc or '—'} |")
        lines += ["", "## Prêtes / à faire"]
        lines += ["| ID | Priorité | Assigné à | Dépend de | Titre |", "| --- | --- | --- | --- | --- |"]
        for t in tasks:
            if t.statut == "todo":
                lines.append(f"| {t.id} | {t.priorite} | {t.assigne_a} | {', '.join(t.depend_de) or '—'} | {t.titre} |")
        lines += ["", "## En revue"]
        review = [t for t in tasks if t.statut == "review"]
        lines.append("| ID | Assigné à | Titre |" if review else "| — | — | — |")
        lines.append("| --- | --- | --- |")
        for t in review:
            lines.append(f"| {t.id} | {t.assigne_a} | {t.titre} |")
        lines += ["", "## Bloquées"]
        blocked = [t for t in tasks if t.statut == "blocked"]
        lines.append("| ID | Assigné à | Titre |" if blocked else "| — | — | — |")
        lines.append("| --- | --- | --- |")
        for t in blocked:
            lines.append(f"| {t.id} | {t.assigne_a} | {t.titre} |")
        lines += ["", "## Terminées"]
        done = [t for t in tasks if t.statut == "done"]
        lines.append("| ID | Assigné à | Titre | Fin (UTC) |" if done else "| — | — | — | — |")
        lines.append("| --- | --- | --- | --- |")
        for t in done:
            lines.append(f"| {t.id} | {t.assigne_a} | {t.titre} | {t.fin_utc or '—'} |")
        lines += ["", f"Compteurs : {counts}", ""]
        self.path("BACKLOG.md").write_text("\n".join(lines), encoding="utf-8")

    # ------------------------------------------------------------------ helpers for coder context
    def project_tree(self, max_entries: int = 120) -> list[str]:
        ignored = {".equipe", ".git", "node_modules", ".venv", "venv", "__pycache__", ".mypy_cache", ".pytest_cache", "dist", "build"}
        out: list[str] = []
        if not self.project_dir.exists():
            return out
        for p in sorted(self.project_dir.rglob("*")):
            try:
                rel = p.relative_to(self.project_dir)
            except ValueError:
                continue
            if any(part in ignored or part.startswith(".equipe.archive") for part in rel.parts):
                continue
            if p.is_file():
                out.append(rel.as_posix())
                if len(out) >= max_entries:
                    break
        return out

    @staticmethod
    def normalize_rel(path: str) -> str:
        p = str(path).replace("\\", "/").strip()
        while p.startswith("./"):
            p = p[2:]
        return p.lstrip("/")

    def safe_project_path(self, rel: str) -> Path:
        rel = self.normalize_rel(rel)
        if not rel or ".." in Path(rel).parts:
            raise ValueError(f"Chemin interdit: {rel!r}")
        target = (self.project_dir / rel).resolve()
        root = self.project_dir.resolve()
        if target != root and root not in target.parents:
            raise ValueError(f"Chemin hors projet: {rel!r}")
        if rel.split("/")[0] == ".equipe":
            raise ValueError("Le dossier .equipe est réservé à la coordination")
        return target

    @staticmethod
    def path_allowed(rel: str, patterns: Iterable[str]) -> bool:
        rel = EquipeStore.normalize_rel(rel)
        for raw in patterns:
            pat = str(raw).replace("\\", "/").strip()
            if not pat:
                continue
            if pat.endswith("/"):
                if rel.startswith(pat) or rel == pat.rstrip("/"):
                    return True
            if fnmatch.fnmatchcase(rel, pat):
                return True
            if "/" not in pat and fnmatch.fnmatchcase(Path(rel).name, pat):
                return True
            if pat.endswith("/**") and rel.startswith(pat[:-3]):
                return True
        return False

    def reference_contents(self, patterns: list[str], hint_text: str = "", max_files: int = 6,
                           max_per_file: int = 6000, max_total: int = 16000) -> str:
        """Contenus en LECTURE SEULE des fichiers du projet hors périmètre d'écriture (ex. consigne.md, docs, configs).
        Priorise les fichiers mentionnés dans la tâche (hint_text), puis les autres fichiers texte du projet.
        """
        all_files = [f for f in self.project_tree(max_entries=500) if not self.path_allowed(f, patterns)]
        if not all_files:
            return ""
        hint = (hint_text or "").lower()
        def rank(rel: str) -> tuple[int, str]:
            base = rel.lower()
            mentioned = base in hint or Path(base).name in hint
            return (0 if mentioned else 1, rel)
        chunks: list[str] = []
        total = 0
        count = 0
        for rel in sorted(all_files, key=rank):
            if count >= max_files:
                break
            p = self.project_dir / rel
            try:
                raw = p.read_bytes()
            except Exception:
                continue
            if b"\x00" in raw[:2048]:
                continue
            text = raw.decode("utf-8", errors="replace")
            if not text.strip():
                continue
            if len(text) > max_per_file:
                text = text[:max_per_file] + "\n…[tronqué]"
            block = f"### {rel}\n```\n{text}\n```"
            if total + len(block) > max_total:
                if not chunks:
                    chunks.append(block[:max_total] + "\n…[tronqué]")
                else:
                    chunks.append("…[autres fichiers de référence tronqués]")
                break
            chunks.append(block)
            total += len(block)
            count += 1
        return "\n\n".join(chunks)

    def allowed_existing_contents(self, patterns: list[str], max_per_file: int = 8000, max_total: int = 24000) -> str:
        chunks: list[str] = []
        total = 0
        for rel in self.project_tree(max_entries=500):
            if not self.path_allowed(rel, patterns):
                continue
            p = self.project_dir / rel
            try:
                text = p.read_text(encoding="utf-8", errors="replace")
            except Exception:
                continue
            if len(text) > max_per_file:
                text = text[:max_per_file] + "\n…[tronqué]"
            block = f"### {rel}\n```\n{text}\n```"
            if total + len(block) > max_total:
                chunks.append("…[autres fichiers existants tronqués]")
                break
            chunks.append(block)
            total += len(block)
        return "\n\n".join(chunks) if chunks else "(aucun fichier existant dans le périmètre)"
