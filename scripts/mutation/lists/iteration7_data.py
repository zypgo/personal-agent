"""Mutations for the data lifecycle: what may be removed and when (`maintenance.py`), the database
upkeep methods (`db.py`) and the retention settings (`config.py`).

Run: uv run python scripts/mutation/run.py scripts/mutation/lists/iteration7_data.py
Format and meaning: scripts/mutation/run.py.

数据生命周期的变异：什么可以删除、什么时候删（`maintenance.py`）、数据库的维护方法（`db.py`）和保留
设置（`config.py`）。

运行：uv run python scripts/mutation/run.py scripts/mutation/lists/iteration7_data.py 格式和含义：
scripts/mutation/run.py。
"""

# ruff: noqa

MA = "src/personal_agent/maintenance.py"
DB = "src/personal_agent/db.py"
CF = "src/personal_agent/config.py"
DO = "src/personal_agent/doctor.py"

MT = ["tests/test_maintenance.py", "tests/test_prop_maintenance.py"]
MTP = [*MT, "tests/test_pending_memory_retention.py"]
DT = ["tests/test_db.py", "tests/test_maintenance.py"]
CT = ["tests/test_retention_config.py", "tests/test_config_template.py"]
DC = ["tests/test_doctor_database.py"]

APPROVAL_FILTER = "f\"status != 'pending' AND {_settled('approvals.run_id')}\""
RUN_FILTER = "f\"status IN {TERMINAL} AND {_settled('runs.id')}\""

M = [
    # ---- which rows may go: the state they must be in --------------------------------------
    # ---- 哪些行可以删：它们必须处于什么状态 ----
    (
        "rule events: live ones go too",
        MA,
        "\"status IN ('done', 'dead') AND NOT EXISTS \"",
        '"1 AND NOT EXISTS "',
        MT,
    ),
    (
        "rule events: dead ones stay",
        MA,
        "\"status IN ('done', 'dead') AND NOT EXISTS \"",
        "\"status = 'done' AND NOT EXISTS \"",
        MT,
    ),
    (
        "rule events: a dead event goes before its notice is durable",
        MA,
        "\"status IN ('done', 'dead') AND NOT EXISTS \"\n        \"(SELECT 1 FROM dead_event_notices WHERE event_id=events.id)\",",
        "\"status IN ('done', 'dead')\",",
        MT,
    ),
    (
        "rule outbox: failed ones go",
        MA,
        "\"status IN ('sent', 'cancelled')\"",
        "\"status IN ('sent', 'cancelled', 'failed')\"",
        MT,
    ),
    (
        "rule outbox: unsure ones go",
        MA,
        "\"status IN ('sent', 'cancelled')\"",
        "\"status IN ('sent', 'cancelled', 'maybe_sent')\"",
        MT,
    ),
    (
        "rule outbox: waiting ones go",
        MA,
        "\"status IN ('sent', 'cancelled')\"",
        "\"status != 'zzz'\"",
        MT,
    ),
    (
        "rule timers: active ones go",
        MA,
        "\"status IN ('fired', 'cancelled')\"",
        "\"status != 'zzz'\"",
        MT,
    ),
    (
        "rule approvals: pending ones go",
        MA,
        APPROVAL_FILTER,
        '_settled("approvals.run_id")',
        MT,
    ),
    (
        "rule approvals: those of a suspended run go",
        MA,
        APPROVAL_FILTER,
        "f\"status != 'pending' AND ({_settled('approvals.run_id')} "
        'OR EXISTS (SELECT 1 FROM run_states WHERE run_id = approvals.run_id))"',
        MT,
    ),
    # Both the terminal allowlist and _settled exclude live runs. Admit just the
    # named state without also dropping the separate protection for saved runs.
    (
        "rule runs: running ones go",
        MA,
        RUN_FILTER,
        "f\"(status IN {TERMINAL} AND {_settled('runs.id')}) OR "
        "(status = 'running' AND NOT EXISTS (SELECT 1 FROM run_states WHERE run_id = runs.id))\"",
        MT,
    ),
    (
        "rule runs: paused ones go",
        MA,
        RUN_FILTER,
        "f\"(status IN {TERMINAL} AND {_settled('runs.id')}) OR "
        "(status = 'awaiting_approval' AND NOT EXISTS (SELECT 1 FROM run_states WHERE run_id = runs.id))\"",
        MT,
    ),
    (
        "rule runs: a suspended run goes",
        MA,
        RUN_FILTER,
        "f\"status IN {TERMINAL} AND ({_settled('runs.id')} "
        'OR EXISTS (SELECT 1 FROM run_states WHERE run_id = runs.id))"',
        MT,
    ),
    (
        "suspended: the check is turned round",
        MA,
        "NOT EXISTS (SELECT 1 FROM run_states WHERE run_id = {run_id})",
        "EXISTS (SELECT 1 FROM run_states WHERE run_id = {run_id})",
        MT,
    ),
    (
        "rule memory: the newest version goes too",
        MA,
        '"id NOT IN (SELECT MAX(id) FROM memory_versions GROUP BY path) "',
        '"1 "',
        MT,
    ),
    (
        "rule memory: only the newest of all files stays",
        MA,
        '"id NOT IN (SELECT MAX(id) FROM memory_versions GROUP BY path) "',
        '"id NOT IN (SELECT MAX(id) FROM memory_versions) "',
        MT,
    ),
    (
        "rule memory: versions of an unfinished dream are pruned",
        MA,
        '        "AND id < COALESCE((SELECT MIN(v.id) FROM memory_versions v WHERE EXISTS "\n        "(SELECT 1 FROM kv WHERE key = \'dream:pending:\' || v.run_id)), 9223372036854775807)",',
        '        ",",',
        MTP,
    ),
    # ---- the moment a row ended -------------------------------------------------------------
    # ---- 一行结束的那一刻 ----
    ("moment events: made, not done", MA, '"COALESCE(done_at, created_at)"', '"created_at"', MT),
    ("moment outbox: made, not sent", MA, '"COALESCE(sent_at, created_at)"', '"created_at"', MT),
    (
        "moment timers: made, not fired",
        MA,
        '"COALESCE(last_fired_at, created_at)"',
        '"created_at"',
        MT,
    ),
    (
        "moment approvals: deadline only",
        MA,
        '"COALESCE(decided_at, expires_at)"',
        '"expires_at"',
        MT,
    ),
    (
        "moment approvals: decision only",
        MA,
        '"COALESCE(decided_at, expires_at)"',
        '"decided_at"',
        MT,
    ),
    (
        "moment pairings: made, not expired",
        MA,
        '"pairings",\n        "pairings",\n        "records",\n        "expires_at",',
        '"pairings",\n        "pairings",\n        "records",\n        "created_at",',
        MT,
    ),
    (
        "moment invites: expiry only",
        MA,
        '"MIN(expires_at, COALESCE(used_at, expires_at))"',
        '"expires_at"',
        MT,
    ),
    (
        "moment invites: the later one",
        MA,
        '"MIN(expires_at, COALESCE(used_at, expires_at))"',
        '"MAX(expires_at, COALESCE(used_at, expires_at))"',
        MT,
    ),
    (
        "moment sessions: expiry only",
        MA,
        '"MIN(expires_at, COALESCE(revoked_at, expires_at))"',
        '"expires_at"',
        MT,
    ),
    (
        "moment sessions: the later one",
        MA,
        '"MIN(expires_at, COALESCE(revoked_at, expires_at))"',
        '"MAX(expires_at, COALESCE(revoked_at, expires_at))"',
        MT,
    ),
    (
        "moment runs: started, not finished",
        MA,
        '"COALESCE(finished_at, started_at)"',
        '"started_at"',
        MT,
    ),
    # ---- which window each kind follows -------------------------------------------------------
    # ---- 每一类遵循哪个时间窗口 ----
    (
        "window spend: audit's",
        MA,
        'Rule("spend", "spend", "runs", "at", "1", "speech-to-text charges"),',
        'Rule("spend", "spend", "audit", "at", "1", "speech-to-text charges"),',
        MT,
    ),
    (
        "window audit: runs'",
        MA,
        'Rule("audit", "audit", "audit", "ts",',
        'Rule("audit", "audit", "runs", "ts",',
        MT,
    ),
    (
        "window memory: records'",
        MA,
        '"memory_versions",\n        "memory_history",',
        '"memory_versions",\n        "records",',
        MT,
    ),
    # ---- the cut-off and the question ----------------------------------------------------------
    # ---- 截止时间和那个问题 ----
    (
        "cutoff: in the future",
        MA,
        "self.clock.now() - days * DAY_S",
        "self.clock.now() + days * DAY_S",
        MT,
    ),
    (
        "cutoff: a day is an hour",
        MA,
        "self.clock.now() - days * DAY_S",
        "self.clock.now() - days * 3600",
        MT,
    ),
    (
        "cutoff: zero is a window too",
        MA,
        "return None if days == 0 else",
        "return None if days < 0 else",
        MT,
    ),
    (
        "where: the edge goes too",
        MA,
        'f"({rule.only}) AND ({rule.ended}) < ?"',
        'f"({rule.only}) AND ({rule.ended}) <= ?"',
        MT,
    ),
    (
        "where: alive rows are not excluded",
        MA,
        'f"({rule.only}) AND ({rule.ended}) < ?"',
        'f"({rule.ended}) < ?"',
        MT,
    ),
    (
        "eligible: counts every row",
        MA,
        'f"SELECT COUNT(*) FROM {rule.table} WHERE {self._where(rule)}",\n                        (cutoff,),',
        'f"SELECT COUNT(*) FROM {rule.table} WHERE ({rule.ended}) < ?",\n                        (cutoff,),',
        MT,
    ),
    # ---- removing --------------------------------------------------------------------------------
    (
        "prune: no second look at the row",
        MA,
        'f"DELETE FROM {rule.table} WHERE rowid IN ({marks}) AND {where}",\n                        (*batch, cutoff),',
        'f"DELETE FROM {rule.table} WHERE rowid IN ({marks})",\n                        tuple(batch),',
        MT,
    ),
    ("prune: no pause between batches", MA, "time.sleep(PAUSE_S)", "pass", MT),
    (
        "prune: one pass only",
        MA,
        "if len(picked) < PASS_ROWS:\n                return",
        "if True:\n                return",
        MT,
    ),
    (
        "prune: counts nothing",
        MA,
        "removed[rule.name] += cur.rowcount",
        "removed[rule.name] += 0",
        MT,
    ),
    (
        "prune: stop is not asked between batches",
        MA,
        "if stop():\n                    return\n                batch",
        "if False:\n                    return\n                batch",
        MT,
    ),
    (
        "prune: stop is not asked between kinds",
        MA,
        "            if stop():\n                break\n",
        "            if False:\n                break\n",
        MT,
    ),
    (
        "prune: a batch is everything left",
        MA,
        "batch = picked[start : start + BATCH]",
        "batch = picked[start:]",
        MT,
    ),
    # ---- the daily round --------------------------------------------------------------------------
    # ---- 每天的例行轮次 ----
    (
        "due: a day is not enough",
        MA,
        "abs(self.clock.now() - last.at) >= EVERY_S",
        "abs(self.clock.now() - last.at) > EVERY_S",
        MT,
    ),
    (
        "due: a clock set back is ignored",
        MA,
        "abs(self.clock.now() - last.at) >= EVERY_S",
        "(self.clock.now() - last.at) >= EVERY_S",
        MT,
    ),
    (
        "due: switched off, still due",
        MA,
        "if not self.retention.auto:\n            return False",
        "if False:\n            return False",
        MT,
    ),
    (
        "maintain: a bug is swallowed",
        MA,
        "        except sqlite3.Error as exc:\n            error",
        "        except Exception as exc:\n            error",
        MT,
    ),
    (
        "maintain: a bug is not written down",
        MA,
        "            self._remember(Tidy(started, removed, time.monotonic() - began, repr(exc)))\n",
        "            pass\n",
        MT,
    ),
    (
        "maintain: a stopped round counts as done",
        MA,
        '            if stop():\n                return Tidy(started, removed, time.monotonic() - began, "stopped early")',
        '            if False:\n                return Tidy(started, removed, time.monotonic() - began, "stopped early")',
        MT,
    ),
    (
        "maintain: no statistics",
        MA,
        '            self.db.optimize()\n            self.db.checkpoint("PASSIVE")',
        '            self.db.checkpoint("PASSIVE")',
        MT,
    ),
    (
        "maintain: waits for readers",
        MA,
        'self.db.checkpoint("PASSIVE")',
        'self.db.checkpoint("TRUNCATE")',
        MT,
    ),
    (
        "maintain: not written down",
        MA,
        "        self._remember(tidy)\n        return tidy",
        "        return tidy",
        MT,
    ),
    (
        "record: a huge number raises",
        MA,
        "except (AttributeError, KeyError, OverflowError, TypeError, ValueError):",
        "except (AttributeError, KeyError, TypeError, ValueError):",
        MT,
    ),
    # ---- looking at the file -----------------------------------------------------------------------
    # ---- 查看文件 ----
    (
        "size: 1000 is a kilo",
        MA,
        "while round(value, 1) >= 1000 and units:",
        "while round(value, 1) > 1000 and units:",
        MT,
    ),
    (
        "size: 999.96 stays",
        MA,
        "while round(value, 1) >= 1000 and units:",
        "while value >= 1000 and units:",
        MT,
    ),
    (
        "tables: sqlite's own counted",
        MA,
        "WHERE type = 'table' AND name NOT LIKE 'sqlite_%' \"",
        "WHERE type = 'table' \"",
        MT,
    ),
    (
        "tables: the search index's counted",
        MA,
        'not any(t.startswith(f"{v}_") for v in virtual)',
        "True",
        MT,
    ),
    (
        "footprint: the log is not counted",
        MA,
        "wal_bytes=wal.stat().st_size if wal.exists() else 0,",
        "wal_bytes=0,",
        MT,
    ),
    (
        "footprint: nothing is free",
        MA,
        'free_pages=_pragma(conn, "freelist_count"),',
        "free_pages=0,",
        MT,
    ),
    (
        "footprint: total without the log",
        MA,
        "return self.db_bytes + self.wal_bytes",
        "return self.db_bytes",
        MT,
    ),
    (
        "footprint: all pages are free",
        MA,
        "return self.free_pages * self.page_size",
        "return self.pages * self.page_size",
        MT,
    ),
    (
        "problems: ok is a problem",
        MA,
        'if found == ["ok"]:\n        found = []',
        "if False:\n        found = []",
        MT,
    ),
    (
        "problems: dangling rows ignored",
        MA,
        'found += [f"a row of {row[0]} points at a row that does not exist" for row in rows]',
        "found += []",
        MT,
    ),
    (
        "problems: full is quick",
        MA,
        "'integrity_check' if full else 'quick_check'",
        "'quick_check' if full else 'quick_check'",
        MT,
    ),
    # ---- the database -------------------------------------------------------------------------------
    # ---- 数据库 ----
    (
        "db: any checkpoint mode",
        DB,
        "        if mode not in CHECKPOINT_MODES:",
        "        if False:",
        DT,
    ),
    (
        "db: vacuum inside a transaction",
        DB,
        "            if self._depth:\n                raise RuntimeError(",
        "            if False:\n                raise RuntimeError(",
        DT,
    ),
    # `os.open(... O_EXCL, 0o600)` appears twice in db.py: for the database file itself and for a backup.
    # Each anchor includes the call around it, so each mutation changes the one its name says.
    # `os.open(... O_EXCL, 0o600)` 在 db.py 里出现了两次：一次是数据库文件本身，一次是备份。每个锚点
    # 都包含它周围的调用，所以每个变异改的，就是它的名字所说的那一处。
    (
        "db: a backup anyone can read",
        DB,
        "fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)",
        "fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)",
        DT,
    ),
    (
        "db: a backup overwrites",
        DB,
        "fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)",
        "fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)",
        DT,
    ),
    (
        "db: the database file anyone can read",
        DB,
        "os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))",
        "os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644))",
        DT,
    ),
    (
        "db: opening empties an existing database",
        DB,
        "os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))",
        "os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600))",
        DT,
    ),
    (
        "db: a backup in log mode",
        DB,
        'copy.execute("PRAGMA journal_mode = DELETE")',
        'copy.execute("SELECT 1")',
        DT,
    ),
    (
        "db: a failed backup stays",
        DB,
        "            copy.close()\n            Path(dest).unlink(missing_ok=True)\n            raise",
        "            copy.close()\n            raise",
        DT,
    ),
    (
        "db: the log grows without limit",
        DB,
        'self._conn.execute(f"PRAGMA journal_size_limit = {WAL_KEEP_BYTES}")',
        "pass",
        DT,
    ),
    (
        "db: a damaged file is left open",
        DB,
        "            self._conn.close()\n            raise\n",
        "            raise\n",
        DT,
    ),
    (
        "db: a failed migration is left open",
        DB,
        "    except BaseException:\n        db.close()\n        raise",
        "    except BaseException:\n        raise",
        DT,
    ),
    (
        "db: too new is a plain error",
        DB,
        "raise DatabaseTooNew(",
        "raise RuntimeError(",
        DT + ["tests/test_cli_db.py"],
    ),
    # ---- the settings --------------------------------------------------------------------------------
    # ---- 设置 ----
    (
        "cfg: records follow runs",
        CF,
        '"records": self.records_days,',
        '"records": self.runs_days,',
        CT + MT,
    ),
    (
        "cfg: audit follows records",
        CF,
        '"audit": self.audit_days,',
        '"audit": self.records_days,',
        CT + MT,
    ),
    (
        "cfg: memory follows audit",
        CF,
        '"memory_history": self.memory_history_days,',
        '"memory_history": self.audit_days,',
        CT + MT,
    ),
    (
        "cfg: runs follow records",
        CF,
        '"runs": self.runs_days,',
        '"runs": self.records_days,',
        CT + MT,
    ),
    (
        "cfg: 0 is not allowed",
        CF,
        "records_days: int = Field(90, ge=0, le=36_500)",
        "records_days: int = Field(90, ge=1, le=36_500)",
        CT,
    ),
    ("cfg: upkeep off by default", CF, "    auto: bool = True\n", "    auto: bool = False\n", CT),
    (
        "cfg: runs default",
        CF,
        "runs_days: int = Field(180, ge=0, le=36_500)",
        "runs_days: int = Field(18, ge=0, le=36_500)",
        CT,
    ),
    (
        "cfg: template differs",
        CF,
        "runs_days = 180                  #",
        "runs_days = 181                  #",
        CT,
    ),
    # ---- the doctor ------------------------------------------------------------------------------------
    (
        "doctor: no size",
        DO,
        'detail = f"schema v{found.schema}, {size(found.total_bytes)}"',
        'detail = f"schema v{found.schema}"',
        DC,
    ),
    (
        "doctor: warns at a third empty",
        DO,
        "found.reclaimable_bytes * 2 >= found.db_bytes",
        "found.reclaimable_bytes * 4 >= found.db_bytes",
        DC,
    ),
    (
        "doctor: warns when small",
        DO,
        "found.reclaimable_bytes >= EMPTY_SPACE_WARN_BYTES\n        and",
        "True\n        and",
        DC,
    ),
    (
        "doctor: newer schema is fine",
        DO,
        "    if found.schema > SCHEMA_VERSION:",
        "    if False:",
        DC,
    ),
]
