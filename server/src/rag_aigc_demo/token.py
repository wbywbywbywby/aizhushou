# Copyright 2025 Beijing Volcano Engine Technology Co., Ltd. All Rights Reserved.
# SPDX-license-identifier: BSD-3-Clause

from __future__ import annotations

import base64
import hashlib
import hmac
import random
import struct
import time
from collections.abc import Mapping

# 每次进程启动生成一次随机数，作为同批 Token 的 nonce 基数
random_int = random.randrange(0xFFFFFFFF)

# Token 明文格式：3 位版本号 + 24 位 AppId + Base64(消息体 + 签名)
VERSION = "001"
VERSION_LENGTH = 3
APP_ID_LENGTH = 24

# 权限位：0 为发布流，4 为订阅流；1~3 是发布权限拆分出的音视频与数据流
privileges = {
    "PrivPublishStream": 0,
    "privPublishAudioStream": 1,
    "privPublishVideoStream": 2,
    "privPublishDataStream": 3,
    "PrivSubscribeStream": 4,
}


def _encode_hmac(key: str, message: bytes) -> bytes:
    """用 AppKey 对消息体做 HMAC-SHA256，得到 Token 签名。"""
    return hmac.new(key.encode(), message, hashlib.sha256).digest()


class ByteBuf:
    """按小端序逐字段写入二进制，与 RTC Token 的编码约定保持一致。"""

    def __init__(self) -> None:
        self._buffer = bytearray()

    def pack(self) -> bytes:
        return bytes(self._buffer)

    def put_uint16(self, value: int) -> ByteBuf:
        self._buffer.extend(struct.pack("<H", value))
        return self

    def put_uint32(self, value: int) -> ByteBuf:
        self._buffer.extend(struct.pack("<I", value))
        return self

    def put_bytes(self, value: bytes) -> ByteBuf:
        # 长度前缀 + 内容
        self.put_uint16(len(value))
        self._buffer.extend(value)
        return self

    def put_string(self, value: str) -> ByteBuf:
        return self.put_bytes(value.encode())

    def put_tree_map(self, values: Mapping[int, str] | None) -> ByteBuf:
        if values is None:
            return self.put_uint16(0)
        self.put_uint16(len(values))
        for key in sorted(values):
            self.put_uint16(key)
            self.put_string(values[key])
        return self

    def put_tree_map_uint32(self, values: Mapping[int, int] | None) -> ByteBuf:
        if values is None:
            return self.put_uint16(0)
        self.put_uint16(len(values))
        # JavaScript enumerates integer-like object keys in ascending order.
        for key in sorted(values):
            self.put_uint16(key)
            self.put_uint32(values[key])
        return self


class ReadByteBuf:
    """ByteBuf 的反向操作，用于解析已有 Token。"""

    def __init__(self, value: bytes) -> None:
        self._buffer = value
        self._position = 0

    def get_uint16(self) -> int:
        value = struct.unpack_from("<H", self._buffer, self._position)[0]
        self._position += 2
        return value

    def get_uint32(self) -> int:
        value = struct.unpack_from("<I", self._buffer, self._position)[0]
        self._position += 4
        return value

    def get_bytes(self) -> bytes:
        length = self.get_uint16()
        end = self._position + length
        if end > len(self._buffer):
            # 数据被截断时明确报错，由 parse 统一兜底
            raise ValueError("buffer position out of range")
        value = self._buffer[self._position:end]
        self._position = end
        return value

    def get_tree_map_uint32(self) -> dict[int, int]:
        values = {}
        for _ in range(self.get_uint16()):
            key = self.get_uint16()
            values[key] = self.get_uint32()
        return values


class AccessToken:
    """RTC 进房 Token：记录房间、用户、有效期与权限位，并可序列化为字符串。"""

    def __init__(self, app_id: str, app_key: str, room_id: str, user_id: str) -> None:
        self.app_id = app_id
        self.app_key = app_key
        self.room_id = room_id
        self.user_id = user_id
        self.issued_at = int(time.time())
        self.nonce = random_int
        self.expire_at = 0
        self.privileges: dict[int, int] = {}
        self.signature: str | None = None

    def add_privilege(self, privilege: int, expire_timestamp: int) -> None:
        """添加权限；发布流权限会自动展开为音视频与数据流三条子权限。"""
        self.privileges[privilege] = expire_timestamp
        if privilege == privileges["PrivPublishStream"]:
            self.privileges[privileges["privPublishVideoStream"]] = expire_timestamp
            self.privileges[privileges["privPublishAudioStream"]] = expire_timestamp
            self.privileges[privileges["privPublishDataStream"]] = expire_timestamp

    def expire_time(self, expire_timestamp: int) -> None:
        """设置整体过期时间，优先级高于各权限自身的过期时间。"""
        self.expire_at = expire_timestamp

    def pack_msg(self) -> bytes:
        """按固定字段顺序打包消息体：nonce、签发时间、过期时间、房间、用户、权限表。"""
        buffer = ByteBuf()
        buffer.put_uint32(self.nonce)
        buffer.put_uint32(self.issued_at)
        buffer.put_uint32(self.expire_at)
        buffer.put_string(self.room_id)
        buffer.put_string(self.user_id)
        buffer.put_tree_map_uint32(self.privileges)
        return buffer.pack()

    def serialize(self) -> str:
        """输出 Token 字符串：版本号 + AppId + Base64(消息体 + 签名)。"""
        message = self.pack_msg()
        signature = _encode_hmac(self.app_key, message)
        content = ByteBuf().put_bytes(message).put_bytes(signature).pack()
        encoded = base64.b64encode(content).decode()
        return VERSION + self.app_id + encoded

    def verify(self, key: str) -> bool:
        """校验 Token：先看是否过期，再用传入的 AppKey 重算签名比对。"""
        if self.expire_at > 0 and int(time.time()) > self.expire_at:
            return False
        self.app_key = key
        signature = _encode_hmac(self.app_key, self.pack_msg()).decode(
            errors="replace"
        )
        return signature == self.signature


def parse(raw: str) -> AccessToken | None:
    """从 Token 字符串还原各字段；格式非法时返回 None 而不是抛错。"""
    try:
        if len(raw) <= VERSION_LENGTH + APP_ID_LENGTH:
            return None
        if raw[:VERSION_LENGTH] != VERSION:
            return None
        token = AccessToken("", "", "", "")
        token.app_id = raw[VERSION_LENGTH : VERSION_LENGTH + APP_ID_LENGTH]

        content = base64.b64decode(raw[VERSION_LENGTH + APP_ID_LENGTH :])
        read_buffer = ReadByteBuf(content)
        message = read_buffer.get_bytes()
        token.signature = read_buffer.get_bytes().decode(errors="replace")

        message_buffer = ReadByteBuf(message)
        token.nonce = message_buffer.get_uint32()
        token.issued_at = message_buffer.get_uint32()
        token.expire_at = message_buffer.get_uint32()
        token.room_id = message_buffer.get_bytes().decode()
        token.user_id = message_buffer.get_bytes().decode()
        token.privileges = message_buffer.get_tree_map_uint32()
        return token
    except Exception as error:
        print(error)
        return None
