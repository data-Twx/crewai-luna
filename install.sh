#!/usr/bin/env bash
# Installation de l'équipe CrewAI — Python 3.13 recommandé.
set -euo pipefail
cd "$(dirname "$0")"

PYTHON_BIN="${PYTHON_BIN:-}"
if [ -z "$PYTHON_BIN" ]; then
  for candidate in python3.13 python3.12 python3.11 python3; do
    if command -v "$candidate" >/dev/null 2>&1; then
      version="$("$candidate" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")' 2>/dev/null || true)"
      case "$version" in
        3.11|3.12|3.13) PYTHON_BIN="$(command -v "$candidate")"; break ;;
      esac
    fi
  done
fi
if [ -z "$PYTHON_BIN" ]; then
  echo "Erreur : Python 3.11 à 3.13 introuvable (CrewAI 1.15.54 testé avec Python 3.13)." >&2
  echo "Astuce : installe uv puis 'uv python install 3.13', ou installe python3.13." >&2
  exit 1
fi
echo "→ Python utilisé : $PYTHON_BIN ($("$PYTHON_BIN" --version 2>&1))"
if [ ! -x .venv/bin/python ]; then
  "$PYTHON_BIN" -m venv .venv
fi
.venv/bin/python -m pip install --upgrade pip >/dev/null
.venv/bin/python -m pip install -r requirements.txt
if [ ! -f .env ]; then
  cp .env.example .env
  echo "→ Fichier .env créé depuis .env.example (à adapter : LLM_BASE_URL et/ou OPENAI_API_KEY)."
fi
echo "→ Installation terminée."
echo "  Test rapide sans LLM : .venv/bin/python main.py demo --project /tmp/equipe-demo --fresh"
echo "  Préflight LLM :        .venv/bin/python main.py check-llm"
echo "  Dashboard :            .venv/bin/python main.py dashboard --project /chemin/projet"
