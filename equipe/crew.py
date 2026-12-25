"""Agents CrewAI : coordinateur et codeurs (gpt-6-luna via endpoint compatible OpenAI)."""
from __future__ import annotations

import json
import os
import time
from typing import TypeVar

from pydantic import BaseModel, ValidationError

from .llm import build_crew_llm
from .prompts import (
    coder_description,
    coder_expected_output,
    coordinator_description,
    coordinator_expected_output,
)
from .schemas import (
    CoderResult,
    CoordinatorDecision,
    normalize_coder_payload,
    normalize_coordinator_payload,
)
from .settings import Settings
from .store import EquipeStore, TaskSheet

os.environ.setdefault("CREWAI_DISABLE_TELEMETRY", "true")
os.environ.setdefault("OTEL_SDK_DISABLED", "true")

T = TypeVar("T", bound=BaseModel)


class LLMInvocationError(RuntimeError):
    pass


def extract_json_object(text: str) -> dict:
    """Extrait le premier objet JSON valide d'une réponse LLM (tolère fences et texte autour)."""
    if not isinstance(text, str):
        text = str(text)
    raw = text.strip()
    if raw.startswith("```"):
        lines = raw.splitlines()
        if lines and lines[0].strip().startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        raw = "\n".join(lines).strip()
    try:
        obj = json.loads(raw)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass
    decoder = json.JSONDecoder()
    for idx, ch in enumerate(raw):
        if ch != "{":
            continue
        try:
            obj, _ = decoder.raw_decode(raw[idx:])
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            continue
    raise ValueError("Aucun objet JSON valide trouvé dans la réponse du modèle")


def _kickoff(settings: Settings, role: str, goal: str, backstory: str, description: str, expected_output: str) -> str:
    """Exécute un CrewAI Crew à un agent et une tâche, et retourne la sortie texte brute."""
    from crewai import Agent, Crew, Process, Task

    llm = build_crew_llm(settings)
    agent = Agent(
        role=role,
        goal=goal,
        backstory=backstory,
        llm=llm,
        verbose=False,
        allow_delegation=False,
        max_iter=3,
    )
    task = Task(description=description, expected_output=expected_output, agent=agent)
    crew = Crew(agents=[agent], tasks=[task], process=Process.sequential, verbose=False)
    result = crew.kickoff()
    raw = getattr(result, "raw", None)
    if raw is None:
        raw = str(result)
    return str(raw)


def _call_structured(settings: Settings, *, role: str, goal: str, backstory: str, description: str,
                     expected_output: str, model_cls: type[T], normalizer) -> T:
    correction = ""
    last_error = ""
    for attempt in range(max(0, settings.max_retries) + 1):
        prompt = description + correction
        try:
            raw = _kickoff(settings, role, goal, backstory, prompt, expected_output)
            payload = extract_json_object(raw)
            data = normalizer(payload)
            return model_cls.model_validate(data)
        except Exception as exc:  # erreur LLM, JSON ou validation
            last_error = f"{type(exc).__name__}: {exc}"
            preview = ""
            try:
                preview = str(raw)[:500]
            except Exception:
                pass
            correction = (
                "\n\n## CORRECTION REQUISE (tentative précédente invalide)\n"
                f"Erreur : {last_error}\n"
                f"Extrait de ta réponse précédente : {preview}\n"
                "Recommence et réponds UNIQUEMENT par un objet JSON valide, strictement conforme au schéma."
            )
            if attempt < settings.max_retries:
                time.sleep(0.4 * (attempt + 1))
    raise LLMInvocationError(f"Échec après {settings.max_retries + 1} tentative(s) : {last_error}")


def run_coordinator(settings: Settings, store: EquipeStore, cycle: int, memoire: str = "",
                    consignes_humaines: str = "") -> CoordinatorDecision:
    return _call_structured(
        settings,
        role="Coordinateur d'équipe logicielle",
        goal=("Découper la mission en tranches légères (≤ 30 min, ≤ 5 fichiers, testables), les assigner aux deux "
              "agents de codage, relire leurs rapports et tests, accepter/refuser, et conduire la mission jusqu'à "
              "son terme sans jamais écrire de code."),
        backstory=("Chef de projet technique expérimenté, rigoureux et juste. Tu ne codes pas : tu planifies, "
                   "découpes, priorises et vérifies. Tu écris toujours un JSON strict et tu ne déclares jamais une "
                   "tâche acceptée si le test a échoué."),
        description=coordinator_description(store, settings, cycle, memoire=memoire, consignes_humaines=consignes_humaines),
        expected_output=coordinator_expected_output(),
        model_cls=CoordinatorDecision,
        normalizer=normalize_coordinator_payload,
    )


def run_coder(settings: Settings, store: EquipeStore, task: TaskSheet, agent: str,
              attempt: int = 0, feedback: str = "", memoire: str = "") -> CoderResult:
    role_label = "Agent de codage 1" if agent == "agentCodage1" else "Agent de codage 2"
    result = _call_structured(
        settings,
        role=f"{role_label} (CrewAI)",
        goal=("Réaliser une seule tranche légère assignée : produire les fichiers complets autorisés, limiter les "
              "changements au périmètre de la fiche et fournir un JSON conforme au schéma."),
        backstory=("Développeur logiciel autonome et méticuleux. Tu respectes strictement les fichiers autorisés, "
                   "tu ne modifies que ce qui est demandé, tu fournis des contenus complets et tu signales "
                   "honnêtement tout blocage ou limite."),
        description=coder_description(store, settings, task, agent, attempt=attempt, feedback=feedback, memoire=memoire),
        expected_output=coder_expected_output(),
        model_cls=CoderResult,
        normalizer=normalize_coder_payload,
    )
    if not result.task_id:
        result.task_id = task.id
    return result
