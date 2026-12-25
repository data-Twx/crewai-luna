#!/usr/bin/env bash
# Installation de l'équipe CrewAI — Python 3.13 recommandé — installe aussi la commande `crewai`.
set -euo pipefail
cd "$(dirname "$0")"
ROOT="$(pwd)"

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
  # Repli : Python 3.13 géré par uv (même hors PATH)
  for candidate in "$HOME"/.local/share/uv/python/cpython-3.13*/bin/python3.13; do
    if [ -x "$candidate" ]; then PYTHON_BIN="$candidate"; break; fi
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
  echo "→ Fichier .env créé depuis .env.example (à adapter : LLM_BASE_URL et/ou OPENAI_API_KEY, GITHUB_TOKEN optionnel)."
fi

# Commande `crewai` (lance Luna TUI dans le dossier courant)
chmod +x crewai
mkdir -p "$HOME/.local/bin"
ln -sf "$ROOT/crewai" "$HOME/.local/bin/crewai"
echo "→ Commande 'crewai' installée : $HOME/.local/bin/crewai → $ROOT/crewai"
case ":$PATH:" in
  *":$HOME/.local/bin:"*) echo "  Tu peux lancer le TUI depuis n'importe quel projet : crewai" ;;
  *) echo "  ⚠ $HOME/.local/bin n'est pas dans ton PATH : ajoute-le (export PATH=\"$HOME/.local/bin:\$PATH\") puis relance ton terminal." ;;
esac

echo "→ Installation terminée."
echo "  TUI :   cd /chemin/du/projet && crewai        (ou $ROOT/.venv/bin/python $ROOT/main.py tui --demo)"
echo "  Test :  $ROOT/.venv/bin/python $ROOT/main.py demo --project /tmp/equipe-demo --fresh"
echo "  Préflight LLM : $ROOT/.venv/bin/python $ROOT/main.py check-llm"
echo "  Dashboard :     $ROOT/.venv/bin/python $ROOT/main.py dashboard --project /chemin/projet"
