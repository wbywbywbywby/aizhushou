# Copyright 2025 Beijing Volcano Engine Technology Co., Ltd. All Rights Reserved.
# SPDX-license-identifier: BSD-3-Clause
"""自定义大模型：火山 ASR -> 本模块 -> 百炼 -> SSE 流式回传。

把大模型相关逻辑从 app.py 中单独出来，换模型只需改本文件顶部的配置。
"""
from __future__ import annotations

import json
import os
import re
import time
import uuid
from typing import Any

import httpx

# ===== 换模型只改这三行 =====
URL = "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"
MODEL = "qwen-flash"
API_KEY_ENV = "MY_LLM_KEY"


# ===== 过滤 Markdown：避免 TTS 逐字念出符号，按流式逐块清洗 =====
_MD_LINK = re.compile(r"\[([^\]\n]+)\]\([^)\n]*\)")   # [文字](链接) -> 文字
_MD_LINE = re.compile(r"^[ \t]{0,3}(?:#{1,6}|>|[-*+]|\d+\.)[ \t]+", re.M)  # 行首标题/引用/列表
_HAS_CONTENT = re.compile(r"[\u4e00-\u9fffA-Za-z0-9]")  # 是否含中文/字母/数字


def _strip_markdown(text: str) -> str:
    """去掉常见 Markdown 标记，避免 TTS 把符号念出来（流式逐块处理）。"""
    if not text:
        return ""
    text = _MD_LINK.sub(r"\1", text)                  # 链接只留文字
    text = _MD_LINE.sub("", text)                     # 行首标记
    text = text.replace("**", "").replace("__", "").replace("`", "").replace("~~", "")
    text = re.sub(r"[ \t]*\n{2,}[ \t]*", "\n", text)  # 连续空行压成单个换行
    if not _HAS_CONTENT.search(text):                 # 纯符号块直接丢弃
        return ""
    return text


async def stream_llm(messages: list[dict[str, Any]]):
    """把对话历史发给大模型，按火山要求的 SSE 格式逐块吐出。"""
    api_key = os.getenv(API_KEY_ENV, "")
    resp_id = "resp-" + str(uuid.uuid4())

    if not api_key:
        yield "data: [DONE]\n\n"
        return

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": MODEL,
        "messages": messages,
        "stream": True,
        "stream_options": {"include_usage": True},   # 让百炼返回 token 用量
        "temperature": 0.1,
        "max_tokens": 1024,
    }

    start = time.monotonic()        # 开始计时
    first_token_at = None           # 首字时间
    usage = None                    # token 用量

    async with httpx.AsyncClient(timeout=30) as client:
        async with client.stream("POST", URL, headers=headers, json=payload) as resp:
            async for line in resp.aiter_lines():
                if not line.startswith("data: "):
                    continue
                data = line[6:].strip()
                if data == "[DONE]":
                    break
                obj = json.loads(data)

                # 百炼在最后一个 chunk 里给 usage，此时 choices 为空
                if obj.get("usage"):
                    usage = obj["usage"]
                    continue

                try:
                    delta = obj["choices"][0]["delta"].get("content", "")
                except (KeyError, IndexError, TypeError):
                    continue
                if not delta:
                    continue
                if first_token_at is None:            # 记录首字延迟
                    first_token_at = time.monotonic()
                delta = _strip_markdown(delta)   # 过滤 Markdown，避免 TTS 念符号
                if not delta:
                    continue
                chunk = {
                    "id": resp_id,
                    "object": "chat.completion.chunk",
                    "choices": [{
                        "index": 0,
                        "delta": {"content": delta},
                        "finish_reason": None,
                    }],
                }
                yield "data: " + json.dumps(chunk, ensure_ascii=False) + "\n\n"

    # 流结束后打印统计
    elapsed = time.monotonic() - start
    ttft = (first_token_at - start) if first_token_at else 0
    if usage:
        print(
            f"[LLM] 总耗时={elapsed:.2f}s 首字={ttft:.2f}s "
            f"prompt={usage.get('prompt_tokens', 0)} "
            f"completion={usage.get('completion_tokens', 0)} "
            f"total={usage.get('total_tokens', 0)} tokens"
        )
    else:
        print(f"[LLM] 总耗时={elapsed:.2f}s 首字={ttft:.2f}s (未拿到 usage)")

    end_chunk = {
        "id": resp_id,
        "object": "chat.completion.chunk",
        "choices": [{
            "index": 0,
            "delta": {},
            "finish_reason": "stop",
        }],
    }
    yield "data: " + json.dumps(end_chunk, ensure_ascii=False) + "\n\n"
    yield "data: [DONE]\n\n"
