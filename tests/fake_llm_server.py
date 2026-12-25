"""Faux serveur LLM compatible OpenAI pour tester CrewAI sans réseau ni clé.

Répond de manière déterministe aux prompts du coordinateur et des codeurs.
"""
from __future__ import annotations

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer


def _task_blocks(text: str):
    blocks = []
    for m in re.finditer(r"### (T-\d{4}) — ([^\n]+)\n(.*?)(?=\n### |\n## |\Z)", text, re.S):
        tid, title, body = m.group(1), m.group(2), m.group(3)
        st = re.search(r"- statut: (\w+)", body)
        ag = re.search(r"- assigne_a: (\w+)", body)
        ok = re.search(r"- derniere_verification: .*?ok=(True|False)", body)
        blocks.append({"id": tid, "title": title, "statut": st.group(1) if st else "?",
                       "agent": ag.group(1) if ag else "?", "ok": (ok.group(1) == "True") if ok else False})
    return blocks


class FakeLLMHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except Exception:
            body = {}
        text = "\n".join(str(m.get("content", "")) for m in body.get("messages", []))
        if "test de connexion" in text or "Confirme la connexion" in text:
            content = "OK"
        elif "TU ES LE COORDINATEUR" in text:
            blocks = _task_blocks(text)
            reviews = []
            for b in blocks:
                if b["statut"] == "review":
                    reviews.append({"task_id": b["id"], "decision": "acceptee" if b["ok"] else "refusee",
                                    "commentaire": "tests ok" if b["ok"] else "test en echec"})
            creations = []
            if not blocks:
                creations = [
                    {"id": "T-0001", "titre": "Creer hello.txt", "assigne_a": "agentCodage1", "priorite": "P0",
                     "depend_de": [], "serialize_avec": [], "fichiers_autorises": ["hello.txt"],
                     "test_commande": "python3 -c \"assert open('hello.txt').read().strip() == 'hello luna'\"",
                     "objectif": "Creer hello.txt contenant hello luna", "contexte": "Simple fichier texte.",
                     "etapes": ["Ecrire hello.txt"], "livrable": "hello.txt", "criteres": ["hello.txt contient hello luna"]},
                    {"id": "T-0002", "titre": "Creer luna.txt", "assigne_a": "agentCodage2", "priorite": "P0",
                     "depend_de": [], "serialize_avec": [], "fichiers_autorises": ["luna.txt"],
                     "test_commande": "python3 -c \"assert open('luna.txt').read().strip() == 'gpt-6-luna'\"",
                     "objectif": "Creer luna.txt contenant gpt-6-luna", "contexte": "Simple fichier texte.",
                     "etapes": ["Ecrire luna.txt"], "livrable": "luna.txt", "criteres": ["luna.txt contient gpt-6-luna"]},
                ]
            active = [b for b in blocks if b["statut"] in ("todo", "doing", "blocked")]
            all_review_ok = all(b["ok"] for b in blocks if b["statut"] == "review")
            terminer = (not creations) and bool(blocks) and not active and all(
                b["statut"] in ("done", "review") for b in blocks) and all_review_ok
            content = json.dumps({"phase": "EXECUTION", "objectif_court": "Fake LLM e2e", "taches_a_creer": creations,
                                  "revues": reviews, "messages": [], "taches_a_annuler": [], "reassignations": [],
                                  "terminer_mission": terminer, "note": "fake server"}, ensure_ascii=False)
        elif "AGENT DE CODAGE" in text:
            m = re.search(r"## TA TÂCHE `(T-\d{4})`", text)
            tid = m.group(1) if m else "T-0001"
            allowed = re.search(r"fichiers AUTORISÉS[^:]*:\s*(\[[^\]]*\])", text)
            allowed_txt = allowed.group(1) if allowed else text
            if "luna.txt" in allowed_txt:
                files = [{"chemin": "luna.txt", "contenu": "gpt-6-luna\n"}]
            elif "hello.txt" in allowed_txt:
                files = [{"chemin": "hello.txt", "contenu": "hello luna\n"}]
            else:
                files = []
            content = json.dumps({"task_id": tid, "statut": "termine", "resume": "Fichier ecrit par le faux LLM.",
                                  "fichiers": files, "commandes": [], "criteres": ["ok"], "limites": "", "blocage": ""},
                                 ensure_ascii=False)
        else:
            content = "OK"
        resp = {
            "id": "chatcmpl-fake", "object": "chat.completion", "created": 1735000000,
            "model": body.get("model", "gpt-6-luna"),
            "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
        }
        data = json.dumps(resp).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class FakeLLMServer:
    """Serveur de test exécuté dans un thread, sur un port libre."""

    def __init__(self):
        self.httpd = HTTPServer(("127.0.0.1", 0), FakeLLMHandler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()
        return False
