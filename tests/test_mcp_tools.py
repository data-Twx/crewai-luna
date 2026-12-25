"""Tests de la gestion MCP (opencode.json du projet)."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from equipe import mcp_tools


class McpToolsTests(unittest.TestCase):
    def test_list_add_remove_and_preserve_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(mcp_tools.list_servers(tmp), [])
            res = mcp_tools.add_server(tmp, "demo-remote", "remote", url="http://127.0.0.1:10240/mcp")
            self.assertTrue(res["ok"])
            self.assertFalse(res["replaced"])
            self.assertTrue(res["created_file"])
            cfg = json.loads((Path(tmp) / "opencode.json").read_text(encoding="utf-8"))
            self.assertEqual(cfg["mcp"]["demo-remote"], {"type": "remote", "url": "http://127.0.0.1:10240/mcp", "enabled": True})
            # Ajout local avec commande chaîne (shlex)
            res2 = mcp_tools.add_server(tmp, "local-un", "local", command="/usr/bin/python3 /tmp/serveur.py --db '/tmp/a b.db'")
            self.assertTrue(res2["ok"])
            self.assertEqual(res2["server"]["command"], ["/usr/bin/python3", "/tmp/serveur.py", "--db", "/tmp/a b.db"])
            servers = {s["name"]: s for s in mcp_tools.list_servers(tmp)}
            self.assertEqual(set(servers), {"demo-remote", "local-un"})
            self.assertEqual(servers["local-un"]["type"], "local")
            # Remplacement d'une entrée existante
            res3 = mcp_tools.add_server(tmp, "local-un", "local", command=["/bin/true"], enabled=False)
            self.assertTrue(res3["replaced"])
            s = {x["name"]: x for x in mcp_tools.list_servers(tmp)}["local-un"]
            self.assertEqual(s["command"], ["/bin/true"])
            self.assertFalse(s["enabled"])
            # Préservation des autres clés de opencode.json
            (Path(tmp) / "opencode.json").write_text(json.dumps({
                "$schema": "https://opencode.ai/config.json", "theme": "luna", "model": "x",
                "mcp": {"keep-me": {"type": "local", "command": ["/bin/echo"], "enabled": True}},
            }), encoding="utf-8")
            mcp_tools.add_server(tmp, "ajout", "remote", url="https://exemple.invalid/mcp")
            cfg = json.loads((Path(tmp) / "opencode.json").read_text(encoding="utf-8"))
            self.assertEqual(cfg["theme"], "luna")
            self.assertEqual(cfg["model"], "x")
            self.assertIn("keep-me", cfg["mcp"])
            self.assertIn("ajout", cfg["mcp"])
            # Retrait
            rm = mcp_tools.remove_server(tmp, "ajout")
            self.assertTrue(rm["ok"])
            self.assertNotIn("ajout", [x["name"] for x in mcp_tools.list_servers(tmp)])
            self.assertFalse(mcp_tools.remove_server(tmp, "absent")["ok"])
            self.assertIn("keep-me", [x["name"] for x in mcp_tools.list_servers(tmp)])

    def test_remove_existing(self):
        with tempfile.TemporaryDirectory() as tmp:
            mcp_tools.add_server(tmp, "keep-me", "local", command=["/bin/echo"])
            self.assertTrue(mcp_tools.remove_server(tmp, "keep-me")["ok"])
            self.assertNotIn("keep-me", [x["name"] for x in mcp_tools.list_servers(tmp)])

    def test_validation_errors_and_bad_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            for bad_name in ("", "a b", "../x", "a/b", "-x", "x" * 65):
                with self.assertRaises(ValueError, msg=bad_name):
                    mcp_tools.add_server(tmp, bad_name, "remote", url="http://127.0.0.1:1/mcp")
            with self.assertRaises(ValueError):
                mcp_tools.add_server(tmp, "ok", "inconnu", url="http://x")
            with self.assertRaises(ValueError):
                mcp_tools.add_server(tmp, "ok", "local", command="   ")
            with self.assertRaises(ValueError):
                mcp_tools.add_server(tmp, "ok", "remote", url="ftp://x/y")
            with self.assertRaises(ValueError):
                mcp_tools.add_server(tmp, "ok", "remote", url="http://")
            (Path(tmp) / "opencode.json").write_text("{ pas du json", encoding="utf-8")
            with self.assertRaises(ValueError):
                mcp_tools.list_servers(tmp)
            with self.assertRaises(ValueError):
                mcp_tools.add_server(tmp, "ok", "remote", url="http://127.0.0.1:1/mcp")
            (Path(tmp) / "opencode.json").write_text('{"mcp": "pas un objet"}', encoding="utf-8")
            with self.assertRaises(ValueError):
                mcp_tools.list_servers(tmp)

    def test_defaults_templates(self):
        with tempfile.TemporaryDirectory() as tmp:
            defaults = {d["name"]: d for d in mcp_tools.available_defaults(tmp)}
            self.assertIn("agentswired", defaults)
            self.assertEqual(defaults["agentswired"]["type"], "remote")
            self.assertEqual(defaults["agentswired"]["url"], "http://127.0.0.1:10240/mcp")
            res = mcp_tools.add_default(tmp, "agentswired")
            self.assertTrue(res["ok"])
            self.assertIn("agentswired", [s["name"] for s in mcp_tools.list_servers(tmp)])
            tpl = mcp_tools.default_template(tmp, "memoire-partagee")
            if tpl is not None:
                res2 = mcp_tools.add_default(tmp, "memoire")
                self.assertTrue(res2["ok"])
                s = {x["name"]: x for x in mcp_tools.list_servers(tmp)}["memoire-partagee"]
                self.assertEqual(s["type"], "local")
                self.assertIn("mcp_server.py", " ".join(s["command"]))
            with self.assertRaises(ValueError):
                mcp_tools.add_default(tmp, "inconnu")


if __name__ == "__main__":
    unittest.main()
