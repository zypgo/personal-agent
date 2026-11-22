"""Properties of the security layers, checked on generated input rather than on the examples we
thought of: whatever the text or the address looks like, the decision must not get *more*
permissive than the rules say, and nothing may raise.

(Each property states the one thing it protects; the example-based tests next to it stay as the
readable specification.)

安全层的性质，用生成的输入来检查，而不是用我们想到的那些例子：不管文字或者地址看起来是什么样，决定都
不能比规则说的*更*宽松，而且任何东西都不能抛出异常。

（每一条性质，说明它保护的那一件事；它旁边基于例子的测试，仍然作为可读的规格保留。）
"""

from __future__ import annotations

import dataclasses
import ipaddress
import itertools
import re
import socket
import time

import httpx
import pytest
from hypothesis import HealthCheck, assume, given, settings
from hypothesis import strategies as st

from personal_agent.config import PolicyConfig
from personal_agent.security.floors import check_command, command_positions, normalize
from personal_agent.security.policy import (
    ESCALATE_WHEN_TAINTED,
    Decision,
    Policy,
    ToolCall,
    Verdict,
    matches,
)
from personal_agent.security.redact import find_secrets, injection_hints, redact
from personal_agent.security.sanitize import fenced, hides_text, strip_invisible
from personal_agent.security.ssrf import (
    _NEVER_NETWORKS,
    Blocked,
    NetPolicy,
    check_url,
    resolve_checked,
)
from personal_agent.tools.base import Category

# ====================================================================================================
# Network policy
# 网络策略
# ====================================================================================================
ipv4 = st.integers(0, 2**32 - 1).map(ipaddress.IPv4Address)
never_v4 = st.sampled_from(
    [n for n in _NEVER_NETWORKS if isinstance(n, ipaddress.IPv4Network)]
).flatmap(lambda net: st.integers(int(net[0]), int(net[-1])).map(ipaddress.IPv4Address))
private_v4 = st.sampled_from(
    [
        ipaddress.ip_network(n)
        for n in ("10.0.0.0/8", "127.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
    ]
).flatmap(lambda net: st.integers(int(net[0]), int(net[-1])).map(ipaddress.IPv4Address))


def wrapped(v4: ipaddress.IPv4Address) -> list[ipaddress.IPv6Address]:
    """Every IPv6 spelling of an IPv4 address that the standards define.

    标准定义的、一个 IPv4 地址的每一种 IPv6 写法。
    """
    n = int(v4)
    return [
        # ::ffff:a.b.c.d（映射的）
        ipaddress.IPv6Address((0xFFFF << 32) | n),  # ::ffff:a.b.c.d (mapped)
        # ::ffff:0:a.b.c.d（转换的）
        ipaddress.IPv6Address((0xFFFF << 48) | n),  # ::ffff:0:a.b.c.d (translated)
        ipaddress.IPv6Address((0x0064 << 112) | (0xFF9B << 96) | n),  # 64:ff9b::a.b.c.d (NAT64)
        ipaddress.IPv6Address((0x2002 << 112) | (n << 80) | 1),  # 6to4
    ]


EVERYTHING = NetPolicy(
    allow_hosts=frozenset({"h"}),
    allow_nets=(ipaddress.ip_network("0.0.0.0/0"), ipaddress.ip_network("::/0")),
)


@given(ipv4)
def test_wrapping_an_address_in_ipv6_never_makes_it_more_reachable(v4):
    policy = NetPolicy()
    if policy.check("h", v4) is not None:
        for form in wrapped(v4):
            assert policy.check("h", form) is not None, f"{v4} got through as {form}"


@given(st.one_of(never_v4, never_v4.flatmap(lambda v4: st.sampled_from(wrapped(v4)))))
def test_nothing_the_owner_allows_opens_link_local_metadata_or_reserved_addresses(address):
    assert EVERYTHING.check("h", address) is not None


@given(private_v4)
def test_an_allow_list_opens_exactly_what_it_lists(v4):
    listed = NetPolicy(allow_nets=(ipaddress.ip_network(f"{v4}/32"),))
    assert listed.check("h", v4) is None
    # 就在隔壁，而且不在清单上
    neighbour = ipaddress.IPv4Address(int(v4) ^ 1)  # next door, and not on the list
    assert listed.check("h", neighbour) is not None


def numeric_forms(n: int) -> st.SearchStrategy[str]:
    """Ways a C resolver (inet_aton) reads one IPv4 address: 1 to 4 parts, each in any radix.

    C 解析器（inet_aton）读取一个 IPv4 地址的各种方式：1 到 4 段，每段可以是任意进制。
    """
    octets = [(n >> 24) & 255, (n >> 16) & 255, (n >> 8) & 255, n & 255]
    spans = {
        1: [n],
        2: [octets[0], n & 0xFFFFFF],
        3: [octets[0], octets[1], n & 0xFFFF],
        4: octets,
    }

    def write(value: int, how: str) -> str:
        return {"dec": str(value), "oct": "0" + format(value, "o"), "hex": hex(value)}[how]

    radix = st.sampled_from(["dec", "oct", "hex"])
    return st.integers(1, 4).flatmap(
        lambda k: st.tuples(*[radix] * k).map(
            lambda hows: ".".join(write(v, h) for v, h in zip(spans[k], hows, strict=True))
        )
    )


@pytest.fixture
def numeric_only(monkeypatch):
    """Resolve numeric addresses the way the system does, but never ask a DNS server.

    像系统那样解析数字形式的地址，但绝不去问 DNS 服务器。
    """
    real = socket.getaddrinfo

    def getaddrinfo(host, port, *args, **kwargs):
        kwargs["flags"] = kwargs.get("flags", 0) | socket.AI_NUMERICHOST
        return real(host, port, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)


@settings(suppress_health_check=[HealthCheck.function_scoped_fixture], max_examples=200)
@given(
    data=st.data(), n=st.one_of(private_v4.map(int), never_v4.map(int), st.integers(0, 2**32 - 1))
)
def test_however_an_ipv4_address_is_written_it_is_judged_as_the_address_it_is(
    numeric_only, data, n
):
    text = data.draw(numeric_forms(n))
    try:
        reachable = resolve_checked(text, 80, NetPolicy())
    except Blocked:
        # 被拒绝（或者没被理解），两者都是安全的
        return  # refused (or not understood), either is safe
    for address in reachable:
        assert ipaddress.ip_address(address).is_global, f"{text!r} reached {address}"


@settings(suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(data=st.data(), v4=st.one_of(private_v4, never_v4))
def test_however_an_ipv6_wrapper_is_written_it_is_judged_as_the_address_inside(
    numeric_only, data, v4
):
    form = data.draw(st.sampled_from(wrapped(v4)))
    text = data.draw(st.sampled_from([form.compressed, form.exploded, form.compressed.upper()]))
    with pytest.raises(Blocked):
        resolve_checked(text, 80, NetPolicy())


URL_PARTS = st.fixed_dictionaries(
    {
        "scheme": st.sampled_from(
            ["http", "https", "HTTP", "ftp", "file", "javascript", "", "h ttp"]
        ),
        "user": st.sampled_from(["", "user@", "user:pw@", "a@b@"]),
        "host": st.one_of(
            st.sampled_from(
                [
                    "example.com",
                    "127.0.0.1",
                    "[::1]",
                    "localhost",
                    "0x7f.1",
                    "ex ample.com",
                    "a%2eb.com",
                    "",
                    ".",
                ]
            ),
            st.text(max_size=12),
        ),
        "port": st.sampled_from(["", ":80", ":0", ":65536", ":99999", ":x", ":-1", ":"]),
        "path": st.text(max_size=20),
    }
)


@given(
    st.one_of(
        st.text(max_size=80),
        URL_PARTS.map(lambda p: f"{p['scheme']}://{p['user']}{p['host']}{p['port']}/{p['path']}"),
    )
)
def test_check_url_gives_a_plain_http_url_or_blocks_and_nothing_else(raw):
    try:
        url = check_url(raw)
    except Blocked:
        return
    assert isinstance(url, httpx.URL)
    assert url.scheme in ("http", "https") and url.host
    # URL 里的凭据，是解析器们意见不一的东西之一
    assert not url.userinfo  # credentials in a URL are one of the things parsers disagree about


# ====================================================================================================
# Command floors
# 命令底线
# ====================================================================================================
@settings(max_examples=300)
@given(st.text(max_size=300))
def test_the_floors_never_raise_whatever_the_command(text):
    reason = check_command(text)
    assert reason is None or (isinstance(reason, str) and reason)


@given(st.text(max_size=200))
def test_normalizing_is_idempotent_and_leaves_no_quotes(text):
    once = normalize(text)
    assert normalize(once) == once
    assert not re.search(r"[\\'\"]", once)


@given(
    st.lists(st.text(alphabet=st.characters(blacklist_categories=("Cs",)), max_size=8), max_size=12)
)
def test_command_positions_point_into_the_words_in_order(words):
    positions = command_positions(words)
    assert positions == sorted(set(positions))
    assert all(0 <= i < len(words) for i in positions)


# What must stay blocked, written plainly; `wrap` then dresses each one the ways a shell accepts.
# 什么必须一直被挡住，写得直白；`wrap` 再把每一个，按 shell 接受的各种方式穿上外衣。
DANGEROUS = [
    "rm -rf /",
    "rm -fr ~",
    "rm -r -f /usr",
    "rm --recursive --force /etc",
    "mkfs.ext4 /dev/sda1",
    "diskutil eraseDisk APFS x disk2",
    "dd if=/dev/zero of=/dev/disk2",
    "find / -delete",
]


def wrap(command: str, how: str) -> str:
    return {
        "plain": command,
        "env": f"env FOO=1 {command}",
        "nohup": f"nohup {command}",
        "time": f"time {command}",
        "timeout": f"timeout 5 {command}",
        "xargs": f"echo x | xargs {command}",
        "assign": f"FOO=bar {command}",
        "sh-c": f"sh -c '{command}'",
        "bash-lc": f'bash -lc "{command}"',
        "subshell": f"({command})",
        "chain": f"echo hi && {command}",
        "or": f"false || {command}",
        "semi": f"echo hi; {command}",
        "newline": f"echo hi\n{command}\necho bye",
        "backtick": f"echo `{command}`",
        "dollar": f"echo $({command})",
        "pipe": f"{command} | cat",
        "background": f"{command} &",
        "braces": f"{{ {command}; }}",
        "if": f"if true; then {command}; fi",
        "quoted": command.replace(command.split()[0], f'"{command.split()[0]}"', 1),
        "escaped": command.replace(command.split()[0], "\\" + command.split()[0], 1),
        "upper": command.upper(),
        "tabs": command.replace(" ", "\t"),
        "ifs": command.replace(" ", "${IFS}"),
    }[how]


WRAPS = ["plain", "env", "nohup", "time", "timeout", "xargs", "assign", "sh-c", "bash-lc", "subshell",
         "chain", "or", "semi", "newline", "backtick", "dollar", "pipe", "background", "braces", "if",
         "quoted", "escaped", "upper", "tabs", "ifs"]  # fmt: skip


@pytest.mark.parametrize("how", WRAPS)
@pytest.mark.parametrize("command", DANGEROUS)
def test_dressing_up_a_dangerous_command_never_gets_it_past_the_floors(command, how):
    assert check_command(wrap(command, how)) is not None, wrap(command, how)


ROOTS = ["/", "//", "///", "/.", "/./", "/etc", "//etc", "/./etc", "/usr/../etc", "/tmp/../etc",
         "/etc/", "/etc//", "/etc/.", "/*", "/etc/*", "~", "~/", "~//", "~/.", "$HOME", "${HOME}",
         "$HOME/", "$HOME/..", "~/..", "/Users", "/Users/alex", "/home/x"]  # fmt: skip


@pytest.mark.parametrize("flags", ["-rf", "-fr", "-r -f", "-Rf", "--recursive --force"])
@pytest.mark.parametrize("target", ROOTS)
def test_every_way_of_writing_the_root_or_a_home_directory_is_still_that_directory(target, flags):
    assert check_command(f"rm {flags} {target}") is not None, f"rm {flags} {target}"


SAFE_WORDS = st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789_-", min_size=1, max_size=10)
SAFE_COMMANDS = st.one_of(
    st.builds(lambda a: f"ls {a}", SAFE_WORDS),
    st.builds(lambda a: f"git status {a}", SAFE_WORDS),
    st.builds(lambda a: f"cat ./{a}.txt", SAFE_WORDS),
    st.builds(lambda a: f"python3 {a}.py", SAFE_WORDS),
    st.builds(lambda a: f"rm -rf ./{a}", SAFE_WORDS),
    st.builds(lambda a: f"rm -rf /tmp/{a}", SAFE_WORDS),
    st.builds(lambda a: f"rm -rf build/{a}", SAFE_WORDS),
    st.builds(lambda a, b: f"echo {a} && echo {b}", SAFE_WORDS, SAFE_WORDS),
    st.builds(lambda a: f"grep -rn {a} src", SAFE_WORDS),
    st.builds(lambda a: f"mkdir -p out/{a}", SAFE_WORDS),
)


@given(SAFE_COMMANDS)
def test_everyday_commands_are_not_blocked(command):
    assert check_command(command) is None, command


@pytest.mark.parametrize(
    "hostile",
    [
        "(" * 5000,
        "a()" * 3000,
        "{ " * 3000,
        "$(" * 3000,
        "`" * 5000,
        "curl " + "|" * 5000,
        "curl x | " + " " * 5000 + "sh",
        "eval " + "$(" * 2000 + "curl",
        "f(){ " + "f|f&" * 2000 + " }",
        "x" * 100_000,
        " " * 100_000,
        "\\\n" * 20_000,
        "'" * 50_000,
        # Shapes that used to be quadratic: a long hex string, a dotted name, and runs of words
        # that each start a pattern which then looks for its other half to the end of the text.
        # 过去是平方级的形状：一个很长的十六进制字符串，一个带点的名字，以及一连串的词，每个词都启动
        # 一个模式，而这个模式又会一直找到文字的结尾，去找它的另一半。
        "deadbeef" * 25_000,
        "a." * 50_000,
        "f(){ " * 20_000,
        "f ( ) { " * 12_500,
        "curl " * 20_000,
        "curl a|" * 14_000,
        "eval " * 20_000,
        "eval $(curl " * 8_000,
        "bash -c " * 12_500,
        "sh " * 33_000,
        "sudo env nice time " * 5_000,
        "|" * 100_000,
        ";" * 100_000,
        "rm -rf " + "a " * 50_000,
        "find " + "a " * 50_000 + "-delete",
    ],
)
def test_no_command_text_makes_the_floors_slow(hostile):
    started = time.perf_counter()
    check_command(hostile)
    # About a tenth of a second when linear; the quadratic versions needed seconds to minutes.
    # 线性时大约十分之一秒；平方级的版本需要几秒到几分钟。
    assert time.perf_counter() - started < 2.0


# ====================================================================================================
# Secrets and invisible text
# 秘密和不可见的文字
# ====================================================================================================
SECRET_BODY = st.text(
    alphabet="ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789",
    min_size=24,
    max_size=40,
)
KNOWN = st.text(
    alphabet="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_.!@#$%^&*",
    min_size=8,
    max_size=30,
)


@given(st.text(max_size=400), st.lists(KNOWN, max_size=4))
def test_redacting_removes_every_known_secret_and_twice_changes_nothing(text, known):
    assume(all(value not in "[REDACTED]" for value in known))
    # 确保至少种进了一处字面出现
    secrets = [v + "!" for v in known]  # ensure at least one literal occurrence is planted
    planted = text + " ".join(secrets)
    once = redact(planted, known)
    for value in known:
        assert value not in once
    assert redact(once, known) == once


@given(
    secrets=st.lists(st.text("abc", min_size=3, max_size=9), min_size=2, max_size=5, unique=True),
    data=st.data(),
)
def test_a_secret_is_redacted_whole_whatever_order_the_known_values_come_in(secrets, data):
    """Replacing `abc` before `abcdef` would leave `def` of the longer secret behind.

    一个秘密会被整个擦掉，不管已知的值是按什么顺序出现的。先替换 `abc` 再替换 `abcdef`，会把较长那个
    秘密的 `def` 留下来。
    """
    order = data.draw(st.permutations(secrets))
    secret = data.draw(st.sampled_from(secrets))
    text = f"the key is {secret}, twice: {secret}"

    out = redact(text, order)

    assert all(value not in out for value in secrets)
    assert out == redact(text, sorted(secrets, key=len, reverse=True))


def test_a_shorter_secret_inside_a_longer_one_does_not_leave_the_rest_of_it_behind():
    assert redact("abcdef", ["abc", "abcdef"]) == "[REDACTED]"


@given(SECRET_BODY, st.text(max_size=30), st.text(max_size=30))
def test_a_key_is_found_wherever_it_sits_and_nothing_of_it_survives(body, before, after):
    key = "sk-" + body
    text = f"{before} {key} {after}"
    assert any(m.kind in ("openai key", "anthropic key") for m in find_secrets(text))
    assert key not in redact(text)


@given(st.text(max_size=300))
def test_secret_matches_are_ordered_non_overlapping_and_inside_the_text(text):
    found = find_secrets(text)
    assert [m.start for m in found] == sorted(m.start for m in found)
    for earlier, later in itertools.pairwise(found):
        assert earlier.end <= later.start
    assert all(0 <= m.start < m.end <= len(text) for m in found)
    assert isinstance(redact(text), str) and isinstance(injection_hints(text), list)


@pytest.mark.parametrize(
    "seed", ["ignore ", "token=", "sk-", "Bearer ", "a" * 30 + " ", "eyJ", "password: "]
)
def test_scanning_for_secrets_stays_fast_on_hostile_text(seed):
    text = seed * (200_000 // len(seed))
    started = time.perf_counter()
    redact(text)
    injection_hints(text)
    assert time.perf_counter() - started < 2.0


@given(st.text(max_size=300))
def test_invisible_characters_are_gone_for_good_and_ordinary_text_is_untouched(text):
    cleaned = strip_invisible(text, formatting=True)
    assert strip_invisible(cleaned, formatting=True) == cleaned
    assert not hides_text(cleaned)
    assert not re.search(
        "[\u202a-\u202e\u2066-\u2069\U000e0000-\U000e007f\x00-\x08\x0b-\x1f\x7f-\x9f]", cleaned
    )


@given(st.text(alphabet=st.characters(min_codepoint=32, max_codepoint=126), max_size=200))
def test_printable_ascii_passes_through_unchanged(text):
    assert strip_invisible(text) == text and strip_invisible(text, formatting=True) == text


@given(st.text(max_size=200), st.sampled_from(["memory", "summary", "task"]))
def test_nothing_inside_a_fence_can_close_it_early(text, tag):
    out = fenced(tag, text)
    closers = re.findall(
        rf"(?i)</{tag}",
        out,
        # 一个真正的闭合标签，在 `</` 和名字之间没有任何东西
    )  # a real closing tag has nothing between `</` and the name
    assert len(closers) == 1 and out.endswith(f"\n</{tag}>")
    assert out.startswith(f"<{tag}>\n")


# ====================================================================================================
# Tool policy
# 工具策略
# ====================================================================================================
TOOLS = ["shell", "read_file", "write_file", "fetch", "memory", "mcp_x_search", "schedule"]
DETAILS = ["", "ls", "rm -rf x", "example.com", "/tmp/a", "git push"]
RULES = st.lists(
    st.builds(
        lambda tool, detail: tool if detail is None else f"{tool}:{detail}",
        st.sampled_from([*TOOLS, "*", "shell*", "mcp_*"]),
        st.one_of(st.none(), st.sampled_from([*DETAILS, "*", "rm *", "git *"])),
    ),
    max_size=4,
)
MODES = st.sampled_from(["supervised", "auto", "autonomous", "read_only"])
STRICTNESS = {Verdict.ALLOW: 0, Verdict.REVIEW: 1, Verdict.ASK: 2, Verdict.DENY: 3}


def policies() -> st.SearchStrategy[PolicyConfig]:
    return st.builds(
        lambda mode, deny, allow, ask, tainted_ok: PolicyConfig(
            mode=mode,
            deny=deny,
            allow=allow,
            always_ask=ask,
            allow_when_tainted=tainted_ok,
        ),
        MODES, RULES, RULES, RULES, RULES,
    )  # fmt: skip


def calls() -> st.SearchStrategy[ToolCall]:
    return st.builds(
        lambda tool, category, detail, profile, tainted: ToolCall(
            tool=tool,
            category=category,
            detail=detail,
            profile=profile,
            tainted=tainted,
            allowed_profiles=frozenset({"full", "scheduled"}),
        ),
        st.sampled_from(TOOLS),
        st.sampled_from(list(Category)),
        st.sampled_from(DETAILS),
        st.sampled_from(["full", "scheduled", "untrusted"]),
        st.booleans(),
    )


def strictness(decision: Decision) -> int:
    return STRICTNESS[decision.verdict]


@given(
    policies(),
    calls(),
    st.sampled_from(["*", "{tool}", "{tool}:*", "*:*", "{tool}:{detail}"]),
)
def test_a_deny_rule_beats_every_other_layer(cfg, call, shape):
    rule = shape.format(tool=call.tool, detail=call.detail)
    # 只有带通配符字符的明细才会失败
    assume(matches(rule, call.tool, call.detail))  # only fails for a detail with glob characters
    decision = Policy(cfg.model_copy(update={"deny": [*cfg.deny, rule]})).evaluate(call)
    assert decision.verdict is Verdict.DENY


@given(policies(), calls(), st.randoms(use_true_random=False))
def test_the_order_of_the_rules_never_changes_the_decision(cfg, call, rng):
    shuffled = cfg.model_copy(
        update={
            name: rng.sample(getattr(cfg, name), len(getattr(cfg, name)))
            for name in ("deny", "allow", "always_ask", "allow_when_tainted")
        }
    )
    assert Policy(cfg).evaluate(call).verdict == Policy(shuffled).evaluate(call).verdict


@given(policies(), calls(), RULES)
def test_more_deny_rules_never_make_a_decision_more_permissive(cfg, call, extra):
    stricter = cfg.model_copy(update={"deny": [*cfg.deny, *extra]})
    assert strictness(Policy(stricter).evaluate(call)) >= strictness(Policy(cfg).evaluate(call))


@given(policies(), calls(), RULES)
def test_more_ask_rules_never_make_a_decision_more_permissive(cfg, call, extra):
    stricter = cfg.model_copy(update={"always_ask": [*cfg.always_ask, *extra]})
    assert strictness(Policy(stricter).evaluate(call)) >= strictness(Policy(cfg).evaluate(call))


@given(policies(), calls(), RULES)
def test_allow_rules_cannot_override_a_deny_the_profile_read_only_mode_or_always_ask(
    cfg, call, extra
):
    base = Policy(cfg).evaluate(call)
    looser = Policy(cfg.model_copy(update={"allow": [*cfg.allow, *extra, "*"]})).evaluate(call)
    if base.layer in ("deny_rule", "profile", "read_only", "always_ask"):
        assert looser == base


@given(
    policies(),
    calls(),
    st.sampled_from(sorted(ESCALATE_WHEN_TAINTED, key=lambda category: category.name)),
    st.sampled_from(["supervised", "auto", "read_only"]),
)
def test_a_run_that_read_untrusted_content_is_never_waved_through_by_a_plain_allow_rule(
    cfg, call, category, mode
):
    after_reading_the_web = dataclasses.replace(call, category=category, tainted=True)
    looser = cfg.model_copy(update={"mode": mode, "allow": [*cfg.allow, "*"]})
    decision = Policy(looser).evaluate(after_reading_the_web)
    if decision.verdict is Verdict.ALLOW:
        assert decision.layer == "allow_when_tainted"


@given(
    policies(), st.sampled_from(TOOLS), st.sampled_from(list(Category)), st.sampled_from(DETAILS)
)
def test_a_tool_that_is_not_offered_is_refused_whatever_the_arguments(cfg, tool, category, detail):
    policy = Policy(cfg)
    if policy.blocks_entirely(tool, category):
        call = ToolCall(tool, category, detail, "full", False, frozenset({"full"}))
        assert policy.evaluate(call).verdict is Verdict.DENY


@given(st.text(max_size=30), st.text(max_size=30), st.text(max_size=30))
def test_matching_a_rule_never_raises(rule, tool, detail):
    assert isinstance(matches(rule, tool, detail), bool)
