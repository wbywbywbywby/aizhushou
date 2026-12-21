# Copyright 2025 Beijing Volcano Engine Technology Co., Ltd. All Rights Reserved.
# SPDX-license-identifier: BSD-3-Clause

from __future__ import annotations

import inspect
import json
import math
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any


def js_truthy(value: Any) -> bool:
    """模拟 JS 的真值判断，保证与迁移前的条件分支结果一致。"""
    if value is None or value is False:
        return False
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value != 0 and not (isinstance(value, float) and math.isnan(value))
    if isinstance(value, str):
        return bool(value)
    return True


def assert_condition(expression: Any, message: str) -> None:
    """参数校验：为空或字符串包含空格都视为非法，并打印红色失败原因。"""
    contains_space = isinstance(expression, str) and " " in expression
    contains_space = contains_space or (
        isinstance(expression, list) and " " in expression
    )
    if not js_truthy(expression) or contains_space:
        print(f"\x1b[31m校验失败: {message}\x1b[0m")
        raise Exception(message)


def read_files(directory: str | Path, suffix: str) -> dict[str, Any]:
    """读取目录下指定后缀的场景文件，文件名（去掉后缀）作为场景 ID。"""
    scenes = {}
    for path in Path(directory).iterdir():
        if path.name.endswith(suffix):
            scenes[path.name.replace(suffix, "", 1)] = json.loads(
                path.read_text(encoding="utf-8")
            )
    return scenes


async def wrapper(
    api_name: str,
    logic: Callable[[], Any | Awaitable[Any]],
    contain_response_metadata: bool = True,
) -> Any:
    """统一响应包装：成功时附加 ResponseMetadata，异常时转为错误结构而不外抛。"""
    response_metadata: dict[str, Any] = {"Action": api_name}
    try:
        result = logic()
        if inspect.isawaitable(result):
            result = await result
        if contain_response_metadata:
            return {"ResponseMetadata": response_metadata, "Result": result}
        return result
    except Exception as error:
        response_metadata["Error"] = {
            "Code": -1,
            "Message": f"Error: {error}",
        }
        return {"ResponseMetadata": response_metadata}
