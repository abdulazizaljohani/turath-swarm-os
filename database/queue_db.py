"""Persistent high-concurrency SQLite WAL Mode job queue, fingerprint registry, and fleet state store."""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

from core.config import DB_PATH

logger = logging.getLogger("turath.db")


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _today_prefix() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS heritage_seeds (
    seed_id TEXT PRIMARY KEY,
    region TEXT NOT NULL,
    subgenre TEXT NOT NULL,
    title TEXT NOT NULL,
    source_url TEXT NOT NULL,
    uploader TEXT DEFAULT '',
    audio_path TEXT NOT NULL,
    duration_sec REAL NOT NULL,
    bpm REAL DEFAULT 105.0,
    beat_times_json TEXT DEFAULT '[]',
    vocal_onset_sec REAL DEFAULT 0.0,
    fingerprint TEXT NOT NULL UNIQUE,
    status TEXT DEFAULT 'ready',
    used_count INTEGER DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_seeds_region_status ON heritage_seeds(region, status, used_count);

CREATE TABLE IF NOT EXISTS audio_fingerprints (
    fingerprint TEXT PRIMARY KEY,
    seed_id TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS jobs (
    job_id TEXT PRIMARY KEY,
    seed_id TEXT NOT NULL,
    stage TEXT NOT NULL DEFAULT 'queued',
    worker_id TEXT,
    priority INTEGER DEFAULT 10,
    region TEXT NOT NULL,
    visual_style TEXT DEFAULT '',
    video_mode TEXT DEFAULT 'hybrid_hook_25d',
    script_json TEXT,
    audio_path TEXT,
    raw_video_path TEXT,
    final_video_path TEXT,
    quality_report_json TEXT,
    repair_scenes_json TEXT,
    retry_count INTEGER DEFAULT 0,
    cost_usd REAL DEFAULT 0.0,
    error_msg TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    completed_at TEXT,
    FOREIGN KEY(seed_id) REFERENCES heritage_seeds(seed_id)
);

CREATE INDEX IF NOT EXISTS idx_jobs_stage_priority ON jobs(stage, priority, created_at);
CREATE INDEX IF NOT EXISTS idx_jobs_completed ON jobs(completed_at);

CREATE TABLE IF NOT EXISTS accounts (
    account_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'publisher',
    platform TEXT NOT NULL,
    niche_region TEXT DEFAULT 'all',
    profile_dir TEXT NOT NULL,
    proxy_url TEXT,
    daily_cap INTEGER DEFAULT 8,
    posts_today INTEGER DEFAULT 0,
    posts_today_date TEXT DEFAULT '',
    is_logged_in INTEGER DEFAULT 0,
    enabled INTEGER DEFAULT 1,
    last_post_at TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_accounts_platform ON accounts(role, platform, enabled);

CREATE TABLE IF NOT EXISTS publish_records (
    record_id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    platform TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'scheduled',
    scheduled_for TEXT,
    published_url TEXT,
    caption TEXT DEFAULT '',
    mutated_video_path TEXT,
    error_msg TEXT,
    created_at TEXT NOT NULL,
    published_at TEXT,
    FOREIGN KEY(job_id) REFERENCES jobs(job_id),
    FOREIGN KEY(account_id) REFERENCES accounts(account_id)
);

CREATE INDEX IF NOT EXISTS idx_publish_status ON publish_records(status, scheduled_for);
CREATE INDEX IF NOT EXISTS idx_publish_job ON publish_records(job_id);

CREATE TABLE IF NOT EXISTS worker_heartbeats (
    worker_id TEXT PRIMARY KEY,
    role TEXT NOT NULL,
    current_job_id TEXT,
    status TEXT NOT NULL DEFAULT 'idle',
    last_heartbeat TEXT NOT NULL,
    tasks_completed INTEGER DEFAULT 0,
    last_error TEXT
);

CREATE TABLE IF NOT EXISTS cost_ledger (
    entry_id TEXT PRIMARY KEY,
    job_id TEXT,
    provider TEXT NOT NULL,
    unit_description TEXT NOT NULL,
    cost_usd REAL NOT NULL DEFAULT 0.0,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_cost_created ON cost_ledger(created_at);

CREATE TABLE IF NOT EXISTS event_logs (
    log_id INTEGER PRIMARY KEY AUTOINCREMENT,
    level TEXT NOT NULL,
    module TEXT NOT NULL,
    message TEXT NOT NULL,
    metadata_json TEXT DEFAULT '{}',
    created_at TEXT NOT NULL
);
"""


class SwarmQueueDB:
    """Thread-safe persistent SQLite WAL Mode queue and state manager."""

    def __init__(self, db_path: Path = DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._write_lock = threading.RLock()
        self._local = threading.local()
        self._init_db()

    def _get_conn(self) -> sqlite3.Connection:
        conn: Optional[sqlite3.Connection] = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(
                str(self.db_path),
                timeout=30.0,
                isolation_level=None,  # explicit transactions
                check_same_thread=False,
            )
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("PRAGMA foreign_keys=ON;")
            conn.execute("PRAGMA busy_timeout=15000;")
            conn.execute("PRAGMA cache_size=-32000;")
            self._local.conn = conn
        return conn

    def _init_db(self) -> None:
        with self._write_lock:
            conn = self._get_conn()
            conn.executescript(SCHEMA_SQL)
            # Safe idempotent migration for Director Freedom columns on existing SQLite DBs
            cols = {row["name"] for row in conn.execute("PRAGMA table_info(jobs);").fetchall()}
            migrations = [
                ("director_hold", "ALTER TABLE jobs ADD COLUMN director_hold INTEGER DEFAULT 0;"),
                ("publish_grace_until", "ALTER TABLE jobs ADD COLUMN publish_grace_until TEXT;"),
                ("director_edited", "ALTER TABLE jobs ADD COLUMN director_edited INTEGER DEFAULT 0;"),
            ]
            for col_name, ddl in migrations:
                if col_name not in cols:
                    conn.execute(ddl)

    @contextmanager
    def write_tx(self) -> Iterator[sqlite3.Connection]:
        with self._write_lock:
            conn = self._get_conn()
            conn.execute("BEGIN IMMEDIATE;")
            try:
                yield conn
                conn.execute("COMMIT;")
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def get_journal_mode(self) -> str:
        row = self._get_conn().execute("PRAGMA journal_mode;").fetchone()
        return str(row[0]).lower() if row else "unknown"

    # ---------------- Heritage Seeds & Fingerprints ----------------

    def fingerprint_exists(self, fingerprint: str) -> bool:
        row = self._get_conn().execute(
            "SELECT 1 FROM audio_fingerprints WHERE fingerprint = ?", (fingerprint,)
        ).fetchone()
        return row is not None

    def add_seed(self, seed: Dict[str, Any]) -> bool:
        now = _utc_now()
        try:
            with self.write_tx() as conn:
                conn.execute(
                    """
                    INSERT INTO heritage_seeds (
                        seed_id, region, subgenre, title, source_url, uploader,
                        audio_path, duration_sec, bpm, beat_times_json,
                        vocal_onset_sec, fingerprint, status, used_count, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ready', 0, ?)
                    """,
                    (
                        seed["seed_id"],
                        seed["region"],
                        seed.get("subgenre", "folk"),
                        seed["title"],
                        seed.get("source_url", ""),
                        seed.get("uploader", ""),
                        seed["audio_path"],
                        float(seed["duration_sec"]),
                        float(seed.get("bpm", 105.0)),
                        json.dumps(seed.get("beat_times", [])),
                        float(seed.get("vocal_onset_sec", 0.0)),
                        seed["fingerprint"],
                        now,
                    ),
                )
                conn.execute(
                    "INSERT OR IGNORE INTO audio_fingerprints (fingerprint, seed_id, created_at) VALUES (?, ?, ?)",
                    (seed["fingerprint"], seed["seed_id"], now),
                )
            return True
        except sqlite3.IntegrityError:
            return False

    def count_seeds_by_region(self) -> Dict[str, int]:
        rows = self._get_conn().execute(
            "SELECT region, COUNT(*) AS cnt FROM heritage_seeds WHERE status='ready' GROUP BY region"
        ).fetchall()
        return {r["region"]: int(r["cnt"]) for r in rows}

    def total_ready_seeds(self) -> int:
        row = self._get_conn().execute(
            "SELECT COUNT(*) AS cnt FROM heritage_seeds WHERE status='ready'"
        ).fetchone()
        return int(row["cnt"]) if row else 0

    def pop_next_seed(self, preferred_region: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Atomically pick the least-used ready seed (optionally filtered by region)."""
        with self.write_tx() as conn:
            if preferred_region:
                row = conn.execute(
                    """
                    SELECT * FROM heritage_seeds
                    WHERE status='ready' AND region=?
                    ORDER BY used_count ASC, created_at ASC
                    LIMIT 1
                    """,
                    (preferred_region,),
                ).fetchone()
            else:
                row = None
            if row is None:
                row = conn.execute(
                    """
                    SELECT * FROM heritage_seeds
                    WHERE status='ready'
                    ORDER BY used_count ASC, created_at ASC
                    LIMIT 1
                    """
                ).fetchone()
            if row is None:
                return None
            conn.execute(
                "UPDATE heritage_seeds SET used_count = used_count + 1 WHERE seed_id = ?",
                (row["seed_id"],),
            )
            data = dict(row)
            data["beat_times"] = json.loads(data.get("beat_times_json") or "[]")
            return data

    def get_seed(self, seed_id: str) -> Optional[Dict[str, Any]]:
        row = self._get_conn().execute(
            "SELECT * FROM heritage_seeds WHERE seed_id = ?", (seed_id,)
        ).fetchone()
        if not row:
            return None
        d = dict(row)
        d["beat_times"] = json.loads(d.get("beat_times_json") or "[]")
        return d

    # ---------------- Jobs Queue (Producer-Consumer WAL) ----------------

    def enqueue_job(
        self,
        seed_id: str,
        region: str,
        visual_style: str,
        video_mode: str,
        priority: int = 10,
        job_id: Optional[str] = None,
    ) -> str:
        jid = job_id or f"job_{uuid.uuid4().hex[:12]}"
        now = _utc_now()
        with self.write_tx() as conn:
            conn.execute(
                """
                INSERT INTO jobs (
                    job_id, seed_id, stage, priority, region, visual_style,
                    video_mode, created_at, updated_at
                ) VALUES (?, ?, 'queued', ?, ?, ?, ?, ?, ?)
                """,
                (jid, seed_id, priority, region, visual_style, video_mode, now, now),
            )
        return jid

    def claim_next_job(self, worker_id: str, from_stages: Tuple[str, ...] = ("queued",)) -> Optional[Dict[str, Any]]:
        """Atomically claim the highest-priority pending job for a worker."""
        now = _utc_now()
        placeholders = ",".join("?" for _ in from_stages)
        with self.write_tx() as conn:
            row = conn.execute(
                f"""
                SELECT job_id FROM jobs
                WHERE stage IN ({placeholders}) AND (worker_id IS NULL OR worker_id = '')
                ORDER BY priority ASC, created_at ASC
                LIMIT 1
                """,
                from_stages,
            ).fetchone()
            if not row:
                return None
            jid = row["job_id"]
            conn.execute(
                "UPDATE jobs SET worker_id = ?, updated_at = ? WHERE job_id = ?",
                (worker_id, now, jid),
            )
            full = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (jid,)).fetchone()
            return dict(full) if full else None

    def update_job(self, job_id: str, **fields: Any) -> None:
        if not fields:
            return
        fields["updated_at"] = _utc_now()
        if fields.get("stage") in ("published", "ready_to_publish") and "completed_at" not in fields:
            fields["completed_at"] = fields["updated_at"]
        cols = ", ".join(f"{k} = ?" for k in fields.keys())
        vals = list(fields.values()) + [job_id]
        with self.write_tx() as conn:
            conn.execute(f"UPDATE jobs SET {cols} WHERE job_id = ?", vals)

    def get_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        row = self._get_conn().execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        return dict(row) if row else None

    def list_jobs(self, limit: int = 50, stage: Optional[str] = None) -> List[Dict[str, Any]]:
        if stage:
            rows = self._get_conn().execute(
                "SELECT * FROM jobs WHERE stage = ? ORDER BY updated_at DESC LIMIT ?", (stage, limit)
            ).fetchall()
        else:
            rows = self._get_conn().execute(
                "SELECT * FROM jobs ORDER BY updated_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

    def reclaim_stale_jobs(self, stale_seconds: int = 300) -> int:
        """Crash recovery: release jobs locked by crashed/restarted workers back to queued."""
        cutoff = (datetime.now(timezone.utc) - timedelta(seconds=stale_seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")
        now = _utc_now()
        with self.write_tx() as conn:
            cur = conn.execute(
                """
                UPDATE jobs
                SET worker_id = NULL, stage = 'queued', retry_count = retry_count + 1, updated_at = ?
                WHERE stage IN ('scripting', 'audio_gen', 'video_gen', 'assembling', 'critic_review')
                  AND updated_at < ?
                  AND retry_count < 5
                """,
                (now, cutoff),
            )
            return cur.rowcount

    def reset_in_flight_on_boot(self) -> int:
        """On fresh process startup, immediately release orphaned in-flight jobs after power/net outage."""
        now = _utc_now()
        with self.write_tx() as conn:
            cur = conn.execute(
                """
                UPDATE jobs
                SET worker_id = NULL, stage = 'queued', updated_at = ?
                WHERE stage IN ('scripting', 'audio_gen', 'video_gen', 'assembling', 'critic_review')
                  AND retry_count < 5
                """,
                (now,),
            )
            return cur.rowcount

    def set_director_hold(self, job_id: str, hold: bool) -> Optional[Dict[str, Any]]:
        now = _utc_now()
        with self.write_tx() as conn:
            row = conn.execute("SELECT stage FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
            if not row:
                return None
            cur_stage = row["stage"]
            next_stage = cur_stage
            if hold and cur_stage in ("grace_window", "ready_to_publish", "queued"):
                next_stage = "held_by_director"
            elif not hold and cur_stage == "held_by_director":
                next_stage = "ready_to_publish"
            conn.execute(
                "UPDATE jobs SET director_hold = ?, stage = ?, updated_at = ? WHERE job_id = ?",
                (1 if hold else 0, next_stage, now, job_id),
            )
            full = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
            return dict(full) if full else None

    def count_jobs_today(self) -> Dict[str, int]:
        today = _today_prefix() + "%"
        rows = self._get_conn().execute(
            """
            SELECT stage, COUNT(*) AS cnt FROM jobs
            WHERE created_at LIKE ?
            GROUP BY stage
            """,
            (today,),
        ).fetchall()
        counts = {r["stage"]: int(r["cnt"]) for r in rows}
        produced = sum(
            counts.get(s, 0)
            for s in ("grace_window", "held_by_director", "ready_to_publish", "publishing", "published")
        )
        counts["produced_today"] = produced
        counts["published_today"] = counts.get("published", 0)
        return counts

    def count_produced_last_hour(self) -> int:
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        row = self._get_conn().execute(
            """
            SELECT COUNT(*) AS cnt FROM jobs
            WHERE stage IN ('grace_window', 'held_by_director', 'ready_to_publish', 'publishing', 'published')
              AND updated_at >= ?
            """,
            (cutoff,),
        ).fetchone()
        return int(row["cnt"]) if row else 0

    def get_recent_visual_styles(self, limit: int = 6) -> List[str]:
        rows = self._get_conn().execute(
            "SELECT visual_style FROM jobs WHERE visual_style != '' ORDER BY created_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [r["visual_style"] for r in rows]

    # ---------------- Accounts Fleet ----------------

    def upsert_account(self, account: Dict[str, Any]) -> Dict[str, Any]:
        now = _utc_now()
        aid = account.get("account_id") or f"acc_{account['platform']}_{uuid.uuid4().hex[:8]}"
        with self.write_tx() as conn:
            conn.execute(
                """
                INSERT INTO accounts (
                    account_id, name, role, platform, niche_region, profile_dir,
                    proxy_url, daily_cap, posts_today, posts_today_date,
                    is_logged_in, enabled, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?)
                ON CONFLICT(account_id) DO UPDATE SET
                    name=excluded.name,
                    role=excluded.role,
                    platform=excluded.platform,
                    niche_region=excluded.niche_region,
                    proxy_url=excluded.proxy_url,
                    daily_cap=excluded.daily_cap,
                    is_logged_in=excluded.is_logged_in,
                    enabled=excluded.enabled
                """,
                (
                    aid,
                    account["name"],
                    account.get("role", "publisher"),
                    account["platform"],
                    account.get("niche_region", "all"),
                    account["profile_dir"],
                    account.get("proxy_url"),
                    int(account.get("daily_cap", 8)),
                    _today_prefix(),
                    1 if account.get("is_logged_in") else 0,
                    1 if account.get("enabled", True) else 0,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM accounts WHERE account_id = ?", (aid,)).fetchone()
            return dict(row)

    def list_accounts(self, role: Optional[str] = None, platform: Optional[str] = None) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM accounts WHERE 1=1"
        params: List[Any] = []
        if role:
            sql += " AND role = ?"
            params.append(role)
        if platform:
            sql += " AND platform = ?"
            params.append(platform)
        sql += " ORDER BY platform ASC, created_at ASC"
        rows = self._get_conn().execute(sql, params).fetchall()
        today = _today_prefix()
        result: List[Dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            if d.get("posts_today_date") != today:
                d["posts_today"] = 0
            d["is_logged_in"] = bool(d["is_logged_in"])
            d["enabled"] = bool(d["enabled"])
            result.append(d)
        return result

    def delete_account(self, account_id: str) -> bool:
        with self.write_tx() as conn:
            cur = conn.execute("DELETE FROM accounts WHERE account_id = ?", (account_id,))
            return cur.rowcount > 0

    def mark_account_login(self, account_id: str, logged_in: bool = True) -> None:
        with self.write_tx() as conn:
            conn.execute(
                "UPDATE accounts SET is_logged_in = ? WHERE account_id = ?",
                (1 if logged_in else 0, account_id),
            )

    def increment_account_post(self, account_id: str) -> None:
        today = _today_prefix()
        now = _utc_now()
        with self.write_tx() as conn:
            row = conn.execute(
                "SELECT posts_today, posts_today_date FROM accounts WHERE account_id = ?",
                (account_id,),
            ).fetchone()
            if not row:
                return
            count = int(row["posts_today"]) + 1 if row["posts_today_date"] == today else 1
            conn.execute(
                "UPDATE accounts SET posts_today = ?, posts_today_date = ?, last_post_at = ? WHERE account_id = ?",
                (count, today, now, account_id),
            )

    # ---------------- Publish Records ----------------

    def add_publish_record(self, rec: Dict[str, Any]) -> str:
        rid = rec.get("record_id") or f"pub_{uuid.uuid4().hex[:12]}"
        now = _utc_now()
        with self.write_tx() as conn:
            conn.execute(
                """
                INSERT INTO publish_records (
                    record_id, job_id, account_id, platform, status,
                    scheduled_for, published_url, caption, mutated_video_path,
                    error_msg, created_at, published_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rid,
                    rec["job_id"],
                    rec["account_id"],
                    rec["platform"],
                    rec.get("status", "scheduled"),
                    rec.get("scheduled_for"),
                    rec.get("published_url"),
                    rec.get("caption", ""),
                    rec.get("mutated_video_path"),
                    rec.get("error_msg"),
                    now,
                    rec.get("published_at"),
                ),
            )
        return rid

    def update_publish_record(self, record_id: str, **fields: Any) -> None:
        if not fields:
            return
        cols = ", ".join(f"{k} = ?" for k in fields.keys())
        vals = list(fields.values()) + [record_id]
        with self.write_tx() as conn:
            conn.execute(f"UPDATE publish_records SET {cols} WHERE record_id = ?", vals)

    def list_publish_records(self, limit: int = 50) -> List[Dict[str, Any]]:
        rows = self._get_conn().execute(
            """
            SELECT p.*, a.name AS account_name
            FROM publish_records p
            LEFT JOIN accounts a ON p.account_id = a.account_id
            ORDER BY p.created_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]

    # ---------------- Worker Heartbeats & Cost Ledger & Logs ----------------

    def upsert_heartbeat(
        self,
        worker_id: str,
        role: str,
        status: str,
        current_job_id: Optional[str] = None,
        increment_completed: bool = False,
        last_error: Optional[str] = None,
    ) -> None:
        now = _utc_now()
        with self.write_tx() as conn:
            conn.execute(
                """
                INSERT INTO worker_heartbeats (
                    worker_id, role, current_job_id, status, last_heartbeat, tasks_completed, last_error
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(worker_id) DO UPDATE SET
                    role=excluded.role,
                    current_job_id=excluded.current_job_id,
                    status=excluded.status,
                    last_heartbeat=excluded.last_heartbeat,
                    tasks_completed=worker_heartbeats.tasks_completed + ?,
                    last_error=COALESCE(excluded.last_error, worker_heartbeats.last_error)
                """,
                (
                    worker_id,
                    role,
                    current_job_id,
                    status,
                    now,
                    1 if increment_completed else 0,
                    last_error,
                    1 if increment_completed else 0,
                ),
            )

    def list_workers(self) -> List[Dict[str, Any]]:
        rows = self._get_conn().execute(
            "SELECT * FROM worker_heartbeats ORDER BY worker_id ASC"
        ).fetchall()
        return [dict(r) for r in rows]

    def record_cost(self, provider: str, cost_usd: float, unit_description: str, job_id: Optional[str] = None) -> None:
        eid = f"cost_{uuid.uuid4().hex[:10]}"
        now = _utc_now()
        with self.write_tx() as conn:
            conn.execute(
                "INSERT INTO cost_ledger (entry_id, job_id, provider, unit_description, cost_usd, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (eid, job_id, provider, unit_description, float(cost_usd), now),
            )
            if job_id and cost_usd > 0:
                conn.execute(
                    "UPDATE jobs SET cost_usd = cost_usd + ? WHERE job_id = ?",
                    (float(cost_usd), job_id),
                )

    def get_cost_summary(self) -> Dict[str, float]:
        today = _today_prefix() + "%"
        row_today = self._get_conn().execute(
            "SELECT COALESCE(SUM(cost_usd), 0.0) AS total FROM cost_ledger WHERE created_at LIKE ?",
            (today,),
        ).fetchone()
        row_all = self._get_conn().execute(
            "SELECT COALESCE(SUM(cost_usd), 0.0) AS total FROM cost_ledger"
        ).fetchone()
        return {
            "today_usd": round(float(row_today["total"]), 5),
            "total_usd": round(float(row_all["total"]), 5),
        }

    def log_event(self, level: str, module: str, message: str, metadata: Optional[Dict[str, Any]] = None) -> None:
        now = _utc_now()
        with self.write_tx() as conn:
            conn.execute(
                "INSERT INTO event_logs (level, module, message, metadata_json, created_at) VALUES (?, ?, ?, ?, ?)",
                (level.upper(), module, message, json.dumps(metadata or {}, ensure_ascii=False), now),
            )
            conn.execute(
                "DELETE FROM event_logs WHERE log_id NOT IN (SELECT log_id FROM event_logs ORDER BY log_id DESC LIMIT 500)"
            )

    def list_events(self, limit: int = 60) -> List[Dict[str, Any]]:
        rows = self._get_conn().execute(
            "SELECT * FROM event_logs ORDER BY log_id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]


db = SwarmQueueDB()
