"""Cerveau de démonstration déterministe (--demo) : ne nécessite ni réseau ni LLM.

Il permet de voir le dashboard et le protocole `.equipe/` vivre de bout en bout.
"""
from __future__ import annotations

from .schemas import (
    CoderResult,
    CoordinatorDecision,
    FileChange,
    NewTaskSpec,
    OutMessage,
    ReviewDecision,
)
from .store import EquipeStore, TaskSheet


def demo_coordinator(store: EquipeStore) -> CoordinatorDecision:
    tasks = store.list_tasks()
    by_id = {t.id: t for t in tasks}
    reviews: list[ReviewDecision] = []
    for t in tasks:
        if t.statut == "review":
            rt = store.read_runtime(t.id)
            test = rt.get("test") or {}
            ok = bool(test.get("ok")) and (store.recu_dir / f"{t.id}.{t.assigne_a}.md").exists()
            reviews.append(ReviewDecision(
                task_id=t.id, decision="acceptee" if ok else "refusee",
                commentaire="Tests et rapport conformes." if ok else "Le test ou le rapport manque ; corriger la tâche.",
            ))

    # Après application des revues par le runner, l'état réel sera relu au prochain cycle.
    pending_review = any(t.statut == "review" for t in tasks)
    has_todo = any(t.statut == "todo" for t in tasks)
    has_active = any(t.statut in ("todo", "doing", "review") for t in tasks)

    creations: list[NewTaskSpec] = []
    messages: list[OutMessage] = []
    termine = False
    note = ""
    active_ids = [t.id for t in tasks if t.statut not in ("done", "cancelled")]

    if not tasks:
        creations = [
            NewTaskSpec(
                id=store.next_task_id(), titre="Créer le module hello et sa vérification",
                assigne_a="agentCodage1", priorite="P0", fichiers_autorises=["src/__init__.py", "src/hello.py"],
                test_commande="python3 -c \"from src.hello import hello; assert hello('Luna') == 'Hello, Luna!'\"",
                objectif="Créer une fonction hello(name='world') qui salue correctement.",
                contexte="Projet vierge. Créer le paquet src et le module hello.py avec une fonction hello(name: str = 'world') -> str renvoyant 'Hello, <name>!'.",
                etapes=["Écrire src/hello.py", "Rendre src/__init__.py vide/simple"],
                livrable="src/hello.py et src/__init__.py",
                criteres=["hello('Luna') renvoie 'Hello, Luna!'"],
            ),
            NewTaskSpec(
                id=f"T-{int(store.next_task_id()[2:]) + 1:04d}", titre="Créer le module luna et sa vérification",
                assigne_a="agentCodage2", priorite="P0", fichiers_autorises=["src/luna.py"],
                test_commande="python3 -c \"from src.luna import MODELE; assert MODELE == 'gpt-6-luna'\"",
                objectif="Créer src/luna.py exposant la constante MODELE = 'gpt-6-luna'.",
                contexte="Projet vierge. Créer uniquement src/luna.py (le paquet src est créé par la tâche parallèle hello).",
                etapes=["Écrire src/luna.py avec MODELE et une chaîne de description"],
                livrable="src/luna.py",
                criteres=["MODELE == 'gpt-6-luna'"],
            ),
        ]
    elif not pending_review and not has_active and tasks and all(t.statut in ("done", "cancelled") for t in tasks):
        if len(tasks) == 2 and not any("intégration" in t.titre.lower() for t in tasks):
            n = int(store.next_task_id()[2:])
            creations = [NewTaskSpec(
                id=f"T-{n:04d}", titre="Écrire le test d'intégration hello + luna",
                assigne_a="agentCodage2", priorite="P1", depend_de=[t.id for t in tasks if t.statut == "done"][:2],
                fichiers_autorises=["tests/test_integration.py"],
                test_commande="python3 -m unittest discover -s tests -v",
                objectif="Ajouter un test unittest d'intégration vérifiant hello() et MODELE.",
                contexte="Les modules src/hello.py et src/luna.py existent. Créer tests/test_integration.py (bibliothèque standard unittest) avec deux tests.",
                etapes=["Écrire tests/test_integration.py"],
                livrable="tests/test_integration.py",
                criteres=["Le test unittest passe pour hello() et MODELE"],
            )]
            messages.append(OutMessage(destinataire="agentCodage2", type="information", task_id=f"T-{n:04d}", corps="Nouvelle tranche d'intégration assignée."))
        else:
            termine = True
            note = "Toutes les tranches de démonstration sont terminées et vérifiées."
    elif not pending_review and not has_todo and not any(t.statut == "doing" for t in tasks) and any(t.statut == "blocked" for t in tasks):
        note = "Des tâches sont bloquées : le coordinateur de démonstration ne sait pas les débloquer."
    elif pending_review:
        note = "Revue des tâches terminées en attente."
    else:
        note = "Les codeurs travaillent ; rien de nouveau à créer ce cycle."

    return CoordinatorDecision(phase="EXECUTION", objectif_court="Démo Luna : construire deux modules et leur test d'intégration",
                               taches_a_creer=creations, revues=reviews, messages=messages,
                               terminer_mission=termine, note=note)


_HELLO_PY = '''"""Module de démonstration hello."""


def hello(name: str = "world") -> str:
    """Retourne une salutation."""
    return f"Hello, {name}!"
'''

_LUNA_PY = '''"""Module de démonstration luna."""

MODELE = "gpt-6-luna"
DESCRIPTION = "Petit module de démonstration pour l'équipe CrewAI."
'''

_TEST_INTEGRATION = '''import unittest

from src.hello import hello
from src.luna import MODELE


class IntegrationTest(unittest.TestCase):
    def test_hello(self):
        self.assertEqual(hello("Luna"), "Hello, Luna!")

    def test_luna(self):
        self.assertEqual(MODELE, "gpt-6-luna")


if __name__ == "__main__":
    unittest.main()
'''


def demo_coder(store: EquipeStore, task: TaskSheet, agent: str) -> CoderResult:
    title = (task.titre + " " + task.objectif).lower()
    files: list[FileChange] = []
    if "intégration" in title or "integration" in title:
        files = [FileChange(chemin="tests/test_integration.py", contenu=_TEST_INTEGRATION)]
    elif "hello" in title:
        files = [FileChange(chemin="src/__init__.py", contenu='"""Paquet de démonstration."""\n'),
                 FileChange(chemin="src/hello.py", contenu=_HELLO_PY)]
    elif "luna" in title:
        files = [FileChange(chemin="src/luna.py", contenu=_LUNA_PY)]
    else:
        return CoderResult(task_id=task.id, statut="bloque", resume="Tâche inconnue du cerveau de démonstration.",
                           blocage="Aucune recette de démonstration pour cette tâche.")
    return CoderResult(
        task_id=task.id, statut="termine", resume=f"Tranche {task.id} réalisée par {agent} (mode démo).",
        fichiers=files, commandes=[], criteres=list(task.criteres),
        limites="Sortie produite par le cerveau de démonstration (--demo), sans LLM.",
    )
