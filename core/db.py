"""SQLite tabanlı bilgi tabanı ve quiz geçmişi."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

import numpy as np

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    source TEXT NOT NULL,
    kind TEXT NOT NULL,
    topic TEXT DEFAULT '',
    added_at REAL NOT NULL,
    char_count INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    idx INTEGER NOT NULL,
    text TEXT NOT NULL,
    location TEXT DEFAULT '',
    embedding BLOB,
    emb_model TEXT,
    used_count INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_chunks_doc ON chunks(doc_id);
CREATE TABLE IF NOT EXISTS questions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at REAL NOT NULL,
    qtype TEXT NOT NULL,
    topic TEXT DEFAULT '',
    difficulty TEXT DEFAULT '',
    payload TEXT NOT NULL,
    chunk_ids TEXT DEFAULT '[]',
    user_answer TEXT,
    score REAL,
    answered_at REAL,
    profile TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS vocab (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    term TEXT NOT NULL,
    meaning TEXT DEFAULT '',
    definition TEXT DEFAULT '',
    example TEXT DEFAULT '',
    pos TEXT DEFAULT '',
    ipa TEXT DEFAULT '',
    source TEXT DEFAULT '',
    profile TEXT DEFAULT '',
    added_at REAL NOT NULL,
    box INTEGER DEFAULT 0,
    due_at REAL NOT NULL,
    reviews INTEGER DEFAULT 0,
    lapses INTEGER DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_vocab_term ON vocab(lower(term), profile);
CREATE TABLE IF NOT EXISTS summaries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at REAL NOT NULL,
    doc_id INTEGER,
    title TEXT NOT NULL,
    scope TEXT DEFAULT '',
    template TEXT DEFAULT '',
    markdown TEXT NOT NULL,
    model TEXT DEFAULT '',
    profile TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS usage (
    day TEXT NOT NULL,
    model TEXT NOT NULL,
    count INTEGER DEFAULT 0,
    PRIMARY KEY (day, model)
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS translations (
    key TEXT PRIMARY KEY,
    text TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS chats (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    profile TEXT DEFAULT '',
    messages TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS cards (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at REAL NOT NULL,
    deck TEXT NOT NULL DEFAULT '',
    front TEXT NOT NULL,
    back TEXT NOT NULL DEFAULT '',
    image TEXT DEFAULT '',
    topic TEXT DEFAULT '',
    source TEXT DEFAULT '',
    profile TEXT DEFAULT '',
    box INTEGER DEFAULT 0,
    due_at REAL NOT NULL,
    reviews INTEGER DEFAULT 0,
    lapses INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at REAL NOT NULL,
    kind TEXT NOT NULL DEFAULT 'istek',
    area TEXT DEFAULT '',
    text TEXT NOT NULL,
    diag TEXT DEFAULT '',
    marker TEXT NOT NULL,
    sent_at REAL,
    issue_no INTEGER,
    state TEXT DEFAULT '',
    reply TEXT DEFAULT '',
    checked_at REAL,
    profile TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS cases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    title TEXT NOT NULL,
    topic TEXT DEFAULT '',
    level TEXT DEFAULT '',
    payload TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT '{}',
    finished INTEGER DEFAULT 0,
    score REAL,
    profile TEXT DEFAULT ''
);
"""


class Database:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.executescript(SCHEMA)
        self._migrate()
        self.conn.commit()

    def _migrate(self) -> None:
        """Eski veritabanlarına yeni sütunları ekler (veri kaybı olmadan)."""
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(questions)").fetchall()}
        if "reviewed_at" not in cols:
            self.conn.execute("ALTER TABLE questions ADD COLUMN reviewed_at REAL")
        self._migrate_sync()

    # Bilgisayarlar arası eşitleme için: her satıra küresel kimlik (uid), değişiklik zamanı (mtime) ve
    # silinenler için iz (tombstone). Tetikleyiciler sayesinde mevcut kodun değişmesi gerekmez.
    SYNC_TABLES = ("documents", "questions", "vocab", "summaries", "chats", "cases", "cards", "feedback")

    def _migrate_sync(self) -> None:
        c = self.conn
        c.execute("CREATE TABLE IF NOT EXISTS tombstones (uid TEXT PRIMARY KEY, tbl TEXT NOT NULL, at REAL NOT NULL)")
        now = "((julianday('now') - 2440587.5) * 86400.0)"
        for t in self.SYNC_TABLES:
            cols = {r[1] for r in c.execute(f"PRAGMA table_info({t})").fetchall()}
            if "uid" not in cols:
                c.execute(f"ALTER TABLE {t} ADD COLUMN uid TEXT")
            if "mtime" not in cols:
                c.execute(f"ALTER TABLE {t} ADD COLUMN mtime REAL")
            c.execute(f"UPDATE {t} SET uid = lower(hex(randomblob(16))) WHERE uid IS NULL")
            c.execute(f"UPDATE {t} SET mtime = {now} WHERE mtime IS NULL")
            c.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS ux_{t}_uid ON {t}(uid)")
            c.executescript(f"""
CREATE TRIGGER IF NOT EXISTS tr_{t}_ins AFTER INSERT ON {t} WHEN NEW.uid IS NULL OR NEW.mtime IS NULL
BEGIN UPDATE {t} SET uid = COALESCE(NEW.uid, lower(hex(randomblob(16)))), mtime = COALESCE(NEW.mtime, {now})
      WHERE id = NEW.id; END;
CREATE TRIGGER IF NOT EXISTS tr_{t}_upd AFTER UPDATE ON {t} WHEN NEW.mtime IS OLD.mtime
BEGIN UPDATE {t} SET mtime = {now} WHERE id = NEW.id; END;
CREATE TRIGGER IF NOT EXISTS tr_{t}_del AFTER DELETE ON {t} WHEN OLD.uid IS NOT NULL
BEGIN INSERT OR REPLACE INTO tombstones(uid, tbl, at) VALUES (OLD.uid, '{t}', {now}); END;
""")

    # ------------------------------------------------------------ documents
    def add_document(self, title: str, source: str, kind: str, chunks: list[dict], topic: str = "") -> int:
        with self._lock:
            cur = self.conn.execute(
                "INSERT INTO documents(title, source, kind, topic, added_at, char_count) VALUES (?,?,?,?,?,?)",
                (title, source, kind, topic, time.time(), sum(len(c["text"]) for c in chunks)),
            )
            doc_id = cur.lastrowid
            self.conn.executemany(
                "INSERT INTO chunks(doc_id, idx, text, location) VALUES (?,?,?,?)",
                [(doc_id, i, c["text"], c.get("location", "")) for i, c in enumerate(chunks)],
            )
            self.conn.commit()
            return doc_id

    def list_documents(self) -> list[dict]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT d.*, (SELECT COUNT(*) FROM chunks c WHERE c.doc_id = d.id) AS n_chunks "
                "FROM documents d ORDER BY d.added_at DESC"
            ).fetchall()
            return [dict(r) for r in rows]

    def get_document(self, doc_id: int) -> dict | None:
        with self._lock:
            r = self.conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
        return dict(r) if r else None

    def doc_chunks(self, doc_id: int) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self.conn.execute(
                "SELECT id, idx, text, location FROM chunks WHERE doc_id = ? ORDER BY idx", (doc_id,)).fetchall()]

    def delete_document(self, doc_id: int) -> None:
        with self._lock:
            self.conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
            self.conn.commit()

    def source_exists(self, source: str) -> bool:
        with self._lock:
            return self.conn.execute("SELECT 1 FROM documents WHERE source = ?", (source,)).fetchone() is not None

    def topics(self) -> list[str]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT DISTINCT topic FROM documents WHERE topic != '' ORDER BY topic"
            ).fetchall()
            return [r[0] for r in rows]

    # --------------------------------------------------------------- chunks
    def all_chunks(self, doc_ids: list[int] | None = None) -> list[dict]:
        with self._lock:
            sql = (
                "SELECT c.id, c.doc_id, c.idx, c.text, c.location, c.used_count, "
                "d.title, d.topic FROM chunks c JOIN documents d ON d.id = c.doc_id"
            )
            params: tuple = ()
            if doc_ids:
                sql += f" WHERE c.doc_id IN ({','.join('?' * len(doc_ids))})"
                params = tuple(doc_ids)
            return [dict(r) for r in self.conn.execute(sql, params).fetchall()]

    def get_chunks(self, ids: list[int]) -> list[dict]:
        if not ids:
            return []
        with self._lock:
            rows = self.conn.execute(
                "SELECT c.id, c.doc_id, c.idx, c.text, c.location, d.title, d.topic "
                f"FROM chunks c JOIN documents d ON d.id = c.doc_id WHERE c.id IN ({','.join('?' * len(ids))})",
                tuple(ids),
            ).fetchall()
            by_id = {r["id"]: dict(r) for r in rows}
            return [by_id[i] for i in ids if i in by_id]

    def neighbors(self, chunk: dict, span: int = 1) -> list[dict]:
        """Aynı belgedeki komşu parçaları getirir (bağlamı genişletmek için)."""
        with self._lock:
            rows = self.conn.execute(
                "SELECT c.id, c.doc_id, c.idx, c.text, c.location, d.title, d.topic FROM chunks c "
                "JOIN documents d ON d.id = c.doc_id WHERE c.doc_id = ? AND c.idx BETWEEN ? AND ? ORDER BY c.idx",
                (chunk["doc_id"], chunk["idx"] - span, chunk["idx"] + span),
            ).fetchall()
            return [dict(r) for r in rows]

    def mark_used(self, ids: list[int]) -> None:
        if not ids:
            return
        with self._lock:
            self.conn.executemany("UPDATE chunks SET used_count = used_count + 1 WHERE id = ?", [(i,) for i in ids])
            self.conn.commit()

    def chunks_missing_embeddings(self, model: str) -> list[tuple[int, str]]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT id, text FROM chunks WHERE embedding IS NULL OR emb_model IS NOT ?", (model,)
            ).fetchall()
            return [(r[0], r[1]) for r in rows]

    def set_embeddings(self, items: list[tuple[int, np.ndarray]], model: str) -> None:
        with self._lock:
            self.conn.executemany(
                "UPDATE chunks SET embedding = ?, emb_model = ? WHERE id = ?",
                [(v.astype(np.float32).tobytes(), model, cid) for cid, v in items],
            )
            self.conn.commit()

    def load_embeddings(self, model: str) -> tuple[list[int], np.ndarray | None]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT id, embedding FROM chunks WHERE embedding IS NOT NULL AND emb_model = ?", (model,)
            ).fetchall()
        if not rows:
            return [], None
        ids = [r[0] for r in rows]
        mat = np.vstack([np.frombuffer(r[1], dtype=np.float32) for r in rows])
        return ids, mat

    # ------------------------------------------------------------ questions
    def save_question(self, qtype: str, topic: str, difficulty: str, payload: dict,
                      chunk_ids: list[int], profile: str = "") -> int:
        with self._lock:
            cur = self.conn.execute(
                "INSERT INTO questions(created_at, qtype, topic, difficulty, payload, chunk_ids, profile) "
                "VALUES (?,?,?,?,?,?,?)",
                (time.time(), qtype, topic, difficulty, json.dumps(payload, ensure_ascii=False),
                 json.dumps(chunk_ids), profile),
            )
            self.conn.commit()
            return cur.lastrowid

    def record_answer(self, qid: int, user_answer: str, score: float) -> None:
        with self._lock:
            self.conn.execute(
                "UPDATE questions SET user_answer = ?, score = ?, answered_at = ? WHERE id = ?",
                (user_answer, score, time.time(), qid),
            )
            self.conn.commit()

    def recent_question_texts(self, limit: int = 40) -> list[str]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT payload FROM questions ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        out = []
        for r in rows:
            try:
                out.append(json.loads(r[0]).get("question", ""))
            except json.JSONDecodeError:
                pass
        return [q for q in out if q]

    def stats(self, profile: str | None = None) -> dict:
        with self._lock:
            where = "WHERE score IS NOT NULL"
            params: tuple = ()
            if profile:
                where += " AND profile = ?"
                params = (profile,)
            total = self.conn.execute(f"SELECT COUNT(*), AVG(score) FROM questions {where}", params).fetchone()
            by_type = self.conn.execute(
                f"SELECT qtype, COUNT(*), AVG(score) FROM questions {where} GROUP BY qtype", params
            ).fetchall()
            by_topic = self.conn.execute(
                f"SELECT COALESCE(NULLIF(topic,''),'(Genel)'), COUNT(*), AVG(score) FROM questions {where} "
                "GROUP BY 1 ORDER BY 3 ASC", params
            ).fetchall()
            recent = self.conn.execute(
                f"SELECT qtype, topic, score, payload, user_answer, answered_at FROM questions {where} "
                "ORDER BY answered_at DESC LIMIT 50", params
            ).fetchall()
        return {
            "total": total[0] or 0,
            "avg": total[1] or 0.0,
            "by_type": [tuple(r) for r in by_type],
            "by_topic": [tuple(r) for r in by_topic],
            "recent": [dict(r) for r in recent],
        }

    def wrong_questions(self, limit: int = 20, profile: str | None = None, ids: list[int] | None = None,
                        topic: str | None = None) -> list[dict]:
        """Yanlış/düşük puanlı, henüz tekrar edilmemiş sorular — tekrar modu için.
        ids: yalnızca bu sorular (ör. az önce bitirilen quiz); topic: yalnızca bu konu."""
        with self._lock:
            sql = ("SELECT id, qtype, topic, difficulty, payload, chunk_ids FROM questions "
                   "WHERE score IS NOT NULL AND score < 0.6 AND reviewed_at IS NULL")
            params: list = []
            if profile:
                sql += " AND profile = ?"
                params.append(profile)
            if ids is not None:
                if not ids:
                    return []
                sql += f" AND id IN ({','.join('?' * len(ids))})"
                params += list(ids)
            if topic:
                sql += " AND topic = ?"
                params.append(topic)
            sql += " ORDER BY answered_at DESC LIMIT ?"
            rows = self.conn.execute(sql, params + [limit]).fetchall()
        return [dict(r) for r in rows]

    def wrong_topics(self, profile: str | None = None) -> list[tuple[str, int]]:
        """Tekrar bekleyen yanlışların konulara göre sayısı (çoktan aza)."""
        with self._lock:
            sql = ("SELECT COALESCE(NULLIF(topic, ''), 'Genel'), COUNT(*) FROM questions "
                   "WHERE score IS NOT NULL AND score < 0.6 AND reviewed_at IS NULL")
            params: tuple = ()
            if profile:
                sql += " AND profile = ?"
                params = (profile,)
            sql += " GROUP BY 1 ORDER BY 2 DESC"
            return [(r[0], r[1]) for r in self.conn.execute(sql, params).fetchall()]

    def mark_reviewed(self, ids: list[int]) -> None:
        if not ids:
            return
        with self._lock:
            self.conn.executemany("UPDATE questions SET reviewed_at = ? WHERE id = ?", [(time.time(), i) for i in ids])
            self.conn.commit()

    def profiles(self) -> list[str]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT DISTINCT profile FROM questions WHERE profile != '' ORDER BY profile"
            ).fetchall()
            return [r[0] for r in rows]

    # ------------------------------------------------------------ summaries
    def save_summary(self, doc_id: int | None, title: str, scope: str, template: str, markdown: str,
                     model: str = "", profile: str = "") -> int:
        with self._lock:
            cur = self.conn.execute(
                "INSERT INTO summaries(created_at, doc_id, title, scope, template, markdown, model, profile) "
                "VALUES (?,?,?,?,?,?,?,?)", (time.time(), doc_id, title, scope, template, markdown, model, profile))
            self.conn.commit()
            return cur.lastrowid

    def list_summaries(self, profile: str | None = None) -> list[dict]:
        sql = "SELECT id, created_at, doc_id, title, scope, template, model FROM summaries"
        params: tuple = ()
        if profile is not None:
            sql += " WHERE profile = ?"
            params = (profile,)
        with self._lock:
            return [dict(r) for r in self.conn.execute(sql + " ORDER BY created_at DESC", params).fetchall()]

    def get_summary(self, sid: int) -> dict | None:
        with self._lock:
            r = self.conn.execute("SELECT * FROM summaries WHERE id = ?", (sid,)).fetchone()
        return dict(r) if r else None

    def delete_summary(self, sid: int) -> None:
        with self._lock:
            self.conn.execute("DELETE FROM summaries WHERE id = ?", (sid,))
            self.conn.commit()

    # ---------------------------------------------------------------- usage
    def inc_usage(self, day: str, model: str) -> None:
        with self._lock:
            self.conn.execute("INSERT INTO usage(day, model, count) VALUES (?,?,1) "
                              "ON CONFLICT(day, model) DO UPDATE SET count = count + 1", (day, model))
            self.conn.commit()

    def get_usage(self, day: str) -> dict[str, int]:
        with self._lock:
            return {r[0]: r[1] for r in self.conn.execute("SELECT model, count FROM usage WHERE day = ?", (day,))}

    def set_meta(self, key: str, value: str) -> None:
        with self._lock:
            self.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?,?)", (key, value))
            self.conn.commit()

    def get_meta(self, key: str, default: str = "") -> str:
        with self._lock:
            r = self.conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return r[0] if r else default

    # --------------------------------------------------------- translations
    def get_translation(self, key: str) -> str | None:
        with self._lock:
            r = self.conn.execute("SELECT text FROM translations WHERE key = ?", (key,)).fetchone()
        return r[0] if r else None

    def put_translation(self, key: str, text: str) -> None:
        with self._lock:
            self.conn.execute("INSERT OR REPLACE INTO translations(key, text, created_at) VALUES (?,?,?)",
                              (key, text, time.time()))
            self.conn.commit()

    # ---------------------------------------------------------------- vocab
    # Leitner kutuları: kutu n'de doğru bilinen kelime INTERVALS[n] gün sonra tekrar sorulur
    VOCAB_INTERVALS = [1, 3, 7, 16, 35, 90]

    # ------------------------------------------------------------ geri bildirim
    def add_feedback(self, kind: str, area: str, text: str, diag: str, marker: str, profile: str = "") -> int:
        with self._lock:
            cur = self.conn.execute("INSERT INTO feedback(created_at, kind, area, text, diag, marker, profile) "
                                    "VALUES (?,?,?,?,?,?,?)", (time.time(), kind, area, text, diag, marker, profile))
            self.conn.commit()
            return cur.lastrowid

    def list_feedback(self) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self.conn.execute("SELECT * FROM feedback ORDER BY created_at DESC").fetchall()]

    def update_feedback(self, fid: int, **fields) -> None:
        ok = {k: v for k, v in fields.items() if k in ("sent_at", "issue_no", "state", "reply", "checked_at", "text")}
        if not ok:
            return
        with self._lock:
            self.conn.execute(f"UPDATE feedback SET {', '.join(k + ' = ?' for k in ok)} WHERE id = ?",
                              list(ok.values()) + [fid])
            self.conn.commit()

    def delete_feedback(self, fid: int) -> None:
        with self._lock:
            self.conn.execute("DELETE FROM feedback WHERE id = ?", (fid,))
            self.conn.commit()

    # ------------------------------------------------------------ bilgi kartları
    CARD_INTERVALS = [1, 3, 7, 16, 35, 90]

    def add_cards(self, cards: list[dict], deck: str, source: str = "", profile: str = "") -> int:
        now = time.time()
        with self._lock:
            import hashlib

            def key(front: str, image: str) -> str:   # resimli kartlarda aynı soru farklı resimle tekrar olabilir
                return front.strip().lower() + ("#" + hashlib.md5(image.encode()).hexdigest() if image else "")
            existing = {key(r[0], r[1] or "") for r in self.conn.execute(
                "SELECT front, image FROM cards WHERE deck = ? AND profile = ?", (deck, profile)).fetchall()}
            rows = []
            for c in cards:
                front = (c.get("front") or "").strip()
                k = key(front, c.get("image") or "")
                if not front or k in existing:
                    continue
                existing.add(k)
                rows.append((now, deck, front, (c.get("back") or "").strip(), c.get("image") or "",
                             c.get("topic") or "", source, profile, now))
            self.conn.executemany("INSERT INTO cards(created_at, deck, front, back, image, topic, source, profile, "
                                  "due_at) VALUES (?,?,?,?,?,?,?,?,?)", rows)
            self.conn.commit()
            return len(rows)

    def card_decks(self, profile: str | None = None) -> list[dict]:
        now = time.time()
        with self._lock:
            sql = ("SELECT deck, COUNT(*) AS total, SUM(CASE WHEN due_at <= ? THEN 1 ELSE 0 END) AS due, "
                   "SUM(CASE WHEN box >= 3 THEN 1 ELSE 0 END) AS learned FROM cards")
            params: list = [now]
            if profile is not None:
                sql += " WHERE profile = ?"
                params.append(profile)
            sql += " GROUP BY deck ORDER BY MAX(created_at) DESC"
            return [dict(r) for r in self.conn.execute(sql, params).fetchall()]

    def list_cards(self, profile: str | None = None, deck: str | None = None, search: str = "",
                   due_only: bool = False, limit: int = 5000) -> list[dict]:
        with self._lock:
            sql, params = "SELECT * FROM cards WHERE 1=1", []
            if profile is not None:
                sql += " AND profile = ?"
                params.append(profile)
            if deck:
                sql += " AND deck = ?"
                params.append(deck)
            if search:
                sql += " AND (front LIKE ? OR back LIKE ?)"
                params += [f"%{search}%", f"%{search}%"]
            if due_only:
                sql += " AND due_at <= ?"
                params.append(time.time())
                sql += " ORDER BY box ASC, due_at ASC"
            else:
                sql += " ORDER BY created_at DESC, id ASC"
            sql += " LIMIT ?"
            params.append(limit)
            return [dict(r) for r in self.conn.execute(sql, params).fetchall()]

    def due_card_count(self, profile: str | None = None) -> int:
        with self._lock:
            sql, params = "SELECT COUNT(*) FROM cards WHERE due_at <= ?", [time.time()]
            if profile is not None:
                sql += " AND profile = ?"
                params.append(profile)
            return self.conn.execute(sql, params).fetchone()[0]

    def review_card(self, cid: int, knew: bool) -> None:
        now = time.time()
        with self._lock:
            r = self.conn.execute("SELECT box FROM cards WHERE id = ?", (cid,)).fetchone()
            if not r:
                return
            if knew:
                box = r[0]
                due = now + self.CARD_INTERVALS[min(box, len(self.CARD_INTERVALS) - 1)] * 86400
                self.conn.execute("UPDATE cards SET box = ?, due_at = ?, reviews = reviews + 1 WHERE id = ?",
                                  (min(box + 1, len(self.CARD_INTERVALS)), due, cid))
            else:
                self.conn.execute("UPDATE cards SET box = 0, due_at = ?, reviews = reviews + 1, lapses = lapses + 1 "
                                  "WHERE id = ?", (now + 10 * 60, cid))
            self.conn.commit()

    def update_card(self, cid: int, **fields) -> None:
        allowed = {k: v for k, v in fields.items() if k in ("front", "back", "deck", "topic", "image")}
        if not allowed:
            return
        with self._lock:
            self.conn.execute(f"UPDATE cards SET {', '.join(k + ' = ?' for k in allowed)} WHERE id = ?",
                              list(allowed.values()) + [cid])
            self.conn.commit()

    def delete_cards(self, ids: list[int]) -> None:
        with self._lock:
            self.conn.executemany("DELETE FROM cards WHERE id = ?", [(i,) for i in ids])
            self.conn.commit()

    def find_vocab(self, term: str, profile: str = "") -> dict | None:
        with self._lock:
            r = self.conn.execute("SELECT * FROM vocab WHERE lower(term) = lower(?) AND profile = ?",
                                  (term.strip(), profile)).fetchone()
        return dict(r) if r else None

    def add_vocab(self, term: str, meaning: str = "", definition: str = "", example: str = "", pos: str = "",
                  ipa: str = "", source: str = "", profile: str = "") -> int | None:
        """Yeni kelime ekler; zaten varsa None döndürür."""
        now = time.time()
        with self._lock:
            try:
                cur = self.conn.execute(
                    "INSERT INTO vocab(term, meaning, definition, example, pos, ipa, source, profile, added_at, due_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (term.strip(), meaning, definition, example, pos, ipa, source, profile, now, now))
            except sqlite3.IntegrityError:
                return None
            self.conn.commit()
            return cur.lastrowid

    def update_vocab(self, vid: int, **fields) -> None:
        allowed = {k: v for k, v in fields.items() if k in ("term", "meaning", "definition", "example", "pos", "ipa")}
        if not allowed:
            return
        with self._lock:
            self.conn.execute(f"UPDATE vocab SET {', '.join(f'{k} = ?' for k in allowed)} WHERE id = ?",
                              (*allowed.values(), vid))
            self.conn.commit()

    def delete_vocab(self, vid: int) -> None:
        with self._lock:
            self.conn.execute("DELETE FROM vocab WHERE id = ?", (vid,))
            self.conn.commit()

    def list_vocab(self, profile: str | None = None, search: str = "") -> list[dict]:
        sql = "SELECT * FROM vocab WHERE 1=1"
        params: list = []
        if profile is not None:
            sql += " AND profile = ?"
            params.append(profile)
        if search.strip():
            sql += " AND (term LIKE ? OR meaning LIKE ?)"
            params += [f"%{search.strip()}%"] * 2
        sql += " ORDER BY added_at DESC"
        with self._lock:
            return [dict(r) for r in self.conn.execute(sql, params).fetchall()]

    def due_vocab(self, profile: str | None = None, limit: int = 50) -> list[dict]:
        sql = "SELECT * FROM vocab WHERE due_at <= ?"
        params: list = [time.time()]
        if profile is not None:
            sql += " AND profile = ?"
            params.append(profile)
        sql += " ORDER BY box ASC, due_at ASC LIMIT ?"
        params.append(limit)
        with self._lock:
            return [dict(r) for r in self.conn.execute(sql, params).fetchall()]

    def review_vocab(self, vid: int, knew: bool) -> dict:
        with self._lock:
            r = self.conn.execute("SELECT box FROM vocab WHERE id = ?", (vid,)).fetchone()
            if not r:
                return {}
            box = r[0]
            now = time.time()
            if knew:
                due = now + self.VOCAB_INTERVALS[min(box, len(self.VOCAB_INTERVALS) - 1)] * 86400
                box = min(box + 1, len(self.VOCAB_INTERVALS))
                self.conn.execute("UPDATE vocab SET box = ?, due_at = ?, reviews = reviews + 1 WHERE id = ?",
                                  (box, due, vid))
            else:
                box, due = 0, now + 10 * 60          # 10 dk sonra yeniden
                self.conn.execute("UPDATE vocab SET box = 0, due_at = ?, reviews = reviews + 1, "
                                  "lapses = lapses + 1 WHERE id = ?", (due, vid))
            self.conn.commit()
            return {"box": box, "due_at": due}

    # ---------------------------------------------------------------- chats
    def save_chat(self, chat_id: int | None, title: str, messages: list[dict], profile: str = "") -> int:
        now = time.time()
        payload = json.dumps(messages, ensure_ascii=False)
        with self._lock:
            if chat_id is None:
                cur = self.conn.execute(
                    "INSERT INTO chats(created_at, updated_at, title, profile, messages) VALUES (?,?,?,?,?)",
                    (now, now, title, profile, payload))
                chat_id = cur.lastrowid
            else:
                self.conn.execute("UPDATE chats SET updated_at = ?, title = ?, messages = ? WHERE id = ?",
                                  (now, title, payload, chat_id))
            self.conn.commit()
            return chat_id

    def list_chats(self, profile: str | None = None, limit: int = 300) -> list[dict]:
        with self._lock:
            sql = "SELECT id, created_at, updated_at, title, profile FROM chats"
            params: tuple = ()
            if profile:
                sql += " WHERE profile = ?"
                params = (profile,)
            sql += " ORDER BY updated_at DESC LIMIT ?"
            return [dict(r) for r in self.conn.execute(sql, params + (limit,)).fetchall()]

    def get_chat(self, chat_id: int) -> dict | None:
        with self._lock:
            r = self.conn.execute("SELECT * FROM chats WHERE id = ?", (chat_id,)).fetchone()
        if not r:
            return None
        d = dict(r)
        try:
            d["messages"] = json.loads(d["messages"] or "[]")
        except json.JSONDecodeError:
            d["messages"] = []
        return d

    def delete_chat(self, chat_id: int) -> None:
        with self._lock:
            self.conn.execute("DELETE FROM chats WHERE id = ?", (chat_id,))
            self.conn.commit()

    # ---------------------------------------------------------------- cases
    def save_case(self, title: str, topic: str, level: str, payload: dict, profile: str = "") -> int:
        now = time.time()
        with self._lock:
            cur = self.conn.execute(
                "INSERT INTO cases(created_at, updated_at, title, topic, level, payload, state, profile) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (now, now, title, topic, level, json.dumps(payload, ensure_ascii=False), "{}", profile),
            )
            self.conn.commit()
            return cur.lastrowid

    def update_case_state(self, case_id: int, state: dict, finished: bool, score: float | None) -> None:
        with self._lock:
            self.conn.execute(
                "UPDATE cases SET state = ?, finished = ?, score = ?, updated_at = ? WHERE id = ?",
                (json.dumps(state, ensure_ascii=False), int(finished), score, time.time(), case_id),
            )
            self.conn.commit()

    def list_cases(self, profile: str | None = None, limit: int = 200) -> list[dict]:
        with self._lock:
            sql = "SELECT id, created_at, updated_at, title, topic, level, finished, score, profile, state FROM cases"
            params: tuple = ()
            if profile:
                sql += " WHERE profile = ?"
                params = (profile,)
            sql += " ORDER BY updated_at DESC LIMIT ?"
            return [dict(r) for r in self.conn.execute(sql, params + (limit,)).fetchall()]

    def get_case(self, case_id: int) -> dict | None:
        with self._lock:
            r = self.conn.execute("SELECT * FROM cases WHERE id = ?", (case_id,)).fetchone()
        if not r:
            return None
        d = dict(r)
        d["payload"] = json.loads(d["payload"])
        d["state"] = json.loads(d["state"] or "{}")
        return d

    def delete_case(self, case_id: int) -> None:
        with self._lock:
            self.conn.execute("DELETE FROM cases WHERE id = ?", (case_id,))
            self.conn.commit()

    def close(self) -> None:
        with self._lock:
            self.conn.close()
