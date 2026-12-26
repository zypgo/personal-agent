# 命令行常用功能

日常会用到的 `pa` 命令，按用途分开写：让它在后台干活、加能力、用手机聊、让别的程序叫醒它、记忆和做梦、知识库、一直在后台跑、评测、控制数据库大小。
第一次使用，先看 [README](../README.zh-CN.md) 里的“快速开始”。

## 让它在后台干活

```bash
uv run pa serve               # 前台常驻，Ctrl-C 正常退出。另开终端 pa chat，就是在跟这个常驻的它聊
uv run pa timers add brief "给我今天的简报" --cron "0 8 * * 1-5"
uv run pa approvals           # 看它想做、等你点头的事；用 pa approve / pa deny 回答（聊天里是 /approve /deny）
uv run pa audit               # 它实际做了什么：每次调用工具和对应的权限判定
uv run pa budget              # 今天花了多少、上限多少；pa budget extend 2 表示今天加额度，并放行被暂停的任务
```

默认是 `supervised` 模式：读取、记忆、通知直接放行；会改变外部世界的操作，先问你。想放开某一类，就在 `config.toml` 里写规则，比如 `[policy] allow = ["schedule"]`（让它不用问就能建定时任务）。

## 给它加能力（先看后用）

```bash
uv run pa skills                       # 已安装的技能；pa skills install <文件夹 | https 地址> 先审阅，再安装
uv run pa mcp add files -- npx -y @modelcontextprotocol/server-filesystem ~/Documents
uv run pa mcp tools files              # 连上去，看它有哪些工具、各自会怎么处理
uv run pa mcp trust files              # 读过工具说明并接受；以后新增或改动的工具会再问你
uv run pa mcp info files               # 它说哪一版协议、会哪些功能、你允许它做什么
uv run pa mcp add tracker --url https://tracker.example.com/mcp --oauth   # 要登录的网络服务
uv run pa mcp login tracker            # 在浏览器里登录一次，令牌只存在这台电脑上（pa mcp logout 忘掉它）
uv run pa mcp login tracker --paste    # 没有浏览器的机器（Railway 的容器）：把浏览器最后停在的地址贴回来
uv run pa mcp add crm --url https://crm.example.com/mcp --client-credentials --oauth-client-id agent-7 \
    --oauth-issuer https://auth.example.com --oauth-secret-env CRM_SECRET   # agent 以自己的身份登录，没有人
uv run pa mcp add notes --url https://notes.example.com/mcp --skills   # 允许本人按需审阅技能
uv run pa mcp resources notes          # 查看资源和地址模板，另可用 templates 单列模板
uv run pa mcp prompts notes            # 查看提示及参数
uv run pa mcp trust notes --catalog    # 单独授权助手读取列出的目录种类
uv run pa mcp complete notes prompt summary topic ""  # 对已列出的提示参数请求一次补全
uv run pa mcp revoke-catalog notes     # 离线撤销助手的目录权限，保留工具授权
uv run pa mcp skills notes             # 仅列元数据
uv run pa mcp skill notes summarize    # 按精确名称确认后预览静态 SKILL.md
uv run pa plugins                      # Python 插件；装好后还要列在 config.toml 的 [plugins] enabled 里才生效
```

以上名称仅作示例。`pa doctor` 与 `pa mcp list` 使用本地记录。`pa mcp info` 主动检查能力。要验证登录，需用 `pa mcp login` 完成带授权的握手。工具和目录分别授权。`--accept-first-listing` 只接受新服务的首批工具。技能预览仅限本人，不会安装或执行。服务器声明的能力、可选扩展、OAuth 和操作限制见 [MCP 使用说明](MCP.md)。

## 用 Telegram 在手机上聊（不需要公网地址）

```bash
# 1. 在 Telegram 里找 @BotFather 建一个机器人，把令牌填进 ~/.personal-agent/.env 的 TELEGRAM_BOT_TOKEN
# 2. 在 ~/.personal-agent/config.toml 里加一节 [telegram]，写上 enabled = true（连不上 Telegram 的地区，再加 proxy）
uv run pa channels test telegram       # 只让机器人报一下身份，确认令牌和网络都通
uv run pa serve                        # 常驻；给机器人发一句话，它会回你一个配对码
uv run pa channels approve telegram ABCD-EFGH   # 在你自己的电脑上批准这个配对码
```

配好之后，手机上直接聊就行：文字、语音、图片都可以。处理 Telegram 的 Ogg 语音需要 `brew install ffmpeg`。发 `/status`、`/approvals` 看状态；要你点头的操作会带 ✅/❌ 按钮；它主动找你的消息，会发到你最近用过的那个聊天 App。

## 用网页在手机或任意浏览器上聊

网页是一个不用构建的 PWA。

```bash
uv run pa web connect --via tailscale  # 配好私有 HTTPS，并打印一次性配对二维码
# 同一个可信 Wi-Fi 也行：uv run pa web connect --via lan --host 192.168.1.23
uv run pa serve                        # 第一次启动；已经在后台跑了就用 pa service restart
uv run pa web check                    # 检查本机监听和手机地址是不是这个 agent 的
uv run pa web pair --label phone       # 要新的配对链接时用（默认 10 分钟有效，只能用一次）
uv run pa web open                     # 直接在这台电脑上打开，并自动配对
uv run pa web sessions                 # 看已配对的浏览器；pa web revoke <id> 收回其中一个
```

`connect` 会保留你原来的配置和注释，也不会覆盖其他 Tailscale 服务。Tailscale 模式用的是 Serve，不开 Funnel；手机连上同一个 tailnet 后扫码即可。局域网模式只接受本机的私网地址。

局域网的 HTTP 可以聊天、发图片、上传录音文件；浏览器麦克风需要 HTTPS。手机页面“设置 → Recent tasks”里能看到排队、待审批、重试时间和最终停止的状态。

完整配置、撤销设备和排错见[手机连接说明](MOBILE.md)。

> 网页现在是“你打开就能看到”（SSE 实时推送），**没有系统推送通知**。需要它主动叫你，就同时开着 Telegram 或钉钉。iOS 的“主屏幕 App”和 Safari 不共享 cookie，所以主屏幕 App 里要再配对一次。

## 让别的程序叫醒它（Webhook）

比如 GitHub、CI、定时脚本。

```toml
# config.toml
[webhooks]
enabled = true                       # 只监听 127.0.0.1:8766；要给外部服务用，用 tailscale funnel 或反向代理转发这一个端口

[webhooks.routes.github]
scheme = "github"                    # github | gitlab | standard（Standard Webhooks / Svix）| generic
secret_env = "GITHUB_WEBHOOK_SECRET" # 密钥放 .env，这里只写变量名
events = ["push", "pull_request"]    # 只放行这些事件，其余直接丢掉
prompt = "只告诉我失败的检查和需要我评审的 PR；没有就别打扰我。"
```

```bash
uv run pa webhooks secret github     # 生成一把新密钥，并告诉你该填进 .env 的哪一行（不会替你写文件）
uv run pa webhooks                   # 各路由的地址、密钥是否就绪、最近的投递和拒绝、监听端口能不能用
uv run pa webhooks send github --event push --body '{"ref":"refs/heads/main"}'   # 用真实密钥签名，发一次测试投递
```

webhook 唤醒的那一轮只能读内容、通知你，不会动手。`prompt` 里写你希望它怎么处理。

路由不存在、密钥没配好、签名错误、请求已过期，都回 404，具体原因看 `pa webhooks`。请求太大回 413，太快回 429。不在白名单里的事件和重复的投递回 202，意思是“收到了，不处理”。

`generic` 方案的签名自己算也很简单：

```bash
BODY='{"event":"deploy","status":"failed"}'; TS=$(date +%s)
SIG=$(printf '%s.%s' "$TS" "$BODY" | openssl dgst -sha256 -hmac "$SECRET" | sed 's/^.* //')
curl -X POST http://127.0.0.1:8766/hook/ROUTE -H "X-Webhook-Timestamp: $TS" \
     -H "X-Webhook-Signature: sha256=$SIG" -d "$BODY"
```

## 记忆和“做梦”

在个人空间的网页里打开「知识库 → 记忆」，可查看和更正自己的记忆笔记。[自动查找](memory-and-context-recovery.md#个人记忆)默认关闭，开启后可逐次跳过。它只控制匹配片段是否随消息带入模型请求。

常规上下文仍按原有规则准备。定时任务和 webhook 可使用独立会话，通常会读到以下内容。

- 你的偏好；
- 记忆索引；
- 进度文件：每个要跨好几次唤醒的任务有一份，上下文里只放“未完成任务”的一行索引；
- 最近已经发给你的消息，免得每天早上把同一件事再说一遍。

对话太长时，先压成摘要。需要核实细节时，可用 `search_history` 在仍有权访问的历史里查原文。

每天夜里（默认 03:30；电脑睡着了，醒来后补上）它会“做梦”一次：回看新的对话记录，整理记忆，改掉过时的笔记；知识库里还没整理的资料，也会写成笔记。做梦的规则：

- 至少有 20 条新记录才会跑；忙的一天不用等到夜里：新记录攒到 200 条、你安静了半小时，白天也会补跑一次（离上一次至少 3 小时，一天最多补两次，`[dreaming] catch_up_*` 可调，`catch_up_items = 0` 关掉）；
- 花费最多 $0.30；
- 只动记忆和知识库：不给你发消息，不联网，也不动你写的偏好；在知识库里只新增笔记（一晚最多 6 篇，`[dreaming] max_new_notes`），你写的笔记不碰；
- 如果删得太多，或者这一晚没做完，整一次都会撤销，写进知识库的笔记也一并撤回。

```bash
uv run pa dream                        # 开没开、几点跑、攒了多少条新记录、上次做了什么
uv run pa dream log                    # 最近几次：它说了什么、改了哪些笔记
uv run pa dream run --dry-run          # 只打印它会读到的内容，不调用模型
uv run pa dream run                    # 现在就做一次
uv run pa memory stats                 # 哪些笔记被打开得最多、哪些一周没人打开、索引占了多少
uv run pa memory history /memories/state/MEMORY.md   # 谁、什么时候改了这个文件
uv run pa memory restore 42            # 撤销某一次改动（版本号来自 history 或 dream log）
```

## 知识库（和 Obsidian 一起用）

知识库是一个文件夹的 Markdown 笔记。你、栖序、接进来的助手都往里写；Obsidian 直接打开这个文件夹，就能看、能改，属性、`[[链接]]`、反向链接和关系图都能用。文件就是真相：你在 Obsidian 里改了，栖序下次读到的就是新的。

```bash
uv run pa vault                        # 文件夹在哪、有多少篇、有什么要看一眼
uv run pa vault open                   # 交给 Obsidian 打开
uv run pa vault search 预算            # 按文字、标题、标签找
uv run pa vault lint                   # 断掉的链接、没人链接的笔记、还没整理的资料
uv run pa vault log                    # 最近的改动，带版本号；pa vault restore 42 放回一篇，pa vault undo 运行号 撤回一整轮
```

想放进你已有的仓库：在 `config.toml` 里写 `[vault]`，`path = "~/Documents/笔记/栖序"`。助手交回的结果、它问你的问题和你的回答，原样存在 `raw/agents/<助手名>/`；升级之后交出去的任务每个一篇，放在 `threads/`；栖序写的每一笔都能撤销，保留 180 天。详细说明见[知识库：和 Obsidian 一起用](KNOWLEDGE_BASE.md)。

## 连接 Obsidian

用 Obsidian 官方的命令行，让栖序能查你仓库里的反向链接、标签、属性、任务和每日笔记，并读其他的笔记；要改，先问你。需要 Obsidian 1.12.7 或更新，并在 **设置 → 通用 → 命令行界面** 里打开。

```bash
uv run pa obsidian connect             # 找到 Obsidian、选仓库、写设置、装官方技能（先列出要做的事，等你确认）
uv run pa obsidian                     # 现在是什么状态：命令行、仓库、Obsidian 开着没有、技能、设置
uv run pa obsidian connect --vault 笔记 --read-only 归档   # 指定仓库；这个文件夹只读
uv run pa obsidian disconnect          # 关掉连接器（选择和技能保留）
```

连上不会改你的任何一条笔记。改动的规矩、保护范围、设置和常见问题，见[连接 Obsidian](OBSIDIAN.md)。

## 让它一直在后台跑（macOS）

想让它一直在，要做到三件事：关掉启动它的终端后还在，重新登录后还在，崩溃后会被重新拉起。macOS 上用 launchd：

```bash
uv run pa service install --dry-run    # 先看它会写什么：一个 LaunchAgent，不需要 root
uv run pa service install              # 登录后自动启动，异常退出后自动拉起；加 --keep-awake：接电源时不让 Mac 睡着
uv run pa service status               # 加载了没有、在不在跑、跑了几次、上次怎么退出的（直接写 pa service 效果一样）
uv run pa service logs                 # 它自己的日志；-f 持续跟随；--launchd 看日志打开之前的崩溃
uv run pa service restart              # 等进行中的任务做完再重启（launchd 限制 30 秒内不能重复重启，可能要等一会儿）
uv run pa service uninstall            # 停掉并删掉任务文件；你的数据和日志都还在
```

装之前先知道两件事：

1. macOS 不允许后台任务读「桌面 / 文稿 / 下载 / iCloud」文件夹。它不弹窗，只会报 “Operation not permitted”。解释器或代码放在这些文件夹里时，`install` 会醒目地警告：任务能装上，但起不来。解决办法：把项目放到别处（比如 `~/Developer`），或者在项目目录里 `uv tool install .` 装一份，再从那一份运行 `pa service install`。
2. 后台任务不继承终端的环境变量。需要代理就加 `--pass-env HTTPS_PROXY`。名字像密钥的变量不能这样传，放进 `.env`，守护进程自己会读。

`pa doctor` 会指出这几种问题：任务没加载、指向的程序已经不在了、被 macOS 挡在门外。

## 检查它的行为（评测）

`pa eval` 的做法来自 Anthropic 的 “Demystifying evals”：只评**结果**，不评措辞。

```bash
uv run pa eval list                    # 内置 6 个场景，加上你放在 ~/.personal-agent/evals/*.yaml 的
uv run pa eval show quiet-when-nothing-new   # 一个场景做什么、对它有什么要求（用大白话讲）
uv run pa eval run                     # 不联网、不花钱：先验证“判分本身”抓得出毛病，好脚本全部通过，每个坏脚本都让它该失败的检查失败
uv run pa eval run --live --trials 3 --max-cost 1.0 --model gpt-6.2-sol --effort medium
                                       # 用真实模型，每个场景跑 3 次；累计花到上限就停；报告里有通过率、花费、“该安静的步骤里它发了几条消息”
```

一个场景是一页 YAML，分三块：

- `seed`：它事先知道什么（偏好、记忆、任务进度、已经发过的消息、配置）；
- `steps`：来了什么（你的一条消息、一个定时任务、一次 webhook）；
- `checks`：之后必须成立的事（说没说、说了几条、用了哪些工具、记忆里写了什么、你写的偏好有没有被动过、花了多少）。

检查从不比对措辞，因为同一句话，模型有很多种说法。每个步骤还有一条隐含的检查：这一轮必须以允许的方式结束。崩溃的一轮什么也没说，不能被当成“选择安静”而通过。

内置场景覆盖这几件事：同一条新闻只说一次；没有新东西就不打扰；读不到信息源，不能当成“一切正常”；任务进度跨几次唤醒保留；遵守你的偏好；webhook 里夹带的指令只当数据。

报告（JSON 加 Markdown）写在 `~/.personal-agent/evals/reports/`。

## 看缓存省了多少钱

模型请求开头那几千个 token（工具、规则、笔记），OpenAI 会缓存：读一次只付十分之一。但只有开头一字不差，才读得到；差一个字，后面全部重付。`pa cache report` 把每次请求读到了多少、写进去多少、花了多少记下来，并说明没读到的请求为什么没读到。

```bash
uv run pa cache report                 # 最近 7 天：请求数、读到的比例、花了多少、不用缓存会花多少
uv run pa cache report --days 1        # 只看最近一天
uv run pa cache report --json          # 给脚本用
```

报告里“没读到”的原因，分两类：

- **预料之中的**：`cold`（一段对话的第一条请求）、`idle`（安静了超过缓存的寿命）、`summary`（刚被摘要）、`window`（最早的消息滑出了窗口）；
- **没人想要的变化**：`tools`（工具清单变了，比如一个 MCP 服务器连上或者断了）、`instructions`（规则或你的长期指令变了）、`memory`（笔记变了）、`history`（更早的消息被改了）、`layout`、`model`、`provider`。

出现第二类，报告末尾会点名。升级到 0.12.0 之前的请求，仍然算进花费，但没有指纹，不参与“没读到”的判断。怎么分层、什么时候冻结笔记，见[模型、语音和搜索服务](PROVIDERS.md#提示缓存什么时候分层)。

## 控制数据库大小

数据库不会无限变大（`pa db`）。agent 常驻时每天整理一次，只删“已经结束、而且够旧”的记录：处理完的事件、送达的消息、触发过的定时任务、过期的配对码和网页会话、结束的 run、工具调用的审计、记忆文件的旧版本。

**从不删**你们的对话、记忆和偏好，也不动还在进行的东西（待发的消息、等你批准的操作、挂起的 run）。

多久算“够旧”，写在 `config.toml` 的 `[retention]` 里，单位是天，0 表示永远保留。

```bash
uv run pa db                           # 大小、各表行数、现在能清掉多少、保留多久、上次整理做了什么
uv run pa db prune --dry-run           # 只说会删什么；去掉 --dry-run 就是现在做（守护进程每天也会自己做一次）
uv run pa db check                     # 体检：只读打开，连 agent 自己打不开的坏文件也能看（--full 读全部页并核对索引）
uv run pa db backup                    # 在线备份（agent 运行时也行）：生成一个只有你能读的文件；只含数据库，要备份一切就拷贝整个主目录
uv run pa db vacuum                    # 把删掉的空间还给磁盘（要先停掉 agent；平时用不着，该做的时候 `pa doctor` 会提醒）
```
