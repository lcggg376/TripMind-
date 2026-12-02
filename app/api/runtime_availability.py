import os

from fastapi import HTTPException, Request

from app.core.auth import decode_token


def missing_model_key() -> str | None:
    # Chat and planning both select DeepSeek explicitly. Auxiliary models configure themselves.
    return None if os.getenv("DEEPSEEK_API_KEY", "").strip() else "DEEPSEEK_API_KEY"


def require_model_runtime(request: Request):
    key = getattr(request.app.state, "missing_model_key", None)
    if key:
        authorization = request.headers.get("authorization", "")
        if not authorization.startswith("Bearer ") or not decode_token(authorization[7:]):
            raise HTTPException(401, "请先登录")
        raise HTTPException(503, f"AI 规划尚未配置，请设置 {key} 并重启服务。")
