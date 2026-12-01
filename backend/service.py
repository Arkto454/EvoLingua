## EvoLingua 的 Python HTTP 服务入口：它接收扩展发来的请求，检查参数，安排翻译，再把结果或错误返回给扩展

import logging
import re
import sqlite3
from contextlib import asynccontextmanager
from time import perf_counter
from typing import Literal
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, HTTPException, Request, Response
from pydantic import BaseModel, Field, SecretStr
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .cache import SQLiteCache, make_cache_key
from .model_provider import make_completer
from .translator import PROMPT_VERSION, translate


HOST = "127.0.0.1"
PORT = 8765
LOCAL_ORIGIN = f"http://{HOST}:{PORT}"
EXTENSION_ORIGIN = re.compile(r"chrome-extension://[a-p]{32}")
CACHE_MAX_ENTRIES = 5_000
CACHE_TTL_SECONDS = 7 * 24 * 60 * 60

logger = logging.getLogger(__name__)
cache = SQLiteCache()


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.cache_ready = False
    try:
        cache.initialize()
        cache.cleanup(max_entries=CACHE_MAX_ENTRIES)
    except (sqlite3.Error, OSError) as error:
        logger.warning("缓存初始化失败，本次启动跳过缓存：%s", type(error).__name__)
    else:
        app.state.cache_ready = True
    yield


app = FastAPI(title="EvoLingua 本机翻译服务", lifespan=lifespan) # 创建应用对象
app.add_middleware(TrustedHostMiddleware, allowed_hosts=[HOST])


class TranslationRequest(BaseModel):
    text: str = Field(min_length=1, max_length=5000)
    target: Literal["简体中文", "繁體中文", "English", "日本語"]
    context: str = Field(default="", max_length=5000)
    operation: Literal["test", "translate"] = "translate"
    page_scope: str | None = None
    api_type: Literal["openai", "anthropic", "gemini", "ollama"]
    model: str = Field(min_length=1, max_length=100)
    base_url: str | None = None
    api_key: SecretStr | None = None


class CacheSettingsRequest(BaseModel):
    enabled: bool = Field(strict=True)


def check_cache_access(request: Request, *, write: bool = False) -> None:
    origin = request.headers.get("origin", "")
    if write:
        if origin != LOCAL_ORIGIN:
            raise HTTPException(403, "请通过本机试译页面管理缓存。")
    elif origin and origin != LOCAL_ORIGIN and not EXTENSION_ORIGIN.fullmatch(origin):
        raise HTTPException(403, "请通过本机试译页面或浏览器扩展读取缓存设置。")
    if not getattr(request.app.state, "cache_ready", False):
        raise HTTPException(503, "缓存数据库不可用，请检查本机服务日志后重启服务。")


@app.get("/cache/settings")
def get_cache_settings(request: Request):
    check_cache_access(request)
    try:
        settings = cache.get_settings()
    except (sqlite3.Error, OSError) as error:
        logger.warning("读取缓存设置失败：%s", type(error).__name__)
        raise HTTPException(503, "无法读取缓存设置。") from error
    return {"enabled": settings["enabled"]}


@app.put("/cache/settings")
def set_cache_settings(payload: CacheSettingsRequest, request: Request):
    check_cache_access(request, write=True)
    try:
        settings = cache.set_enabled(payload.enabled)
    except (sqlite3.Error, OSError) as error:
        logger.warning("修改缓存设置失败：%s", type(error).__name__)
        raise HTTPException(503, "缓存设置保存失败。") from error
    return {"enabled": settings["enabled"]}


@app.delete("/cache", status_code=204, response_class=Response)
def clear_cache(request: Request):
    check_cache_access(request, write=True)
    try:
        cache.clear()
    except (sqlite3.Error, OSError) as error:
        logger.warning("清空缓存失败：%s", type(error).__name__)
        raise HTTPException(503, "缓存清空失败。") from error
    return Response(status_code=204)


def _model_error_details(error):
    # SDKs wrap transport errors; inspect explicit causes without logging their contents.
    causes = []
    current = error
    while current is not None and all(current is not cause for cause in causes):
        causes.append(current)
        current = current.__cause__

    status = None
    for cause in causes:
        response = getattr(cause, "response", None)
        for value in (getattr(cause, "status_code", None), getattr(cause, "code", None),
                      getattr(response, "status_code", None)):
            if type(value) is int and 100 <= value <= 599:
                status = value
                break
        if status is not None:
            break

    messages = {
        401: "API Key 无效。",
        402: "账户余额不足。",
        403: "模型服务拒绝访问，请检查 API Key 权限。",
        404: "模型或接口不存在，请检查配置。",
        429: "请求过于频繁，请稍后重试。",
    }
    local_status = 502
    if isinstance(error, ModuleNotFoundError):
        local_status = 503
        detail = f"本机服务缺少 Python 包 {error.name}。"
    elif isinstance(error, ValueError):
        detail = str(error)
    elif status in messages:
        detail = messages[status]
    elif status in (408, 504) or any(isinstance(cause, (TimeoutError, httpx.TimeoutException)) for cause in causes):
        detail = "模型服务响应超时，请稍后重试。"
    elif status is not None:
        detail = f"模型服务返回 HTTP {status}，请稍后重试。"
    elif any(isinstance(cause, (ConnectionError, httpx.NetworkError, httpx.ProxyError)) for cause in causes):
        detail = "无法连接模型服务，请检查网络或代理后重试。"
    else:
        detail = "模型请求失败，请查看本机服务日志后重试。"
    return local_status, detail, status, type(causes[-1]).__name__


@app.post("/translate") # 接收翻译请求
def translate_request(payload: TranslationRequest, request: Request):
    origin = request.headers.get("origin", "")
    if origin != LOCAL_ORIGIN and not EXTENSION_ORIGIN.fullmatch(origin):
        raise HTTPException(403, "请通过本机试译页面或浏览器扩展发起请求。")

    text = payload.text.strip()
    model = payload.model.strip()
    context = payload.context.strip()
    base_url = (payload.base_url.strip() or None) if payload.base_url else None
    if payload.api_type == "ollama" and base_url is None:
        base_url = "http://127.0.0.1:11434"
    if not text or not model:
        raise HTTPException(400, "原文和模型名称不能为空。")
    api_key = payload.api_key.get_secret_value().strip() if payload.api_key else None
    if payload.api_type != "ollama" and not api_key:
        raise HTTPException(400, "请先填写翻译服务的 API Key。")

    page_scope = None
    if payload.page_scope:
        try:
            page_url = urlsplit(payload.page_scope)
            if page_url.scheme in ("http", "https") and page_url.hostname:
                page_scope = payload.page_scope
        except ValueError:
            pass

    cache_key = None
    expected_generation = None
    if (
        payload.operation == "translate"
        and page_scope is not None
        and base_url is not None
        and getattr(request.app.state, "cache_ready", False)
    ):
        try:
            settings = cache.get_settings()
            if settings["enabled"]:
                cache_key = make_cache_key(
                    page_scope=page_scope,
                    text=text,
                    context=context,
                    target=payload.target,
                    api_type=payload.api_type,
                    base_url=base_url,
                    model=model,
                    prompt_version=PROMPT_VERSION,
                )
                expected_generation = settings["generation"]
                cached_translation = cache.get_translation(cache_key)
                if cached_translation is not None:
                    return {"translation": cached_translation, "source": "cache"}
        except (sqlite3.Error, OSError) as error:
            cache_key = None
            logger.warning("缓存读取失败，改用模型：%s", type(error).__name__)

    started = perf_counter()
    try:
        complete = make_completer(
            api_type=payload.api_type,
            model=model,
            base_url=base_url,
            api_key=api_key,
        )
        translation = translate(text, payload.target, complete=complete, context=context)
    except Exception as error:
        local_status, detail, upstream_status, cause_type = _model_error_details(error)
        logger.warning(
            "模型请求失败 type=%s cause=%s upstream_status=%s elapsed=%.3fs",
            type(error).__name__, cause_type,
            upstream_status if upstream_status is not None else "-", perf_counter() - started,
        )
        raise HTTPException(local_status, detail) from error

    if cache_key is not None and expected_generation is not None:
        try:
            saved = cache.put_translation(
                cache_key,
                translation,
                ttl_seconds=CACHE_TTL_SECONDS,
                expected_generation=expected_generation,
            )
            if saved:
                cache.cleanup(max_entries=CACHE_MAX_ENTRIES)
        except (sqlite3.Error, OSError) as error:
            logger.warning("缓存写入或清理失败，保留模型译文：%s", type(error).__name__)

    return {"translation": translation, "source": "model"}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host=HOST, port=PORT)
