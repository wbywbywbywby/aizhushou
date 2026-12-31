# AI 语音助手 · 智能家电客服

**在浏览器里打电话，让 AI 查阅产品资料，用语音回答问题。**

[快速开始](#快速开始) · [对话流程](#对话流程) · [自定义场景](#自定义场景) · [项目结构](#项目结构) · [更新日志](#更新日志)

`React 18` · `TypeScript` · `FastAPI` · `火山引擎 RTC` · `RAG` · `Qwen Flash`

默认场景是「小宁智能家电」语音客服。点击 **通话**，允许浏览器使用麦克风，就可以直接提问。打开 **字幕**，还能边听边看对话内容。

> **试着问** “我家空调显示 E1，这是什么意思？应该怎么处理？”

助手会用这句话检索知识库。默认场景要求它先解释故障码，再给出处理步骤。你可以把产品说明书、保修政策和常见问题放进知识库，换成自己的客服场景。

## 对话流程

```mermaid
flowchart LR
    A["浏览器麦克风"] --> B["火山引擎语音识别"]
    B --> C["FastAPI 回调"]
    C --> D["知识库检索"]
    D --> E["Qwen Flash 生成回答"]
    E -->|"SSE 流式返回"| F["火山引擎语音合成"]
    F --> G["浏览器播放"]
```

- **查资料**　后端用最近一条用户消息检索火山引擎知识库，最多取 3 个片段，将约 1,500 个字符的参考资料加入对话上下文。
- **边生成边播报**　后端调用阿里云百炼的 `qwen-flash`，清理常见 Markdown 标记，再通过 SSE 分段返回文本，供语音合成使用。
- **检索失败时继续对话**　知识库未启用、没有命中或请求失败时，后端直接把原始对话发给模型。
- **独立通话**　每个页面会话独立管理 RTC 房间和通话状态，同一会话一次只能开启一个场景。

## 快速开始

准备 **Node.js 22**、**Yarn 1.22.22**、**uv** 和 **Python 3.14 或更高版本**。使用默认场景还需要火山引擎 RTC 应用、VoiceChat 调用权限和阿里云百炼 API Key。

### 1. 安装依赖

```bash
git clone https://github.com/wbywbywbywby/aizhushou.git
cd aizhushou
yarn install --frozen-lockfile
yarn --cwd web install --frozen-lockfile
uv --directory server sync --locked
```

### 2. 配置凭证

在**项目根目录**创建 `.env.local`，填入自己的凭证。已有文件时补齐缺少的字段即可。进程环境变量优先于文件配置。

```dotenv
# 启动后端必填
RTC_APP_ID=
RTC_APP_KEY=
VOLCENGINE_ACCESS_KEY_ID=
VOLCENGINE_SECRET_ACCESS_KEY=

# 默认场景生成回答所需的百炼 API Key
MY_LLM_KEY=

# 可选，启用知识库时填入自己的 API Key 和资源 ID
KNOWLEDGE_BASE_API_KEY=
KNOWLEDGE_BASE_RESOURCE_ID=

# 可选，RTC 业务标识
RTC_BUSINESS_ID=
```

启用知识库时请同时填写资源 ID，否则后端会使用代码中的默认值。需要指定知识库服务地址时，设置 `KNOWLEDGE_BASE_BASE_URL`。

### 3. 接通模型回调

火山引擎 VoiceChat 需要从公网访问你的后端。部署后端或将本地的 `127.0.0.1:3001` 通过 HTTPS 隧道转发到公网，再修改 [默认场景](server/scenes/default.json) 中的 `VoiceChat.Config.LLMConfig`。

- `Url` 填入自己的公网回调地址，例如 `https://example.com/api/callback`。
- `APIKey` 与 [后端回调](server/src/rag_aigc_demo/app.py) 校验的 Bearer 令牌保持一致。当前示例使用固定令牌，公开部署前请替换为自己的令牌。场景中可用 `${ENV_NAME}` 引用环境变量。

> 请把真实密钥保存在根目录的 `.env.local` 中，避免提交到 GitHub。前端的 `web/.env.local` 用于配置浏览器访问的后端地址。

### 4. 启动并验证

在项目根目录运行 `yarn dev`，同时启动前端和后端。Windows 用户也可以双击 `yarn dev.bat`。

1. 打开 [后端健康检查](http://127.0.0.1:3001/health)，看到 `{"ok":true}` 表示服务已启动。
2. 打开 [前端页面](http://localhost:3000)，选择「默认智能体」，点击 **通话** 并允许麦克风访问。
3. 问一个知识库里有答案的问题。后端日志中的 `[RAG] 命中` 会显示检索到的片段数。听到回答后，打开字幕核对内容。

如果能打开页面却听不到回答，先检查公网回调地址、令牌和 `MY_LLM_KEY`。如果后端改了地址或端口，同步修改 `web/.env.local` 中的 `REACT_APP_AIGC_PROXY_HOST`，然后重启前端。

## 自定义场景

复制 [默认场景](server/scenes/default.json) 到同一目录，例如 `server/scenes/support.json`。文件名决定场景 ID，重启后端并刷新页面即可看到新场景。

| 想改什么 | 配置字段 |
| --- | --- |
| 场景名称和头像 | `SceneConfig.name`、`SceneConfig.icon` |
| 助手开场白 | `VoiceChat.AgentConfig.WelcomeMessage` |
| 助手身份和回答规则 | `VoiceChat.Config.LLMConfig.SystemMessages` |
| 音色和语速 | `VoiceChat.Config.TTSConfig.ProviderParams.audio` |

保留 `VoiceChat.AgentConfig.UserId`。如果要更换模型，修改 [llm.py](server/src/rag_aigc_demo/llm.py) 顶部的 `URL`、`MODEL` 和 `API_KEY_ENV`。

## 项目结构

| 入口 | 职责 |
| --- | --- |
| [web/src](web/src/) | React 页面、设备控制、字幕和通话状态 |
| [web/src/lib](web/src/lib/) | RTC SDK、设备权限、事件监听和进退房 |
| [app.py](server/src/rag_aigc_demo/app.py) | FastAPI 路由、会话管理、VoiceChat 代理和模型回调 |
| [token.py](server/src/rag_aigc_demo/token.py) | 生成 RTC Token |
| [rag.py](server/src/rag_aigc_demo/rag.py) | 检索知识库，把参考资料加入对话 |
| [llm.py](server/src/rag_aigc_demo/llm.py) | 调用模型并通过 SSE 返回回答 |
| [server/scenes](server/scenes/) | 语音助手场景配置 |

<details>
<summary>常用开发命令</summary>

```bash
# 单独启动后端或前端
uv --directory server run rag-aigc-demo
yarn --cwd web start

# 运行前端测试和生产构建
yarn --cwd web test --runInBand
yarn --cwd web build
```

</details>

## 更新日志

### 1.6.0

- **2026-10-14**　RTC Web SDK 升级至 `4.69.3`。
- **2026-09-11**　VoiceChat OpenAPI 升级至 `2025-06-01`，RTC Web SDK 升级至 `4.68.1`。拆分前后端，支持根目录 `yarn dev` 一键启动、环境变量配置凭证、按页面会话隔离通话和可选的 BusinessId。

## 许可证

[BSD 3-Clause](LICENSE)
