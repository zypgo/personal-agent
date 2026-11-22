"""Mutations for 0.9.4: Cursor running on your own computer.

Run: uv run python scripts/mutation/run.py scripts/mutation/lists/v094_cursor_host.py
Format and meaning: scripts/mutation/run.py.

Every entry breaks one line of one of two things. When something goes wrong before Cursor has
been given the task, the Host says so in plain words and calls it a failure (nothing ran, so it
can be tried again) instead of "unknown" (which blocks the Host until the owner has checked). And
when Cursor wants to run something, the page asks in plain words and tells Cursor exactly what was
chosen. The listed tests must then fail. Names start with the area (`kind:`, `words:`, `ask:`,
`answer:`).

0.9.4 的变异：Cursor 运行在你自己的电脑上。

运行：uv run python scripts/mutation/run.py scripts/mutation/lists/v094_cursor_host.py 格式和含义：
scripts/mutation/run.py。

每个条目都会破坏两件事之一里的一行。第一件：在 Cursor 拿到任务之前出了问题，Host 用平实的话说出来，
并把它算作失败（什么都没运行，所以可以再试一次），而不是“未知”（那会阻塞 Host，直到主人查过为止）。
第二件：当 Cursor 想运行点什么时，页面用平实的话询问，并把选了什么准确地告诉 Cursor。列出的测试这时
必须失败。名字以所属区域开头（`kind:`、`words:`、`ask:`、`answer:`）。
"""

# ruff: noqa

# Left out on purpose:
# - that the process is confirmed stopped before a refusal is reported (`if not stopped:` comes
#   first): the test agent always exits when asked, so a process that cannot be stopped cannot be
#   arranged.
# - that `authenticate` is never called: a missing call cannot be broken by changing a line. The
#   test reads the messages that were sent and expects exactly `initialize` and `session/new`.
# - that a cancel arriving while the question is open refuses the answer (`or self.cancel.is_set()`):
#   which comes first, the cancel or the answer, depends on the Python version's event loop, and
#   the test agent cannot make that order certain.
# - the 30-second wait itself: waiting 30 seconds in a test is too slow. Only the sentence said
#   afterwards is pinned.
# 有意没写：
# - 在报告拒绝之前，先确认进程已经停了（`if not stopped:` 在最前面）：测试用的 agent 被要求退出时总
#   会退出，所以没法安排出一个停不下来的进程。
# - `authenticate` 从不被调用：一个缺失的调用，没法靠改动一行来破坏。测试读取发出去的消息，期望的恰
#   好是 `initialize` 和 `session/new`。
# - 问题打开期间收到的取消，会拒绝这个回答（`or self.cancel.is_set()`）：取消和回答哪个先到，取决于
#   Python 版本的事件循环，
# 测试用的 agent 没法把这个顺序确定下来。
# - 那 30 秒的等待本身：在测试里等 30 秒太慢了。只固定住事后说的那句话。

CURSOR = "src/personal_agent/agent_adapters/cursor.py"

T = ["tests/test_v4_native_host.py"]

M = [
    # ---- failure or unknown --------------------------------------------------------------------
    # ---- 失败还是未知 ----
    (
        "kind: a refusal before the task was sent is reported as a failure",
        CURSOR,
        'return NativeResult("failed", refused)',
        "return result",
        T,
    ),
    (
        "kind: only what happens before the task was sent counts as not started",
        CURSOR,
        "if prompt is None:",
        "if prompt is not None:",
        T,
    ),
    (
        "kind: a refusal is remembered when it happens",
        CURSOR,
        "refused = not_started(error)",
        "refused = None",
        T,
    ),
    # ---- what is said ----------------------------------------------------------------------------
    # ---- 说什么 ----
    (
        "words: the sign-in refusal is recognised by ACP's own code",
        CURSOR,
        "or error.code != AUTH_REQUIRED:",
        "or False:",
        T,
    ),
    (
        "words: the sign-in refusal is recognised by what it says",
        CURSOR,
        "    if any(phrase in str(error).lower() for phrase in SIGN_IN_PHRASES):\n        return True\n",
        "    if True:\n        return True\n",
        T,
    ),
    (
        "words: the first of the usual sign-in phrases counts",
        CURSOR,
        '    "auth required",\n',
        '    "auth requirement",\n',
        T,
    ),
    (
        "words: the last of the usual sign-in phrases counts",
        CURSOR,
        '    "login required",\n',
        '    "login requirement",\n',
        T,
    ),
    (
        "words: the sign-in phrases are matched whatever the capitals",
        CURSOR,
        "phrase in str(error).lower()",
        "phrase in str(error)",
        T,
    ),
    (
        "words: a refusal that says in its data it wants a sign-in is believed",
        CURSOR,
        'data.get("authRequired") is True',
        "False",
        T,
    ),
    (
        "words: but only when the data really says yes",
        CURSOR,
        'data.get("authRequired") is True',
        'data.get("authRequired") is not None',
        T,
    ),
    (
        "words: a sign-in method named in the data is believed",
        CURSOR,
        'bool(data.get("methodId"))',
        "False",
        T,
    ),
    (
        "words: but an empty name is not a method",
        CURSOR,
        'bool(data.get("methodId"))',
        '("methodId" in data)',
        T,
    ),
    (
        "words: a list of sign-in methods in the data is believed",
        CURSOR,
        'bool(data.get("methods"))',
        "False",
        T,
    ),
    (
        "words: data that is not a record is ignored, not a crash",
        CURSOR,
        "data = error.data if isinstance(error.data, dict) else {}",
        "data = error.data",
        T,
    ),
    (
        "words: the sign-in advice names the command to run",
        CURSOR,
        '"在这台电脑的终端里运行一次 `agent login`，登录后再重试。"',
        '"登录后再重试。"',
        T,
    ),
    (
        "words: the advice says the task has not started",
        CURSOR,
        '"Cursor 没有登录（或登录已过期），任务还没开始。"',
        '"Cursor 没有登录（或登录已过期）。"',
        T,
    ),
    (
        "words: no answer within the wait has its own sentence",
        CURSOR,
        "if isinstance(error, TimeoutError):",
        "if False:",
        T,
    ),
    (
        "words: a Cursor that closed at once has its own sentence",
        CURSOR,
        "if isinstance(error, ConnectionError):",
        "if False:",
        T,
    ),
    (
        "words: Cursor's own words are passed on",
        CURSOR,
        'return f"Cursor 没能开始这个任务：{detail}。任务还没开始。"',
        'return "Cursor 没能开始这个任务。任务还没开始。"',
        T,
    ),
    (
        "words: Cursor's own words are cut at 200 characters",
        CURSOR,
        "detail = str(error).strip()[:200]",
        "detail = str(error).strip()",
        T,
    ),
    (
        "words: Cursor's own words lose their padding",
        CURSOR,
        "detail = str(error).strip()[:200]",
        "detail = str(error)[:200]",
        T,
    ),
    (
        "words: nothing is added when Cursor said nothing",
        CURSOR,
        "detail = str(error).strip()[:200]\n    if detail:\n",
        "detail = str(error).strip()[:200]\n    if True:\n",
        T,
    ),
    # ---- how a task that was stopped, or ended oddly, is described --------------------------------
    # ---- 一个被停掉的、或者以古怪方式结束的任务，怎么描述 ----
    (
        "words: a task that Cursor stopped says it stopped",
        CURSOR,
        '"Cursor 已经停下，这次任务没有继续。"',
        '"cancelled"',
        T,
    ),
    (
        "words: a task that left no text says so",
        CURSOR,
        '"Cursor 做完了，但没有留下文字说明。"',
        '""',
        T,
    ),
    (
        "words: a task that ended for another reason says which",
        CURSOR,
        'f"Cursor 没有做完就停了（原因：{response.stop_reason}）。"',
        '"Cursor 没有做完就停了。"',
        T,
    ),
    (
        "words: a task cancelled before it was sent says so",
        CURSOR,
        '"任务还没发给 Cursor 就被取消了。"',
        '"cancelled"',
        T,
    ),
    # ---- what the page asks when Cursor wants to run something ----------------------------------
    # ---- 当 Cursor 想运行点什么时，页面问什么 ----
    (
        "ask: the answers offered are the plain words",
        CURSOR,
        'ALLOW, REJECT, STOP = "允许", "拒绝", "拒绝并停止"',
        'ALLOW, REJECT, STOP = "allow", "reject", "stop"',
        T,
    ),
    (
        "ask: stopping is always one of the answers",
        CURSOR,
        "choices = [word for word, option in offered.items() if option is not None] + [STOP]",
        "choices = [word for word, option in offered.items() if option is not None]",
        T,
    ),
    (
        "ask: a command is introduced as a command",
        CURSOR,
        '"Cursor 想运行这条命令："',
        '"Cursor 想运行："',
        T,
    ),
    (
        "ask: a blank command is not shown as one",
        CURSOR,
        "isinstance(command, str) and command.strip()",
        "isinstance(command, str)",
        T,
    ),
    (
        "ask: only a text command is shown as a command",
        CURSOR,
        "isinstance(command, str) and command.strip()",
        "command",
        T,
    ),
    (
        "ask: what comes with the command is shown",
        CURSOR,
        "        if extras:",
        "        if False:",
        T,
    ),
    (
        "ask: what comes with the command is set apart from it",
        CURSOR,
        'lines += ["", "其他信息：" + json.dumps(extras, ensure_ascii=False, default=str)]',
        'lines += ["其他信息：" + json.dumps(extras, ensure_ascii=False, default=str)]',
        T,
    ),
    # What the real Cursor sends: no rawInput, the command as a backticked title, the reason as a
    # sentence in `content`, a page to fetch as "Fetch <address>".
    # 真实的 Cursor 发来的是什么：没有 rawInput，命令作为一个带反引号的标题，原因是 `content` 里的一
    # 句话，要抓取的页面写成 "Fetch <地址>"。
    (
        "ask: a command sent only as a title is shown as the command",
        CURSOR,
        "command = command_in_title(call.title)",
        "command = None",
        T,
    ),
    (
        "ask: only one backtick comes off each end of a title",
        CURSOR,
        "        return title[1:-1]\n",
        '        return title.strip("`")\n',
        T,
    ),
    (
        "ask: a title is a command only when both ends have a backtick",
        CURSOR,
        'title[0] == "`" and title[-1] == "`"',
        'title[0] == "`" or title[-1] == "`"',
        T,
    ),
    (
        "ask: a title with nothing inside the backticks is not a command",
        CURSOR,
        " and title[1:-1].strip():",
        ":",
        T,
    ),
    (
        "ask: why Cursor asks is shown",
        CURSOR,
        "            if sentences:\n",
        "            if False:\n",
        T,
    ),
    (
        "ask: the reasons come in the order Cursor gave them",
        CURSOR,
        '"；".join(reason_in_words(s) for s in sentences)',
        '"；".join(sorted(reason_in_words(s) for s in sentences))',
        T,
    ),
    (
        "ask: the allowlist sentence is said in Chinese",
        CURSOR,
        'return "不在 Cursor 的允许清单里：" + sentence.removeprefix(NOT_ALLOWED)',
        "return sentence",
        T,
    ),
    (
        "ask: any other sentence is passed on as it was",
        CURSOR,
        "    if sentence.startswith(NOT_ALLOWED):\n",
        "    if True:\n",
        T,
    ),
    (
        "ask: a blank sentence is left out",
        CURSOR,
        "            if block.text.strip():\n",
        "            if True:\n",
        T,
    ),
    (
        "ask: a sentence loses its padding",
        CURSOR,
        "sentences.append(block.text.strip())",
        "sentences.append(block.text)",
        T,
    ),
    (
        "ask: what came with the command that is not a sentence is kept",
        CURSOR,
        "            others.append(item.model_dump(by_alias=True, exclude_none=True))",
        "            pass",
        T,
    ),
    (
        "ask: what is kept is shown with the command",
        CURSOR,
        "            if others:\n",
        "            if False:\n",
        T,
    ),
    (
        "ask: a page to fetch is named as a web address",
        CURSOR,
        '"Cursor 想访问这个网址：\\n"',
        '"Cursor 想访问：\\n"',
        T,
    ),
    (
        "ask: only a real web address is named as one",
        CURSOR,
        'return address if re.fullmatch(r"https?://\\S+", address) else None',
        "return address or None",
        T,
    ),
    (
        "ask: the address Cursor gave as input counts before its title",
        CURSOR,
        "(url if isinstance(url, str) else",
        '((call.title or "").removeprefix("Fetch ") if call.title else',
        T,
    ),
    (
        "ask: the word Fetch in a title is not part of the address",
        CURSOR,
        '.removeprefix("Fetch ")',
        '.removeprefix("Get ")',
        T,
    ),
    (
        "ask: what is not recognised starts with Cursor's own title",
        CURSOR,
        'lead = title + "\\n\\n" if title else ""',
        'lead = ""',
        T,
    ),
    (
        "ask: a file request says which files",
        CURSOR,
        'detail = "\\n".join(location.path for location in call.locations or []) or (call.title or "")',
        'detail = (call.title or "")',
        T,
    ),
    (
        "ask: a file request without places says what Cursor called it",
        CURSOR,
        'detail = "\\n".join(location.path for location in call.locations or []) or (call.title or "")',
        'detail = "\\n".join(location.path for location in call.locations or [])',
        T,
    ),
    (
        "ask: a file request with nothing to say is shown as it arrived",
        CURSOR,
        '        if detail:\n            return f"{verb}：',
        '        if True:\n            return f"{verb}：',
        T,
    ),
    (
        "ask: deleting says deleting",
        CURSOR,
        '"delete": "Cursor 想删除文件",',
        '"delete": "Cursor 想修改文件",',
        T,
    ),
    (
        "ask: moving says moving",
        CURSOR,
        '"move": "Cursor 想移动或重命名文件",',
        '"move": "Cursor 想修改文件",',
        T,
    ),
    (
        "ask: what is not recognised is shown as it arrived",
        CURSOR,
        'return "Cursor 请求批准：\\n" + lead + call.model_dump_json(by_alias=True, exclude_none=True)',
        'return "Cursor 请求批准。"',
        T,
    ),
    (
        "answer: allow means allow this once, never always",
        CURSOR,
        'ALLOW: next((option for option in options if option.kind == "allow_once"), None),',
        'ALLOW: next((option for option in options if option.kind == "allow_always"), None),',
        T,
    ),
    (
        "answer: reject means reject this once",
        CURSOR,
        'REJECT: next((option for option in options if option.kind == "reject_once"), None),',
        'REJECT: next((option for option in options if option.kind == "reject_always"), None),',
        T,
    ),
    (
        "answer: only the words that were offered count",
        CURSOR,
        'chosen = offered.get(answer or "")',
        'chosen = offered.get(answer or "", offered[ALLOW])',
        T,
    ),
    (
        "answer: no answer is not consent",
        CURSOR,
        "if chosen is not None and not self.cancel.is_set():",
        "if True:",
        T,
    ),
    # Cursor takes "cancelled" for one tool call as "skip this and find another way", and asks
    # again. Seen on the real one. The turn only ends when it is sent session/cancel.
    # Cursor 把对一次工具调用的“已取消”，理解成“跳过这个，另想办法”，然后再问一次。这是在真实的
    # Cursor 上见到的。只有发给它 session/cancel，这一轮才会结束。
    (
        "answer: stopping, or no answer, ends the whole turn",
        CURSOR,
        '        self.cancel.set()\n        return RequestPermissionResponse(outcome=DeniedOutcome(outcome="cancelled"))',
        '        return RequestPermissionResponse(outcome=DeniedOutcome(outcome="cancelled"))',
        T,
    ),
    (
        "answer: once the turn is stopped nothing more is asked",
        CURSOR,
        "if not self.cancel.is_set() and len(details) <= 40_000",
        "if len(details) <= 40_000",
        T,
    ),
    (
        "answer: a request too long to be read is not asked",
        CURSOR,
        "len(details) <= 40_000",
        "True",
        T,
    ),
    (
        "answer: a request with no one-time answer is not asked",
        CURSOR,
        " and any(offered.values()):",
        ":",
        T,
    ),
]
