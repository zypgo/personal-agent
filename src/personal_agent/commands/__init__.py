"""Sub-commands of `pa` that live outside cli.py. Each module builds a typer app from the pieces
cli.py hands it (how to open the app, where to print), so the commands can be tested in-process
against the same wiring as the rest of the CLI.

`pa` 在 cli.py 之外的子命令。每个模块用 cli.py 交给它的那些部件（怎么打开应用，往哪里打印）搭出一个
typer 应用，这样这些命令就能在进程内，用和 CLI 其余部分相同的接线来测试。
"""
