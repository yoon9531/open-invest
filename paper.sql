BEGIN TRANSACTION;
CREATE TABLE equity (date TEXT PRIMARY KEY, equity REAL, cash REAL, exposure REAL, state TEXT);
INSERT INTO "equity" VALUES('2026-12-08',10000.0,10000.0,0.0,'normal');
INSERT INTO "equity" VALUES('2026-12-09',10000.0,10000.0,0.0,'normal');
INSERT INTO "equity" VALUES('2026-12-10',10000.0,10000.0,0.0,'normal');
INSERT INTO "equity" VALUES('2026-12-11',10000.0,10000.0,0.0,'normal');
CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, date TEXT, kind TEXT, detail TEXT);
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
INSERT INTO "meta" VALUES('created','{"initial_cash": 10000.0, "first_date": "2026-12-08"}');
INSERT INTO "meta" VALUES('strategy','{"name": "trend_basket", "version": 2}');
INSERT INTO "meta" VALUES('account','{"cash": 10000.0, "traded": 0.0, "positions": {}, "queue": [[]], "guard": {"state": "normal", "peak": 10000.0, "last_equity": 10000.0, "drawdown": 0.0, "daily_blocked": false, "block_left": 0, "halt_left": 0, "halt_count": 0, "warn_count": 0, "must_halve": false, "must_liquidate": false}}');
INSERT INTO "meta" VALUES('last_date','"2026-12-11"');
INSERT INTO "meta" VALUES('last_marks','{}');
CREATE TABLE orders (
  id INTEGER PRIMARY KEY AUTOINCREMENT, decided_on TEXT, symbol TEXT, side TEXT, qty INTEGER, reason TEXT, stop REAL);
CREATE TABLE trades (
  id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT, entry_date TEXT, exit_date TEXT,
  qty INTEGER, entry_price REAL, exit_price REAL, pnl REAL, reason TEXT);
DELETE FROM "sqlite_sequence";
COMMIT;
