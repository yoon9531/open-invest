"""가상 계좌의 상태 저장소(SQLite).

하루 처리가 끝날 때마다 계좌 전체를 한 번의 트랜잭션으로 쓴다. 그래서 처리 도중에
프로그램이 죽어도 저장소에는 마지막으로 끝난 날의 상태가 온전히 남는다.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS equity (date TEXT PRIMARY KEY, equity REAL, cash REAL, exposure REAL, state TEXT);
CREATE TABLE IF NOT EXISTS trades (
  id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT, entry_date TEXT, exit_date TEXT,
  qty INTEGER, entry_price REAL, exit_price REAL, pnl REAL, reason TEXT);
CREATE TABLE IF NOT EXISTS orders (
  id INTEGER PRIMARY KEY AUTOINCREMENT, decided_on TEXT, symbol TEXT, side TEXT, qty INTEGER, reason TEXT, stop REAL);
CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY AUTOINCREMENT, date TEXT, kind TEXT, detail TEXT);
"""


class Store:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, isolation_level=None)  # 트랜잭션은 직접 연다
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    def get(self, key: str, default=None):
        row = self.db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set(self, key: str, value) -> None:
        self.db.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, json.dumps(value, ensure_ascii=False)),
        )

    def commit_day(self, date: str, account: dict, equity: float, cash: float, exposure: float, state: str,
                   trades: list[tuple], orders: list[tuple], events: list[tuple[str, str]]) -> None:
        """하루치 결과를 한꺼번에 쓴다. 전부 쓰이거나 하나도 쓰이지 않는다."""
        db = self.db
        db.execute("BEGIN IMMEDIATE")
        try:
            self.set("account", account)
            self.set("last_date", date)
            db.execute("INSERT OR REPLACE INTO equity VALUES (?, ?, ?, ?, ?)", (date, equity, cash, exposure, state))
            db.executemany(
                "INSERT INTO trades (symbol, entry_date, exit_date, qty, entry_price, exit_price, pnl, reason) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", trades)
            db.executemany(
                "INSERT INTO orders (decided_on, symbol, side, qty, reason, stop) VALUES (?, ?, ?, ?, ?, ?)", orders)
            db.executemany("INSERT INTO events (date, kind, detail) VALUES (?, ?, ?)", [(date, k, d) for k, d in events])
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise

    def add_event(self, date: str, kind: str, detail: str = "") -> None:
        self.db.execute("INSERT INTO events (date, kind, detail) VALUES (?, ?, ?)", (date, kind, detail))

    def equity_curve(self) -> list[tuple]:
        return self.db.execute("SELECT date, equity, cash, exposure, state FROM equity ORDER BY date").fetchall()

    def recent(self, table: str, n: int = 10) -> list[tuple]:
        assert table in ("trades", "orders", "events")
        return self.db.execute(f"SELECT * FROM {table} ORDER BY id DESC LIMIT ?", (n,)).fetchall()[::-1]


def dump_text(db_path: str | Path, out: str | Path) -> None:
    """저장소 전체를 글자 파일(SQL)로 내보낸다. 다른 곳으로 옮기거나 git에 보관할 때 쓴다."""
    db = sqlite3.connect(db_path)
    try:
        Path(out).write_text("\n".join(db.iterdump()) + "\n", encoding="utf-8")
    finally:
        db.close()


def load_text(src: str | Path, db_path: str | Path) -> None:
    """dump_text로 만든 파일에서 저장소를 되살린다. 이미 있는 저장소는 덮어쓰지 않는다."""
    db_path = Path(db_path)
    if db_path.exists():
        raise FileExistsError(f"{db_path} 가 이미 있다. 덮어쓰지 않는다.")
    db_path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(db_path)
    try:
        db.executescript(Path(src).read_text(encoding="utf-8"))
    finally:
        db.close()
