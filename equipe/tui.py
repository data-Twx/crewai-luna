"""Luna TUI — interface terminal interactive pour l'équipe CrewAI.

Utilisable comme un OpenCode très basique :
- taper une mission quand l'équipe est au repos → lance la mission dans le projet courant ;
- taper un message pendant qu'une mission tourne → l'envoie au coordinateur (chat humain) ;
- commandes `/…` pour tout piloter : projet, mode, pause/reprise, stop, git, fichiers, nano, shell, chat, aide.
- navigation par onglets (F1–F6) : Flux, Journal, Chat, Fichiers, Git, MCP.
- copie : glisser pour sélectionner + Ctrl+C, ou Ctrl+Y pour copier tout l'onglet actif.
- réouverture : une mission non terminée dans le dossier est reprise automatiquement.

Le runner tourne en sous-processus (`main.py run ...`) et le TUI observe `.equipe/` en temps réel.
"""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import time
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import Any

from rich.markup import escape
from rich.text import Text

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.widgets import Button, Footer, Input, OptionList, RichLog, Static, TabbedContent, TabPane
from textual.widgets.option_list import Option

from . import git_tools, github_tools, mcp_tools
from .dashboard import editor_target
from .memory_cleanup import load_report
from .settings import BASE_DIR, Settings
from .store import AGENTS, ROLE_LABELS, EquipeStore

HELP_TEXT = """Commandes Luna TUI
  Mission / chat
    <texte>                 au repos : lance une nouvelle mission (archive .equipe) · en cours : message au coordinateur
    /run <mission>          lancer une nouvelle mission (fresh)
    /continue               reprendre/relancer la mission existante sans archiver .equipe
    /chat <texte>           envoyer un message au coordinateur (même au repos)
    /logs                   ouvrir l'onglet Logs (journal du dernier run runner)
    /memory-cleanup         consulter les suggestions de nettoyage mémoire (validation manuelle)
    /copy                   copier tout l'onglet actif dans le presse-papiers
    /pause  /resume         pause coopérative / reprise (ou Ctrl+P)
    /stop                   arrêter la mission en cours
    /mode [local|github]   afficher ou changer le mode d'équipe (local/github)
    /approve <T-XXXX> [commentaire]   valider une tâche en revue
    /reject <T-XXXX> [commentaire]    refuser une tâche en revue
  Projet / fichiers
    /project <chemin>       changer de répertoire projet (créé si absent)
    /new <chemin>           idem (nouveau projet)
    /files                  rafraîchir et ouvrir l'onglet Fichiers (Entrée = nano lecture seule)
    /nano <chemin>          ouvrir un fichier dans nano --view (lecture seule, suspend le TUI)
    /cat <chemin>           afficher un fichier dans le chat (2 000 caractères max)
    /shell                  ouvrir un shell bash interactif dans le projet (Ctrl+S)
  Git
    /git                    état Git (onglet Git)
    /git init               initialiser le dépôt
    /git commit <message>   commiter toutes les modifications
    /git diff [sha]         afficher le diff courant ou d'un commit
    /git branch <nom>       créer et basculer sur une branche
    /git checkout <branche> basculer sur une branche
    /git merge <branche>    fusionner dans la branche courante
    /git revert             annuler le dernier commit (git revert)
    /git push               pousser la branche courante (tape explicite = confirmation)
  Divers
    /status                 résumé dans le chat · /help cette aide · /quit quitter (Ctrl+Q)
    Bouton [💻 Local seul]  clique pour basculer [🌐 GitHub (privé)] : lors d'un /project ou /new,
                            crée aussi le dépôt GitHub privé et pousse le commit initial
  MCP (opencode.json du projet)
    /mcp                    afficher l'onglet MCP (serveurs du projet + modèles disponibles)
    /mcp add <nom> local <commande…>      ajouter un serveur local (ex. /mcp add demo local /usr/bin/python /tmp/s.py)
    /mcp add <nom> remote <url>           ajouter un serveur distant (ex. /mcp add wire remote http://127.0.0.1:10240/mcp)
    /mcp add memoire-partagee | agentswired   modèles prêts à l'emploi
    /mcp remove <nom>       retirer un serveur MCP
Touches : F1 Flux · F2 Journal · F3 Chat · F4 Fichiers · F5 Git · F6 MCP · F7 Logs · Ctrl+R rafraîchir · Ctrl+P pause · Ctrl+S shell
Copie : Ctrl+Y (ou /copy) copie tout l'onglet actif · glisser la souris (ou Shift+glisser) pour sélectionner puis Ctrl+C
Réouverture : si une mission non terminée existe dans ce dossier, elle est reprise automatiquement
"""


def _read_json(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _short(text: Any, n: int = 120) -> str:
    s = str(text or "").replace("\n", " ")
    return s if len(s) <= n else s[: n - 1] + "…"


def _fmt_size(n: Any) -> str:
    try:
        n = int(n)
    except Exception:
        return ""
    if n < 1024:
        return f"{n} o"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} Ko"
    return f"{n / 1048576:.2f} Mo"


def _read_mode_file(project_dir: Path) -> str | None:
    """Retourne 'local' ou 'github' selon le fichier .equipe/MODE (prioritaire) puis .equipe/GITHUB_TOKEN (rétrocompat)."""
    try:
        mf = project_dir / ".equipe" / "MODE"
        if mf.exists():
            m = mf.read_text(encoding="utf-8", errors="replace").strip().lower()
            if m in ("local", "github"):
                return m
    except Exception:
        pass
    try:
        if (project_dir / ".equipe" / "GITHUB_TOKEN").exists():
            return "github"
    except Exception:
        pass
    return None


class LunaTUI(App):
    TITLE = "Luna TUI — Équipe CrewAI"
    SUB_TITLE = "coordinateur + 2 codeurs"
    ENABLE_COMMAND_PALETTE = False

    CSS = """
    Screen { background: #070912; color: #e8edff; }
    #status_header {
        height: auto; padding: 0 1; background: #0d1326; color: #e8edff;
        border-bottom: solid #263252;
    }
    TabbedContent { height: 1fr; margin-top: 0; }
    TabPane { padding: 0 1; height: 1fr; }
    #agents_box { height: auto; padding: 0 0 1 0; }
    #tasks_log { height: 1fr; background: #070c18; border: round #263252; padding: 0 1; }
    #journal_log, #chat_log { height: 1fr; background: #070c18; border: round #263252; padding: 0 1; }
    #files_list { height: 1fr; background: #070c18; border: round #263252; }
    #files_hint { height: 1; color: #5d688a; padding: 0 1; }
    #git_info { height: 1fr; background: #070c18; border: round #263252; padding: 0 1; }
    #git_diff { height: 1fr; background: #05070f; border: round #263252; padding: 0 1; }
    #mcp_log { height: 1fr; background: #070c18; border: round #263252; padding: 0 1; }
    #logs_log { height: 1fr; background: #05070f; border: round #263252; padding: 0 1; }
    #prompt_bar {
        height: auto; padding: 0 1; background: #0d1326; border-top: solid #263252;
    }
    #prompt_label { width: 2; color: #62f0c5; padding-top: 1; }
    #prompt { width: 1fr; background: #0b1020; color: #e8edff; border: tall #62f0c5; }
    #prompt:focus { border: tall #9a8cff; }
    #github_new {
        width: auto; min-width: 0; height: 3; margin: 1 0 0 1; padding: 0 1;
        background: #0b1020; color: #8c97ba; border: tall #263252;
    }
    #github_new:hover { border: tall #62f0c5; color: #62f0c5; }
    #hint_footer { height: 1; padding: 0 1; background: #0d1326; color: #5d688a; }
    RichLog { scrollbar-size: 1 1; }
    """

    BINDINGS = [
        Binding("ctrl+q", "quit_app", "Quitter", priority=True),
        Binding("ctrl+p", "toggle_pause", "Pause/Reprendre", priority=True),
        Binding("ctrl+s", "open_shell", "Shell", priority=True),
        Binding("ctrl+r", "force_refresh", "Rafraîchir", priority=True),
        Binding("ctrl+c,super+c", "copy_selection", "Copier sélection", priority=True, show=False),
        Binding("ctrl+y", "copy_tab", "Copier onglet", priority=True),
        Binding("f1", "show_tab('flow')", "Flux"),
        Binding("f2", "show_tab('journal')", "Journal"),
        Binding("f3", "show_tab('chat')", "Chat"),
        Binding("f4", "show_tab('files')", "Fichiers"),
        Binding("f5", "show_tab('git')", "Git"),
        Binding("f6", "show_tab('mcp')", "MCP"),
        Binding("f7", "show_tab('logs')", "Logs"),
    ]

    def __init__(self, settings: Settings, demo: bool = False, env_overrides: dict[str, str] | None = None,
                 project_dir: str | Path | None = None):
        super().__init__()
        if project_dir is not None:
            settings = settings.__class__(**{**settings.__dict__, "project_dir": Path(project_dir)})
        self.project_dir = Path(project_dir or settings.project_dir).expanduser().resolve()
        self.demo = bool(demo or settings.dry_run)
        self.env_overrides = dict(env_overrides or {})
        self.base_settings = settings
        # Détecter le mode : github si GITHUB_TOKEN présent, sinon local
        mode = _read_mode_file(self.project_dir)
        if mode is None:
            mode = "local" if not getattr(settings, "git_enabled", True) else "local"
        self.mode = mode
        self.github_create = (mode == "github")
        # Mettre à jour les réglages git en fonction du mode
        self.settings = replace(settings, git_enabled=(mode == "github"),
                                git_auto_branch=(mode == "github"),
                                git_auto_commit=(mode == "github"))
        self.settings = self._with_project(self.settings, self.project_dir)
        self.proc: subprocess.Popen | None = None
        self.proc_log: Path | None = None
        self._proc_reported = True
        self._journal_seen = 0
        self._chat_seen = 0
        self._tasks_key = ""
        self._git_key = ""
        self._mcp_key = ""
        self._journal_sig: tuple[int, int] | None = None
        self._chat_sig: tuple[int, int] | None = None
        self._logs_sig: tuple[int, int] | None = None
        self._git_at = 0.0
        self._files_at = 0.0
        self._mcp_at = 0.0
        self._logs_at = 0.0
        self._last_tab = ""
        self._files: list[str] = []
        self._git_diff_text = ""
        self._git_diff_title = ""
        self._last_exit: dict[str, Any] = {}
        self._tui_ready = False

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _with_project(settings: Settings, path: Path) -> Settings:
        from dataclasses import replace

        return replace(settings, project_dir=path)

    @property
    def store(self) -> EquipeStore:
        return EquipeStore(self.project_dir)

    def _pid_alive(self, pid: Any) -> bool:
        """Vérifie qu'un PID de runner CrewAI existe encore (évite les faux états 'running')."""
        try:
            pid = int(pid or 0)
        except (TypeError, ValueError):
            return False
        if pid <= 0:
            return False
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        try:
            raw = Path(f"/proc/{pid}/cmdline").read_bytes().decode("utf-8", errors="replace")
            if raw and "main.py" not in raw:
                return False
        except OSError:
            pass
        return True

    def _worker_alive(self) -> bool:
        if self.proc is not None and self.proc.poll() is None:
            return True
        try:
            if self.store.exists():
                rs = _read_json(self.store.path("RUN_STATE.json"))
                if not rs.get("running"):
                    return False
                pid = rs.get("pid")
                return self._pid_alive(pid) if pid else False
        except Exception:
            pass
        return False

    def _maybe_auto_resume(self) -> None:
        """À l'ouverture du TUI : reprend automatiquement une mission non terminée du dossier."""
        if self._worker_alive():
            return
        store = self.store
        if not store.exists():
            return
        try:
            mission = store.read_mission_text().strip()
        except Exception:
            return
        if not mission or "<à remplir>" in mission:
            return
        try:
            etat = store.read_etat()
        except Exception:
            etat = {}
        statut = (etat.get("mission") or "").upper()
        if statut == "TERMINEE":
            return
        if statut in ("", "A_INITIALISER", "EN_COURS", "ANNULEE", "BLOQUEE", "EN_PAUSE"):
            self.notify_ok(f"Mission existante ({statut or 'EN_COURS'}) — reprise automatique…")
            self._start_mission("", fresh=False)

    def _child_env(self) -> dict[str, str]:
        env = os.environ.copy()
        env["TEAM_MODE"] = self.mode
        env.update(self.env_overrides)
        return env

    def notify_ok(self, msg: str) -> None:
        self.notify(msg, severity="information", timeout=4)

    def notify_err(self, msg: str) -> None:
        self.notify(msg, severity="error", timeout=6)

    # ------------------------------------------------------------------ layout
    def compose(self) -> ComposeResult:
        yield Static(id="status_header")
        with TabbedContent(initial="flow", id="tabs"):
            with TabPane("Flux", id="flow"):
                yield Static(id="agents_box")
                yield RichLog(id="tasks_log", markup=True, wrap=True, auto_scroll=False)
            with TabPane("Journal", id="journal"):
                yield RichLog(id="journal_log", markup=True, wrap=True)
            with TabPane("Chat", id="chat"):
                yield RichLog(id="chat_log", markup=True, wrap=True)
            with TabPane("Fichiers", id="files"):
                yield OptionList(id="files_list")
                yield Static("", id="files_hint")
            with TabPane("Git", id="git"):
                yield RichLog(id="git_info", markup=True, wrap=True)
                yield RichLog(id="git_diff", markup=True, wrap=True)
            with TabPane("MCP", id="mcp"):
                yield RichLog(id="mcp_log", markup=True, wrap=True)
            with TabPane("Logs", id="logs"):
                yield RichLog(id="logs_log", markup=True, wrap=True)
        with Horizontal(id="prompt_bar"):
            yield Static("❯", id="prompt_label")
            yield Input(placeholder="Mission, message au coordinateur, ou /help …", id="prompt")
            yield Button("💻 Local seul", id="github_new")
        yield Static(id="hint_footer")
        yield Footer()

    def on_mount(self) -> None:
        try:
            self.theme = "textual-dark"
        except Exception:
            pass
        self.query_one("#prompt", Input).focus()
        self._tui_ready = True
        self._last_tab = self._active_tab()
        self.refresh_state(force=True)
        if not self.settings.base_url and not self.settings.api_key:
            self._write_system(
                "⚠ Configuration LLM incomplète : ni LLM_BASE_URL ni OPENAI_API_KEY/LLM_API_KEY. "
                "Enregistre la clé une fois avec `crewai set-key --from-env` (ou `crewai set-key`), puis relance. "
                "Détails dans l'onglet F7 Logs.",
                error=True,
            )
        self.set_interval(0.8, self._tick)
        self.call_after_refresh(self._maybe_auto_resume)

    # ------------------------------------------------------------------ polling
    def _active_tab(self) -> str:
        try:
            return str(self.query_one("#tabs", TabbedContent).active or "flow")
        except Exception:
            return "flow"

    @staticmethod
    def _file_sig(path: Path | None) -> tuple[int, int] | None:
        if path is None:
            return None
        try:
            st = path.stat()
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def _tick(self) -> None:
        tab = self._active_tab()
        if tab != self._last_tab:
            self._last_tab = tab
            self.refresh_state(force=True)
        else:
            self.refresh_state()

    def action_force_refresh(self) -> None:
        self.refresh_state(force=True)
        self.notify_ok("État rafraîchi")

    def action_show_tab(self, tab: str) -> None:
        try:
            self.query_one("#tabs", TabbedContent).active = tab
        except Exception:
            pass

    # ------------------------------------------------------------------ copie
    def _widget_plain_text(self, selector: str) -> str:
        try:
            widget = self.query_one(selector)
        except Exception:
            return ""
        if isinstance(widget, RichLog):
            parts = []
            for line in widget.lines:
                text = getattr(line, "text", None)
                parts.append((text if text is not None else str(line)).rstrip())
            return "\n".join(parts)
        if isinstance(widget, Static):
            try:
                return str(widget.visual.plain)
            except Exception:
                return str(getattr(widget, "renderable", "") or "")
        if isinstance(widget, OptionList):
            lines = []
            for opt in widget.options:
                prompt = getattr(opt, "prompt", opt)
                lines.append(str(getattr(prompt, "plain", prompt)))
            return "\n".join(lines)
        return ""

    def _tab_text(self, tab: str) -> str:
        if tab == "flow":
            blocks = [self._widget_plain_text("#agents_box"), self._widget_plain_text("#tasks_log")]
        elif tab == "journal":
            blocks = [self._widget_plain_text("#journal_log")]
        elif tab == "chat":
            blocks = [self._widget_plain_text("#chat_log")]
        elif tab == "files":
            blocks = [self._widget_plain_text("#files_list"), self._widget_plain_text("#files_hint")]
        elif tab == "git":
            blocks = [self._widget_plain_text("#git_info"), self._widget_plain_text("#git_diff")]
        elif tab == "mcp":
            blocks = [self._widget_plain_text("#mcp_log")]
        elif tab == "logs":
            blocks = [self._widget_plain_text("#logs_log")]
        else:
            blocks = []
        return "\n\n".join(b.strip("\n") for b in blocks if b and b.strip())

    def copy_to_clipboard(self, text: str) -> None:
        """Copie OSC52 (Textual) + presse-papiers X11/Wayland fiable via un petit détenteur Tkinter."""
        super().copy_to_clipboard(text)
        if getattr(self, "is_headless", False):
            return
        if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            return
        pid_file = Path(tempfile.gettempdir()) / f"luna-clipboard-{os.getuid()}.pid"
        try:
            old_pid = int(pid_file.read_text(encoding="utf-8").strip())
            os.kill(old_pid, signal.SIGTERM)
        except Exception:
            pass
        holder = (
            "import sys, time, tkinter as tk\n"
            "text = sys.stdin.read()\n"
            "root = tk.Tk(); root.withdraw()\n"
            "root.clipboard_clear(); root.clipboard_append(text); root.update()\n"
            "deadline = time.time() + 3600\n"
            "while time.time() < deadline:\n"
            "    root.update(); time.sleep(0.25)\n"
        )
        try:
            proc = subprocess.Popen(
                [sys.executable, "-c", holder],
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True, close_fds=True,
            )
            if proc.stdin is not None:
                proc.stdin.write(text.encode("utf-8"))
                proc.stdin.close()
            pid_file.write_text(str(proc.pid), encoding="utf-8")
        except Exception:
            pass

    def action_copy_tab(self) -> None:
        try:
            tab = str(self.query_one("#tabs", TabbedContent).active or "flow")
        except Exception:
            tab = "flow"
        text = self._tab_text(tab).strip()
        if not text:
            self.notify("Rien à copier dans cet onglet.", timeout=4)
            return
        backup = Path(tempfile.gettempdir()) / f"luna-copie-{tab}.txt"
        try:
            backup.write_text(text, encoding="utf-8")
        except OSError:
            backup = None
        self.copy_to_clipboard(text)
        extra = f" · sauvegarde : {backup}" if backup else ""
        self.notify_ok(f"Onglet {tab} copié ({len(text)} caractères){extra}")

    def action_copy_selection(self) -> None:
        try:
            text = self.screen.get_selected_text() or ""
        except Exception:
            text = ""
        if not text:
            self.notify("Aucune sélection — glisse la souris pour sélectionner du texte, ou Ctrl+Y pour copier l'onglet actif.", timeout=5)
            return
        self.copy_to_clipboard(text)
        self.notify_ok(f"Sélection copiée ({len(text)} caractères)")

    # ------------------------------------------------------------------ rendering
    def refresh_state(self, force: bool = False) -> None:
        if not self._tui_ready:
            return
        try:
            self._poll_proc()
            store = self.store
            exists = store.exists()
            etat = store.read_etat() if exists else {}
            rs = _read_json(store.path("RUN_STATE.json")) if exists else {}
            tasks = store.list_tasks() if exists else []
            running = self._worker_alive()
            paused = bool(rs.get("paused")) or (exists and store.path("PAUSE").exists())
            # Persist the TUI mode in the active project (survives fresh archiving done by the runner).
            if exists and _read_mode_file(self.project_dir) != self.mode:
                try:
                    store.path("MODE").write_text(self.mode + "\n", encoding="utf-8")
                except Exception:
                    pass
            self._render_header(etat, rs, tasks, running, paused)
            active = self._active_tab()
            if force or active == "flow":
                self._render_agents(etat, tasks, running)
                self._render_tasks(tasks, rs)
            if force or active == "journal":
                self._render_journal(store, exists, force)
            if force or active == "chat":
                self._render_chat(store, exists, force)
            if force or active == "files":
                self._render_files(store, exists, force)
            if force or active == "git":
                self._render_git(force)
            if force or active == "mcp":
                self._render_mcp(store, exists, force)
            if force or active == "logs":
                self._render_logs(force)
            self._update_hint(running, paused, etat)
        except Exception as exc:  # pragma: no cover - garde-fou TUI
            try:
                self.query_one("#status_header", Static).update(Text(f"Erreur TUI : {type(exc).__name__}: {exc}", style="bold red"))
            except Exception:
                pass

    def _poll_proc(self) -> None:
        if self.proc is None:
            return
        rc = self.proc.poll()
        if rc is None:
            return
        self._last_exit = {"returncode": rc, "ended_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        self.proc = None
        if not self._proc_reported:
            self._proc_reported = True
            tail = ""
            if self.proc_log and self.proc_log.exists():
                try:
                    tail = "\n".join(self.proc_log.read_text(encoding="utf-8", errors="replace").splitlines()[-8:])
                except Exception:
                    tail = ""
            if rc != 0:
                self._write_system(f"Runner terminé avec le code {rc}.\n{tail}", error=True)

    def _render_header(self, etat: dict, rs: dict, tasks: list, running: bool, paused: bool) -> None:
        project = str(self.project_dir)
        etat_mission = etat.get("mission") or ("A_INITIALISER" if self.store.exists() else "AUCUN_PROJET")
        cycle = rs.get("cycle", 0)
        maxc = rs.get("max_cycles", self.settings.max_cycles)
        counts = {k: 0 for k in ("todo", "doing", "review", "done", "blocked", "cancelled")}
        for t in tasks:
            counts[t.statut] = counts.get(t.statut, 0) + 1
        state_txt = "[bold #62f0c5]EN PAUSE[/]" if paused else ("[bold #8ed8ff]EN COURS[/]" if running else f"[bold]{escape(str(etat_mission))}[/]")
        branch = rs.get("git_branch") or ""
        git_label = f"git {escape(branch)}" if branch else ("git on" if self.settings.git_enabled else "git off")
        mem_label = "🧠 mémoire on" if self.settings.memory_enabled else "🧠 mémoire off"
        journal_label = "GitHub" if self.mode == "github" else "Local"
        line1 = (
            f"[bold #9a8cff]◇ LUNA TUI[/]  [bold]{escape(project)}[/]  "
            f"[#8c97ba]mode[/] [bold #62f0c5]{escape(self.mode)}[/] [dim]({escape(journal_label)})[/]  "
            f"{escape(git_label)}  {mem_label}"
        )
        line2 = (
            f"mission: {state_txt}  [#8c97ba]phase[/] {escape(str(etat.get('phase', '—')))}  "
            f"cycle {cycle}/{maxc}  [#8c97ba]tâches[/] "
            f"[#62f0c5]done {counts['done']}[/] · [#8ed8ff]doing {counts['doing']}[/] · "
            f"[#ffcf6b]review {counts['review']}[/] · todo {counts['todo']} · "
            f"[#ff6b7a]blocked {counts['blocked']}[/]"
        )
        if self.proc is not None and self.proc.poll() is None:
            line2 += f"  [#8c97ba]pid[/] {self.proc.pid}"
        elif self._last_exit:
            rc = self._last_exit.get("returncode")
            line2 += f"  [#8c97ba]dernier run[/] code {rc}"
        llm = self.settings.display()
        key_txt = f"clé {llm['source_cle']}" if llm.get("api_key_configuree") else "aucune clé"
        line3 = (
            f"[#8c97ba]LLM[/] {escape(self.settings.model)} → {escape(str(llm.get('base_url', '?')))}  "
            f"effort {escape(str(llm.get('reasoning_effort', 'high')))} · {escape(key_txt)}"
        )
        self.query_one("#status_header", Static).update(f"{line1}\n{line2}\n{line3}")

    def _render_agents(self, etat: dict, tasks: list, running: bool) -> None:
        icons = {"coordinateur": "C", "agentCodage1": "01", "agentCodage2": "02"}
        colors = {"coordinateur": "#9a8cff", "agentCodage1": "#63c8ff", "agentCodage2": "#62f0c5"}
        cards = []
        for role in ("coordinateur", "agentCodage1", "agentCodage2"):
            color = colors[role]
            if role == "coordinateur":
                st = etat.get("coordinateur", "attente")
                task = f"phase {etat.get('phase', '—')}"
            else:
                active = next((t for t in tasks if t.assigne_a == role and t.statut in ("doing", "review", "todo")), None)
                st = etat.get(role, "attente")
                if active is not None:
                    task = f"{active.id} · {active.statut} · {_short(active.titre, 34)}"
                else:
                    task = "en attente"
            cards.append(f"[{color}][bold][{icons[role]}][/bold] {escape(role)}[/] [dim]({escape(str(st))})[/] [white]{escape(task)}[/]")
        box = "   │   ".join(cards) if self.size.width >= 120 else "\n".join(cards)
        self.query_one("#agents_box", Static).update(box)

    def _render_tasks(self, tasks: list, rs: dict) -> None:
        parts = []
        runtime: dict[str, dict[str, Any]] = {}
        for t in tasks:
            rt = self.store.read_runtime(t.id)
            runtime[t.id] = rt
            test = rt.get("test") or {}
            parts.append(f"{t.id}:{t.statut}:{t.titre}:{t.debut_utc}:{bool(test.get('ok'))}:{bool(rt.get('en_attente_approbation'))}:{bool(rt.get('approbation'))}:{_short(t.retour_revue, 60)}")
        key = "|".join(parts) + f"|{rs.get('cycle')}|{rs.get('paused')}"
        if key == self._tasks_key:
            return
        self._tasks_key = key
        log = self.query_one("#tasks_log", RichLog)
        log.clear()
        if not tasks:
            log.write("[dim]Aucune tâche pour le moment. Tape une mission ci-dessous et Entrée pour lancer l'équipe.[/]")
            return
        colors = {"todo": "#8c97ba", "doing": "#8ed8ff", "review": "#ffcf6b", "done": "#62f0c5", "blocked": "#ff6b7a", "cancelled": "#5d688a"}
        order = {"doing": 0, "review": 1, "todo": 2, "blocked": 3, "done": 4, "cancelled": 5}
        for t in sorted(tasks, key=lambda x: (order.get(x.statut, 9), x.id)):
            color = colors.get(t.statut, "#8c97ba")
            rt = runtime.get(t.id, {})
            test = rt.get("test") or {}
            badge = ""
            if t.statut in ("review", "done", "blocked") and test:
                badge = " [bold #62f0c5]test OK[/]" if test.get("ok") else f" [bold #ff6b7a]test KO ({test.get('code', '?')})[/]"
            extra = ""
            if t.statut == "review":
                if rt.get("en_attente_approbation") and not rt.get("approbation"):
                    extra = " [bold #ffcf6b]⏳ validation humaine en attente[/]"
                elif rt.get("approbation"):
                    extra = f" [dim]validation {escape(str((rt.get('approbation') or {}).get('decision')))} envoyée[/]"
            ret = f"\n    [#ffcf6b]↳ {escape(_short(t.retour_revue, 160))}[/]" if t.retour_revue and t.statut in ("todo", "blocked") else ""
            files = ", ".join(t.fichiers_autorises[:4]) + ("…" if len(t.fichiers_autorises) > 4 else "")
            log.write(
                f"[bold {color}]{escape(t.statut.upper()):<9}[/bold {color}] [bold]{escape(t.id)}[/] [#9a8cff]{escape(t.titre)}[/] "
                f"[dim]· {escape(t.assigne_a)} · {escape(t.priorite)}[/]{badge}{extra}\n    [dim]fichiers : {escape(files)}{ret}[/]"
            )

    def _render_journal(self, store: EquipeStore, exists: bool, force: bool) -> None:
        log = self.query_one("#journal_log", RichLog)
        sig = self._file_sig(store.journal_path()) if exists else None
        if not force and sig == self._journal_sig:
            return
        self._journal_sig = sig
        rows = store.read_journal(limit=400) if exists else []
        if force or len(rows) < self._journal_seen:
            log.clear()
            self._journal_seen = 0
        if len(rows) == self._journal_seen and not (force and not rows):
            if not rows and force:
                log.write("[dim]Journal vide.[/]")
            return
        colors = {"review-ok": "#62f0c5", "fin": "#62f0c5", "review-refus": "#ffcf6b", "blocage": "#ff6b7a", "bloque": "#ff6b7a",
                  "erreur": "#ff6b7a", "git-erreur": "#ff6b7a", "creation": "#9a8cff", "pause": "#ffcf6b", "reprise": "#62f0c5",
                  "memoire": "#9a8cff", "git-commit": "#63c8ff", "consignes-humaines": "#ffcf6b", "approbation-attente": "#ffcf6b"}
        for r in rows[self._journal_seen:]:
            color = colors.get(r["event"], "#8c97ba")
            log.write(f"[dim]{escape(r['ts'][11:19])}[/] [#63c8ff]{escape(r['agent']):<13}[/] [{color}]{escape(r['event'])}[/] {escape(r['detail'])}")
        self._journal_seen = len(rows)
        if not rows and force:
            log.write("[dim]Journal vide.[/]")

    def _render_chat(self, store: EquipeStore, exists: bool, force: bool) -> None:
        log = self.query_one("#chat_log", RichLog)
        sig = self._file_sig(store.chat_path()) if exists else None
        if not force and sig == self._chat_sig:
            return
        self._chat_sig = sig
        rows = store.list_chat(limit=500) if exists else []
        if len(rows) < self._chat_seen:
            log.clear()
            self._chat_seen = 0
        if len(rows) == self._chat_seen:
            if force and not rows:
                log.write("[dim]Aucun message. Pendant une mission, tape simplement ton message puis Entrée.[/]")
            return
        for m in rows[self._chat_seen:]:
            if m.get("from") == "humain":
                log.write(f"[bold #63c8ff]Toi[/] [dim]{escape(str(m.get('ts', ''))[11:19])}[/]\n{escape(str(m.get('text', '')))}")
            else:
                log.write(f"[bold #9a8cff]Coordinateur[/] [dim]{escape(str(m.get('ts', ''))[11:19])}[/]\n{escape(str(m.get('text', '')))}")
        self._chat_seen = len(rows)
        if not rows and force:
            log.write("[dim]Aucun message. Pendant une mission, tape simplement ton message puis Entrée.[/]")

    def _render_files(self, store: EquipeStore, exists: bool, force: bool) -> None:
        now = time.monotonic()
        if not force and now - self._files_at < 3.0:
            return
        self._files_at = now
        files = store.project_tree(max_entries=500) if exists else []
        if force or files != self._files:
            self._files = files
            opt = self.query_one("#files_list", OptionList)
            opt.clear_options()
            if files:
                opt.add_options([Option(f, id=f) for f in files])
            hint = self.query_one("#files_hint", Static)
            hint.update(f"{len(files)} fichier(s) — ↑↓ pour choisir, Entrée pour ouvrir dans nano --view (lecture seule)")
        elif force:
            self.query_one("#files_hint", Static).update(
                f"{len(self._files)} fichier(s) — ↑↓ pour choisir, Entrée pour ouvrir dans nano --view (lecture seule)"
            )

    def _render_git(self, force: bool) -> None:
        now = time.monotonic()
        if not force and now - self._git_at < 2.5:
            return
        self._git_at = now
        gs = git_tools.git_status(self.project_dir)
        key = json.dumps({"r": gs["is_repo"], "b": gs["branch"], "c": gs["changed"], "l": gs["commits"][:8],
                          "br": gs["branches"], "rm": gs["remotes"]}, sort_keys=True, ensure_ascii=False)
        if not force and key == self._git_key:
            return
        self._git_key = key
        log = self.query_one("#git_info", RichLog)
        log.clear()
        if not gs["is_repo"]:
            log.write("[#ffcf6b]Pas encore de dépôt Git dans ce projet.[/]  Lance [bold]/git init[/] pour l'initialiser.")
        else:
            state_git = "[#62f0c5]arbre propre[/]" if gs["clean"] else f"[#ffcf6b]{len(gs['changed'])} modification(s)[/]"
            log.write(f"[bold #62f0c5]◆ {escape(gs['branch'] or '(sans branche)')}[/]  {state_git}"
                      f"  [dim]· {len(gs['commits'])} commit(s) affiché(s)[/]")
            remotes = ", ".join(f"{r['name']} → {r['url']}" for r in gs["remotes"]) or "aucun remote"
            log.write(f"[dim]Remotes : {escape(remotes)}[/]")
            if gs["changed"]:
                log.write("\n[bold #ffcf6b]Modifications[/]")
                for c in gs["changed"][:50]:
                    log.write(f"  [#ffcf6b]{escape(c['status']):<2}[/] {escape(c['path'])}")
            log.write("\n[bold #9a8cff]Branches[/]")
            for b in gs["branches"]:
                mark = "[bold #62f0c5]●[/]" if b["current"] else "○"
                log.write(f"  {mark} {escape(b['name'])} [dim]{escape(b.get('sha', ''))}[/]")
            log.write("\n[bold #63c8ff]Commits récents[/]")
            for c in gs["commits"][:10]:
                log.write(f"  [#62f0c5]{escape(c['sha'])}[/] {escape(c['subject'])} [dim]{escape(str(c.get('date', ''))[:16])}[/]")
            log.write("\n[dim]Commandes : /git commit <msg> · /git diff [sha] · /git branch <nom> · /git checkout <b> · /git merge <b> · /git revert · /git push[/]")
        diff_log = self.query_one("#git_diff", RichLog)
        diff_log.clear()
        if self._git_diff_text:
            diff_log.write(f"[bold #9a8cff]{escape(self._git_diff_title or 'Diff')}[/]")
            for line in self._git_diff_text.splitlines():
                if line.startswith("+++") or line.startswith("---"):
                    style = "bold #8c97ba"
                elif line.startswith("@@"):
                    style = "#9a8cff"
                elif line.startswith("+"):
                    style = "#7df5c8"
                elif line.startswith("-"):
                    style = "#ff8c99"
                else:
                    style = "#8c97ba"
                diff_log.write(f"[{style}]{escape(line)}[/]")
        else:
            diff_log.write("[dim]Aucun diff affiché — lance /git diff pour voir les modifications en cours.[/]")

    def _render_mcp(self, store: EquipeStore, exists: bool, force: bool) -> None:
        now = time.monotonic()
        if not force and now - self._mcp_at < 3.0:
            return
        self._mcp_at = now
        try:
            servers = mcp_tools.list_servers(self.project_dir)
            defaults = mcp_tools.available_defaults(self.project_dir)
            err = ""
        except Exception as exc:
            servers, defaults, err = [], [], f"{type(exc).__name__}: {exc}"
        key = json.dumps({"s": servers, "d": [d["name"] for d in defaults], "e": err}, sort_keys=True, ensure_ascii=False)
        if not force and key == self._mcp_key:
            return
        self._mcp_key = key
        log = self.query_one("#mcp_log", RichLog)
        log.clear()
        log.write("[bold #9a8cff]◆ Serveurs MCP du projet[/] [dim](opencode.json)[/]")
        if err:
            log.write(f"[#ff6b7a]opencode.json illisible : {escape(err)}[/]")
        elif not servers:
            log.write("  [dim]Aucun serveur MCP ajouté à ce projet pour l'instant.[/]")
        else:
            for s in servers:
                color = "#ffcf6b" if s["type"] == "remote" else "#62f0c5"
                target = s.get("url") if s["type"] == "remote" else " ".join(s.get("command", []))
                state = "on" if s.get("enabled", True) else "off"
                log.write(f"  [{color}]●[/] [bold]{escape(s['name'])}[/] [dim][{escape(s['type'])} · {state}][/] {escape(target)}")
        log.write("\n[bold #63c8ff]Modèles prêts à ajouter[/]")
        if defaults:
            for d in defaults:
                log.write(f"  [dim]/mcp add {escape(d['name'])}[/]  [dim]— {escape(d.get('description', ''))}[/]")
        else:
            log.write("  [dim](aucun modèle détecté)[/]")
        log.write("\n[dim]Ajouter : /mcp add <nom> local <commande…> · /mcp add <nom> remote <url> · /mcp add memoire-partagee · /mcp add agentswired[/]")
        log.write("[dim]Retirer : /mcp remove <nom>[/]")
        log.write("[dim]ℹ memoire-partagee est aussi installée globalement (OpenCode/Codex) ; cet onglet ne montre que les serveurs écrits dans le opencode.json de CE projet. Utilise /mcp add memoire-partagee pour l'y ajouter.[/]")

    def _render_logs(self, force: bool) -> None:
        now = time.monotonic()
        if not force and now - self._logs_at < 1.0:
            return
        self._logs_at = now
        log = self.query_one("#logs_log", RichLog)
        path = self.proc_log
        sig = self._file_sig(path) if path is not None else None
        if not force and sig == self._logs_sig:
            return
        self._logs_sig = sig
        log.clear()
        log.write(f"[bold #9a8cff]◆ Logs du runner[/] [dim]{escape(str(path) if path else '(aucun run lancé depuis ce TUI)')}[/]")
        if path is None or not path.exists():
            log.write("[dim]Aucun log pour l'instant. Lance une mission (/run, Entrée) ou /continue ; les erreurs du runner apparaîtront ici.[/]")
            return
        try:
            raw = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            log.write(f"[#ff6b7a]Lecture impossible : {escape(str(exc))}[/]")
            return
        lines = raw.splitlines()
        tail = lines[-300:]
        if len(lines) > len(tail):
            log.write(f"[dim]… {len(lines) - len(tail)} ligne(s) précédente(s) masquée(s)[/]")
        for line in tail:
            low = line.lower()
            if any(k in low for k in ("error", "erreur", "exception", "traceback", "échec", "echec", "failed", "400")):
                log.write(f"[#ff8c99]{escape(line)}[/]")
            elif line.startswith("==="):
                log.write(f"[bold #63c8ff]{escape(line)}[/]")
            elif "préflight" in low or "preflight" in low or "préflight langchain ok" in low:
                log.write(f"[#62f0c5]{escape(line)}[/]")
            else:
                log.write(escape(line))

    def _update_hint(self, running: bool, paused: bool, etat: dict) -> None:
        if paused:
            msg = "⏸ EN PAUSE — tape tes consignes puis Entrée (elles partiront à la reprise), /resume ou Ctrl+P pour reprendre, /stop pour arrêter"
        elif running:
            msg = "▶ Mission en cours — tape un message puis Entrée pour le coordinateur · Ctrl+P pause · /stop arrêter · Ctrl+Y copier l'onglet"
        else:
            msg = "Au repos — tape une mission puis Entrée · /help commandes · F1–F7 onglets · Ctrl+Y copier l'onglet · /quit"
        self.query_one("#hint_footer", Static).update(f"[dim]{escape(msg)}[/dim]")

    def _write_system(self, text: str, error: bool = False) -> None:
        color = "#ff6b7a" if error else "#9a8cff"
        try:
            log = self.query_one("#chat_log", RichLog)
            for line in str(text).splitlines() or [""]:
                log.write(f"[bold {color}]TUI[/] {escape(line)}")
        except Exception:
            pass

    # ------------------------------------------------------------------ input & commands
    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "github_new":
            self.github_create = not self.github_create
            self._update_github_button()
            journal_label = "GitHub" if self.mode == "github" else "Local"
            github_status = "activée" if self.github_create else "désactivée"
            self.notify_ok(
                f"Création GitHub {github_status} {journal_label} pour le prochain /project ou /new."
            )
            try:
                self.query_one("#prompt", Input).focus()
            except Exception:
                pass

    def _update_github_button(self) -> None:
        try:
            btn = self.query_one("#github_new", Button)
            btn.label = "🌐 GitHub (privé)" if self.github_create else "💻 Local seul"
        except Exception:
            pass

    def on_input_submitted(self, event: Input.Submitted) -> None:
        raw = (event.value or "").strip()
        event.input.value = ""
        if not raw:
            return
        if raw.startswith("/"):
            self._handle_command(raw)
            return
        if self._worker_alive():
            self._send_chat(raw)
        elif self._has_unfinished_mission():
            # Mission existante non terminée mais runner arrêté : le message va au coordinateur et la mission reprend.
            self._send_chat(raw, resume=True)
        else:
            self._start_mission(raw, fresh=True)

    def _handle_command(self, raw: str) -> None:
        parts = raw.split(maxsplit=1)
        cmd = parts[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""
        try:
            if cmd in ("/quit", "/exit", "/q"):
                self.action_quit_app()
            elif cmd == "/help":
                self.action_show_tab("chat")
                self._write_system(HELP_TEXT)
            elif cmd == "/status":
                self._cmd_status()
            elif cmd == "/run":
                if not arg:
                    self.notify_err("Usage : /run <mission>")
                else:
                    self._start_mission(arg, fresh=True)
            elif cmd == "/continue":
                self._start_mission("", fresh=False)
            elif cmd == "/chat":
                if not arg:
                    self.notify_err("Usage : /chat <message>")
                else:
                    self._send_chat(arg, resume=(not self._worker_alive() and self._has_unfinished_mission()))
            elif cmd == "/logs":
                self.action_show_tab("logs")
                self.refresh_state(force=True)
            elif cmd == "/memory-cleanup":
                self._cmd_memory_cleanup()
            elif cmd == "/copy":
                self.action_copy_tab()
            elif cmd == "/pause":
                if self._worker_alive():
                    self.store.ensure_structure()
                    self.store.path("PAUSE").write_text(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), encoding="utf-8")
                    self.notify_ok("Pause demandée — le runner s'arrête au prochain point sûr")
                else:
                    self.notify_err("Aucune mission en cours.")
                self.refresh_state(force=True)
            elif cmd == "/resume":
                if self.store.path("PAUSE").exists():
                    try:
                        self.store.path("PAUSE").unlink()
                    except FileNotFoundError:
                        pass
                    self.notify_ok("Reprise demandée")
                else:
                    self.notify_err("Aucune pause active.")
                self.refresh_state(force=True)
            elif cmd == "/stop":
                self._stop_worker()
            elif cmd == "/mode":
                self._cmd_mode(arg)
            elif cmd in ("/approve", "/reject"):
                self._cmd_approval(cmd[1:], arg)
            elif cmd in ("/project", "/new"):
                self._cmd_project(arg, create=True)
            elif cmd == "/files":
                self.action_show_tab("files")
                self.refresh_state(force=True)
            elif cmd == "/nano":
                if not arg:
                    self.notify_err("Usage : /nano <chemin>")
                else:
                    self._open_nano(arg)
            elif cmd == "/cat":
                self._cmd_cat(arg)
            elif cmd == "/shell":
                self.action_open_shell()
            elif cmd == "/mcp":
                self._cmd_mcp(arg)
            elif cmd == "/git":
                self._cmd_git(arg)
            else:
                self.notify_err(f"Commande inconnue : {cmd} — tape /help")
        except Exception as exc:
            self.notify_err(f"{type(exc).__name__}: {exc}")

    def _cmd_status(self) -> None:
        store = self.store
        if not store.exists():
            self._write_system("Projet sans .equipe/ pour le moment.")
            return
        etat = store.read_etat()
        rs = _read_json(store.path("RUN_STATE.json"))
        tasks = store.list_tasks()
        counts: dict[str, int] = {}
        journal_label = "GitHub" if self.mode == "github" else "Local"
        for t in tasks:
            counts[t.statut] = counts.get(t.statut, 0) + 1
        lines = [
            f"Projet : {self.project_dir}",
            f"Mode : {self.mode} ({journal_label}) · démo={self.demo}",
            f"Mission : {etat.get('mission', '?')} · phase {etat.get('phase', '?')} · cycle {rs.get('cycle', 0)}/{rs.get('max_cycles', '?')}",
            f"Tâches : {counts}",
            f"Run : running={rs.get('running')} paused={rs.get('paused')} exit={rs.get('exit_reason', '')}",
            f"LLM : {self.settings.model} → {self.settings.display().get('base_url')} · "
            f"effort {self.settings.reasoning_effort} · "
            f"{('clé ' + str(self.settings.display().get('source_cle'))) if self.settings.api_key else 'aucune clé'}",
            f"Mémoire : {'on' if self.settings.memory_enabled else 'off'} · Git : {'on' if self.settings.git_enabled else 'off'} · branche {rs.get('git_branch') or '—'}",
        ]
        self.action_show_tab("chat")
        self._write_system("\n".join(lines))

    def _cmd_memory_cleanup(self) -> None:
        report = load_report(self.store.path("MEMORY_CLEANUP.json"))
        if not report:
            self._write_system("Aucun rapport de nettoyage mémoire. Il est produit périodiquement pendant une mission réelle.")
            return
        withheld = report.get("withheld_possible_secrets", [])
        lines = [
            f"Rapport mémoire — {report.get('generated_utc', '?')} · cycle {report.get('cycle', '?')}",
            f"Entrées analysées : {report.get('analyzed', 0)} · références exclues (secret possible) : {len(withheld) if isinstance(withheld, list) else 0}",
            f"Résumé : {report.get('summary') or '—'}",
            "Aucune entrée n'a été modifiée. Vérifie les propositions avant d'utiliser memory_forget.",
        ]
        for item in report.get("suggestions", []):
            lines.append(f"- {item.get('ref', '?')} [{item.get('confidence', 'low')}] {item.get('reason', '')}")
        if not report.get("suggestions"):
            lines.append("Aucune suggestion.")
        self._write_system("\n".join(lines))

    def _cmd_mode(self, arg: str) -> None:
        if not arg:
            journal_label = "GitHub" if self.mode == "github" else "Local"
            self._write_system(f"Mode actuel : {self.mode} ({journal_label}). Modes : local, github.")
            self.action_show_tab("chat")
            return
        mode = arg.strip().lower()
        if mode not in ("local", "github"):
            self.notify_err("Mode inconnu (local ou github).")
            return
        if self._worker_alive() and mode != self.mode:
            self.notify_err("Mission en cours : termine-la ou arrête-la avant de changer de mode.")
            return
        self.mode = mode
        self.github_create = (mode == "github")
        self.settings = replace(self.settings, git_enabled=(mode == "github"),
                                git_auto_branch=(mode == "github"),
                                git_auto_commit=(mode == "github"))
        try:
            self.store.ensure_structure()
            self.store.path("MODE").write_text(mode + "\n", encoding="utf-8")
            journal_label = "GitHub" if mode == "github" else "Local"
            self.store.append_journal("humain", "mode", f"Mode d'équipe réglé sur « {journal_label} »")
        except Exception:
            pass
        self.notify_ok(f"Mode d'équipe : {journal_label}")
        self.refresh_state(force=True)

    def _cmd_approval(self, action: str, arg: str) -> None:
        if not arg:
            self.notify_err(f"Usage : /{action} <T-XXXX> [commentaire]")
            return
        parts = arg.split(maxsplit=1)
        task_id = parts[0].upper()
        comment = parts[1].strip()[:500] if len(parts) > 1 else ""
        store = self.store
        store.ensure_structure()
        task = store.get_task(task_id)
        if task is None:
            self.notify_err(f"Tâche introuvable : {task_id}")
            return
        if task.statut != "review":
            self.notify_err(f"{task_id} n'est pas en revue (statut : {task.statut}).")
            return
        decision = "acceptee" if action == "approve" else "refusee"
        rt = store.read_runtime(task.id)
        rt["approbation"] = {"decision": decision, "commentaire": comment,
                             "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        store.write_runtime(task.id, rt)
        store.append_journal("humain", "approbation", f"{task.id} : {decision}" + (f" — {_short(comment, 120)}" if comment else ""))
        store.add_chat("humain", f"[Validation {task.id}] {decision}" + (f" — {comment}" if comment else ""))
        self.notify_ok(f"{task.id} : validation {decision} enregistrée")
        self.refresh_state(force=True)

    def _cmd_project(self, arg: str, create: bool = True) -> None:
        if not arg:
            self.notify_err("Usage : /project <chemin>")
            return
        if self._worker_alive():
            self.notify_err("Mission en cours : arrête-la avant de changer de répertoire.")
            return
        path = Path(arg).expanduser()
        if not path.is_absolute():
            path = (Path.cwd() / path).resolve()
        if path.exists() and not path.is_dir():
            self.notify_err(f"Ce chemin n'est pas un répertoire : {path}")
            return
        if create:
            path.mkdir(parents=True, exist_ok=True)
            EquipeStore(path).ensure_structure()
        elif not path.exists():
            self.notify_err(f"Répertoire introuvable : {path}")
            return
        self.project_dir = path.resolve()
        self.settings = self._with_project(self.settings, self.project_dir)
        mode = _read_mode_file(self.project_dir)
        if mode and mode != self.mode:
            self.mode = mode
            self.github_create = (mode == "github")
            self.settings = replace(self.settings, git_enabled=(mode == "github"),
                                    git_auto_branch=(mode == "github"),
                                    git_auto_commit=(mode == "github"))
        self._reset_views()
        self.notify_ok(f"Projet actif : {self.project_dir}")
        if create and self.github_create:
            res = github_tools.create_and_push(self.project_dir, private=True)
            if res.get("ok"):
                self.notify_ok(f"Dépôt GitHub privé créé : {res.get('url', '')} (branche {res.get('branch', '')})")
                try:
                    self.store.append_journal("humain", "github", f"Dépôt GitHub créé : {res.get('url', '')} (privé)")
                except Exception:
                    pass
            else:
                self.notify_err("Projet local créé, mais GitHub a échoué : " + str(res.get("error", "erreur"))[:350])
                try:
                    self.store.append_journal("humain", "github-erreur", str(res.get("error", ""))[:200])
                except Exception:
                    pass
        # La création GitHub est une action ponctuelle : on revient en mode local après.
        self.github_create = False
        self._update_github_button()
        self.refresh_state(force=True)

    def _reset_views(self) -> None:
        self._journal_seen = 0
        self._chat_seen = 0
        self._tasks_key = ""
        self._git_key = ""
        self._mcp_key = ""
        self._journal_sig = None
        self._chat_sig = None
        self._logs_sig = None
        self._git_at = 0.0
        self._files_at = 0.0
        self._mcp_at = 0.0
        self._logs_at = 0.0
        self._files = []
        self._git_diff_text = ""
        self._git_diff_title = ""
        for selector in ("#chat_log", "#journal_log"):
            try:
                self.query_one(selector, RichLog).clear()
            except Exception:
                pass

    def _has_unfinished_mission(self) -> bool:
        store = self.store
        if not store.exists():
            return False
        try:
            mission = store.read_mission_text().strip()
        except Exception:
            return False
        if not mission or "<à remplir>" in mission:
            return False
        try:
            statut = (store.read_etat().get("mission") or "").upper()
        except Exception:
            statut = ""
        return statut not in ("TERMINEE",)

    def _send_chat(self, text: str, resume: bool = False) -> None:
        store = self.store
        store.ensure_structure()
        store.add_chat("humain", text)
        store.append_journal("humain", "chat", _short(text, 160))
        alive = self._worker_alive()
        if alive:
            self.notify_ok("Message envoyé au coordinateur (traité au prochain cycle)")
        elif resume:
            self.notify_ok("Message enregistré — reprise de la mission pour que le coordinateur le traite")
        else:
            self.notify_ok("Message enregistré dans le chat (sera lu au prochain cycle)")
        self.action_show_tab("chat")
        self.refresh_state(force=True)
        if resume and not alive and self._has_unfinished_mission():
            self._start_mission("", fresh=False)

    def _cmd_cat(self, arg: str) -> None:
        if not arg:
            self.notify_err("Usage : /cat <chemin>")
            return
        target, rel = editor_target(self.project_dir, arg)
        if not target.exists() or not target.is_file():
            self.notify_err(f"Fichier introuvable : {rel}")
            return
        raw = target.read_bytes()[:4000]
        if b"\x00" in raw:
            self._write_system(f"{rel} — fichier binaire ({target.stat().st_size} octets)")
        else:
            text = raw.decode("utf-8", errors="replace")
            self._write_system(f"── {rel} ({target.stat().st_size} o) ──\n{text}" + ("\n…[tronqué]" if target.stat().st_size > len(raw) else ""))
        self.action_show_tab("chat")

    def _cmd_mcp(self, arg: str) -> None:
        project = self.project_dir
        if not arg:
            self.action_show_tab("mcp")
            self.refresh_state(force=True)
            return
        parts = arg.split(maxsplit=2)
        sub = parts[0].lower()
        try:
            if sub == "add":
                if len(parts) == 2 and parts[1].strip().lower() in ("memoire-partagee", "memoire", "memory", "agentswired", "wire"):
                    res = mcp_tools.add_default(project, parts[1].strip())
                elif len(parts) == 3:
                    name, rest = parts[1].strip(), parts[2].strip()
                    kind_parts = rest.split(maxsplit=1)
                    kind = kind_parts[0].lower() if kind_parts else ""
                    if kind not in ("local", "remote") or len(kind_parts) < 2:
                        self.notify_err("Usage : /mcp add <nom> local <commande…> | remote <url>")
                        return
                    target = kind_parts[1].strip()
                    if kind == "local":
                        res = mcp_tools.add_server(project, name, "local", command=target)
                    else:
                        res = mcp_tools.add_server(project, name, "remote", url=target)
                else:
                    self.notify_err("Usage : /mcp add <nom> local <commande…> | remote <url> | memoire-partagee | agentswired")
                    return
                self.notify_ok(f"MCP « {res['name']} » {'mis à jour' if res.get('replaced') else 'ajouté'} dans opencode.json")
                try:
                    self.store.append_journal("humain", "mcp", f"Ajout MCP « {res['name']} » ({res['server']['type']})")
                except Exception:
                    pass
            elif sub == "remove":
                if len(parts) < 2:
                    self.notify_err("Usage : /mcp remove <nom>")
                    return
                res = mcp_tools.remove_server(project, parts[1].strip())
                if not res.get("ok"):
                    self.notify_err(str(res.get("error", "Retrait impossible")))
                    return
                self.notify_ok(f"MCP « {parts[1].strip()} » retiré de opencode.json")
                try:
                    self.store.append_journal("humain", "mcp", f"Retrait MCP « {parts[1].strip()} »")
                except Exception:
                    pass
            else:
                self.notify_err("Usage : /mcp [add … | remove <nom>]")
        except ValueError as exc:
            self.notify_err(str(exc))

    def _cmd_git(self, arg: str) -> None:
        store = self.store
        project = self.project_dir
        if not project.exists():
            self.notify_err("Répertoire projet introuvable.")
            return
        if not arg:
            self.action_show_tab("git")
            self.refresh_state(force=True)
            return
        if self._worker_alive():
            self.notify_err("Mission en cours : les opérations Git manuelles sont bloquées (sauf /git pour consulter).")
            return
        sub, *rest = arg.split(maxsplit=1)
        sub = sub.lower()
        sub_arg = rest[0].strip() if rest else ""
        if sub == "init":
            res = git_tools.init_repo(project, initial_commit=True)
            (self.notify_ok if res.get("ok") else self.notify_err)(str(res.get("output", ""))[:300])
        elif sub == "commit":
            if not sub_arg:
                self.notify_err("Usage : /git commit <message>")
                return
            res = git_tools.git_commit(project, sub_arg)
            (self.notify_ok if res.get("ok") else self.notify_err)(f"Commit {res.get('sha', '')} " + str(res.get("output", ""))[:200])
        elif sub == "diff":
            res = git_tools.git_diff(project, sub_arg or None)
            if not res.get("ok"):
                self.notify_err(str(res.get("output", "Diff impossible"))[:300])
            else:
                self._git_diff_text = res.get("diff", "") or "(aucune modification)"
                self._git_diff_title = f"Diff {sub_arg or 'courant'}" + (" (tronqué)" if res.get("truncated") else "")
                self.action_show_tab("git")
                self.refresh_state(force=True)
        elif sub == "branch":
            if not sub_arg:
                self.notify_err("Usage : /git branch <nom>")
                return
            res = git_tools.git_create_branch(project, sub_arg)
            (self.notify_ok if res.get("ok") else self.notify_err)(f"Branche {sub_arg} active" if res.get("ok") else str(res.get("output", ""))[:300])
        elif sub == "checkout":
            if not sub_arg:
                self.notify_err("Usage : /git checkout <branche>")
                return
            res = git_tools.git_checkout(project, sub_arg)
            (self.notify_ok if res.get("ok") else self.notify_err)(f"Branche {sub_arg} active" if res.get("ok") else str(res.get("output", ""))[:300])
        elif sub == "merge":
            if not sub_arg:
                self.notify_err("Usage : /git merge <branche>")
                return
            res = git_tools.git_merge(project, sub_arg)
            (self.notify_ok if res.get("ok") else self.notify_err)(f"Fusion {sub_arg} → {res.get('sha', '')}" if res.get("ok") else str(res.get("output", ""))[:300])
        elif sub == "revert":
            res = git_tools.git_revert_last(project)
            (self.notify_ok if res.get("ok") else self.notify_err)(f"Dernier commit annulé ({res.get('sha', '')})" if res.get("ok") else str(res.get("output", ""))[:300])
        elif sub == "push":
            res = git_tools.git_push(project)
            (self.notify_ok if res.get("ok") else self.notify_err)(f"Push {res.get('branch', '')} → {res.get('remote', 'origin')}" if res.get("ok") else str(res.get("output", ""))[:300])
        else:
            self.notify_err("Sous-commande Git inconnue (init, commit, diff, branch, checkout, merge, revert, push).")
        self._git_key = ""
        self.refresh_state(force=True)

    # ------------------------------------------------------------------ process control
    def _start_mission(self, mission: str, fresh: bool) -> None:
        if self._worker_alive():
            self.notify_err("Une mission tourne déjà : /stop d'abord, ou tape un message pour le coordinateur.")
            return
        store = self.store
        try:
            store.ensure_structure()
        except Exception as exc:
            self.notify_err(f"Impossible de préparer {self.project_dir} : {exc}")
            return
        if not fresh and (not store.read_mission_text().strip() or "<à remplir>" in store.read_mission_text()):
            self.notify_err("Aucune mission existante à reprendre (/continue). Utilise /run <mission>.")
            return
        cmd = [sys.executable, "-u", str(BASE_DIR / "main.py"), "run", "--project", str(self.project_dir)]
        if mission:
            cmd += ["--mission", mission]
        if fresh:
            cmd += ["--fresh"]
        if self.demo:
            cmd += ["--demo"]
        self.proc_log = Path(tempfile.gettempdir()) / f"luna-tui-{re.sub(r'[^a-z0-9]+', '-', self.project_dir.name.lower()).strip('-') or 'projet'}-{os.getpid()}.log"
        fh = self.proc_log.open("a", encoding="utf-8")
        fh.write(f"\n=== {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} {'mission' if fresh else 'continue'} (mode={self.mode}, demo={self.demo}) ===\n")
        fh.flush()
        try:
            proc = subprocess.Popen(cmd, cwd=str(BASE_DIR), stdout=fh, stderr=subprocess.STDOUT,
                                    start_new_session=True, env=self._child_env())
        except Exception as exc:
            fh.close()
            self.notify_err(f"Lancement impossible : {exc}")
            return
        fh.close()
        self.proc = proc
        self._proc_reported = False
        self._reset_views()
        self.action_show_tab("flow")
        self.notify_ok(f"Mission lancée (pid {proc.pid}, mode {self.mode})")
        self.refresh_state(force=True)

    def _stop_worker(self) -> None:
        if not self._worker_alive():
            self.notify_err("Aucune mission en cours.")
            return
        store = self.store
        store.ensure_structure()
        store.path("STOP").write_text(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), encoding="utf-8")
        if self.proc is not None and self.proc.poll() is None:
            try:
                os.kill(self.proc.pid, signal.SIGINT)
            except ProcessLookupError:
                pass
        self.notify_ok("Arrêt demandé")
        self.refresh_state(force=True)

    # ------------------------------------------------------------------ actions
    def action_toggle_pause(self) -> None:
        if not self._worker_alive():
            self.notify_err("Aucune mission en cours.")
            return
        store = self.store
        store.ensure_structure()
        pause = store.path("PAUSE")
        if pause.exists():
            try:
                pause.unlink()
            except FileNotFoundError:
                pass
            store.append_journal("humain", "reprise-demande", "Reprise demandée depuis Luna TUI")
            self.notify_ok("Reprise demandée")
        else:
            pause.write_text(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), encoding="utf-8")
            store.append_journal("humain", "pause-demande", "Pause demandée depuis Luna TUI")
            self.notify_ok("Pause demandée — le runner s'arrête au prochain point sûr")
        self.refresh_state(force=True)

    def action_open_shell(self) -> list[str] | None:
        if self._worker_alive():
            self.notify_err("Mission en cours : /stop ou attends la fin avant d'ouvrir un shell.")
            return None
        if not self.project_dir.exists():
            self.notify_err("Répertoire projet introuvable.")
            return None
        shell = os.environ.get("LUNA_SHELL") or os.environ.get("SHELL") or "/bin/bash"
        self.notify_ok(f"Shell dans {self.project_dir} — tapes exit pour revenir à Luna TUI")
        with self.suspend():
            try:
                subprocess.run([shell], cwd=str(self.project_dir))
            except Exception as exc:
                print(f"Shell impossible : {exc}")
                input("Entrée pour revenir…")
        self.refresh_state(force=True)
        return None

    def _open_nano(self, path: str) -> None:
        try:
            target, rel = editor_target(self.project_dir, path)
        except ValueError as exc:
            self.notify_err(str(exc))
            return
        if not target.exists() or not target.is_file():
            self.notify_err(f"Fichier introuvable : {rel}")
            return
        nano = os.environ.get("LUNA_NANO_BIN", "nano")
        self.notify_ok(f"nano --view {rel} (lecture seule) — Ctrl+X pour revenir")
        with self.suspend():
            try:
                subprocess.run([nano, "--view", rel], cwd=str(self.project_dir))
            except Exception as exc:
                print(f"nano impossible : {exc}")
                input("Entrée pour revenir…")
        self.refresh_state(force=True)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        try:
            idx = event.option_index
            if 0 <= idx < len(self._files):
                self._open_nano(self._files[idx])
        except Exception:
            pass

    def action_quit_app(self) -> None:
        proc = self.proc
        if proc is not None and proc.poll() is None:
            try:
                store = self.store
                store.path("STOP").write_text(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), encoding="utf-8")
                os.kill(proc.pid, signal.SIGINT)
                deadline = time.time() + 3
                while time.time() < deadline and proc.poll() is None:
                    time.sleep(0.1)
                if proc.poll() is None:
                    proc.terminate()
            except Exception:
                pass
        self.exit()


def run_tui(settings: Settings, demo: bool = False) -> None:
    app = LunaTUI(settings=settings, demo=demo)
    app.run()
