"""Reaching a file below a folder without ever following a symbolic link on the way.

`files.resolve_path` decides where a request points *now*, links included. Between that decision
and the moment the file is opened, something else can change the folder: the sandboxed shell runs at
the same time as the file tools when the model asks for both in one turn, and it may write in the
workspace. A link swapped in for a folder after the check would lead the open out of the workspace.

So the open does not trust the path it was given. It walks down from the folder's own descriptor,
one name at a time, each opened relative to the one before with `O_NOFOLLOW`: a name that has
become a link is an error, not a detour. What is opened last is looked at once more (`fstat`) before
anything is read from it, and it is opened without blocking, so that a pipe someone put in the
workspace is refused instead of waiting for a writer that never comes.

POSIX only, as is the rest of the sandbox layer.

到达某个文件夹下面的文件，一路上绝不跟随符号链接。

`files.resolve_path` 决定的是一个请求*现在*指向哪里，包括链接。从那个决定到文件被打开的这段时间里，
别的东西可以改动文件夹：当模型在一轮里同时要两者时，沙箱里的 shell 和文件工具是同时运行的，它可能在
工作区里写东西。检查之后换进来替代某个文件夹的链接，会把这次打开带出工作区。

所以打开的时候不信任给它的路径。它从这个文件夹自己的描述符开始往下走，一次一个名字，每个都相对于前一
个、带 `O_NOFOLLOW` 地打开：一个变成了链接的名字，是个错误，而不是一条绕路。最后打开的那个，在从中读
取任何东西之前，要再看一次（`fstat`），而且是不阻塞地打开，这样别人放在工作区里的管道会被拒绝，而不
是等着一个永远不会来的写入者。

仅限 POSIX，沙箱层的其余部分也是如此。
"""

from __future__ import annotations

import contextlib
import errno
import os
import secrets
import stat
from collections.abc import Iterator, Sequence
from pathlib import Path

_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


class Changed(OSError):
    """A name on the way is not what it was when the path was checked (a link took its place).

    路上的某个名字，不是路径检查时的样子了（一个链接取而代之）。
    """


class NotRegular(OSError):
    """What was opened is not an ordinary file: a pipe, a device.

    打开的不是普通文件：是管道、设备。
    """


def _is_link(fd: int, name: str) -> bool:
    try:
        return stat.S_ISLNK(os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode)
    except OSError:
        return False


def _step(fd: int, name: str, *, create: bool) -> int:
    """The folder `name` inside the folder `fd`, as a new descriptor.

    文件夹 `fd` 里面的文件夹 `name`，作为一个新的描述符。
    """
    try:
        try:
            return os.open(name, _DIRECTORY, dir_fd=fd)
        except FileNotFoundError:
            if not create:
                raise
            with contextlib.suppress(FileExistsError):
                os.mkdir(name, 0o755, dir_fd=fd)
            return os.open(name, _DIRECTORY, dir_fd=fd)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR) and _is_link(fd, name):
            raise Changed(exc.errno, f"{name} is no longer an ordinary folder") from exc
        raise


@contextlib.contextmanager
def below(root: Path, names: Sequence[str], *, create: bool = False) -> Iterator[int]:
    """An open descriptor for the folder `names` below `root`. With `create`, missing folders are
    made on the way.

    `root` 下面 `names` 这个文件夹的已打开描述符。带 `create` 时，缺的文件夹会在路上创建。
    """
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for name in names:
            deeper = _step(fd, name, create=create)
            os.close(fd)
            fd = deeper
        yield fd
    finally:
        os.close(fd)


def open_regular(root: Path, names: Sequence[str]) -> tuple[int, os.stat_result]:
    """A descriptor to read the ordinary file `names` below `root`, and what is known about it.

    Raises FileNotFoundError, IsADirectoryError, NotRegular (a pipe or the like) or Changed (a
    link where there was none). The caller owns the descriptor.

    读取 `root` 下面 `names` 这个普通文件的描述符，以及关于它所知道的信息。

    抛出 FileNotFoundError、IsADirectoryError、NotRegular（管道之类）或 Changed（本来没有的地方出现
    了链接）。描述符由调用方持有。
    """
    if not names:
        raise IsADirectoryError(errno.EISDIR, "that is the folder itself")
    with below(root, names[:-1]) as parent:
        try:
            fd = os.open(names[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise Changed(exc.errno, f"{names[-1]} is no longer an ordinary file") from exc
            # 一个套接字，或者没人写的管道
            if exc.errno == errno.ENXIO:  # a socket, or a pipe nobody writes to
                raise NotRegular(exc.errno, "not an ordinary file") from exc
            raise
    try:
        info = os.fstat(fd)
        if stat.S_ISDIR(info.st_mode):
            raise IsADirectoryError(errno.EISDIR, "a folder")
        if not stat.S_ISREG(info.st_mode):
            raise NotRegular(errno.EINVAL, "not an ordinary file")
    except BaseException:
        os.close(fd)
        raise
    return fd, info


def replace(root: Path, names: Sequence[str], data: bytes) -> None:
    """Make `data` the content of the file `names` below `root`, all at once: it is written beside
    the target and renamed over it, so a reader sees the old file or the new one, and a link that
    stands where the file should be is replaced, never written through. Missing folders are made.
    The file keeps the permissions it had.

    让 `data` 成为 `root` 下面 `names` 这个文件的内容，一次完成：先写在目标旁边，再改名覆盖过去，所
    以读的人看到的要么是旧文件，要么是新文件，文件该在的位置如果站着一个链接，会被替换，绝不会穿过它
    去写。缺的文件夹会创建。文件保持它原来的权限。
    """
    if not names:
        raise IsADirectoryError(errno.EISDIR, "that is the folder itself")
    name = names[-1]
    with below(root, names[:-1], create=True) as parent:
        mode = 0o644
        with contextlib.suppress(FileNotFoundError):
            current = os.stat(name, dir_fd=parent, follow_symlinks=False)
            if stat.S_ISREG(current.st_mode):
                mode = stat.S_IMODE(current.st_mode)
        temporary = f".{name}.{secrets.token_hex(6)}.tmp"
        fd = os.open(
            temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent
        )
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                os.fchmod(handle.fileno(), mode)
            os.rename(temporary, name, src_dir_fd=parent, dst_dir_fd=parent)
        except BaseException:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(temporary, dir_fd=parent)
            raise
