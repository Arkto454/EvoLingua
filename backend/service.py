## EvoLingua 的 Python HTTP 服务入口：它接收扩展发来的请求，检查参数，安排翻译，再把结果或错误返回给扩展

import logging
import os
import re
import sqlite3
from ssl import SSLError
from contextlib import asynccontextmanager, contextmanager
from functools import partial
from time import perf_counter
from typing import Annotated, Literal
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

import httpx
from fastapi import BackgroundTasks, FastAPI, HTTPException, Path, Request, Response
from pydantic import UUID4, BaseModel, Field, SecretStr, StringConstraints
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .cache import (
    LearningChanged, LearningUnavailable, PreferencesChanged, PreferencesUnavailable,
    SQLiteCache, make_cache_key,
)
from .learning import DocumentSource, Observation, observe_document, recall_sources, resolve_document, visible_words
from .model_provider import CLOUD_TIMEOUT_SECONDS, OLLAMA_TIMEOUT_SECONDS, make_completer
from .preferences import PreferenceSnapshot, make_preferences_fingerprint, resolve_preferences
from .translator import (
    PREFERENCES_PROMPT_VERSION, PROMPT_VERSION, SENSE_HINTS_PROMPT_VERSION,
    TranslationFormatError, translate, translation_format_error,
)


HOST = "127.0.0.1"
PORT = 8765
LOCAL_ORIGIN = f"http://{HOST}:{PORT}"
EXTENSION_ORIGIN = re.compile(r"chrome-extension://[a-p]{32}")
CACHE_WRITE_EXTENSION_ORIGIN = os.environ.get("EVOLINGUA_EXTENSION_ORIGIN", "").strip()
CACHE_MAX_ENTRIES = 5_000
CACHE_TTL_SECONDS = 7 * 24 * 60 * 60
# The extension allows 10 seconds beyond the initial provider timeout.
TRANSLATION_RETRY_TIMEOUT_SECONDS = 8.0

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


@app.get("/health")
def health():
    return {"service": "EvoLingua", "ready": True}


class TranslationDocument(BaseModel):
    url: str = Field(min_length=1, max_length=4096)
    kind: Literal["prose", "selection", "interface"]


class TranslationRequest(BaseModel):
    text: str = Field(min_length=1, max_length=5000)
    target: Literal["简体中文", "繁體中文", "English", "日本語"]
    context: str = Field(default="", max_length=5000)
    operation: Literal["test", "translate"] = "translate"
    page_scope: str | None = None
    document: TranslationDocument | None = None
    api_type: Literal["openai", "anthropic", "gemini", "ollama"]
    model: str = Field(min_length=1, max_length=100)
    base_url: str | None = None
    api_key: SecretStr | None = None


class CacheSettingsRequest(BaseModel):
    enabled: bool = Field(strict=True)


class LearningSettingsRequest(BaseModel):
    enabled: bool = Field(strict=True)


class CacheListRequest(BaseModel):
    page: int = Field(default=1, strict=True, ge=1, le=10_000)


class CacheEntryRequest(BaseModel):
    id: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")


class CacheFeedbackRequest(CacheEntryRequest):
    translation: str = Field(min_length=1)


class ReadingFeedbackRequest(BaseModel):
    id: UUID4
    cache_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    kind: Literal["prose", "selection"]
    page_url: str = Field(min_length=1, max_length=4096)
    text: str = Field(min_length=1, max_length=5000)
    translation: str = Field(min_length=1)


ReviewTranslation = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64000)]


class FeedbackSample(BaseModel):
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=5000)]
    before: ReviewTranslation
    after: ReviewTranslation
    before_ok: bool = Field(strict=True)
    after_ok: bool = Field(strict=True)


class FeedbackReviewRequest(BaseModel):
    request_id: UUID4
    issue: Literal["漏译", "词义", "术语", "指代", "格式", "其他"]
    strategy: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    candidate: ReviewTranslation
    fixed: bool = Field(strict=True)
    samples: list[FeedbackSample] = Field(min_length=1)


def check_management_origin(request: Request, resource: str) -> None:
    origin = request.headers.get("origin", "")
    if origin == LOCAL_ORIGIN:
        return
    if not EXTENSION_ORIGIN.fullmatch(origin):
        raise HTTPException(403, f"请通过本机试译页面或已授权的浏览器扩展管理{resource}。")
    if origin != CACHE_WRITE_EXTENSION_ORIGIN:
        raise HTTPException(403, "请在启动后端前将 EVOLINGUA_EXTENSION_ORIGIN 设为本扩展的来源，再重启后端。")


def check_cache_access(request: Request, *, require_trusted_origin: bool = False) -> None:
    origin = request.headers.get("origin", "")
    if require_trusted_origin:
        check_management_origin(request, "缓存")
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
    check_cache_access(request, require_trusted_origin=True)
    try:
        settings = cache.set_enabled(payload.enabled)
    except (sqlite3.Error, OSError) as error:
        logger.warning("修改缓存设置失败：%s", type(error).__name__)
        raise HTTPException(503, "缓存设置保存失败。") from error
    return {"enabled": settings["enabled"]}


@app.delete("/cache", status_code=204, response_class=Response)
def clear_cache(request: Request):
    check_cache_access(request, require_trusted_origin=True)
    try:
        cache.clear()
    except (sqlite3.Error, OSError) as error:
        logger.warning("清空缓存失败：%s", type(error).__name__)
        raise HTTPException(503, "缓存清空失败。") from error
    return Response(status_code=204)


# 这些 POST 查询只读 SQLite，用浏览器发送的 Origin 限制译文访问。
@app.post("/cache/entries/query")
def list_cache_entries(payload: CacheListRequest, request: Request):
    check_cache_access(request, require_trusted_origin=True)
    try:
        return cache.list_translations(payload.page)
    except (sqlite3.Error, OSError) as error:
        logger.warning("读取缓存列表失败：%s", type(error).__name__)
        raise HTTPException(503, "无法读取缓存列表。") from error


@app.post("/cache/entries/detail")
def get_cache_entry(payload: CacheEntryRequest, request: Request):
    check_cache_access(request, require_trusted_origin=True)
    try:
        entry = cache.get_entry(payload.id)
    except (sqlite3.Error, OSError) as error:
        logger.warning("读取缓存译文失败：%s", type(error).__name__)
        raise HTTPException(503, "无法读取缓存译文。") from error
    if entry is None:
        raise HTTPException(404, "这条缓存已过期或被清空，请刷新列表。")
    return entry


@app.post("/cache/entries/inaccurate", status_code=204, response_class=Response)
def mark_cache_entry_inaccurate(payload: CacheFeedbackRequest, request: Request):
    check_cache_access(request, require_trusted_origin=True)
    try:
        removed = cache.invalidate_translation(payload.id, payload.translation)
    except (sqlite3.Error, OSError) as error:
        logger.warning("移除不准确的译文缓存失败：%s", type(error).__name__)
        raise HTTPException(503, "暂时无法移除这条译文缓存，请稍后重试。") from error
    if not removed:
        raise HTTPException(409, "这条译文已更新或不再有效，请刷新后核对。")
    return Response(status_code=204)


@app.post("/feedback/inaccurate", status_code=204, response_class=Response)
def mark_reading_inaccurate(payload: ReadingFeedbackRequest, request: Request):
    check_management_origin(request, "译文反馈")
    if not getattr(request.app.state, "cache_ready", False):
        raise HTTPException(503, "反馈数据库不可用，请检查本机服务日志后重启服务。")
    try:
        url = urlsplit(payload.page_url)
        allowed = url.scheme in ("http", "https") and url.hostname and url.username is None
    except ValueError:
        allowed = False
    if not allowed or not payload.text.strip() or not payload.translation.strip():
        raise HTTPException(400, "无法识别这条网页译文，请刷新页面后重试。")
    try:
        cache.record_feedback(
            request_id=str(payload.id), kind=payload.kind,
            page_url=urlunsplit((url.scheme, url.netloc, url.path or "/", "", "")),
            original_text=payload.text, translation=payload.translation,
            cache_key=payload.cache_id if payload.kind == "prose" else None,
        )
    except (sqlite3.Error, OSError) as error:
        logger.warning("记录不准确的译文失败：%s", type(error).__name__)
        raise HTTPException(503, "暂时无法保存译文反馈，请稍后重试。") from error
    return Response(status_code=204)


@contextmanager
def feedback_access(request: Request):
    check_management_origin(request, "译文反馈")
    if not getattr(request.app.state, "cache_ready", False):
        raise HTTPException(503, "反馈数据库不可用，请检查本机服务日志后重启服务。")
    try:
        yield
    except (sqlite3.Error, OSError) as error:
        logger.warning("访问译文反馈失败：%s", type(error).__name__)
        raise HTTPException(503, "暂时无法访问译文反馈，请稍后重试。") from error


@app.post("/feedback/query")
def list_feedback(payload: CacheListRequest, request: Request):
    with feedback_access(request):
        return cache.list_feedback(payload.page)


@app.post("/feedback/{feedback_id}/detail")
def get_feedback(feedback_id: UUID4, request: Request):
    with feedback_access(request):
        record = cache.get_feedback(str(feedback_id))
    if record is None:
        raise HTTPException(404, "这条反馈已删除，请刷新列表。")
    return record


@app.post("/feedback/{feedback_id}/reviews", status_code=204, response_class=Response)
def save_feedback_review(feedback_id: UUID4, payload: FeedbackReviewRequest, request: Request):
    with feedback_access(request):
        try:
            saved = cache.save_feedback_review(str(feedback_id), **payload.model_dump(mode="json"))
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
    if not saved:
        raise HTTPException(404, "这条反馈已删除，请刷新列表。")
    return Response(status_code=204)


@app.delete("/feedback/{feedback_id}", status_code=204, response_class=Response)
def delete_feedback(feedback_id: UUID4, request: Request):
    with feedback_access(request):
        removed = cache.delete_feedback(str(feedback_id))
    if not removed:
        raise HTTPException(404, "这条反馈已删除，请刷新列表。")
    return Response(status_code=204)


class PreferenceRequest(BaseModel):
    source: str
    target: str
    translation: str


@contextmanager
def preference_access(request: Request):
    check_management_origin(request, "用户术语")
    try:
        yield
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    except sqlite3.IntegrityError as error:
        raise HTTPException(409, "同一目标语言下已存在该术语，请编辑已有词条。") from error
    except (sqlite3.Error, OSError) as error:
        logger.warning("用户术语管理失败：%s", type(error).__name__)
        raise HTTPException(503, "暂时无法访问用户术语，请稍后重试。") from error


# POST keeps the browser Origin available for the same authorization as writes.
@app.post("/preferences/query")
def list_preferences(request: Request):
    with preference_access(request):
        return {"items": cache.list_preferences()}


@app.post("/preferences", status_code=201)
def create_preference(payload: PreferenceRequest, request: Request):
    with preference_access(request):
        return {"item": cache.create_preference(**payload.model_dump())}


@app.put("/preferences/{preference_id}")
def update_preference(payload: PreferenceRequest, request: Request,
                      preference_id: int = Path(gt=0, le=2**63 - 1)):
    with preference_access(request):
        item = cache.update_preference(preference_id, **payload.model_dump())
    if item is None:
        raise HTTPException(404, "该术语已不存在，请刷新列表。")
    return {"item": item}


@app.delete("/preferences/{preference_id}", status_code=204, response_class=Response)
def delete_preference(request: Request, preference_id: int = Path(gt=0, le=2**63 - 1)):
    with preference_access(request):
        deleted = cache.delete_preference(preference_id)
    if not deleted:
        raise HTTPException(404, "该术语已不存在，请刷新列表。")
    return Response(status_code=204)


@contextmanager
def learning_access(request: Request):
    check_management_origin(request, "自动记忆")
    try:
        yield
    except (sqlite3.Error, OSError) as error:
        raise _learning_error(LearningUnavailable()) from error


@app.post("/learning/query")
def list_learning(request: Request):
    with learning_access(request):
        return cache.list_learning()


@app.put("/learning/settings")
def set_learning(payload: LearningSettingsRequest, request: Request):
    with learning_access(request):
        cache.set_learning_enabled(payload.enabled)
        return cache.list_learning()


@app.delete("/learning/{memory_id}", status_code=204, response_class=Response)
def delete_learning(request: Request, memory_id: int = Path(gt=0, le=2**63 - 1)):
    with learning_access(request):
        if not cache.delete_learning(memory_id):
            raise HTTPException(404, "这条文档记忆已不存在，请刷新列表。")
    return Response(status_code=204)


def _model_error_causes(error):
    # SDKs wrap transport errors; inspect explicit causes without logging their contents.
    causes = []
    current = error
    while current is not None and all(current is not cause for cause in causes):
        causes.append(current)
        current = current.__cause__
    return causes


def _model_error_status(causes):
    for cause in causes:
        response = getattr(cause, "response", None)
        for value in (getattr(cause, "status_code", None), getattr(cause, "code", None),
                      getattr(response, "status_code", None)):
            if type(value) is int and 100 <= value <= 599:
                return value
    return None


def _retryable_model_connection(error):
    causes = _model_error_causes(error)
    if _model_error_status(causes) is not None or any(
        isinstance(cause, (TimeoutError, httpx.TimeoutException, httpx.ProxyError, SSLError)) for cause in causes
    ):
        return False
    return any(isinstance(cause, (ConnectionError, httpx.ConnectError, httpx.ReadError, httpx.RemoteProtocolError))
               for cause in causes)


def _model_error_details(error):
    causes = _model_error_causes(error)
    status = _model_error_status(causes)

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
    elif any(isinstance(cause, (ConnectionError, httpx.NetworkError, httpx.ProxyError, httpx.RemoteProtocolError))
             for cause in causes):
        detail = "无法连接模型服务，请检查网络或代理后重试。"
    else:
        detail = "模型请求失败，请查看本机服务日志后重试。"
    return local_status, detail, status, type(causes[-1]).__name__


def _preferences_error(error: Exception) -> HTTPException:
    if isinstance(error, PreferencesChanged):
        return HTTPException(409, "本次翻译使用的术语已改变，请按新设置重新翻译。")
    logger.warning("无法读取或复核用户术语：%s", type(error.__cause__ or error).__name__)
    return HTTPException(503, "暂时无法读取或核对用户术语，请稍后重试。")


def _learning_error(error: Exception) -> HTTPException:
    if isinstance(error, LearningChanged):
        return HTTPException(409, "本次翻译使用的文档记忆已改变，请重新翻译。")
    logger.warning("无法读取或核对文档记忆：%s", type(error.__cause__ or error).__name__)
    return HTTPException(503, "暂时无法读取或核对文档记忆，请稍后重试。")


def _record_observations(
    store: SQLiteCache, document: DocumentSource, observations: tuple[Observation, ...], revision: int,
) -> None:
    try:
        store.record_learning(document, observations, revision)
    except (sqlite3.Error, OSError) as error:
        logger.warning("记录文档证据失败：%s", type(error).__name__)


@app.post("/translate") # 接收翻译请求
def translate_request(payload: TranslationRequest, request: Request, background_tasks: BackgroundTasks):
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

    preference_snapshot = None
    if payload.operation == "translate":
        try:
            rows = cache.list_preferences(target=payload.target)
        except (sqlite3.Error, OSError) as error:
            raise _preferences_error(error) from error
        preference_snapshot = PreferenceSnapshot(
            text, payload.target, resolve_preferences(text, payload.target, rows),
        )

    learning_snapshot = None
    observations = ()
    document = None
    trusted_document = (preference_snapshot is not None and payload.document is not None
                        and origin == CACHE_WRITE_EXTENSION_ORIGIN and EXTENSION_ORIGIN.fullmatch(origin))
    if trusted_document:
        document = resolve_document(payload.document.url)
        if document is not None:
            sources = recall_sources(text, context, preference_snapshot.terms, cell_enabled=document.cell_enabled)
            if payload.document.kind == "prose":
                observations = observe_document(text, cell_enabled=document.cell_enabled)
            if sources or observations:
                try:
                    learning_snapshot = cache.learning_snapshot(document.scope, sources, visible_words(text, context))
                except (sqlite3.Error, OSError) as error:
                    if sources:
                        raise _learning_error(LearningUnavailable()) from error
                    logger.warning("读取文档学习状态失败：%s", type(error).__name__)
    sense_hints = learning_snapshot.hints if learning_snapshot is not None else []

    def learn_after_response():
        if observations and learning_snapshot is not None and learning_snapshot.revision is not None:
            background_tasks.add_task(_record_observations, cache, document, observations, learning_snapshot.revision)

    def result(translation, source, cache_id=None):
        response = {"translation": translation, "source": source}
        if (trusted_document and payload.document.kind in ("prose", "selection")
                and getattr(request.app.state, "cache_ready", False)):
            response["feedback"] = {"id": str(uuid4()), "cache_id": cache_id}
        return response

    selection = payload.document is not None and payload.document.kind == "selection"
    page_scope = None
    if payload.page_scope and not selection:
        try:
            page_url = urlsplit(payload.page_scope)
            if page_url.scheme in ("http", "https") and page_url.hostname:
                page_scope = payload.page_scope
        except ValueError:
            pass

    cache_key = None
    expected_generation = None
    cached_translation = None
    if (
        preference_snapshot is not None
        and page_scope is not None
        and base_url is not None
        and getattr(request.app.state, "cache_ready", False)
    ):
        try:
            settings = cache.get_settings()
            if settings["enabled"]:
                prompt_version = PROMPT_VERSION
                if preference_snapshot.terms:
                    prompt_version = f"{PROMPT_VERSION}:preferences:{PREFERENCES_PROMPT_VERSION}"
                if sense_hints:
                    prompt_version += f":sense-hints:{SENSE_HINTS_PROMPT_VERSION}"
                cache_key = make_cache_key(
                    page_scope=page_scope,
                    text=text,
                    context=context,
                    target=payload.target,
                    api_type=payload.api_type,
                    base_url=base_url,
                    model=model,
                    prompt_version=prompt_version,
                    preferences_fingerprint=make_preferences_fingerprint(
                        preference_snapshot.terms, sense_hints=sense_hints,
                    ),
                )
                expected_generation = settings["generation"]
                cached_translation = cache.get_translation(cache_key)
        except (sqlite3.Error, OSError) as error:
            cache_key = None
            logger.warning("缓存读取失败，改用模型：%s", type(error).__name__)

    if cached_translation is not None and not translation_format_error(text, cached_translation):
        try:
            cache.ensure_preferences_current(preference_snapshot)
            cache.ensure_learning_current(learning_snapshot)
        except (PreferencesChanged, PreferencesUnavailable) as error:
            raise _preferences_error(error) from error
        except (LearningChanged, LearningUnavailable) as error:
            raise _learning_error(error) from error
        learn_after_response()
        return result(cached_translation, "cache", cache_key)

    started = perf_counter()
    model_timeout = OLLAMA_TIMEOUT_SECONDS if payload.api_type == "ollama" else CLOUD_TIMEOUT_SECONDS
    deadline = started + model_timeout + TRANSLATION_RETRY_TIMEOUT_SECONDS
    completer = partial(
        make_completer,
        api_type=payload.api_type,
        model=model,
        base_url=base_url,
        api_key=api_key,
    )

    def retry_complete(messages, error):
        if not isinstance(error, TranslationFormatError) and not _retryable_model_connection(error):
            raise error
        timeout = min(TRANSLATION_RETRY_TIMEOUT_SECONDS, deadline - perf_counter())
        if timeout < 1.0:
            raise error
        return completer(timeout_seconds=timeout)(messages)

    try:
        translation = translate(
            text, payload.target, complete=completer(), context=context,
            selection=selection and payload.operation == "translate",
            preferences=preference_snapshot.terms if preference_snapshot is not None else None,
            sense_hints=sense_hints,
            retry_complete=retry_complete,
        )
    except Exception as error:
        local_status, detail, upstream_status, cause_type = _model_error_details(error)
        logger.warning(
            "模型请求失败 type=%s cause=%s upstream_status=%s elapsed=%.3fs",
            type(error).__name__, cause_type,
            upstream_status if upstream_status is not None else "-", perf_counter() - started,
        )
        raise HTTPException(local_status, detail) from error

    saved = False
    if preference_snapshot is not None:
        try:
            if cache_key is not None and expected_generation is not None:
                try:
                    saved = cache.put_translation(
                        cache_key,
                        translation,
                        ttl_seconds=CACHE_TTL_SECONDS,
                        expected_generation=expected_generation,
                        original_text=text,
                        preference_snapshot=preference_snapshot,
                        learning_snapshot=learning_snapshot,
                    )
                except (sqlite3.Error, OSError) as error:
                    logger.warning("缓存写入失败，重新核对生效的翻译条件：%s", type(error).__name__)
                    cache.ensure_preferences_current(preference_snapshot)
                    cache.ensure_learning_current(learning_snapshot)
            else:
                cache.ensure_preferences_current(preference_snapshot)
                cache.ensure_learning_current(learning_snapshot)
        except (PreferencesChanged, PreferencesUnavailable) as error:
            raise _preferences_error(error) from error
        except (LearningChanged, LearningUnavailable) as error:
            raise _learning_error(error) from error
        if saved:
            try:
                cache.cleanup(max_entries=CACHE_MAX_ENTRIES)
            except (sqlite3.Error, OSError) as error:
                logger.warning("缓存清理失败，保留模型译文：%s", type(error).__name__)

    learn_after_response()
    return result(translation, "model", cache_key if saved else None)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host=HOST, port=PORT)
