# Équipe CrewAI « Luna Command Center »

Version **Python / CrewAI** de l'équipe de trois agents (1 coordinateur + 2 codeurs) avec **dashboard web temps réel**, conçue pour tourner avec **`gpt-6-luna`** et **sans clé API OpenAI obligatoire** — et prête à utiliser `OPENAI_API_KEY` dès que tu l'ajouteras.

---

## 1. Ce que ça fait

- Une mission est confiée à un **coordinateur CrewAI** : il découpe en **tranches légères** (≤ 30 min, ≤ 5 fichiers, 1 objectif, 1 commande de test), les assigne aux deux agents de codage, relit les rapports, relance les tests et accepte/refuse.
- Les **deux codeurs CrewAI** tournent **en parallèle** (threads) sur des tranches disjointes ; le runner applique leurs fichiers uniquement dans les `fichiers_autorises`, exécute commandes et tests dans la racine du projet avec timeout et garde-fous, puis rend la main au coordinateur.
- Tout l'état vit dans **`.equipe/`** dans le projet cible (`MISSION.md`, `ETAT.md`, `taches/`, `recu/`, `messages/`, `JOURNAL.md`, `RAPPORT_FINAL.md`, `BACKLOG.md`, etc.).
- Un **dashboard FastAPI** (thème sombre « Luna ») affiche en direct : mission, progression, cartes des 3 agents, kanban des tranches, messages, journal, log du runner, et permet de **lancer / arrêter une mission**. Il se lance **depuis n'importe où** et propose un **sélecteur de répertoire** : parcourir le disque, choisir un dossier existant ou **créer un nouveau répertoire** (simple ou imbriqué) où vivra le projet ; la mission démarre ensuite dans ce dossier.
- **Création de projet : local ou GitHub** : lors de la création d'un nouveau répertoire, une case « 🌐 Créer aussi sur GitHub » (dashboard, choix Privé/Public) ou le bouton `💻 Local seul` ↔ `🌐 GitHub (privé)` (TUI) crée aussi le dépôt GitHub, pousse le commit initial et configure `origin`. Jeton via `GITHUB_TOKEN`/`GH_TOKEN` ou `gh auth token` ; jamais stocké dans le projet.
- **Serveurs MCP du projet** : onglet `F6` MCP + commandes `/mcp` (TUI) ou bouton `🧩 MCP` (dashboard) pour lister/ajouter/retirer des serveurs dans `opencode.json` (local `command` ou remote `url`), avec modèles prêts à l'emploi `memoire-partagee` et `agentswired`.
- **Commande `crewai`** : `bash install.sh` installe `~/.local/bin/crewai` → depuis n'importe quel dossier projet, `crewai` lance directement Luna TUI.
- **Git vivant & interactif** : dépôt initialisable depuis le dashboard, **branche `mission/<nom>-<horodatage>` créée automatiquement au lancement**, **commit automatique par tranche acceptée**, panneau Git complet (état, modifications, diff coloré, commits cliquables, branches, merge, revert sans réécriture, push avec confirmation). Désactivable par `TEAM_GIT_ENABLED=false`.
- **Pause & chat coordinateur** : bouton **⏸ Pause / ▶ Reprendre** (pause coopérative entre deux étapes, sans tuer le process) et fil **« Coordinateur — chat humain »** ; les consignes sont injectées en priorité dans le prompt du coordinateur au prochain cycle, qui répond dans le chat.
- **Terminal intégré dans une seconde fenêtre** : bouton **🖥 Terminal ↗** → `/shell` (nouvelle fenêtre navigateur, xterm.js + PTY bash dans le dossier du projet, raccourcis `pwd`, `ls`, `git status`, `git log`, …), sans surcharger le dashboard.
- **Mémoire partagée activée par défaut** : le runner lit la mémoire longue durée (`memory_context` projet + mission) au démarrage et l'injecte aux agents, enregistre les faits durables proposés par le coordinateur (`memoires`), puis sauvegarde automatiquement le bilan de mission dans la même base SQLite compressée que le serveur MCP `memoire-partagee` (`~/.local/share/opencode/memoire_partagee.db`). Désactivable par `TEAM_MEMORY_ENABLED=false`.
- **Audit périodique de la mémoire** : un agent CrewAI auditeur examine périodiquement les entrées visibles du projet courant et des mémoires globales, puis écrit des suggestions dans `.equipe/MEMORY_CLEANUP.json`. Il ne modifie jamais la base : les suggestions demandent une validation humaine. Les entrées ressemblant à des secrets sont exclues de l'appel LLM. Réglages : `TEAM_MEMORY_CLEANUP_ENABLED` et `TEAM_MEMORY_CLEANUP_INTERVAL` (cycles, défaut 10). Dans le TUI, `/memory-cleanup` affiche le dernier rapport.
- **Aucune clé OpenAI requise** : si `LLM_BASE_URL` pointe vers une passerelle compatible OpenAI qui n'exige pas de clé, un marqueur neutre est envoyé. **`OPENAI_API_KEY` (ou `LLM_API_KEY`) est lue automatiquement si présente** : si `LLM_BASE_URL` est vide, l'endpoint OpenAI par défaut est utilisé ; si `LLM_BASE_URL` est renseigné, la clé part vers cet endpoint.
- **LangChain** est utilisé pour le préflight de connexion au modèle (`ChatOpenAI` + `ChatPromptTemplate` + `StrOutputParser`), **CrewAI** pour les agents et tâches (`Agent`, `Task`, `Crew`, `Process`, `LLM`).
- Un **mode démo `--demo`** (cerveau déterministe local, sans LLM ni réseau) permet de voir le dashboard et le protocole vivre de bout en bout.

---

## 2. Architecture

```
Mission (texte) 
   │
   ▼
┌──────────────────────────────────────────────────────────────┐
│ Runner Python (équipe/runner.py)                             │
│  boucle : coordinateur → applique décisions → 2 codeurs      │
│           en parallèle → tests → revue → …                   │
└───────┬──────────────────────────────┬───────────────────────┘
        │ CrewAI Agent/Task/Crew       │ fichiers + commandes
        ▼                              ▼
┌──────────────────┐        ┌────────────────────────────┐
│ Coordinateur LLM │        │ Projet cible (racine)      │
│  gpt-6-luna      │◄──────►│  code, tests, docs         │
├──────────────────┤        │  .equipe/ (état, tâches,   │
│ Codeur 1 LLM     │        │  messages, journal, …)     │
│ Codeur 2 LLM     │        └────────────────────────────┘
│ (threads //)     │                    ▲
└──────────────────┘                    │ lit / écrit en direct
                                        │
                              ┌─────────┴──────────┐
                              │ Dashboard FastAPI  │  http://127.0.0.1:8787
                              │ /api/state, /run/* │  (HTML + CSS + JS locaux)
                              └────────────────────┘
```

### Agents CrewAI
| Agent | Rôle | Entrée / sortie |
| --- | --- | --- |
| Coordinateur | Découper, assigner, relire, accepter/refuser, terminer | JSON strict `CoordinatorDecision` (`taches_a_creer`, `revues`, `messages`, `taches_a_annuler`, `reassignations`, `terminer_mission`) |
| Agent de codage 1 | Réalise la tranche assignée à `agentCodage1` | JSON strict `CoderResult` (`fichiers`, `commandes`, `resume`, `statut`, `criteres`, `limites`, `blocage`) |
| Agent de codage 2 | Réalise la tranche assignée à `agentCodage2` | idem |

Le runner valide les sorties avec **Pydantic**, relance le LLM en cas de JSON invalide (`LLM_MAX_RETRIES`), n'accepte une tâche que si le test de la fiche passe réellement, et refuse/renvoie une tâche au codeur sinon. Après 3 échecs, la tâche passe `blocked` et le coordinateur peut la réassigner/annuler ou créer une tranche de déblocage.

---

## 3. Installation

**Python 3.13 recommandé** (testé avec Python 3.13.18 + CrewAI 1.15.54). Python 3.14 peut bloquer l'installation de CrewAI selon les versions de `tiktoken`.

```bash
cd /home/datatwix/devellopement/promptmanager/crewai_equipe
bash install.sh          # crée .venv, installe requirements.txt, copie .env.example -> .env
# ou manuellement :
python3.13 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt
cp -n .env.example .env
```

> Si tu n'as pas Python 3.13 : `uv python install 3.13` puis `uv venv --python 3.13 .venv`, ou installe-le via ton gestionnaire de paquets.

---

## 4. Configuration (`.env`)

```dotenv
# Le modèle cible
LLM_MODEL=gpt-6-luna
LLM_PROVIDER=openai

# Option A — endpoint compatible OpenAI, sans clé obligatoire
LLM_BASE_URL=http://127.0.0.1:4000/v1
# LLM_API_KEY=            # clé éventuelle de TA passerelle (prioritaire)

# Option B — tu ajouteras la clé OpenAI plus tard
OPENAI_API_KEY=            # lue automatiquement si renseignée (LLM_API_KEY prioritaire)
```

Règles de résolution :
1. `LLM_API_KEY` si définie, sinon `OPENAI_API_KEY`, sinon clé neutre `no-key-required`.
2. Si `LLM_BASE_URL` est défini → les requêtes vont vers cet endpoint (compatible OpenAI), avec la clé résolue jointe.
3. Si `LLM_BASE_URL` est vide et qu'une clé (`OPENAI_API_KEY` / `LLM_API_KEY`) est fournie → endpoint OpenAI par défaut.
4. Si ni URL ni clé → erreur claire au démarrage (ou message invitant à utiliser `--demo`).
5. **Aucune clé n'est jamais journalisée** : le dashboard n'affiche que `api_key_configuree: true/false` et la source (`LLM_API_KEY`, `OPENAI_API_KEY` ou `aucune`).

Pour un serveur compatible OpenAI local (vLLM, Ollama, LiteLLM, etc.) qui sert `gpt-6-luna`, `LLM_BASE_URL=http://127.0.0.1:11434/v1` et aucune clé suffisent.

Clé persistante : `crewai set-key --from-env` (depuis un terminal où `OPENAI_API_KEY` est définie) ou `crewai set-key` (saisie masquée) l'enregistre dans `crewai_equipe/.env` (chmod 600, ignoré par Git) ; elle est ensuite lue automatiquement par tous les lancements de `crewai`, même dans un nouveau terminal.

Outils (optionnel) : le `.env` peut lister les chemins absolus des compilateurs/interpréteurs détectés (`TOOL_PYTHON3=/usr/bin/python3`, `TOOL_NODE=…`, `TOOL_NPM=…`, `TOOL_CARGO=…`, `TOOL_RUSTC=…`, `TOOL_GCC=…`, `TOOL_GXX=…`, `TOOL_GIT=…`, `TOOL_BASH=…`) ; ils sont injectés dans les prompts coordinateur/codeur pour choisir des commandes de test exécutables (`python3`, pas `python`).

Autres réglages : `TEAM_MAX_CYCLES=40`, `TEAM_COMMAND_TIMEOUT=120`, `TEAM_CYCLE_PAUSE=0.5`, `TEAM_MAX_FILE_CHARS=60000`, `LLM_TEMPERATURE=1` (gpt-6-luna n'accepte que 1), `LLM_REASONING_EFFORT=high`, `LLM_MAX_TOKENS=4096`, `LLM_MAX_RETRIES=2`, `DASHBOARD_HOST=127.0.0.1`, `DASHBOARD_PORT=8787`.

### Mémoire partagée (activée par défaut)
```dotenv
TEAM_MEMORY_ENABLED=true                       # false pour désactiver complètement
MEMOIRE_DB=~/.local/share/opencode/memoire_partagee.db   # même base que memoire_mcp / OpenCode
TEAM_MEMORY_CONTEXT_CHARS=2400                 # plafond du bloc mémoire injecté dans les prompts
TEAM_MEMORY_LIMIT=8                            # nombre max d'entrées récupérées
TEAM_MEMORY_CLEANUP_ENABLED=true               # audit CrewAI périodique, suggestions seulement
TEAM_MEMORY_CLEANUP_INTERVAL=10                # tous les 10 cycles du runner
```
- Au démarrage d'une mission : le runner appelle `memory_context` (mots-clés de la mission + titre, portée projet + globales) et injecte un bloc plafonné dans les prompts coordinateur et codeurs.
- Le coordinateur peut renvoyer `memoires` (0 à 3 faits durables par cycle : décisions, conventions, contrats, pièges, recettes de test) ; le runner les enregistre (dédoublonnage, refus des secrets).
- À la clôture : bilan de mission sauvegardé automatiquement (`kind=mission`, portée projet) et référencé dans `RAPPORT_FINAL.md` ; un blocage sauvegarde un `piege`.
- L'auditeur périodique ne fait que proposer; consulte `.equipe/MEMORY_CLEANUP.json` ou tape `/memory-cleanup`. Après validation humaine, désactive une entrée avec l'outil `memory_forget` (soft-delete par défaut). Le runner n'appelle jamais `memory_forget` et ne fait aucune suppression définitive.
- Pour inspecter la mémoire depuis la CLI : `../memoire_mcp/.venv/bin/python ../memoire_mcp/memoire.py --project /chemin/projet recent` (ou `stats --compact`).
- Un souci de mémoire (base inaccessible, disque, secret refusé) n'interrompt jamais la mission : l'événement est consigné dans `JOURNAL.md` et le runner continue.
- Le **MOTD permanent** de la mémoire partagée (par défaut : ne consigner ni les confirmations ni les affirmations de Julien) est renvoyé en tête de chaque `memory_context` et injecté dans les prompts coordinateur/codeurs ; personnalisable via `../memoire_mcp/.venv/bin/python ../memoire_mcp/memoire.py motd --set "…"`.

### Modes d'équipe (sélecteur en haut du dashboard)
Le préréglage actif est stocké dans `.equipe/MODE` et se change avec le sélecteur **MODE** (ou `POST /api/mode` `{"mode": "..."}`) ; il s'applique au prochain lancement et le sélecteur est désactivé pendant une mission. Pour la CLI : `TEAM_MODE=atelier` ou écrire le mot dans `.equipe/MODE` avant `main.py run`.

| Mode | Effet |
| --- | --- |
| `cockpit` | **Git manuel** : dépôt initialisé au démarrage, aucune branche de mission ni commit automatique ; tout le reste (pause/chat, shell, mémoire, panneau Git) reste actif. |
| `atelier` (défaut) | **Git auto** : branche `mission/<slug>-<date>` + commit par tranche acceptée. |
| `amiral` | **Git auto + validation humaine** : une tâche dont les tests sont OK reste en `review` avec le badge « ⏳ validation humaine » et les boutons **✓ Accepter / ✗ Refuser** (motif possible) ; le coordinateur ne la passe `done` (et ne la commite) qu'après ta décision (API `POST /api/tasks/{id}/approval`). |

### Git automatique (activé par défaut en atelier/amiral)
```dotenv
TEAM_GIT_ENABLED=true          # dépôt propre au projet, suivi Git automatique
TEAM_GIT_AUTO_BRANCH=true      # (piloté par le mode) branche mission/<slug>-<horodatage> au lancement
TEAM_GIT_AUTO_COMMIT=true      # (piloté par le mode) commit des fichiers de chaque tranche acceptée
TEAM_MODE=atelier              # cockpit | atelier | amiral (défaut) — .equipe/MODE prioritaire
```
- Le dépôt est initialisé dans le répertoire projet s'il n'existe pas (`git init -b main`), avec identité locale `Luna Team <luna@crewai.local>` si aucune n'est configurée et exclusion de `.equipe/`, `__pycache__/`, etc. dans `.git/info/exclude`.
- À la reprise d'une mission (sans `--fresh`) sur une branche `mission/...`, la branche est réutilisée ; sinon une nouvelle branche est créée.
- Seuls les fichiers écrits par la tranche acceptée sont commités (`T-XXXX — titre`) ; jamais `.equipe/`.
- Le dashboard permet en plus : commit manuel, création/checkout de branche, fusion, `git revert` du dernier commit, diff (working tree ou commit) et **push avec confirmation** (jamais automatique). Les opérations manuelles sont bloquées pendant une mission.

### Pause, reprise et chat humain
- **⏸ Pause** écrit `.equipe/PAUSE` ; le runner s'arrête au prochain point sûr (avant coordinateur / avant codeurs), passe `RUN_STATE.paused=true` et `ETAT.phase=PAUSE`, puis attend. **▶ Reprendre** supprime le fichier et relance.
- Le chat humain est stocké dans `.equipe/CHAT.jsonl` ; les nouveaux messages humains sont injectés dans le prompt du coordinateur (« CONSIGNES HUMAINES PRIORITAIRES »), puis marqués comme lus. Le coordinateur répond via `reponse_humain`, affiché dans le fil du dashboard.
- En CLI, on peut aussi poser une pause avec `touch .equipe/PAUSE`.

### Shell dans une seconde fenêtre
- `GET /shell` : page autonome (thème Luna) avec xterm.js local, raccourcis `pwd`, `ls -la`, `git status`, `git log`, `git branch -a`, `clear`, bouton Reconnecter/Fermer.
- `WS /ws/shell` : PTY bash réel dans le répertoire du projet (`TERM=xterm-256color`, `HISTFILE=/dev/null`, `LUNA_PROJECT`), redimensionnement prises en charge, processus tué à la fermeture.
- Le dashboard reste léger : bouton **🖥 Terminal ↗** pour ouvrir la fenêtre. Le shell n'est pas filtré par les garde-fous de commandes du runner (usage local).

---

## 5. Utilisation (CLI)

Toutes les commandes se lancent depuis `crewai_equipe/` (le `.env` y est lu automatiquement).

```bash
# Vérifier le modèle (préflight LangChain réel)
.venv/bin/python main.py check-llm

# Lancer une mission dans un répertoire cible
.venv/bin/python main.py run \
  --project /chemin/du/projet \
  --mission "Créer une petite API Flask de gestion de tâches avec tests pytest et README"

# Depuis un fichier de mission, en repartant de zéro (archive l'ancien .equipe)
.venv/bin/python main.py run --project /chemin/du/projet \
  --mission-file mission.md --fresh

# Mode démo local (sans LLM, sans réseau) — parfait pour tester
.venv/bin/python main.py demo --project /tmp/mon-bac-a-sable --fresh

# Initialiser seulement la structure .equipe dans un projet
.venv/bin/python main.py init --project /chemin/du/projet --mission "..."
```

Le runner affiche à la fin `Mission: TERMINEE|BLOQUEE|ANNULEE (code N)` et le chemin de `RAPPORT_FINAL.md` ou `BLOCAGE.md`. En cas de blocage sur le budget de cycles (`TEAM_MAX_CYCLES`), relancez sans `--fresh` après avoir corrigé/ajusté : les tâches `doing` orphelines sont remises en `todo`.

---

## 6. Le dashboard « Luna Command Center »

```bash
.venv/bin/python main.py dashboard --project /chemin/du/projet --port 8787
# → http://127.0.0.1:8787

# Depuis n'importe quel dossier de la machine (le dossier courant sert de point de départ,
# puis on choisit/crée le répertoire du projet directement dans le dashboard) :
python3 /home/datatwix/devellopement/promptmanager/crewai_equipe/main.py dashboard
```

- **Page unique** : `equipe/web/index.html` (aucune ressource externe, polices système, thème sombre néon mint/violet, responsive).
- **Fichiers du projet en lecture seule + nano embarqué** : panneau « Fichiers du projet » listant tous les fichiers du projet (`.equipe/`, `.git`, dépendances exclus) avec liens cliquables ; un clic ouvre le fichier dans une **fenêtre du dashboard embarquant `nano --view`** (lecture seule) : PTY réel côté serveur + **xterm.js servi localement** (`equipe/web/vendor/`, aucun CDN). Dans la fenêtre : `Ctrl+X` quitte, `Ctrl+W` recherche, flèches/Page↑↓ naviguent ; aucune modification n'est possible ni enregistrée. La fermeture de la fenêtre ou du navigateur tue le processus nano ; chemins validés (pas de `..`, pas d'accès à `.equipe`).
- **Temps réel** : le JS interroge `/api/state`, `/api/run/status` et `/api/files` toutes les 1,5 s.
- **Sélecteur de projet (bouton « 📁 Changer / Créer… »)** : modale « Répertoire du projet » avec :
  - champ de chemin (absolu, `~` accepté, ou relatif à ton dossier personnel) + bouton **Aller** ;
  - navigation **↑ Parent**, **🏠 Accueil**, liste des sous-répertoires (les projets contenant déjà `.equipe/` sont marqués, les dossiers vides aussi) ;
  - **＋ Créer ce dossier** (nom simple dans le dossier courant) et **Créer le chemin saisi** (crée toute l'arborescence absente) ;
  - **✓ Choisir ce dossier** pour valider ; `.equipe/` y est initialisé sans écraser l'existant. Le sélecteur est désactivé/gardé tant qu'une mission tourne.
  - Le répertoire choisi est ensuite affiché dans le hero et dans la modale « Nouvelle mission » (bouton **Changer / Créer…** à côté du projet cible) ; la mission est lancée dedans.
- **Vue** : titre de mission, pourcentage de progression, cycle `n / max`, compteurs (terminées, en cours, revue, à faire, bloquées, tentatives), 3 cartes d'agents (état, tâche en cours), kanban 5 colonnes (À faire / En cours / En revue / Terminées / Bloquées) avec badges de test, feed des messages, terminal du journal, log brut du runner.
- **Bouton « ＋ Nouvelle mission »** : ouvre une modale avec la mission, le projet cible (modifiable), l'option « Mode démo local » et « Repartir de zéro ». Le dashboard lance le runner en sous-processus dans le répertoire choisi et affiche sa progression.
- **Bouton « Arrêter »** : dépose `.equipe/STOP` et envoie `SIGINT` au processus géré ; le runner termine proprement (mission `ANNULEE`, messages de fin).
- **API** : `GET /api/health`, `GET /api/state`, `GET /api/projects/browse?path=…`, `POST /api/project/select` (`{path, create}`), `GET /api/files`, `GET /api/file?path=…`, `WS /ws/nano?path=…` (nano `--view` en PTY, sortie binaire, entrées/redimensionnement JSON), `GET /api/git`, `GET /api/git/diff?commit=…`, `POST /api/git/{init,commit,branch,checkout,merge,merge-abort,revert-last,revert-abort,push}`, `POST /api/mode` (`{mode}`), `POST /api/tasks/{id}/approval` (`{decision, commentaire}`), `GET /api/chat`, `POST /api/chat` (`{message}`), `POST /api/run/pause`, `POST /api/run/resume`, `/shell`, `WS /ws/shell`, `GET /api/run/status`, `POST /api/run/start` (`{mission, fresh, demo, project_dir?, create_project?}`), `POST /api/run/stop`.
- **Sécurité** : le dashboard n'a pas d'authentification ; il écoute par défaut sur `127.0.0.1`. Ne l'expose pas sur le réseau public sans protection. Le sélecteur liste les répertoires mais ne lit aucun contenu de fichier. Le runner reste utilisable sans dashboard.

---

## 6 bis. Luna TUI — interface terminal (comme un OpenCode très basique)

> **Documentation complète : [`TUI.md`](./TUI.md)** (écran, toutes les touches/commandes, workflows, architecture, limites, dépannage).

```bash
# Commande globale installée par install.sh (~/.local/bin/crewai) :
cd /mon/projet && crewai                                      # Luna TUI dans le dossier courant
crewai --demo                                                 # démo sans LLM
crewai dashboard --project /mon/projet                        # (ou run, demo, init, check-llm)

# Sans la commande globale :
.venv/bin/python main.py tui --project /chemin/du/projet      # vraie mission (gpt-6-luna)
.venv/bin/python main.py tui --project /tmp/demo --demo       # démo sans LLM
.venv/bin/python main.py tui                                 # projet = dossier courant
```
> `textual==8.2.8` est dans `requirements.txt` : relance `bash install.sh` (ou `.venv/bin/pip install -r requirements.txt`) si besoin.

- **Principe** : au repos, tape une **mission** puis Entrée → elle démarre dans le projet (fresh) ; pendant une mission, tape simplement un **message** puis Entrée → il part au coordinateur (chat humain, traité au prochain cycle). Le runner tourne en sous-processus, le TUI observe `.equipe/` en temps réel (rafraîchissement 0,6 s).
- **Onglets** : `F1` Flux (agents + tâches + tests + validation humaine), `F2` Journal, `F3` Chat coordinateur, `F4` Fichiers (Entrée = `nano --view` lecture seule), `F5` Git (état, branches, commits, diff), `F6` MCP (serveurs du projet + modèles `memoire-partagee`/`agentswired` ; `/mcp` l'ouvre), `F7` Logs (journal du runner : préflight LLM, erreurs, tracebacks ; `/logs`).
- **Touches** : `Ctrl+P` Pause/Reprendre (pause coopérative), `Ctrl+S` shell bash interactif dans le projet (suspend le TUI, `exit` pour revenir), `Ctrl+R` rafraîchir, `Ctrl+Y` / `/copy` copier tout l'onglet actif (OSC 52 + presse-papiers X11 via Tkinter + sauvegarde `/tmp/luna-copie-<onglet>.txt`), `Ctrl+C` copier la sélection (glisser ou Shift+glisser), `Ctrl+Q` quitter (arrête proprement la mission gérée).
- **Reprise à la réouverture** : relancer `crewai` dans un dossier avec une mission non terminée (`EN_COURS`, `ANNULEE`, `BLOQUEE`, `EN_PAUSE`, `A_INITIALISER`) reprend automatiquement la mission sans archiver `.equipe/` ; une mission `TERMINEE` n'est pas relancée.
- **Bouton GitHub** : en bas à droite de la saisie, `💻 Local seul` ↔ `🌐 GitHub (privé)` ; activé, le prochain `/project` ou `/new` crée aussi le dépôt GitHub privé et pousse le commit initial.
- **Commandes** (`/help` en jeu) :
  - Mission/chat : `/run <mission>`, `/continue`, `/chat <texte>`, `/pause`, `/resume`, `/stop`, `/mode [cockpit|atelier|amiral]`, `/approve <T-XXXX> [commentaire]`, `/reject <T-XXXX> [commentaire]`.
  - Projet/fichiers : `/project <chemin>` (ou `/new`), `/files`, `/nano <chemin>` (`nano --view`), `/cat <chemin>`, `/shell`.
  - MCP : `/mcp`, `/mcp add <nom> local <commande…>`, `/mcp add <nom> remote <url>`, `/mcp add memoire-partagee`, `/mcp add agentswired`, `/mcp remove <nom>`.
  - Git : `/git` (onglet), `/git init`, `/git commit <msg>`, `/git diff [sha]`, `/git branch <nom>`, `/git checkout <branche>`, `/git merge <branche>`, `/git revert`, `/git push` (tape explicite = confirmation). Les opérations Git manuelles sont bloquées pendant une mission.
  - Divers : `/status`, `/help`, `/quit`.
- **Modes** : le mode actif est lu/écrit dans `.equipe/MODE` et transmis au runner (`TEAM_MODE`) ; `cockpit` = Git manuel, `atelier` = Git auto, `amiral` = Git auto + validation humaine. En mode amiral, les tâches en attente sont signalées `⏳ validation humaine (mode amiral)` dans Flux et se valident directement dans le TUI avec `/approve T-XXXX [commentaire]` ou `/reject T-XXXX [commentaire]` (même mécanisme que le dashboard).
- **Limites** : `nano` est en lecture seule ; shell/nano nécessitent un terminal interactif (suspend le TUI puis le restaure) ; pas d'édition intégrée des fichiers.

---

## 6 ter. Création de projet : local ou GitHub

- **Dashboard** : dans « Répertoire du projet », coche **🌐 Créer aussi sur GitHub**, choisis **Privé** (défaut) ou **Public**, puis utilise **＋ Créer ce dossier** ou **Créer le chemin saisi**. Le répertoire local est toujours créé ; si GitHub réussit, un dépôt est créé (`api.github.com/user/repos`), `origin` est ajouté (`https://github.com/<owner>/<repo>.git`, sans jeton) et un commit initial est poussé (message vide autorisé si le projet n'a encore aucun fichier suivi). Le hint indique si un jeton GitHub est détecté.
- **TUI** : clique le bouton à droite de la saisie pour passer de `💻 Local seul` à `🌐 GitHub (privé)`, puis `/project <chemin>` ou `/new <chemin>`. Après la tentative, le bouton revient à `Local seul`.
- **Jeton** : `GITHUB_TOKEN` (ou `GH_TOKEN`) dans `.env`/l'environnement, scope `repo` (ou fine-grained « Administration: repository creation » + contents write), ou `gh auth token` si `gh` est installé et authentifié. Le jeton n'est jamais journalisé, ni écrit dans `.git/config`, ni conservé dans le projet (push HTTPS via `GIT_ASKPASS` éphémère).
- **Nom du dépôt** : slug du nom du dossier (accents retirés, minuscules) ; personnalisable via l'API (`github_repo`).
- **Échecs** : si GitHub échoue (pas de jeton, nom déjà pris, push refusé…), le projet local reste créé/sélectionné et l'erreur est affichée (journal `github-erreur`) ; le dépôt distant peut exister sans push si seul le push a échoué.
- **Déjà un remote `origin`** : la création GitHub est refusée (pas d'écrasement) ; utilise le panneau Git / `/git push`.

## 6 quater. Serveurs MCP du projet

- **Dashboard** : bouton **🧩 MCP** (barre du haut) → modale listant les serveurs de `opencode.json`, suppression, ajout local (`command` parsée avec `shlex`, ex. `/chemin/python /chemin/serveur.py --arg`) ou remote (`url` http/https), plus boutons rapides **＋ memoire-partagee** (mémoire partagée locale si `memoire_mcp` est présent à côté) et **＋ agentswired** (`http://127.0.0.1:10240/mcp`).
- **TUI** : `/mcp` (liste), `/mcp add <nom> local <commande…>`, `/mcp add <nom> remote <url>`, `/mcp add memoire-partagee`, `/mcp add agentswired`, `/mcp remove <nom>`.
- **Stockage** : fichier `opencode.json` à la racine du projet (format OpenCode `mcp` : `{"type":"local","command":[...],"enabled":true}` ou `{"type":"remote","url":"...","enabled":true}`), les autres clés existantes sont conservées. Aucun secret n'est géré ici (pas d'en-têtes/env) ; ne mets pas de jeton dans ce fichier. Le runner CrewAI n'utilise pas ces serveurs (seule la mémoire partagée intégrée est appelée) ; ils sont là pour OpenCode et les autres clients MCP du projet.

---

## 7. Structure du projet

```
crewai_equipe/
├── main.py                    # CLI : run, demo, dashboard, init, check-llm
├── crewai                     # lanceur global (~/.local/bin/crewai) → Luna TUI dans le dossier courant
├── install.sh                 # venv + dépendances + lien ~/.local/bin/crewai
├── requirements.txt           # versions testées (CrewAI, LangChain, FastAPI, Textual…)
├── .env.example
├── README.md
├── TUI.md                      # documentation complète de Luna TUI (terminal interactif)
├── equipe/
│   ├── settings.py            # env, LLM_MODEL=gpt-6-luna, OPENAI_API_KEY/LLM_API_KEY, défauts
│   ├── llm.py                 # LLM CrewAI + préflight LangChain ; sans clé OpenAI obligatoire
│   ├── schemas.py             # Pydantic : CoordinatorDecision, CoderResult, RunState…
│   ├── prompts.py             # prompts français (JSON strict) coordinateur + codeurs
│   ├── crew.py                # exécution CrewAI (Agent/Task/Crew/Process) + parsing JSON
│   ├── store.py               # protocole .equipe/ (tâches, messages, journal, rapports…)
│   ├── runner.py              # boucle coordinateur ↔ 2 codeurs, garde-fous, clôture
│   ├── demo_brain.py          # cerveau démo déterministe (--demo)
│   ├── dashboard.py           # FastAPI : page + API + sélecteur de projet + nano lecture seule (PTY/WS)
│   ├── tui.py                 # Luna TUI (Textual) : mission/chat, pause, Git, fichiers/nano, shell, onglets F1–F7 (dont MCP et Logs)
│   ├── github_tools.py        # création dépôt GitHub (API REST) + commit initial + push HTTPS éphémère
│   ├── mcp_tools.py           # gestion des serveurs MCP du projet dans opencode.json (list/add/remove/defaults)
│   ├── memory_store.py        # mémoire partagée compressée (SQLite + raw/zlib/lzma), même base que memoire_mcp
│   ├── git_tools.py           # opérations Git sûres (init, status, commit, branches, merge, revert, push, diff)
│   ├── web/index.html         # dashboard « Luna Command Center »
│   ├── web/shell.html         # terminal Luna en fenêtre séparée (xterm.js + PTY bash)
│       web/vendor/            # xterm.js + addon-fit (MIT, servis localement, aucun CDN)
└── tests/
    ├── test_protocol.py       # store, parsing, settings, garde-fous, démo E2E
    ├── test_crewai_e2e.py     # vrai CrewAI + LangChain contre faux endpoint OpenAI
    ├── test_dashboard.py      # FastAPI TestClient + lancement géré en démo
    ├── test_memory_integration.py # bilan mission auto, notes coordinateur, secrets refusés, désactivation
    ├── test_git_tools.py      # init, commit, diff, branches, merge, revert, push vers remote bare
    ├── test_modes.py          # Git auto du runner, chat/reponse/consignes, pause/reprise, API Git/chat/shell
    ├── test_tui.py            # Luna TUI headless (Textual run_test) : commandes, chat, projet, mission démo, Git, GitHub, MCP
    ├── test_github_tools.py   # API GitHub mockée, jeton, commit initial (vide/non vide), push simulé, échecs partiels
    ├── test_mcp_tools.py      # opencode.json : ajout/remplacement/retrait local & remote, modèles, validations, préservation
    ├── test_launcher.py       # commande `crewai` : routage TUI + sous-commandes
    └── fake_llm_server.py     # faux serveur compatible OpenAI pour les tests
```

---

## 8. Protocole `.equipe/` (créé dans le projet cible)

```
.equipe/
  MISSION.md          # mission (## Demande)
  ETAT.md             # mission: EN_COURS|TERMINEE|BLOQUEE|ANNULEE ; phase ; compteurs ; agents
  BACKLOG.md          # vue lisible des tranches
  RECURRENCE.md       # (défini ; les contrôles récurrents sont faits par la boucle du runner)
  JOURNAL.md          # journal horodaté append-only
  EQUIPE_WIRE.md      # mapping AgentsWired (non utilisé par ce runner CrewAI)
  RUN_STATE.json      # état d'exécution : cycle, max_cycles, mode, modèle, pid, exit_reason…
  RAPPORT_FINAL.md    # rapport final (mission TERMINEE)
  BLOCAGE.md          # créé si mission BLOQUEE (budget de cycles, erreur orchestrateur)
  STOP                # marqueur d'arrêt demandé (dashboard)
  runner.log          # log du dernier run lancé depuis le dashboard
  taches/T-XXXX.md    # fiches de tâches (statut todo/doing/review/done/blocked/cancelled)
  recu/T-XXXX.agentCodageN.md   # rapports des codeurs
  messages/{coordinateur,agentCodage1,agentCodage2}/  # messages (lus dans traites/)
  verrous/            # verrous T-XXXX.lock pendant l'exécution
  bloquees/           # notes de blocage
  archive/            # archivage éventuel
  .runtime/           # runtime.json par tâche (test, tentatives, revue) + RUN_STATE
```

Le cycle d'une tranche : création par le coordinateur → `prise` par le codeur (`doing`) → fichiers/commandes/test → rapport + `review` → revue coordinateur (`done` ou retour `todo` avec `Retour de revue`) → enchaînement.

### Garde-fous
- Écritures **uniquement** dans les `fichiers_autorises` de la tranche, dans la racine du projet, jamais dans `.equipe/`, jamais de `..` ; tout écart rejette l'ensemble des écritures.
- Taille max par fichier (`TEAM_MAX_FILE_CHARS`, 60 000 caractères par défaut).
- Commandes exécutées dans la racine du projet, `timeout` (`TEAM_COMMAND_TIMEOUT`), motifs destructifs interdits (`sudo`, `rm -rf /`, `mkfs`, `dd if=`, `shutdown`, pipe vers shell, `git push`, `git reset --hard`, etc.).
- Le coordinateur ne voit que des résumés ; les secrets ne sont jamais envoyés dans les prompts et la clé API est expurgée des sorties de commandes.
- Aucune donnée réelle : les tests et exemples sont synthétiques.
- Le coordinateur ne peut accepter une tâche que si le test s'est réellement terminé avec le code 0 et si le rapport existe.

---

## 9. Tests

```bash
cd crewai_equipe
.venv/bin/python -m unittest discover -s tests -v
```

- `test_protocol.py` : aller-retour fiche de tâche, chemins autorisés, chevauchements, garde-fous de commandes, messages/journal, résolution de clé (`OPENAI_API_KEY`), parsing JSON, normalisation, **run démo complet 3 tranches**.
- `test_crewai_e2e.py` : **vrai appel CrewAI + vrai préflight LangChain** contre un faux serveur compatible OpenAI local (sans réseau externe) — vérifie `gpt-6-luna` + sortie `hello luna` / `gpt-6-luna` et mission `TERMINEE`.
- `test_dashboard.py` : page HTML, `/api/state`, `/api/run/status`, lancement d'une mission démo depuis l'API, **parcours de répertoires, création/sélection d'un nouveau projet et lancement d'une mission dans un autre répertoire créé à la volée**, liste/lecture des fichiers, gardes de chemins et assets xterm locaux.
- `test_memory_integration.py` : bilan de mission sauvegardé automatiquement et rechargeable via `memory_context`, notes `memoires` du coordinateur enregistrées, secrets refusés proprement, mémoire désactivée sans création de base.
- `test_git_tools.py` : initialisation, identité/exclusions, commits, diff, branches, fusion, revert, push vers un remote bare, branche de mission et commits ciblés par tranche.
- `test_modes.py` : Git automatique du runner (branche + commits par tranche), chat humain → prompt coordinateur → réponse, pause/reprise réelle pendant une mission, endpoints `/api/git*`, `/api/chat`, `/api/run/pause`, page `/shell`, **mode cockpit** (Git manuel sans commits auto), **mode amiral** (validation humaine obligatoire des 3 tâches), API `/api/mode` et `/api/tasks/{id}/approval`.

- `test_tui.py` : application Luna TUI testée sans terminal réel (`run_test` Textual) — onglets/composants, `/mode`, `/help`, `/chat`, `/project` (création), lancement d'une mission démo par simple saisie et attente `TERMINEE`, `/git init` + `/git commit` + `/git diff`, `/approve` et `/reject` (validation humaine), bouton GitHub + création de projet, commandes `/mcp`, reprise automatique à la réouverture (mission non terminée, PID obsolète, mission `TERMINEE` non relancée), copie d'onglet et de sélection.
- `test_github_tools.py` : noms de dépôt, résolution du jeton, payload API, création + commit initial + remote + push simulé, projet vide (`--allow-empty`), absence de jeton, push en échec (dépôt distant partiel), remote `origin` déjà présent refusé.
- `test_mcp_tools.py` : `opencode.json` — ajout local/remote, remplacement, suppression, modèles `memoire-partagee`/`agentswired`, validations et préservation des autres clés.
- `test_launcher.py` : la commande `crewai` lance l'aide TUI et route `dashboard`/`run`/etc. vers `main.py`.

Résultat attendu : `Ran 54 tests ... OK` (les warnings de dépréciation CrewAI sont normaux).

---

## 10. Licence

Ce projet est publié sous **licence MIT** — voir le fichier [`LICENSE`](./LICENSE).  
Copyright (c) 2026 data-Twx.

## 11. Limites et précautions

- **Python 3.13** requis en pratique pour CrewAI 1.15.54 (testé) ; Python 3.14 peut échouer à l'installation des dépendances.
- Le modèle `gpt-6-luna` doit être servi par un endpoint compatible OpenAI (`LLM_BASE_URL`) ou par OpenAI avec `OPENAI_API_KEY` si le nom de modèle existe dans ton compte. Le projet n'embarque aucun modèle.
- Les LLM peuvent produire du code incorrect ou des sorties non conformes : le runner retente, refuse, ou bloque ; une **relecture humaine** reste nécessaire avant usage réel.
- Pas de parallélisme multi-processus pour les écritures : deux codeurs travaillent en threads LLM, le runner applique les fichiers séquentiellement ; les tranches qui se chevauchent sont sérialisées.
- Le dashboard n'a pas d'authentification et le runner exécute des commandes locales générées par le modèle : usage local uniquement, projet cible de confiance.
- Les contrôles récurrents (revue, intégration, hygiène) sont exécutés par la boucle du runner à chaque cycle ; `RECURRENCE.md` est un emplacement de suivi extensible, pas un planificateur externe.
