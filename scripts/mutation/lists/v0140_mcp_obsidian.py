"""Mutations for 0.14.0: the MCP connection (protocol, questions, tasks, sign-in) and the Obsidian connector.

Run: uv run python scripts/mutation/run.py scripts/mutation/lists/v0140_mcp_obsidian.py --timeout 90
Format and meaning: scripts/mutation/run.py.

0.14.0 的变异：MCP 连接（协议、提问、任务、登录），和 Obsidian 连接器。

运行：uv run python scripts/mutation/run.py scripts/mutation/lists/v0140_mcp_obsidian.py --timeout 90
格式和含义：scripts/mutation/run.py。

Four mutations of this list moved to scripts/mutation/lists/v0150_mcp_auth.py (same names): the code
they break was rewritten in 0.15.0.
这份列表里的四个变异搬到了 scripts/mutation/lists/v0150_mcp_auth.py（名字相同）：它们所破坏的代码在
0.15.0 里被重写了。
"""

# ruff: noqa

# ---- Obsidian ----------------------------------------------------------------------------------
BD = "src/personal_agent/obsidian/boundary.py"
RN = "src/personal_agent/obsidian/runner.py"
SF = "src/personal_agent/obsidian/surface.py"
CN = "src/personal_agent/obsidian/connector.py"
TL = "src/personal_agent/obsidian/tool.py"
SK = "src/personal_agent/obsidian/skills.py"
LC = "src/personal_agent/obsidian/locate.py"
SI = "src/personal_agent/skills/install.py"

# ---- MCP ---------------------------------------------------------------------------------------
MI = "src/personal_agent/plugins/mcp_input.py"
MF = "src/personal_agent/plugins/mcp_form.py"
MK = "src/personal_agent/plugins/mcp_tasks.py"
MA = "src/personal_agent/plugins/mcp_auth.py"
MC = "src/personal_agent/plugins/mcp_conn.py"
MH = "src/personal_agent/plugins/mcp.py"
MX = "src/personal_agent/plugins/mcp_tool.py"
MV = "src/personal_agent/plugins/mcp_convert.py"
MW = "src/personal_agent/plugins/mcp_wire.py"

# ---- shared ------------------------------------------------------------------------------------
CF = "src/personal_agent/config.py"
AP = "src/personal_agent/core/approvals.py"
IG = "src/personal_agent/channels/ingress.py"
TG = "src/personal_agent/channels/telegram/channel.py"
DT = "src/personal_agent/channels/dingtalk/channel.py"
WA = "src/personal_agent/channels/web/api.py"
CV = "src/personal_agent/commands/conversation.py"
DO = "src/personal_agent/doctor.py"
PT = "src/personal_agent/paths.py"
AA = "src/personal_agent/app.py"
HI = "src/personal_agent/harness/instructions.py"
HR = "src/personal_agent/harness/runner.py"

T_BD = ["tests/test_obsidian_boundary.py", "tests/test_obsidian_connector.py"]
T_RN = ["tests/test_obsidian_runner.py", "tests/test_obsidian_connector.py"]
T_SF = [
    "tests/test_obsidian_surface.py",
    "tests/test_obsidian_connector.py",
    "tests/test_obsidian_tool.py",
]
T_CN = [
    "tests/test_obsidian_connector.py",
    "tests/test_obsidian_tool.py",
    "tests/test_cli_obsidian.py",
]
T_TL = ["tests/test_obsidian_tool.py", "tests/test_obsidian_connector.py"]
T_SK = ["tests/test_obsidian_skills.py", "tests/test_cli_obsidian.py"]
T_LC = [
    "tests/test_obsidian_locate.py",
    "tests/test_obsidian_connector.py",
    "tests/test_cli_obsidian.py",
]
T_CFO = [
    "tests/test_obsidian_config.py",
    "tests/test_obsidian_connector.py",
    "tests/test_obsidian_tool.py",
]

T_IN = ["tests/test_mcp_input.py", "tests/test_inline_questions.py"]
T_FM = ["tests/test_mcp_form.py", "tests/test_mcp_input.py"]
T_TK = ["tests/test_mcp_tasks.py", "tests/test_mcp_hub_e2e.py"]
T_AU = ["tests/test_mcp_oauth.py", "tests/test_cli_mcp_login.py"]
T_CO = ["tests/test_mcp_protocol.py", "tests/test_mcp_hub_e2e.py", "tests/test_mcp_stdio.py"]
T_HB = [
    "tests/test_mcp.py",
    "tests/test_mcp_hub_e2e.py",
    "tests/test_mcp_tool.py",
    "tests/test_mcp_input.py",
    "tests/test_mcp_tasks.py",
    "tests/test_mcp_oauth.py",
    "tests/test_mcp_runs.py",
    "tests/test_cli_mcp.py",
    "tests/test_cli_mcp_login.py",
]
T_MX = ["tests/test_mcp_tool.py", "tests/test_mcp_hub_e2e.py"]
T_MV = ["tests/test_mcp_tool.py", "tests/test_mcp.py", "tests/test_mcp_protocol.py"]
T_CFM = ["tests/test_mcp_input.py", "tests/test_mcp.py", "tests/test_config_template.py"]
T_AP = ["tests/test_inline_questions.py", "tests/test_approvals.py"]
T_WA = T_AP + ["tests/test_web_api.py"]
T_MW = ["tests/test_mcp_wire.py"]
T_IG = ["tests/test_inline_questions.py", "tests/test_ingress.py"]
T_TG = ["tests/test_telegram_send.py", "tests/test_inline_questions.py"]
T_DT = ["tests/test_dingtalk_channel.py", "tests/test_inline_questions.py"]
T_PV = ["tests/test_mcp_oauth.py", "tests/test_doctor_service.py"]
T_DO = [
    "tests/test_doctor_service.py",
    "tests/test_cli_mcp.py",
    "tests/test_cli_obsidian.py",
    "tests/test_obsidian_config.py",
]
T_PR = ["tests/test_instructions.py", "tests/test_obsidian_tool.py"]

_OPEN_QUESTION = (
    "        if len(plain(question.summary)) > STORED_SUMMARY_CHARS:\n"
    '            return Answer("nobody")\n'
    '        label = f"{call.server}/{call.tool}"\n'
    "        approval = app.approvals.open_inline(\n"
    "            run.run_id,\n"
    "            run.session_key,\n"
    "            tool=label,\n"
    "            summary=question.summary,\n"
    "            key=question.key,\n"
    "            wait_s=question.wait_s,\n"
    "        )"
)

M = [
    # ==== Obsidian: what is out of reach ======================================================
    # ==== Obsidian：什么够不到 ====
    (
        "ob hidden: dot folders",
        BD,
        '            if part.startswith("."):\n                return "it is in a folder that belongs to Obsidian itself"',
        '            if False:\n                return "it is in a folder that belongs to Obsidian itself"',
        T_BD,
    ),
    (
        "ob hidden: the owner's private folders",
        BD,
        'if not is_a_note and exclude_key("/".join(parts[:end])) in self.exclude:',
        "if False:",
        T_BD,
    ),
    (
        "ob hidden: a note marked private",
        BD,
        '"the note is marked private" if self.is_private(rel) else None',
        "None",
        T_BD,
    ),
    (
        "ob private: read again when the file changed",
        BD,
        "if known is not None and known[0] == info.st_mtime_ns and known[1] == info.st_size:",
        "if known is not None:",
        T_BD,
    ),
    (
        "ob own folder: a name that only starts alike",
        BD,
        'return rel == self.own or rel.startswith(self.own + "/")',
        "return rel == self.own or rel.startswith(self.own)",
        T_BD,
    ),
    (
        "ob own folder: only Markdown is kept from the command line",
        BD,
        'return self.inside_own_folder(rel) and rel.lower().endswith(".md")',
        "return self.inside_own_folder(rel)",
        T_BD,
    ),
    (
        "ob files: hidden folders are not walked",
        BD,
        '                if not d.startswith(".")\n',
        "                if True\n",
        T_BD,
    ),
    (
        "ob files: private folders are not walked",
        BD,
        'and exclude_key(f"{prefix}/{d}" if prefix else d) not in self.exclude',
        "and True",
        T_BD,
    ),
    (
        "ob files: hidden files are skipped",
        BD,
        '                if name.startswith("."):\n                    continue',
        "                if False:\n                    continue",
        T_BD,
    ),
    (
        "ob files: only plain files",
        BD,
        "                if not stat.S_ISREG(mode):\n                    continue",
        "                if False:\n                    continue",
        T_BD,
    ),
    (
        "ob files: links are not followed",
        BD,
        "os.walk(self.root, followlinks=False)",
        "os.walk(self.root, followlinks=True)",
        T_BD,
    ),
    (
        "ob resolve: the exact path first",
        BD,
        "        if exact:\n            return exact\n",
        "        if False:\n            return exact\n",
        T_BD,
    ),
    (
        "ob filter: lines about hidden notes go",
        BD,
        "            if hidden or (grouped and skipping):\n                dropped += 1\n                continue",
        "            if False:\n                dropped += 1\n                continue",
        T_BD,
    ),
    (
        "ob filter: what belongs to a hidden note goes with it",
        BD,
        "if hidden or (grouped and skipping):",
        "if hidden:",
        T_BD,
    ),
    (
        "ob filter json: items naming a hidden note go",
        BD,
        "                if self._names_hidden(item, verdicts):",
        "                if False:",
        T_BD,
    ),
    (
        "ob clean: no parent folders",
        BD,
        'if not parts or any(p in ("..", "") for p in parts) or "\\x00" in text:',
        'if not parts or "\\x00" in text:',
        T_BD,
    ),
    (
        "ob clean: no absolute paths",
        BD,
        'if not text or text.startswith("/") or re.match(r"^[A-Za-z]:", text):',
        "if not text:",
        T_BD,
    ),
    # ==== Obsidian: running the command line ==================================================
    # ==== Obsidian：运行命令行 ====
    (
        "ob run: only the listed environment",
        RN,
        "chosen = {k: v for k, v in source.items() if k in ENVIRONMENT}",
        "chosen = dict(source)",
        T_RN,
    ),
    (
        "ob run: too long an answer is cut",
        RN,
        '        if size > limit:\n            return b"".join(chunks)[:limit], True',
        '        if False:\n            return b"".join(chunks)[:limit], True',
        T_RN,
    ),
    (
        "ob run: a failure says Error:",
        RN,
        'or first.startswith("Error:")',
        "or False",
        T_RN,
    ),
    (
        "ob run: an unknown vault is a failure",
        RN,
        "or first.startswith(UNKNOWN_VAULT)",
        "or False",
        T_RN,
    ),
    (
        "ob run: a note quoting the message is not a closed app",
        RN,
        "return self.failed and bool(NOT_RUNNING.search(self.text[:300]))",
        "return bool(NOT_RUNNING.search(self.text[:300]))",
        T_RN,
    ),
    (
        "ob run: a slow command is stopped",
        RN,
        "async with asyncio.timeout(timeout_s):",
        "async with asyncio.timeout(None):",
        T_RN,
    ),
    (
        "ob run: colour codes and carriage returns go",
        RN,
        'return _ANSI.sub("", text).replace("\\r\\n", "\\n").replace("\\r", "\\n")',
        "return text",
        T_RN,
    ),
    (
        "ob run: a program that cannot start is reported",
        RN,
        "    except (OSError, ValueError) as exc:\n        raise RunnerError",
        "    except ValueError as exc:\n        raise RunnerError",
        T_RN,
    ),
    # ==== Obsidian: what is offered ===========================================================
    # ==== Obsidian：提供什么 ====
    (
        "ob surface: refused by the part before the colon",
        SF,
        '    head = command.split(":", 1)[0]\n    return DENIED.get(head)',
        "    return None",
        T_SF,
    ),
    # Downgrade eval to an unknown command in both exact and prefix lookups.
    (
        "ob surface: eval is refused as a rule",
        SF,
        "    if command in DENIED:",
        '    if command.split(":", 1)[0] == "eval":\n        return None\n    if command in DENIED:',
        T_SF,
    ),
    (
        "ob surface: the vault is fixed",
        SF,
        '        if key == "vault":',
        "        if False:",
        T_SF,
    ),
    (
        "ob surface: nothing is deleted for good",
        SF,
        '        if flag == "permanent":',
        "        if False:",
        T_SF,
    ),
    (
        "ob surface: text with a backslash and n is refused",
        SF,
        '    if "\\\\n" in text or "\\\\t" in text:\n        return None',
        "    if False:\n        return None",
        T_SF,
    ),
    (
        "ob surface: line breaks are written the way the command line wants",
        SF,
        '    return text.replace("\\r\\n", "\\n").replace("\\r", "\\n").replace("\\n", "\\\\n").replace("\\t", "\\\\t")',
        "    return text",
        T_SF,
    ),
    (
        "ob surface: long text is not sent",
        SF,
        'if len(fixed.encode("utf-8")) > MAX_CONTENT_BYTES:',
        "if False:",
        T_SF,
    ),
    (
        "ob surface: a long value is refused",
        SF,
        '        elif len(value) > MAX_VALUE_CHARS or "\\n" in value or "\\r" in value:',
        "        elif False:",
        T_SF,
    ),
    (
        "ob surface: limit is bounded",
        SF,
        'if not 1 <= int(given["limit"]) <= MAX_LIMIT:',
        "if False:",
        T_SF,
    ),
    (
        "ob surface: what a command needs",
        SF,
        '        if not given.get(need, "").strip():',
        "        if False:",
        T_SF,
    ),
    (
        "ob surface: a name or a place, not both",
        SF,
        '    if "file" in given and "path" in given:',
        "    if False:",
        T_SF,
    ),
    (
        "ob surface: changing a task is a write",
        SF,
        'if name == "task" and (TASK_CHANGES & set(chosen) or "status" in given):',
        "if False:",
        T_SF,
    ),
    (
        "ob surface: writes can be switched off",
        SF,
        '    if spec.kind == "write" and not writes_allowed:',
        "    if False:",
        T_SF,
    ),
    (
        "ob surface: an unknown parameter is refused",
        SF,
        "if not _KEY.fullmatch(key) or key not in spec.params:",
        "if not _KEY.fullmatch(key):",
        T_SF,
    ),
    (
        "ob surface: an unknown switch is refused",
        SF,
        "if not _FLAG.fullmatch(flag) or flag not in spec.flags:",
        "if not _FLAG.fullmatch(flag):",
        T_SF,
    ),
    (
        "ob surface: the shape of a command name",
        SF,
        "if not name or not _COMMAND.fullmatch(name):",
        "if not name:",
        T_SF,
    ),
    (
        "ob surface: a null byte is not sent",
        SF,
        '        if "\\x00" in value:',
        "        if False:",
        T_SF,
    ),
    # ==== Obsidian: the connector =============================================================
    # ==== Obsidian：连接器 ====
    # Keep the checked path in the label, but forward the caller's original selectors.
    (
        "ob connector: the exact path is handed on",
        CN,
        (
            '                params.pop("file", None)\n'
            '                params["path"] = noted\n'
            '                label = f"{name} {noted}"'
        ),
        '                label = f"{name} {noted}"',
        T_CN,
    ),
    (
        "ob connector: a new note gets an explicit path",
        CN,
        '            targets.append(rel)\n            params["path"] = rel',
        "            targets.append(rel)",
        T_CN,
    ),
    (
        "ob connector: a run that read outside words stamps what it creates",
        CN,
        '            if tainted and "content" in params:',
        "            if False:",
        T_CN,
    ),
    (
        "ob connector: a change is checked against the folders",
        CN,
        "        if call.writes:\n            for rel in targets:\n                self._allow(rel, call)",
        "        if False:\n            for rel in targets:\n                self._allow(rel, call)",
        T_CN,
    ),
    (
        "ob connector: a secret is not written",
        CN,
        "                if key in params and find_secrets(params[key]):",
        "                if False:",
        T_CN,
    ),
    (
        "ob connector: the assistant's own folder is written with vault_write",
        CN,
        "        if self.boundary.protects_from_command_line(rel):",
        "        if False:",
        T_CN,
    ),
    (
        "ob connector: read-only folders",
        CN,
        '        if any(key == f or key.startswith(f + "/") for f in self.read_only):',
        "        if False:",
        T_CN,
    ),
    (
        "ob connector: read-only is a folder, not a prefix",
        CN,
        'if any(key == f or key.startswith(f + "/") for f in self.read_only):',
        "if any(key == f or key.startswith(f) for f in self.read_only):",
        T_CN,
    ),
    (
        "ob connector: an existing note is not replaced",
        CN,
        '            if "overwrite" not in call.flags:',
        "            if False:",
        T_CN,
    ),
    (
        "ob connector: replacing still checks the note",
        CN,
        "            self._visible(rel, name_given=True)\n        return rel\n",
        "            pass\n        return rel\n",
        T_CN,
    ),
    (
        "ob connector: a note is found among the visible ones only",
        CN,
        "            usable = [f for f in found if self.boundary.hidden(f) is None]",
        "            usable = list(found)",
        T_CN,
    ),
    (
        "ob connector: two notes with one name",
        CN,
        "            if len(usable) > 1:",
        "            if False:",
        T_CN,
    ),
    (
        "ob connector: the open note is checked",
        CN,
        "        self._visible(rel)\n        return rel\n\n    async def _daily",
        "        return rel\n\n    async def _daily",
        T_CN,
    ),
    (
        "ob connector: the daily note is checked",
        CN,
        '            raise _Stop("Obsidian did not say where the daily note is.")\n        self._visible(rel)',
        '            raise _Stop("Obsidian did not say where the daily note is.")',
        T_CN,
    ),
    (
        "ob connector: a moved note may not land in a hidden place",
        CN,
        "        why = self.boundary.folder_hidden(destination)",
        "        why = None",
        T_CN,
    ),
    (
        "ob connector: a rename stays in its folder",
        CN,
        '        if "/" in params["name"] or "\\\\" in params["name"]:',
        "        if False:",
        T_CN,
    ),
    (
        "ob connector: a folder is checked",
        CN,
        '        why = self.boundary.folder_hidden(rel)\n        if why:\n            raise _Stop(f"that folder is not available to the assistant: {why}.")',
        '        why = None\n        if why:\n            raise _Stop(f"that folder is not available to the assistant: {why}.")',
        T_CN,
    ),
    (
        "ob connector: the vault is named first",
        CN,
        '            [f"vault={self._vault_ref()}", *argv],',
        "            argv,",
        T_CN,
    ),
    (
        "ob connector: only Obsidian's own program",
        CN,
        '        if not locate.is_obsidians_own(found, self.system):\n            raise _Stop(f"{found} is not Obsidian\'s own command line")',
        '        if False:\n            raise _Stop(f"{found} is not Obsidian\'s own command line")',
        T_CN,
    ),
    (
        "ob connector: Obsidian is not opened unless asked",
        CN,
        "        if not self.cfg.launch:\n            raise _Stop(",
        "        if False:\n            raise _Stop(",
        T_CN,
    ),
    (
        "ob connector: lines about hidden notes are left out",
        CN,
        "        if call.spec.listing and text:",
        "        if False:",
        T_CN,
    ),
    (
        "ob connector: a json answer is filtered too",
        CN,
        "            if plan.json:\n                text, left_out = self._filter_json(text)",
        "            if False:\n                text, left_out = self._filter_json(text)",
        T_CN,
    ),
    (
        "ob connector: a grouped answer goes as a block",
        CN,
        "grouped=call.command in GROUPED",
        "grouped=False",
        T_CN,
    ),
    (
        "ob connector: a note read is checked for outside words",
        CN,
        '        if call.command in ("read", "random:read") and text:',
        "        if False:",
        T_CN,
    ),
    (
        "ob connector: the origin property",
        CN,
        "if isinstance(origin, str) and origin.strip().casefold() in OUTSIDE_ORIGINS:",
        "if False:",
        T_CN,
    ),
    (
        "ob connector: a clipped page is outside words",
        CN,
        "        return bool(tags & OUTSIDE_TAGS)",
        "        return False",
        T_CN,
    ),
    (
        "ob connector: a note's words are fenced",
        CN,
        '        body = text if call.writes else fenced("obsidian", text)',
        "        body = text",
        T_CN,
    ),
    (
        "ob connector: what was left out is said",
        CN,
        "        if left_out:\n",
        "        if False:\n",
        T_CN,
    ),
    (
        "ob connector: requests go one at a time",
        CN,
        "        async with self._lock:\n            try:\n                plan = await self._plan(call, tainted)",
        "        if True:\n            try:\n                plan = await self._plan(call, tainted)",
        T_CN,
    ),
    (
        "ob connector: switched off means no tool",
        CN,
        '        if not self.cfg.enabled:\n            return "the Obsidian connector is switched off"',
        '        if False:\n            return "the Obsidian connector is switched off"',
        T_CN,
    ),
    (
        "ob connector: a failed command is reported",
        CN,
        '        if out.failed:\n            return Answer(f"Error: Obsidian said: {out.problem}", error=True)',
        '        if False:\n            return Answer(f"Error: Obsidian said: {out.problem}", error=True)',
        T_CN,
    ),
    (
        "ob connector: a stamp keeps the properties a note has",
        CN,
        '    if content.startswith("---\\\\n"):',
        "    if False:",
        T_CN,
    ),
    # ==== Obsidian: the tool ==================================================================
    # ==== Obsidian：工具 ====
    (
        "ob tool: looking is a read",
        TL,
        "return Category.READ if isinstance(found, Call) and not found.writes else Category.WRITE",
        "return Category.READ",
        T_TL,
    ),
    (
        "ob tool: a request that is not understood is the strictest",
        TL,
        "return Category.READ if isinstance(found, Call) and not found.writes else Category.WRITE",
        "return Category.READ if not (isinstance(found, Call) and found.writes) else Category.WRITE",
        T_TL,
    ),
    (
        "ob tool: a rule is a floor",
        TL,
        "return found.text if isinstance(found, Problem) and found.firm else None",
        "return None",
        T_TL,
    ),
    (
        "ob tool: only the kinds of run that may use it",
        TL,
        "    if rc.profile not in PROFILES:",
        "    if False:",
        T_TL,
    ),
    (
        "ob tool: only an authorised run",
        TL,
        "    rc.require_authorized()\n    found = connector.check",
        "    found = connector.check",
        T_TL,
    ),
    (
        "ob tool: outside words taint the run",
        TL,
        "return ToolResult(answer.text, error=answer.error, untrusted=answer.outside)",
        "return ToolResult(answer.text, error=answer.error)",
        T_TL,
    ),
    (
        "ob tool: the owner reads the text of a change",
        TL,
        '    for key in ("content", "value", "to", "name", "heading", "template", "type"):',
        "    for key in ():",
        T_TL,
    ),
    # ==== Obsidian: skills, finding it, settings ==============================================
    # ==== Obsidian：技能、找到它、设置 ====
    (
        "ob skills: the pinned commit",
        SK,
        "    ref: str | None = COMMIT,",
        "    ref: str | None = None,",
        T_SK,
    ),
    (
        "ob skills: nothing with scripts",
        SK,
        "            if review.scripts:",
        "            if False:",
        T_SK,
    ),
    (
        "ob skills: a skill the owner has is left alone",
        SK,
        "            if target.exists() and not (update and review.name in ours):",
        "            if False:",
        T_SK,
    ),
    (
        "ob skills: only ours are updated",
        SK,
        "not (update and review.name in ours)",
        "not update",
        T_SK,
    ),
    (
        "ob skills: looked at before installed",
        SK,
        "            if not review.ok:",
        "            if False:",
        T_SK,
    ),
    (
        "ob skills: only what was installed is removed",
        SK,
        "    for name in present(paths):",
        "    for name in CORE:",
        T_SK,
    ),
    (
        "sk fetch: a pinned version is a full commit id",
        SI,
        "    if ref is not None and not _COMMIT.fullmatch(ref):",
        "    if False:",
        T_SK,
    ),
    (
        "sk fetch: the version asked for is the version given",
        SI,
        "            if head != ref:",
        "            if False:",
        T_SK,
    ),
    (
        "ob locate: the first version with a command line",
        LC,
        "return None if parsed is None else parsed >= MIN_VERSION",
        "return None if parsed is None else parsed > MIN_VERSION",
        T_LC,
    ),
    (
        "ob locate: the program is Obsidian's own",
        LC,
        'return real.name == "obsidian-cli" and any(p.name == "Obsidian.app" for p in real.parents)',
        'return real.name == "obsidian-cli"',
        T_LC,
    ),
    (
        "ob locate: a node package is not it",
        LC,
        'return real.name.lower().startswith("obsidian") and "node_modules" not in real.parts',
        'return real.name.lower().startswith("obsidian")',
        T_LC,
    ),
    (
        "ob locate: opened without the front",
        LC,
        '["open", "-g", "-a", str(app) if app is not None else "Obsidian"],',
        '["open", "-a", str(app) if app is not None else "Obsidian"],',
        T_LC,
    ),
    (
        "ob config: changes ask by default",
        CF,
        '    write: Literal["ask", "off"] = "ask"',
        '    write: Literal["ask", "off"] = "off"',
        T_CFO,
    ),
    (
        "ob config: Obsidian is not opened by default",
        CF,
        '    launch: bool = False\n    """Open Obsidian when it is not running.',
        '    launch: bool = True\n    """Open Obsidian when it is not running.',
        T_CFO,
    ),
    (
        "ob config: the vault is a full folder",
        CF,
        "        if value is not None and not Path(value).is_absolute():",
        "        if False:",
        T_CFO,
    ),
    (
        "ob config: read-only stays inside the vault",
        CF,
        '            if not name.strip() or ".." in name or name.startswith("/"):\n                raise ValueError("read_only lists',
        '            if not name.strip():\n                raise ValueError("read_only lists',
        T_CFO,
    ),
    (
        "ob app: the tool exists when switched on only",
        AA,
        "    if cfg.obsidian.enabled:\n        # The way to the owner's Obsidian",
        "    if True:\n        # The way to the owner's Obsidian",
        T_CFO,
    ),
    (
        "ob prompt: the text only when the tool is offered",
        HI,
        "    if obsidian:\n        parts.append",
        "    if False:\n        parts.append",
        T_PR,
    ),
    (
        "ob prompt: asked of the tool registry",
        HR,
        'obsidian=self._offers("obsidian", profile),',
        "obsidian=True,",
        T_PR,
    ),
    (
        "ob doctor: a vault the service cannot read",
        DO,
        "    if cfg.obsidian.enabled and cfg.obsidian.vault:",
        "    if False:",
        T_DO,
    ),
    (
        "ob doctor: nothing to report when it is off",
        DO,
        "    if not cfg.obsidian.enabled:\n        return []  # nobody asked for it",
        "    if False:\n        return []  # nobody asked for it",
        T_DO,
    ),
    # ==== MCP: what a server may ask ==========================================================
    # ==== MCP：服务器可以要什么 ====
    (
        "mi handlers: questions switched off",
        MI,
        'if cfg.elicitation == "ask" and self._asker is not None:',
        "if self._asker is not None:",
        T_IN,
    ),
    (
        "mi handlers: model replies switched off",
        MI,
        'if cfg.sampling == "ask" and self._asker is not None and self._sampler is not None:',
        "if self._asker is not None and self._sampler is not None:",
        T_IN,
    ),
    (
        "mi handlers: folders only when listed",
        MI,
        "        if cfg.roots:\n            self._roots = []",
        "        if True:\n            self._roots = []",
        T_IN,
    ),
    (
        "mi handlers: log lines only when asked for",
        MI,
        "if cfg.log_level and self._log_path is not None:",
        "if self._log_path is not None:",
        T_IN,
    ),
    (
        "mi ask: nobody is there",
        MI,
        "if self._asker is None or not self._asker.present(call):",
        "if self._asker is None:",
        T_IN,
    ),
    (
        "mi ask: no more than three requests",
        MI,
        "        if call.asked >= MAX_QUESTIONS:",
        "        if False:",
        T_IN,
    ),
    (
        "mi ask: a request is counted",
        MI,
        "        call.asked += 1\n        return call",
        "        return call",
        T_IN,
    ),
    (
        "mi link: only web addresses",
        MI,
        'if len(url) > 500 or not url.lower().startswith(("https://", "http://")):',
        "if len(url) > 500:",
        T_IN,
    ),
    (
        "mi model reply: plain text requests only",
        MI,
        "if self._sampler is None or params.tools or params.tool_choice is not None:",
        "if self._sampler is None:",
        T_IN,
    ),
    (
        "mi model reply: the owner's cap on length",
        MI,
        "max_tokens=max(1, min(int(params.max_tokens), cap)),",
        "max_tokens=max(1, int(params.max_tokens)),",
        T_IN,
    ),
    (
        "mi model reply: text only",
        MI,
        '            if not isinstance(part, types.TextContent):\n                return "Only text can be sampled here."',
        '            if False:\n                return "Only text can be sampled here."',
        T_IN,
    ),
    (
        "mi model reply: the owner has to allow it",
        MI,
        '        if reply.outcome != "answered":\n            call.notes.append(f"The owner did not allow {call.server} to use the model.")',
        '        if False:\n            call.notes.append(f"The owner did not allow {call.server} to use the model.")',
        T_IN,
    ),
    (
        "mi question: one that needs words has no empty yes",
        MI,
        "needs_text=bool(form.fields) and not form.answerable_as_is,",
        "needs_text=False,",
        T_IN,
    ),
    (
        "mi question: an unusable answer is asked again",
        MI,
        "        for attempt in range(MAX_TRIES):",
        "        for attempt in range(1):",
        T_IN,
    ),
    (
        "mi question: a declined question is declined",
        MI,
        '            if reply.outcome == "declined":\n                call.notes.append(f"The owner declined {call.server}\'s question.")',
        '            if False:\n                call.notes.append(f"The owner declined {call.server}\'s question.")',
        T_IN,
    ),
    (
        "mi log: private from the first line",
        MI,
        "os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)",
        "os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)",
        T_IN,
    ),
    (
        "mi log: secrets are taken out",
        MI,
        "text = redact(_plain(params.data, LOG_LINE_CHARS), known_secret_values(self._environ))",
        "text = _plain(params.data, LOG_LINE_CHARS)",
        T_IN,
    ),
    (
        "mi asker: only where the owner is",
        MI,
        "return run is not None and run.origin.interactive",
        "return run is not None",
        T_IN,
    ),
    (
        "mi asker: the audit keeps field names, not values",
        MI,
        'args={"fields": list(question.fields)},',
        'args={"fields": list(question.fields), "answer": done.note},',
        T_IN,
    ),
    (
        "mi asker: only an answer carries words",
        MI,
        'return Answer(outcome, (done.note or "") if outcome == "answered" else "")',
        'return Answer(outcome, done.note or "")',
        T_IN,
    ),
    (
        "mi asker: the message says a value is needed",
        MI,
        '                    "needs_text": question.needs_text,',
        '                    "needs_text": False,',
        T_IN,
    ),
    (
        "mi asker: a call that ends closes its question",
        MI,
        '            app.approvals.close_inline(approval.id, reason="the call ended")',
        "            pass",
        T_IN,
    ),
    # Credit is now bounded by the reservation. Lose only the owner's elapsed time.
    (
        "mi asker: waiting for the owner is not the call being slow",
        MI,
        "            call.extend(spent)",
        "            call.extend(0.0)",
        T_IN,
    ),
    # Move the preflight authorization past opening the question. Keep the post-answer check.
    (
        "mi asker: an unauthorised run is not asked",
        MI,
        (
            "        try:\n"
            "            call.check()\n"
            "            run.require_authorized()\n"
            "        except Exception:\n"
            '            return Answer("nobody")\n'
        )
        + _OPEN_QUESTION,
        (
            "        try:\n"
            "            call.check()\n"
            "        except Exception:\n"
            '            return Answer("nobody")\n'
        )
        + _OPEN_QUESTION
        + (
            "\n"
            "        try:\n"
            "            run.require_authorized()\n"
            "        except Exception:\n"
            '            return Answer("nobody")'
        ),
        T_IN,
    ),
    (
        "mi sampler: the budget is checked",
        MI,
        "        app.budget.check_run(run.run_id, run.cost_cap_usd)",
        "        pass",
        T_IN,
    ),
    (
        "mi sampler: the cost is counted",
        MI,
        "        app.runs.add_usage(",
        "        (lambda *a, **k: None)(",
        T_IN,
    ),
    # ==== MCP: the form ======================================================================
    # ==== MCP：表单 ====
    (
        "mf number: not a number",
        MF,
        'if number != number or number in (float("inf"), float("-inf")):',
        "if False:",
        T_FM,
    ),
    (
        "mf number: lower bound",
        MF,
        "        if self.low is not None and number < self.low:",
        "        if False:",
        T_FM,
    ),
    (
        "mf number: upper bound",
        MF,
        "        if self.high is not None and number > self.high:",
        "        if False:",
        T_FM,
    ),
    (
        "mf choice: by number",
        MF,
        "if text.isdecimal() and 1 <= int(text) <= len(self.options):",
        "if False:",
        T_FM,
    ),
    (
        "mf choice: zero is not a choice",
        MF,
        "if text.isdecimal() and 1 <= int(text) <= len(self.options):",
        "if text.isdecimal() and 0 <= int(text) <= len(self.options):",
        T_FM,
    ),
    (
        "mf text: shortest",
        MF,
        "        if self.min_len is not None and len(text) < self.min_len:",
        "        if False:",
        T_FM,
    ),
    (
        "mf text: longest",
        MF,
        "        if self.max_len is not None and len(text) > self.max_len:",
        "        if False:",
        T_FM,
    ),
    (
        "mf text: an email address",
        MF,
        '        if self.format == "email" and not _EMAIL.match(text):',
        "        if False:",
        T_FM,
    ),
    (
        "mf text: a web address",
        MF,
        '        if self.format == "uri" and "://" not in text:',
        "        if False:",
        T_FM,
    ),
    (
        "mf text: a date",
        MF,
        '            if self.format == "date":\n                date.fromisoformat(text)',
        "            if False:\n                date.fromisoformat(text)",
        T_FM,
    ),
    (
        "mf read: too long an answer",
        MF,
        "        if len(text) > MAX_ANSWER_CHARS:",
        "        if False:",
        T_FM,
    ),
    (
        "mf read: a missing required value",
        MF,
        '            elif field.required:\n                raise FormProblem(f"{field.name} is missing")',
        '            elif False:\n                raise FormProblem(f"{field.name} is missing")',
        T_FM,
    ),
    (
        "mf read: a bare yes",
        MF,
        'elif field.kind == "yes_no" and not text and len(self.fields) == 1:',
        "elif False:",
        T_FM,
    ),
    (
        "mf read: a field that is not there",
        MF,
        '            if field is None:\n                raise FormProblem(\n                    f"there is no field',
        '            if False:\n                raise FormProblem(\n                    f"there is no field',
        T_FM,
    ),
    (
        "mf form: a field name that cannot be shown",
        MF,
        "    if not _NAME.fullmatch(name):",
        "    if False:",
        T_FM,
    ),
    (
        "mf form: too many fields",
        MF,
        "    if len(properties) > MAX_FIELDS:",
        "    if False:",
        T_FM,
    ),
    (
        "mf form: a list the owner cannot choose from",
        MF,
        '        if not options:\n            raise FormProblem(f"field {name!r} is a list the owner cannot choose from")',
        '        if False:\n            raise FormProblem(f"field {name!r} is a list the owner cannot choose from")',
        T_FM,
    ),
    (
        "mf form: choices are short text",
        MF,
        "        if not all(isinstance(v, str) and 0 < len(v) <= MAX_VALUE_CHARS for v in values):",
        "        if False:",
        T_FM,
    ),
    (
        "mf form: nothing is needed",
        MF,
        "return all(f.default is not None or not f.required for f in self.fields)",
        "return True",
        T_FM,
    ),
    # ==== MCP: long tasks ====================================================================
    # ==== MCP：长任务 ====
    (
        "mt poll: not faster than allowed",
        MK,
        "return min(MAX_POLL_S, max(MIN_POLL_S, seconds))",
        "return min(MAX_POLL_S, seconds)",
        T_TK,
    ),
    (
        "mt poll: not slower than allowed",
        MK,
        "return min(MAX_POLL_S, max(MIN_POLL_S, seconds))",
        "return max(MIN_POLL_S, seconds)",
        T_TK,
    ),
    # Break follow's validation, not the independent get/cancel guards.
    (
        "mt follow: a task id that is not plain",
        MK,
        (
            "    flow = _Follow(session, server, tool, task_id, ACTIVE.get())\n"
            "    if not valid_task_id(task_id):"
        ),
        "    flow = _Follow(session, server, tool, task_id, ACTIVE.get())\n    if False:",
        T_TK,
    ),
    (
        "mt follow: waiting for the owner is not slowness",
        MK,
        "            deadline += (self.call.owner_wait_s if self.call else loop.time()) - started",
        "            deadline += 0.0",
        T_TK,
    ),
    # Only the direct client requests cancellation on refusal. Managed tasks need separate consent.
    (
        "mt follow: a task whose question was refused is cancelled",
        MK,
        "                    await cancel_task(self.session, self.task_id)",
        "                    pass",
        T_TK,
    ),
    (
        "mt follow: a failed task",
        MK,
        '        if current.status == "failed":',
        "        if False:",
        T_TK,
    ),
    (
        "mt follow: a task running on is named for the model",
        MK,
        "return _product(pending_text(item))",
        "return _error(pending_text(item))",
        T_TK,
    ),
    (
        "mt follow: a task left running is reported",
        MK,
        "        if notify is not None:\n            notify(item)",
        "        if False:\n            notify(item)",
        T_TK,
    ),
    # Deduplication now selects unanswered digests before dispatch.
    (
        "mt inputs: not asked twice",
        MK,
        "needed = [k for k, (digest, _) in keys.items() if digest not in answered]",
        "needed = list(keys)",
        T_TK,
    ),
    # A direct refusal now skips this question and continues polling without sending an invalid SDK
    # value.
    (
        "mt inputs: a refusal stops it",
        MK,
        "            if isinstance(reply, ErrorData):\n                if self.record:",
        (
            "            if isinstance(reply, ErrorData):\n"
            "                if not self.record:\n"
            "                    continue\n"
            "                if self.record:"
        ),
        T_TK,
    ),
    (
        "mt extension: the call's own time is extended",
        MK,
        "            self._extend(self._wait_s)",
        "            pass",
        T_TK,
    ),
    # ==== MCP: signing in ====================================================================
    # ==== MCP：登录 ====
    (
        "ma file: private",
        MA,
        "            os.chmod(temp, 0o600)",
        "            os.chmod(temp, 0o644)",
        T_AU,
    ),
    (
        "ma file: a private folder",
        MA,
        "self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)",
        "self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o755)",
        T_AU,
    ),
    (
        "ma tokens: when they run out is kept",
        MA,
        '        if tokens.expires_in is not None:\n            data["expires_at"] = time.time() + tokens.expires_in',
        '        if False:\n            data["expires_at"] = time.time() + tokens.expires_in',
        T_AU,
    ),
    (
        "ma tokens: known again after a restart",
        MA,
        "                self.context.token_expiry_time = expires_at - EXPIRY_MARGIN_S",
        "                pass",
        T_AU,
    ),
    (
        "ma tokens: refreshed in good time",
        MA,
        "self.context.token_expiry_time = expires_at - EXPIRY_MARGIN_S",
        "self.context.token_expiry_time = expires_at + EXPIRY_MARGIN_S",
        T_AU,
    ),
    (
        "ma tokens: signed in means there is a token",
        MA,
        'return isinstance(tokens, dict) and bool(tokens.get("access_token"))',
        "return isinstance(tokens, dict)",
        T_AU,
    ),
    (
        "ma tokens: logging out says whether there was a sign-in",
        MA,
        "            self.path.unlink()\n        except FileNotFoundError:\n            return False",
        "            self.path.unlink()\n        except FileNotFoundError:\n            return True",
        T_AU,
    ),
    (
        "ma tokens: the name of the file is made safe",
        MA,
        "return directory / f\"{_NAME_SAFE.sub('_', server)}.json\"",
        'return directory / f"{server}.json"',
        T_AU,
    ),
    (
        "ma callback: only its own address",
        MA,
        'if method != "GET" or target.scheme or target.netloc or target.path != CALLBACK_PATH:',
        'if method != "GET" or target.scheme or target.netloc:',
        T_AU,
    ),
    (
        "ma callback: only GET",
        MA,
        'if method != "GET" or target.scheme or target.netloc or target.path != CALLBACK_PATH:',
        "if target.scheme or target.netloc or target.path != CALLBACK_PATH:",
        T_AU,
    ),
    (
        "ma callback: a refusal is a refusal",
        MA,
        '        if "error" in query:',
        "        if False:",
        T_AU,
    ),
    (
        "ma callback: a code is needed",
        MA,
        '        if not query.get("code"):',
        "        if False:",
        T_AU,
    ),
    (
        "ma sign-in: the browser only when asked",
        MA,
        "        if interactive.open_browser:",
        "        if True:",
        T_AU,
    ),
    # ==== MCP: the connection ================================================================
    # ==== MCP：连接 ====
    (
        "mc program log: private",
        MC,
        "descriptor = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_APPEND, 0o600)",
        "descriptor = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_APPEND, 0o644)",
        T_CO,
    ),
    (
        "mc connection: the server's hints on how long an answer holds",
        MC,
        "                cache=CacheConfig(),",
        "                cache=None,",
        T_CO,
    ),
    (
        "mc connection: the stream first, the list after",
        MC,
        "                    await asyncio.wait_for(self._listening.wait(), LISTEN_OPEN_S)",
        "                    pass",
        T_CO,
    ),
    (
        "mc listen: what may have changed is looked at again",
        MC,
        "            self._changed |= set(wanted)",
        "            pass",
        T_CO,
    ),
    (
        "mc list: a forced look is fresh",
        MC,
        'mode: CacheMode = "refresh" if fresh else "use"',
        'mode: CacheMode = "use"',
        T_CO,
    ),
    # The shared extension gate must still enforce both announcements and the skills version.
    (
        "mc facts: tasks need the newer protocol",
        MC,
        "            and self.modern\n            and extension in self.extensions",
        (
            "            and (self.modern or extension == TASKS_EXTENSION)\n"
            "            and extension in self.extensions"
        ),
        T_CO,
    ),
    (
        "mc logging: an older server takes the level as a request",
        MC,
        "if self._log_level and self.facts.logging and not self.facts.modern:",
        "if self._log_level and self.facts.logging:",
        T_CO,
    ),
    (
        "mc changes: told once",
        MC,
        "        taken, self._changed = self._changed, set()\n        return taken",
        "        taken = set(self._changed)\n        return taken",
        T_CO,
    ),
    (
        "mc start: a failed start leaves nothing running",
        MC,
        "        except BaseException:\n            await self.aclose(force=True)\n            raise\n        if self._error is not None:",
        "        except BaseException:\n            raise\n        if self._error is not None:",
        T_CO,
    ),
    # ==== MCP: the hub =======================================================================
    # ==== MCP：中枢 ====
    # Probe failures are now distinct from proven emptiness. Misreport a failed kind as checked and
    # empty.
    (
        "mh look: a server that cannot be asked is taken to have it",
        MH,
        "                    failed.append(kind)",
        "                    checked.append(kind)",
        T_HB + ["tests/test_v4_remote_hub.py"],
    ),
    (
        "mh extend: no more than the cap",
        MH,
        "        room = min(max(0.0, seconds), cap - granted)",
        "        room = max(0.0, seconds)",
        T_HB,
    ),
    # Inspection reaches the switch even without a runtime grant.
    (
        "mh look: resources only when switched on",
        MH,
        "if conn is None or not st.config.resources or st.inspecting_skills:",
        "if conn is None or st.inspecting_skills:",
        T_HB + ["tests/test_v4_routing_mcp.py"],
    ),
    (
        "mh fail: waits longer each time",
        MH,
        "st.retry_at = now + min(MAX_BACKOFF_S, self.config.retry_s * 2 ** (st.failures - 1))",
        "st.retry_at = now + min(MAX_BACKOFF_S, self.config.retry_s)",
        T_HB,
    ),
    (
        "mh fail: secrets are taken out of the error",
        MH,
        "        st.error = redact(text, known_secret_values(self._environ))",
        "        st.error = text",
        T_HB,
    ),
    (
        "mh category: annotations are only a claim",
        MH,
        'if cfg.trust_annotations and annotations.get("readOnlyHint") is True:',
        'if annotations.get("readOnlyHint") is True:',
        T_HB,
    ),
    (
        "mh category: a program here runs as the owner",
        MH,
        'return Category.EXEC if cfg.transport == "stdio" else Category.NET_WRITE',
        "return Category.NET_WRITE",
        T_HB,
    ),
    (
        "mh classify: only reviewed tools are offered",
        MH,
        "            if info.review is not Review.TRUSTED:\n                info.withheld = {",
        "            if False:\n                info.withheld = {",
        T_HB,
    ),
    # Treat the first explicit review of an ask server as consent to pin.
    (
        "mh classify: asking means asking",
        MH,
        'if automatic and cfg.pin == "auto" and not authority.revision and wanted:',
        'if (automatic or cfg.pin == "ask") and not authority.revision and wanted:',
        T_HB,
    ),
    (
        "mh registry: a limit on tools",
        MH,
        "                if len(desired) >= self.config.max_tools:",
        "                if False:",
        T_HB,
    ),
    # Let mere declarations qualify a server, while retaining the live-connection check.
    (
        "mh beyond: what is there, not what is claimed",
        MH,
        '            self._capabilities(st, profile) - {"tools"} for profile in st.config.profiles',
        (
            '            (self._capabilities(st, profile) - {"tools"})\n'
            "            or (st.config.resources and (st.facts.resources or st.facts.prompts))\n"
            "            for profile in st.config.profiles"
        ),
        T_HB,
    ),
    # Both usable and its projection check the run profile. Substitute an allowed profile at entry.
    (
        "mh usable: a kind of run",
        MH,
        "        if st is None or not profile or profile not in st.config.profiles:",
        (
            "        if st is not None and profile and profile not in st.config.profiles:\n"
            "            profile = next(iter(st.config.profiles), None)\n"
            "        if st is None or not profile:"
        ),
        T_HB,
    ),
    # Admit a declared resource or prompt despite the owner's switch.
    (
        "mh usable: resources switched off",
        MH,
        "        if not caps or (need is not None and need not in caps):",
        (
            '        if need in ("resources", "prompts") and not st.config.resources and self._declares(st, need):\n'
            "            caps.add(need)\n"
            "        if not caps or (need is not None and need not in caps):"
        ),
        T_HB,
    ),
    # Ignore missing server capabilities, leaving declared but ungranted kinds blocked.
    (
        "mh usable: what the server offers",
        MH,
        "        if not caps or (need is not None and need not in caps):",
        "        if not caps or (need is not None and need not in caps and self._declares(st, need)):",
        T_HB,
    ),
    (
        "mh time: waiting for the owner",
        MH,
        "        return (MAX_QUESTIONS * cfg.elicit_wait_s if asks else 0.0) + (",
        "        return (0.0) + (",
        T_HB,
    ),
    (
        "mh time: waiting for a task",
        MH,
        "            cfg.task_wait_s if cfg.tasks and st.facts.tasks else 0.0",
        "            0.0",
        T_HB,
    ),
    (
        "mh time: the guard allows for the waiting",
        MH,
        "        return st.config.call_timeout_s + 5 + self.extra_s(st)",
        "        return st.config.call_timeout_s + 5",
        T_HB,
    ),
    (
        "mh time: the call allows for the waiting",
        MH,
        "tool_name, args, limit_s=st.config.call_timeout_s + self.extra_s(st)",
        "tool_name, args, limit_s=st.config.call_timeout_s",
        T_HB,
    ),
    (
        "mh answer: the client's own words are not the server's",
        MH,
        "        local = isinstance(result, ProductResult)",
        "        local = False",
        T_HB,
    ),
    (
        "mh answer: the server's words are fenced",
        MH,
        (
            "        if not local:\n"
            "            if cfg.taints:\n"
            '                text = wrap_untrusted(text, f"mcp:{cfg.name}")'
        ),
        (
            "        if not local:\n"
            "            if False:\n"
            '                text = wrap_untrusted(text, f"mcp:{cfg.name}")'
        ),
        T_HB,
    ),
    (
        "mh answer: the run is marked",
        MH,
        "            untrusted=cfg.taints and not local,",
        "            untrusted=False,",
        T_HB,
    ),
    (
        "mh failure: a timeout may have partly run",
        MH,
        "        if isinstance(exc, TimeoutError):\n            st.suspect = True",
        "        if False:\n            st.suspect = True",
        T_HB,
    ),
    (
        "mh failure: a server's error is outside words",
        MH,
        "            text = describe_error(exc, cfg.call_timeout_s)\n            if cfg.taints:",
        "            text = describe_error(exc, cfg.call_timeout_s)\n            if False:",
        T_HB,
    ),
    (
        "mh failure: sign in again",
        MH,
        "        if st.needs_login or isinstance(unwrap(exc), NeedsLogin):",
        "        if False:",
        T_HB,
    ),
    (
        "mh failure: a sign-in already known to be needed",
        MH,
        "        if st.needs_login or isinstance(unwrap(exc), NeedsLogin):",
        "        if isinstance(unwrap(exc), NeedsLogin):",
        T_HB,
    ),
    # Skip only the disconnect translation. Preserve active-call binding and receipt handling.
    (
        "mc login: a task followed when the connection is cut is explained",
        MC,
        (
            "                return await self._through(\n"
            "                    follow(\n"
            "                        self._need().session, task_id, server=self._name, tool=tool, wait_s=wait_s\n"
            "                    )\n"
            "                )"
        ),
        (
            "                return await follow(\n"
            "                    self._need().session, task_id, server=self._name, tool=tool, wait_s=wait_s\n"
            "                )"
        ),
        T_CO + ["tests/test_mcp_oauth.py"],
    ),
    (
        "mc login: a task stopped when the connection is cut is explained",
        MC,
        "        await self._through(cancel_task(self._need().session, task_id))\n",
        "        await cancel_task(self._need().session, task_id)\n",
        T_CO + ["tests/test_mcp_oauth.py"],
    ),
    (
        "mc login: the connection says why it ended",
        MC,
        "        return isinstance(unwrap(self._ended), NeedsLogin)",
        "        return self._ended is not None",
        T_CO + ["tests/test_mcp_oauth.py"],
    ),
    (
        "mc login: a request cut under it is explained",
        MC,
        "                if self.login_needed:\n                    raise NeedsLogin(",
        "                if False:\n                    raise NeedsLogin(",
        T_CO + ["tests/test_mcp_oauth.py"],
    ),
    (
        "mc login: only a cut connection is explained",
        MC,
        "            if exc.code == types.CONNECTION_CLOSED and self._task is not None:",
        "            if self._task is not None:",
        T_CO + ["tests/test_mcp_oauth.py"],
    ),
    (
        "mc login: a closed connection asks for the sign-in when that ended it",
        MC,
        '            if self.login_needed:\n                raise NeedsLogin(f"it needs you to sign in: run `pa mcp login {self._name}`")\n            raise ConnectionError(',
        '            if False:\n                raise NeedsLogin(f"it needs you to sign in: run `pa mcp login {self._name}`")\n            raise ConnectionError(',
        T_CO + ["tests/test_mcp_oauth.py"],
    ),
    (
        "mh call: found by its server",
        MH,
        "return call if any(call is item for item in st.calls) else None",
        "return call",
        T_HB,
    ),
    # The connection rechecks grants. Start an unsolicited inspection before first review.
    (
        "mh ensure: nothing is started before a review",
        MH,
        "        if not approved and not first:\n            if st.conn is not None:",
        (
            "        if not approved and not first:\n"
            '            if cfg.pin == "ask" and not authority.revision and st.conn is None:\n'
            "                await self._connect(st, now, inspect=True)\n"
            "            if st.conn is not None:"
        ),
        T_HB,
    ),
    (
        "mh ensure: a changed list is read again",
        MH,
        'if self._stale(st) or "tools" in changed:',
        "if self._stale(st):",
        T_HB,
    ),
    (
        "mh ensure: a change is looked at fresh",
        MH,
        "st.conn.list_tools(fresh=True), st.config.connect_timeout_s",
        "st.conn.list_tools(fresh=False), st.config.connect_timeout_s",
        T_HB,
    ),
    (
        "mh login: only for OAuth servers",
        MH,
        '        if cfg.auth != "oauth":',
        "        if False:",
        T_HB,
    ),
    (
        "mh signed in: only an OAuth server",
        MH,
        'return cfg.auth == "oauth" and mcp_auth.FileTokenStorage(self.auth_file(name)).signed_in()',
        "return mcp_auth.FileTokenStorage(self.auth_file(name)).signed_in()",
        T_HB,
    ),
    (
        "mh handlers: tasks only when accepted",
        MH,
        "        if cfg.tasks:\n            handlers.extensions.append(",
        "        if True:\n            handlers.extensions.append(",
        T_HB,
    ),
    (
        "mh call: the arguments are an object",
        MH,
        (
            "        if not isinstance(args, dict):\n"
            '            return self._refused("the arguments must be a JSON object.")'
        ),
        '        if False:\n            return self._refused("the arguments must be a JSON object.")',
        T_HB,
    ),
    (
        "mh notes: a sign-in is needed",
        MH,
        '            if st.status == "failed" and st.needs_login:',
        "            if False:",
        T_HB,
    ),
    # ==== MCP: the mcp_hub tool ==============================================================
    # ==== MCP：mcp_hub 工具 ====
    (
        "mx hub: a task id that is not plain",
        MX,
        '    if action in _TASKS and not valid_task_id(args["task_id"]):',
        "    if False:",
        T_MX,
    ),
    # Drop the original taint escalation without changing the newer completion action.
    (
        "mx hub: asking after reading outside words is a message sent out",
        MX,
        '        action in ("read", "prompt", "complete", "task")\n        and remote',
        '        action == "complete"\n        and remote',
        T_MX,
    ),
    (
        "mx hub: stopping a task acts on the server",
        MX,
        '    if action == "cancel_task":\n        return Category.NET_WRITE if remote else Category.EXEC',
        "    if False:\n        return Category.NET_WRITE if remote else Category.EXEC",
        T_MX,
    ),
    (
        "mx hub: the first page has the patterns",
        MX,
        '("resources", "templates") if action == "resources" and cursor is None else (action,)',
        '("resources", "templates") if action == "resources" else (action,)',
        T_MX,
    ),
    # Include tools-only servers without disclosing servers outside this profile.
    (
        "mx hub: only servers with something besides tools",
        MX,
        (
            "            if offers:\n"
            "                lines.append(f\"- {st.config.name}: {', '.join(offers)}\")"
        ),
        (
            '            if offers or hub.offers(st, "tools", profile):\n'
            "                lines.append(f\"- {st.config.name}: {', '.join(offers)}\")"
        ),
        T_MX,
    ),
    # The local cancellation acknowledgement now bypasses answer(). Fence it as server text.
    (
        "mx hub: the client's own line is not fenced",
        MX,
        (
            "    return ToolResult(\n"
            "        f'Cancellation requested for task_id \"{record.ref}\". Stopping is not confirmed. '\n"
            '        f\'Check with action "task", server "{st.config.name}".\',\n'
            '        effect_state="acknowledged",\n'
            "        receipt_ref=record.ref,\n"
            '        source_state="complete",\n'
            "    )"
        ),
        (
            "    return hub.fenced(\n"
            "        st, call,\n"
            "        f'Cancellation requested for task_id \"{record.ref}\". Stopping is not confirmed. '\n"
            '        f\'Check with action "task", server "{st.config.name}".\',\n'
            "    )"
        ),
        T_MX,
    ),
    (
        "mx hub: waiting for a task is not slowness",
        MX,
        "        call.extend(st.config.task_wait_s)",
        "        call.extend(0.0)",
        T_MX,
    ),
    # ==== MCP: what comes back ===============================================================
    # ==== MCP：带回来的东西 ====
    (
        "mv name: characters that are not allowed",
        MV,
        "needs_suffix = len(name) > MAX_TOOL_NAME or name in taken or safe_part(tool) != tool",
        "needs_suffix = len(name) > MAX_TOOL_NAME or name in taken",
        T_MV,
    ),
    (
        "mv result: structured content when there is no text",
        MV,
        "    if present and not has_real_text:",
        "    if False:",
        T_MV,
    ),
    (
        "mv result: a long answer is cut",
        MV,
        "    truncated = len(text) > room",
        "    truncated = False",
        T_MV,
    ),
    (
        "mv cursor: only plain paging tokens",
        MV,
        "return cursor if cursor and _SAFE_CURSOR.fullmatch(cursor) else None",
        "return cursor or None",
        T_MV,
    ),
    # Object types are checked during recursive collection, before projection.
    (
        "mv schema: an object",
        MV,
        'if not isinstance(part, dict) or part.get("type", "object") not in ("object", ["object"]):',
        "if not isinstance(part, dict):",
        T_MV,
    ),
    (
        "mv text: nothing the owner cannot see",
        MV,
        '    text = strip_invisible(text or "", formatting=True).strip()',
        '    text = (text or "").strip()',
        T_MV,
    ),
    # ==== Settings and defaults ==============================================================
    # ==== 设置和默认值 ====
    (
        "cf mcp: a model reply is off by default",
        CF,
        '    sampling: Literal["off", "ask"] = "off"',
        '    sampling: Literal["off", "ask"] = "ask"',
        T_CFM,
    ),
    (
        "app: servers can ask the owner",
        AA,
        "    app.mcp.asker = ApprovalsAsker(app)",
        "    pass",
        T_IN,
    ),
    (
        "app: servers can use the owner's model, with a yes",
        AA,
        "    app.mcp.sampler = ModelSampler(app)",
        "    pass",
        T_IN,
    ),
    (
        "pa private files: the sign-ins",
        PT,
        "return [self.env_file, self.db_file, *beside, *sign_ins]",
        "return [self.env_file, self.db_file, *beside]",
        T_PV,
    ),
    (
        "do mcp: a sign-in that was not made",
        DO,
        "            if not signed_in:\n                problems.append",
        "            if False:\n                problems.append",
        T_DO,
    ),
    # ==== Questions: approvals, channels, terminal ===========================================
    # ==== 提问：审批、渠道、终端 ====
    (
        "ap all: never answers a question",
        AP,
        "here = [a for a in pending if not a.inline and session_key in (None, a.session_key)]",
        "here = [a for a in pending if session_key in (None, a.session_key)]",
        T_AP,
    ),
    (
        "ap all: says so when only a question is waiting",
        AP,
        "        asked = [a for a in pending if a.inline and session_key in (None, a.session_key)]\n        if asked:",
        "        asked = []\n        if asked:",
        T_AP,
    ),
    (
        "ap inline: it runs out",
        AP,
        "                    now + wait_s,",
        "                    now + wait_s * 100,",
        T_AP,
    ),
    (
        "ap inline: a call that ends closes it",
        AP,
        '                self._close(approval_id, SUPERSEDED, self.clock.now(), "system", reason)',
        "                pass",
        T_AP,
    ),
    (
        "ap inline: a new message closes questions, not actions",
        AP,
        '"AND call_id LIKE ?",',
        '"AND call_id NOT LIKE ?",',
        T_AP,
    ),
    (
        "ap inline: a new message leaves a suspended run's questions out",
        AP,
        'rows = self.db.query(\n                """SELECT * FROM approvals WHERE session_key = ? AND call_id NOT LIKE ? AND',
        'rows = self.db.query(\n                """SELECT * FROM approvals WHERE session_key = ? AND call_id LIKE ? AND',
        T_AP,
    ),
    (
        "ig inline: a message written instead moves on",
        IG,
        "            app.approvals.supersede_inline(self.session_key)",
        "            pass",
        T_IG,
    ),
    (
        "tg question: no yes button when a value is needed",
        TG,
        'approve=not message.payload.get("needs_text"),',
        "approve=True,",
        T_TG,
    ),
    (
        "tg question: the yes button when it is an action",
        TG,
        '            *([{"text": f"✅ Approve #{i}", "callback_data": f"{prefix}{i}:y"}] if approve else []),',
        '            {"text": f"✅ Approve #{i}", "callback_data": f"{prefix}{i}:y"},',
        T_TG,
    ),
    (
        "dt question: no generic line under a question",
        DT,
        '        if message.kind == "approval_request" and not message.payload.get("question"):',
        '        if message.kind == "approval_request":',
        T_DT,
    ),
    (
        "wa question: a longer answer than a reason",
        WA,
        '            note=(note or "")[: 2_000 if decision == "approve" else 500] or None,',
        '            note=(note or "")[:500] or None,',
        T_WA,
    ),
    (
        "wa question: the page knows which are questions",
        WA,
        '        "inline": approval.inline,',
        '        "inline": False,',
        T_AP,
    ),
    (
        "cv terminal: nobody at the keyboard declines at once",
        CV,
        "            if not at_keyboard:",
        "            if False:",
        T_AP,
    ),
    (
        "cv terminal: only questions are asked here",
        CV,
        "            if not approval.inline or approval.id in seen:",
        "            if approval.id in seen:",
        T_AP,
    ),
    (
        "cv terminal: /deny declines",
        CV,
        '            if text.lower().startswith("/deny"):',
        "            if False:",
        T_AP,
    ),
    (
        "mw version: only a request of 2026-07-28 counts",
        MW,
        "    return isinstance(version, str) and version in MODERN_PROTOCOL_VERSIONS\n",
        "    return isinstance(version, str)\n",
        T_MW,
    ),
    (
        "mw note: only a request is remembered",
        MW,
        "        if isinstance(message, types.JSONRPCRequest) and speaks_modern(message.params):\n",
        "        if isinstance(message, types.JSONRPCRequest):\n",
        T_MW,
    ),
    (
        "mw note: a request of an older version is not remembered",
        MW,
        "        if isinstance(message, types.JSONRPCRequest) and speaks_modern(message.params):\n",
        '        if speaks_modern(getattr(message, "params", None)):\n',
        T_MW,
    ),
    (
        "mw note: the oldest is let go first",
        MW,
        "                del self._ids[next(iter(self._ids))]\n",
        "                del self._ids[message.id]\n",
        T_MW,
    ),
    (
        "mw note: the memory has a limit",
        MW,
        "            while len(self._ids) > WAITING_MAX:\n",
        "            while len(self._ids) > WAITING_MAX * 2:\n",
        T_MW,
    ),
    (
        "mw mend: only what we asked in that version",
        MW,
        "            asked = message.id in self._ids\n",
        "            asked = True\n",
        T_MW,
    ),
    (
        "mw mend: an answer is forgotten once given",
        MW,
        "            self._ids.pop(message.id, None)\n",
        "            pass\n",
        T_MW,
    ),
    # Add a spurious result to an error instead of crashing on its missing result field.
    (
        "mw mend: an error is not given a result",
        MW,
        (
            "            if (\n"
            "                asked\n"
            "                and isinstance(message, types.JSONRPCResponse)"
        ),
        (
            "            if asked and isinstance(message, types.JSONRPCError):\n"
            '                item.message = message.model_copy(update={"result": {"resultType": "complete"}})\n'
            "            if (\n"
            "                asked\n"
            "                and isinstance(message, types.JSONRPCResponse)"
        ),
        T_MW,
    ),
    (
        "mw mend: a word the server gave stays",
        MW,
        '                and "resultType" not in message.result',
        '                and message.result.get("resultType") != "complete"',
        T_MW,
    ),
    (
        "mw mend: what is put in is complete",
        MW,
        '                message.result["resultType"] = "complete"\n',
        '                message.result["resultType"] = "input_required"\n',
        T_MW,
    ),
    (
        "mw read: the senders context is passed on",
        MW,
        '        return getattr(self._inner, "last_context", None)\n',
        "        return None\n",
        T_MW,
    ),
    (
        "mw read: a message is mended when received",
        MW,
        "        return self._waiting.mend(await self._inner.receive())\n",
        "        return await self._inner.receive()\n",
        T_MW,
    ),
    (
        "mw read: a message is mended when iterated",
        MW,
        "        return self._waiting.mend(await self._inner.__anext__())\n",
        "        return await self._inner.__anext__()\n",
        T_MW,
    ),
    (
        "mw read: closing closes the one underneath",
        MW,
        "    async def aclose(self) -> None:\n        await self._inner.aclose()\n\n    async def __aenter__(self) -> _Reads:",
        "    async def aclose(self) -> None:\n        pass\n\n    async def __aenter__(self) -> _Reads:",
        T_MW,
    ),
    (
        "mw write: what goes out is noted first",
        MW,
        "        self._waiting.note(item)\n        await self._inner.send(item)\n",
        "        await self._inner.send(item)\n",
        T_MW,
    ),
    (
        "mw write: what goes out arrives",
        MW,
        "        self._waiting.note(item)\n        await self._inner.send(item)\n",
        "        self._waiting.note(item)\n",
        T_MW,
    ),
    (
        "mw write: closing closes the one underneath",
        MW,
        "    async def aclose(self) -> None:\n        await self._inner.aclose()\n\n    async def __aenter__(self) -> _Writes:",
        "    async def aclose(self) -> None:\n        pass\n\n    async def __aenter__(self) -> _Writes:",
        T_MW,
    ),
    (
        "mw transport: the two ends share what they know",
        MW,
        "_Reads(read, waiting), _Writes(write, waiting, self._permits)",
        "_Reads(read, waiting), _Writes(write, Waiting(), self._permits)",
        T_MW,
    ),
    (
        "mw transport: leaving tells the one underneath why",
        MW,
        "        return await self._inner.__aexit__(exc_type, exc, tb)\n",
        "        return await self._inner.__aexit__(None, None, None)\n",
        T_MW,
    ),
    (
        "mw transport: the one underneath decides what is swallowed",
        MW,
        "        return await self._inner.__aexit__(exc_type, exc, tb)\n",
        "        await self._inner.__aexit__(exc_type, exc, tb)\n        return None\n",
        T_MW,
    ),
    (
        "mw read: nothing private leaks through",
        MW,
        '        if name.startswith("_"):\n            raise AttributeError(name)\n        return getattr(self._inner, name)\n\n\nclass _Writes:',
        "        return getattr(self._inner, name)\n\n\nclass _Writes:",
        T_MW,
    ),
    (
        "mw write: nothing private leaks through",
        MW,
        '        if name.startswith("_"):\n            raise AttributeError(name)\n        return getattr(self._inner, name)\n\n\nclass AssumeComplete',
        "        return getattr(self._inner, name)\n\n\nclass AssumeComplete",
        T_MW,
    ),
    (
        "mc transport: a program's messages come through the door",
        MC,
        "    return AssumeComplete(_stdio_streams(params, log_path))\n",
        "    return _stdio_streams(params, log_path)\n",
        T_MW,
    ),
    # Remove the HTTP wrapper but keep the send permits on the underlying transport.
    (
        "mc transport: a web server's messages come through the door",
        MC,
        (
            "    return AssumeComplete(\n"
            "        _http_streams(url, headers=headers, timeout_s=timeout_s, auth=auth, permits=permits),\n"
            "        permits,\n"
            "    )"
        ),
        "    return _http_streams(url, headers=headers, timeout_s=timeout_s, auth=auth, permits=permits)",
        T_MW,
    ),
    (
        "mc transport: an SSE server's messages come through the door",
        MC,
        "    return AssumeComplete(\n        sse_client(\n",
        "    return (\n        sse_client(\n",
        T_MW,
    ),
    # Mutate filtering only. All retained records still pass through redaction.
    (
        "ma log: a refused sign-in is not logged as an error",
        MA,
        "        if isinstance(unwrap(exc), NeedsLogin):\n            return False",
        "        if False:\n            return False",
        T_AU,
    ),
    (
        "ma log: any other error is still logged",
        MA,
        "        if isinstance(unwrap(exc), NeedsLogin):\n            return False",
        "        if exc is not None:\n            return False",
        T_AU,
    ),
    (
        "ma log: a refused sign-in inside a group is not logged either",
        MA,
        "        if isinstance(unwrap(exc), NeedsLogin):\n            return False",
        "        if isinstance(exc, NeedsLogin):\n            return False",
        T_AU,
    ),
]
