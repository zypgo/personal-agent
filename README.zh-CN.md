<p align="center">
  <img src="src/personal_agent/channels/web/static/icon.svg" alt="栖序标志" width="96" height="96">
</p>

<h1 align="center">栖序 · Qixu</h1>

<p align="center">
  <strong>自己部署的个人 AI 助理。</strong><br>
  它记得你交代过的事，能查资料、设提醒、跑任务。<br>
  遇到该你拿主意的事，会先问你。
</p>

<p align="center">
  <a href="README.md">English</a> ·
  <b>简体中文</b> ·
  <a href="README.zh-TW.md">繁體中文</a> ·
  <a href="README.ja.md">日本語</a>
</p>

<p align="center">
  <img alt="版本 0.20.0" src="https://img.shields.io/badge/version-0.20.0-4549da">
  <img alt="Python 3.11 及以上" src="https://img.shields.io/badge/python-3.11%2B-4549da">
  <img alt="MIT 许可" src="https://img.shields.io/badge/license-MIT-4549da">
  <img alt="自己部署" src="https://img.shields.io/badge/self--hosted-yes-4549da">
</p>

<p align="center">
  <a href="https://github.com/zypgo/personal-agent/releases/download/product-film-v2/Qixu_Product_Film_1080p.mp4">
    <img src="docs/assets/qixu-product-film.png" alt="观看栖序产品宣传片：手机派活、AI 接力、持续跟进" width="860">
  </a>
</p>

<p align="center">
  <a href="https://github.com/zypgo/personal-agent/releases/download/product-film-v2/Qixu_Product_Film_1080p.mp4"><strong>▶ 80 秒，认识栖序 · 观看 / 下载</strong></a><br>
  1:20 · 1080p · 中文旁白与字幕
</p>

<p align="center">
  <img src="docs/assets/qixu-desktop.png" alt="电脑浏览器里的栖序：对话在中间，任务面板停靠在右边" width="860">
</p>

<p align="center">
  <img src="docs/assets/qixu-phone-chat.png" alt="手机上的栖序：对话，和一张等你决定的卡片" width="250">
  &nbsp;&nbsp;&nbsp;
  <img src="docs/assets/qixu-phone-tasks.png" alt="手机上的栖序，深色外观：任务标签" width="250">
</p>

## 它是什么

栖序是一个自己部署的个人 AI 助理，命令行叫 `pa`。你跟它说想做成什么，它会选合适的工具去办，也能查阅你授权的资料，还可以叫你接入的其他 AI（Grok、Muse、Codex、Cursor，或者你自己的）一起干活，再把结果带回同一个对话里。

需要你决定的事，会在对话里变成一张卡片，等你点头。事情做到哪了、卡在哪、结果是什么，都回到同一个对话里。

主要给一个人用，也可以和几个信得过的人一起做项目。打开就是聊天，菜单里有任务、知识库、助手、项目、设备几个页面，用的是同一份数据。

项目名、`personal_agent` 包、`~/.personal-agent` 数据目录和 `PA_*` 环境变量沿用原来的名字，旧的部署不用改。

## 试试这样说

| 你说 | 它会怎么做 |
| --- | --- |
| “今天有什么要我确认的？” | 查看当前空间里的任务和待办，列出要你确认的计划、要你回答的问题和等你验收的成果。 |
| “每个工作日早上八点，整理一份我关注的行业简报。” | 建一个定时任务，到点自动执行，并按你设好的方式通知你。它会参考记住的你的偏好。 |
| “把这段资料整理进旅行计划。” | 先找到知识库里已有的笔记，准备好修改内容，再存进去。每一笔都有历史，随时能撤销。 |
| “记一下：预算每月五号提交。”“上次预算那件事是怎么定的？” | 值得留的，写成一两句，加进知识库里已有的笔记；你问起来，它先翻知识库再答，不凭印象。 |
| “那个调研做得怎么样了？” | 它知道交给各个助手的每个任务做到哪了、哪些在等你，直接告诉你。只在要你拿主意、结果交回来、没做成的时候主动说，等你的事最多提醒两次。 |
| “让 Grok 先调研，再让 Muse 整理成报告。” | 看有哪些 Agent 能用，拟好每一步的目标、材料和验收标准。你确认计划后，按先后顺序分头去做。 |
| “用 Swarm，让「资料核对」查出处，「独立复核」找反例，我来汇总。” | 在输入框旁选「指定助手」或 [Swarm](docs/CLOUD_AGENTS.md#swarm)。你批准计划后，两名助手可以并行工作，结果分别交给你验收。 |
| “帮我接入另一台电脑。” | 给你一张接入卡片，在里面选是哪台电脑。 |
| “停掉这个任务，告诉我停下来没有。” | 先发出停止请求，再确认对方真的停了。“已请求停止”和“确实停了”分开显示。 |

## 打开就是聊天

| 页面 | 用来做什么 |
| --- | --- |
| **对话** | 打开就能提问、指定助手或编排 Swarm。需要你决定的事会显示在对话中。 |
| **任务** | 按任务或助手查找，跟进进度，查看文件和成果。助手任务结束后默认 24 小时自动收起。 |
| **知识库** | 在[当前空间的知识库](docs/KNOWLEDGE_BASE.md)查找、编辑笔记，查看历史版本。实例主人还可在个人空间选择 Obsidian 来源。 |
| **助手与连接** | 按名称或连接编号查找，点「交办」打开草稿。可以管理 Grok、Muse、Codex、Cursor 和自建助手的接单方式。 |
| **项目与成员** | 建项目、邀请成员、设置权限。 |
| **设备与账号** | 管理执行任务的电脑、已登录的设备、聊天账号和恢复方式。 |

按 **⌘K** 或 **Ctrl+K** 打开「搜索命令」，在手机上也能从菜单打开。这里只列出当前页面可用的操作。换页后仍在原空间，旧的 `/workspace` 地址继续可用。

**跟进任务。** 在对话右侧打开任务面板，窄屏点「任务」标签。等你处理的事排在前面。点开一项就能核对计划、回答问题或验收成果。Swarm 会分开显示已交回和已验收的进度。

知识库、任务、连接这些事，都可以先在聊天里说。

## 想做得轻

你把想做成的事说一遍，栖序记下来，之后在聊天里一点点补全，到该做的时候去做，做完用一句话告诉你。

- **自己选哪些记忆带入对话。** 在「知识库 → 记忆」保存或更正[个人记忆](docs/memory-and-context-recovery.md)。自动查找默认关闭。开启后，匹配的片段会随消息发给对话模型。你可以单次跳过，也可以查看本次带入了哪些记忆。
- **该出现时才出现。** 要你决定的事才变成卡片。到点的提醒就是那件事本身，一两句话，带上当时用得上的细节。
- **做完只说一句。** 电脑上的任务结束了，会告诉你结果和去哪里看，不会贴一屏日志。
- **像人一样说话。** 一条消息一个要点，先给答案；能直接做的先做完再说；要问就只问一个。Telegram 和钉钉上，几句话的回复会分成几条，隔一会儿发出（`[chat] bubbles`）。
- **界面不抢戏。** 只有一个强调色，靠底色深浅分层，最多一条细线；字只有三种粗细；动效很小，系统开了“减少动态效果”就全部关掉。

## 整体结构

```mermaid
flowchart TB
    CHAT["聊天：你说话、点卡片"] --> AGENT["助理：弄清你要什么，负责跟进"]
    AGENT <--> MEMORY["你的偏好、记忆和知识库"]
    AGENT --> TOOLS["工具：查询、准备操作"]
    TOOLS --> BUSINESS["业务功能和权限检查"]
    TOOLS --> CARDS["要你决定的卡片：计划、问题、成果"]
    CHAT -->|"你点头或拒绝"| CARDS
    CARDS --> BUSINESS
    PANEL["对话旁的任务面板；菜单里的知识库、连接、账号页面"] --> BUSINESS
    BUSINESS --> EXECUTION["内置工具 / 你自己的电脑 / 外部 Agent"]
    EXECUTION --> RESULTS["进度、答复、文件"]
    RESULTS --> CHAT
```

**开始之前**：你需要自己部署，并配好要用的模型服务、聊天渠道和 Agent 账号。Grok 要自动被叫醒，得配一个 Routine；Muse 能不能自动触发，要看你的账号有什么功能。网页开着时内容实时更新；页面关着时想收到主动通知，要配 Telegram 或钉钉。要你操作的卡片，在网页的“对话”里处理。

## 用到了什么

它可以跑在你自己的主机上，也可以跑在你已有的 Railway 服务上；写代码这类任务，交给你自己的电脑去做。

- **模型**：默认用 OpenAI。也能接兼容的接口，可以自定义密钥的环境变量名，语音转文字可以单独配一个服务。联网搜索按各服务商的支持情况打开。
- **Agent 引擎**：[OpenAI Agents SDK](https://github.com/openai/openai-agents-python)，放在 `harness/` 这一层后面。
- **设计思路**：参考 Anthropic 最近关于常驻 Agent（always-on）、Agent 自动化（agent automations）、Agent 记忆（agent memory）、Managed Agents 和可信 Agent（trustworthy agents）的文章。落成五样基础件：事件收件箱、计时器、记忆、权限、发件箱。大脑（决策）、双手（动手执行）、会话（记录）三者分开。
- **可以扩展**：MCP 服务器、Agent Skills、渠道适配器、沙箱后端、模型接口。

## 快速开始

```bash
uv sync
uv run pa init                # 创建 ~/.personal-agent：配置、数据库、记忆模板和一个空的 .env
# 用编辑器把 OPENAI_API_KEY=sk-... 填进 ~/.personal-agent/.env
uv run pa doctor              # 检查环境；加 --live 会真的调用两次模型（几美分）
uv run pa chat                # 开始聊天；/help 看命令，Ctrl-D 退出
uv run pa ask "你好"           # 只问一句
uv run pa prefs edit          # 写下你的长期规则；agent 每次运行都会读，但它自己改不了
uv run pa status              # 后台在不在跑、队列、定时任务、待批准、今天花了多少
```

想先试用、又不想动你的主目录：`PA_HOME=./.pa-home uv run pa init`（`.pa-home/` 已被 git 忽略）。

然后在浏览器或手机上打开：

```bash
uv run pa serve               # 前台常驻，Ctrl-C 退出：网页、定时任务、渠道都在里面
uv run pa web open            # 直接在这台电脑上打开，并自动配对
uv run pa web connect --via tailscale   # 配好私有 HTTPS，并打印一次性的配对二维码，给手机扫
```

## 接上你要用的东西

| 想做什么 | 看哪里 |
| --- | --- |
| 用手机或任意浏览器聊（PWA，不需要公网地址） | [手机和浏览器连接](docs/MOBILE.md) |
| 用 Telegram 聊，文字、语音、图片都行 | [命令行常用功能](docs/CLI.md) |
| 用钉钉聊（Stream 长连接，不需要公网回调地址） | [钉钉](docs/DINGTALK.md) |
| 让 GitHub、CI 或脚本叫醒它（带签名的 Webhook） | [命令行常用功能](docs/CLI.md) |
| 让你的 Mac 给网页派来的任务跑 Codex 或 Cursor | [Grok / Muse 与 Codex / Cursor Host](docs/CLOUD_AGENTS.md) |
| 把活交给 Grok 或 Muse | [多 Agent 协作](docs/MULTI_AGENT.md) · [Grok Bot 配置指南](docs/GROK_BOT_SETUP.md) |
| 和几个人一起做项目 | [个人与小团队协作](docs/COLLABORATION.md) |
| 在 macOS 上让它一直在后台跑，或者部署出去 | [命令行常用功能](docs/CLI.md) · [部署到 Railway](docs/RAILWAY.md) |

栖序派给 Codex 的任务，用 `gpt-6.2-sol`、推理强度 `high`、Fast 模式，只在栖序派活的时候这样；你自己打开的 Codex 保持原样。

## 文档

**日常使用**
- [使用指南](docs/PERSONAL_AGENT.md)：打开后怎么用，卡片怎么处理。
- [命令行常用功能](docs/CLI.md)：后台运行、技能和 MCP、Telegram、网页、Webhook、记忆和做梦、知识库、launchd、评测、数据库大小。
- [知识库：和 Obsidian 一起用](docs/KNOWLEDGE_BASE.md)：多个助手共用一个文件夹的笔记。
- [在 Railway 或桌面使用 Obsidian](docs/OBSIDIAN.md)。Railway 可直接使用持久卷上的 Markdown 笔记，也能按需访问远端授权的共享子目录。远端默认未配置，接入后默认只读。两个来源不会自动同步。桌面仍可使用官方 CLI。
- [连接 MCP 服务器](docs/MCP.md)，按 2026-07-28 版协议分别审阅工具和目录权限，使用 OAuth 登录，在命令行请求参数补全或按需预览技能。
- [手机和浏览器连接](docs/MOBILE.md)：局域网、Tailscale、配对和排错。
- [钉钉](docs/DINGTALK.md) · [模型、语音和搜索服务](docs/PROVIDERS.md) · [把文件发给你](docs/ARTIFACTS.md)

**协作和执行**
- [个人与小团队协作](docs/COLLABORATION.md)
- [多 Agent 协作](docs/MULTI_AGENT.md) · [Grok / Muse 与 Codex / Cursor 接入](docs/CLOUD_AGENTS.md) · [Grok Bot 配置指南](docs/GROK_BOT_SETUP.md) · [Muse 示例](examples/muse/README.md)
- [自己的电脑（节点和 Runner）](docs/NODES.md) · [在你自己的电脑上运行任务](docs/EXECUTION.md)

**部署和维护**
- [部署到 Railway](docs/RAILWAY.md)
- [可靠性与手机访问](docs/RELIABILITY.md) · [崩溃之后，什么还在](docs/RECOVERY.md) · [记忆和上下文的恢复](docs/memory-and-context-recovery.md)
- [开源组件、备份与升级](docs/OPEN_SOURCE_ADAPTERS.md)

**设计和调研**
- [架构设计](docs/ARCHITECTURE.md)：每项功能做到什么程度，也写在这里。
- [产品流程与验收](docs/PRODUCT_DESIGN.md) · [界面组件与样式](docs/DESIGN.md)
- [Anthropic 指南提炼](docs/research/anthropic-guidance.md) · [同类开源项目对比](docs/research/reference-analysis.md) · [参考项目复核](docs/REFERENCE_REVIEW.md)
- [V3 设计](docs/V3.md) · [0.2.0 设计](docs/V0_2.md)

**验收清单与开发流程**
- [V3 上线前验收清单](docs/V3_ACCEPTANCE.md) · [0.3.2 审查与修复](docs/REVIEW_0_3_2.md)
- [PR 处理手册](docs/PR_PLAYBOOK.md)：本机发现新 PR 之后怎么办
- [开发环境](docs/DEVELOPMENT.md) · [版本记录](CHANGELOG.md)

## 开发

```bash
scripts/python_envs.sh        # conda 的 Python 3.13，加上建在它上面的 .venv 和全部依赖（含开发组）
scripts/check.sh              # 提交前要过的一关：格式、lint、类型（mypy strict）、全部离线测试、网页脚本测试
uv run pytest                 # 测试（不需要 API key，模型由脚本化的 ScriptedModel 代替）
```

开发环境、网页前端、注释和文档的语言约定，以及怎么在真实浏览器里验证界面，见[开发环境](docs/DEVELOPMENT.md)和[界面设计与交互](docs/DESIGN.md)。

## 数据放在哪

- 密钥放 `~/.personal-agent/.env`。
- 记忆、会话和数据库默认放在 `~/.personal-agent`，不在仓库里。
- 知识库默认在 `~/.personal-agent/vault`，`[vault] path` 可以指到你的 Obsidian 仓库里。
- 遥测和 OpenAI 托管的 tracing 默认关闭。

## 许可

MIT，见 `pyproject.toml` 里的声明。
