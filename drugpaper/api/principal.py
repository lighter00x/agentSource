"""当前用户的依赖入口。

多租户暂不实现：这里固定返回默认用户，API 路由统一通过 `UserIdDep` 取值。
后续接入鉴权时，只需替换 `get_user_id`，查询与存储层已经按 user_id 预留。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends

DEFAULT_USER = "default"


async def get_user_id() -> str:
    # TODO(multi-tenancy): 从认证令牌/会话中解析用户；当前保持单用户行为。
    return DEFAULT_USER


UserIdDep = Annotated[str, Depends(get_user_id)]
