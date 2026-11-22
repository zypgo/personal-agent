"""Mutations for 0.9.5: a Host working in a plain directory can take task after task.

Run: uv run python scripts/mutation/run.py scripts/mutation/lists/v095_direct_inputs.py
Format and meaning: scripts/mutation/run.py.

Every entry breaks one line of how a task's input files are kept. A plain (non-Git) directory used
to get a folder of them for every task, and the next task was refused because that folder was
there: one task per directory, and the person's own directory (their home folder, say) filled with
our files. The listed tests must then fail. Names start with the area (`inputs:`, `reserved:`).
"""

# ruff: noqa

WORKTREES = "src/personal_agent/agent_adapters/worktrees.py"

T = ["tests/test_agent_worktrees.py", "tests/test_v4_native_host.py"]

M = [
    # ---- where the input files go ----------------------------------------------------------------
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
