# 交互式 AIGC 场景 Demo

[项目架构](#项目架构) · [简介](#简介) · [填写凭证和场景](#填写凭证和场景) · [更新日志](#更新日志)

## 项目架构

| 位置 | 技术与职责 |
| --- | --- |
| `web/` | React 18 + TypeScript，使用 CRA / CRACO 构建。 |
| `web/src/lib/` | 管理 RTC SDK、设备权限、事件监听和进退房。 |
| `server/src/rag_aigc_demo/` | FastAPI 后端，由 Uvicorn 运行。 |
| `server/src/rag_aigc_demo/llm.py` | 调用大模型，结合对话上下文生成回答，并通过 SSE 流式返回。 |
| `server/src/rag_aigc_demo/rag.py` | 检索知识库，将相关知识片段注入模型上下文，增强回答的业务针对性。 |
| `server/scenes/` | 场景 JSON，以 `default.json` 为模板。 |

后端的 `app.py` 负责会话、路由和 VoiceChat 代理，`token.py` 负责生成 RTC Token。

前端依赖由 Yarn 管理，后端依赖由 uv 管理。根目录 `yarn dev` 同时启动两个服务，Windows 可双击 `yarn dev.bat`。

## 简介

本项目通过火山引擎 RTC、语音识别（ASR）、大模型（LLM）和语音合成（TTS），实现浏览器中的实时语音对话。Python 后端提供知识库检索与流式模型回调，前端负责音视频交互和字幕展示。

项目重点在于 **RAG 知识库检索与 LLM 流式生成的结合**。用户的问题经语音识别转为文本后，后端先检索知识库，将相关内容作为上下文补充到对话中，再交给大模型生成回答，让回复能够参考业务知识和已有资料。

| 核心能力 | 实现方式 |
| --- | --- |
| **RAG 检索增强** | 根据用户问题检索相关知识片段，并将检索结果注入模型上下文，为回答提供参考依据。 |
| **LLM 流式回答** | 结合对话历史与检索内容生成回复，通过 SSE 逐块返回文本，供后续语音合成和字幕展示使用。 |

对话链路为 **语音输入 → ASR 识别 → RAG 检索 → LLM 流式生成 → TTS 合成 → 语音播放**。

## 填写凭证和场景

### 凭证配置

在项目根目录的 `.env.local` 中填写以下凭证。已有文件时保留原值，补充缺少的字段。

| 环境变量 | 用途 |
| --- | --- |
| `RTC_APP_ID` | RTC 应用 ID。 |
| `RTC_APP_KEY` | 对应应用的 App Key，用于服务端生成 RTC Token。 |
| `VOLCENGINE_ACCESS_KEY_ID` | 调用 VoiceChat OpenAPI 的 Access Key。 |
| `VOLCENGINE_SECRET_ACCESS_KEY` | 配套的 Secret Key。 |
| `RTC_BUSINESS_ID` | 可选业务标识，同时传给 RTC SDK 和 VoiceChat。 |

以上前四项为服务端启动必填项。服务端读取根目录 `.env.local`，进程环境变量优先。

第三方模型和知识库使用的密钥也保存在根目录 `.env.local`。当前本地模型调用使用 `MY_LLM_KEY`，知识库检索使用 `KNOWLEDGE_BASE_API_KEY`。场景 JSON 中的密钥和 Token 使用 `${ENV_NAME}` 引用。


## 更新日志


### Demo 更新

#### [1.6.0]

- 2026-10-14
  - 更新 RTC Web SDK 至 `4.69.3`。

- 2026-09-11
  - 更新 VoiceChat OpenAPI 至 `2025-06-01`，RTC Web SDK 至 `4.68.1`。
  - 拆分 `web/` 与 `server/`，支持根目录 `yarn dev` 同时启动。
  - 凭证改为环境变量配置，按页面 session 隔离通话，支持可选 BusinessId。

