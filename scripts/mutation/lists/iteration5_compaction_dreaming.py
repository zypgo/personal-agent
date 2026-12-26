"""Mutations for iteration 5: compaction, `search_history`, dreaming, the dream budget cap and memory undo.

Run: uv run python scripts/mutation/run.py scripts/mutation/lists/iteration5_compaction_dreaming.py
Format and meaning: scripts/mutation/run.py.

迭代 5 的变异：压缩、`search_history`、做梦、做梦的预算上限和记忆撤销。

运行：uv run python scripts/mutation/run.py scripts/mutation/lists/iteration5_compaction_dreaming.py
格式和含义：scripts/mutation/run.py。
"""

# ruff: noqa

DR = "src/personal_agent/harness/dreaming.py"
CP = "src/personal_agent/harness/compaction.py"
TK = "src/personal_agent/core/tokens.py"
SE = "src/personal_agent/core/sessions.py"
TR = "src/personal_agent/core/transcript.py"
HI = "src/personal_agent/tools/history.py"
DB = "src/personal_agent/db.py"
RU = "src/personal_agent/harness/runner.py"
BU = "src/personal_agent/core/budget.py"
WO = "src/personal_agent/core/worker.py"
DA = "src/personal_agent/daemon.py"
ME = "src/personal_agent/memory/store.py"
CM = "src/personal_agent/commands/dream.py"

TD = ["tests/test_dreaming.py"]
TDR = ["tests/test_dream_approval_recovery.py", "tests/test_dream_conflicts.py"]
TB = ["tests/test_dreaming.py", "tests/test_budget.py"]
TC = ["tests/test_compaction.py", "tests/test_sessions.py"]
TCF = [*TC, "tests/test_compaction_failures.py"]
TS = ["tests/test_search_history.py", "tests/test_transcript.py", "tests/test_db.py"]
TH = ["tests/test_dreaming.py", "tests/test_harness.py"]
TM = ["tests/test_dreaming.py", "tests/test_memory_store.py"]

# A single replacement must remove both checks. Leaving either one in place
# would still protect a conversation already paused for approval.
# 入口和快照复核都检查待审批调用。只改其中一处，已经暂停的对话仍然不会被压缩。
SUSPENSION_CHECKS = """\
            if self._waiting(key) or app.approvals.suspended_call_ids(key):
                return None
            last = store.last_id(key)
            epoch, previous, rows = store.projection(key)
        costs = [item_tokens(row.item) for row in rows]
        before = _summary_cost(previous) + sum(costs)
        if not self._wanted(before, len(rows)):
            return None
        cut = plan_cut(
            [(row.id, row.item) for row in rows],
            cfg.keep_recent_tokens,
            max_items=app.config.agent.history_items // 2,
            costs=costs,
            run_ids=[row.run_id for row in rows],
        )
        if cut is None:
            return None
        cut = store.turn_start(key, rows, cut)
        if cut == 0 or sum(costs[:cut]) < max(1_000, before * MIN_GAIN):
            return None
        through = rows[cut - 1].id
        conversation = redact(
            render_conversation(
                [r.item for r in rows[:cut]],
                result_chars=cfg.result_chars,
                max_chars=cfg.input_max_chars,
            )
        )

        def current() -> bool:
            if authorize is not None:
                authorize()
            store.require_generation(key, bound)
            return (
                store.last_id(key) == last
                and store.epoch(key) == epoch
                and store.has_item(key, through)
                and not app.approvals.suspended_call_ids(key)"""

M = [
    # ---- dreaming: when ------------------------------------------------------------------
    # ---- 做梦：什么时候 ----
    (
        "dr tick: the hour itself is too early",
        DR,
        "if (local.hour, local.minute) >= (hour, minute) and app.db.kv_get(LAST_DAY) != day:",
        "if (local.hour, local.minute) > (hour, minute) and app.db.kv_get(LAST_DAY) != day:",
        TD,
    ),
    (
        "dr tick: minutes ignored",
        DR,
        "if (local.hour, local.minute) >= (hour, minute) and app.db.kv_get(LAST_DAY) != day:",
        "if local.hour >= hour and app.db.kv_get(LAST_DAY) != day:",
        TD,
    ),
    (
        "dr tick: every tick",
        DR,
        "if (local.hour, local.minute) >= (hour, minute) and app.db.kv_get(LAST_DAY) != day:",
        "if (local.hour, local.minute) >= (hour, minute):",
        TD,
    ),
    ("dr tick: day never marked", DR, "app.db.kv_set(LAST_DAY, day, now=now)", "pass", TD),
    (
        "dr tick: pause ignored",
        DR,
        "            if self.paused():\n                return None\n            return self.enqueue(day=day)",
        "            return self.enqueue(day=day)",
        TD,
    ),
    (
        "dr tick: switch ignored",
        DR,
        "        if not cfg.enabled:\n            return None\n        now = app.clock.now()",
        "        now = app.clock.now()",
        TD,
    ),
    (
        "dr tick: utc not local",
        DR,
        "to_local(now, app.tz)",
        "to_local(now, __import__('datetime').timezone.utc)",
        TD,
    ),
    (
        "dr enqueue: minimum is strict",
        DR,
        "if not force and self.new_items() < cfg.min_new_items:",
        "if not force and self.new_items() <= cfg.min_new_items:",
        TD,
    ),
    (
        "dr enqueue: duplicate reported as new",
        DR,
        "        if added.duplicate:\n            return None\n        app.db.kv_set(LAST_QUEUED",
        "        app.db.kv_set(LAST_QUEUED",
        TD,
    ),
    (
        "dr enqueue: no digest not handled",
        DR,
        "        if digest is None:\n            return None\n        now = app.clock.now()\n",
        "        now = app.clock.now()\n",
        TD,
    ),
    (
        "dr enqueue: day key never used",
        DR,
        'key = f"dream:{day}" if day else f"dream:manual:{int(now)}"',
        'key = f"dream:manual:{int(now)}"',
        TD,
    ),
    (
        "dr paused: never",
        DR,
        'return float(self.app.db.kv_get(PAUSED_UNTIL, "0") or 0) > self.app.clock.now()',
        "return False",
        TD,
    ),
    # ---- dreaming: what is read ---------------------------------------------------------
    # ---- 做梦：读什么 ----
    (
        "dr new_items: cursor row counted",
        DR,
        'WHERE kind = \'item\' AND id > ? AND session_key != ?""",',
        'WHERE kind = \'item\' AND id >= ? AND session_key != ?""",',
        TD,
    ),
    (
        "dr new_items: own session counted",
        DR,
        'AND session_key != ?""",\n                (start, DREAM_KEY),',
        'AND ? != \'\'""",\n                (start, DREAM_KEY),',
        TD,
    ),
    (
        "dr digest: own session read",
        DR,
        "AND session_key != ? ORDER BY id LIMIT ?",
        "AND ? != '' ORDER BY id LIMIT ?",
        TD,
    ),
    (
        "dr digest: never stops",
        DR,
        "if items and size + len(line) > cfg.max_digest_chars:",
        "if False:",
        TD,
    ),
    ("dr digest: size not counted", DR, "size += len(line) + 1", "size += 0", TD),
    (
        "dr digest: no owner title",
        DR,
        'title = "the conversation with the owner" if key == "main" else key',
        "title = key",
        TD,
    ),
    (
        "dr digest: hidden items do not move the point",
        DR,
        'if line is None:\n                    last = row["id"]\n                    continue',
        "if line is None:\n                    continue",
        TD,
    ),
    (
        "dr digest: from is zero",
        DR,
        "            start,\n            last,\n            items,",
        "            0,\n            last,\n            items,",
        TD,
    ),
    (
        "dr digest: not fenced",
        DR,
        "{fenced('session_log', chr(10).join(parts))}",
        "{chr(10).join(parts)}",
        TD,
    ),
    (
        "dr digest: results not marked",
        DR,
        '    return wrap_untrusted(text, "tool result")',
        "    return text",
        TD,
    ),
    (
        "dr digest: empty digest allowed",
        DR,
        "        if not items:\n            return None\n        parts = []",
        "        parts = []",
        TD,
    ),
    # ---- dreaming: after ----------------------------------------------------------------
    # ---- 做梦：之后 ----
    (
        "dr finished: completed only",
        DR,
        'if status not in ("completed", "silent"):',
        'if status not in ("completed",):',
        TD,
    ),
    (
        "dr finished: silent only",
        DR,
        'if status not in ("completed", "silent"):',
        'if status not in ("silent",):',
        TD,
    ),
    (
        "dr finished: cursor may go back",
        DR,
        "app.db.kv_set(CURSOR, str(max(self.cursor(), to_id)), now=app.clock.now())",
        "app.db.kv_set(CURSOR, str(to_id), now=app.clock.now())",
        TD,
    ),
    (
        "dr finished: no review",
        DR,
        "reverted = self.review(run_id)",
        "reverted = False",
        TD,
    ),
    (
        "dr finished: revert not counted",
        DR,
        "        if reverted:\n            self._failed(",
        "        if False:\n            self._failed(",
        TD,
    ),
    (
        "dr gave_up: nothing",
        DR,
        'self._failed("the pass kept failing and was dropped")',
        "pass",
        TD,
    ),
    (
        "dr is_dream: any system event",
        DR,
        'return event.kind == Kind.SYSTEM and event.payload.get("name") == "dream"',
        "return event.kind == Kind.SYSTEM",
        TD,
    ),
    (
        "dr is_dream: any event named dream",
        DR,
        'return event.kind == Kind.SYSTEM and event.payload.get("name") == "dream"',
        'return event.payload.get("name") == "dream"',
        TD,
    ),
    # ---- dreaming: review ---------------------------------------------------------------
    # ---- 做梦：审阅 ----
    (
        "dr review: limit is inclusive",
        DR,
        "too_many = deleted > cfg.max_deleted_files",
        "too_many = deleted >= cfg.max_deleted_files",
        TD,
    ),
    (
        "dr review: share needs more than five",
        DR,
        "before >= MIN_FILES_FOR_SHARE and deleted > before * cfg.max_deleted_share",
        "before > MIN_FILES_FOR_SHARE and deleted > before * cfg.max_deleted_share",
        TD,
    ),
    (
        "dr review: share is inclusive",
        DR,
        "before >= MIN_FILES_FOR_SHARE and deleted > before * cfg.max_deleted_share",
        "before >= MIN_FILES_FOR_SHARE and deleted >= before * cfg.max_deleted_share",
        TD,
    ),
    (
        "dr review: creations ignored",
        DR,
        "before = app.memory.file_count() + deleted - created",
        "before = app.memory.file_count() + deleted",
        TD,
    ),
    (
        "dr review: creations added",
        DR,
        "before = app.memory.file_count() + deleted - created",
        "before = app.memory.file_count() + deleted + created",
        TD,
    ),
    # `_complete` also calls revert_run (for a pass that failed without tripping the review), and it comes
    # first in the file: the anchor names the line after, so it is the review's own revert that is removed.
    # `_complete` 也会调用 revert_run（用于一次失败了、但没有触发审阅的整理），而且它在文件里排在前
    # 面：锚点指明的是后面那一行，所以被去掉的是审阅自己的那个 revert。
    (
        "dr review: no revert",
        DR,
        "        self._undo(run_id)\n        app.outbox.enqueue(",
        "        pass\n        app.outbox.enqueue(",
        TD,
    ),
    (
        "dr complete: a failed pass keeps its edits",
        DR,
        '            if not reverted:\n                self._undo(run_id)\n            self._failed("it did not finish")',
        '            if not reverted:\n                pass\n            self._failed("it did not finish")',
        TDR,
    ),
    (
        "dr review: says nothing was reverted",
        DR,
        "        return True\n\n    def _failed",
        "        return False\n\n    def _failed",
        TD,
    ),
    ("dr failed: pause one early", DR, "if count < MAX_FAILURES:", "if count <= MAX_FAILURES:", TD),
    ("dr failed: pause is a second", DR, "repr(now + PAUSE_S)", "repr(now + 1)", TD),
    (
        "dr failed: count kept after pause",
        DR,
        '        app.db.kv_set(FAILURES, "0", now=now)\n        app.outbox.enqueue(',
        "        app.outbox.enqueue(",
        TD,
    ),
    # ---- runner and friends --------------------------------------------------------------
    # ---- 运行器和相关部分 ----
    (
        "ru dream: no cost cap",
        RU,
        "            ctx.cost_cap_usd = app.config.dreaming.max_cost_usd",
        "            pass",
        TB,
    ),
    (
        "ru dream: no bookkeeping",
        RU,
        "            dreamer.finished(batch, outcome)",
        "            pass",
        TD,
    ),
    (
        "ru dream: cap not enforced",
        RU,
        "self.app.budget.check_run(ctx.run_id, ctx.cost_cap_usd)",
        "self.app.budget.check_run(ctx.run_id)",
        TD,
    ),
    (
        "ru dream: owner told about it",
        RU,
        '                if ctx.profile == "dream"\n                else app.outbox.enqueue(',
        "                if False\n                else app.outbox.enqueue(",
        TD,
    ),
    (
        "ru dream: scheduled profile",
        RU,
        '                return "dream"',
        '                return "scheduled"',
        TH,
    ),
    (
        "ru compaction: never",
        RU,
        "done = await Compactor(app).compact(\n"
        "                key, run_id, authorize=ctx.require_authorized, generation=ctx.session_generation\n"
        "            )",
        "done = None",
        ["tests/test_compaction.py"],
    ),
    (
        "bu check_run: cap may lift",
        BU,
        "cap = self.cfg.per_run_usd if limit is None else min(limit, self.cfg.per_run_usd)",
        "cap = self.cfg.per_run_usd if limit is None else limit",
        TB,
    ),
    (
        "bu check_run: cap ignored",
        BU,
        "cap = self.cfg.per_run_usd if limit is None else min(limit, self.cfg.per_run_usd)",
        "cap = self.cfg.per_run_usd",
        TB,
    ),
    (
        "wo dead dream: nothing counted",
        WO,
        "                Dreamer(app).gave_up()  # tidying memory is not worth a message until it goes on",
        "                pass",
        TD,
    ),
    (
        "da tick: dreamer never ticks",
        DA,
        "if dreamer.tick() is not None:",
        "if False:",
        TD,
    ),
    (
        "me revert: oldest first",
        ME,
        "for row in reversed(changes):",
        "for row in changes:",
        TM,
    ),
    (
        "me revert: deletions stay",
        ME,
        'elif action in ("update", "delete") and old is not None:',
        'elif action in ("update",) and old is not None:',
        TM,
    ),
    (
        "me changes: newest first",
        ME,
        '"SELECT * FROM memory_versions WHERE run_id = ? ORDER BY id"',
        '"SELECT * FROM memory_versions WHERE run_id = ? ORDER BY id DESC"',
        TM,
    ),
    (
        "cm run: not forced",
        CM,
        "if dreamer.enqueue(force=True) is None:",
        "if dreamer.enqueue() is None:",
        TD,
    ),
    (
        "cm run: error exits zero",
        CM,
        '            fail("Error:", result.failure.user_hint or result.failure.summary)',
        '            say("Error: " + (result.failure.user_hint or result.failure.summary))',
        TD,
    ),
    # ---- compaction ----------------------------------------------------------------------
    (
        "cp tokens: cjk not wide",
        TK,
        "    return wide + (len(text) - wide + 3) // 4",
        "    return (len(text) + 3) // 4",
        TC,
    ),
    (
        "cp tokens: pictures free",
        TK,
        "images * IMAGE_TOKENS",
        "images * 0",
        TC,
    ),
    (
        "cp cut: no item cap",
        CP,
        "floor = 0 if max_items is None else max(0, count - max_items)",
        "floor = 0",
        TC,
    ),
    (
        "cp cut: strict keep",
        CP,
        "        if kept >= keep_tokens:\n            break",
        "        if kept > keep_tokens:\n            break",
        TC,
    ),
    (
        "cp cut: no fallback",
        CP,
        "cut = next((i for i in range(start - 1, -1, -1) if is_user_message(items[i][1])), None)",
        "cut = None",
        TC,
    ),
    (
        "cp cut: zero allowed",
        CP,
        "return cut if cut else None  # None and 0 both mean there is no earlier part to summarise",
        "return cut",
        TC,
    ),
    (
        "cp render: assistant text lost",
        CP,
        'if kind in ("input_text", "output_text", "text"):',
        'if kind in ("input_text", "text"):',
        TC,
    ),
    (
        "cp render: picture not noted",
        CP,
        '            parts.append("[a picture]")',
        '            parts.append("")',
        TC,
    ),
    (
        "cp render: no cut marker",
        CP,
        'return text[:limit].rstrip() + f" [... {len(text) - limit} more characters]"',
        "return text[:limit]",
        TC,
    ),
    (
        "cp render: arguments uncut",
        CP,
        'arguments = _cut(str(item.get("arguments", "")), args_chars)',
        'arguments = str(item.get("arguments", ""))',
        TC,
    ),
    ("cp render: result uncut", CP, "shown = _cut(text, result_chars)", "shown = text", TC),
    (
        "cp render: result cap not bounded",
        CP,
        "limit = min(results, result_chars)",
        "limit = results",
        TC,
    ),
    (
        "cp render: never tightens",
        CP,
        "        if len(text) <= max_chars:\n            return text",
        "        if True:\n            return text",
        TC,
    ),
    (
        "cp render: middle too large",
        CP,
        "head, tail = int(max_chars * 0.3), int(max_chars * 0.65)",
        "head, tail = int(max_chars * 0.6), int(max_chars * 0.6)",
        TC,
    ),
    (
        "cp summarizer: same room twice",
        CP,
        "for allowance in (self.cfg.summary_max_tokens, self.cfg.summary_max_tokens * 2):",
        "for allowance in (self.cfg.summary_max_tokens, self.cfg.summary_max_tokens):",
        TC,
    ),
    (
        "cp summarizer: cut off accepted",
        CP,
        "            if text and not cut_off:",
        "            if text:",
        TC,
    ),
    (
        "cp summarizer: cut off not seen",
        CP,
        "cut_off = usage.output_tokens >= allowance",
        "cut_off = False",
        TC,
    ),
    (
        "cp summarizer: high effort",
        CP,
        'reasoning=Reasoning(effort="low"),',
        'reasoning=Reasoning(effort="high"),',
        TC,
    ),
    ("cp summarizer: keeps include", CP, "                response_include=None,\n", "", TC),
    (
        "cp summarizer: main model",
        CP,
        "name = self.cfg.model or self.model.fast",
        "name = self.cfg.model or self.model.main",
        TC,
    ),
    (
        "cp summarizer: previous not fenced",
        CP,
        'parts.append(fenced("previous_summary", previous))',
        "parts.append(previous)",
        TC,
    ),
    (
        "cp summarizer: conversation not fenced",
        CP,
        'parts.append(fenced("conversation", conversation))',
        "parts.append(conversation)",
        TC,
    ),
    (
        "cp summarizer: never returns early",
        CP,
        "            if text and not cut_off:\n                return dataclasses.replace(accounting.spent, text=text)",
        "            if False:\n                return dataclasses.replace(accounting.spent, text=text)",
        TC,
    ),
    ("cp clean: credentials stay", CP, "return redact(text.strip())", "return text.strip()", TC),
    (
        "cp waiting: never",
        CP,
        "float(until) > self.app.clock.now()",
        "False",
        TC,
    ),
    (
        "cp later: no wait",
        CP,
        "retry = now + self.app.config.context.retry_after_s",
        "retry = now",
        TC,
    ),
    (
        "cp wanted: crowding ignored",
        CP,
        "count >= cfg.agent.history_items * CROWDED",
        "False",
        TC,
    ),
    (
        "cp wanted: crowding strict",
        CP,
        "count >= cfg.agent.history_items * CROWDED",
        "count > cfg.agent.history_items * CROWDED",
        TC,
    ),
    (
        "cp wanted: tokens ignored",
        CP,
        "tokens >= cfg.context.compact_at_tokens",
        "False",
        TC,
    ),
    (
        "cp wanted: summary not counted",
        CP,
        "if not self._wanted(before, len(rows)):",
        "if not self._wanted(sum(costs), len(rows)):",
        TC,
    ),
    (
        "cp compact: cooldown ignored",
        CP,
        "if self._waiting(key) or app.approvals.suspended_call_ids(key):",
        "if app.approvals.suspended_call_ids(key):",
        TC,
    ),
    (
        "cp compact: switch ignored",
        CP,
        "if not cfg.compact:",
        "if False:",
        TC,
    ),
    (
        "cp compact: suspended calls ignored",
        CP,
        SUSPENSION_CHECKS,
        SUSPENSION_CHECKS.replace("app.approvals.suspended_call_ids(key)", "False"),
        TC + ["tests/test_v4_webkit_sessions.py"],
    ),
    (
        "cp compact: item cap dropped",
        CP,
        "max_items=app.config.agent.history_items // 2,",
        "max_items=None,",
        TC,
    ),
    (
        "cp compact: tiny gains taken",
        CP,
        "if cut == 0 or sum(costs[:cut]) < max(1_000, before * MIN_GAIN):",
        "if cut == 0:",
        TC,
    ),
    (
        "cp compact: spent budget not respected",
        CP,
        "                    app.budget.check_run(run_id)",
        "                    try:\n"
        "                        app.budget.check_run(run_id)\n"
        "                    except BudgetExceeded:\n"
        "                        pass",
        TCF,
    ),
    (
        "cp compact: budget unchecked",
        CP,
        "                    app.budget.check_run(run_id)",
        "                    pass",
        TCF,
    ),
    (
        "cp compact: conversation not redacted",
        CP,
        "        conversation = redact(\n            render_conversation(",
        "        conversation = (\n            render_conversation(",
        TC,
    ),
    (
        "cp compact: rejected cost lost",
        CP,
        "charge(exc.spent)",
        "pass",
        TC,
    ),
    (
        "cp compact: an accounted summary is charged twice",
        CP,
        "        accounted = isinstance(app.summarizer, LLMSummarizer)",
        "        accounted = False",
        TCF,
    ),
    (
        "cp compact: an accounted summary is not charged at all",
        CP,
        "        accounted = isinstance(app.summarizer, LLMSummarizer)",
        "        accounted = True",
        TCF,
    ),
    (
        "cp compact: failure not remembered",
        CP,
        'log.warning("compaction failed: %s", type(exc).__name__)\n                    self._try_later(key, bound)',
        'log.warning("compaction failed: %s", type(exc).__name__)',
        TC,
    ),
    (
        "cp compact: unusable not remembered",
        CP,
        'log.warning("compaction gave no usable summary")\n                self._try_later(key, bound)',
        'log.warning("compaction gave no usable summary")',
        TC,
    ),
    (
        "cp compact: cost not charged",
        CP,
        "if not accounted:\n            charge(summary)",
        "if not accounted:\n            pass",
        TC,
    ),
    (
        "cp compact: tiny summary accepted",
        CP,
        "        if len(text) < MIN_SUMMARY_CHARS:",
        "        if False:",
        TC,
    ),
    (
        "cp compact: exception text logged",
        CP,
        'log.warning("compaction failed: %s", type(exc).__name__)',
        'log.warning("compaction failed: %s", exc)',
        TC,
    ),
    (
        "cp compact: covers one too many",
        CP,
        "through = rows[cut - 1].id",
        "through = rows[cut].id",
        TC,
    ),
    (
        "cp compact: previous not counted",
        CP,
        "before = _summary_cost(previous) + sum(costs)\n        if not self._wanted(before, len(rows)):",
        "before = sum(costs)\n        if not self._wanted(_summary_cost(previous) + before, len(rows)):",
        TC,
    ),
    (
        "cp compact: no cut accepted",
        CP,
        "if cut is None:\n            return None\n        cut = store.turn_start(key, rows, cut)",
        "cut = len(rows) if cut is None else store.turn_start(key, rows, cut)",
        TC,
    ),
    (
        "se summary: not fenced",
        SE,
        '"content": f"{SUMMARY_NOTE}\\n{fenced(\'conversation_summary\', summary)}",',
        '"content": f"{SUMMARY_NOTE}\\n{summary}",',
        TC,
    ),
    (
        "se blank: summary ignored",
        SE,
        "return not self._visible_rows(key) and self._bounds(key)[1] is None",
        "return not self._visible_rows(key)",
        TC + ["tests/test_fresh_sessions.py"],
    ),
    # ---- search_history ------------------------------------------------------------------
    (
        "tr terms: duplicates kept",
        TR,
        "if text and text.lower() not in (t.lower() for t in terms):",
        "if text:",
        TS,
    ),
    ("tr terms: no count cap", TR, "return terms[:MAX_TERMS]", "return terms", TS),
    ("tr terms: no length cap", TR, "text = text[:MAX_TERM_CHARS]", "text = text", TS),
    (
        "tr snippet: not around the match",
        TR,
        "at = min((i for t in terms if (i := lower.find(t.lower())) >= 0), default=0)",
        "at = 0",
        TS,
    ),
    (
        "tr search: short words go to the index",
        TR,
        "if self._indexed() and all(len(t) >= INDEXED_MIN_CHARS for t in terms):",
        "if self._indexed():",
        TS,
    ),
    (
        "tr search: no any-word fallback",
        TR,
        "            if not rows and len(terms) > 1:",
        "            if False:",
        TS,
    ),
    (
        "tr search: not ranked",
        TR,
        "ORDER BY bm25(transcript_fts), t.id DESC LIMIT ?",
        "ORDER BY t.id DESC LIMIT ?",
        TS,
    ),
    (
        "tr search: quotes not escaped",
        TR,
        "return '\"' + term.replace('\"', '\"\"') + '\"'",
        "return '\"' + term + '\"'",
        TS,
    ),
    (
        "tr search: wildcards not escaped",
        TR,
        'return "%" + term.replace("\\\\", "\\\\\\\\").replace("%", "\\\\%").replace("_", "\\\\_") + "%"',
        'return "%" + term + "%"',
        TS,
    ),
    ("tr search: every kind", TR, "where = \"t.kind = 'message'\"", 'where = "1 = 1"', TS),
    ("tr search: direction ignored", TR, "        if direction:\n", "        if False:\n", TS),
    ("tr search: age ignored", TR, "        if since is not None:\n", "        if False:\n", TS),
    (
        "tr around: any kind in the middle",
        TR,
        "\"SELECT * FROM transcript WHERE id = ? AND kind = 'message'\"",
        '"SELECT * FROM transcript WHERE id = ?"',
        TS,
    ),
    (
        "tr around: any kind before",
        TR,
        "\"SELECT * FROM transcript WHERE id < ? AND kind = 'message' ORDER BY id DESC LIMIT ?\"",
        '"SELECT * FROM transcript WHERE id < ? ORDER BY id DESC LIMIT ?"',
        TS,
    ),
    (
        "tr around: any kind after",
        TR,
        "\"SELECT * FROM transcript WHERE id > ? AND kind = 'message' ORDER BY id LIMIT ?\"",
        '"SELECT * FROM transcript WHERE id > ? ORDER BY id LIMIT ?"',
        TS,
    ),
    (
        "hi tool: around not fenced",
        HI,
        '        return fenced("history", header + "\\n" + "\\n".join(lines))',
        '        return header + "\\n" + "\\n".join(lines)',
        TS,
    ),
    (
        "hi tool: results not fenced",
        HI,
        '    return fenced("history", header + "\\n" + "\\n".join(lines))\n\n\ndef _cut',
        '    return header + "\\n" + "\\n".join(lines)\n\n\ndef _cut',
        TS,
    ),
    ("hi tool: invisible text kept", HI, "clean = strip_invisible(text)", "clean = text", TS),
    (
        "hi tool: no dream",
        HI,
        "profiles=frozenset({FULL, SCHEDULED, DREAM})",
        "profiles=frozenset({FULL, SCHEDULED})",
        TS + ["tests/test_dreaming.py"],
    ),
    (
        "hi tool: untrusted too",
        HI,
        "profiles=frozenset({FULL, SCHEDULED, DREAM})",
        "profiles=frozenset({FULL, SCHEDULED, DREAM, 'untrusted'})",
        TS,
    ),
    ("hi tool: no result cap", HI, "limit=max(1, min(limit, MAX_RESULTS))", "limit=limit", TS),
    (
        "hi tool: newest first",
        HI,
        "hits, key=lambda h: (h.turn.at, h.turn.id)",
        "hits, key=lambda h: -h.turn.id",
        TS,
    ),
    (
        "hi tool: who ignored",
        HI,
        'direction = {"owner": IN, "me": OUT}.get(who)',
        "direction = None",
        TS,
    ),
    (
        "hi tool: blank query accepted",
        HI,
        "if query is None or not query.strip():",
        "if query is None:",
        TS,
    ),
    (
        "hi tool: everyone is the owner",
        HI,
        'who = "owner" if turn.direction == IN else "you"',
        'who = "owner"',
        TS,
    ),
    ("db index: not trigram", DB, "tokenize='trigram'", "tokenize='unicode61'", TS),
    (
        "db index: not backfilled",
        DB,
        "    conn.execute(\"INSERT INTO transcript_fts(transcript_fts) VALUES ('rebuild')\")",
        '    conn.execute("SELECT 1")',
        TS,
    ),
    # The same INSERT line is in the insert trigger and, after the 'delete' line, in the update trigger.
    # 同样的 INSERT 那一行，在插入触发器里有，在 'delete' 那一行之后，更新触发器里也有。
    (
        "db index: new rows not indexed",
        DB,
        "AFTER INSERT ON transcript BEGIN\n             INSERT INTO transcript_fts(rowid, text) VALUES (new.id, new.text);",
        "AFTER INSERT ON transcript BEGIN\n             SELECT 1;",
        TS,
    ),
    (
        "db index: edited rows not re-indexed",
        DB,
        "VALUES ('delete', old.id, old.text);\n             INSERT INTO transcript_fts(rowid, text) VALUES (new.id, new.text);",
        "VALUES ('delete', old.id, old.text);\n             SELECT 1;",
        TS,
    ),
]
