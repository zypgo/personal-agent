"""Mutations for 0.9.5: a Host working in a plain directory can take task after task.

Run: uv run python scripts/mutation/run.py scripts/mutation/lists/v095_direct_inputs.py
Format and meaning: scripts/mutation/run.py.

Every entry breaks one line of how a task's input files are kept. A plain (non-Git) directory used
to get a folder of them for every task, and the next task was refused because that folder was
there: one task per directory, and the person's own directory (their home folder, say) filled with
our files. The listed tests must then fail. Names start with the area (`inputs:`, `reserved:`).

0.9.5 的变异：在普通目录里工作的 Host，可以接一个又一个任务。

运行：uv run python scripts/mutation/run.py scripts/mutation/lists/v095_direct_inputs.py 格式和含义：
scripts/mutation/run.py。

每个条目都会破坏一个任务的输入文件如何保存里的一行。过去，一个普通的（非 Git）目录，每个任务都会得到
一个放这些文件的文件夹，而下一个任务会因为这个文件夹已经在那里而被拒绝：一个目录只能做一个任务，而且
这个人自己的目录（比如他的家目录）会被我们的文件填满。列出的测试这时必须失败。名字以所属区域开头
（`inputs:`、`reserved:`）。
"""

# ruff: noqa

WORKTREES = "src/personal_agent/agent_adapters/worktrees.py"

T = ["tests/test_agent_worktrees.py", "tests/test_v4_native_host.py"]

M = [
    # ---- where the input files go ----------------------------------------------------------------
    # ---- 输入文件放在哪里 ----
    (
        "inputs: a plain directory's input files go to the profile, not into the directory",
        WORKTREES,
        "        input_dir = inputs / attempt_id\n",
        "        input_dir = cwd / RESERVED_INPUTS / attempt_id\n",
        T,
    ),
    (
        "inputs: the profile's input folder is private",
        WORKTREES,
        "inputs.mkdir(mode=0o700, exist_ok=True)",
        "inputs.mkdir(mode=0o777, exist_ok=True)",
        T,
    ),
    (
        "inputs: the profile's input folder can already be there for the next task",
        WORKTREES,
        "inputs.mkdir(mode=0o700, exist_ok=True)",
        "inputs.mkdir(mode=0o700, exist_ok=False)",
        T,
    ),
    (
        "inputs: a Git checkout still gets its input files inside the checkout",
        WORKTREES,
        "input_dir = cwd / RESERVED_INPUTS / attempt_id",
        'input_dir = profile / "inputs" / attempt_id',
        T,
    ),
    # ---- the reserved path ---------------------------------------------------------------------
    # ---- 保留路径 ----
    (
        "reserved: a plain directory is not held up by a folder an older version left in it",
        WORKTREES,
        "source = _directory(source)\n    code, inside = _git(",
        "source = _directory(source)\n    _reserved(source)\n    code, inside = _git(",
        T,
    ),
    (
        "reserved: a Git source still has to keep the path free",
        WORKTREES,
        '    _reserved(source)\n    if inside.strip() != b"true":',
        '    if inside.strip() != b"true":',
        T,
    ),
]
