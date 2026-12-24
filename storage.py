# -*- coding: utf-8 -*-
"""配置读写与 SQLite 事件日志存储。"""
from __future__ import annotations

import csv
import json
import os
import sqlite3
import threading
import time
from datetime import datetime

from watch_core import DEFAULT_EXCLUDES, list_fixed_drives

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
CONFIG_PATH = os.path.join(DATA_DIR, "config.json")
DB_PATH = os.path.join(DATA_DIR, "events.db")
GUARD_LOG = os.path.join(DATA_DIR, "guard.log")

DEFAULT_CONFIG = {
    "drives": [d[0] for d in list_fixed_drives()],
    "excludes": list(DEFAULT_EXCLUDES),
    "buffer_size": 262144,
    "watch_modify": False,
    "events": {"created": True, "deleted": True, "renamed": True, "modified": False},
    "alert_enabled": True,
    "alert_deleted": True,
    "alert_created": False,
    "alert_renamed": True,
    "alert_interval": 3.0,
    "alert_sound": True,
    "alert_popup": False,
    "minimize_to_tray": True,
    "etw_process": True,
}


def load_config():
    os.makedirs(DATA_DIR, exist_ok=True)
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                saved = json.load(f)
            for k, v in saved.items():
                if k == "events" and isinstance(v, dict):
                    cfg["events"].update(v)
                else:
                    cfg[k] = v
        except Exception:
            pass
    # 确保盘符仍然有效
    valid = {d[0] for d in list_fixed_drives(True)}
    cfg["drives"] = [d for d in cfg.get("drives", []) if d in valid]
    if not cfg["drives"]:
        cfg["drives"] = [d[0] for d in list_fixed_drives()]
    return cfg


def save_config(cfg):
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CONFIG_PATH)


def append_guard_log(message: str):
    os.makedirs(DATA_DIR, exist_ok=True)
    line = f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {message}\n"
    with open(GUARD_LOG, "a", encoding="utf-8") as f:
        f.write(line)


ACTION_LABELS = {
    "created": "新增",
    "deleted": "删除",
    "renamed": "重命名/移动",
    "modified": "修改",
}


class EventStore:
    def __init__(self, db_path=DB_PATH):
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        with self.lock:
            self.conn.execute("""
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    time TEXT NOT NULL,
                    action TEXT NOT NULL,
                    path TEXT NOT NULL,
                    new_path TEXT DEFAULT '',
                    drive TEXT DEFAULT '',
                    pid INTEGER DEFAULT 0,
                    process_name TEXT DEFAULT '',
                    process_path TEXT DEFAULT ''
                )
            """)
            # 兼容旧版本数据库，增量补齐进程相关列
            cols = {r[1] for r in self.conn.execute("PRAGMA table_info(events)").fetchall()}
            for col, decl in (("pid", "INTEGER DEFAULT 0"),
                              ("process_name", "TEXT DEFAULT ''"),
                              ("process_path", "TEXT DEFAULT ''")):
                if col not in cols:
                    self.conn.execute(f"ALTER TABLE events ADD COLUMN {col} {decl}")
            self.conn.execute("CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts)")
            self.conn.execute("CREATE INDEX IF NOT EXISTS idx_events_action ON events(action)")
            self.conn.execute("CREATE INDEX IF NOT EXISTS idx_events_path ON events(path)")
            self.conn.commit()

    def insert_many(self, items):
        """items: [(ts, action, path, new_path, drive, pid, proc_name, proc_path), ...]"""
        if not items:
            return
        rows = [
            (ts, datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S"),
             action, path, new_path, drive, pid, proc_name, proc_path)
            for ts, action, path, new_path, drive, pid, proc_name, proc_path in items
        ]
        with self.lock:
            self.conn.executemany(
                """INSERT INTO events
                   (ts, time, action, path, new_path, drive, pid, process_name, process_path)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                rows,
            )
            self.conn.commit()

    def count(self):
        with self.lock:
            return self.conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]

    def stats_today(self):
        start = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        with self.lock:
            rows = self.conn.execute(
                "SELECT action, COUNT(*) FROM events WHERE ts >= ? GROUP BY action", (start,)
            ).fetchall()
        return dict(rows)

    def query(self, limit=2000, action=None, keyword=None, offset=0, descending=True):
        clauses, params = [], []
        if action and action != "all":
            clauses.append("action = ?")
            params.append(action)
        if keyword:
            clauses.append("(path LIKE ? OR new_path LIKE ? OR process_name LIKE ? OR process_path LIKE ?)")
            kw = f"%{keyword}%"
            params.extend([kw, kw, kw, kw])
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        order = "DESC" if descending else "ASC"
        sql = (f"SELECT id, time, action, path, new_path, pid, process_name, process_path "
               f"FROM events{where} ORDER BY id {order} LIMIT ? OFFSET ?")
        params.extend([limit, offset])
        with self.lock:
            return self.conn.execute(sql, params).fetchall()

    def clear(self):
        with self.lock:
            self.conn.execute("DELETE FROM events")
            self.conn.commit()

    def purge_before(self, days=7):
        cutoff = time.time() - days * 86400
        with self.lock:
            cur = self.conn.execute("DELETE FROM events WHERE ts < ?", (cutoff,))
            self.conn.commit()
            return cur.rowcount

    def export_csv(self, out_path, action=None, keyword=None, limit=100000):
        rows = self.query(limit=limit, action=action, keyword=keyword, descending=False)
        with open(out_path, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(["ID", "时间", "类型", "路径", "新路径", "PID", "进程名", "进程路径"])
            for rid, ts, act, path, new_path, pid, proc_name, proc_path in rows:
                w.writerow([rid, ts, ACTION_LABELS.get(act, act), path, new_path,
                            pid or "", proc_name, proc_path])
        return len(rows)

    def close(self):
        with self.lock:
            self.conn.close()
