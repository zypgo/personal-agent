"""Mutations for 0.10.0: the model Qixu asks Codex for, results that are words, and the task board.

Run: uv run python scripts/mutation/run.py scripts/mutation/lists/v0100_dispatch_and_board.py
Format and meaning: scripts/mutation/run.py.

Every entry breaks one line of one of three things, and the listed tests must then fail:

- `model:` / `own setting:` / `only codex:` the model and effort Qixu names for the Codex tasks it
  dispatches, and nothing else: a person's own Codex, Cursor and Qixu's own executor are never
  given one, and `default` hands the choice back to Codex;
- `words:` a task's result may be plain text, so a lone "nothing changed" manifest is not sent as a
  result, and a step may carry no expected result at all (nothing is made up for it);
- `board:` the status card the chat turns into a task row carries the same "where it stands" as the
  Tasks page, and the other cards keep their task untouched.

Names start with the area.

0.10.0 里的三件事：栖序给 Codex 派活时指定的模型和推理强度（只此一处，别的一概不指定）；
结果可以只是文字；聊天里的任务面板和「任务」页说法一致。每一条改坏一行，列出的测试必须因此失败。
"""

# ruff: noqa

CODEX = "src/personal_agent/agent_adapters/codex.py"
HOST = "src/personal_agent/agent_adapters/host.py"
MODELS = "src/personal_agent/orchestration/models.py"
AGENTS_API = "src/personal_agent/channels/web/agents.py"
CLI = "src/personal_agent/commands/agents.py"
TOOLS_AGENTS = "src/personal_agent/tools/agents.py"
ASSISTANT = "src/personal_agent/assistant.py"

T_HOST = ["tests/test_v4_native_host.py"]
T_ACCEPTANCE = ["tests/test_agent_orchestration_http.py"]
T_TOOLS = ["tests/test_v4_agent_tools.py"]
T_BOARD = ["tests/test_threads.py"]

M = [
    # ---- the model and the effort for the tasks Qixu dispatches ------------------------------------
    # ---- Qixu 派发的任务所用的模型和强度 ----
    (
        "model: the model Qixu asks Codex for is gpt-6.2-sol",
        CODEX,
        'DISPATCH_MODEL = "gpt-6.2-sol"\n',
        'DISPATCH_MODEL = "gpt-5"\n',
        T_HOST,
    ),
    (
        "model: the effort Qixu asks Codex for is high",
        CODEX,
        'DISPATCH_EFFORT = "high"\n',
        'DISPATCH_EFFORT = "low"\n',
        T_HOST,
    ),
    (
        "model: the thread is started with the model",
        CODEX,
        '                    "sandbox": "workspace-write",\n'
        '                    **({"model": self.model} if self.model else {}),\n',
        '                    "sandbox": "workspace-write",\n',
        T_HOST,
    ),
    (
        "model: the turn is started with the model",
        CODEX,
        '                    "clientUserMessageId": request.run_id,\n'
        '                    **({"model": self.model} if self.model else {}),\n',
        '                    "clientUserMessageId": request.run_id,\n',
        T_HOST,
    ),
    (
        "model: the turn is started with the effort",
        CODEX,
        '**({"effort": self.effort} if self.effort else {}),',
        "**{},",
        T_HOST,
    ),
    (
        "model: a failed turn keeps the reason Codex gave",
        CODEX,
        'f" Codex said: {why.strip()[:500]}"',
        '""',
        T_HOST,
    ),
    # ---- who is given a model, and who is left alone ---------------------------------------------
    # ---- 谁被指定了模型，谁不管 ----
    (
        "own setting: no flag means the model Qixu chose",
        HOST,
        "    if value is None:\n        return ours\n    if value.lower() == OWN_SETTING:\n",
        "    if value is None:\n        return None\n    if value.lower() == OWN_SETTING:\n",
        T_HOST,
    ),
    (
        "own setting: the word default leaves the choice to Codex",
        HOST,
        "    if value.lower() == OWN_SETTING:\n        return None\n",
        "    if value.lower() == OWN_SETTING:\n        return ours\n",
        T_HOST,
    ),
    (
        "own setting: a name has to be a plain name",
        HOST,
        "    if _CHOICE.match(value) is None:\n",
        "    if False and _CHOICE.match(value) is None:\n",
        T_HOST,
    ),
    (
        "only codex: Cursor and Qixu's own executor are refused a model",
        HOST,
        '    if name != "codex" and (model is not None or effort is not None or tier is not None):\n',
        "    if False and (model is not None or effort is not None or tier is not None):\n",
        T_HOST,
    ),
    (
        "only codex: the command hands the flags to the provider",
        CLI,
        "native = provider_for(provider, executable, model=model, effort=effort, tier=tier)",
        "native = provider_for(provider, executable)",
        T_HOST,
    ),
    # ---- a result may be words ---------------------------------------------------------------------
    # ---- 结果可以只是文字 ----
    (
        "words: a lone manifest that says nothing changed is not sent as a result",
        HOST,
        "    return sealed if len(sealed) > 1 else []\n",
        "    return sealed\n",
        T_HOST,
    ),
    (
        "words: files that really changed still go back with the result",
        HOST,
        "    return sealed if len(sealed) > 1 else []\n",
        "    return []\n",
        T_HOST,
    ),
    (
        "words: what the Host records to send is only what is worth sending",
        HOST,
        'self.journal["artifact_paths"] = [str(path) for path in _worth_sending(artifacts)]',
        'self.journal["artifact_paths"] = [str(path) for path in artifacts]',
        T_HOST,
    ),
    (
        "words: the Host asks for a plain reply, and for files only when the job is about files (zh)",
        HOST,
        '"做完直接回复结果：简短，先说结论。只有任务本身是要文件时，才写文件。"\n',
        '"做完直接回复结果：简短，先说结论。"\n',
        T_HOST,
    ),
    (
        "words: the Host asks for a plain reply, and for files only when the job is about files (en)",
        HOST,
        '        else "When you\'re done, just reply with the result: short, the answer first. Only write "\n'
        '        "files if the task itself is about files."\n',
        '        else "When you\'re done, just reply with the result: short, the answer first."\n',
        T_HOST,
    ),
    (
        "brief: the expected result is only mentioned when there is one",
        HOST,
        "    if expected:\n        parts.append(",
        "    if True:\n        parts.append(",
        T_HOST,
    ),
    (
        "brief: an earlier step that handed in nothing is not listed",
        HOST,
        "    earlier = [(step, text) for step, text in earlier if text]\n",
        "",
        T_HOST,
    ),
    (
        "brief: files are only listed when there are some",
        HOST,
        "    if files:\n        parts.append(",
        "    if True:\n        parts.append(",
        T_HOST,
    ),
    (
        "brief: a job written in Chinese is briefed in Chinese",
        HOST,
        "    zh = _CJK.search(job) is not None\n",
        "    zh = False\n",
        T_HOST,
    ),
    (
        "brief: the guardian is shown the expected result with the job",
        HOST,
        '    return job + (f"\\nExpected: {expected}" if expected else "")\n',
        "    return job\n",
        T_HOST,
    ),
    (
        "words: a step may have no expected result, and the service makes none up",
        MODELS,
        'item.get("acceptance", ""), "expected result", 8_000, empty=True',
        'item.get("acceptance", ""), "expected result", 8_000, empty=False',
        T_ACCEPTANCE,
    ),
    (
        "words: a blank expected result from the page is stored as none",
        AGENTS_API,
        '            step["acceptance"] = step["acceptance"].strip()\n',
        "            pass\n",
        T_ACCEPTANCE,
    ),
    (
        "words: a blank expected result from the model is stored as none",
        TOOLS_AGENTS,
        '"acceptance": (step.get("acceptance") or "").strip(),',
        '"acceptance": (step.get("acceptance") or ""),',
        T_TOOLS,
    ),
    # ---- the task board in the chat says what the Tasks page says --------------------------------
    # ---- 聊天里的任务看板，说的和任务页说的一致 ----
    (
        "board: a status card carries the same 'where it stands' as the Tasks page",
        ASSISTANT,
        '"task": _with_progress(standing.get(task["id"], task), said),',
        '"task": _with_progress(task, said),',
        T_BOARD,
    ),
    (
        "board: the other cards keep their task as it was",
        ASSISTANT,
        "app.threads.decorate([dict(t) for t in agent_tasks])",
        "app.threads.decorate(agent_tasks)",
        T_BOARD,
    ),
]
