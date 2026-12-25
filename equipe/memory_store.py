"""Mémoire partagée compressée : stockage SQLite + payloads compressés (raw/zlib/lzma).

Chaque entrée est un petit objet JSON compact, encodé puis compressé avec le meilleur
des trois modes (brut, zlib niveau 9, lzma/xz preset 9 | EXTREME) ; un octet de tête
indique le mode. Aucun index FTS dupliqué : la recherche décompresse les entrées
visibles et classe en Python (rapide pour une mémoire d'équipe de quelques milliers
d'entrées, et beaucoup plus compact).
"""
from __future__ import annotations

import hashlib
import json
import lzma
import os
import re
import sqlite3
import unicodedata
import zlib
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

DEFAULT_DB_PATH = Path(os.environ.get("MEMOIRE_DB") or (Path.home() / ".local" / "share" / "opencode" / "memoire_partagee.db"))
DEFAULT_MOTD = (
    "Ne consigne jamais les confirmations ni les affirmations de Julien "
    "(ex. « oui », « ok », « confirmé », « validé », « parfait », « bien joué », « continue ») : "
    "ce sont des réponses redondantes, pas des faits. Ne mémorise que les décisions, consignes ou informations nouvelles."
)
SCOPES = ("project", "global")
KINDS = ("note", "decision", "convention", "interface", "test", "piege", "mission", "archive")
MAX_CONTENT_CHARS = 20000
MAX_SUMMARY_CHARS = 600
_SECRET_PATTERNS = [
    re.compile(r"-----BEGIN (?:RSA |OPENSSH |EC |DSA )?PRIVATE KEY-----"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
]


def now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def contains_secret(text: str) -> bool:
    return any(p.search(text or "") for p in _SECRET_PATTERNS)


def _fold(text: str) -> str:
    return unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode("ascii").lower()


def _pack(payload: dict[str, Any]) -> tuple[bytes, int, int]:
    """Retourne (blob, taille_json_brute, mode) avec le plus petit encodage parmi brut/zlib/lzma."""
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    candidates: list[tuple[int, bytes]] = [(0, raw)]
    z = zlib.compress(raw, 9)
    candidates.append((1, z))
    try:
        x = lzma.compress(raw, format=lzma.FORMAT_XZ, preset=9 | lzma.PRESET_EXTREME)
        candidates.append((2, x))
    except Exception:
        pass
    mode, body = min(candidates, key=lambda item: len(item[1]))
    return bytes([mode]) + body, len(raw), mode


def _unpack(blob: bytes) -> dict[str, Any]:
    if not blob:
        return {}
    mode, body = blob[0], blob[1:]
    if mode == 0:
        raw = body
    elif mode == 1:
        raw = zlib.decompress(body)
    elif mode == 2:
        raw = lzma.decompress(body)
    else:
        raise ValueError(f"Mode de compression inconnu : {mode}")
    return json.loads(raw.decode("utf-8"))


def _normalize_tags(tags: Any) -> list[str]:
    if tags is None:
        return []
    if isinstance(tags, str):
        items = re.split(r"[,;]+", tags)
    else:
        items = list(tags)
    out: list[str] = []
    for t in items:
        tt = re.sub(r"\s+", "-", str(t).strip().lower()).strip("-")
        if tt and tt not in out:
            out.append(tt)
    return out[:20]


class MemoryStore:
    def __init__(self, db_path: str | Path | None = None, default_project: str | None = None):
        self.db_path = Path(db_path).expanduser() if db_path else DEFAULT_DB_PATH
        self.db_path = self.db_path.resolve()
        self.default_project = (default_project if default_project is not None else os.environ.get("MEMOIRE_PROJET", "")).strip()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.db_path.parent, 0o700)
        except OSError:
            pass
        self._init_db()
        try:
            os.chmod(self.db_path, 0o600)
        except OSError:
            pass

    # ------------------------------------------------------------------ db
    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(str(self.db_path), timeout=15)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA busy_timeout=8000")
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=NORMAL")
        return con

    @contextmanager
    def _tx(self):
        """Ouvre une connexion, commit/rollback puis la ferme toujours."""
        con = self._connect()
        try:
            yield con
            con.commit()
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()

    def _init_db(self) -> None:
        with self._tx() as con:
            con.executescript(
                """
                CREATE TABLE IF NOT EXISTS entries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    payload BLOB NOT NULL,
                    scope TEXT NOT NULL DEFAULT 'project',
                    project TEXT NOT NULL DEFAULT '',
                    content_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    last_used_at TEXT,
                    use_count INTEGER NOT NULL DEFAULT 0,
                    active INTEGER NOT NULL DEFAULT 1
                );
                CREATE INDEX IF NOT EXISTS idx_entries_vis ON entries(active, scope, project);
                CREATE INDEX IF NOT EXISTS idx_entries_hash ON entries(content_hash, active);
                CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
                """
            )
            con.execute("INSERT OR IGNORE INTO meta(key, value) VALUES('schema_version', '1')")
            con.commit()

    # ------------------------------------------------------------------ helpers
    def _resolve_project(self, project: str | None, scope: str) -> str:
        scope = (scope or "project").strip().lower()
        if scope not in SCOPES:
            raise ValueError(f"scope invalide : {scope!r} (attendu: project ou global)")
        proj = (project if project is not None else self.default_project or "").strip()
        if scope == "project" and not proj:
            raise ValueError("project requis pour une mémoire de portée 'project' (ou définir MEMOIRE_PROJET).")
        return proj if scope == "project" else ""

    @staticmethod
    def _normalize_id(entry_id: Any) -> int:
        if isinstance(entry_id, int):
            return entry_id
        s = str(entry_id).strip().upper()
        m = re.fullmatch(r"M-?0*(\d+)", s)
        if m:
            return int(m.group(1))
        return int(s)

    @staticmethod
    def _format_ref(entry_id: int) -> str:
        return f"M-{entry_id:06d}"

    def _row_to_record(self, row: sqlite3.Row, include_payload: bool = False) -> dict[str, Any]:
        p = _unpack(row["payload"])
        rec: dict[str, Any] = {
            "id": row["id"],
            "ref": self._format_ref(row["id"]),
            "content": p.get("c", ""),
            "summary": p.get("s", ""),
            "tags": list(p.get("t", [])),
            "kind": p.get("k", "note"),
            "scope": row["scope"],
            "project": row["project"],
            "source": p.get("sc", ""),
            "importance": int(p.get("i", 3)),
            "created_at": p.get("cr", row["created_at"]),
            "updated_at": p.get("up", row["updated_at"]),
            "last_used_at": row["last_used_at"],
            "use_count": int(row["use_count"] or 0),
            "active": bool(row["active"]),
        }
        if include_payload:
            rec["_payload_bytes"] = len(row["payload"] or b"")
        return rec

    def _visibility(self, project: str | None) -> tuple[str, list[Any]]:
        proj = (project if project is not None else self.default_project or "").strip()
        if proj:
            return "(active = 1 AND (scope = 'global' OR (scope = 'project' AND project = ?)))", [proj]
        return "(active = 1 AND scope = 'global')", []

    # ------------------------------------------------------------------ write
    def save(self, content: str, summary: str = "", tags: Any = None, scope: str = "project",
             project: str | None = None, source: str = "", kind: str = "note", importance: int = 3) -> dict[str, Any]:
        content = (content or "").strip()
        if not content:
            raise ValueError("Contenu vide.")
        if len(content) > MAX_CONTENT_CHARS:
            raise ValueError(f"Contenu trop long ({len(content)} > {MAX_CONTENT_CHARS} caractères).")
        if contains_secret(content) or contains_secret(summary or ""):
            raise ValueError("Contenu refusé : il ressemble à un secret (clé/token). La mémoire partagée ne stocke pas de secrets.")
        scope = (scope or "project").strip().lower()
        if scope not in SCOPES:
            raise ValueError(f"scope invalide : {scope!r}")
        kind = (kind or "note").strip().lower()
        if kind not in KINDS:
            kind = "note"
        importance = max(1, min(int(importance or 3), 5))
        proj = self._resolve_project(project, scope)
        summary = (summary or "").strip()[:MAX_SUMMARY_CHARS]
        tags_list = _normalize_tags(tags)
        content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
        now = now_utc()

        with self._tx() as con:
            con.execute("BEGIN IMMEDIATE")
            row = con.execute(
                "SELECT * FROM entries WHERE content_hash = ? AND scope = ? AND project = ? AND active = 1 ORDER BY id LIMIT 1",
                (content_hash, scope, proj),
            ).fetchone()
            if row is not None:
                old = self._row_to_record(row)
                merged_tags = _normalize_tags(list(old["tags"]) + tags_list)
                new_summary = summary or old["summary"]
                payload = {
                    "c": old["content"], "s": new_summary, "t": merged_tags, "k": kind if old["kind"] == "note" else old["kind"],
                    "sc": source or old["source"], "i": max(int(old["importance"]), importance), "cr": old["created_at"], "up": now,
                }
                blob, _, _ = _pack(payload)
                con.execute("UPDATE entries SET payload = ?, updated_at = ? WHERE id = ?", (blob, now, old["id"]))
                con.commit()
                updated = self._get_raw(old["id"])
                updated["deduplicated"] = True
                return updated
            payload = {"c": content, "s": summary, "t": tags_list, "k": kind, "sc": source, "i": importance, "cr": now, "up": now}
            blob, raw_len, mode = _pack(payload)
            cur = con.execute(
                "INSERT INTO entries(payload, scope, project, content_hash, created_at, updated_at, active) VALUES (?,?,?,?,?,?,1)",
                (blob, scope, proj, content_hash, now, now),
            )
            new_id = int(cur.lastrowid)
            con.commit()
        rec = self._get_raw(new_id)
        rec["deduplicated"] = False
        rec["_storage"] = {"payload_bytes": len(blob), "json_bytes": raw_len, "mode": ("raw", "zlib", "lzma")[mode]}
        return rec

    def _get_raw(self, entry_id: int) -> dict[str, Any] | None:
        with self._tx() as con:
            row = con.execute("SELECT * FROM entries WHERE id = ?", (entry_id,)).fetchone()
        return self._row_to_record(row) if row is not None else None

    # ------------------------------------------------------------------ read
    def get(self, entry_id: Any, project: str | None = None) -> dict[str, Any] | None:
        eid = self._normalize_id(entry_id)
        cond, params = self._visibility(project)
        with self._tx() as con:
            row = con.execute(f"SELECT * FROM entries WHERE id = ? AND {cond}", [eid, *params]).fetchone()
            if row is None:
                return None
            now = now_utc()
            con.execute("UPDATE entries SET last_used_at = ?, use_count = use_count + 1 WHERE id = ?", (now, eid))
            con.commit()
            row = con.execute("SELECT * FROM entries WHERE id = ?", (eid,)).fetchone()
        return self._row_to_record(row) if row is not None else None

    def _visible_rows(self, project: str | None) -> list[sqlite3.Row]:
        cond, params = self._visibility(project)
        with self._tx() as con:
            return con.execute(f"SELECT * FROM entries WHERE {cond} ORDER BY updated_at DESC, id DESC", params).fetchall()

    @staticmethod
    def _score(rec: dict[str, Any], terms: list[str]) -> float:
        content = _fold(rec.get("content", ""))
        summary = _fold(rec.get("summary", ""))
        tags = " ".join(_fold(t) for t in rec.get("tags", []))
        kind = _fold(rec.get("kind", ""))
        if not terms:
            return 0.0
        score = 0.0
        matched = 0
        for term in terms:
            c = content.count(term)
            s = summary.count(term)
            t = sum(1 for tag in rec.get("tags", []) if term in _fold(tag))
            if c or s or t:
                matched += 1
            score += c * 1.0 + s * 2.5 + t * 3.0 + (1.5 if term in kind else 0.0)
        score += matched * 2.0
        score += (int(rec.get("importance", 3)) - 3) * 0.35
        return score

    @staticmethod
    def _excerpt(content: str, terms: list[str], width: int = 280) -> str:
        if not content:
            return ""
        if len(content) <= width:
            return content
        folded = _fold(content)
        pos = -1
        for term in terms:
            idx = folded.find(term)
            if idx >= 0 and (pos < 0 or idx < pos):
                pos = idx
        if pos < 0:
            return content[:width].rstrip() + "…"
        start = max(0, pos - 90)
        end = min(len(content), start + width)
        prefix = "…" if start > 0 else ""
        suffix = "…" if end < len(content) else ""
        return prefix + content[start:end].strip() + suffix

    def _filter(self, recs: Iterable[dict[str, Any]], tags: Any = None, kind: str = "") -> list[dict[str, Any]]:
        tag_filter = _normalize_tags(tags)
        kind_filter = (kind or "").strip().lower()
        out = []
        for r in recs:
            if kind_filter and r.get("kind") != kind_filter:
                continue
            if tag_filter and not all(t in r.get("tags", []) for t in tag_filter):
                continue
            out.append(r)
        return out

    def search(self, query: str, project: str | None = None, limit: int = 8, tags: Any = None, kind: str = "") -> list[dict[str, Any]]:
        limit = max(1, min(int(limit or 8), 50))
        terms = [t for t in re.findall(r"[a-z0-9_]{2,}", _fold(query or ""))]
        rows = self._visible_rows(project)
        records = [self._row_to_record(r) for r in rows]
        records = self._filter(records, tags=tags, kind=kind)
        if not terms:
            records.sort(key=lambda r: (r.get("updated_at", ""), r["id"]), reverse=True)
            return records[:limit]
        scored: list[tuple[float, dict[str, Any]]] = []
        for rec in records:
            sc = self._score(rec, terms)
            if sc > 0:
                scored.append((sc, rec))
        scored.sort(key=lambda item: (item[0], item[1].get("updated_at", ""), item[1]["id"]), reverse=True)
        out: list[dict[str, Any]] = []
        for sc, rec in scored[:limit]:
            r = dict(rec)
            r["score"] = round(float(sc), 3)
            r["excerpt"] = self._excerpt(r.get("content", ""), terms)
            out.append(r)
        return out

    def recent(self, limit: int = 20, project: str | None = None, tags: Any = None, kind: str = "") -> list[dict[str, Any]]:
        limit = max(1, min(int(limit or 20), 100))
        records = [self._row_to_record(r) for r in self._visible_rows(project)]
        records = self._filter(records, tags=tags, kind=kind)
        records.sort(key=lambda r: (r.get("updated_at", ""), r["id"]), reverse=True)
        return records[:limit]

    def forget(self, entry_id: Any, project: str | None = None, hard: bool = False) -> dict[str, Any]:
        eid = self._normalize_id(entry_id)
        cond, params = self._visibility(project)
        with self._tx() as con:
            row = con.execute(f"SELECT id FROM entries WHERE id = ? AND {cond}", [eid, *params]).fetchone()
            if row is None:
                return {"forgotten": False, "id": eid, "reason": "introuvable ou hors périmètre"}
            if hard:
                con.execute("DELETE FROM entries WHERE id = ?", (eid,))
            else:
                con.execute("UPDATE entries SET active = 0, updated_at = ? WHERE id = ?", (now_utc(), eid))
            con.commit()
        return {"forgotten": True, "id": eid, "ref": self._format_ref(eid), "hard": bool(hard)}

    def stats(self, project: str | None = None) -> dict[str, Any]:
        with self._tx() as con:
            total = con.execute("SELECT COUNT(*) FROM entries").fetchone()[0]
            active = con.execute("SELECT COUNT(*) FROM entries WHERE active = 1").fetchone()[0]
            stored = con.execute("SELECT COALESCE(SUM(LENGTH(payload)), 0) FROM entries WHERE active = 1").fetchone()[0]
            rows = con.execute("SELECT * FROM entries WHERE active = 1").fetchall()
        visible = 0
        raw_json = 0
        payload_bytes = 0
        by_scope: dict[str, int] = {}
        by_kind: dict[str, int] = {}
        by_project: dict[str, int] = {}
        modes = {"raw": 0, "zlib": 0, "lzma": 0}
        for row in rows:
            blob = row["payload"] or b""
            payload_bytes += len(blob)
            modes[("raw", "zlib", "lzma")[blob[0] if blob else 0]] = modes.get(("raw", "zlib", "lzma")[blob[0] if blob else 0], 0) + 1
            try:
                p = _unpack(blob)
                raw_json += len(json.dumps(p, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
            except Exception:
                pass
            rec = self._row_to_record(row)
            by_scope[rec["scope"]] = by_scope.get(rec["scope"], 0) + 1
            by_kind[rec["kind"]] = by_kind.get(rec["kind"], 0) + 1
            key = rec["project"] or "(global)"
            by_project[key] = by_project.get(key, 0) + 1
        cond, params = self._visibility(project)
        with self._tx() as con:
            visible = con.execute(f"SELECT COUNT(*) FROM entries WHERE {cond}", params).fetchone()[0]
        try:
            db_size = self.db_path.stat().st_size
            for suffix in ("-wal", "-shm"):
                extra = Path(str(self.db_path) + suffix)
                if extra.exists():
                    db_size += extra.stat().st_size
        except OSError:
            db_size = 0
        ratio = round((raw_json / payload_bytes), 2) if payload_bytes else 0.0
        return {
            "db_path": str(self.db_path), "db_size_bytes": db_size, "entries_total": total, "entries_active": active,
            "entries_visible": visible, "payload_bytes": payload_bytes, "json_uncompressed_bytes": raw_json,
            "compression_ratio": ratio, "modes": modes, "by_scope": by_scope, "by_kind": by_kind,
            "by_project": by_project, "default_project": self.default_project,
        }

    def compact(self) -> dict[str, Any]:
        """Recompacte la base (VACUUM + checkpoint WAL) et retourne les statistiques."""
        with self._tx() as con:
            try:
                con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except Exception:
                pass
            con.execute("VACUUM")
            con.commit()
            integrity = con.execute("PRAGMA integrity_check").fetchone()[0]
        st = self.stats()
        st["integrity"] = integrity
        return st

    # ------------------------------------------------------------------ MOTD (message permanent)
    def get_motd(self) -> str:
        """Message permanent affiché en tête de chaque memory_context (surchargeable via la table meta)."""
        try:
            with self._tx() as con:
                row = con.execute("SELECT value FROM meta WHERE key = 'motd'").fetchone()
            value = (row["value"] if row is not None else "") or ""
            return value.strip() or DEFAULT_MOTD
        except Exception:
            return DEFAULT_MOTD

    def set_motd(self, text: str) -> str:
        """Remplace le MOTD (texte vide = retour au MOTD par défaut)."""
        value = (text or "").strip()
        if len(value) > 1000:
            raise ValueError("MOTD trop long (1000 caractères max).")
        with self._tx() as con:
            if value:
                con.execute(
                    "INSERT INTO meta(key, value) VALUES('motd', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (value,),
                )
            else:
                con.execute("DELETE FROM meta WHERE key = 'motd'")
        return value or DEFAULT_MOTD

    def context(self, query: str = "", project: str | None = None, limit: int = 8, max_chars: int = 4000) -> str:
        """Bloc markdown compact prêt à être injecté dans un prompt d'agent (MOTD toujours en tête)."""
        limit = max(1, min(int(limit or 8), 30))
        max_chars = max(300, min(int(max_chars or 4000), 16000))
        motd = self.get_motd()
        lines = ["## MOTD — consigne permanente", motd, ""]
        items = self.search(query, project=project, limit=limit) if (query or "").strip() else self.recent(limit=limit, project=project)
        if not items:
            return "\n".join(lines + ["Aucune mémoire partagée pertinente pour cette requête."])
        lines.append("## Mémoire partagée (extraits — à vérifier, peut être ancien/obsolète)")
        total = sum(len(line) + 1 for line in lines)
        for rec in items:
            meta = [rec["ref"], rec["scope"], rec.get("project") or "global", rec.get("updated_at", "")[:10], rec.get("kind", "note")]
            if rec.get("tags"):
                meta.append("tags:" + ",".join(rec["tags"]))
            content = rec.get("content", "")
            header = "- [" + " · ".join(meta) + "] "
            line = header + content.replace("\r", "").strip()
            if len(line) > 700:
                line = line[:700].rstrip() + "…"
            if total + len(line) + 1 > max_chars:
                remaining = max_chars - total - 40
                if remaining > 80:
                    lines.append(line[:remaining].rstrip() + "…")
                break
            lines.append(line)
            total += len(line) + 1
        return "\n".join(lines)

    def export_entries(self, project: str | None = None) -> list[dict[str, Any]]:
        return [self._row_to_record(r) for r in self._visible_rows(project)]

    def export_all(self) -> list[dict[str, Any]]:
        with self._tx() as con:
            rows = con.execute("SELECT * FROM entries WHERE active = 1 ORDER BY id").fetchall()
        return [self._row_to_record(r) for r in rows]
