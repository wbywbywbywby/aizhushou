# Copyright 2025 Beijing Volcano Engine Technology Co., Ltd. All Rights Reserved.
# SPDX-license-identifier: BSD-3-Clause

from __future__ import annotations

import asyncio
import hashlib
import hmac
import inspect
import json
import math
import os
import re
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote

import httpx
import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse

from .rag import stream_llm
from .token import AccessToken, privileges
from .util import assert_condition, js_truthy, read_files, wrapper

# 服务端只代理这两个 VoiceChat 动作，其它 Action 一律拒绝
START_ACTION = "StartVoiceChat"
STOP_ACTION = "StopVoiceChat"
ALLOWED_ACTIONS = {START_ACTION, STOP_ACTION}

# RTC OpenAPI 的固定参数：请求地址、签名区域和服务名
RTC_API_VERSION = "2025-06-01"
RTC_ENDPOINT = "https://rtc.volcengineapi.com"
RTC_REGION = "cn-north-1"
RTC_SERVICE = "rtc"

# server 目录位置；.env.local 在上一级项目根目录，而不是 server 目录内
PROJECT_ROOT = Path(__file__).resolve().parents[2]
ENV_PATH = PROJECT_ROOT.parent / ".env.local"

# 哨兵值：区分“未配置该字段”和“配置为空”，对应 JS 中的 undefined
UNDEFINED = object()

Config = dict[str, Any]
RuntimeScene = dict[str, Any]
Session = dict[str, Any]
InvokeVoiceChat = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]


def _normalize_json(value: Any) -> Any:
    """规整数值：非有限浮点转 None，整数值的浮点去掉小数位，贴近 JS 的序列化结果。"""
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        if value.is_integer():
            return int(value)
        return value
    if isinstance(value, list):
        return [_normalize_json(item) for item in value]
    if isinstance(value, dict):
        return {key: _normalize_json(item) for key, item in value.items()}
    return value


def _json_stringify(value: Any) -> str:
    """紧凑 JSON 序列化：不转义中文、不加空格，保证与 Node 服务输出一致。"""
    return json.dumps(
        _normalize_json(value), ensure_ascii=False, separators=(",", ":")
    )


class JavaScriptJSONResponse(JSONResponse):
    """统一响应序列化方式，避免 Python 默认 JSON 格式与前端预期不一致。"""

    def render(self, content: Any) -> bytes:
        return _json_stringify(content).encode("utf-8")


def _required(value: Any, name: str) -> str:
    """校验必需配置项：去除首尾空格后不能为空。"""
    normalized = value.strip() if value is not None else None
    if not normalized:
        raise Exception(f"{name} 不能为空")
    return normalized


def _parse_port(value: Any) -> int:
    """解析端口：必须是正整数，非法值直接报错，不做静默回退。"""
    try:
        if isinstance(value, str) and not value.strip():
            number = 0.0
        else:
            number = float(value)
    except (TypeError, ValueError):
        raise Exception("PORT 必须为正整数") from None
    if not math.isfinite(number) or not number.is_integer() or number <= 0:
        raise Exception("PORT 必须为正整数")
    return int(number)


def load_runtime_config(env: Mapping[str, Any] | None = None) -> Config:
    """读取运行配置：RTC 凭证必填，云端 AK/SK 必须成对出现，其余项有默认值。"""
    env = os.environ if env is None else env
    access_key_id = env.get("VOLCENGINE_ACCESS_KEY_ID")
    access_key_id = access_key_id.strip() if access_key_id is not None else None
    secret_key = env.get("VOLCENGINE_SECRET_ACCESS_KEY")
    secret_key = secret_key.strip() if secret_key is not None else None
    if bool(access_key_id) != bool(secret_key):
        raise Exception(
            "VOLCENGINE_ACCESS_KEY_ID 和 VOLCENGINE_SECRET_ACCESS_KEY 必须同时配置"
        )

    business_id = env.get("RTC_BUSINESS_ID")
    business_id = business_id.strip() if business_id is not None else None
    host = env.get("HOST")
    host = host.strip() if host is not None else None
    # 未配置 BusinessId 时保留哨兵，后续序列化不会输出该字段
    return {
        "appId": _required(env.get("RTC_APP_ID"), "RTC_APP_ID"),
        "appKey": _required(env.get("RTC_APP_KEY"), "RTC_APP_KEY"),
        "businessId": business_id or UNDEFINED,
        "host": host or "127.0.0.1",
        "port": _parse_port(env.get("PORT") or 3001),
        "env": env,
        "credential": {
            "accessKeyId": _required(
                access_key_id, "VOLCENGINE_ACCESS_KEY_ID"
            ),
            "secretKey": _required(
                secret_key, "VOLCENGINE_SECRET_ACCESS_KEY"
            ),
        },
    }


def _deep_clone(value: Any) -> Any:
    """通过 JSON 序列化做深拷贝，避免运行时改动污染磁盘上的场景定义。"""
    return json.loads(_json_stringify(value))


def validate_scene(scene_id: str, value: Any) -> None:
    """校验场景结构：必须是对象，且具备 SceneConfig、VoiceChat 及固定的 Agent UserId。"""
    if not js_truthy(value) or not isinstance(value, dict):
        raise Exception(f"{scene_id}: scene 必须为对象")
    scene_config = value.get("SceneConfig")
    if not js_truthy(scene_config) or not isinstance(scene_config, (dict, list)):
        raise Exception(f"{scene_id}: SceneConfig 不能为空")
    voice_chat = value.get("VoiceChat")
    voice_config = voice_chat.get("Config") if isinstance(voice_chat, dict) else None
    agent_config = (
        voice_chat.get("AgentConfig") if isinstance(voice_chat, dict) else None
    )
    if not js_truthy(voice_config) or not js_truthy(agent_config):
        raise Exception(f"{scene_id}: VoiceChat.Config 和 VoiceChat.AgentConfig 不能为空")
    user_id = agent_config.get("UserId") if isinstance(agent_config, dict) else None
    if not isinstance(user_id, str) or not user_id.strip():
        raise Exception(f"{scene_id}: VoiceChat.AgentConfig.UserId 不能为空")


def create_rtc_token(config: Config, room_id: str, user_id: str) -> str:
    """生成进房 Token：同时授予订阅与发布权限，有效期 24 小时。"""
    key = AccessToken(config["appId"], config["appKey"], room_id, user_id)
    key.add_privilege(privileges["PrivSubscribeStream"], 0)
    key.add_privilege(privileges["PrivPublishStream"], 0)
    key.expire_time(int(time.time()) + 24 * 3600)
    return key.serialize()


def _property(value: Any, key: str, default: Any = UNDEFINED) -> Any:
    """安全读取嵌套字段，缺失或类型不符时返回默认值，避免链式取值报错。"""
    return value.get(key, default) if isinstance(value, dict) else default


def create_runtime_scenes(
    scene_definitions: Mapping[str, Any], config: Config
) -> dict[str, RuntimeScene]:
    """为每个场景生成独立的房间、用户、任务和 Token，并整理前端展示所需字段。"""
    runtime_scenes = {}
    for scene_id, definition in scene_definitions.items():
        validate_scene(scene_id, definition)
        # 每个会话每个场景单独生成身份，互不干扰
        room_id = str(uuid.uuid4())
        user_id = str(uuid.uuid4())
        task_id = str(uuid.uuid4())
        voice_chat = _deep_clone(definition["VoiceChat"])
        voice_config = voice_chat["Config"]
        avatar_config = _property(voice_config, "AvatarConfig")
        vision_config = _property(_property(voice_config, "LLMConfig"), "VisionConfig")
        snapshot_config = _property(vision_config, "SnapshotConfig")

        # SceneConfig 平铺进 scene，供前端直接读取
        scene = {"id": scene_id}
        scene_config = _deep_clone(definition["SceneConfig"])
        if isinstance(scene_config, dict):
            scene.update(scene_config)
        else:
            scene.update({str(index): item for index, item in enumerate(scene_config)})
        scene["botName"] = voice_chat["AgentConfig"]["UserId"]
        # 以下标记用于前端决定是否展示数字人、打断、视觉相关 UI
        scene["isAvatarScene"] = js_truthy(_property(avatar_config, "Enabled", None))
        avatar_background = _property(avatar_config, "BackgroundUrl")
        if avatar_background is not UNDEFINED:
            scene["avatarBgUrl"] = avatar_background
        scene["isInterruptMode"] = (
            _property(voice_config, "InterruptMode", None) == 0
        )
        scene["isVision"] = js_truthy(_property(vision_config, "Enable", None))
        scene["isScreenMode"] = _property(snapshot_config, "StreamType", None) == 1

        # 返回给前端的 RTC 参数，不含 AppKey 等敏感信息
        rtc = {"AppId": config["appId"]}
        if config.get("businessId", UNDEFINED) is not UNDEFINED:
            rtc["BusinessId"] = config["businessId"]
        rtc.update(
            {
                "RoomId": room_id,
                "UserId": user_id,
                "Token": create_rtc_token(config, room_id, user_id),
            }
        )
        runtime_scenes[scene_id] = {
            "scene": scene,
            "rtc": rtc,
            "voiceChat": voice_chat,
            "roomId": room_id,
            "userId": user_id,
            "taskId": task_id,
            # 通话状态机：idle -> starting -> active -> stopping -> idle
            "status": "idle",
            # 正在进行的 OpenAPI 调用，用于合并并发请求
            "pending": None,
        }
    return runtime_scenes


def expand_env_references(value: Any, env: Mapping[str, Any]) -> Any:
    """递归展开场景中的 ${ENV_NAME} 引用，只匹配完整字符串，避免误替换普通文本。"""
    if isinstance(value, list):
        return [expand_env_references(item, env) for item in value]
    if isinstance(value, dict):
        return {
            key: expand_env_references(item, env) for key, item in value.items()
        }
    if not isinstance(value, str):
        return value
    match = re.fullmatch(r"\$\{([A-Z_][A-Z0-9_]*)\}", value)
    if not match:
        return value
    if match[1] not in env:
        raise Exception(f"缺少环境变量 {match[1]}")
    return env[match[1]]


def build_start_request(runtime_scene: RuntimeScene, config: Config) -> dict[str, Any]:
    """拼装 StartVoiceChat 请求体，运行期字段由服务端注入，不写回场景文件。"""
    voice_chat = expand_env_references(
        _deep_clone(runtime_scene["voiceChat"]), config["env"]
    )
    request = dict(voice_chat)
    request["AppId"] = config["appId"]
    if config.get("businessId", UNDEFINED) is not UNDEFINED:
        request["BusinessId"] = config["businessId"]
    request["RoomId"] = runtime_scene["roomId"]
    request["TaskId"] = runtime_scene["taskId"]
    request["AgentConfig"] = {
        **voice_chat["AgentConfig"],
        "TargetUserId": [runtime_scene["userId"]],
        "EnableConversationStateCallback": True,
    }
    return request


def build_stop_request(runtime_scene: RuntimeScene, config: Config) -> dict[str, Any]:
    """拼装 StopVoiceChat 请求体，只需定位到具体任务。"""
    return {
        "AppId": config["appId"],
        "RoomId": runtime_scene["roomId"],
        "TaskId": runtime_scene["taskId"],
    }


def _uri_escape(value: Any) -> str:
    """按火山签名规范转义，只保留 RFC3986 的非保留字符。"""
    return quote(str(value), safe="-_.~")


def _query_params_to_string(params: Mapping[str, Any]) -> str:
    """把查询参数拼成规范的 key=value&... 形式，数组值排序后展开。"""
    parts = []
    for key, value in params.items():
        if value is None or value is UNDEFINED:
            continue
        escaped_key = _uri_escape(key)
        if not escaped_key:
            continue
        if isinstance(value, list):
            escaped_values = sorted(_uri_escape(item) for item in value)
            parts.append(
                f"{escaped_key}=" + f"&{escaped_key}=".join(escaped_values)
            )
        else:
            parts.append(f"{escaped_key}={_uri_escape(value)}")
    return "&".join(parts)


def _hmac_sha256(key: bytes, value: str) -> bytes:
    """HMAC-SHA256 简写，签名链每一层复用。"""
    return hmac.new(key, value.encode(), hashlib.sha256).digest()


def _add_authorization(
    request_data: dict[str, Any],
    credentials: Mapping[str, str],
    service_name: str,
    now: datetime | None = None,
) -> None:
    """实现火山引擎 OpenAPI 的 HMAC-SHA256 请求签名，把 X-Date、Body 摘要和 Authorization 写入请求头。"""
    now = datetime.now(timezone.utc) if now is None else now
    date_time = now.strftime("%Y%m%dT%H%M%SZ")
    date = date_time[:8]
    headers = request_data["headers"]
    headers["X-Date"] = date_time
    body = request_data.get("body")
    if js_truthy(body):
        # 请求体摘要参与签名，必须与实际发送的字节完全一致
        serialized_body = body if isinstance(body, str) else _json_stringify(body)
        headers["X-Content-Sha256"] = hashlib.sha256(
            serialized_body.encode()
        ).hexdigest()

    # 这些请求头不参与签名
    unsignable = {
        "authorization",
        "content-type",
        "content-length",
        "user-agent",
        "presigned-expires",
        "expect",
    }
    signable = sorted(
        (key.lower(), value)
        for key, value in headers.items()
        if key.lower() not in unsignable
    )
    canonical_headers = "\n".join(
        f"{key}:{re.sub(r'\\s+', ' ', str(value)).strip()}"
        for key, value in signable
    )
    signed_headers = ";".join(key for key, _ in signable)
    body_hash = headers.get("X-Content-Sha256", hashlib.sha256(b"").hexdigest())
    canonical = "\n".join(
        [
            request_data["method"].upper(),
            request_data.get("pathname") or "/",
            _query_params_to_string(request_data.get("params", {})),
            canonical_headers + "\n",
            signed_headers,
            body_hash,
        ]
    )
    # 签名作用域：日期/区域/服务/request
    scope = f"{date}/{request_data['region']}/{service_name}/request"
    string_to_sign = "\n".join(
        [
            "HMAC-SHA256",
            date_time,
            scope,
            hashlib.sha256(canonical.encode()).hexdigest(),
        ]
    )
    # 逐层派生签名密钥：日期 -> 区域 -> 服务 -> request
    date_key = _hmac_sha256(credentials["secretKey"].encode(), date)
    region_key = _hmac_sha256(date_key, request_data["region"])
    service_key = _hmac_sha256(region_key, service_name)
    signing_key = _hmac_sha256(service_key, "request")
    signature = _hmac_sha256(signing_key, string_to_sign).hex()
    headers["Authorization"] = (
        f"HMAC-SHA256 Credential={credentials['accessKeyId']}/{scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )


async def _fetch(url: str, options: Mapping[str, Any]) -> httpx.Response:
    """默认的 HTTP 实现，测试中可替换为假的 fetch。"""
    async with httpx.AsyncClient(timeout=None) as client:
        return await client.post(
            url, headers=options["headers"], content=options["body"]
        )


def create_openapi_invoker(
    config: Config,
    fetch_impl: Callable[[str, Mapping[str, Any]], Awaitable[Any]] | None = None,
) -> InvokeVoiceChat:
    """构造 OpenAPI 调用器：签名后发起请求，并返回云端 JSON 结果。"""
    fetch_impl = fetch_impl or _fetch

    async def invoke(action: str, body: dict[str, Any]) -> dict[str, Any]:
        request_data = {
            "region": RTC_REGION,
            "method": "POST",
            "params": {"Action": action, "Version": RTC_API_VERSION},
            "headers": {
                "Host": "rtc.volcengineapi.com",
                "Content-type": "application/json",
            },
            "body": body,
        }
        _add_authorization(request_data, config["credential"], RTC_SERVICE)
        query = _query_params_to_string(request_data["params"])
        response = await fetch_impl(
            f"{RTC_ENDPOINT}?{query}",
            {
                "method": "POST",
                "headers": request_data["headers"],
                "body": _json_stringify(body),
            },
        )
        result = response.json()
        if inspect.isawaitable(result):
            result = await result
        return result

    return invoke


def response_succeeded(response: Any) -> bool:
    """按 OpenAPI 约定判断业务是否成功：只看 ResponseMetadata.Error，而不是 HTTP 状态码。"""
    metadata = _property(response, "ResponseMetadata")
    return not js_truthy(_property(metadata, "Error", None))


def local_success(action: str) -> dict[str, Any]:
    """本地短路响应：无需真正调用云端时返回结构一致的伪结果。"""
    return {
        "ResponseMetadata": {
            "Action": action,
            "RequestId": f"local-{uuid.uuid4()}",
        },
        "Result": "ok",
    }


async def _parse_body(request: Request) -> Any:
    """解析请求体：支持 JSON 与表单编码，停止请求在页面卸载时会用表单发送。"""
    content_type = request.headers.get("content-type", "").split(";", 1)[0].lower()
    raw = await request.body()
    if not raw:
        return {}
    if content_type == "application/json" or content_type.endswith("+json"):
        value = json.loads(raw)
        if not isinstance(value, (dict, list)):
            raise ValueError("strict JSON body must be an object or array")
        return value
    if content_type == "application/x-www-form-urlencoded":
        values = parse_qs(raw.decode(), keep_blank_values=True)
        return {
            key: items[0] if len(items) == 1 else items
            for key, items in values.items()
        }
    return {}


def create_app(
    *,
    config: Config | None = None,
    scene_definitions: Mapping[str, Any] | None = None,
    invoke_voice_chat: InvokeVoiceChat | None = None,
    fetch_impl: Callable[[str, Mapping[str, Any]], Awaitable[Any]] | None = None,
    env: Mapping[str, Any] | None = None,
) -> FastAPI:
    """创建应用实例；测试可通过参数注入配置、场景与假的 OpenAPI 调用器。"""
    config = load_runtime_config(env) if config is None else config
    definitions = (
        read_files(PROJECT_ROOT / "scenes", ".json")
        if scene_definitions is None
        else scene_definitions
    )
    invoke_voice_chat = invoke_voice_chat or create_openapi_invoker(config, fetch_impl)
    # 会话只保存在内存中，服务重启后失效，前端需重新获取
    sessions: dict[str, Session] = {}

    def create_session() -> Session:
        """新建会话：一次性生成该会话下所有场景的独立身份。"""
        session_id = str(uuid.uuid4())
        session = {
            "id": session_id,
            "activeSceneId": None,
            "scenes": create_runtime_scenes(definitions, config),
        }
        sessions[session_id] = session
        return session

    def release_session_call(session: Session, runtime_scene: RuntimeScene) -> None:
        """释放通话占用：场景回到空闲，并清空会话当前活跃场景。"""
        runtime_scene["status"] = "idle"
        if session["activeSceneId"] == runtime_scene["scene"]["id"]:
            session["activeSceneId"] = None

    async def start_session_scene(
        session: Session, runtime_scene: RuntimeScene
    ) -> dict[str, Any]:
        """启动场景通话：按状态机处理重复、并发与失败回滚。"""
        assert_condition(
            not js_truthy(session["activeSceneId"])
            or session["activeSceneId"] == runtime_scene["scene"]["id"],
            "同一 session 只允许一个 scene 进行通话",
        )
        status = runtime_scene["status"]
        if status == "starting":
            # 已在启动中，复用同一次请求，避免重复拉起智能体
            return await runtime_scene["pending"]
        if status == "stopping":
            # 等停止完成后再重新启动
            await runtime_scene["pending"]
            return await start_session_scene(session, runtime_scene)
        if status == "active":
            # 已在通话中，直接返回成功
            return local_success(START_ACTION)

        session["activeSceneId"] = runtime_scene["scene"]["id"]
        runtime_scene["status"] = "starting"
        runtime_scene["pending"] = asyncio.ensure_future(
            invoke_voice_chat(
                START_ACTION, build_start_request(runtime_scene, config)
            )
        )
        try:
            response = await runtime_scene["pending"]
            if response_succeeded(response):
                runtime_scene["status"] = "active"
            else:
                # 云端返回业务错误时回滚占用，允许前端重试
                release_session_call(session, runtime_scene)
            return response
        except Exception:
            release_session_call(session, runtime_scene)
            raise
        finally:
            runtime_scene["pending"] = None

    async def stop_session_scene(
        session: Session, runtime_scene: RuntimeScene
    ) -> dict[str, Any]:
        """停止场景通话：空闲或停止中直接返回成功，启动中则等结果后再决定。"""
        status = runtime_scene["status"]
        if status == "idle":
            return local_success(STOP_ACTION)
        if status == "starting":
            try:
                await runtime_scene["pending"]
            except Exception:
                # 启动本身就失败了，没有任务需要停止
                return local_success(STOP_ACTION)
            return await stop_session_scene(session, runtime_scene)
        if status == "stopping":
            # 已有停止请求在途，等待它完成即可
            await runtime_scene["pending"]
            return local_success(STOP_ACTION)

        previous_status = status
        runtime_scene["status"] = "stopping"
        runtime_scene["pending"] = asyncio.ensure_future(
            invoke_voice_chat(STOP_ACTION, build_stop_request(runtime_scene, config))
        )
        try:
            response = await runtime_scene["pending"]
            if response_succeeded(response):
                release_session_call(session, runtime_scene)
            else:
                # 停止失败时恢复原状态，避免会话被错误释放
                runtime_scene["status"] = previous_status
            return response
        except Exception:
            runtime_scene["status"] = previous_status
            raise
        finally:
            runtime_scene["pending"] = None

    async def stop_active_agents() -> None:
        """服务关闭时清理所有活跃智能体，避免云端任务悬挂计费。"""
        active_scenes = []
        for session in sessions.values():
            for scene in session["scenes"].values():
                if scene["status"] != "idle":
                    active_scenes.append((session, scene))

        async def stop_scene(session: Session, scene: RuntimeScene) -> None:
            if scene["status"] in {"starting", "stopping"}:
                # 先等待在途请求落地，拿到确定的最终状态
                try:
                    await scene["pending"]
                except Exception:
                    pass
            if scene["status"] == "active":
                await stop_session_scene(session, scene)

        # 并发停止，单个失败不影响其它场景
        await asyncio.gather(
            *(stop_scene(session, scene) for session, scene in active_scenes),
            return_exceptions=True,
        )
        for session, scene in active_scenes:
            if scene["status"] != "idle":
                release_session_call(session, scene)

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        """启动时打印监听地址，退出时确保清理所有智能体。"""
        startup_message = getattr(application.state, "startup_message", None)
        if startup_message:
            print(startup_message)
        try:
            yield
        finally:
            await stop_active_agents()

    app = FastAPI(
        # 关闭自动文档，保持与原有服务一致的最小路由面
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    # 本地开发允许任意 Origin，生产环境需收紧
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.stop_active_agents = stop_active_agents

    @app.api_route(
        "/{path:path}",
        methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
    )
    async def dispatch(request: Request):
        """统一入口：按方法与路径前缀分发，保持原有的路由匹配规则。"""
        method = request.method
        path = request.url.path
        if method == "GET" and path == "/health":
            # 健康检查不校验凭证，也不访问云端
            return JavaScriptJSONResponse({"ok": True})

        body: Any = {}
        if method in {"POST", "PUT", "PATCH"}:
            try:
                body = await _parse_body(request)
            except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
                # 请求体格式非法时直接返回 400，与原服务的解析行为一致
                return PlainTextResponse("Bad Request", status_code=400)

        if method == "POST" and path == "/api/callback":
            auth = request.headers.get("authorization", "")
            if auth != "Bearer my-secret-token":
                return PlainTextResponse("Unauthorized", status_code=401)

            messages = body.get("messages", []) if isinstance(body, dict) else []

            async def timed_stream():
                """包一层计时：覆盖 RAG 检索 + LLM 调用 + 流式输出的全过程。"""
                start = time.monotonic()
                try:
                    async for chunk in stream_llm(messages):
                        yield chunk
                finally:
                    print(
                        f"[TOTAL] 端到端耗时={time.monotonic() - start:.2f}s "
                        f"(本地 RAG+LLM+流式输出)"
                    )

            return StreamingResponse(timed_stream(), media_type="text/event-stream")


        if method == "POST" and path.startswith("/proxy"):
            # Action 从查询串读取，重复传参视为未指定
            action_values = request.query_params.getlist("Action")
            action = action_values[0] if len(action_values) == 1 else None

            async def proxy_logic():
                """校验 Action、会话与场景后，转发启动或停止请求。"""
                assert_condition(
                    action in ALLOWED_ACTIONS,
                    "Action 仅支持 StartVoiceChat 或 StopVoiceChat",
                )
                session_id = body.get("SessionID") if isinstance(body, dict) else None
                scene_id = body.get("SceneID") if isinstance(body, dict) else None
                assert_condition(session_id, "SessionID 不能为空")
                assert_condition(scene_id, "SceneID 不能为空")
                try:
                    session = sessions.get(session_id)
                except TypeError:
                    session = None
                assert_condition(session, f"{session_id} 不存在")
                try:
                    runtime_scene = session["scenes"].get(scene_id)
                except TypeError:
                    runtime_scene = None
                assert_condition(runtime_scene, f"{scene_id} 不存在")
                if action == START_ACTION:
                    return await start_session_scene(session, runtime_scene)
                return await stop_session_scene(session, runtime_scene)

            result = await wrapper(
                "proxy", proxy_logic, contain_response_metadata=False
            )
            # proxy 直接透传 OpenAPI 的 ResponseMetadata，不再二次包装
            return JavaScriptJSONResponse(result)

        if method == "POST" and path.startswith("/getScenes"):

            def scenes_logic():
                """每次调用创建新会话，返回其中各场景及对应的 RTC 参数。"""
                session = create_session()
                return {
                    "SessionID": session["id"],
                    "scenes": [
                        {"scene": scene["scene"], "rtc": scene["rtc"]}
                        for scene in session["scenes"].values()
                    ],
                }

            result = await wrapper("getScenes", scenes_logic)
            return JavaScriptJSONResponse(result)

        return PlainTextResponse("Not Found", status_code=404)

    return app


def start_server(
    *,
    config: Config | None = None,
    scene_definitions: Mapping[str, Any] | None = None,
    invoke_voice_chat: InvokeVoiceChat | None = None,
    fetch_impl: Callable[[str, Mapping[str, Any]], Awaitable[Any]] | None = None,
    env: Mapping[str, Any] | None = None,
) -> None:
    """启动服务：读取配置后以 uvicorn 常驻运行。"""
    config = load_runtime_config(env) if config is None else config
    app = create_app(
        config=config,
        scene_definitions=scene_definitions,
        invoke_voice_chat=invoke_voice_chat,
        fetch_impl=fetch_impl,
    )
    app.state.startup_message = (
        f"AIGC Server is running at http://{config['host']}:{config['port']}"
    )
    uvicorn.Server(
        uvicorn.Config(app, host=config["host"], port=config["port"])
    ).run()


def main() -> None:
    """进程入口：先加载项目根目录的 .env.local，再启动服务。"""
    load_dotenv(ENV_PATH)
    start_server()


if __name__ == "__main__":
    main()
