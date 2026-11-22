"""Durable, approval-bound jobs on user-owned execution nodes.

Store is imported explicitly from execution.store so schema migrations do not import the App.

在用户自己的执行节点上运行的、持久的、绑定审批的任务。

Store 要显式地从 execution.store 导入，这样表结构迁移就不用导入 App。
"""

from personal_agent.execution.models import ExecutionConflict, ExecutionError

__all__ = ["ExecutionConflict", "ExecutionError"]
