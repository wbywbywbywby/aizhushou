# Copyright 2025 Beijing Volcano Engine Technology Co., Ltd. All Rights Reserved.
# SPDX-license-identifier: BSD-3-Clause
"""知识库（RAG）：在调用大模型之前先检索火山引擎知识库，把召回切片注入对话历史。

对外暴露与 ``llm.stream_llm`` 完全同签名的 ``stream_llm``，因此 app.py 只需把
import 指向本模块即可，原有的路由分发逻辑与 llm.py 的实现都不需要改动。
本模块任何异常都会降级为「不注入上下文」，保证原有 LLM 链路照常工作。
"""
from __future__ import annotations

import copy
import json
import os
import time
from typing import Any

import httpx

from .llm import stream_llm as _stream_llm

# ===== 知识库配置：均可通过根目录 .env.local 覆盖 =====
RESOURCE_ID = "kb-ad68fe718d9893ea"          # 知识库 resource_id
DOMAIN = "api-knowledgebase.mlp.cn-beijing.volces.com"
PATH = "/api/knowledge/collection/search_knowledge"
API_KEY_ENV = "KNOWLEDGE_BASE_API_KEY"       # 知识库 apikey（Bearer Token）
RESOURCE_ID_ENV = "KNOWLEDGE_BASE_RESOURCE_ID"
BASE_URL_ENV = "KNOWLEDGE_BASE_BASE_URL"     # 便于本地/代理调试，默认 http:// + DOMAIN

LIMIT = 3                                   # 召回切片数量
DENSE_WEIGHT = 0.5                           # 稠密/稀疏检索权重
TIMEOUT = 10                                 # 对应案例的 connection/socket timeout
MAX_CONTEXT_CHARS = 1500                     # 注入上下文的最大长度，避免 prompt 过长

CONTEXT_TEMPLATE = (
    "以下是从知识库检索到的参考资料，请优先依据这些资料回答用户当前的问题；"
    "若资料与问题无关，直接回复转人工。\n\n{context}"
)


def _config() -> tuple[str, str, str, str]:
    """读取运行期配置：apikey 为空表示未启用知识库，直接跳过检索。"""
    api_key = os.getenv(API_KEY_ENV, "").strip()
    resource_id = os.getenv(RESOURCE_ID_ENV, "").strip() or RESOURCE_ID
    domain = os.getenv(BASE_URL_ENV, "").strip()
    base_url = domain if domain.startswith("http") else "http://" + DOMAIN
    return api_key, resource_id, base_url, DOMAIN


def _last_user_query(messages: Any) -> str:
    """取最后一条 user 消息的文本作为检索 query，兼容 content 为字符串或多模态数组。"""
    if not isinstance(messages, list):
        return ""
    for message in reversed(messages):
        if not isinstance(message, dict) or message.get("role") != "user":
            continue
        content = message.get("content")
        if isinstance(content, str):
            return content.strip()
        if isinstance(content, list):
            parts = [
                item.get("text", "")
                for item in content
                if isinstance(item, dict) and isinstance(item.get("text"), str)
            ]
            return " ".join(part.strip() for part in parts if part.strip())
    return ""


def _build_request_params(query: str, resource_id: str) -> dict[str, Any]:
    """构造请求体，字段与官方 search_knowledge 调用案例保持一致。"""
    return {
        "query": query,
        "limit": LIMIT,
        "pre_processing": {
            "need_instruction": True,
            "return_token_usage": True,
            "messages": [
                {"role": "system", "content": ""},
                # 官方要求 messages 最后一个元素的 content 与 query 保持一致
                {"role": "user", "content": query},
            ],
            "rewrite": False,
        },
        "dense_weight": DENSE_WEIGHT,
        "post_processing": {
            "get_attachment_link": True,
            "rerank_only_chunk": False,
            "rerank_switch": True,
        },
        "resource_id": resource_id,
        "image_query": "",
    }


def _build_headers(api_key: str, host: str) -> dict[str, str]:
    """构造请求头，与案例 prepare_request 中的 mheaders 一致。"""
    return {
        "Accept": "application/json",
        "Content-Type": "application/json; charset=utf-8",
        "Host": host,
        "Authorization": f"Bearer {api_key}",
    }


def _extract_chunks(payload: Any) -> list[tuple[str, str]]:
    """从响应中容错提取 (标题, 切片内容)，兼容 data.result_list / 顶层 result_list。"""
    if not isinstance(payload, dict):
        return []
    data = payload.get("data")
    container = data if isinstance(data, dict) else payload
    result_list = container.get("result_list")
    if not isinstance(result_list, list):
        return []
    chunks: list[tuple[str, str]] = []
    for item in result_list:
        if not isinstance(item, dict):
            continue
        content = item.get("content")
        if not isinstance(content, str) or not content.strip():
            continue
        title = item.get("chunk_title")
        if not isinstance(title, str) or not title.strip():
            doc_info = item.get("doc_info")
            title = doc_info.get("title") if isinstance(doc_info, dict) else None
            if not isinstance(title, str) or not title.strip():
                title = doc_info.get("doc_name") if isinstance(doc_info, dict) else None
        chunks.append((title.strip() if isinstance(title, str) else "", content.strip()))
    return chunks


def _build_context(chunks: list[tuple[str, str]]) -> str:
    """把切片编号拼成上下文，超长时截断。"""
    if not chunks:
        return ""
    parts = []
    for index, (title, content) in enumerate(chunks, 1):
        head = f"[{index}] {title}" if title else f"[{index}]"
        parts.append(f"{head}\n{content}")
    context = "\n\n".join(parts)
    if len(context) > MAX_CONTEXT_CHARS:
        context = context[:MAX_CONTEXT_CHARS] + " ...(已截断)"
    return context


def build_messages(messages: Any, context: str) -> list[dict[str, Any]]:
    """深拷贝对话历史后注入上下文，不改动调用方传入的 messages。"""
    result = copy.deepcopy(messages) if isinstance(messages, list) else []
    if not context:
        return result
    block = CONTEXT_TEMPLATE.format(context=context)
    for message in result:
        if isinstance(message, dict) and message.get("role") == "system":
            content = message.get("content")
            if isinstance(content, str):
                message["content"] = f"{content}\n\n{block}"
            elif isinstance(content, list):
                message["content"] = [*content, {"type": "text", "text": block}]
            else:
                message["content"] = block
            return result
    result.insert(0, {"role": "system", "content": block})
    return result


async def search_knowledge(
    query: str, *, client: httpx.AsyncClient | None = None
) -> list[tuple[str, str]]:
    """调用知识库检索接口，返回 (标题, 切片内容) 列表；任何失败都返回空列表。"""
    api_key, resource_id, base_url, host = _config()
    if not api_key:
        print(f"[RAG] 未配置 {API_KEY_ENV}，跳过知识库检索")
        return []
    if not query:
        return []

    params = _build_request_params(query, resource_id)
    headers = _build_headers(api_key, host)
    url = base_url.rstrip("/") + PATH
    body = json.dumps(params)
    start = time.monotonic()
    try:
        if client is None:
            async with httpx.AsyncClient(timeout=TIMEOUT) as owned_client:
                response = await owned_client.post(url, headers=headers, content=body)
        else:
            response = await client.post(url, headers=headers, content=body)
        payload = response.json()
        if isinstance(payload, dict):
            code = payload.get("code")
            if code not in (None, 0, "0", "success", "Success"):
                print(f"[RAG] 知识库返回错误 code={code} message={payload.get('message')}")
                return []
        chunks = _extract_chunks(payload)
        print(
            f"[RAG] 命中 {len(chunks)} 个切片 耗时={time.monotonic() - start:.2f}s "
            f"query={query[:60]}"
        )
        return chunks
    except Exception as error:  # noqa: BLE001 - 知识库故障不能影响原有 LLM 链路
        print(f"[RAG] 检索失败，降级为原始对话: {error}")
        return []


async def enrich_messages(messages: Any) -> list[dict[str, Any]]:
    """LLM 查询之前的一步：检索知识库并把上下文注入对话历史。"""
    query = _last_user_query(messages)
    chunks = await search_knowledge(query)
    return build_messages(messages, _build_context(chunks))


async def stream_llm(messages: list[dict[str, Any]]):
    """与 llm.stream_llm 同签名：先查知识库，再原样调用原有流式大模型。"""
    enriched = await enrich_messages(messages)
    async for chunk in _stream_llm(enriched):
        yield chunk
