from __future__ import annotations

import gc
import logging
import os
from pathlib import Path

import pytest
from agents.testing import ScriptedModel
from hypothesis import HealthCheck, settings

from helpers import our_log_handlers
from network_guard import guard_connects
from personal_agent import launchd
from personal_agent.app import App, build_app
from personal_agent.clock import ManualClock
from personal_agent.config import Config
from personal_agent.db import Database, open_database
from personal_agent.logs import LOGGER_NAME
from personal_agent.paths import Paths
from personal_agent.security.sandbox import SandboxProvider

# Property tests. Every profile has no per-example deadline: a slow machine must not fail a
# property because one example took long (the tests that care about speed time themselves).
#   default   random examples, a failing one is remembered in `.hypothesis/` and replayed
#   ci        the same examples every run, so a red run means the code changed (scripts/check.sh)
#   thorough  ten times as many; `quick` a fifth (a test that sets its own count keeps it, so
#             to explore harder run the suite under several `--hypothesis-seed=N`)
# 属性测试。每一份配置档，都没有逐个例子的期限：一台慢的机器，不能因为某个例子花得久，就让一条性质失
# 败（在乎速度的测试，自己计时）。
# - default：随机的例子；失败的那个会被记在 `.hypothesis/` 里，并被重放
# - ci：每次运行都是同样的例子，所以一次红灯意味着代码变了（scripts/check.sh）
# - thorough：十倍多；`quick` 是五分之一（自己设了数量的测试保留它的数量，所以想探索得更狠，就用几个
#   不同的 `--hypothesis-seed=N` 来运行测试套件）
settings.register_profile("default", max_examples=100, deadline=None)
settings.register_profile("ci", max_examples=100, deadline=None, derandomize=True)
settings.register_profile("thorough", max_examples=1000, deadline=None)
settings.register_profile(
    "quick", max_examples=20, deadline=None, suppress_health_check=[HealthCheck.too_slow]
)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "default"))


# A database, file or socket nobody closed is reported (and, see `filterwarnings` in pyproject.toml,
# fails a test) when the garbage collector finds it, which can be many tests after the one that
# forgot. So every test ends with a collection, which makes the one that forgot the one that fails.
# Collecting the whole heap each time would triple the run; freezing what is alive between tests
# keeps each collection to what that test itself made.
# 一个没人关闭的数据库、文件或套接字，会在垃圾回收器发现它时被报告出来（并且，见 pyproject.toml 里的
# `filterwarnings`，让一个测试失败），而这可能比忘了关的那个测试晚很多个测试。所以每个测试都以一次回
# 收收尾，这让忘了关的那个，成为失败的那个。每次都回收整个堆，会让运行时间变成三倍；在测试之间把活着
# 的东西冻结起来，就让每次回收只处理那个测试自己造出来的东西。
def pytest_sessionstart(session: pytest.Session) -> None:
    gc.collect()
    gc.freeze()


@pytest.hookimpl(trylast=True)  # after the fixtures have been torn down / 在 fixture 都被拆除之后
def pytest_runtest_teardown(item: pytest.Item, nextitem: pytest.Item | None) -> None:
    gc.collect()
    gc.freeze()


@pytest.fixture(autouse=True)
def _no_ambient_home(monkeypatch):
    """The home a person exports in their shell is theirs, not a test's: with it set, a test of
    "the default home" would look at (and a careless one write into) the real one.

    一个人在自己的 shell 里导出的家目录，是他自己的，不是某个测试的：设置了它，一个测试“默认的家目录”，
    就会去看（而一个粗心的测试会去写）真正的那一个。
    """
    monkeypatch.delenv("PA_HOME", raising=False)


@pytest.fixture(autouse=True)
def _no_obsidian_on_this_machine(monkeypatch):
    """The Obsidian a person has installed for every user (in /Applications, with a link in
    /usr/local/bin) is theirs, not a test's: a test of "no Obsidian here", or of one in a made-up
    home, would find the real one first.

    一个人为所有用户装的 Obsidian（在 /Applications 里，/usr/local/bin 里有链接）是他自己的，不是某个测
    试的：一个“这里没有 Obsidian”的测试，或者一个在虚构家目录里的测试，会先找到那个真的。
    """
    from personal_agent.obsidian import locate

    monkeypatch.setattr(locate, "SYSTEM_APPS", {"darwin": (), "linux": ()})
    monkeypatch.setattr(locate, "SYSTEM_LINKS", {"darwin": ()})


@pytest.fixture(autouse=True)
def _no_test_changes_the_real_launchd(monkeypatch, tmp_path):
    """A test may look at launchd but never change it, and never write into the real
    `~/Library/LaunchAgents`: whatever code a test reaches by mistake (a refactor, or a mutation
    that removes a guard) must not be able to install a job that starts at the next login.

    This exists because it happened: with a guard mutated away, a CLI test that was meant to stop
    at "run `pa init` first" installed and loaded a real job that ran for half an hour.

    一个测试可以查看 launchd，但绝不能改动它，也绝不能往真正的 `~/Library/LaunchAgents` 里写：测试出
    于失误碰到的任何代码（一次重构，或者一个删掉了守卫的变异），都不能有办法装上一个在下一次登录时启
    动的任务。

    这个防护存在，是因为这件事真的发生过：守卫被变异掉之后，一个本该停在“先运行 `pa init`”的命令行测
    试，安装并加载了一个真实的任务，它跑了半个小时。
    """
    real = launchd.system_launchctl

    def only_looking(*args: str):
        if args and args[0] == "print":
            return real(*args)
        raise AssertionError(f"a test tried to change the real launchd: launchctl {' '.join(args)}")

    monkeypatch.setattr(launchd, "system_launchctl", only_looking)
    monkeypatch.setattr(launchd, "agents_dir", lambda: tmp_path / "guarded-launchagents")


LIVE = Path(__file__).parent / "live"


@pytest.fixture(autouse=True)
def _no_ambient_keys(monkeypatch, request):
    """A key or token a person has exported in their shell is theirs, not a test's: with
    `OPENAI_API_KEY` set, the tests of "no key yet" fail, and a careless test would call the real
    API with it. (Tests under `live/` are meant to reach the real API and bring their own.)

    一个人在自己的 shell 里导出的密钥或令牌，是他自己的，不是某个测试的：设置了 `OPENAI_API_KEY`，
    “还没有密钥”的那些测试就会失败，而一个粗心的测试会拿着它去调真实的 API。（`live/` 下的测试，本来
    就是要连真实 API 的，自己带密钥。）
    """
    if LIVE in request.node.path.parents:
        return
    for name in (
        "OPENAI_API_KEY",
        "OPENAI_BASE_URL",
        "TELEGRAM_BOT_TOKEN",
        "GITHUB_WEBHOOK_SECRET",
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _a_test_stays_on_this_machine(monkeypatch, request):
    """An offline test talks to servers it started itself, never to another machine and never to
    the agent somebody has running on the default ports (see `network_guard.py`).

    This exists because it happened: `pa webhooks send` was run for real by a test that had not
    put a stand-in for the network in its place. On a machine with nothing listening it failed
    quietly and passed; on one with an agent running it posted a delivery to it, once per run of
    the suite, and the agent logged a refusal each time. (Tests under `live/` are meant to reach
    the real API.)

    一个离线测试，只和它自己启动的服务器对话，绝不和另一台机器对话，也绝不和某个人在默认端口上运行着
    的 agent 对话（见 `network_guard.py`）。

    这个防护存在，是因为这件事真的发生过：一个没有把网络替身放到位的测试，真的运行了
    `pa webhooks send`。在一台没有任何东西在监听的机器上，它悄悄失败，却通过了；在一台运行着 agent
    的机器上，它向那个 agent 发去一次投递，每跑一遍测试套件一次，而 agent 每次都记下一条拒绝。
    （`live/` 下的测试，本来就是要连真实 API 的。）
    """
    if LIVE in request.node.path.parents:
        yield
        return
    tried = guard_connects(monkeypatch)
    yield
    assert not tried, "a test tried to connect to: " + "; ".join(tried)


@pytest.fixture(autouse=True)
def _no_test_leaves_a_log_handler_behind():
    """`setup_logging` does its work once per process, and any command that opens a home calls it.
    A file handler left by one test would send every later test's log lines into that test's
    folder (and a later test that looks for its own log file would not find it), and keep the file
    open. This showed up as a test that failed only when the tests were shared out the wrong way
    between processes.

    `setup_logging` 在每个进程里只做一次它的工作，而任何打开一个家目录的命令，都会调用它。一个测试留
    下的文件处理器，会把之后每个测试的日志行，都送进那个测试的文件夹（而一个之后去找自己日志文件的测
    试，会找不到），并让文件一直开着。这表现为：只有在测试被以错误的方式分给不同进程时，才会失败的一
    个测试。
    """
    yield
    logger = logging.getLogger(LOGGER_NAME)
    for handler in our_log_handlers():
        logger.removeHandler(handler)
        handler.close()


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock()


@pytest.fixture
def db() -> Database:
    database = open_database(":memory:")
    yield database
    database.close()


@pytest.fixture
def paths(tmp_path) -> Paths:
    p = Paths.resolve(tmp_path / "home")
    p.ensure()
    return p


@pytest.fixture
def make_app(tmp_path, clock, monkeypatch):
    """Build a fully wired `App` on a temp home, driven by a scripted model (no network).

    在临时的家目录上，建一个完整接好线的 `App`，由一个照剧本回答的模型驱动（没有网络）。
    """
    monkeypatch.setenv("TZ", "UTC")
    created: list[App] = []

    def make(
        model: ScriptedModel | None = None,
        *,
        config: Config | None = None,
        sandbox: SandboxProvider | None = None,
        mcp_factory=None,
        plugin_entry_points=None,
        transcriber=None,
    ) -> App:
        scripted = model if model is not None else ScriptedModel([])
        app = build_app(
            home=tmp_path / "pa-home",
            clock=clock,
            config=config,
            model_factory=lambda name: scripted,
            # Hermetic by default: no probing of the machine, so no shell unless a test wants one.
            # 默认是封闭的：不探测这台机器，所以没有 shell，除非某个测试想要一个。
            sandbox=sandbox or SandboxProvider.fixed(None, "tests run without a sandbox"),
            read_env=False,
            mcp_factory=mcp_factory,
            plugin_entry_points=plugin_entry_points,
            transcriber=transcriber,
        )
        created.append(app)
        return app

    yield make
    for app in created:
        app.close()


@pytest.fixture
def use_app(make_app, monkeypatch):
    """`use_app(app)`: from now on `pa` commands (see `helpers.invoke`) run against `app`, which
    stays open between commands: a command closes the app it opened, and the test goes on using it.

    The app's `close` is switched off only until this fixture ends, which is before `make_app`
    closes it for real; patching it with `monkeypatch` would last until the end of the whole test
    and leave the database connection open.

    `use_app(app)`：从现在起，`pa` 命令（见 `helpers.invoke`）对着 `app` 运行，它在各条命令之间保持
    打开：一条命令会关掉它自己打开的 app，而测试继续使用它。

    app 的 `close` 只被关掉到这个 fixture 结束为止，也就是在 `make_app` 真正关闭它之前；用
    `monkeypatch` 打补丁，会一直持续到整个测试结束，并让数据库连接一直开着。
    """
    from personal_agent.commands import common

    borrowed: list[App] = []

    def use(app: App) -> App:
        app.close = lambda: None  # type: ignore[method-assign]
        borrowed.append(app)
        monkeypatch.setattr(common, "build", lambda: app)
        return app

    yield use
    for app in borrowed:
        del app.close


@pytest.fixture
def wired(make_app, use_app):
    """Run CLI commands against a test app wired to a scripted model.

    对着一个接到照剧本回答的模型上的测试 app，运行命令行命令。
    """

    def wire(model: ScriptedModel | None = None, *, config: Config | None = None) -> App:
        return use_app(make_app(model, config=config))

    return wire


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A fresh agent home for tests that exercise `pa init` and the real wiring.

    一个全新的 agent 家目录，给测试 `pa init` 和真实接线的测试用。
    """
    monkeypatch.setenv("PA_HOME", str(tmp_path / "fresh-home"))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    return tmp_path / "fresh-home"


@pytest.fixture
def site():
    """A web server on 127.0.0.1 (see tests/webserver.py).

    127.0.0.1 上的一个 Web 服务器（见 tests/webserver.py）。
    """
    from webserver import Site

    running = Site().start()
    yield running
    running.stop()


@pytest.fixture
def other_site():
    """A second server, on another port, which counts as another site.

    第二个服务器，在另一个端口上，算作另一个站点。
    """
    from webserver import Site

    running = Site().start()
    yield running
    running.stop()


@pytest.fixture(autouse=True)
def no_dns_probe(monkeypatch):
    """`pa doctor` looks up a public name to detect proxy fake-IP DNS; tests never touch the network.

    `pa doctor` 会查找一个公共域名，来检测代理的假 IP DNS；测试绝不碰网络。
    """
    monkeypatch.setattr("personal_agent.doctor._resolve_probe", lambda name, timeout=3.0: [])
