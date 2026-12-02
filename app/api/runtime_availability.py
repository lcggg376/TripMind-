import os

from fastapi import HTTPException, Request

from app.core.auth import decode_token
from app.llm.factory import resolve_llm_provider


def missing_model_key():
    provider = resolve_llm_provider()
    # Both conversation graphs select DeepSeek explicitly; planning also uses the configured provider.
    for provider in dict.fromkeys(("deepseek", provider)):
        key = f"{provider.upper()}_API_KEY"
        if not os.getenv(key, "").strip():
            return key
    return None


def require_model_runtime(request: Request):
    key = getattr(request.app.state, "missing_model_key", None)
    if key:
        token = request.headers.get("authorization", "").removeprefix("Bearer ")
        if not token or not decode_token(token):
            raise HTTPException(401, "请先登录")
        raise HTTPException(503, f"AI 规划尚未配置，请设置 {key} 并重启服务。")
