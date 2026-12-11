"""内网 Token 校验（常量时间比较），所有 /internal/* 端点统一挂载。"""
from __future__ import annotations

import hmac
from typing import Optional

from fastapi import Header

from app.config import get_settings
from app.core.models import ApiError, ErrorCode


def verify_internal_token(
    x_internal_token: Optional[str] = Header(default=None, alias="X-Internal-Token"),
) -> None:
    """校验 X-Internal-Token；缺失或错误抛出 401 UNAUTHORIZED。"""
    settings = get_settings()
    expected = settings.internal_token
    provided = x_internal_token or ""
    if not expected or not provided or not hmac.compare_digest(provided, expected):
        raise ApiError(
            code=ErrorCode.UNAUTHORIZED,
            message="缺失或错误的内网 Token",
            status_code=401,
        )
