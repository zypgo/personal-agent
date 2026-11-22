"""Packaged access to the same standard-library bridge shipped to remote agents.

把发给远端 agent 的那份纯标准库 bridge 打包起来，本地也用同一份。
"""

from personal_agent.agent_adapters.bridge import (
    BridgeError,
    Credentials,
    RequestError,
    WorkerBridge,
    WorkerClient,
    control_origin,
    load_credentials,
    public_result,
    setup_credentials,
    update_credentials,
)

__all__ = [
    "BridgeError",
    "Credentials",
    "RequestError",
    "WorkerBridge",
    "WorkerClient",
    "control_origin",
    "load_credentials",
    "public_result",
    "setup_credentials",
    "update_credentials",
]
