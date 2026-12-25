"""Gestion des serveurs MCP d'un projet : lecture/écriture du fichier `opencode.json` du projet.

Format mcp (OpenCode) :
  "mcp": {
    "nom": {"type": "local", "command": ["/chemin/python", "/chemin/serveur.py", "--arg"], "enabled": true},
    "autre": {"type": "remote", "url": "http://127.0.0.1:10240/mcp", "enabled": true}
  }
Aucun secret n'est ajouté ici (pas de headers/env) ; le reste du fichier opencode.json est préservé.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import unicodedata
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
CONFIG_NAME = "opencode.json"
DEFAULT_AGENTSWIRED_URL = "http://127.0.0.1:10240/mcp"


def _config_path(project_dir: Path | str) -> Path:
    return Path(project_dir).expanduser().resolve() / CONFIG_NAME


def _read_config(project_dir: Path | str) -> tuple[dict[str, Any], bool]:
    path = _config_path(project_dir)
    if not path.exists():
        return {"$schema": "https://opencode.ai/config.json"}, False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"{CONFIG_NAME} illisible (JSON invalide) : {exc.msg} (ligne {exc.lineno}). Corrige-le à la main avant d'ajouter un MCP.")
    except OSError as exc:
        raise ValueError(f"{CONFIG_NAME} illisible : {exc}")
    if not isinstance(data, dict):
        raise ValueError(f"{CONFIG_NAME} doit contenir un objet JSON.")
    return data, True


def _write_config(project_dir: Path | str, data: dict[str, Any]) -> Path:
    path = _config_path(project_dir)
    tmp = path.with_name(path.name + ".tmp-luna")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o644)
    except OSError:
        pass
    return path


def _mcp_dict(data: dict[str, Any]) -> dict[str, Any]:
    mcp = data.get("mcp")
    if mcp is None:
        return {}
    if not isinstance(mcp, dict):
        raise ValueError(f"Le champ « mcp » de {CONFIG_NAME} doit être un objet JSON.")
    return mcp


def clean_name(name: str) -> str:
    value = (name or "").strip()
    if not NAME_RE.match(value):
        raise ValueError("Nom MCP invalide (lettres/chiffres . _ - uniquement, 1 à 64 caractères).")
    return value


def _normalize_command(command: Any) -> list[str]:
    if isinstance(command, str):
        parts = shlex.split(command)
    elif isinstance(command, list):
        parts = [str(p) for p in command]
    else:
        parts = []
    parts = [p.strip() for p in parts if str(p).strip()]
    if not parts:
        raise ValueError("Commande locale vide (ex. /chemin/python /chemin/serveur.py --db …).")
    if any("\x00" in p for p in parts):
        raise ValueError("Commande invalide.")
    return parts


def _normalize_url(url: str) -> str:
    value = (url or "").strip()
    if not value:
        raise ValueError("URL MCP distante vide.")
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("URL MCP invalide (http:// ou https:// attendu).")
    return value


def _entry_summary(name: str, entry: Any) -> dict[str, Any]:
    if not isinstance(entry, dict):
        return {"name": name, "type": "unknown", "enabled": False, "command": [], "url": ""}
    kind = str(entry.get("type") or ("remote" if entry.get("url") else "local"))
    command = entry.get("command")
    if isinstance(command, str):
        command = shlex.split(command)
    elif not isinstance(command, list):
        command = []
    return {
        "name": name,
        "type": kind,
        "enabled": bool(entry.get("enabled", True)),
        "command": [str(c) for c in command],
        "url": str(entry.get("url") or ""),
    }


def list_servers(project_dir: Path | str) -> list[dict[str, Any]]:
    data, _ = _read_config(project_dir)
    mcp = _mcp_dict(data)
    return [_entry_summary(name, entry) for name, entry in sorted(mcp.items(), key=lambda kv: kv[0].lower())]


def _promptmanager_root() -> Path:
    return Path(__file__).resolve().parent.parent.parent


def default_template(project_dir: Path | str, key: str) -> dict[str, Any] | None:
    """Modèles prêts à l'emploi : memoire-partagee (local) et agentswired (remote)."""
    k = (key or "").strip().lower()
    if k in ("memoire", "memoire-partagee", "memory", "memoire_partagee"):
        root = _promptmanager_root() / "memoire_mcp"
        py = root / ".venv" / "bin" / "python"
        server = root / "mcp_server.py"
        db = Path.home() / ".local" / "share" / "opencode" / "memoire_partagee.db"
        if not (py.exists() and server.exists()):
            return None
        return {
            "key": "memoire-partagee", "name": "memoire-partagee", "type": "local",
            "command": [str(py), str(server), "--db", str(db)], "enabled": True,
            "description": "Mémoire long terme partagée (SQLite compressée) — memoire_mcp",
        }
    if k in ("agentswired", "wire", "agents-wired"):
        return {
            "key": "agentswired", "name": "agentswired", "type": "remote", "url": DEFAULT_AGENTSWIRED_URL,
            "enabled": True, "description": "AgentsWired (MCP Streamable HTTP local) — http://127.0.0.1:10240/mcp",
        }
    return None


def available_defaults(project_dir: Path | str) -> list[dict[str, Any]]:
    out = []
    for key in ("memoire-partagee", "agentswired"):
        tpl = default_template(project_dir, key)
        if tpl:
            out.append({k: v for k, v in tpl.items() if k != "key"})
    return out


def add_server(project_dir: Path | str, name: str, type_: str = "local", command: Any = None, url: str = "",
               enabled: bool = True, description: str = "") -> dict[str, Any]:
    project = Path(project_dir).expanduser().resolve()
    project.mkdir(parents=True, exist_ok=True)
    clean = clean_name(name)
    kind = (type_ or "local").strip().lower()
    if kind == "local":
        entry: dict[str, Any] = {"type": "local", "command": _normalize_command(command), "enabled": bool(enabled)}
    elif kind == "remote":
        entry = {"type": "remote", "url": _normalize_url(url), "enabled": bool(enabled)}
    else:
        raise ValueError("Type MCP invalide (local ou remote).")
    if description.strip():
        entry["description"] = description.strip()[:200]
    data, existed = _read_config(project)
    mcp = _mcp_dict(data)
    replaced = clean in mcp
    mcp[clean] = entry
    data["mcp"] = mcp
    if "$schema" not in data:
        data["$schema"] = "https://opencode.ai/config.json"
    path = _write_config(project, data)
    return {"ok": True, "name": clean, "server": _entry_summary(clean, entry), "replaced": replaced,
            "path": str(path), "created_file": not existed}


def add_default(project_dir: Path | str, key: str, enabled: bool = True) -> dict[str, Any]:
    tpl = default_template(project_dir, key)
    if tpl is None:
        raise ValueError(f"Modèle MCP indisponible : {key}")
    if tpl["type"] == "local":
        return add_server(project_dir, tpl["name"], "local", command=tpl["command"], enabled=enabled, description=tpl.get("description", ""))
    return add_server(project_dir, tpl["name"], "remote", url=tpl.get("url", ""), enabled=enabled, description=tpl.get("description", ""))


def remove_server(project_dir: Path | str, name: str) -> dict[str, Any]:
    project = Path(project_dir).expanduser().resolve()
    clean = clean_name(name)
    data, existed = _read_config(project)
    if not existed:
        return {"ok": False, "error": f"Aucun {CONFIG_NAME} dans ce projet."}
    mcp = _mcp_dict(data)
    if clean not in mcp:
        return {"ok": False, "error": f"Serveur MCP « {clean} » absent de {CONFIG_NAME}."}
    del mcp[clean]
    data["mcp"] = mcp
    path = _write_config(project, data)
    return {"ok": True, "name": clean, "path": str(path)}
