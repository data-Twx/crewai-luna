"""Prompts français pour les agents CrewAI (coordinateur et codeurs)."""
from __future__ import annotations

import json

from .settings import Settings
from .store import AGENTS, EquipeStore, TaskSheet

COORDINATOR_SCHEMA = {
    "phase": "INIT|EXECUTION|INTEGRATION",
    "objectif_court": "résumé en une ligne de l'objectif courant",
    "taches_a_creer": [
        {
            "id": "T-0001 (prochain identifiant libre ; sinon laisser vide)",
            "titre": "Titre court et impératif",
            "assigne_a": "agentCodage1 | agentCodage2",
            "priorite": "P0 | P1 | P2",
            "depend_de": ["T-0000"],
            "serialize_avec": [],
            "fichiers_autorises": ["chemin/ou/glob"],
            "test_commande": "commande exécutable depuis la racine du projet",
            "objectif": "une phrase, résultat observable",
            "contexte": "tout ce qu'il faut savoir, sans chercher partout",
            "etapes": ["étape 1", "étape 2"],
            "livrable": "fichiers/fonctionnalités attendus",
            "criteres": ["critère vérifiable 1", "critère vérifiable 2"],
        }
    ],
    "revues": [{"task_id": "T-XXXX", "decision": "acceptee | refusee", "commentaire": "raison courte"}],
    "messages": [{"destinataire": "agentCodage1 | agentCodage2", "type": "information", "task_id": "T-XXXX", "corps": "message court"}],
    "taches_a_annuler": ["T-XXXX"],
    "reassignations": [{"task_id": "T-XXXX", "assigne_a": "agentCodage1 | agentCodage2"}],
    "memoires": [{"content": "fait durable concis (décision, convention, contrat, piège, recette de test)", "summary": "résumé court", "tags": ["tag1", "tag2"], "kind": "decision|convention|interface|test|piege|note", "importance": 3, "scope": "project|global"}],
    "reponse_humain": "réponse courte à apporter dans le chat humain (vide si aucun message humain)",
    "terminer_mission": False,
    "note": "note interne facultative",
}

CODER_SCHEMA = {
    "task_id": "T-XXXX",
    "statut": "termine | bloque",
    "resume": "résumé de ce qui a été fait",
    "fichiers": [{"chemin": "chemin/relatif/depuis/racine", "contenu": "contenu COMPLET du fichier"}],
    "commandes": ["commande facultative à exécuter depuis la racine"],
    "criteres": ["critère d'acceptation satisfait (reprendre les critères de la fiche)"],
    "limites": "limites/risques/suites éventuelles",
    "blocage": "à remplir si statut=bloque",
}


def _tools_block(settings: Settings) -> str:
    tools = dict(getattr(settings, "tools", {}) or {})
    if not tools:
        return "(aucun outil déclaré dans .env — utilise les commandes standard : python3, bash, git, grep, test)"
    return "\n".join(f"- {name} : {path}" for name, path in sorted(tools.items()))


def _truncate(text: str, limit: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[:limit] + "\n…[tronqué]"


def coordinator_description(store: EquipeStore, settings: Settings, cycle: int, memoire: str = "",
                            consignes_humaines: str = "") -> str:
    etat = store.read_etat()
    mission = _truncate(store.read_mission_text(), 3500)
    tasks = store.list_tasks()
    tree = store.project_tree(max_entries=60)
    task_blocks: list[str] = []
    for t in tasks:
        rt = store.read_runtime(t.id)
        test = rt.get("test") or {}
        report = store.read_report(t.id, t.assigne_a)
        block = [
            f"### {t.id} — {t.titre}",
            f"- statut: {t.statut} ; assigne_a: {t.assigne_a} ; priorite: {t.priorite}",
            f"- depend_de: {t.depend_de} ; serialize_avec: {t.serialize_avec}",
            f"- fichiers_autorises: {t.fichiers_autorises}",
            f"- test_commande: {t.test_commande or '(vide)'}",
            f"- objectif: {_truncate(t.objectif or t.titre, 400)}",
        ]
        if t.retour_revue:
            block.append(f"- retour_revue: {_truncate(t.retour_revue, 500)}")
        if t.statut in ("review", "done", "blocked") and rt:
            block.append(
                f"- derniere_verification: code={test.get('code', '?')} ok={test.get('ok', False)} "
                f"sortie={_truncate(str(test.get('sortie', '')), 700)}"
            )
            if rt.get("tentatives"):
                block.append(f"- tentatives: {rt.get('tentatives')}")
        if report:
            block.append(f"- rapport (extrait):\n{_truncate(report, 1200)}")
        task_blocks.append("\n".join(block))

    messages = store.process_inbox("coordinateur")
    msg_text = "\n".join(f"- {m.get('de')} → {m.get('type')} [{m.get('tache')}] : {_truncate(m.get('corps',''), 400)}" for m in messages) or "(aucun nouveau message)"
    journal = store.read_journal(limit=18)
    journal_text = "\n".join(f"- {j['ts']} {j['agent']} {j['event']} : {_truncate(j['detail'], 220)}" for j in journal) or "(vide)"

    return f"""TU ES LE COORDINATEUR D'UNE ÉQUIPE DE TROIS AGENTS (toi + deux agents de codage : agentCodage1 et agentCodage2).
Tu ne codes JAMAIS. Tu découpes, assignes, relis et valides. Réponds UNIQUEMENT par un objet JSON valide conforme au schéma demandé, sans texte avant/après et sans balises Markdown.

## MISSION
{mission}

## MÉMOIRE PARTAGÉE (faits persistants d'autres sessions — indicatifs, à vérifier dans les fichiers)
{memoire or "(aucune mémoire pertinente pour cette mission)"}

## ÉTAT ACTUEL (cycle {cycle}, max {settings.max_cycles})
- mission: {etat.get('mission', '?')} ; phase: {etat.get('phase', '?')}
- tâches: {etat.get('taches', '?')}
- agents: agentCodage1={etat.get('agentCodage1', '?')} ; agentCodage2={etat.get('agentCodage2', '?')}

## OUTILS DISPONIBLES (interpréteurs / compilateurs — chemins réels à utiliser dans test_commande)
{_tools_block(settings)}

## ARBORESCENCE DU PROJET (aperçu, hors .equipe)
{chr(10).join(tree) if tree else '(projet vide)'}

## TÂCHES EXISTANTES
{chr(10).join(task_blocks) if task_blocks else '(aucune tâche pour le moment)'}

## NOUVEAUX MESSAGES REÇUS DES CODEURS
{msg_text}

## CONSIGNES HUMAINES PRIORITAIRES (à appliquer impérativement ; réponds-y brièvement dans `reponse_humain`)
{consignes_humaines or "(aucune consigne humaine en attente)"}

## DERNIERS ÉVÉNEMENTS
{journal_text}

## RÈGLES DE DÉCISION (impératives)
1. **Revues** : pour chaque tâche au statut `review`, décide `acceptee` ou `refusee`. Tu DOIS refuser si `derniere_verification.ok` est faux, si elle est absente, ou si le rapport manque. Si tu acceptes, la tâche passe à `done` (le moteur le fera). Pour un refus, donne un `commentaire` actionnable (le codeur reverra la fiche avec ce retour). Ne crée pas de tâche de correction pour une tâche refusée : renvoie la même tâche au codeur.
2. **Tranches légères** : chaque nouvelle tâche = 1 seul objectif, ≤ 5 fichiers, ≤ 30 min, 1 commande de test concrète (`test_commande`), fichiers autorisés précis. Les critères d'acceptation sont booléens et vérifiables. Un test qui ne peut pas échouer n'est pas un test.
3. **Pas de chevauchement** : deux tâches qui peuvent être exécutées en même temps ne doivent pas pouvoir modifier les mêmes fichiers (utilise `depend_de` ou `serialize_avec` sinon).
4. **Flux continu** : si du travail reste et qu'un codeur n'a ni tâche `doing` ni tâche `todo` prête, crée-lui une tranche prête. Garde au plus 2 tâches `todo` par codeur. Utilise les identifiants libres à partir de {store.next_task_id()}. Ne recrée jamais une tâche existante.
5. **Spécialisation libre** : répartis les tranches entre agentCodage1 et agentCodage2 selon la charge et les dépendances (pas de domaine figé).
6. **Blocages / annulations / réassignations** : si une tâche `blocked` a un message de blocage, soit tu crées une tâche de déblocage, soit tu l'annules (`taches_a_annuler`) si elle n'est plus utile. Tu peux réassigner une tâche `todo` ou `blocked` via `reassignations` : une tâche `blocked` listée dans `reassignations` est **automatiquement débloquée et remise en `todo`** (même si tu répètes le même agent), avec la raison du blocage dans son retour de revue. Si le blocage venait d'une information inaccessible ou d'une commande de test invalide et que le problème est corrigé, remets-la en file par ce moyen au lieu de la recréer.
7. **Fin** : mets `terminer_mission: true` UNIQUEMENT si TOUTES les tâches sont `done` ou `cancelled`, qu'aucune tâche `todo`/`doing`/`review`/`blocked` n'existe, qu'au moins une tâche a été réalisée, et que les critères de la mission sont raisonnablement satisfaits.
8. **Projet vide** : crée d'abord 2 tranches S indépendantes et utiles (une par codeur si possible) pour amorcer le socle et les tests, sans attendre tout le plan détaillé.
9. **Sécurité** : aucune donnée réelle, aucun secret, aucune commande destructive ; ne demande jamais de clé API.
9 bis. **Environnement d'exécution** : la commande `python` n'est pas garantie (souvent absente) ; écris les commandes de test avec `python3` (disponible). Vérifie que `test_commande` est exécutable avec les outils réellement présents (`python3`, `bash`, `node`, `git`, `grep`, `test`…). Un fichier de référence (ex. `consigne.md`) est lisible par les codeurs en lecture seule : cite-le dans `contexte` sans le recopier intégralement.
10. Si aucun travail n'est nécessaire et que la mission n'est pas finie, explique-le dans `note` sans créer de tâche inutile.
11. **Mémoire durable** : dans `memoires` (0 à 3 entrées par cycle, concises, JAMAIS de secret), enregistre uniquement les faits réutilisables par de futures sessions : décisions d'architecture, conventions, contrats/interfaces, pièges rencontrés, recettes de test fiables. N'y mets pas l'avancement des tâches ni des logs (cela reste dans `.equipe/`). Si une mémoire existante est obsolète, enregistre la correction et précise dans `note` qu'il faut l'oublier.
12. **Consignes humaines** : si des consignes humaines sont présentes ci-dessus, applique-les en priorité (nouvelle tâche, révision, annulation, changement de méthode) et mets une réponse courte dans `reponse_humain` (1–3 phrases). Sans consigne humaine, laisse `reponse_humain` vide.

## FORMAT DE SORTIE (JSON strict, mêmes clés)
{json.dumps(COORDINATOR_SCHEMA, ensure_ascii=False, indent=2)}

Rappels : `taches_a_creer`, `revues`, `messages`, `taches_a_annuler`, `reassignations`, `memoires` sont TOUJOURS des listes (éventuellement vides). `terminer_mission` est un booléen. Réponds maintenant par ton unique objet JSON."""


def coordinator_expected_output() -> str:
    return "Un objet JSON strict conforme au schéma CoordinatorDecision (aucun texte hors JSON)."


def coder_description(store: EquipeStore, settings: Settings, task: TaskSheet, agent: str,
                      attempt: int = 0, feedback: str = "", memoire: str = "") -> str:
    existing = store.allowed_existing_contents(task.fichiers_autorises)
    tree = store.project_tree(max_entries=80)
    mission = _truncate(store.read_mission_text(), 1800)
    hint_text = " ".join([mission, task.objectif, task.contexte, task.livrable, " ".join(task.etapes or []),
                          " ".join(task.criteres or [])])
    references = store.reference_contents(task.fichiers_autorises, hint_text=hint_text)
    criteres = "\n".join(f"- {c}" for c in (task.criteres or [])) or "- (aucun critère explicite)"
    etapes = "\n".join(f"{i + 1}. {e}" for i, e in enumerate(task.etapes or [])) or "1. (à toi de structurer)"
    feedback_block = ""
    if feedback:
        feedback_block = (
            "\n## TENTATIVE PRÉCÉDENTE / ERREUR À CORRIGER\n"
            + _truncate(feedback, 3500)
            + "\nCorrige les problèmes ci-dessus et renvoie le JSON complet.\n"
        )
    return f"""TU ES `{agent}`, AGENT DE CODAGE DE L'ÉQUIPE. Tu dois réaliser UNE SEULE TRANCHE légère (≤ 30 min, ≤ 5 fichiers) : `{task.id}` — {task.titre}.
Tu ne parles pas au coordinateur dans le texte : tu renvoies UNIQUEMENT un objet JSON valide conforme au schéma demandé, sans texte avant/après et sans balises Markdown.
Le moteur (hors de toi) écrira les fichiers que tu fournis, puis exécutera tes `commandes` et la commande de test de la fiche.

## MISSION (extrait)
{mission}

## MÉMOIRE PARTAGÉE (extraits persistants — indicatifs, à vérifier dans les fichiers)
{_truncate(memoire, 1400) if memoire else "(aucune mémoire pertinente)"}

## TA TÂCHE `{task.id}`
- titre: {task.titre}
- priorité: {task.priorite}
- tentative: {attempt + 1}
- objectif: {task.objectif or task.titre}
- fichiers AUTORISÉS (tu ne peux écrire QUE là, rien d'autre) : {task.fichiers_autorises}
- commande de test obligatoire (exécutée par le moteur après tes écritures) : {task.test_commande or '(aucune — signale-le dans limites)'}

### Contexte et références
{task.contexte or '(aucun)'}

### Étapes suggérées
{etapes}

### Livrable
{task.livrable or '(voir objectif)'}

### Critères d'acceptation
{criteres}

### Retour de revue éventuel
{task.retour_revue or '(aucun)'}

## OUTILS DISPONIBLES (interpréteurs / compilateurs — chemins réels)
{_tools_block(settings)}

## ARBORESCENCE ACTUELLE DU PROJET (hors .equipe)
{chr(10).join(tree) if tree else '(projet vide)'}

## CONTENU ACTUEL DES FICHIERS AUTORISÉS
{existing}

## FICHIERS DE RÉFÉRENCE EN LECTURE SEULE (hors périmètre d'écriture — ne les modifie jamais)
{references or '(aucun fichier de référence supplémentaire)'}
{feedback_block}
## RÈGLES IMPÉRATIVES
1. Réalise la tâche de façon complète et minimale. N'améliore rien hors objectif.
2. Tu ne peux écrire que dans `fichiers_autorises`. Tout autre chemin sera rejeté. Les chemins sont relatifs à la racine du projet, sans `..`, sans `.equipe/`.
3. Pour chaque fichier à créer ou modifier, fournis son **contenu complet** dans `fichiers` (`{{"chemin": "...", "contenu": "..."}}`). Le moteur remplace le fichier par ce contenu. Fournis un contenu de qualité, prêt pour la production, sans placer de secret ni de donnée réelle.
4. N'utilise que des dépendances déjà prévues par le projet ou la bibliothèque standard ; n'installe rien sans nécessité absolue (et jamais via sudo). Tu peux lister quelques `commandes` courtes (ex. compilation, formateur) ; la commande de test de la fiche sera exécutée en plus. Pour Python, utilise `python3` (`python` n'est pas garanti dans l'environnement).
5. Si la tâche est impossible (information manquante, conflit, outil absent), mets `statut: "bloque"` et explique dans `blocage` ; tu peux quand même fournir ce qui est certain. Avant de bloquer pour « information inaccessible », vérifie les FICHIERS DE RÉFÉRENCE ci-dessus : ils sont fournis en lecture seule.
6. `criteres` doit reprendre les critères de la fiche et indiquer ceux que tu penses satisfaits. `limites` décrit les limites, risques ou suites utiles.
7. Respecte le style et les conventions existantes du projet. Ne supprime pas de travail existant. Aucune commande destructive.
8. Si un test échoue dans le retour de tentative précédente, corrige la cause réelle et renvoie tous les fichiers nécessaires (pas seulement un extrait).

## FORMAT DE SORTIE (JSON strict, mêmes clés)
{json.dumps(CODER_SCHEMA, ensure_ascii=False, indent=2)}

Réponds maintenant par ton unique objet JSON pour la tâche `{task.id}`."""


def coder_expected_output() -> str:
    return "Un objet JSON strict conforme au schéma CoderResult (aucun texte hors JSON)."
