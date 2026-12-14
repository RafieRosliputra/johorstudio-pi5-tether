"""SQLite queue: one row per photo, one row per (photo, destination) send."""
import sqlite3
import threading
import time

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS photos (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,            -- e.g. JST_20261214_0001.JPG
  day TEXT NOT NULL,             -- folder under /data
  orig TEXT NOT NULL,            -- absolute path of original
  webp TEXT,                     -- absolute path of WebP (NULL until encoded)
  kind TEXT NOT NULL,            -- jpg | raw | other
  sha256 TEXT NOT NULL,
  size INTEGER NOT NULL,
  created REAL NOT NULL,
  encode_s REAL
);
CREATE TABLE IF NOT EXISTS sends (
  photo_id INTEGER NOT NULL,
  dest TEXT NOT NULL,            -- server | tablet | mac
  state TEXT NOT NULL,           -- pending | done | skip
  tries INTEGER NOT NULL DEFAULT 0,
  last_error TEXT,
  done_at REAL,
  PRIMARY KEY (photo_id, dest)
);
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
"""


class Store:
    def __init__(self, path=None):
        self.path = str(path or config.DB_FILE)
        self.lock = threading.RLock()
        config.STATE.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, check_same_thread=False, timeout=30)
        self.db.row_factory = sqlite3.Row
        with self.lock:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.executescript(SCHEMA)
            self.db.commit()

    # ---- sequence for unique file names (Sony sends capt0000.jpg every time)
    def next_seq(self, day):
        with self.lock:
            k = f"seq:{day}"
            row = self.db.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
            n = int(row["v"]) + 1 if row else 1
            self.db.execute("INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)", (k, str(n)))
            self.db.commit()
            return n

    def add_photo(self, name, day, orig, kind, sha, size):
        with self.lock:
            cur = self.db.execute(
                "INSERT INTO photos(name,day,orig,kind,sha256,size,created) VALUES(?,?,?,?,?,?,?)",
                (name, day, str(orig), kind, sha, size, time.time()))
            self.db.commit()
            return cur.lastrowid

    def set_webp(self, pid, path, secs):
        with self.lock:
            self.db.execute("UPDATE photos SET webp=?, encode_s=? WHERE id=?", (str(path), secs, pid))
            self.db.commit()

    def to_encode(self):
        with self.lock:
            return self.db.execute(
                "SELECT * FROM photos WHERE webp IS NULL AND kind='jpg' ORDER BY id").fetchall()

    def enqueue(self, pid, dest, state="pending"):
        with self.lock:
            self.db.execute("INSERT OR IGNORE INTO sends(photo_id,dest,state) VALUES(?,?,?)",
                            (pid, dest, state))
            self.db.commit()

    def enqueue_backlog(self, dest, send_raw=False):
        """Queue every photo that never went to `dest` (mode switch / 'Hantar baki')."""
        kinds = ("jpg", "raw") if send_raw else ("jpg",)
        q = ",".join("?" * len(kinds))
        with self.lock:
            cur = self.db.execute(
                f"INSERT OR IGNORE INTO sends(photo_id,dest,state) "
                f"SELECT id, ?, 'pending' FROM photos WHERE kind IN ({q})", (dest, *kinds))
            self.db.commit()
            return cur.rowcount

    @staticmethod
    def _like(mode):
        # 'tablet' covers 'tablet' and every 'tablet#<serial>'
        return "(s.dest=? OR s.dest LIKE ?)", (mode, mode + "#%")

    def next_pending(self, mode, exclude=()):
        w, args = self._like(mode)
        ex = ""
        if exclude:
            ex = " AND s.dest NOT IN (%s)" % ",".join("?" * len(exclude))
            args = args + tuple(exclude)
        with self.lock:
            return self.db.execute(
                "SELECT p.*, s.tries, s.dest FROM sends s JOIN photos p ON p.id=s.photo_id "
                f"WHERE {w} AND s.state='pending'{ex} "
                "AND (p.kind!='jpg' OR p.webp IS NOT NULL) ORDER BY p.id, s.dest LIMIT 1",
                args).fetchone()

    def mark(self, pid, dest, ok, err=None):
        with self.lock:
            if ok:
                self.db.execute("UPDATE sends SET state='done', done_at=?, last_error=NULL "
                                "WHERE photo_id=? AND dest=?", (time.time(), pid, dest))
            else:
                self.db.execute("UPDATE sends SET tries=tries+1, last_error=? "
                                "WHERE photo_id=? AND dest=?", ((err or "")[:300], pid, dest))
            self.db.commit()

    def counts(self, mode):
        w, args = self._like(mode)
        with self.lock:
            rows = self.db.execute(f"SELECT state, COUNT(*) n FROM sends s WHERE {w} GROUP BY state",
                                   args).fetchall()
            return {r["state"]: r["n"] for r in rows}

    def last_error(self, mode):
        w, args = self._like(mode)
        with self.lock:
            r = self.db.execute(f"SELECT last_error FROM sends s WHERE {w} AND state='pending' "
                                "AND last_error IS NOT NULL ORDER BY photo_id LIMIT 1", args).fetchone()
            return r["last_error"] if r else None

    def recent(self, n=50):
        with self.lock:
            return [dict(r) for r in self.db.execute(
                "SELECT id,name,day,webp,kind,size,created,encode_s FROM photos "
                "WHERE kind='jpg' ORDER BY id DESC LIMIT ?", (n,)).fetchall()]

    def total(self):
        with self.lock:
            return self.db.execute("SELECT COUNT(*) n FROM photos").fetchone()["n"]

    def days(self):
        with self.lock:
            return [dict(r) for r in self.db.execute(
                "SELECT day, COUNT(*) n, SUM(size) bytes, MIN(created) first, MAX(created) last "
                "FROM photos GROUP BY day ORDER BY day DESC").fetchall()]

    def pending_in_day(self, day):
        with self.lock:
            return self.db.execute(
                "SELECT COUNT(*) n FROM sends s JOIN photos p ON p.id=s.photo_id "
                "WHERE p.day=? AND s.state='pending'", (day,)).fetchone()["n"]

    def photos(self, day=None, ids=None):
        q, a = "SELECT * FROM photos", ()
        if ids:
            q += " WHERE id IN (%s)" % ",".join("?" * len(ids))
            a = tuple(int(i) for i in ids)
        elif day:
            q, a = q + " WHERE day=?", (day,)
        with self.lock:
            return [dict(r) for r in self.db.execute(q, a).fetchall()]

    def forget(self, pid):
        """Photo deleted from disk: drop it and its queued sends."""
        with self.lock:
            self.db.execute("DELETE FROM sends WHERE photo_id=?", (pid,))
            self.db.execute("DELETE FROM photos WHERE id=?", (pid,))
            self.db.commit()

    def clear_webp(self, pid):
        with self.lock:
            self.db.execute("UPDATE photos SET webp=NULL WHERE id=?", (pid,))
            self.db.execute("UPDATE sends SET state='skip' WHERE photo_id=? AND state='pending'", (pid,))
            self.db.commit()

    def get(self, pid):
        with self.lock:
            r = self.db.execute("SELECT * FROM photos WHERE id=?", (pid,)).fetchone()
            return dict(r) if r else None
