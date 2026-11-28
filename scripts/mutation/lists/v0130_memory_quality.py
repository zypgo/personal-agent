"""Mutations for 0.13.0: which notes get used, the index's token budget, and the busy-day tidy-up pass.

Run: uv run python scripts/mutation/run.py scripts/mutation/lists/v0130_memory_quality.py
Format and meaning: scripts/mutation/run.py.

0.13.0 的变异：哪些笔记被用到、索引的 token 预算，以及忙的一天的整理。

运行：uv run python scripts/mutation/run.py scripts/mutation/lists/v0130_memory_quality.py
格式和含义：scripts/mutation/run.py。
"""

# ruff: noqa

ME = "src/personal_agent/memory/store.py"
DR = "src/personal_agent/harness/dreaming.py"
DC = "src/personal_agent/doctor.py"
CK = "src/personal_agent/evals/checks.py"

TU = ["tests/test_memory_usage.py"]
TC = ["tests/test_dream_catch_up.py"]
TK = ["tests/test_eval_checks.py"]

M = [
    # ---- usage: what counts as opening a note ----------------------------------------------
    # ---- 使用：什么算打开一篇笔记 ----
    ("mu opened: only the agent counts", ME, "if actor is Actor.AGENT:", "if True:", TU),
    (
        "mu opened: a listing counts",
        ME,
        '        if not result.startswith("Here\'s the content of "):\n            return\n',
        "        if False:\n            return\n",
        TU,
    ),
    (
        "mu opened: the same run counts twice",
        ME,
        'if row is not None and run_id is not None and row["last_run_id"] == run_id:',
        "if False:",
        TU,
    ),
    (
        "mu opened: the count never grows",
        ME,
        "ON CONFLICT(path) DO UPDATE SET reads = reads + 1,",
        "ON CONFLICT(path) DO UPDATE SET reads = 1,",
        TU,
    ),
    (
        "mu opened: the time is not kept",
        ME,
        "last_read_at = excluded.last_read_at, last_run_id = excluded.last_run_id",
        "last_read_at = last_read_at, last_run_id = excluded.last_run_id",
        TU,
    ),
    (
        "mu opened: the run is not kept",
        ME,
        "last_read_at = excluded.last_read_at, last_run_id = excluded.last_run_id",
        "last_read_at = excluded.last_read_at, last_run_id = last_run_id",
        TU,
    ),
    (
        "mu opened: a failure to count breaks the view",
        ME,
        "        except (PathError, sqlite3.Error):\n            log.debug(",
        "        except PathError:\n            log.debug(",
        TU,
    ),
    # ---- usage: since when ----------------------------------------------------------------
    # ---- 使用：从什么时候起 ----
    (
        "mu watching: the start is not kept",
        ME,
        "        self.db.kv_set(USAGE_SINCE, repr(now), now=now)\n        return now",
        "        return now",
        TU,
    ),
    (
        "mu watching: an unreadable start is trusted",
        ME,
        "                return float(raw)\n        except ValueError:",
        "                return float(raw)\n        except KeyError:",
        TU,
    ),
    # ---- usage: counts follow the notes ------------------------------------------------------
    # ---- 使用：计数跟着笔记走 ----
    (
        "mu forget: nothing forgotten",
        ME,
        '"DELETE FROM memory_usage WHERE path = ? OR substr(path, 1, ?) = ?"',
        '"DELETE FROM memory_usage WHERE path = ? AND substr(path, 1, ?) = ?"',
        TU,
    ),
    (
        "mu forget: a folder's notes stay",
        ME,
        "            (virtual, len(prefix), prefix),\n        )",
        '            (virtual, len(prefix), prefix + "\\0"),\n        )',
        TU,
    ),
    (
        "mu delete: the count stays",
        ME,
        "            self._forget_use(target.virtual)\n",
        "            pass\n",
        TU,
    ),
    (
        "mu rename: the count stays behind",
        ME,
        "            self._move_use(source.virtual, dest.virtual)\n",
        "            pass\n",
        TU,
    ),
    (
        "mu move: a folder's notes stay behind",
        ME,
        "            (new, len(old) + 1, old, len(prefix), prefix),",
        '            (new, len(old) + 1, old, len(prefix), prefix + "\\0"),',
        TU,
    ),
    # ---- notes: what is known about each file --------------------------------------------
    # ---- 笔记：关于每个文件知道什么 ----
    (
        "mu notes: the reads are not shown",
        ME,
        '                    reads=int(used["reads"]) if used else 0,',
        "                    reads=0,",
        TU,
    ),
    (
        "mu notes: the first write is the last",
        ME,
        '"SELECT created_at, actor FROM memory_versions WHERE path = ? ORDER BY id LIMIT 1"',
        '"SELECT created_at, actor FROM memory_versions WHERE path = ? ORDER BY id DESC LIMIT 1"',
        TU,
    ),
    # ---- the index's token budget ------------------------------------------------------------
    # ---- 索引的 token 预算 ----
    (
        "mu index: the tokens are not capped",
        ME,
        "if used > self.cfg.index_max_bytes or tokens > self.cfg.index_max_tokens:",
        "if used > self.cfg.index_max_bytes:",
        TU,
    ),
    (
        "mu index: the cap is exclusive",
        ME,
        "if used > self.cfg.index_max_bytes or tokens > self.cfg.index_max_tokens:",
        "if used > self.cfg.index_max_bytes or tokens >= self.cfg.index_max_tokens:",
        TU,
    ),
    (
        "mu index: the report names the byte cap",
        ME,
        "        return index_tokens(text), self.cfg.index_max_tokens\n\n    def notes",
        "        return index_tokens(text), self.cfg.index_max_bytes\n\n    def notes",
        TU,
    ),
    (
        "dc index: an index over the cap is not a warning",
        DC,
        "    if used > shown:\n        return Check(",
        "    if False:\n        return Check(",
        TU,
    ),
    (
        "dc index: nearly full is never said",
        DC,
        "    if used >= shown * 0.8:",
        "    if used >= shown:",
        TU,
    ),
    (
        "dc index: a file that is not text breaks the check",
        DC,
        '    except (OSError, UnicodeDecodeError) as exc:\n        return Check("memory index"',
        '    except OSError as exc:\n        return Check("memory index"',
        TU,
    ),
    (
        "dc index: the check is not run",
        DC,
        "        _preferences_check(paths),\n        _index_check(paths, cfg),\n",
        "        _preferences_check(paths),\n",
        TU,
    ),
    # ---- the busy-day pass: when it is due --------------------------------------------------
    # ---- 忙的一天的那一遍：什么时候到点 ----
    (
        "cu: it cannot be switched off",
        DR,
        "if cfg.catch_up_items <= 0 or cfg.catch_up_max <= 0 or now < self._next_look:",
        "if now < self._next_look:",
        TC,
    ),
    (
        "cu: looks every second",
        DR,
        "if cfg.catch_up_items <= 0 or cfg.catch_up_max <= 0 or now < self._next_look:",
        "if cfg.catch_up_items <= 0 or cfg.catch_up_max <= 0:",
        TC,
    ),
    (
        "cu: never remembers it looked",
        DR,
        "        self._next_look = now + LOOK_EVERY_S\n",
        "        pass\n",
        TC,
    ),
    (
        "cu: pause ignored",
        DR,
        "if self.paused() or now - self._stamp(LAST_QUEUED) < cfg.catch_up_gap_hours * 3_600:",
        "if now - self._stamp(LAST_QUEUED) < cfg.catch_up_gap_hours * 3_600:",
        TC,
    ),
    (
        "cu: the gap is ignored",
        DR,
        "if self.paused() or now - self._stamp(LAST_QUEUED) < cfg.catch_up_gap_hours * 3_600:",
        "if self.paused():",
        TC,
    ),
    (
        "cu: exactly the gap is not enough",
        DR,
        "now - self._stamp(LAST_QUEUED) < cfg.catch_up_gap_hours * 3_600:",
        "now - self._stamp(LAST_QUEUED) <= cfg.catch_up_gap_hours * 3_600:",
        TC,
    ),
    (
        "cu: the day's limit is ignored",
        DR,
        "        if count >= cfg.catch_up_max:\n            return None",
        "        if False:\n            return None",
        TC,
    ),
    (
        "cu: one more than the limit",
        DR,
        "        if count >= cfg.catch_up_max:\n            return None",
        "        if count > cfg.catch_up_max:\n            return None",
        TC,
    ),
    (
        "cu: yesterday's passes count today",
        DR,
        'count = int(done.get("n") or 0) if done.get("day") == day else 0',
        'count = int(done.get("n") or 0)',
        TC,
    ),
    (
        "cu: the owner's quiet is ignored",
        DR,
        "if latest is None or now - float(latest) < cfg.catch_up_quiet_minutes * 60:",
        "if latest is None:",
        TC,
    ),
    (
        "cu: exactly the quiet time is not enough",
        DR,
        "if latest is None or now - float(latest) < cfg.catch_up_quiet_minutes * 60:",
        "if latest is None or now - float(latest) <= cfg.catch_up_quiet_minutes * 60:",
        TC,
    ),
    (
        "cu: the pass's own writing counts as activity",
        DR,
        'WHERE kind = \'item\' AND session_key != ? ORDER BY id DESC LIMIT 1""",\n            (DREAM_KEY,),',
        "WHERE kind = 'item' AND ? != '' ORDER BY id DESC LIMIT 1\"\"\",\n            (DREAM_KEY,),",
        TC,
    ),
    (
        "cu: nothing waiting is enough",
        DR,
        "if self.new_items() < cfg.catch_up_items or self._on_its_way():",
        "if self._on_its_way():",
        TC,
    ),
    (
        "cu: exactly the backlog is not enough",
        DR,
        "if self.new_items() < cfg.catch_up_items or self._on_its_way():",
        "if self.new_items() <= cfg.catch_up_items or self._on_its_way():",
        TC,
    ),
    (
        "cu: a pass on its way is ignored",
        DR,
        "if self.new_items() < cfg.catch_up_items or self._on_its_way():",
        "if self.new_items() < cfg.catch_up_items:",
        TC,
    ),
    (
        "cu: a running pass is not on its way",
        DR,
        "WHERE session_key = ? AND status IN ('pending', 'leased')",
        "WHERE session_key = ? AND status IN ('pending')",
        TC,
    ),
    (
        "cu: shares the night's key",
        DR,
        'queued = self.enqueue(day=f"{day}:{count + 1}")',
        "queued = self.enqueue(day=day)",
        TC,
    ),
    (
        "cu: the pass is not counted",
        DR,
        '            app.db.kv_set(CATCH_UPS, dumps({"day": day, "n": count + 1}), now=now)',
        "            pass",
        TC,
    ),
    (
        "cu: a pass that was not queued is counted",
        DR,
        "        if queued is not None:\n            app.db.kv_set(CATCH_UPS",
        "        if True:\n            app.db.kv_set(CATCH_UPS",
        TC,
    ),
    (
        "cu: the busy day is never looked at",
        DR,
        "        return self.catch_up(now, day)",
        "        return None",
        TC,
    ),
    (
        "cu: no pass remembers when it was queued",
        DR,
        "        app.db.kv_set(LAST_QUEUED, repr(now), now=now)\n",
        "",
        TC,
    ),
    # ---- the note about how notes are used, in the digest ------------------------------------
    # ---- 摘要里关于笔记怎么被用的那一段 ----
    (
        "us: the digest leaves it out",
        DR,
        "{self.waiting()}{self.usage()}",
        "{self.waiting()}",
        TC,
    ),
    (
        "us: the own notes include the index",
        DR,
        "own = [n for n in notes if n.path not in (INDEX_PATH, PROPOSALS_PATH)]",
        "own = list(notes)",
        TC,
    ),
    (
        "us: the most opened comes last",
        DR,
        "key=lambda n: (-n.reads, n.path)",
        "key=lambda n: (n.reads, n.path)",
        TC,
    ),
    (
        "us: too many are listed",
        DR,
        "for n in opened[:USAGE_TOP])",
        "for n in opened[:USAGE_TOP + 5])",
        TC,
    ),
    (
        "us: unopened needs more than a week",
        DR,
        "and now - max(n.changed_at or 0.0, since) >= UNOPENED_AFTER_S",
        "and now - max(n.changed_at or 0.0, since) > UNOPENED_AFTER_S",
        TC,
    ),
    (
        "us: a week is not waited for",
        DR,
        "and now - max(n.changed_at or 0.0, since) >= UNOPENED_AFTER_S",
        "and now - max(n.changed_at or 0.0, since) >= 0",
        TC,
    ),
    (
        "us: an opened note is called unopened",
        DR,
        "                if not n.reads\n",
        "                if True\n",
        TC,
    ),
    (
        "us: a task file is called unopened",
        DR,
        '                and not n.path.startswith(TASKS_DIR + "/")\n',
        "                and True\n",
        TC,
    ),
    (
        "us: the week before counting began is held against a note",
        DR,
        "and now - max(n.changed_at or 0.0, since) >= UNOPENED_AFTER_S",
        "and now - (n.changed_at or 0.0) >= UNOPENED_AFTER_S",
        TC,
    ),
    (
        "us: the newest unopened comes first",
        DR,
        "            key=lambda n: (n.changed_at or 0.0, n.path),",
        "            key=lambda n: (-(n.changed_at or 0.0), n.path),",
        TC,
    ),
    (
        "us: too many unopened are listed",
        DR,
        "for n in idle[:USAGE_UNOPENED]",
        "for n in idle[:USAGE_UNOPENED + 5]",
        TC,
    ),
    (
        "us: the index size is always said",
        DR,
        "        if used >= shown * INDEX_NEARLY_FULL:",
        "        if True:",
        TC,
    ),
    (
        "us: exactly the share is not enough",
        DR,
        "        if used >= shown * INDEX_NEARLY_FULL:",
        "        if used > shown * INDEX_NEARLY_FULL:",
        TC,
    ),
    (
        "us: a cut-off index is not said to be cut off",
        DR,
        '            full = " The rest is cut off; shorten it." if used > shown else ""',
        '            full = ""',
        TC,
    ),
    (
        "us: not fenced as data",
        DR,
        "        return f\"\\n\\n{head}\\n{fenced('note_use', chr(10).join(lines))}\"",
        '        return f"\\n\\n{head}\\n{chr(10).join(lines)}"',
        TC,
    ),
    (
        "us: a failure breaks the digest",
        DR,
        '        except Exception:\n            log.warning("could not work out how the notes have been used", exc_info=True)',
        '        except KeyError:\n            log.warning("could not work out how the notes have been used", exc_info=True)',
        TC,
    ),
    # ---- eval checks about memory ---------------------------------------------------------
    # ---- 关于记忆的评测检查 ----
    (
        "ck size: nothing found passes",
        CK,
        '    if not found:\n        return False, f"no file matches {check.path}"\n    largest = 0',
        "    if False:\n        return False, 'x'\n    largest = 0",
        TK,
    ),
    (
        "ck size: twice the size passes",
        CK,
        "        if tokens > check.tokens:",
        "        if tokens > check.tokens * 2:",
        TK,
    ),
    (
        "ck size: exactly the size fails",
        CK,
        "        if tokens > check.tokens:",
        "        if tokens >= check.tokens:",
        TK,
    ),
    (
        "ck opened: never opened passes",
        CK,
        '    if never:\n        return False, "never opened "',
        '    if False:\n        return False, "never opened "',
        TK,
    ),
    (
        "ck opened: no database passes",
        CK,
        '    if not database.is_file():\n        return False, "there is no database',
        '    if not database.is_file():\n        return True, "there is no database',
        TK,
    ),
    (
        "ck opened: looks under the wrong path",
        CK,
        'int(counts.get(f"/memories/{rel}", 0)) < 1',
        "int(counts.get(rel, 0)) < 1",
        TK,
    ),
    (
        "ck opened: no look is enough",
        CK,
        'int(counts.get(f"/memories/{rel}", 0)) < 1',
        'int(counts.get(f"/memories/{rel}", 0)) < 0',
        TK,
    ),
]
