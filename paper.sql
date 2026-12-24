BEGIN TRANSACTION;
CREATE TABLE equity (date TEXT PRIMARY KEY, equity REAL, cash REAL, exposure REAL, state TEXT);
INSERT INTO "equity" VALUES('2026-12-08',10000.0,10000.0,0.0,'normal');
INSERT INTO "equity" VALUES('2026-12-09',10000.0,10000.0,0.0,'normal');
INSERT INTO "equity" VALUES('2026-12-10',10000.0,10000.0,0.0,'normal');
INSERT INTO "equity" VALUES('2026-12-11',10000.0,10000.0,0.0,'normal');
INSERT INTO "equity" VALUES('2026-12-14',10000.0,10000.0,0.0,'normal');
INSERT INTO "equity" VALUES('2026-12-15',10003.744366857665,6872.5843631955559,0.31299880213209169,'normal');
INSERT INTO "equity" VALUES('2026-12-16',9984.174367162841,6872.5843631955559,0.31165220974115382,'normal');
INSERT INTO "equity" VALUES('2026-12-17',9953.4943668576652,6872.5843631955559,0.30953049151468581,'normal');
INSERT INTO "equity" VALUES('2026-12-18',9955.2854417355957,6882.6755631955557,0.30864106273223674,'normal');
INSERT INTO "equity" VALUES('2026-12-21',9944.535647729248,6882.6755631955557,0.30789372103390689,'normal');
INSERT INTO "equity" VALUES('2026-12-22',9943.315547326416,6882.6755631955557,0.30780879572446157,'normal');
INSERT INTO "equity" VALUES('2026-12-23',9943.3355515988769,6882.6755631955557,0.30781018829352186,'normal');
INSERT INTO "equity" VALUES('2026-12-24',9938.8155854733886,6882.6755631955557,0.30749539479781657,'normal');
CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, date TEXT, kind TEXT, detail TEXT);
INSERT INTO "events" VALUES(1,'2026-12-18','dividend','10.09');
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
INSERT INTO "meta" VALUES('created','{"initial_cash": 10000.0, "first_date": "2026-12-08"}');
INSERT INTO "meta" VALUES('strategy','{"name": "trend_basket", "version": 3}');
INSERT INTO "meta" VALUES('account','{"cash": 6882.675563195556, "traded": 3124.2913454589843, "positions": {"IEF": {"qty": 17, "entry_price": 91.96595816802979, "entry_date": "2026-12-15T00:00:00", "stop": 78.22549896240234, "entry_commission_per_share": 0.09196595816802978}, "TLT": {"qty": 19, "entry_price": 82.15105561065674, "entry_date": "2026-12-15T00:00:00", "stop": 69.98899688720702, "entry_commission_per_share": 0.08215105561065675}}, "queue": [[]], "guard": {"state": "normal", "peak": 10003.744366857665, "last_equity": 9938.815585473389, "drawdown": 0.006490447876635552, "daily_blocked": false, "block_left": 0, "halt_left": 0, "halt_count": 0, "warn_count": 0, "must_halve": false, "must_liquidate": false}}');
INSERT INTO "meta" VALUES('last_date','"2026-12-24"');
INSERT INTO "meta" VALUES('last_marks','{"IEF": 90.7300033569336, "TLT": 79.66999816894531}');
CREATE TABLE orders (
  id INTEGER PRIMARY KEY AUTOINCREMENT, decided_on TEXT, symbol TEXT, side TEXT, qty INTEGER, reason TEXT, stop REAL);
INSERT INTO "orders" VALUES(1,'2026-12-14','IEF','BUY',17,'trend_basket',78.225498962402341);
INSERT INTO "orders" VALUES(2,'2026-12-14','TLT','BUY',19,'trend_basket',69.988996887207023);
CREATE TABLE trades (
  id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT, entry_date TEXT, exit_date TEXT,
  qty INTEGER, entry_price REAL, exit_price REAL, pnl REAL, reason TEXT);
DELETE FROM "sqlite_sequence";
INSERT INTO "sqlite_sequence" VALUES('orders',2);
INSERT INTO "sqlite_sequence" VALUES('events',1);
COMMIT;
