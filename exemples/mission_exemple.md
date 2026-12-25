# Mission d'exemple — à passer avec `--mission-file exemples/mission_exemple.md`

Créer une petite application Python de gestion de tâches (CLI) dans le projet cible :

- `tasks.py` : fonctions `add_task(tasks, title)`, `complete_task(tasks, task_id)`, `list_tasks(tasks)` avec des structures simples (listes de dictionnaires).
- `cli.py` : point d'entrée CLI minimal (`add`, `list`, `done`) qui utilise `tasks.py` et persiste dans `tasks.json`.
- `tests/test_tasks.py` : tests unitaires `unittest` couvrant ajout, complétion et listing.
- `README.md` : mode d'emploi court.

Contraintes : bibliothèque standard Python uniquement, pas de réseau, pas de secret, code lisible.
Commande de vérification globale attendue : `python3 -m unittest discover -s tests -v`.
