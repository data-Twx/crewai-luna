"""Schémas JSON attendus des agents (coordinateur et codeurs)."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class NewTaskSpec(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str | None = None
    titre: str
    assigne_a: Literal["agentCodage1", "agentCodage2"]
    priorite: str = "P0"
    depend_de: list[str] = Field(default_factory=list)
    serialize_avec: list[str] = Field(default_factory=list)
    fichiers_autorises: list[str] = Field(default_factory=list)
    test_commande: str = ""
    objectif: str = ""
    contexte: str = ""
    etapes: list[str] = Field(default_factory=list)
    livrable: str = ""
    criteres: list[str] = Field(default_factory=list)


class ReviewDecision(BaseModel):
    model_config = ConfigDict(extra="ignore")

    task_id: str
    decision: Literal["acceptee", "refusee"]
    commentaire: str = ""


class OutMessage(BaseModel):
    model_config = ConfigDict(extra="ignore")

    destinataire: Literal["agentCodage1", "agentCodage2"]
    type: str = "information"
    task_id: str = ""
    corps: str = ""


class ReassignDecision(BaseModel):
    model_config = ConfigDict(extra="ignore")

    task_id: str
    assigne_a: Literal["agentCodage1", "agentCodage2"]


class MemoryNote(BaseModel):
    model_config = ConfigDict(extra="ignore")

    content: str
    summary: str = ""
    tags: list[str] = Field(default_factory=list)
    kind: str = "note"
    importance: int = 3
    scope: str = "project"


class MemoryCleanupSuggestion(BaseModel):
    model_config = ConfigDict(extra="ignore")

    ref: str
    reason: str
    confidence: Literal["low", "medium", "high"] = "low"


class MemoryCleanupDecision(BaseModel):
    model_config = ConfigDict(extra="ignore")

    suggestions: list[MemoryCleanupSuggestion] = Field(default_factory=list)
    summary: str = ""


class CoordinatorDecision(BaseModel):
    model_config = ConfigDict(extra="ignore")

    phase: str = "EXECUTION"
    objectif_court: str = ""
    taches_a_creer: list[NewTaskSpec] = Field(default_factory=list)
    revues: list[ReviewDecision] = Field(default_factory=list)
    messages: list[OutMessage] = Field(default_factory=list)
    taches_a_annuler: list[str] = Field(default_factory=list)
    reassignations: list[ReassignDecision] = Field(default_factory=list)
    memoires: list[MemoryNote] = Field(default_factory=list)
    reponse_humain: str = ""
    terminer_mission: bool = False
    note: str = ""


class FileChange(BaseModel):
    model_config = ConfigDict(extra="ignore")

    chemin: str
    contenu: str = ""


class CoderResult(BaseModel):
    model_config = ConfigDict(extra="ignore")

    task_id: str = ""
    statut: Literal["termine", "bloque"] = "termine"
    resume: str = ""
    fichiers: list[FileChange] = Field(default_factory=list)
    commandes: list[str] = Field(default_factory=list)
    criteres: list[str] = Field(default_factory=list)
    limites: str = ""
    blocage: str = ""


class RunState(BaseModel):
    model_config = ConfigDict(extra="ignore")

    running: bool = False
    mode: str = "crewai"
    model: str = "gpt-6-luna"
    cycle: int = 0
    max_cycles: int = 0
    started_utc: str = ""
    updated_utc: str = ""
    pid: int = 0
    paused: bool = False
    exit_reason: str = ""
    last_error: str = ""
    last_action: str = ""
    memory_enabled: bool = False
    memory_context_chars: int = 0
    memory_last_ref: str = ""
    team_mode: str = ""
    git_branch: str = ""
    git_last_commit: str = ""


def _as_list(value: Any) -> list:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        return [value] if value.strip() else []
    return [value]


def normalize_coordinator_payload(payload: dict) -> dict:
    """Tolère les variations fréquentes de sortie LLM avant validation Pydantic."""
    data = dict(payload or {})
    for key in ("taches_a_creer", "revues", "messages", "taches_a_annuler", "reassignations", "memoires"):
        data[key] = _as_list(data.get(key))
    data["taches_a_annuler"] = [str(x) for x in data["taches_a_annuler"] if isinstance(x, (str, int))]
    memories = []
    for raw in data["memoires"]:
        if isinstance(raw, dict) and str(raw.get("content", "")).strip():
            m = dict(raw)
            m["tags"] = _as_list(m.get("tags"))
            m["content"] = str(m["content"])
            m["summary"] = str(m.get("summary", ""))
            m["kind"] = str(m.get("kind", "note") or "note")
            try:
                m["importance"] = max(1, min(int(m.get("importance", 3) or 3), 5))
            except Exception:
                m["importance"] = 3
            if m.get("scope") not in ("project", "global"):
                m["scope"] = "project"
            memories.append(m)
    data["memoires"] = memories
    reass = []
    for raw in data["reassignations"]:
        if isinstance(raw, dict) and raw.get("task_id") and raw.get("assigne_a") in ("agentCodage1", "agentCodage2"):
            reass.append(raw)
    data["reassignations"] = reass
    tasks = []
    for raw in data["taches_a_creer"]:
        if not isinstance(raw, dict):
            continue
        t = dict(raw)
        for list_key in ("depend_de", "serialize_avec", "fichiers_autorises", "etapes", "criteres"):
            t[list_key] = _as_list(t.get(list_key))
        if isinstance(t.get("fichiers_autorises"), str):
            t["fichiers_autorises"] = [t["fichiers_autorises"]]
        if t.get("assigne_a") not in ("agentCodage1", "agentCodage2"):
            t["assigne_a"] = "agentCodage1"
        if not t.get("titre"):
            t["titre"] = str(t.get("objectif") or t.get("tache") or "Tâche sans titre")[:120]
        tasks.append(t)
    data["taches_a_creer"] = tasks
    reviews = []
    for raw in data["revues"]:
        if isinstance(raw, dict) and raw.get("task_id"):
            r = dict(raw)
            dec = str(r.get("decision", "")).lower()
            r["decision"] = "acceptee" if dec in ("acceptee", "accepté", "accepte", "ok", "oui") else "refusee"
            reviews.append(r)
    data["revues"] = reviews
    msgs = []
    for raw in data["messages"]:
        if isinstance(raw, dict) and raw.get("destinataire") in ("agentCodage1", "agentCodage2"):
            msgs.append(raw)
    data["messages"] = msgs
    data["terminer_mission"] = bool(data.get("terminer_mission", False))
    return data


def normalize_coder_payload(payload: dict) -> dict:
    data = dict(payload or {})
    data["fichiers"] = _as_list(data.get("fichiers"))
    data["commandes"] = _as_list(data.get("commandes"))
    data["criteres"] = _as_list(data.get("criteres"))
    if data.get("statut") not in ("termine", "bloque"):
        data["statut"] = "termine"
    files = []
    for raw in data["fichiers"]:
        if isinstance(raw, dict) and raw.get("chemin") is not None:
            files.append({"chemin": str(raw["chemin"]), "contenu": str(raw.get("contenu", ""))})
    data["fichiers"] = files
    data["commandes"] = [str(c) for c in data["commandes"]]
    data["criteres"] = [str(c) for c in data["criteres"]]
    return data
