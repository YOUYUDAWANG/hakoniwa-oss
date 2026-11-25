# 箱庭 · Hakoniwa

> 一个以人为中心、自托管的个人生活记录与个人智能中枢（Personal Intelligence System）。

箱庭把日常记录、日程、邮件、账单、健康、复盘、音乐、图库与 AI 助手整合到一个统一的光学空间工作台里：敏感内容默认端侧/列级加密存储，可选集成按需开启，未配置的功能清晰可见而不报错。

---

## 核心能力

- **全领域个人记录**：目标、人物往来、日常经历、健康指标、财务流水、每日定稿日页（Day Page），保留原文来源并支持检索与纠错。
- **内置助手与常驻大脑协议**：支持在设置页接入任意 OpenAI / Anthropic 兼容模型网关；同时提供常驻外部 Agent 桥接协议与 MCP 工具集（`hakoniwa_*`）。
- **多视图光学空间（`#/space`）**：当下台面（Living Desk）、全景视界（Observatory）、整页对话、日历、收件箱、复盘、画桌与自留地（零信任沙盒 `<iframe sandbox="allow-scripts">`）。
- **列级加密与通行密钥登录**：内置 WebAuthn Passkey 登录与作用域 API Key；人际、健康、日记与密钥列通过 `HAKONIWA_SEAL_KEY` 加密落盘。
- **可选集成（默认关闭，配置即开）**：
  - 日历与邮件（CalDAV / Google Calendar / Gmail / IMAP）
  - 音乐播放与同步歌词（Navidrome）
  - 放映厅（Emby）
  - 相册与网盘（Google Photos / Google Drive）
  - 机器状态与额度监控（Beszel）
  - 共享记忆（Nenrin）与思考层（Hindsight）
  - 语音转写与声纹聚类（可选依赖 `voice`）
- **实验功能 — 多机派活与自开发闭环**：支持配合第三方开源调度项目 [agent-autoloop](https://github.com/KKKKhazix/agent-autoloop)（MIT）登记执行节点并追踪任务交付；未配置时默认关闭。

---

## 五分钟快速启动（Docker Compose）

### 1. 准备配置文件

```bash
cp .env.example .env
```

生成一把 32 字节封存密钥并填入 `.env` 的 `HAKONIWA_SEAL_KEY`（**请妥善备份，丢失后已加密数据无法解密**）：

```bash
python3 -c "import os, base64; print(base64.urlsafe_b64encode(os.urandom(32)).decode())"
```

### 2. 启动 PostgreSQL 与箱庭服务

```bash
docker compose up -d --build
```

验证服务已就绪：

```bash
curl http://localhost:8890/health
```

### 3. 生成首次登录邀请码

```bash
docker compose exec hakoniwa hakoniwa invite
```

打开浏览器访问 `http://localhost:8890`（`localhost` 下 WebAuthn 通行密钥无需 HTTPS），用邀请码登记通行密钥并登录。随后在右上角 **设置 → 模型** 中填入你的 OpenAI / Anthropic 兼容接口地址和 API Key，即可开始使用。

---

## 本地开发安装（不使用 Docker）

需要 Python 3.12+、PostgreSQL 16+ 与 [uv](https://docs.astral.sh/uv/)：

```bash
uv sync --extra dev
cp .env.example .env
# 编辑 .env，填写 HAKONIWA_DATABASE_URL 和 HAKONIWA_SEAL_KEY

# 初始化数据库并启动服务
uv run hakoniwa migrate
uv run hakoniwa invite
uv run hakoniwa-server
```

如需启用本地语音声纹可选依赖：

```bash
uv sync --extra voice
```

---

## 目录结构

```text
hakoniwa/
├── hakoniwa/            # Python 后端（Starlette + asyncpg + MCP）
│   ├── brain/           # 模型网关客户端与定时调度
│   ├── migrations/      # 干净的初始数据库基线（001_initial_schema.sql）
│   └── static/          # 原生 ES Module 前端与视觉主题资源
├── frontend/            # 整页对话组件源码（React + TypeScript）
├── deploy/              # 通用 systemd 模板（hakoniwa.service.example）
├── tests/               # 单元测试与开源安全守门测试
├── Dockerfile
├── docker-compose.yml
└── .env.example
```

---

## 人格与主题定制

开源版默认内置**中性助手人格**与五套原创极简/光影壁纸（以及三套内置光学视觉卡带：晴窗琉璃、雨夜暗房、画报折页）。

- 可通过环境变量 `HAKONIWA_ASSISTANT_NAME` 与 `HAKONIWA_OWNER_NAME` 自定义助手与主人称呼。
- 支持在网页中上传或通过已配置的生图模型生成自定义空间壁纸（`/api/space/wallpaper`）。
- 若需接入自定义常驻 Agent 运行时，可对接 `/api/nijika/bridge/*` 协议与 MCP 工具端点。

---

## 已知限制（v1）

- 界面文案目前以简体中文为主，尚未提供多语言 i18n。
- 账单与部分财务统计逻辑默认以日元（JPY）为基准展示货币（支持多币种记账与汇率换算）。
- 单用户（Single-Owner）架构，不提供多租户权限隔离。
- 本项目为个人自用系统脱敏整理后的开源版本，按现状（AS-IS）提供，不承诺商业级 SLA 或全平台兼容支持。

---

## 许可证

本项目基于 [Apache License 2.0](LICENSE) 开源；内置第三方前端库的版权与许可说明见 [NOTICE](NOTICE)。
