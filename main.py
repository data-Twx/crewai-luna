#!/usr/bin/env python3
"""CLI de l'équipe CrewAI : lancer une mission, le dashboard, initialiser, tester le LLM.

Exemples :
  python main.py check-llm
  python main.py run --project /chemin/projet --mission "Créer une calculatrice Python avec tests"
  python main.py run --project /chemin/projet --mission-file mission.md --fresh
  python main.py dashboard --project /chemin/projet --port 8787
  python main.py run --project ./bac_a_sable --mission "Démo" --demo
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
from pathlib import Path

from equipe.llm import LLMConfigError, langchain_preflight, validate_llm_settings
from equipe.runner import TeamRunner
from equipe.settings import Settings, persist_env_key
from equipe.store import EquipeStore


def _build_settings(args) -> Settings:
    project = Path(getattr(args, "project", ".") or ".").expanduser()
    if not project.is_absolute():
        project = (Path.cwd() / project).resolve()
    overrides = {"project_dir": project}
    if getattr(args, "model", None):
        overrides["model"] = args.model
    if getattr(args, "base_url", None):
        overrides["base_url"] = args.base_url
    if getattr(args, "provider", None):
        overrides["provider"] = args.provider
    if getattr(args, "max_cycles", None):
        overrides["max_cycles"] = args.max_cycles
    if getattr(args, "host", None):
        overrides["dashboard_host"] = args.host
    if getattr(args, "port", None):
        overrides["dashboard_port"] = args.port
    if getattr(args, "demo", False):
        overrides["dry_run"] = True
    return Settings(project_dir=project, **{k: v for k, v in overrides.items() if k != "project_dir"})


def cmd_check_llm(args) -> int:
    settings = _build_settings(args)
    try:
        validate_llm_settings(settings)
        answer = langchain_preflight(settings)
    except LLMConfigError as exc:
        print(f"Configuration LLM incomplète : {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"Échec de connexion au modèle '{settings.model}' sur {settings.base_url} : {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(f"LLM OK — modèle={settings.model} provider={settings.provider} base_url={settings.base_url} réponse={answer!r}")
    return 0


def cmd_init(args) -> int:
    settings = _build_settings(args)
    store = EquipeStore(settings.project_dir)
    store.ensure_structure()
    if args.mission:
        store.write_mission(args.mission)
    print(f"Structure .equipe initialisée dans {store.root}")
    return 0


def cmd_run(args) -> int:
    settings = _build_settings(args)
    demo = bool(args.demo)
    if not demo:
        try:
            validate_llm_settings(settings)
            if not args.skip_llm_check:
                answer = langchain_preflight(settings)
                print(f"[LLM] préflight LangChain OK — {settings.model} via {settings.base_url} (réponse: {answer[:60]!r})")
        except LLMConfigError as exc:
            print(f"Configuration LLM incomplète : {exc}\nAstuce : utilisez --demo pour une démonstration locale sans LLM.", file=sys.stderr)
            return 2
        except Exception as exc:
            print(f"Préflight LLM en échec ({type(exc).__name__}: {exc}).\n"
                  "Vérifiez LLM_BASE_URL/LLM_MODEL/LLM_API_KEY, ou relancez avec --skip-llm-check ou --demo.", file=sys.stderr)
            return 1
    store = EquipeStore(settings.project_dir)
    runner = TeamRunner(settings, store, demo=demo)
    try:
        code = runner.run(mission=args.mission, fresh=args.fresh, mission_file=args.mission_file)
    except LLMConfigError as exc:
        print(f"Configuration LLM invalide : {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"Erreur de l'orchestrateur : {type(exc).__name__}: {exc}", file=sys.stderr)
        print(f"Consultez {store.path('BLOCAGE.md')} et {store.path('JOURNAL.md')}.", file=sys.stderr)
        return 1
    etat = store.read_etat()
    rs = {}
    try:
        rs = json.loads(store.path("RUN_STATE.json").read_text(encoding="utf-8"))
    except Exception:
        pass
    print(f"Mission: {etat.get('mission', '?')} (code {code}) — {etat.get('taches', '')}")
    if rs.get("exit_reason"):
        print(f"Raison: {rs.get('exit_reason')}")
    if etat.get("mission") == "TERMINEE":
        print(f"Rapport final : {store.path('RAPPORT_FINAL.md')}")
    elif etat.get("mission") in ("BLOQUEE", "ANNULEE"):
        print(f"Blocage / arrêt : {store.path('BLOCAGE.md')} — journal : {store.path('JOURNAL.md')}")
    return code


def cmd_set_key(args) -> int:
    """Enregistre durablement OPENAI_API_KEY dans crewai_equipe/.env (sans l'afficher)."""
    key = ""
    if getattr(args, "from_env", False):
        key = (os.environ.get("OPENAI_API_KEY") or "").strip()
        if not key:
            print("OPENAI_API_KEY est absente de ce terminal. Lance `crewai set-key` (sans --from-env) pour la saisir masquée.", file=sys.stderr)
            return 2
    else:
        try:
            key = getpass.getpass("OPENAI_API_KEY (saisie masquée, rien ne s'affiche) : ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nAnnulé.", file=sys.stderr)
            return 1
    if not key:
        print("Clé vide : rien enregistré.", file=sys.stderr)
        return 2
    try:
        path = persist_env_key(key)
    except Exception as exc:
        print(f"Impossible d'enregistrer la clé : {exc}", file=sys.stderr)
        return 1
    print(f"✓ OPENAI_API_KEY enregistrée dans {path} (chmod 600, ignorée par Git).")
    print("  Elle sera lue automatiquement par tous les lancements de `crewai`, même dans un nouveau terminal.")
    base_url = ""
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("LLM_BASE_URL="):
                base_url = line.split("=", 1)[1].strip()
    except OSError:
        pass
    if base_url:
        print(f"  ⚠ LLM_BASE_URL est non vide ({base_url}) : la clé sera envoyée à cet endpoint, pas à OpenAI.")
    print("  Teste avec : crewai check-llm")
    return 0


def cmd_dashboard(args) -> int:
    settings = _build_settings(args)
    store = EquipeStore(settings.project_dir)
    store.ensure_structure()
    from equipe.dashboard import run_dashboard
    run_dashboard(settings)
    return 0


def cmd_tui(args) -> int:
    settings = _build_settings(args)
    store = EquipeStore(settings.project_dir)
    store.ensure_structure()
    from equipe.tui import run_tui
    run_tui(settings, demo=bool(getattr(args, "demo", False)))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="equipe-luna", description="Équipe d'agents CrewAI (coordinateur + 2 codeurs) pilotée par gpt-6-luna, sans clé OpenAI.")
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p):
        p.add_argument("--project", default=".", help="Répertoire de projet (défaut : dossier courant ; pour dashboard : répertoire initial, modifiable/créable ensuite dans l'interface)")
        p.add_argument("--model", default=None, help="Modèle (défaut env LLM_MODEL ou gpt-6-luna)")
        p.add_argument("--base-url", dest="base_url", default=None, help="Endpoint compatible OpenAI (défaut env LLM_BASE_URL)")
        p.add_argument("--provider", default=None, help="Provider CrewAI (défaut env LLM_PROVIDER ou openai)")

    p_run = sub.add_parser("run", help="Lancer la mission (CrewAI ou démo)")
    common(p_run)
    p_run.add_argument("--mission", default=None, help="Texte de la mission")
    p_run.add_argument("--mission-file", default=None, help="Fichier contenant la mission")
    p_run.add_argument("--fresh", action="store_true", help="Archive l'ancien .equipe et repart de zéro")
    p_run.add_argument("--demo", action="store_true", help="Mode démonstration déterministe, sans LLM")
    p_run.add_argument("--max-cycles", dest="max_cycles", type=int, default=None, help="Nombre maximal de cycles (défaut env TEAM_MAX_CYCLES ou 40)")
    p_run.add_argument("--skip-llm-check", action="store_true", help="Ne pas faire le préflight LangChain avant le run")
    p_run.set_defaults(func=cmd_run)

    p_dash = sub.add_parser("dashboard", help="Lancer le dashboard web temps réel")
    common(p_dash)
    p_dash.add_argument("--host", default=None, help="Adresse d'écoute (défaut env DASHBOARD_HOST ou 127.0.0.1)")
    p_dash.add_argument("--port", type=int, default=None, help="Port (défaut env DASHBOARD_PORT ou 8787)")
    p_dash.add_argument("--demo", action="store_true", help="Les missions lancées depuis le dashboard seront en mode démo par défaut")
    p_dash.set_defaults(func=cmd_dashboard)

    p_tui = sub.add_parser("tui", aliases=["ui"], help="Interface terminal interactive (Luna TUI) — comme un OpenCode très basique")
    common(p_tui)
    p_tui.add_argument("--demo", action="store_true", help="Mode démonstration déterministe, sans LLM")
    p_tui.set_defaults(func=cmd_tui)

    p_init = sub.add_parser("init", help="Créer la structure .equipe dans un projet")
    common(p_init)
    p_init.add_argument("--mission", default=None, help="Mission initiale à écrire dans .equipe/MISSION.md")
    p_init.set_defaults(func=cmd_init)

    p_check = sub.add_parser("check-llm", help="Tester la connexion au modèle via LangChain")
    common(p_check)
    p_check.set_defaults(func=cmd_check_llm)

    p_key = sub.add_parser("set-key", help="Enregistrer durablement OPENAI_API_KEY dans crewai_equipe/.env")
    p_key.add_argument("--from-env", action="store_true", help="Lire OPENAI_API_KEY dans l'environnement courant au lieu d'une saisie masquée")
    p_key.set_defaults(func=cmd_set_key)

    p_demo = sub.add_parser("demo", help="Alias de run --demo")
    common(p_demo)
    p_demo.add_argument("--mission", default="Démo Luna : construire deux modules Python et leur test d'intégration")
    p_demo.add_argument("--mission-file", default=None)
    p_demo.add_argument("--fresh", action="store_true")
    p_demo.add_argument("--max-cycles", dest="max_cycles", type=int, default=None)
    p_demo.set_defaults(func=lambda a: cmd_run(argparse.Namespace(**{**vars(a), "demo": True, "skip_llm_check": True})))
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    sys.exit(main())
