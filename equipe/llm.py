"""Connexion au modèle gpt-6-luna SANS clé API OpenAI.

Le modèle est servi par un endpoint compatible OpenAI (LLM_BASE_URL) ; si aucune clé
n'est fournie via LLM_API_KEY, un marqueur neutre est envoyé. LangChain est utilisé
pour le préflight de connexion, CrewAI pour les agents.
"""
from __future__ import annotations

import logging
import os

from .settings import Settings

os.environ.setdefault("CREWAI_DISABLE_TELEMETRY", "true")
os.environ.setdefault("OTEL_SDK_DISABLED", "true")
logging.getLogger("crewai.llms.base_llm").setLevel(logging.ERROR)


class LLMConfigError(RuntimeError):
    pass


def validate_llm_settings(settings: Settings) -> None:
    """Aucune clé n'est exigée si LLM_BASE_URL pointe déjà vers un endpoint qui n'en demande pas.
    Si seule OPENAI_API_KEY (ou LLM_API_KEY) est fournie, l'endpoint OpenAI par défaut est utilisé.
    """
    if not settings.model:
        raise LLMConfigError("LLM_MODEL est vide (attendu : gpt-6-luna).")
    if not settings.base_url and not settings.api_key:
        raise LLMConfigError(
            "Configuration LLM incomplète : indiquez soit LLM_BASE_URL (endpoint compatible OpenAI qui sert "
            f"'{settings.model}', ex. http://127.0.0.1:4000/v1), soit OPENAI_API_KEY (ou LLM_API_KEY) pour utiliser "
            "l'endpoint OpenAI par défaut. Aucune clé n'est requise quand LLM_BASE_URL n'en demande pas."
        )


def build_crew_llm(settings: Settings):
    """Construit un LLM CrewAI pointé sur l'endpoint compatible OpenAI."""
    validate_llm_settings(settings)
    from crewai import LLM

    return LLM(
        model=settings.model,
        provider=settings.provider,
        base_url=settings.base_url or None,
        api_key=settings.effective_api_key,
        temperature=settings.temperature,
        # gpt-6-luna (et les modèles OpenAI récents) refusent max_tokens → max_completion_tokens
        max_completion_tokens=settings.max_tokens,
        reasoning_effort=settings.reasoning_effort,
    )


def langchain_preflight(settings: Settings, timeout: float = 30.0) -> str:
    """Test de connexion réel via LangChain (ChatOpenAI + prompt | llm | parser)."""
    validate_llm_settings(settings)
    from langchain_core.output_parsers import StrOutputParser
    from langchain_core.prompts import ChatPromptTemplate
    from langchain_openai import ChatOpenAI

    llm = ChatOpenAI(
        model=settings.model,
        base_url=settings.base_url or None,
        api_key=settings.effective_api_key,
        temperature=settings.temperature,
        reasoning_effort=settings.reasoning_effort,
        timeout=timeout,
        max_retries=0,
    )
    chain = ChatPromptTemplate.from_messages([
        ("system", "Tu es un test de connexion. Réponds uniquement par le mot OK."),
        ("human", "Confirme la connexion au modèle {model}."),
    ]) | llm | StrOutputParser()
    answer = chain.invoke({"model": settings.model})
    return (answer or "").strip()[:200]
