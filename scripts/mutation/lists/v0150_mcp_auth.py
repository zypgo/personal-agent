"""Mutations for 0.15.0: signing in to MCP servers beyond a browser on this machine (what a restart must
not lose, the authorization server a secret may go to, an agent that signs in as itself, a pasted
sign-in, the client ID document) and the commands, doctor rows and web route around them.

Run: uv run python scripts/mutation/run.py scripts/mutation/lists/v0150_mcp_auth.py --timeout 120
Format and meaning: scripts/mutation/run.py.

0.15.0 的变异：在这台机器上的浏览器之外登录 MCP 服务器（重启不能丢的东西、密钥可以发往的授权服务器、
以自己身份登录的 agent、贴回来的登录、客户端 ID 文档），以及围绕它们的命令、医生检查项和网页路由。

运行：uv run python scripts/mutation/run.py scripts/mutation/lists/v0150_mcp_auth.py --timeout 120
格式和含义：scripts/mutation/run.py。
"""

# ruff: noqa

MA = "src/personal_agent/plugins/mcp_auth.py"
MH = "src/personal_agent/plugins/mcp.py"
CF = "src/personal_agent/config.py"
CM = "src/personal_agent/commands/mcp.py"
DO = "src/personal_agent/doctor.py"
WA = "src/personal_agent/channels/web/api.py"

T_HOSTED = ["tests/test_mcp_oauth_hosted.py"]
T_OAUTH = ["tests/test_mcp_oauth.py", "tests/test_mcp_oauth_hosted.py"]
T_CFG = ["tests/test_mcp_sign_in_config.py", "tests/test_mcp.py", "tests/test_config_template.py"]
T_CLI = ["tests/test_cli_mcp_sign_in.py", "tests/test_cli_mcp.py", "tests/test_cli_mcp_login.py"]
T_DOC = ["tests/test_doctor_mcp_sign_in.py", "tests/test_cli_mcp.py"]
T_WEB = ["tests/test_web_client_metadata.py"]
T_HARNESS = ["tests/test_conformance_client.py"]

M = [
    # ---- what a restart must not lose ------------------------------------------------------------
    (
        "ma restore: the place of the authorization server is put back",
        MA,
        "            self._restore(storage)\n",
        "            pass\n",
        T_HOSTED,
    ),
    # The SDK has already loaded the tokens. On missing or mismatched discovery, keep them instead
    # of clearing them.
    (
        "ma restore: tokens of an unknown origin are kept for a pinned server",
        MA,
        (
            "        tokens, client = ctx.current_tokens, ctx.client_info\n"
            "        if kept is None or tokens is None or client is None:"
        ),
        (
            "        tokens, client = ctx.current_tokens, ctx.client_info\n"
            "        if self._issuer is not None and tokens is not None and client is not None and (\n"
            "            kept is None or kept[1] is None\n"
            "            or not issuers_match(str(kept[1].issuer), self._issuer)\n"
            "        ):\n"
            "            return\n"
            "        if kept is None or tokens is None or client is None:"
        ),
        T_HOSTED + ["tests/test_v4_remote_auth.py"],
    ),
    (
        "ma restore: the discovery is read",
        MA,
        "        ctx.auth_server_url, ctx.oauth_metadata, ctx.protected_resource_metadata = kept",
        "        ctx.protected_resource_metadata = kept[2]",
        T_HOSTED,
    ),
    # Discovery moved into the same atomic write as the token and grant.
    (
        "ma token response: the place of the authorization server is remembered",
        MA,
        (
            '            data["discovery"] = self._discovery_record(\n'
            "                ctx.auth_server_url, ctx.oauth_metadata, ctx.protected_resource_metadata\n"
            "            )"
        ),
        '            data.pop("discovery", None)',
        T_HOSTED,
    ),
    (
        "ma expiry: a stored token is known to be stale after a restart",
        MA,
        "                self.context.token_expiry_time = expires_at - EXPIRY_MARGIN_S\n",
        "                pass\n",
        T_OAUTH,
    ),
    # ---- the authorization server a secret may go to ------------------------------------------------
    (
        "ma pin: without an issuer named nothing is checked",
        MA,
        "    if issuer is None:\n        return\n    found = context.oauth_metadata",
        "    if True:\n        return\n    found = context.oauth_metadata",
        T_HOSTED,
    ),
    (
        "ma pin: any metadata found is taken for the pinned server's",
        MA,
        "    if found is not None and issuers_match(str(found.issuer), issuer):",
        "    if found is not None:",
        T_HOSTED,
    ),
    (
        "ma pin: what was held is dropped when the server is not the pinned one",
        MA,
        "    context.oauth_metadata = None\n    context.clear_tokens()\n    if found is None:",
        "    if found is None:",
        T_HOSTED,
    ),
    (
        "ma pin: the first authorization server listed is taken, not the pinned one",
        MA,
        "            if issuers_match(server, self._issuer):",
        "            if True:",
        T_HOSTED,
    ),
    (
        "ma pin: the check is made before the sign-in begins",
        MA,
        (
            "        _require_pinned(self.context, self._issuer)\n"
            "        self._require_record()\n"
            "        self._check_initiator()"
        ),
        "        self._require_record()\n        self._check_initiator()",
        T_HOSTED,
    ),
    (
        "ma client: the issuer a registration is bound to is given to the SDK",
        MA,
        "            issuer=self._issuer,\n        )\n\n    async def get_client_info",
        "            issuer=None,\n        )\n\n    async def get_client_info",
        T_HOSTED,
    ),
    # ---- the client the provider issued ---------------------------------------------------------------
    (
        "ma client: a registered one is used",
        MA,
        "        if not self._client_id:\n            return None\n        method =",
        "        if True:\n            return None\n        method =",
        T_OAUTH + ["tests/test_cli_mcp_login.py"],
    ),
    (
        "ma client: a secret is presented the way the provider allows",
        MA,
        '        method = (self._auth_method or "client_secret_basic") if self._client_secret else "none"',
        '        method = "none"',
        T_HOSTED,
    ),
    (
        "ma client: the owner's configured client beats a stored one",
        MA,
        "        configured = self._preregistered()\n        if configured is not None:\n            return configured",
        "        configured = self._preregistered()\n        if False:\n            return configured",
        T_HOSTED,
    ),
    (
        "ma client: a registration made for another port is forgotten",
        MA,
        "            if stored.redirect_uris and wanted not in {str(uri) for uri in stored.redirect_uris}:",
        "            if False:",
        T_HOSTED,
    ),
    (
        "ma client: the secret is never written to the file",
        MA,
        '        data["client"] = client_info.model_dump(mode="json", exclude_none=True)\n',
        '        data["client"] = client_info.model_dump(mode="json", exclude_none=True)\n        data["client_secret"] = self._client_secret\n',
        T_HOSTED,
    ),
    # ---- a pasted sign-in --------------------------------------------------------------------------
    (
        "ma paste: a refusal in the pasted address is reported",
        MA,
        (
            '    if "error" in found:\n'
            '        raise OAuthFlowError("the provider refused authorization")'
        ),
        '    if False:\n        raise OAuthFlowError("the provider refused authorization")',
        T_HOSTED,
    ),
    (
        "ma paste: an answer with no code is turned down",
        MA,
        '    if not found.get("code"):\n        raise OAuthFlowError(\n            "there is no `code=`',
        '    if False:\n        raise OAuthFlowError(\n            "there is no `code=`',
        T_HOSTED,
    ),
    (
        "ma paste: only the query part of an address is read",
        MA,
        '        query = urlsplit(text).query if address else text.lstrip("?")',
        "        query = text",
        T_HOSTED,
    ),
    (
        "ma paste: nothing pasted is turned down",
        MA,
        '    if not text:\n        raise OAuthFlowError("nothing was pasted")',
        '    if False:\n        raise OAuthFlowError("nothing was pasted")',
        T_HOSTED,
    ),
    (
        "ma paste: the thread that reads is told to stop once the wait is over",
        MA,
        "        finally:\n            stop.set()\n        if text is None:",
        "        finally:\n            pass\n        if text is None:",
        T_HOSTED,
    ),
    (
        "ma read line: the wait ends when told to",
        MA,
        "    while not stop.is_set():\n        try:\n            ready, _, _ = select.select",
        "    while True:\n        try:\n            ready, _, _ = select.select",
        T_HOSTED,
    ),
    (
        "ma callback: the loopback keeps the iss the provider sent",
        MA,
        '                    code=query["code"], state=query.get("state"), iss=query.get("iss")\n                )\n            )\n        await self._reply(',
        '                    code=query["code"], state=query.get("state"), iss=None\n                )\n            )\n        await self._reply(',
        T_OAUTH,
    ),
    # ---- an agent that signs in as itself ---------------------------------------------------------------
    (
        "ma key: an RSA key signs with RS256",
        MA,
        '    if isinstance(key, rsa.RSAPrivateKey):\n        return "RS256"',
        '    if isinstance(key, rsa.RSAPrivateKey):\n        return "ES256"',
        T_HOSTED,
    ),
    (
        "ma key: a P-384 key signs with ES384",
        MA,
        '"secp384r1": "ES384"',
        '"secp384r1": "ES256"',
        T_HOSTED,
    ),
    (
        "ma key: a line break written as \\n in .env is read as one",
        MA,
        '    return value.replace("\\\\n", "\\n").strip()',
        "    return value.strip()",
        T_HOSTED + T_DOC,
    ),
    (
        "ma key: a key that cannot sign is refused with no key in the message",
        MA,
        '            "the private key is not a PEM private key without a passphrase"\n        ) from None',
        '            f"the private key is not a PEM private key without a passphrase: {pem}"\n        ) from None',
        T_HOSTED + T_DOC,
    ),
    (
        "ma client id document: it names no secret and no machine grant",
        MA,
        '        "token_endpoint_auth_method": "none",\n    }',
        '        "token_endpoint_auth_method": "client_secret_basic",\n    }',
        T_WEB + T_HOSTED,
    ),
    (
        "ma client id document: it is the document's own address that is the id",
        MA,
        '        "client_id": client_metadata_url,',
        '        "client_id": client_metadata_url + "?",',
        T_WEB + T_HOSTED,
    ),
    (
        "ma client id document: the redirect is the loopback the sign-in listens on",
        MA,
        '        "redirect_uris": [redirect_uri(port)],',
        '        "redirect_uris": [redirect_uri(33418)],',
        T_WEB,
    ),
    # ---- the hub ----------------------------------------------------------------------------------
    (
        "mh resolve: a variable that is not set",
        MH,
        "            value = self._environ.get(ref)\n            if not value:\n                raise McpStartError(",
        "            value = self._environ.get(ref)\n            if False:\n                raise McpStartError(",
        T_HOSTED + T_CLI,
    ),
    (
        "mh resolve: the client secret is read from the environment",
        MH,
        "        secret = need(cfg.oauth_client_secret_env) if cfg.oauth_client_secret_env else None",
        "        secret = None",
        T_HOSTED,
    ),
    (
        "mh resolve: the key is read from the environment",
        MH,
        "                key=need(cfg.oauth_private_key_env) if cfg.oauth_private_key_env else None,",
        "                key=None,",
        T_HOSTED,
    ),
    (
        "mh resolve: the pinned issuer reaches the stored client",
        MH,
        "                issuer=cfg.oauth_issuer,\n                port=self.config.oauth_port,",
        "                issuer=None,\n                port=self.config.oauth_port,",
        T_HOSTED,
    ),
    (
        "mh resolve: the client id document address reaches the provider",
        MH,
        "                client_metadata_url=self.config.client_metadata_url,",
        "                client_metadata_url=None,",
        T_HOSTED,
    ),
    (
        "mh login: an agent that signs in as itself is only proved, never waited for",
        MH,
        (
            '            if cfg.auth == "client_credentials":\n'
            "                return await prove(None, 0)"
        ),
        "            if False:\n                return await prove(None, 0)",
        T_HOSTED + T_CLI,
    ),
    (
        "mh login: a pasted sign-in opens no browser here",
        MH,
        "owner(mcp_auth.PastedCallback(ask), False), mcp_auth.LOGIN_WAIT_S",
        "owner(mcp_auth.PastedCallback(ask), True), mcp_auth.LOGIN_WAIT_S",
        T_HOSTED,
    ),
    # prove() adds the connection timeout. Remove only the extra time for pasting.
    (
        "mh login: a pasted sign-in waits as long as a sign-in may take",
        MH,
        "owner(mcp_auth.PastedCallback(ask), False), mcp_auth.LOGIN_WAIT_S",
        "owner(mcp_auth.PastedCallback(ask), False), 0",
        T_HOSTED,
    ),
    (
        "mh sign-in elsewhere: a sign-in made by another process is noticed",
        MH,
        "        return st.needs_login and self._mark(st.config.name) != st.login_mark",
        "        return False",
        T_HOSTED,
    ),
    (
        "mh sign-in elsewhere: the state of the file when the server failed is kept",
        MH,
        "            st.login_mark = self._mark(st.config.name)\n",
        "            pass\n",
        T_HOSTED,
    ),
    (
        "mh signed in: only a sign-in a person made counts",
        MH,
        '        return cfg.auth == "oauth" and mcp_auth.FileTokenStorage(self.auth_file(name)).signed_in()',
        "        return mcp_auth.FileTokenStorage(self.auth_file(name)).signed_in()",
        T_HOSTED + T_CLI,
    ),
    # ---- the configuration -----------------------------------------------------------------------------
    (
        "cf mcp: one way to sign in",
        CF,
        '        if self.auth != "none" and any(key.lower() == "authorization" for key in self.headers):',
        "        if False:",
        T_CFG,
    ),
    (
        "cf mcp: a program does not sign in",
        CF,
        '        if self.auth != "none" or self._oauth_settings():',
        "        if False:",
        T_CFG,
    ),
    (
        "cf mcp: settings of a sign-in need a sign-in",
        CF,
        '        if self.auth == "none":\n            if written:',
        '        if self.auth == "none" and False:\n            if written:',
        T_CFG,
    ),
    (
        "cf mcp: a variable name is not a secret",
        CF,
        '            if held is not None and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", held):',
        "            if False:",
        T_CFG + T_CLI,
    ),
    (
        "cf mcp: the issuer is an address of an authorization server",
        CF,
        "        if self.oauth_issuer is not None:\n            self._check_issuer(self.oauth_issuer)",
        "        if False:\n            self._check_issuer(self.oauth_issuer)",
        T_CFG,
    ),
    (
        "cf mcp: a plain http issuer is only for this machine",
        CF,
        '        if parts.scheme == "http" and host not in _LOOPBACK_HOSTS:\n            raise ValueError(\n                f"server {self.name!r}: `oauth_issuer` must be https "',
        '        if False:\n            raise ValueError(\n                f"server {self.name!r}: `oauth_issuer` must be https "',
        T_CFG,
    ),
    (
        "cf mcp: how a secret is presented needs a secret",
        CF,
        "        if self.oauth_auth_method and not self.oauth_client_secret_env:",
        "        if False:",
        T_CFG,
    ),
    (
        "cf mcp: a secret goes with the client it belongs to",
        CF,
        "            if secret and not self.oauth_client_id:",
        "            if False:",
        T_CFG,
    ),
    (
        "cf mcp: a secret is sent only to a named authorization server",
        CF,
        "            if secret and not self.oauth_issuer:",
        "            if False:",
        T_CFG + T_CLI,
    ),
    (
        "cf mcp: an agent that signs in as itself says who it is",
        CF,
        '        if not self.oauth_client_id:\n            raise ValueError(f"{where}: `client_credentials` needs an `oauth_client_id`")',
        '        if False:\n            raise ValueError(f"{where}: `client_credentials` needs an `oauth_client_id`")',
        T_CFG,
    ),
    (
        "cf mcp: an agent that signs in as itself names its authorization server",
        CF,
        '        if not self.oauth_issuer:\n            raise ValueError(\n                f"{where}: `client_credentials` sends a secret',
        '        if False:\n            raise ValueError(\n                f"{where}: `client_credentials` sends a secret',
        T_CFG + T_CLI,
    ),
    (
        "cf mcp: a secret or a key, one of them",
        CF,
        "        if secret == key:",
        "        if False:",
        T_CFG,
    ),
    (
        "cf mcp: a key is for an agent that signs in as itself",
        CF,
        "            if key:\n                raise ValueError(",
        "            if False:\n                raise ValueError(",
        T_CFG,
    ),
    (
        "cf mcp: the variables a sign-in reads are among those a server refers to",
        CF,
        "        for given in (self.oauth_client_secret_env, self.oauth_private_key_env):",
        "        for given in ():",
        T_CFG + T_DOC + T_HOSTED,
    ),
    (
        "cf mcp: the client id document is a file served over https",
        CF,
        '            parts.scheme != "https"\n            or not host',
        "            False\n            or not host",
        T_CFG,
    ),
    # ---- the commands -------------------------------------------------------------------------------------
    (
        "cm login: an agent that signs in as itself has no browser to open",
        CM,
        "        if by_itself and (paste or no_browser):",
        "        if False:",
        T_CLI,
    ),
    (
        "cm login: a pasted sign-in reads the terminal",
        CM,
        "                    ask=read_line if paste else None,",
        "                    ask=None,",
        T_CLI,
    ),
    (
        "cm login: a pasted sign-in says where to paste",
        CM,
        '            if paste:\n                say(\n                    "Open this address in a browser, on any machine',
        '            if False:\n                say(\n                    "Open this address in a browser, on any machine',
        T_CLI,
    ),
    (
        "cm login: an agent that signs in as itself says it checks, not signs in",
        CM,
        '        if by_itself:\n            say(f"Checking the credentials',
        '        if False:\n            say(f"Checking the credentials',
        T_CLI,
    ),
    (
        "cm add: a person's and an agent's sign-in are not both asked for",
        CM,
        "    if oauth and client_credentials:",
        "    if False:",
        T_CLI,
    ),
    (
        "cm add: client details without a sign-in are a usage error",
        CM,
        "    elif any((client_id, secret_env, key_env, issuer, auth_method, scope)):",
        "    elif False:",
        T_CLI,
    ),
    (
        "cm add: the variables to fill are named",
        CM,
        "            | {held for held in (secret_env, key_env) if held}",
        "            | set()",
        T_CLI,
    ),
    (
        "cm list: an agent that signs in as itself has nothing to sign in to",
        CM,
        '    if item.auth == "client_credentials":\n        return "as itself"',
        '    if False:\n        return "as itself"',
        T_CLI,
    ),
    # ---- the doctor -------------------------------------------------------------------------------------
    (
        "do mcp: a key that cannot sign is found out here",
        DO,
        '        if server.auth == "client_credentials" and key:',
        "        if False:",
        T_DOC,
    ),
    (
        "do mcp: the client id document is checked when one is named",
        DO,
        "    if cfg.mcp.client_metadata_url:\n        checks.append(_client_id_check(cfg))",
        "    if False:\n        checks.append(_client_id_check(cfg))",
        T_DOC,
    ),
    (
        "do mcp: a client id document that is not the one served is said",
        DO,
        '    if named.rstrip("/") != served:',
        "    if False:",
        T_DOC,
    ),
    (
        "do mcp: a client id document with nothing to serve it is said",
        DO,
        '    if not cfg.web.public_url:\n        return Check(\n            "mcp client id",',
        '    if False:\n        return Check(\n            "mcp client id",',
        T_DOC,
    ),
    (
        "do mcp: an agent that signs in as itself is said to",
        DO,
        (
            '                else "; client credentials configured"\n'
            '                if server.auth == "client_credentials"'
        ),
        '                else ""\n                if server.auth == "client_credentials"',
        T_DOC,
    ),
    # ---- the web page -------------------------------------------------------------------------------------
    (
        "wa client id document: nothing is served that the config does not ask for",
        WA,
        '        if not mcp.client_metadata_url:\n            raise HTTPException(404, "Not found.")',
        '        if False:\n            raise HTTPException(404, "Not found.")',
        T_WEB,
    ),
    (
        "wa client id document: it is served at the address that is written down",
        WA,
        '            Route("/oauth/client-metadata.json", self.client_metadata),',
        '            Route("/oauth/client.json", self.client_metadata),',
        T_WEB,
    ),
    (
        "wa client id document: it is the configured address that is the client id",
        WA,
        "            client_metadata_document(mcp.client_metadata_url, mcp.oauth_port),",
        '            client_metadata_document(mcp.client_metadata_url + "x", mcp.oauth_port),',
        T_WEB,
    ),
    # ---- the harness ------------------------------------------------------------------------------------
    # Authorization routing now also checks the scored version. Keep that restriction.
    (
        "harness: a sign-in scenario is answered by the sign-in path",
        "scripts/conformance_client.py",
        '    if name.startswith("auth/") and any(valid_case(name, version) for version in SCORED):',
        '    if name.startswith("auth0/") and any(valid_case(name, version) for version in SCORED):',
        T_HARNESS,
    ),
    (
        "harness: what a scenario hands over as a client is used",
        "scripts/conformance_client.py",
        '        oauth_issuer=given.get("issuer") or None,\n    )\n    storage',
        "        oauth_issuer=None,\n    )\n    storage",
        T_HARNESS,
    ),
]
