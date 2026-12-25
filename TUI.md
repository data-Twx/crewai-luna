# Luna TUI — documentation complète

Interface en terminal (Textual) pour piloter l'équipe CrewAI **sans serveur web ni navigateur**, à la manière d'un OpenCode très basique : tu tapes une mission, l'équipe la découpe et la réalise ; tu peux suivre, mettre en pause, discuter avec le coordinateur, consulter les fichiers, lancer un shell et gérer Git.

> Fichier source : `equipe/tui.py` · point d'entrée : `main.py tui` · dépendance : `textual==8.2.8` (dans `requirements.txt`).

---

## 1. Installation et lancement

```bash
cd /home/datatwix/devellopement/promptmanager/crewai_equipe
bash install.sh                 # installe textual==8.2.8 + la commande globale `crewai` (~/.local/bin/crewai)

# Depuis n'importe quel dossier projet :
cd /chemin/du/projet && crewai               # lance Luna TUI dans le projet (dossier courant)
crewai --demo                                # démo locale sans LLM
crewai dashboard --project /chemin/projet    # raccourci : route dashboard/run/demo/init/check-llm vers main.py
crewai --help                                # aide de la TUI

# Sans la commande globale :
.venv/bin/python main.py tui --project /chemin/du/projet
.venv/bin/python main.py tui --project /tmp/demo --demo     # démo locale sans LLM
.venv/bin/python main.py tui                                # projet = dossier courant
```

- `crewai` est un lien vers `/home/datatwix/devellopement/promptmanager/crewai_equipe/crewai` ; s'il n'est pas trouvé, vérifie que `~/.local/bin` est dans `PATH` (sinon relance `bash install.sh`, il l'indique).
- `--project` : répertoire de travail (créé et initialisé avec `.equipe/` s'il n'existe pas). Sans argument, `crewai` utilise le **dossier courant**.
- `--demo` : missions jouées par le cerveau déterministe (aucun appel LLM, idéal pour tester l'interface).
- Options communes aussi acceptées : `--model`, `--base-url`, `--provider` (sinon lus dans `.env`).
- Lancement possible depuis n'importe quel dossier (les chemins sont résolus depuis le dossier de l'outil).
- Pour la vraie mission : `gpt-6-luna` via `LLM_BASE_URL` ou `OPENAI_API_KEY` (voir `README.md`).
- GitHub (optionnel) : `GITHUB_TOKEN`/`GH_TOKEN` avec scope `repo` dans `.env` ou `gh auth token` (voir § 5 et `README.md`).

---

## 2. Écran

```
┌───────────────────────────────────────────────────────────────────────────────┐
│ ◇ LUNA TUI  /chemin/projet  mode atelier (Atelier — Git auto)  git mission/… │  ← en-tête (2 lignes)
│ mission: EN COURS  phase EXECUTION  cycle 2/40  tâches done 1 · doing 1 …    │
├───────────────────────────────────────────────────────────────────────────────┤
│ Flux | Journal | Chat | Fichiers | Git | MCP | Logs                           │  ← onglets F1–F7
│ [C] coordinateur (actif)  [01] agentCodage1 (actif — T-0002)  [02] …          │  ← agents (onglet Flux)
│ DOING    T-0002 Créer le module luna …     agentCodage2 · P0                   │  ← tâches + tests
│ DONE     T-0001 Créer le module hello …    test OK                             │
├───────────────────────────────────────────────────────────────────────────────┤
│ ❯ [ Mission, message au coordinateur, ou /help … ]                            │  ← saisie (toujours là)
├───────────────────────────────────────────────────────────────────────────────┤
│ Au repos — tape une mission… · /help · F1–F7 onglets · /quit                  │  ← aide contextuelle
│ Ctrl+Q Quitter  Ctrl+P Pause/Reprendre  Ctrl+S Shell  Ctrl+R Rafraîchir …      │  ← pied Textual
└───────────────────────────────────────────────────────────────────────────────┘
```

### En-tête
- **Projet** : répertoire actif (absolu).
- **Mode** : `cockpit`, `atelier` ou `amiral` + libellé.
- **Git** : `git off` si désactivé, `git on` ou nom de la branche du run (`git_branch`).
- **Mémoire** : `🧠 mémoire on/off` selon les réglages (`.env`).
- **Mission** : `EN COURS`, `EN PAUSE`, `TERMINEE`, `BLOQUEE`, `ANNULEE`, `A_INITIALISER` ; phase, cycle `n/max` ; compteurs `done / doing / review / todo / blocked` ; pid du sous-processus ou code du dernier run.

### Onglets
| Onglet | Touche | Contenu |
| --- | --- | --- |
| **Flux** | `F1` | Cartes des 3 agents (état, tâche en cours) + liste des tâches : statut coloré, assigné, priorité, fichiers autorisés, badge `test OK/KO`, `⏳ validation humaine (mode amiral)`, dernier retour de revue. |
| **Journal** | `F2` | `.equipe/JOURNAL.md` en direct (horodatage, agent, événement, détail), ajouté au fil de l'eau. |
| **Chat** | `F3` | Fil humain ↔ coordinateur (`.equipe/CHAT.jsonl`) + messages système du TUI (aide, statut, erreurs du runner). |
| **Fichiers** | `F4` | Liste des fichiers du projet (`.equipe/`, `.git`, dépendances exclus). `↑↓` + `Entrée` = ouvre le fichier dans **`nano --view`** (lecture seule) en suspendant le TUI. |
| **Git** | `F5` | Branche, propreté, modifications, branches, 10 derniers commits + panneau diff (après `/git diff`). |
| **MCP** | `F6` | Serveurs MCP déclarés dans `opencode.json` du projet (type, état, commande/URL) et modèles prêts à ajouter (`memoire-partagee`, `agentswired`). `/mcp` sans argument ouvre cet onglet. |
| **Logs** | `F7` | Journal brut du dernier run runner (`/tmp/luna-tui-<projet>-<pid>.log`) : préflight LLM, erreurs, tracebacks, événements CrewAI. `/logs` l'ouvre ; `Ctrl+Y` le copie. |

---

## 3. La saisie principale (`❯`)

Tout se pilote depuis la ligne de saisie en bas :

| Situation | Ce que tu tapes | Effet |
| --- | --- | --- |
| Aucune mission en cours (au repos) | `Créer une API Flask avec tests pytest` + `Entrée` | **Lance une nouvelle mission** dans le projet courant (équivalent `/run …`) : `.equipe/` existant est archivé (`.equipe.archive-…`), branche de mission créée selon le mode, puis le runner démarre. |
| Mission en cours ou en pause | `Utilise pytest, pas unittest` + `Entrée` | **Message au coordinateur** : ajouté à `.equipe/CHAT.jsonl` et injecté en priorité dans le prompt du coordinateur au prochain cycle (onglet Chat). |
| N'importe quand | `/commande …` + `Entrée` | Exécute une commande (voir § 5). |

> Un message envoyé **pendant une pause** attend la reprise (`/resume` ou `Ctrl+P`) pour être traité par le coordinateur. Le coordinateur répond via `reponse_humain`, visible dans l'onglet Chat.

L'historique de commandes n'est pas persistant (relance `/help` pour la liste).

---

## 4. Raccourcis clavier

| Touche | Action |
| --- | --- |
| `F1` … `F7` | Aller à l'onglet Flux / Journal / Chat / Fichiers / Git / MCP / Logs |
| `Ctrl+P` | **Pause / Reprendre** (pause coopérative : le runner s'arrête au prochain point sûr, fichier `.equipe/PAUSE`) |
| `Ctrl+S` | Ouvrir un **shell bash** interactif dans le projet (le TUI se suspend ; `exit` pour revenir) — refusé si une mission tourne |
| `Ctrl+R` | Rafraîchir immédiatement tous les panneaux |
| `Ctrl+C` / `Super+C` | Copier le texte sélectionné à la souris (glisser sur l'onglet Flux, Chat, etc.) |
| `Ctrl+Y` / `/copy` | Copier tout le contenu de l'onglet actif (Flux, Journal, Chat, Fichiers, Git, MCP, Logs) dans le presse-papiers |
| `Ctrl+Q` | Quitter (arrête proprement la mission gérée : `STOP` + `SIGINT`) |
| `Entrée` (dans Fichiers) | Ouvrir le fichier sélectionné dans `nano --view` (lecture seule) |
| `↑` / `↓` | Naviguer dans la liste des fichiers (onglet Fichiers) ou l'historique du champ de saisie |

Le TUI sonde `.equipe/` toutes les **0,8 s** ; inutile de rafraîchir à la main sauf blocage perçu. Seul l'onglet actif est rendu à chaque tick (changement d'onglet = rafraîchissement complet immédiat) ; `git status`, l'arbre des fichiers et la config MCP sont mis en cache/throttlés (2,5 à 3 s), et Journal/Chat ne sont relus que si leur fichier change — d'où une interface fluide même sur un gros projet.

**Copier** : `Ctrl+Y` (ou `/copy`) copie tout l'onglet actif, sans sélection préalable — le plus fiable. La copie est envoyée à la fois en OSC 52 (terminal) et dans le **presse-papiers X11/Wayland** via un petit processus Tkinter (utile si ton terminal ne gère pas OSC 52) ; une sauvegarde texte est aussi écrite dans `/tmp/luna-copie-<onglet>.txt` (chemin affiché dans la notification). Pour une portion précise : glisser la souris — ou **Shift+glisser** si ton terminal capture le glisser pour sa propre sélection — puis `Ctrl+C` (ou le copier natif du terminal). Coller avec `Ctrl+V` / clic droit.

**Chat sans retour ?** Vérifie l'onglet **F7 Logs** : si le runner affiche `Configuration LLM incomplète`, `OPENAI_API_KEY` n'était pas exportée dans le terminal qui a lancé `crewai` (ou `LLM_BASE_URL` est vide). Pour une clé persistante : `crewai set-key --from-env` (ou `crewai set-key`, saisie masquée) l'écrit dans `crewai_equipe/.env` (chmod 600, ignoré par Git), puis relance `crewai`.

**Réouverture / reprise automatique** : en lançant `crewai` dans un dossier qui contient déjà une mission non terminée (états `EN_COURS`, `A_INITIALISER`, `ANNULEE`, `BLOQUEE`, `EN_PAUSE`), le TUI relance automatiquement le runner en mode reprise (`--continue` implicite, sans archiver `.equipe/`) ; une mission `TERMINEE` n'est pas relancée. Si le `pid` enregistré dans `RUN_STATE.json` n'existe plus, l'état `running` est considéré comme obsolète et la mission est reprise. Un message tapé dans le chat alors que la mission n'est pas terminée mais que le runner est arrêté est enregistré **et** relance la mission.

---

## 5. Commandes (`/help` en jeu)

### Mission et chat
| Commande | Effet |
| --- | --- |
| `/run <mission>` | Lancer une nouvelle mission (archive l'ancien `.equipe/`, crée la branche selon le mode). |
| `/continue` | Relancer **sans archiver** la mission existante (utile après `BLOQUEE`, `ANNULEE`, arrêt ou pause). Sur une mission déjà `TERMINEE`, le runner s'arrête en le signalant ; utilise `/run` pour une nouvelle mission. |
| `/chat <texte>` | Envoyer un message au coordinateur. Si la mission existante n'est pas terminée et que le runner est arrêté, le message est enregistré puis la mission **reprend automatiquement** pour qu'il soit traité. ⚠ Au repos suivi d'un `/run`, le message sera archivé avec l'ancien `.equipe/`. |
| `/logs` | Ouvrir l'onglet **Logs** (F7) : journal du dernier run runner. |
| `/memory-cleanup` | Afficher les suggestions de l'auditeur mémoire. Elles ne sont jamais appliquées automatiquement. |
| `/copy` | Copier tout le contenu de l'onglet actif dans le presse-papiers (équivalent `Ctrl+Y`). |
| `/pause` · `/resume` | Poser / retirer `.equipe/PAUSE` (même effet que `Ctrl+P`). |
| `/stop` | Demander l'arrêt de la mission (`STOP` + `SIGINT` au process géré). |
| `/mode` | Afficher le mode actuel. |
| `/mode cockpit\|atelier\|amiral` | Changer de mode (refusé si une mission tourne et que le mode change) ; écrit `.equipe/MODE`. |
| `/approve <T-XXXX> [commentaire]` | Valider humainement une tâche en `review` (mode amiral) — enregistre la décision, le coordinateur l'acceptera au cycle suivant. |
| `/reject <T-XXXX> [commentaire]` | Refuser une tâche en `review` (commentaire transmis comme retour de revue) ; elle repart en correction. |

### Projet, fichiers, shell
| Commande | Effet |
| --- | --- |
| `/project <chemin>` · `/new <chemin>` | Changer de répertoire projet (créé + `.equipe/` initialisé si absent) ; refusé si une mission tourne. Un chemin relatif part du dossier courant. |
| `/files` | Rafraîchir et ouvrir l'onglet Fichiers. |
| `/nano <chemin>` | Ouvrir le fichier dans `nano --view` (lecture seule) dans le projet ; suspend le TUI jusqu'à `Ctrl+X`. |
| `/cat <chemin>` | Afficher le début du fichier (4 000 octets) dans l'onglet Chat. |
| `/shell` | Shell interactif dans le projet (comme `Ctrl+S`) ; refusé si une mission tourne. |

### Bouton GitHub de création de projet (à droite de la saisie)
| État du bouton | Effet |
| --- | --- |
| `💻 Local seul` (défaut) | `/project` ou `/new` crée/sélectionne uniquement le répertoire local. |
| `🌐 GitHub (privé)` (un clic bascule) | Le prochain `/project` ou `/new` crée aussi un dépôt **GitHub privé** (nom = slug du dossier), fait un commit initial (vide autorisé) et pousse la branche courante (`origin` en HTTPS, jeton jamais stocké). Le bouton revient ensuite à `Local seul`. |

- Jeton requis : `GITHUB_TOKEN` ou `GH_TOKEN` (scope `repo`) dans `.env`/l'environnement, ou `gh auth token` si `gh` est authentifié. En cas d'échec GitHub (jeton absent, nom déjà pris, push refusé), **le projet local reste créé et actif** et l'erreur est notifiée/journalisée (`github-erreur`).
- Création **publique** non proposée par le bouton TUI (privé par défaut) : utilise le dashboard (choix Privé/Public) ou `POST /api/project/select` avec `github_private: false`.
- Un remote `origin` existant bloque la création GitHub (pas d'écrasement).

### MCP (`opencode.json` du projet)
| Commande | Effet |
| --- | --- |
| `/mcp` | Ouvrir l'onglet **MCP** : serveurs du projet (`opencode.json`) + modèles disponibles (`memoire-partagee`, `agentswired`). |
| `/mcp add <nom> local <commande…>` | Ajouter/remplacer un serveur local (commande découpée avec `shlex`, ex. `/mcp add demo local /usr/bin/python3 /tmp/serveur.py --arg`). |
| `/mcp add <nom> remote <url>` | Ajouter/remplacer un serveur distant `http(s)://…`. |
| `/mcp add memoire-partagee` | Ajouter le modèle local de la mémoire partagée (`memoire_mcp`, si présent à côté). |
| `/mcp add agentswired` | Ajouter le modèle distant AgentsWired (`http://127.0.0.1:10240/mcp`). |
| `/mcp remove <nom>` | Retirer un serveur MCP. |

Le fichier `opencode.json` du projet est mis à jour en préservant les autres clés ; aucune donnée secrète (en-têtes/env) n'y est ajoutée par ces commandes. La TUI ne consomme pas ces MCP elle-même (ils sont destinés à OpenCode et aux autres clients MCP du projet). `memoire-partagee` n'apparaît dans les serveurs **du projet** que s'il y a été ajouté (`/mcp add memoire-partagee` ou bouton dashboard) : sa présence dans la config globale OpenCode/Codex ne la fait pas apparaître ici.

### Git (refusé pendant une mission, sauf `/git` pour consulter)
| Commande | Effet |
| --- | --- |
| `/git` | Afficher l'onglet Git (état, branches, commits). |
| `/git init` | Initialiser le dépôt (`git init -b main`), identité locale si absente, exclusion de `.equipe/`, `__pycache__/`, etc. dans `.git/info/exclude`, commit initial si des fichiers existent. |
| `/git commit <message>` | `git add -A` puis commit. |
| `/git diff [sha]` | Afficher le diff des modifications en cours (ou d'un commit) dans le panneau bas de l'onglet Git. |
| `/git branch <nom>` | Créer une branche et basculer dessus (`git checkout -b`). |
| `/git checkout <branche>` | Basculer sur une branche existante. |
| `/git merge <branche>` | Fusionner une branche dans la branche courante (`git merge --no-edit`). |
| `/git revert` | Annuler le dernier commit par `git revert --no-edit HEAD` (pas de réécriture d'historique). |
| `/git push` | Pousser la branche courante vers `origin` ; le fait de taper la commande vaut confirmation. |

### Divers
| Commande | Effet |
| --- | --- |
| `/status` | Résumé (projet, mode, mission, tâches, run, mémoire/Git) dans l'onglet Chat. |
| `/help` | Affiche l'aide dans l'onglet Chat. |
| `/quit` (ou `/exit`, `/q`) | Quitter proprement (arrêt de la mission gérée). |

---

## 6. Modes d'équipe

| Mode | Comportement |
| --- | --- |
| `cockpit` | **Git manuel** : dépôt initialisé, aucune branche de mission ni commit automatique. Le reste (pause/chat, shell, fichiers, mémoire) reste actif. |
| `atelier` (défaut) | **Git auto** : branche `mission/<slug>-<horodatage>` au lancement + commit des fichiers de chaque tranche acceptée (`T-XXXX — titre`). |
| `amiral` | **Git auto + validation humaine obligatoire** : une tâche dont les tests sont OK reste en `review` avec `⏳ validation humaine` ; tu la valides avec `/approve T-XXXX [commentaire]` ou la refuses avec `/reject T-XXXX [commentaire]`. Sans décision, le coordinateur ne la marque pas `done` et ne la commite pas. |

Le mode est stocké dans `.equipe/MODE`, transmis au runner via `TEAM_MODE`, et modifiable par `/mode …`. Un mode choisi s'applique aux missions suivantes (le runner charge le mode au démarrage).

---

## 7. Déroulé d'une session type

```text
$ .venv/bin/python main.py tui --project ~/projets/mon-api
❯ Créer une petite API Flask de gestion de tâches avec tests pytest et README
   → « Mission lancée (pid 12345, mode atelier) » ; onglet Flux
   … le coordinateur crée T-0001/T-0002, les codeurs travaillent, tests, revues, commits auto
❯ Utilise des réponses JSON et ajoute un endpoint /health
   → message au coordinateur (onglet Chat) ; appliqué au cycle suivant
Ctrl+P
   → EN PAUSE ; tape plusieurs précisions, puis Ctrl+P pour reprendre
F4 → sélectionne tests/test_tasks.py + Entrée → nano --view (Ctrl+X pour revenir)
F5 → /git diff puis /git (commits affichés)
❯ /git push
   → branche mission/… poussée vers origin (si remote configuré)
Ctrl+Q → arrêt propre / sortie
```

Mode amiral :

```text
❯ /mode amiral
❯ Corriger le bug de pagination et ajouter un test de non-régression
   … une tâche passe en « review · tests OK » avec ⏳ validation humaine
❯ /approve T-0004 tests et diff relus, OK
   → au cycle suivant : tâche done + commit auto ; l'agent continue
```

---

## 8. Architecture et données

```
LunaTUI (Textual, processus principal)
  ├─ compose : en-tête, onglets (Flux/Journal/Chat/Fichiers/Git), saisie, footer
  ├─ set_interval(0.6 s) → lit .equipe/ (ETAT, JOURNAL, CHAT, taches, RUN_STATE, git, fichiers)
  ├─ saisie → /commande  ou  mission/chat (selon worker vivant ou non)
  ├─ /run, /continue → subprocess.Popen(main.py run --project … [--mission …] [--fresh] [--demo])
  │      env TEAM_MODE=<mode> ; stdout/stderr dans un log temporaire /tmp/luna-tui-<slug>-<pid>.log
  ├─ Ctrl+P / pause → écrit/supprime .equipe/PAUSE (le runner s'arrête au point sûr et attend)
  ├─ /stop, Ctrl+Q → .equipe/STOP + SIGINT au processus géré
  ├─ nano / shell → Textual suspend() → sous-processus interactif → reprise
  └─ Git → git_tools (commandes git sans shell, timeout, pas de reset --hard ni force push)
```

- **Fichiers lus/écrits dans `.equipe/`** : `ETAT.md`, `JOURNAL.md`, `CHAT.jsonl`, `MODE`, `PAUSE`, `STOP`, `taches/T-XXXX.md`, `recu/`, `RUN_STATE.json`, `.runtime/T-XXXX.json`.
- **Aucun serveur, aucun port, aucune authentification** : tout est local au terminal.
- Le runner tourne en **sous-processus** : le TUI reste réactif même pendant un appel LLM ; si tu fermes brutalement le terminal (`kill -9`), le runner continue et peut être repris via `/continue` ou surveillé depuis le dashboard.
- **Un seul orchestrateur à la fois** sur un même projet : ne lance pas TUI + dashboard + `main.py run` simultanément sur le même `.equipe/`.

---

## 9. Limites connues

- **Pas d'édition de fichiers intégrée** : `nano` est en lecture seule ; l'écriture est faite par les agents (ou toi via le shell).
- **Pas de rendu Markdown riche** : le chat et le journal sont du texte coloré.
- **Pas d'historique de saisie persistant** (flèches = historique du champ Textual seulement).
- `/chat` ou un message déposé **au repos** avant un `/run` (fresh) sont archivés avec l'ancien `.equipe/` ; utilise-les pendant une mission, en pause, ou avec `/continue`.
- **Validation amiral** : uniquement via `/approve` / `/reject` (ou le dashboard) ; pas de bouton cliquable dans le TUI.
- **Messages du coordinateur** : lus au prochain cycle ; en pause, ils attendent la reprise.
- **Shell** : non filtré par les garde-fous de commandes du runner (c'est ton shell dans le projet) ; les commandes Git manuelles sont bloquées pendant une mission.
- **Log du runner TUI** : fichier temporaire `/tmp/luna-tui-<slug>-<pid>.log` (affiché en cas de code de sortie non nul), non archivé dans le projet.
- Le **MOTD** de la mémoire partagée (si activée) s'affiche dans les prompts des agents, pas dans l'interface.

- **Pas de `git push` automatique** : la création GitHub pousse seulement le commit initial ; les commits de tranches restent locaux jusqu'à `/git push`.
- **MCP** : gestion limitée au fichier `opencode.json` du projet (local `command` / remote `url`, sans en-têtes ni variables d'environnement) ; la TUI et le runner CrewAI n'appellent pas ces serveurs MCP (seule la mémoire partagée intégrée est utilisée par le runner).
- **GitHub** : nécessite un jeton (`GITHUB_TOKEN`/`GH_TOKEN`) ou `gh` authentifié ; échec ⇒ projet local conservé ; dépôt public uniquement via dashboard/API (`github_private: false`).

---

## 10. Dépannage

| Symptôme | Piste |
| --- | --- |
| `ModuleNotFoundError: textual` | `.venv/bin/python -m pip install -r requirements.txt` (ou `bash install.sh`). |
| Le TUI s'affiche mal / caractères cassés | Terminal ≥ 100×30 recommandé, police monospace, `TERM=xterm-256color`. |
| Mission au repos ne démarre pas | Vérifier le projet actif (`/status` ou `/project <chemin>`), le log temporaire indiqué, et `python main.py check-llm` pour la config LLM ; en attendant : `--demo`. |
| `Mission déjà TERMINEE` | Utiliser `/run <nouvelle mission>` (archive `.equipe`) et non `/continue`. |
| Pause demandée sans effet immédiat | Le runner s'arrête au prochain point sûr (fin de cycle / avant codeurs) ; l'en-tête passe `EN PAUSE` quand c'est effectif. |
| Shell/nano ne revient pas | Tape `exit` (shell) ou `Ctrl+X` (nano) ; le TUI reprend automatiquement. |
| Git refusé | Une mission tourne : `/stop` ou attends la fin ; `/git` seul reste disponible. |
| Processus TUI bloqué/tué | Le runner continue en arrière-plan ; relance le TUI sur le même projet ou utilise `/continue`. |

---

## 11. Tests

```bash
cd /home/datatwix/devellopement/promptmanager/crewai_equipe
.venv/bin/python -m unittest tests.test_tui -v
.venv/bin/python -m unittest discover -s tests      # suite complète : 32 tests
```

`tests/test_tui.py` vérifie sans terminal réel (Textual `run_test`) : composition des onglets/en-tête, `/mode`, `/help`, `/chat`, `/project` (création du répertoire + `.equipe`), lancement d'une mission démo par simple saisie jusqu'à `TERMINEE`, `/git init` + `/git commit` + `/git diff`, `/approve` et `/reject`, bouton GitHub + création de projet (mock), commandes `/mcp` (ajout/retrait/modèle).
La suite complète (`discover -s tests`) compte **54 tests** (dont `test_github_tools.py`, `test_mcp_tools.py`, `test_launcher.py` pour la commande `crewai`).

---

## 12. Voir aussi

- `README.md` — vue d'ensemble du projet, dashboard web, modes, mémoire partagée, tests.
- `../memoire_mcp/README.md` — mémoire long terme partagée (MCP).
- `.equipe/_modeles/` — formats de tâches/rapports/messages.
