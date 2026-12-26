"""Run the pinned client checks serially in a fresh macOS sandbox per case.

The caller provides an already verified, read-only, production-only npm tree. Nothing
is installed here. Only the supervisor binds sockets. Client and runner output are
processed in memory. Neither raw diagnostics nor the runner's context are published.
"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import re
import resource
import select
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
from collections import Counter
from contextlib import ExitStack
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from conformance_cases import (
    AUTH_COUNTERS,
    EXTRA_TOTAL,
    EXTRAS,
    JWT_CASE,
    LEGACY,
    MODERN,
    NEGATIVE,
    SCORED,
    required_checks,
    slots,
    valid_case,
    valid_ports,
)

HERE = Path(__file__).resolve().parent
# Only named, inapplicable checks in the pinned release may be skipped. Keep them
# visible. The modern client uses discovery instead of the two legacy messages.
OPTIONAL = {
    "request-metadata": {
        (
            f"sep-2575-client-declares-{feature}-capability",
            f"ClientDeclares{feature.title()}Capability",
        )
        for feature in ("roots", "sampling", "elicitation")
    },
    "http-standard-headers": {
        ("sep-2243-client-includes-standard-headers", f"ClientMcpMethodHeader_{method}")
        for method in ("initialize", "notifications_initialized")
    },
}
# @modelcontextprotocol/conformance@0.2.0, release tag 42652fa9. Production
# npm ci --offline --ignore-scripts --omit=dev --no-bin-links, modes 0500/0400.
TREE = "e83d16c98facced603a0ddd794db9ac6c8ddbfc5e45c15c91015f102e680624e"
NODE_SHA = "c583851fc85e4618b2374cda13399d59d373ad7cebfc4b55160820b88dcce67b"
SB = Path("/usr/bin/sandbox-exec")
LSOF = Path("/usr/sbin/lsof")
PYTHON = Path(sys.executable)
BASE = Path(sys.base_prefix)
SITE = (
    PYTHON.parent.parent
    / "lib"
    / f"python{sys.version_info.major}.{sys.version_info.minor}"
    / "site-packages"
)
LIMITS = {"CORE": 0, "CPU": 45, "FSIZE": 64 * 1024 * 1024, "NOFILE": 192}
# Minimal source closure for this client's imports. Never grant the child a checkout.
SOURCE = [
    "__init__",
    "clock",
    "config",
    "db",
    "parsing",
    "paths",
    "validation",
    "channels/__init__",
    "channels/dingtalk/__init__",
    "channels/dingtalk/config",
    "channels/feishu/__init__",
    "channels/feishu/config",
    "collaboration/__init__",
    "collaboration/models",
    "collaboration/schema",
    "core/__init__",
    "core/approvals",
    "core/artifact_config",
    "core/events",
    "core/inbox",
    "core/media",
    "core/sessions",
    "execution/__init__",
    "execution/models",
    "execution/schema",
    "nodes/__init__",
    "nodes/schema",
    "orchestration/__init__",
    "orchestration/artifact_schema",
    "orchestration/models",
    "orchestration/schema",
    "orchestration/thread_schema",
    "plugins/__init__",
    "plugins/mcp_auth",
    "plugins/mcp_conn",
    "plugins/mcp_convert",
    "plugins/mcp_form",
    "plugins/mcp_input",
    "plugins/mcp_skills",
    "plugins/mcp_tasks",
    "plugins/mcp_wire",
    "security/__init__",
    "security/redact",
    "security/sanitize",
    "vault/__init__",
    "vault/schema",
]
FIXTURE = (
    "conformance_cases.py",
    "conformance_client.py",
    "conformance_peer.py",
    "conformance_loopback.cjs",
    "conformance_privacy.cjs",
)


class StopBatch(Exception):
    """The only diagnostics safe to display are local, constant category names."""


def require(condition, category="isolation"):
    if not condition:
        raise StopBatch(category)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verify_tree(root):
    require(root.is_absolute() and root.resolve() == root, "runner-path")
    rows = []
    for p in [root, *sorted(root.rglob("*"))]:
        info = p.lstat()
        if stat.S_ISDIR(info.st_mode):
            require(stat.S_IMODE(info.st_mode) == 0o500, "writable-directory")
        else:
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "file-type")
            require(stat.S_IMODE(info.st_mode) == 0o400, "writable-file")
            rows.append([p.relative_to(root).as_posix(), digest(p), 0o400])
    manifest = json.dumps(rows, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    require(
        len(rows) == 4171 and hashlib.sha256(manifest.encode()).hexdigest() == TREE, "runner-tree"
    )


def inputs():
    require(sys.flags.isolated and sys.flags.no_site and sys.flags.dont_write_bytecode, "entry")
    require(sys.platform == "darwin" and os.getuid() != 0, "platform")
    require(os.uname().release == "27.3.0" and os.uname().machine == "arm64", "platform")
    node = Path(os.environ["CONFORMANCE_NODE"]).resolve(strict=True)
    root = Path(os.environ["CONFORMANCE_DIR"])
    require(digest(node) == NODE_SHA, "node-22.14.0")
    require(
        digest(SB) == "a78da0a30c6bf4dba6f1e21b5b25fbeaf2ec66b3e359acefd4a5f41eb57be6b5", "sandbox"
    )
    require(PYTHON.resolve() == BASE / "bin/python3.13" and SITE.resolve() == SITE, "interpreter")
    verify_tree(root)
    return node, root


def stage(target):
    target.mkdir(mode=0o700)
    source = HERE.parent / "src/personal_agent"
    copies = {HERE / name: target / name for name in FIXTURE}
    copies.update(
        {source / f"{module}.py": target / "personal_agent" / f"{module}.py" for module in SOURCE}
    )
    for path, copy in copies.items():
        require(path.resolve() == path and path.is_file(), "source")
        copy.parent.mkdir(parents=True, exist_ok=True)
        copy.write_bytes(path.read_bytes())
        copy.chmod(0o400)
    hashes = {(path, copy): digest(copy) for path, copy in copies.items()}
    require(all(digest(path) == sha for (path, _), sha in hashes.items()), "source-changed")
    return hashes


def verify_fixture(fixture, hashes):
    # Swarm development may continue in the checkout. The child only has the
    # original frozen inputs. A mutation in that actual input set stops the batch.
    actual = {p for p in fixture.rglob("*") if p.is_file() or p.is_symlink()}
    require(actual == {copy for _, copy in hashes}, "fixture-files")
    for (_, copy), sha in hashes.items():
        info = copy.lstat()
        require(
            copy.resolve() == copy
            and stat.S_ISREG(info.st_mode)
            and info.st_nlink == 1
            and stat.S_IMODE(info.st_mode) == 0o400
            and digest(copy) == sha,
            "fixture-changed",
        )


def confined_path(path):
    require(re.fullmatch(r"/[A-Za-z0-9 ./_-]*", str(path)) and ".." not in path.parts, "path")
    return f'"{path}"'


def profile(node, root, fixture, work, ports, *, python_only=False, read_only=False):
    """No general network, Mach lookup, fork, executable or shared home access."""
    actual = PYTHON.resolve()
    files = [
        node,
        PYTHON,
        BASE / "bin/python",
        actual,
        Path("/bin/sh"),
        Path("/bin/bash"),
        Path("/dev/random"),
        Path("/dev/urandom"),
        Path("/private/etc/localtime"),
    ]
    dirs = [
        fixture,
        work,
        root,
        SITE,
        BASE / "lib",
        *(
            Path(p)
            for p in (
                "/usr/lib",
                "/System/Library",
                "/Library/Apple",
                "/private/var/db/dyld",
                "/private/var/db/timezone",
                "/private/var/select/sh",
            )
        ),
    ]
    parents = sorted({parent for path in files + dirs for parent in path.parents})
    rules = [
        "(version 1)",
        "(deny default)",
        '(import "dyld-support.sb")',
        '(allow file-read* file-test-existence (literal "/"))',
        '(allow file-read* file-test-existence file-write-data (literal "/dev/null") (literal "/dev/zero"))',
        "(allow sysctl-read)",
        "(allow signal (target self))",
        "(deny mach-lookup)",
        "(deny network*)",
        "(allow file-read-metadata file-test-existence "
        + " ".join(f"(literal {confined_path(p)})" for p in parents)
        + ")",
        "(allow file-read* file-test-existence file-map-executable "
        + " ".join(f"(literal {confined_path(p)})" for p in files)
        + " "
        + " ".join(f"(subpath {confined_path(p)})" for p in dirs)
        + ")",
        '(allow file-write* (literal "/dev/null"))'
        if read_only
        else f'(allow file-write* (literal "/dev/null") (subpath {confined_path(work)}))',
        f"(deny file-read* file-test-existence (subpath {confined_path(BASE / 'lib/python3.13/site-packages')}))",
    ]
    edges = [(SB, actual if python_only else node)]
    if ports:
        require(not python_only)
        edges += [
            (node, Path("/bin/sh")),
            (Path("/bin/sh"), Path("/bin/bash")),
            (Path("/bin/sh"), actual),
            (Path("/bin/bash"), actual),
        ]
        rules.append(f"(allow process-fork (process-path {confined_path(node)}))")
        for port in ports:
            require(type(port) is int and 1024 <= port < 65536 and port != 33418)
            rules.extend(
                [
                    f'(allow network-inbound (require-all (process-path {confined_path(node)}) (local tcp4 "localhost:{port}")))',
                    f'(allow network-outbound (require-all (process-path {confined_path(actual)}) (remote tcp4 "localhost:{port}")))',
                ]
            )
    for caller, target in edges:
        rules.append(
            f"(allow process-exec (require-all (process-path {confined_path(caller)}) (literal {confined_path(target)})))"
        )
    rules.append("(deny network-bind)")
    return "\n".join(rules)


def environment(work):
    for key in ("home", "tmp", "data"):
        (work / key).mkdir(parents=True, mode=0o700)
    return dict(
        PATH="/usr/bin:/bin",
        TZ="UTC",
        LANG="en_US.UTF-8",
        NO_PROXY="*",
        HOME=str(work / "home"),
        PA_HOME=str(work / "data"),
        TMPDIR=str(work / "tmp"),
        XDG_CACHE_HOME=str(work / "tmp"),
        XDG_CONFIG_HOME=str(work / "home"),
        PYTHONDONTWRITEBYTECODE="1",
        PYTHONNOUSERSITE="1",
    )


def constrain():
    for name, limit in LIMITS.items():
        resource.setrlimit(getattr(resource, "RLIMIT_" + name), (limit, limit))


def privacy_probe(node, root, fixture, work, env):
    """Exercise the privacy guard with a harmless marker and no network permission."""
    code = r"""
const fs = require('node:fs');
const fail = () => process.exit(78);
const guard = require('./conformance_privacy.cjs')(fail);
const marker = 'private-placeholder';
const context = {MCP_CONFORMANCE_CONTEXT:JSON.stringify({marker})};
console.error('With context: ' + context.MCP_CONFORMANCE_CONTEXT);
guard.deliver(context, {end(data, complete) {
  if (data.toString() !== 'GO\n' + JSON.stringify({marker}) + '\n') fail();
  complete();
  if (data.some(Boolean)) fail();
}});
if ('MCP_CONFORMANCE_CONTEXT' in context || 'MCP_CONFORMANCE_CONTEXT' in process.env) fail();
try { fs.writeFileSync(process.env.TMPDIR + '/blocked', marker); fail(); }
catch (e) { if (!['EACCES','EPERM'].includes(e.code)) fail(); }
console.log(JSON.stringify([{id:'token-request', status:'SUCCESS', details:{marker}}]));
if (!guard.complete()) fail();
"""
    policy = profile(node, root, fixture, work, [], read_only=True)
    result = subprocess.run(
        [SB, "-p", policy, node, "--no-addons", "-e", code],
        cwd=fixture,
        env=env,
        stdin=subprocess.DEVNULL,
        close_fds=True,
        capture_output=True,
        timeout=10,
        preexec_fn=constrain,
    )
    require(
        result.returncode == 0
        and not result.stderr
        and result.stdout == b'[{"id":"token-request","status":"SUCCESS"}]\n',
        "private-output-check",
    )


def preflight(node, root, fixture, parent, *, ephemeral=False):
    code = """
import os,sys,importlib.metadata as md
sys.path[:0]=[os.getcwd(),sys.argv[1]]
from conformance_peer import Gate, no_extra_sockets
from conformance_cases import JWT_CASE
assert no_extra_sockets()
signed = sys.argv[2] == "signed"
gate = Gate(JWT_CASE if signed else "tools_call", "2026-07-28",
            [49322,49323] if signed else [49323], "http://localhost:49323/mcp")
gate.install()
import conformance_client, conformance_cases
if signed:
    assert "MCP_CONFORMANCE_CONTEXT" not in os.environ
    assert md.version("cryptography") == "50.0.2" and md.version("PyJWT") == "2.15.1"
    assert conformance_client.handler(JWT_CASE) is conformance_client.sign_in_scenario
for package,version in (("mcp","2.4.1"),("mcp-types","2.4.1"),("httpx2","2.16.0"),("httpcore2","2.16.0"),("openai-agents","0.24.0")):
    assert md.version(package)==version
for names in conformance_cases.SCORED.values():
    assert all(conformance_client.handler(name) for name in names)
assert not gate.blocked and not gate.connected and no_extra_sockets()
"""
    with tempfile.TemporaryDirectory(dir=parent) as temp:
        work = Path(temp)
        env = environment(work)
        if ephemeral:
            privacy_probe(node, root, fixture, work, env)
        for python_only, argv in (
            (True, [PYTHON, "-IBS", "-c", code, SITE, "signed" if ephemeral else "plain"]),
            (False, [node, "--no-addons", "--check", "./conformance_loopback.cjs"]),
        ):
            policy = profile(
                node, root, fixture, work, [], python_only=python_only, read_only=ephemeral
            )
            proc = subprocess.run(
                [SB, "-p", policy, *argv],
                cwd=fixture,
                env=env,
                close_fds=True,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=15,
                preexec_fn=constrain,
            )
            if proc.returncode or proc.stdout or proc.stderr:
                raise StopBatch("python-preflight" if python_only else "node-preflight")


def processes(kind, pid):
    require(pid > 1)
    buf = (ctypes.c_int * 8)()
    library = ctypes.CDLL("/usr/lib/libproc.dylib")
    n = getattr(library, kind)(pid, buf, ctypes.sizeof(buf))
    require(0 <= n < len(buf))
    return set(buf[:n])


def group(pid):
    return processes("proc_listpgrppids", pid)


def children(pid):
    return processes("proc_listchildpids", pid)


def verify_chain(node, pid, client):
    require(group(pid) == {pid, client} and children(pid) == {client} and not children(client))
    for child, path in ((pid, node), (client, PYTHON.resolve())):
        require(os.getpgid(child) == os.getsid(child) == pid)
        buf = ctypes.create_string_buffer(4096)
        require(ctypes.CDLL("/usr/lib/libproc.dylib").proc_pidpath(child, buf, len(buf)) > 0)
        require(Path(os.fsdecode(buf.value)) == path)


def lsof(env, args, *, empty=False):
    probe = subprocess.run(
        [LSOF, "-nPl", "-M", "-a", *args, "-FpfntT"],
        env=env,
        cwd=env["HOME"],
        timeout=3,
        stdin=subprocess.DEVNULL,
        capture_output=True,
    )
    require(not probe.stderr and len(probe.stdout) <= 4096)
    require(probe.returncode == int(empty) and bool(probe.stdout) != empty)
    return [
        line
        for line in probe.stdout.decode().splitlines()
        if not line.startswith(("TQR", "TQS", "TQL", "TQC"))
    ]


def bound(stack, env):
    sock = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_STREAM))
    require(
        all(
            not sock.getsockopt(socket.SOL_SOCKET, opt)
            for opt in (socket.SO_REUSEADDR, socket.SO_REUSEPORT)
        )
    )
    sock.bind(("127.0.0.1", 0))
    addr, port = sock.getsockname()
    fd = sock.fileno()
    require(addr == "127.0.0.1" and 2 < fd < 192 and not sock.get_inheritable())
    state = lsof(env, ["-p", str(os.getpid()), "-d", str(fd), "-iTCP"])
    require(state == [f"p{os.getpid()}", f"f{fd}", "tIPv4", f"n127.0.0.1:{port}", "TST=CLOSED"])
    return {"fd": fd, "port": port}


def verify_listeners(pid, expected, env):
    for flags in (["-iTCP", "-sTCP:LISTEN"], ["-i"]):
        lines = lsof(env, ["-g", str(pid), *flags])
        require(lines[0] == f"p{pid}" and len(lines) == 1 + 4 * len(expected), "listener-count")
        actual = {tuple(lines[i : i + 4]) for i in range(1, len(lines), 4)}
        require(
            actual
            == {
                (f"f{x['fd']}", "tIPv4", f"n127.0.0.1:{x['port']}", "TST=LISTEN") for x in expected
            },
            "listener-address",
        )


def stop(proc, env):
    if proc.poll() is None or group(proc.pid):
        os.killpg(proc.pid, signal.SIGTERM)
        end = time.monotonic() + 2
        while time.monotonic() < end:
            if proc.poll() is not None and not group(proc.pid):
                break
            time.sleep(0.02)
        if proc.poll() is None or group(proc.pid):
            os.killpg(proc.pid, signal.SIGKILL)
    proc.wait(timeout=2)
    for stream in (proc.stdin, proc.stdout, proc.stderr):
        stream.close()
    deadline = time.monotonic() + 2
    while group(proc.pid) and time.monotonic() < deadline:
        time.sleep(0.02)
    require(not group(proc.pid) and not children(os.getpid()), "cleanup")
    lsof(env, ["-g", str(proc.pid), "-i"], empty=True)


def supervise(proc, env, plan, deadline):
    # stdout is solely the official --verbose JSON. The shim uses line-framed events on stderr.
    pipes = {proc.stdout, proc.stderr}
    out, err, partial = bytearray(), bytearray(), b""
    events = []
    while pipes:
        left = deadline - time.monotonic()
        require(left > 0, "deadline")
        readable, _, _ = select.select(list(pipes), [], [], left)
        require(readable, "deadline")
        for stream in readable:
            chunk = os.read(stream.fileno(), 16384)
            if not chunk:
                pipes.remove(stream)
                continue
            if stream == proc.stdout:
                out.extend(chunk)
                require(len(out) <= 2 * 1024 * 1024, "output-limit")
                continue
            err.extend(chunk)
            require(len(err) <= 256 * 1024, "diagnostic-limit")
            partial += chunk
            while b"\n" in partial:
                line, partial = partial.split(b"\n", 1)
                if not line.startswith(b"@conformance "):
                    continue
                event = json.loads(line.removeprefix(b"@conformance "))
                require(event["event"] != "blocked", "guard-blocked")
                require(
                    len(events) < 3 and event["event"] == ("ready", "result", "exit")[len(events)],
                    "lifecycle",
                )
                if not events:
                    verify_chain(Path(proc.args[3]), proc.pid, event["pid"])
                    verify_listeners(proc.pid, plan["slots"], env)
                    proc.stdin.write(b"GO\n")
                    proc.stdin.flush()
                events.append(event)
    status = proc.wait(timeout=max(0, deadline - time.monotonic()))
    require(
        len(events) == 3 and events[2] == {"event": "exit", "finished": True, "closed": True},
        "incomplete",
    )
    require(b"CLIENT TIMED OUT" not in err and b"Client timed out" not in err, "timeout")
    return assess(plan["name"], plan["revision"], status, events[1], json.loads(out))


def consent_observed(name, version, evidence):
    """Check the local evidence independently of the official score."""
    if not name.startswith("auth/"):
        require(evidence is None, "unexpected-auth")
        return True
    require(
        isinstance(evidence, dict)
        and evidence.keys() == set(AUTH_COUNTERS)
        and all(type(v) is int and 0 <= v <= 512 for v in evidence.values()),
        "auth-evidence",
    )
    step = name == "auth/scope-step-up"
    migration = name == "auth/authorization-server-migration"
    retry = name == "auth/scope-retry-limit"
    login = version == LEGACY and (step or retry)
    if not (step or migration or retry):
        no_code = name in (
            JWT_CASE,
            "auth/client-credentials-basic",
            "auth/resource-mismatch",
            "auth/metadata-issuer-mismatch",
        )
        if evidence["authorize"] != int(not no_code) or evidence["token"] != int(
            name not in NEGATIVE
        ):
            return False
    if (step or migration or retry) and not (
        evidence["http_401"] == 1 + migration
        and evidence["http_403"] == int(step or retry)
        and evidence["register"] == 1 + migration
        and evidence["authorize"] == evidence["token"] == 1 + (step or migration)
    ):
        return False
    return (
        evidence["actor_checks"] >= 2 * (step + migration + login)
        and evidence["refused"] <= int(retry)
        and evidence["login_yes"] == int(login)
        and evidence["list_resumed"] == login + migration
        and evidence["scope_yes"]
        == evidence["scope_union"]
        == evidence["call_resumed"]
        == int(step)
        and evidence["issuer_yes"] == evidence["issuer_changed"] == int(migration)
    )


def assess(name, version, code, peer, checks):
    require(valid_case(name, version), "scenario")
    require(type(code) is int and code in (0, 1), "exit")
    require(peer["status"] in ("complete", "rejected", "failed"), "client-status")
    require(peer["code"] == int(peer["status"] != "complete"), "client-exit")
    require(peer["negotiated"] in (version, None), "revision")
    require(isinstance(checks, list) and 0 < len(checks) <= 1000, "missing-checks")
    ids = {}
    validated = 0
    optional = set()
    for check in checks:
        identifier, state = check["id"], check["status"]
        require(re.fullmatch(r"[A-Za-z0-9_./$-]{1,160}", identifier), "check-id")
        require(state in ("SUCCESS", "FAILURE", "WARNING", "INFO", "SKIPPED"), "check-status")
        if state == "SKIPPED" and (identifier, check.get("name")) in OPTIONAL.get(name, ()):
            optional.add(check["name"])
        if identifier == "wire-schema-valid":
            require(not validated, "duplicate-wire-check")
            validated = check["details"]["messagesValidated"]
            require(type(validated) is int and validated > 0, "empty-wire-check")
        ids.setdefault(identifier, Counter())[state] += 1
    states = Counter(c["status"] for c in checks)
    required = Counter(required_checks(name, version))
    missing = sorted(k for k, n in required.items() if ids.get(k, {}).get("SUCCESS", 0) < n)
    clean = peer["status"] == "complete" and peer["negotiated"] == version
    refused = name in NEGATIVE and peer["status"] == "rejected"
    if name.startswith("auth/") and name in NEGATIVE:
        clean = False
    observed = consent_observed(name, version, peer.get("auth"))
    passed = (
        (clean or refused)
        and observed
        and code == 0
        and not missing
        and "wire-schema-harness-error" not in ids
        and not (states["FAILURE"] or states["WARNING"] or states["SKIPPED"] != len(optional))
    )
    return {
        "scenario": name,
        "version": version,
        "scored": name in SCORED[version],
        "passed": passed,
        "exit": code,
        "client": peer["status"],
        "auth": peer.get("auth"),
        "consent_verified": observed if name.startswith("auth/") else None,
        "category": peer.get("category"),
        "negotiated": peer["negotiated"],
        "requests": peer["requests"],
        "connections": peer["connections"],
        "wire_messages": validated,
        "harness_error": "wire-schema-harness-error" in ids,
        "counts": states,
        "checks": ids,
        "missing_success": missing,
        "optional_skipped": sorted(optional),
    }


def run_case(name, revision, node, root, fixture, parent):
    require(valid_case(name, revision), "scenario")
    start = time.monotonic()
    before = os.listdir("/dev/fd")
    with tempfile.TemporaryDirectory(dir=parent) as folder:
        work = Path(folder)
        env = environment(work)
        with ExitStack() as stack:
            endpoints = [bound(stack, env) for _ in range(slots(name))]
            ports = [s["port"] for s in endpoints]
            require(valid_ports(ports, name))
            plan = dict(
                slots=endpoints, name=name, revision=revision, python=str(PYTHON), site=str(SITE)
            )
            policy = profile(node, root, fixture, work, ports, read_only=name == JWT_CASE)
            cmd = [
                SB,
                "-p",
                policy,
                node,
                "--no-addons",
                "--require",
                fixture / "conformance_loopback.cjs",
                root / "dist/index.js",
                "client",
                "--command",
                "exec conformance-client",
                "--scenario",
                name,
                "--spec-version",
                revision,
                "--verbose",
                "--timeout",
                "30000",
            ]
            if name in EXTRAS or name == JWT_CASE:
                cmd.append("--force")
            proc = subprocess.Popen(
                cmd,
                cwd=fixture,
                env={**env, "CONFORMANCE_PLAN": json.dumps(plan)},
                close_fds=True,
                pass_fds=tuple(s["fd"] for s in endpoints),
                preexec_fn=constrain,
                start_new_session=True,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            try:
                stack.close()
                result = supervise(proc, env, plan, start + 45)
            finally:
                stop(proc, env)
                if name == JWT_CASE:
                    require(
                        set(work.rglob("*")) == {work / n for n in ("home", "data", "tmp")},
                        "private-files",
                    )
    require(not work.exists() and sorted(os.listdir("/dev/fd")) == sorted(before), "cleanup")
    return dict(result, elapsed_ms=round((time.monotonic() - start) * 1000), cleaned=True)


def select_cases(version, name, group_name, *, extras=False, ephemeral=False):
    require(ephemeral == (name == JWT_CASE), "ephemeral-key-option")
    if ephemeral:
        require(version in SCORED, "ephemeral-key-revision")
    if name is not None:
        require(group_name == "all" and not extras, "scenario-options")
        chosen = version or MODERN
        require(valid_case(name, chosen), "unsupported-case")
        return [(chosen, name)]
    chosen_versions = (version,) if version else tuple(SCORED)
    return [
        (v, n)
        for auth in (False, True)
        for v in chosen_versions
        for n in (SCORED[v] + EXTRAS if extras else SCORED[v])
        if n.startswith("auth/") == auth and group_name in ("all", "auth" if auth else "plain")
    ]


def main():
    parser = argparse.ArgumentParser(
        description="Isolated MCP client conformance, release 0.2.0.", allow_abbrev=False
    )
    parser.add_argument("--scenario")
    parser.add_argument("--spec-version", choices=list(SCORED))
    parser.add_argument("--group", choices=["all", "plain", "auth"], default="all")
    parser.add_argument(
        "--ephemeral-key",
        action="store_true",
        help="Permit one explicitly named client-credentials-jwt case at one explicit revision.",
    )
    parser.add_argument(
        "--include-extras",
        action="store_true",
        help="Include the two separately reported, key-free extension scenarios per revision.",
    )
    parser.add_argument(
        "--check", action="store_true", help="Check inputs and imports without opening sockets."
    )
    args = parser.parse_args()
    cases = select_cases(
        args.spec_version,
        args.scenario,
        args.group,
        extras=args.include_extras,
        ephemeral=args.ephemeral_key,
    )
    node, root = inputs()
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="conformance-") as temp:
        parent = Path(temp).resolve()
        fixture = parent / "fixture"
        hashes = stage(fixture)
        manifest = {copy.relative_to(fixture).as_posix(): sha for (_, copy), sha in hashes.items()}
        source_sha = hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()
        preflight(node, root, fixture, parent, ephemeral=args.ephemeral_key)
        if args.check:
            print(
                json.dumps({"release": "0.2.0", "preflight": True, "listeners": 0, "executed": 0})
            )
            return 0
        results = []
        for version, name in cases:
            require(time.monotonic() - started < 1800, "batch-deadline")
            verify_fixture(fixture, hashes)
            row = run_case(name, version, node, root, fixture, parent)
            verify_fixture(fixture, hashes)
            row["source_sha256"] = source_sha
            print(json.dumps(row, sort_keys=True), flush=True)
            results.append(row)
        current = all(
            path.is_file() and path.resolve() == path and digest(path) == sha
            for (path, _), sha in hashes.items()
        )
        for version, names in SCORED.items():
            subset = [row for row in results if row["version"] == version]
            if not subset:
                continue
            scored = [row for row in subset if row["scored"]]
            print(
                json.dumps(
                    {
                        "version": version,
                        "source_matches_workspace": current,
                        "required": len(names),
                        "passed": sum(r["passed"] for r in scored),
                        "failed": sum(not r["passed"] for r in scored),
                        "not_run": len(names) - len(scored),
                        "extra_run": len(subset) - len(scored),
                        "extra_passed": sum(r["passed"] for r in subset if not r["scored"]),
                        "extra_failed": sum(not r["passed"] for r in subset if not r["scored"]),
                        "extra_not_run": EXTRA_TOTAL - (len(subset) - len(scored)),
                        "extra_total": EXTRA_TOTAL,
                    }
                ),
                flush=True,
            )
    return int(not current or not all(row["passed"] for row in results))


def interrupted(_signum, _frame):
    raise StopBatch("interrupted")


if __name__ == "__main__":
    os.umask(0o077)
    for signum in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, interrupted)
    try:
        sys.exit(main())
    except StopBatch as error:
        print(json.dumps({"stopped": str(error)}), file=sys.stderr)
        sys.exit(2)
    except Exception as error:
        print(json.dumps({"stopped": type(error).__name__}), file=sys.stderr)
        sys.exit(2)
