"""Give memory back to the system when the program is not using it.

Python frees an object into its own pools, and the C library's `malloc` keeps the freed pages for
the next allocation. So a process that once held a long prompt, a big tool result or the heap of
a burst of imports stays that big in the system's eyes, for as long as it lives. On a small host
that is what gets billed (and killed when it passes the limit). `malloc_trim` hands the pages
nothing is using back; it takes a few milliseconds and changes nothing the program can see.

It only does something with glibc (Linux, which includes the container image); anywhere else it
is a garbage collection and nothing more.

把程序不在用的内存还给系统。

Python 释放一个对象，是放回它自己的池子；而 C 库的 `malloc` 会把释放掉的页留给下一次分配。所以一个
曾经装过很长的提示词、很大的工具结果、或者一阵导入留下的堆的进程，只要还活着，在系统眼里就一直是那么
大。在小主机上，被计费的（以及超过上限时被杀掉的）就是这个。`malloc_trim` 把没人用的页还回去；它只要
几毫秒，也不改变程序能看到的任何东西。

它只在 glibc（Linux，包括容器镜像）上有作用；别处它只是一次垃圾回收，仅此而已。
"""

from __future__ import annotations

import ctypes
import gc
import os
import platform
from typing import Any


def _libc() -> Any | None:
    """The C library's `malloc_trim`, or None where there is not one (macOS, musl, Windows).

    C 库里的 `malloc_trim`，没有的地方（macOS、musl、Windows）返回 None。
    """
    # `platform.system()`, not `sys.platform`: the type checker would treat code after a
    # `sys.platform` test as unreachable on the machine it runs on.
    # 用 `platform.system()`，不用 `sys.platform`：类型检查器会把 `sys.platform` 判断之后的代码，
    # 当成在它所在的机器上走不到。
    if platform.system() != "Linux":
        return None
    try:
        lib = ctypes.CDLL("libc.so.6")
        trim = lib.malloc_trim
    except (OSError, AttributeError):
        return None
    trim.argtypes = [ctypes.c_size_t]
    trim.restype = ctypes.c_int
    return trim


def resident_bytes() -> int | None:
    """How much memory this process holds in RAM right now, or None where it cannot be read.

    这个进程此刻在内存里占着多少，读不出来的地方返回 None。
    """
    try:
        with open("/proc/self/statm", "rb") as handle:
            pages = int(handle.read().split()[1])
        return pages * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError, IndexError):
        return None


def release_free_memory() -> int:
    """Collect garbage and give the free pages back. Returns how many bytes of resident memory
    that released (0 when it could not tell, or when there was nothing to give back).

    回收垃圾，把空闲的页还回去。返回因此释放了多少字节的常驻内存（说不清，或者没有东西可还时为 0）。
    """
    gc.collect()
    trim = _libc()
    if trim is None:
        return 0
    before = resident_bytes()
    trim(0)
    after = resident_bytes()
    if before is None or after is None:
        return 0
    return max(before - after, 0)
