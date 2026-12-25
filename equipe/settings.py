"""Configuration de l'équipe CrewAI (modèle gpt-6-luna, sans clé OpenAI)."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field, replace
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent

for _candidate in (BASE_DIR / ".env", Path.cwd() / ".env"):
    if _candidate.exists():
        load_dotenv(_candidate, override=False)


MODE_PRESETS: dict[str, dict] = {
    # Cockpit : Git manuel (pas de branche ni de commit automatiques), pause/chat/shell/mémoire actifs
    "cockpit": {"git_auto_branch": False, "git_auto_commit": False, "require_approval": False},
    # Atelier : Git auto (branche mission + commit par tranche acceptée)
    "atelier": {"git_auto_branch": True, "git_auto_commit": True, "require_approval": False},
    # Amiral : Git auto + validation humaine obligatoire avant qu'une tâche passe à done
    "amiral": {"git_auto_branch": True, "git_auto_commit": True, "require_approval": True},
}
MODE_LABELS = {"cockpit": "Cockpit — Git manuel", "atelier": "Atelier — Git auto", "amiral": "Amiral — Git auto + validation humaine"}


def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def persist_env_key(key: str, env_path: Path | None = None) -> Path:
    """Enregistre OPENAI_API_KEY dans le .env local (chmod 600, ignoré par Git). Ne renvoie jamais la clé."""
    value = (key or "").strip()
    if not value:
        raise ValueError("Clé vide.")
    if any(ch in value for ch in ("\n", "\r", "\x00")):
        raise ValueError("Clé invalide (caractère de contrôle).")
    path = Path(env_path) if env_path is not None else (BASE_DIR / ".env")
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    replaced = False
    out: list[str] = []
    for line in lines:
        if re.match(r"^OPENAI_API_KEY=", line):
            if not replaced:
                out.append(f"OPENAI_API_KEY={value}")
                replaced = True
            # supprime les doublons éventuels
        else:
            out.append(line)
    if not replaced:
        out.append(f"OPENAI_API_KEY={value}")
    text = "\n".join(out).rstrip("\n") + "\n"
    tmp = path.with_name(path.name + ".tmp-luna")
    tmp.write_text(text, encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path


def _tools_from_env() -> dict[str, str]:
    tools: dict[str, str] = {}
    for key, value in os.environ.items():
        if key.startswith("TOOL_") and (value or "").strip():
            tools[key[5:].lower()] = value.strip()
    return tools


@dataclass
class Settings:
    project_dir: Path
    model: str = field(default_factory=lambda: _env("LLM_MODEL", "gpt-6-luna"))
    provider: str = field(default_factory=lambda: _env("LLM_PROVIDER", "openai"))
    base_url: str = field(default_factory=lambda: _env("LLM_BASE_URL", ""))
    # Clé facultative : LLM_API_KEY prioritaire, sinon OPENAI_API_KEY (à ajouter plus tard si besoin).
    api_key: str = field(default_factory=lambda: _env("LLM_API_KEY", "") or _env("OPENAI_API_KEY", ""))
    temperature: float = field(default_factory=lambda: float(_env("LLM_TEMPERATURE", "1") or 1))
    reasoning_effort: str = field(default_factory=lambda: (_env("LLM_REASONING_EFFORT", "high") or "high").lower())
    tools: dict[str, str] = field(default_factory=_tools_from_env)
    max_tokens: int = field(default_factory=lambda: int(_env("LLM_MAX_TOKENS", "4096") or 4096))
    max_cycles: int = field(default_factory=lambda: int(_env("TEAM_MAX_CYCLES", "40") or 40))
    max_retries: int = field(default_factory=lambda: int(_env("LLM_MAX_RETRIES", "2") or 2))
    command_timeout: int = field(default_factory=lambda: int(_env("TEAM_COMMAND_TIMEOUT", "120") or 120))
    cycle_pause: float = field(default_factory=lambda: float(_env("TEAM_CYCLE_PAUSE", "0.5") or 0.5))
    max_file_chars: int = field(default_factory=lambda: int(_env("TEAM_MAX_FILE_CHARS", "60000") or 60000))
    dashboard_host: str = field(default_factory=lambda: _env("DASHBOARD_HOST", "127.0.0.1"))
    dashboard_port: int = field(default_factory=lambda: int(_env("DASHBOARD_PORT", "8787") or 8787))
    # Mémoire partagée (même base SQLite compressée que le serveur MCP memoire-partagee / OpenCode)
    memory_enabled: bool = field(default_factory=lambda: _env("TEAM_MEMORY_ENABLED", "true").lower() not in ("0", "false", "no", "non", "off"))
    memory_db: Path = field(default_factory=lambda: Path(os.environ.get("MEMOIRE_DB") or _env("TEAM_MEMORY_DB", "") or (Path.home() / ".local" / "share" / "opencode" / "memoire_partagee.db")).expanduser())
    memory_context_chars: int = field(default_factory=lambda: int(_env("TEAM_MEMORY_CONTEXT_CHARS", "2400") or 2400))
    memory_limit: int = field(default_factory=lambda: int(_env("TEAM_MEMORY_LIMIT", "8") or 8))
    # Git automatique (branche par mission + commit par tranche acceptée)
    git_enabled: bool = field(default_factory=lambda: _env("TEAM_GIT_ENABLED", "true").lower() not in ("0", "false", "no", "non", "off"))
    git_auto_branch: bool = field(default_factory=lambda: _env("TEAM_GIT_AUTO_BRANCH", "true").lower() not in ("0", "false", "no", "non", "off"))
    git_auto_commit: bool = field(default_factory=lambda: _env("TEAM_GIT_AUTO_COMMIT", "true").lower() not in ("0", "false", "no", "non", "off"))
    mode: str = field(default_factory=lambda: _env("TEAM_MODE", "atelier").lower() or "atelier")
    require_approval: bool = field(default_factory=lambda: _env("TEAM_REQUIRE_APPROVAL", "false").lower() in ("1", "true", "yes", "oui", "on"))
    dry_run: bool = False

    def __post_init__(self) -> None:
        self.project_dir = Path(self.project_dir).expanduser().resolve()
        self.memory_db = Path(self.memory_db).expanduser()
        self.base_url = self.base_url.rstrip("/")
        if self.mode not in MODE_PRESETS:
            self.mode = "atelier"
        if self.reasoning_effort not in ("none", "minimal", "low", "medium", "high", "xhigh"):
            self.reasoning_effort = "high"

    def with_mode(self, mode: str | None = None) -> "Settings":
        """Retourne une copie des réglages avec le préréglage du mode choisi (cockpit|atelier|amiral)."""
        m = (mode or self.mode or "atelier").strip().lower()
        if m not in MODE_PRESETS:
            m = "atelier"
        return replace(self, mode=m, **MODE_PRESETS[m])

    @property
    def equipe_dir(self) -> Path:
        return self.project_dir / ".equipe"

    @property
    def effective_api_key(self) -> str:
        """Aucune clé OpenAI n'est requise : si LLM_API_KEY est vide, on envoie un marqueur neutre."""
        return self.api_key or "no-key-required"

    @property
    def model_label(self) -> str:
        return self.model

    def with_overrides(self, **kwargs) -> "Settings":
        clean = {k: v for k, v in kwargs.items() if v is not None}
        return replace(self, **clean)

    def display(self) -> dict:
        """Vue expurgée (jamais de clé) pour le dashboard."""
        return {
            "model": self.model,
            "provider": self.provider,
            "reasoning_effort": self.reasoning_effort,
            "tools": dict(self.tools),
            "base_url": self.base_url or "(endpoint OpenAI par défaut)",
            "project_dir": str(self.project_dir),
            "max_cycles": self.max_cycles,
            "dry_run": self.dry_run,
            "api_key_configuree": bool(self.api_key),
            "source_cle": "LLM_API_KEY" if _env("LLM_API_KEY") else ("OPENAI_API_KEY" if _env("OPENAI_API_KEY") else "aucune"),
            "memoire_activee": bool(self.memory_enabled),
            "memoire_db": str(self.memory_db) if self.memory_enabled else "",
            "git_actif": bool(self.git_enabled),
            "git_auto_branche": bool(self.git_auto_branch),
            "git_auto_commit": bool(self.git_auto_commit),
            "mode": self.mode,
            "mode_label": MODE_LABELS.get(self.mode, self.mode),
            "validation_humaine": bool(self.require_approval),
        }
