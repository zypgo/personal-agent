"""Giving back memory nothing uses, and keeping the server small at startup.

把没人用的内存还回去，以及让服务器启动时保持小。
"""

from __future__ import annotations

import gc
import subprocess
import sys
import textwrap

import pytest

from personal_agent import memtrim


def test_it_collects_garbage_and_never_raises(monkeypatch):
    collected: list[int] = []
    monkeypatch.setattr(gc, "collect", lambda *a: collected.append(1) or 0)
    assert memtrim.release_free_memory() >= 0
    assert collected


def test_without_malloc_trim_it_is_only_a_collection(monkeypatch):
    monkeypatch.setattr(memtrim, "_libc", lambda: None)
    assert memtrim.release_free_memory() == 0


def test_what_it_reports_is_how_far_resident_memory_dropped(monkeypatch):
    trims: list[int] = []
    sizes = iter([100 << 20, 70 << 20])
    monkeypatch.setattr(memtrim, "_libc", lambda: lambda arg: trims.append(arg) or 1)
    monkeypatch.setattr(memtrim, "resident_bytes", lambda: next(sizes))
    assert memtrim.release_free_memory() == 30 << 20
    assert trims == [0]


def test_a_size_that_grew_or_cannot_be_read_reports_nothing(monkeypatch):
    monkeypatch.setattr(memtrim, "_libc", lambda: lambda arg: 1)
    sizes = iter([70 << 20, 100 << 20])
    monkeypatch.setattr(memtrim, "resident_bytes", lambda: next(sizes))
    assert memtrim.release_free_memory() == 0
    monkeypatch.setattr(memtrim, "resident_bytes", lambda: None)
    assert memtrim.release_free_memory() == 0


def test_the_real_thing_is_safe_to_call_here():
    freed = memtrim.release_free_memory()
    assert isinstance(freed, int) and freed >= 0
    if sys.platform.startswith("linux"):
        assert memtrim.resident_bytes() > 0
        assert memtrim._libc() is not None
    else:
        assert memtrim._libc() is None


# ---- what the server does not load until something needs it ---------------------------------------
# ---- 服务器在有东西需要之前不加载的东西 ----
# The article parsers are about a tenth of the memory of a server that has just started, and the
# Markdown renderer for the terminal about five megabytes; nothing on the way to a running server
# needs either. This catches the import that brings them back, in a fresh interpreter (the test
# process itself has imported all of it).
# 文章解析器大约占刚启动的服务器内存的十分之一，终端用的 Markdown 渲染器大约五兆；通往一个运行中的服务器
# 的路上，没有哪一步需要它们。这里抓住把它们带回来的那条导入，放在一个全新的解释器里做（测试进程本身已经
# 把这些全导入了）。
LAZY = ("trafilatura", "lxml", "justext", "htmldate", "courlan", "markdown_it")


def test_the_server_starts_without_the_parsers_only_some_pages_need():
    code = textwrap.dedent(
        f"""
        import sys
        import personal_agent.app
        import personal_agent.channels.registry
        import personal_agent.commands.serve
        import personal_agent.daemon
        import personal_agent.logs
        import personal_agent.tools.web
        print(",".join(sorted(m for m in {LAZY!r} if m in sys.modules)))
        """
    )
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True, timeout=120
    )
    assert done.stdout.strip() == "", f"loaded at startup again: {done.stdout.strip()}"


@pytest.mark.parametrize("name", LAZY[:1])
def test_the_first_page_that_needs_the_article_reader_loads_it(name):
    code = textwrap.dedent(
        """
        import sys
        from personal_agent.tools import extraction
        assert "trafilatura" not in sys.modules
        page = "<html><body><article>" + "<p>" + "Agents keep their promises. " * 40 + "</p></article></body></html>"
        text = extraction.extract_html(page, "https://example.com/", backend="trafilatura")
        assert "Agents keep their promises." in text
        assert "trafilatura" in sys.modules and "trafilatura.meta" in sys.modules
        """
    )
    subprocess.run([sys.executable, "-c", code], check=True, timeout=120)
