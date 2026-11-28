"""Mutations for 0.12.0: what the prompt cache is given, what it is told, and what is written down.

Run: uv run python scripts/mutation/run.py scripts/mutation/lists/v0120_prompt_cache.py
Format and meaning: scripts/mutation/run.py.

Every entry breaks one line of one of these, and the listed tests must then fail:

- `price:` what a write into the cache costs (1.25x for 30 minutes, 2.5x for 12 hours, never more
  12-hour tokens than were written) and what "no cache at all" would have cost;
- `model:` which models are asked to take breakpoints (gpt-5.6 and later, not the older ones, not a
  name that is not OpenAI's);
- `layout:` classic or layered, how the two layers are built (rules for the configured lifetime,
  notes for 30 minutes, nothing empty, breakpoints explicit, in front of the conversation, no
  separate instructions) and which refusal falls back to one block;
- `watch:` how a request is judged against the one before it (the tolerance, expiry, a different
  model, the first thing that differs in the order the prompt is laid out, a summary or a slide as
  the reason, small requests left alone, a cleared conversation starting again);
- `view:` the notes a conversation was shown stay the same until taking them again is free (a
  summary, a quiet half hour, hours), and what changed since is said once;
- `run:` what the harness does with all of it (the 12-hour part of the usage, the lifetime for the
  nightly pass, a refused breakpoint remembered and answered with one block, a fixed order of
  tools, the watch told about a summary or a new conversation, the source of each call written);
- `report:` what `pa cache report` counts.

Names start with the area.

0.12.0 的提示词缓存：给了缓存什么、告诉了它什么、记下了什么。每一条改坏一行，列出的测试必须因此失败。
定价（写入的倍率、没有缓存时的花费）、哪些型号被要求接受断点、两层怎么搭、哪种拒绝会退回一整块、一次请求
怎么对照上一次来判断、冻结的笔记什么时候重新取、harness 怎么处理这一切，以及报告数什么。
"""

# ruff: noqa

PRICING = "src/personal_agent/harness/pricing.py"
ENDPOINTS = "src/personal_agent/harness/endpoints.py"
LAYERS = "src/personal_agent/harness/layers.py"
WATCH = "src/personal_agent/harness/cachewatch.py"
VIEW = "src/personal_agent/harness/memoryview.py"
RUNNER = "src/personal_agent/harness/runner.py"
REPORT = "src/personal_agent/core/cachereport.py"
DB = "src/personal_agent/db.py"
GUARD = "src/personal_agent/tools/guard.py"
COMPACTION = "src/personal_agent/harness/compaction.py"
WEB = "src/personal_agent/tools/web.py"

T_PRICE = ["tests/test_runs_pricing.py"]
T_LAYERS = ["tests/test_layers.py"]
T_WATCH = ["tests/test_cache_ledger.py"]
T_VIEW = ["tests/test_memoryview.py"]
T_RUN = ["tests/test_prefix_stability.py"]
T_REPORT = ["tests/test_cache_ledger.py", "tests/test_cli_cache.py"]

M = [
    # ---- what a write costs -------------------------------------------------------------------
    # ---- 写入花多少钱 ----
    (
        "price: a 12-hour write costs two and a half times the input price",
        PRICING,
        "WRITE_12H_MULTIPLIER = 2.5",
        "WRITE_12H_MULTIPLIER = 1.25",
        T_PRICE,
    ),
    (
        "price: a 30-minute write costs a quarter more than the input price",
        PRICING,
        "WRITE_30M_MULTIPLIER = 1.25",
        "WRITE_30M_MULTIPLIER = 1.0",
        T_PRICE,
    ),
    (
        "price: no more 12-hour tokens count than were written",
        PRICING,
        "long_lived = min(max(cache_write_12h_tokens, 0), written)",
        "long_lived = max(cache_write_12h_tokens, 0)",
        T_PRICE,
    ),
    (
        "price: what a request would cost without a cache counts every input token at the plain price",
        PRICING,
        "return cost_usd(\n        model, input_tokens=input_tokens, output_tokens=output_tokens, service_tier=service_tier\n    )\n\n\n# Speech",
        "return cost_usd(\n        model,\n        input_tokens=input_tokens,\n        output_tokens=output_tokens,\n        cached_tokens=input_tokens // 2,\n        service_tier=service_tier,\n    )\n\n\n# Speech",
        T_PRICE,
    ),
    # ---- which models are asked to take breakpoints ---------------------------------------------
    # ---- 哪些型号被要求接受断点 ----
    (
        "model: gpt-5.5 is older than the first model that takes breakpoints",
        ENDPOINTS,
        "FIRST_WITH_BREAKPOINTS = (5, 6)",
        "FIRST_WITH_BREAKPOINTS = (5, 5)",
        T_LAYERS,
    ),
    (
        "model: a name that is not OpenAI's is not assumed to take them",
        ENDPOINTS,
        "    if found is None:\n        return False",
        "    if found is None:\n        return True",
        T_LAYERS,
    ),
    (
        "model: the minor version counts (gpt-5.6 yes, gpt-5.5 no)",
        ENDPOINTS,
        "(int(found.group(1)), int(found.group(2) or 0)) >= FIRST_WITH_BREAKPOINTS",
        "(int(found.group(1)), 0) >= FIRST_WITH_BREAKPOINTS",
        T_LAYERS,
    ),
    # ---- how a request is laid out ---------------------------------------------------------------
    # ---- 一个请求怎么排布 ----
    (
        "layout: classic in the config is always classic",
        LAYERS,
        "    if wanted == CLASSIC or name in refused:",
        "    if name in refused:",
        T_LAYERS,
    ),
    (
        "layout: a model that has refused breakpoints is not asked again",
        LAYERS,
        "    if wanted == CLASSIC or name in refused:",
        "    if wanted == CLASSIC:",
        T_LAYERS,
    ),
    (
        "layout: auto layers only OpenAI's own Responses endpoint",
        LAYERS,
        "    native = isinstance(model, OpenAIResponsesModel) and shares_prompt_cache(model)",
        "    native = True",
        T_LAYERS,
    ),
    (
        "layout: auto needs a model that is known to take breakpoints",
        LAYERS,
        "    return LAYERED if native and breakpoints_supported(name) else CLASSIC",
        "    return LAYERED if native else CLASSIC",
        T_LAYERS,
    ),
    (
        "layout: the rules layer is kept as long as the config says",
        LAYERS,
        "    layers = [layer_message(prompt.static, ttl)]",
        "    layers = [layer_message(prompt.static, MEMORY_TTL)]",
        T_LAYERS,
    ),
    (
        "layout: the notes layer is kept 30 minutes whatever the rules are",
        LAYERS,
        "        layers.append(layer_message(prompt.memory, MEMORY_TTL))",
        "        layers.append(layer_message(prompt.memory, ttl))",
        T_LAYERS,
    ),
    (
        "layout: there is no second layer when there are no notes",
        LAYERS,
        "    if prompt.memory:\n        layers.append",
        "    if True:\n        layers.append",
        T_LAYERS,
    ),
    (
        "layout: a breakpoint is explicit",
        LAYERS,
        '"prompt_cache_breakpoint": {"mode": "explicit", "ttl": ttl}',
        '"prompt_cache_breakpoint": {"mode": "implicit", "ttl": ttl}',
        T_LAYERS,
    ),
    (
        "layout: only a bad request that names the breakpoint is a refusal of breakpoints",
        LAYERS,
        '    return getattr(error, "status_code", None) == 400 and "prompt_cache_breakpoint" in str(error)',
        '    return getattr(error, "status_code", None) == 400',
        T_LAYERS,
    ),
    (
        "layout: a layered request has no separate instructions",
        LAYERS,
        "            input=[*layered_items(self.prompt, self.ttl), *items], instructions=None",
        "            input=[*layered_items(self.prompt, self.ttl), *items],\n            instructions=data.model_data.instructions,",
        T_LAYERS + T_RUN,
    ),
    (
        "layout: the layers come before the conversation",
        LAYERS,
        "input=[*layered_items(self.prompt, self.ttl), *items], instructions=None",
        "input=[*items, *layered_items(self.prompt, self.ttl)], instructions=None",
        T_LAYERS + T_RUN,
    ),
    (
        "layout: a watch that breaks never stops the request",
        LAYERS,
        '        except Exception:\n            log.debug("could not fingerprint a request", exc_info=True)',
        '        except KeyError:\n            log.debug("could not fingerprint a request", exc_info=True)',
        T_LAYERS,
    ),
    # ---- how a request is judged against the one before it --------------------------------------
    # ---- 一次请求怎么对照上一次来判断 ----
    (
        "watch: a read a little short of the last request is still a hit",
        WATCH,
        "    if shortfall <= max(TOLERANCE_TOKENS, before.input_tokens // 20):",
        "    if shortfall <= 0:",
        T_WATCH,
    ),
    (
        "watch: a conversation that was quiet longer than the cache lives is idle",
        WATCH,
        "    if pending.at - before.at > LIFETIME_S:",
        "    if pending.at - before.at > LIFETIME_S * 1000:",
        T_WATCH,
    ),
    (
        "watch: a different model is named before anything else",
        WATCH,
        "    if before.model != pending.model:",
        "    if False:",
        T_WATCH,
    ),
    (
        "watch: a changed tool list is a tools miss",
        WATCH,
        "    if before.tools != now.tools:\n        return TOOLS",
        "    if before.tools != now.tools:\n        return INSTRUCTIONS",
        T_WATCH,
    ),
    (
        "watch: changed notes are a memory miss",
        WATCH,
        "    if before.memory != now.memory:\n        return MEMORY",
        "    if before.memory != now.memory:\n        return HISTORY",
        T_WATCH,
    ),
    (
        "watch: the oldest items sliding out is a window, a lost middle one is history",
        WATCH,
        "        return WINDOW if _slid(before.items, now.items) else HISTORY",
        "        return HISTORY",
        T_WATCH,
    ),
    (
        "watch: a summary is the reason when the history was rewritten on purpose",
        WATCH,
        "    if why in (HISTORY, WINDOW) and pending.cause:",
        "    if False:",
        T_WATCH,
    ),
    (
        "watch: requests too small to be cached are not judged",
        WATCH,
        "    if input_tokens < MIN_CACHEABLE and before.input_tokens < MIN_CACHEABLE:",
        "    if False:",
        T_WATCH,
    ),
    (
        "watch: a new conversation is compared with the last request of its kind",
        WATCH,
        "            if why in (TOOLS, INSTRUCTIONS, LAYOUT):\n                return why, 0",
        "            if False:\n                return why, 0",
        T_WATCH,
    ),
    (
        "watch: a cleared conversation starts from nothing",
        WATCH,
        "        self._sessions.pop(session, None)\n        self._causes.pop(session, None)",
        "        self._causes.pop(session, None)",
        T_WATCH,
    ),
    (
        "watch: an answered request becomes the reference of the next one",
        WATCH,
        "        self._sessions[pending.session] = baseline",
        "        pass",
        T_WATCH + T_RUN,
    ),
    # ---- the notes a conversation was shown ------------------------------------------------------
    # ---- 一段对话看到的笔记 ----
    (
        "view: with freezing on, a conversation keeps what it was shown",
        VIEW,
        "        if not freeze:\n            self.drop(session)",
        "        if True:\n            self.drop(session)",
        T_VIEW + T_RUN,
    ),
    (
        "view: a summary takes the notes again",
        VIEW,
        "            or stored.epoch != epoch",
        "            or False",
        T_VIEW,
    ),
    (
        "view: a conversation that went quiet takes the notes again",
        VIEW,
        "            or now - last_activity > LIFETIME_S",
        "            or False",
        T_VIEW,
    ),
    (
        "view: a conversation that never stops takes the notes again after hours",
        VIEW,
        "            or now - stored.at > MAX_AGE_S",
        "            or False",
        T_VIEW,
    ),
    (
        "view: a change that was told is not told again",
        VIEW,
        "        if token == stored.told:",
        "        if False:",
        T_VIEW,
    ),
    (
        "view: nothing is said when nothing changed",
        VIEW,
        "    if not bits:\n        return None",
        "    if False:\n        return None",
        T_VIEW,
    ),
    (
        "view: a task that is no longer open is named",
        VIEW,
        "    if closed := [name for name in before if name not in now]:",
        "    if False:",
        T_VIEW,
    ),
    (
        "view: a line is marked as told in the commit of the message that carries it",
        RUNNER,
        "            app.memory_views.told(key, view.token)",
        "            pass",
        T_RUN,
    ),
    # ---- what the harness does with it -----------------------------------------------------------
    # ---- harness 拿它做什么 ----
    (
        "run: the 12-hour part of what was written is taken from the provider's own usage",
        RUNNER,
        '        return max(0, int(split.get("ttl_12h_tokens") or 0))',
        "        return 0",
        T_RUN,
    ),
    (
        "run: the nightly pass keeps the rules 30 minutes, not 12 hours",
        RUNNER,
        '        ttl = "30m" if ctx.profile == "dream" else cfg.cache_ttl',
        "        ttl = cfg.cache_ttl",
        ["tests/test_dreaming.py"],
    ),
    (
        "run: a refusal of breakpoints is remembered for the process",
        RUNNER,
        "            app.cache_watch.refused.add(model_name)",
        "            pass",
        T_RUN,
    ),
    (
        "run: a refusal of breakpoints is answered with one block of instructions",
        RUNNER,
        "            layout.mode = CLASSIC\n",
        "            pass\n",
        T_RUN,
    ),
    (
        "run: only a run that has just started falls back after a refusal",
        RUNNER,
        "                or not layout.layered\n                or resuming\n",
        "                or not layout.layered\n",
        T_RUN,
    ),
    (
        "run: the tools of servers are ordered by where they come from",
        RUNNER,
        "key=lambda t: (t.source, t.name)",
        "key=lambda t: t.name",
        T_RUN,
    ),
    (
        "run: the built-in tools come first, in the order they were registered",
        RUNNER,
        "        return [*builtin, *others]",
        "        return [*others, *builtin]",
        T_RUN,
    ),
    (
        "run: a wake-up that starts a new conversation makes the watch forget the old one",
        RUNNER,
        "            app.cache_watch.forget(key)",
        "            pass",
        T_WATCH + T_RUN,
    ),
    (
        "run: a summary is told to the watch as the reason for the next request",
        RUNNER,
        "                app.cache_watch.rewrote(key, SUMMARY)",
        "                pass",
        ["tests/test_compaction.py"],
    ),
    (
        "run: the agent's own requests are written down as such",
        RUNNER,
        '            source="agent",',
        '            source="",',
        T_RUN,
    ),
    (
        "run: the review model's calls are written down as such",
        GUARD,
        '                source="guardian",',
        '                source="agent",',
        ["tests/test_guard.py", "tests/test_cache_ledger.py"],
    ),
    (
        "run: the summaries' calls are written down as such",
        COMPACTION,
        '            source="compaction",',
        '            source="agent",',
        ["tests/test_compaction.py", "tests/test_cache_ledger.py"],
    ),
    (
        "run: the searches' calls are written down as such",
        WEB,
        '            source="search",',
        '            source="agent",',
        ["tests/test_web_tools.py", "tests/test_cache_ledger.py"],
    ),
    # ---- what the report counts -------------------------------------------------------------------
    # ---- 报告数什么 ----
    (
        "report: the last moment of the period is in the period",
        REPORT,
        "WHERE at >= ? AND at <= ? ORDER BY at",
        "WHERE at >= ? AND at < ? ORDER BY at",
        T_REPORT,
    ),
    (
        "report: what the cache saved is measured against no cache at all",
        REPORT,
        '            if priced and row["input_tokens"]',
        "            if False",
        T_REPORT,
    ),
    (
        "report: a model that has no price claims no saving",
        REPORT,
        '            if priced and row["input_tokens"]',
        '            if row["input_tokens"]',
        T_REPORT,
    ),
    (
        "report: a request that read what it should is not a miss",
        REPORT,
        '            if row["miss"] is None:',
        "            if False:",
        T_REPORT,
    ),
    (
        "ledger: a request that read what it should has no miss written",
        DB,
        "ALTER TABLE usage_events ADD COLUMN miss TEXT;",
        "ALTER TABLE usage_events ADD COLUMN miss TEXT NOT NULL DEFAULT '';",
        T_REPORT + T_RUN,
    ),
]
