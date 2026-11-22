"""Identity and project boundaries for a small, trusted collaboration instance.

给一个小而可信的协作实例用的身份和项目边界。
"""

from personal_agent.collaboration.models import OWNER_ID, OWNER_SPACE, AccessDenied, IdentityError

__all__ = ["OWNER_ID", "OWNER_SPACE", "AccessDenied", "IdentityError"]
