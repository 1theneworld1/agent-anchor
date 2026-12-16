from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from .scoring import FIELDS

SCHEMA = """
CREATE TABLE IF NOT EXISTS briefs(
  id TEXT PRIMARY KEY, created TEXT, scheduled TEXT, arms TEXT, template_id INTEGER,
  brief TEXT, status TEXT DEFAULT 'planned', video_id TEXT, published_at TEXT, wildcard INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS metrics(
  id INTEGER PRIMARY KEY AUTOINCREMENT, brief_id TEXT, captured TEXT,
  views REAL, impressions REAL, stayed_pct REAL, avg_view_pct REAL, likes REAL,
  comments REAL, shares REAL, subs REAL, revenue_usd REAL, other_revenue_usd REAL);
CREATE TABLE IF NOT EXISTS curves(
  brief_id TEXT, captured TEXT, rows TEXT);
CREATE TABLE IF NOT EXISTS templates(
  id INTEGER PRIMARY KEY AUTOINCREMENT, style TEXT, lang TEXT, opener TEXT, payoff TEXT,
  origin TEXT, active INTEGER DEFAULT 1);
"""


class Store:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.root / "growth.sqlite3")
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    def close(self):
        self.db.close()

    # briefs
    def next_brief_id(self) -> str:
        n = self.db.execute("SELECT COUNT(*) FROM briefs").fetchone()[0]
        return f"b-{n + 1:04d}"

    def add_brief(self, brief: dict, created: str):
        self.db.execute(
            "INSERT INTO briefs(id,created,scheduled,arms,template_id,brief,wildcard) VALUES(?,?,?,?,?,?,?)",
            (brief["id"], created, brief["scheduled"], json.dumps(brief["arms"]),
             brief["template_id"], json.dumps(brief, ensure_ascii=False), int(brief["wildcard"])))
        self.db.commit()

    def get_brief(self, brief_id: str):
        return self.db.execute("SELECT * FROM briefs WHERE id=?", (brief_id,)).fetchone()

    def by_video_id(self, video_id: str):
        return self.db.execute("SELECT * FROM briefs WHERE video_id=?", (video_id,)).fetchone()

    def publish(self, brief_id: str, video_id: str, published_at: str):
        cur = self.db.execute(
            "UPDATE briefs SET status='published', video_id=?, published_at=? WHERE id=?",
            (video_id, published_at, brief_id))
        self.db.commit()
        return cur.rowcount

    def recent_texts(self, limit: int = 30) -> list[str]:
        rows = self.db.execute("SELECT brief FROM briefs ORDER BY created DESC LIMIT ?", (limit,)).fetchall()
        out = []
        for r in rows:
            b = json.loads(r["brief"])
            out.append(f'{b["hook_text"]} {b["title"]}')
        return out

    def scheduled_count(self, date: str) -> int:
        return self.db.execute(
            "SELECT COUNT(*) FROM briefs WHERE substr(scheduled,1,10)=? AND status NOT IN ('dropped','failed','rejected_legacy')", (date,)
        ).fetchone()[0]

    def update_brief(self, brief_id: str, **fields):
        row = self.get_brief(brief_id)
        b = json.loads(row["brief"])
        b.update(fields)
        self.db.execute("UPDATE briefs SET brief=? WHERE id=?", (json.dumps(b, ensure_ascii=False), brief_id))
        self.db.commit()

    def reject_legacy(self, brief_id: str) -> bool:
        """Mark a video made before the quality gates as rejected_legacy: it is never uploaded and does not count toward the queue.
        A published brief is left alone (it is live and has metrics)."""
        cur = self.db.execute("UPDATE briefs SET status='rejected_legacy' WHERE id=? AND status NOT IN ('published','rejected_legacy')", (brief_id,))
        self.db.commit()
        return cur.rowcount == 1

    def set_status(self, brief_id: str, status: str):
        self.db.execute("UPDATE briefs SET status=? WHERE id=?", (status, brief_id))
        self.db.commit()

    def used_subjects(self) -> list[str]:
        out = []
        for r in self.db.execute("SELECT brief FROM briefs").fetchall():
            s = json.loads(r["brief"]).get("subject")
            if s:
                out.append(s)
        return out

    def harvest_due(self, now_iso: str) -> list:
        """Published videos whose next analytics checkpoint (2d, 7d, 28d) has arrived."""
        import datetime as dt
        now = dt.datetime.fromisoformat(now_iso)
        due = []
        for r in self.db.execute("SELECT id, video_id, published_at FROM briefs WHERE status='published' AND video_id IS NOT NULL").fetchall():
            age = (now - dt.datetime.fromisoformat(r["published_at"])).days
            n = self.db.execute("SELECT COUNT(*) FROM metrics WHERE brief_id=?", (r["id"],)).fetchone()[0]
            if (n == 0 and age >= 2) or (n == 1 and age >= 7) or (n == 2 and age >= 28):
                due.append(r)
        return due

    # metrics
    def add_metric(self, brief_id: str, captured: str, m: dict):
        vals = [m.get(f) for f in FIELDS]
        self.db.execute(
            f"INSERT INTO metrics(brief_id,captured,{','.join(FIELDS)}) VALUES(?,?,{','.join('?' * len(FIELDS))})",
            (brief_id, captured, *vals))
        self.db.commit()

    def latest_metrics(self) -> list[dict]:
        """Latest capture per published brief, oldest publication first."""
        rows = self.db.execute(
            """SELECT b.id, b.arms, b.template_id, b.published_at, b.created, b.video_id, m.*
               FROM briefs b JOIN metrics m ON m.brief_id=b.id
               WHERE m.id=(SELECT MAX(id) FROM metrics WHERE brief_id=b.id)
               ORDER BY COALESCE(b.published_at,b.created), b.id""").fetchall()
        out = []
        for r in rows:
            d = {f: r[f] for f in FIELDS}
            d.update(brief_id=r["id"], arms=json.loads(r["arms"]), template_id=r["template_id"],
                     published_at=r["published_at"], video_id=r["video_id"], captured=r["captured"])
            out.append(d)
        return out

    def add_curve(self, brief_id: str, captured: str, rows: list):
        self.db.execute("INSERT INTO curves(brief_id,captured,rows) VALUES(?,?,?)", (brief_id, captured, json.dumps(rows)))
        self.db.commit()

    def latest_curve(self, brief_id: str):
        r = self.db.execute("SELECT rows FROM curves WHERE brief_id=? ORDER BY rowid DESC LIMIT 1", (brief_id,)).fetchone()
        return json.loads(r["rows"]) if r else None

    # templates
    def templates(self, style: str | None = None, active_only: bool = True) -> list[sqlite3.Row]:
        q, args = "SELECT * FROM templates WHERE 1=1", []
        if style:
            q += " AND style=?"; args.append(style)
        if active_only:
            q += " AND active=1"
        return self.db.execute(q + " ORDER BY id", args).fetchall()

    def add_template(self, style, lang, opener, payoff, origin) -> int:
        cur = self.db.execute(
            "INSERT INTO templates(style,lang,opener,payoff,origin) VALUES(?,?,?,?,?)",
            (style, lang, opener, payoff, origin))
        self.db.commit()
        return cur.lastrowid

    def retire_template(self, tid: int):
        self.db.execute("UPDATE templates SET active=0 WHERE id=?", (tid,))
        self.db.commit()
