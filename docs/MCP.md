# 连接 MCP 服务器

MCP 服务器是你选的程序或网络服务：文件、GitHub、数据库、工单、日历……栖序把它们接进来，像用自己的工具一样用它们的工具，也能读它们的资源、用它们的提示模板，并且在服务器要一个值的时候，把问题转给你。

栖序跟的是 2026-07-28 版的 MCP 协议（无状态，不用握手）；连到更老的服务器，会自动退回旧的握手，什么也不用你配置。

每个服务器的每个工具，和栖序自带的工具走同一套规矩：先看后用、按策略放行或询问、记审计、有时限、结果有上限。

## 一分钟接上

```bash
# 本机的一个程序（stdio）
pa mcp add files -- npx -y @modelcontextprotocol/server-filesystem ~/Documents
pa mcp tools files           # 连上去，看它有哪些工具、各自会怎么处理
pa mcp trust files           # 读过工具说明，接受

# 一个要你登录的网络服务（OAuth）
pa mcp add tracker --url https://tracker.example.com/mcp --oauth
pa mcp login tracker         # 在浏览器里登录一次；令牌只存在这台电脑上
pa mcp tools tracker
pa mcp trust tracker
```

改了 `config.toml`，或者新加了服务器，重启 `pa serve` 才生效。

`pa mcp info 名字` 会连上去，告诉你这个服务器说哪一版协议、会哪些功能、你允许它做什么；`pa doctor` 里也有每个服务器的一行：程序找不到、环境变量没设置、还没看过工具、还没登录。

## 支持什么

| 协议里的东西 | 栖序 | 说明 |
| --- | --- | --- |
| 协议版本 | ✅ | 先试 2026-07-28（无状态，用 `server/discover` 问服务器有什么）；不会的服务器，退回 `initialize` 握手。`protocol = "legacy"` 强制用旧的，写成日期则固定用那一版 |
| 传输 | ✅ | stdio、Streamable HTTP；旧的 SSE 已被规范弃用，只为老服务器保留 |
| 工具 | ✅ | 翻页（最多 20 页）；变了会知道，不用重启；缓存提示（`ttlMs`、`cacheScope`）遵守，最迟每 `refresh_s` 再问一次 |
| 变化通知 | ✅ | 2026-07-28 的服务器用一条 `subscriptions/listen` 的流，更老的用通知；变了，下一次运行之前重新列出 |
| 资源、资源模板 | ✅ 读 | 模型用 `mcp_hub` 工具读，你用 `pa mcp resources` / `pa mcp read`。不订阅资源的变化 |
| 提示模板 | ✅ | `mcp_hub` 的 `prompts` / `prompt`，或 `pa mcp prompts` / `pa mcp prompt` |
| 向你提问（elicitation） | ✅ 默认开 | 表单（几个字段）和链接两种；只问你，只在你在场的时候问 |
| 模型回复（sampling） | ✅ 默认关 | 打开后，每一次请求都要你先点头 |
| 文件夹（roots） | ✅ 默认关 | 写了才给 |
| 日志 | ✅ 默认关 | 写了 `log_level` 才要，写进它自己的日志文件 |
| 长任务（tasks 扩展） | ✅ 默认开 | 等一阵；没完就把任务号交给模型，可以再问、取消 |
| OAuth 登录 | ✅ | 浏览器、PKCE，客户端自己注册或用你给的 id；令牌自动刷新 |
| 补全、进度通知 | ❌ | 服务器声明了会显示在 `pa mcp info` 里，栖序不使用 |
| 结果里没写 `resultType` | ✅ | 按规范当作 `"complete"`；一个漏写这个词的服务器照样能用 |
| 官方一致性测试 | ✅ 30 / 32 | 规范要求的客户端场景，通过 30 个；没过的 2 个是有意不做的，见 [对照官方一致性测试](#对照官方一致性测试) |
| Events、Skills-over-MCP 扩展，企业托管的授权，DPoP，客户端凭据，MCP Apps | ❌ | 还没做 |

规范在 2026-07-28 把 roots、sampling、日志标成了“不推荐”。仍然有服务器在用，所以栖序接着，不过这三样都要你自己打开。

## 工具：先看后用

这一块和以前一样，没有变：

- **工具定义要先看过。** `pin = "ask"`（默认）：运行 `pa mcp trust 名字`、读过定义之前，不启动这个程序；`pin = "auto"`：第一次列出的直接接受。两种模式下，之后新增的、或描述改了的工具，都先扣下，等你再看一眼。
- **只读的工具直接放行。** `read_only = ["get_*", "list_*"]` 里列的，算读；其余按 stdio → `exec`、http → `net_write` 处理，要问你。服务器自己报的“只读”标记默认不信（`trust_annotations = true` 才信）。
- **只给一部分。** `allow_tools` / `deny_tools` 先过滤；`max_tools`（默认 80）限制总数，工具太多，模型会选不准；`profiles` 决定哪几类运行能用。
- **结果是外面来的内容。** 围起来当数据，读过它的这一轮，之后要做事先问你；图片、音频只留一行说明。只返回你自己数据的服务器，可以写 `taints = false`。

## 服务器向你要东西

2026-07-28 的协议允许服务器在一次调用的中途发问。这几样都是服务器**向你拿**的东西，所以都由你决定。

### 问题（elicitation）

服务器需要一个值（选哪个项目、刚发给你的验证码、一个确认），会发来一张小表单。栖序把它翻成一句话，送到你正在用的地方，和审批一样带着编号：

````
demo/deploy is asking you something while it works:

```
#12 demo/deploy: Which environment? [env: staging | production]
```

Answer with `/approve 12 staging`, or `/deny 12` to decline.
````

- **在聊天里**（Telegram、钉钉、网页）：`/approve 12 staging` 回答，`/deny 12` 拒绝。需要写内容的问题，Telegram 上不给“同意”按钮（一个空的“同意”回答不了它）。
- **在终端里**（`pa ask`、`pa chat`）：问题当场显示，直接输入答案，回车。只按回车是“同意”（接受默认值），`/deny` 是拒绝。
- **你写的那一行，才被翻成服务器要的值。** 对不上（缺了必填的、不是数字、不在选项里），会说明哪里不对，再问一次。
- **链接只显示，从来不替你打开**，地址完整写出。你回答的意思是“我做完了”。
- **你输入的值只发给这个服务器。** 不写进对话，不进审计，也不给模型看；审计里只留字段的名字。
- **只在你在场的时候问。** 定时任务、webhook 叫起来的运行，没有人能回答，不问，直接告诉服务器“被驳回”。你没回答、却写了别的消息，就是转向别处了：问题被关掉，工具接着往下走。`/approve all` 永远不会替你对一个问题说“是”，要按编号回答。
- 一次调用最多问你三次；等你的时间最长 `elicit_wait_s`（默认 300 秒），不算在这次调用自己的时限里。

不想被问，写 `elicitation = "off"`。

### 模型回复（sampling）

服务器自己没有模型，想借你的写一段文字。默认关；写 `sampling = "ask"` 打开之后，**每一次请求都先给你看，你点头才做**。写的时候用一个没有工具、也不带栖序任何记忆的模型，不超过 `sampling_max_tokens`（默认 1024），像别的模型调用一样计入预算。

### 文件夹（roots）和日志

`roots = ["/Users/你/项目"]`：把这几个文件夹告诉服务器，当它的工作范围。不写，就一个也不给。`log_level = "info"`：向服务器要这一级以上的日志，写进 `logs/mcp-名字.log`（只有你能读）。

## 资源、提示模板和长任务

只要有一个连着的服务器真的有这些东西，模型就多一个工具 `mcp_hub`（没有，就不出现）：

| 动作 | 做什么 |
| --- | --- |
| `servers` | 哪些服务器有资源、提示模板、长任务 |
| `resources` / `read` | 列出服务器暴露的文档、记录、文件；按地址读一个 |
| `prompts` / `prompt` | 列出提示模板；填好一个 |
| `task` / `cancel_task` | 查一个长任务的进度（会等一会儿）；取消它 |

带回来的是服务器自己的文字，当外部内容用，不当指令。向远程服务器要一个它点名的东西，和调用它的工具一样自由：读过外面内容之后，这就先问你。

**长任务。** 服务器发现一次调用要很久，可以不给结果，给一个任务号。栖序最多等 `task_wait_s`（默认 120 秒），期间做完了，模型拿到的就是普通结果，像这次调用很快一样；到时还没做完，模型拿到任务号，可以过一会儿再问、取消，或者先去做别的。任务号就是全部状态，所以重启不丢东西。任务中途向你要东西，也走上面“问题”的同一条路。

你自己也能看：`pa mcp resources 名字`、`pa mcp read 名字 地址`、`pa mcp prompts 名字`、`pa mcp prompt 名字 模板 --arg 名=值`。

## 登录（OAuth）

替你办事的远程服务（工单、邮箱、日历）通常不再给一个密钥让你贴进请求头，而是让你在浏览器里登录一次。栖序支持这种登录（OAuth 2.1，PKCE）：

```bash
pa mcp add tracker --url https://tracker.example.com/mcp --oauth
pa mcp login tracker           # 打印地址，并在浏览器里打开；登录之后会自己回来
pa mcp login tracker --no-browser   # 只打印地址，你自己打开
pa mcp logout tracker          # 忘掉这个登录
```

- **只有 `pa mcp login` 会登录。** 栖序在运行当中建立的连接，从来不会打开浏览器、也不会等你：没有可用的令牌，就停下来，说“请运行 `pa mcp login 名字`”。
- **令牌放在 `mcp-auth/名字.json`**（权限 0600，在 `PA_HOME` 里，不在数据库里）：备份数据库不会带上它，`pa mcp logout` 就是删文件；也不会被导出到 GitHub（`scripts/github_export.py` 见到 `mcp-auth/` 就拒绝）。`pa doctor` 会提醒别人也能读它的情况。
- **令牌自己刷新，重启也一样。** 过期时间和令牌存在一起，重启之后，过期的令牌直接刷新，不需要重新登录。刷新失败（比如网络断了）不会丢掉登录，下次连接再试。
- **运行当中，提供方结束了这次登录**（比如你在它那边撤销了授权）：正在做的那次调用，告诉模型“要主人重新登录”（`pa mcp login 名字`），不会把它当成服务器写的错误；这一次运行也不会因此被标成读过外面的内容。
- **客户端自己注册**，服务器允许的话；服务器要求预先注册的，把它给你的 id 写在 `oauth_client_id`。要的权限写在 `oauth_scopes`，不写就用服务器说的。
- **回调地址是 `http://127.0.0.1:33418/callback`**（`[mcp] oauth_port` 改端口）。服务器会记住它注册过的地址，所以端口要一直不变；提供方要你登记重定向地址的，就登记这一个。端口被占了，`login` 会说，并告诉你改哪里。
- 已经登录了，再运行 `pa mcp login`，只是检查它还能用；要换一个账号，先 `pa mcp logout 名字`。

静态的令牌，仍然可以写成请求头：`headers = { Authorization = "Bearer ${TOKEN}" }`，`TOKEN` 放在 `.env` 里。同一个服务器，`auth = "oauth"` 和 `Authorization` 头只能选一个。

## 设置

`pa mcp add` 会替你写好，也可以直接改 `config.toml`，改完重启 `pa serve`：

```toml
[mcp]
refresh_s = 300          # 工具清单最长多久问一次
oauth_port = 33418       # 登录时接浏览器回调的本机端口

[[mcp.servers]]
name = "tracker"                       # 字母、数字、连字符，用在工具名 mcp__tracker__…
transport = "http"                     # "stdio"（默认）| "http" | "sse"
url = "https://tracker.example.com/mcp"
auth = "oauth"                         # 登录用 pa mcp login tracker
# oauth_client_id = "..."              # 提供方要预先注册的客户端时
# oauth_scopes = ["read"]
enabled = true                         # false：留着设置，但不连
read_only = ["get_*", "list_*"]        # 这些工具只看，直接放行
trust_annotations = false              # true：相信服务器自己标的“只读”
allow_tools = []                       # 写了，就只提供这些
deny_tools = []                        # 这些不提供
pin = "ask"                            # "auto"：第一次列出的直接接受
profiles = ["full", "scheduled"]       # 哪几类运行能用；webhook 叫起来的（untrusted）要写上才行
taints = true                          # 结果当外面来的内容；只返回你自己数据的服务器可以写 false
connect_timeout_s = 30
call_timeout_s = 60

# 服务器可以向你要什么
elicitation = "ask"                    # "off"：不接受它的提问
elicit_wait_s = 300                    # 一个问题最多等多久
sampling = "off"                       # "ask"：它可以借你的模型，每次都先问你
sampling_max_tokens = 1024
roots = []                             # 给它看的文件夹
log_level = ""                         # "info" 等：要它的日志

# 它还能有什么
resources = true                       # 让模型读它的资源和提示模板
tasks = true                           # 接受长任务
task_wait_s = 120                      # 一次调用最多等多久，再把任务号交给模型
listen = true                          # 让它在清单变了的时候告诉我们
protocol = "auto"                      # "legacy"：只用旧的握手；写日期：固定那一版
```

stdio 的服务器用 `command`、`args`、`env`、`cwd` 代替 `url`、`headers`、`auth`（两边的字段不能混着写，写错了会说明）。`${NAME}` 从 `.env` 取值；`env`、`headers`、`args`、`url` 里不能写死像密钥的东西。纯 `http://` 只允许本机。

## 它不做什么

- **服务器没有沙箱。** 它们以你的权限运行，只带你列出的环境变量（加 `HOME`、`PATH`、`USER`、`LOGNAME`、`SHELL`、`TERM`）。沙箱是给模型写的命令用的，不是给你选择运行的程序用的。只接你信得过的。
- **一个起不来、或不再回答的服务器，只损失它自己的工具**，给模型一条说明，不会让整次运行失败。每个服务器各自退避重连（从 `retry_s` 起，最长十分钟）。
- **工具调用从不自动重试**，因为一次调用可能已经产生了效果。
- **不订阅资源的变化，不用补全和进度通知**，也不做 Events、Skills-over-MCP 扩展。
- **登录只做浏览器那一种，而且要在有浏览器的电脑上做。** 回调地址是本机的 `127.0.0.1`，所以 Railway 这样的服务器上，没有 `pa mcp login` 可用，要 OAuth 的服务器在那边连不上（只给模型一句“要先登录”）；那边的服务器，继续用请求头里的令牌。不做企业托管的授权、DPoP、客户端凭据、工作负载身份这几个可选的扩展；预先注册的客户端，只接公开的（只有 id，没有密钥）。

## 对照官方一致性测试

MCP 官方有一套一致性测试（`@modelcontextprotocol/conformance`）：它扮演服务器和授权服务器，看客户端做得对不对。栖序拿它测过自己的连接层，不是只照着规范读了一遍。

```bash
scripts/conformance.sh                        # 2026-07-28 要求的全部，再加更老的握手的几个
scripts/conformance.sh --scenario tools_call  # 只跑一个场景，选项交给测试工具
```

要有 Node。测试工具固定在 `0.2.0-alpha.12`，装在它自己的临时文件夹里，不碰这个项目。被测的是 `scripts/conformance_client.py`：它什么也没有重新实现，每个场景都走中枢连接用的同一个 `ClientConnection`，登录的场景走和 `pa mcp login` 相同的 OAuth 提供者和令牌文件。只有两处是替身：服务器问的问题由脚本回答，浏览器换成一次普通的 HTTP 请求。这些不在 `pytest` 里跑（要 Node 和网上的 npm 包）；升级了 SDK、或者改了连接层，手动跑一遍。

2026-07-28 这一版，客户端这一侧：

| 哪一类 | 场景 | 结果 |
| --- | --- | --- |
| 规范要求的 | 32 个 | **30 个通过**；每个场景还会检查客户端发出的每一条消息是否符合规范的 JSON Schema，都符合 |
| 要求的，没有通过 | `auth/basic-cimd`、`auth/pre-registration` | 有意不做，原因在下面 |
| 可选的扩展（跑，但不计分） | 6 个：客户端凭据 2 个、企业托管授权、DPoP 2 个、工作负载身份 | 不支持，都没有通过 |
| 规范发布之后才加的 | `json-schema-2020-12-preservation` | 通过 |
| 更老的握手（2025-11-25） | `initialize`、提问的默认值、SSE 重试 | 都通过 |

那两个要求的、没通过的：

- **`auth/basic-cimd`**：客户端元数据文档，是客户端放在一个公开 HTTPS 地址上的文件，服务器靠它认出客户端。栖序跑在一台电脑上，没有这样的地址，所以向服务器自己注册，或者用 `oauth_client_id` 里给的 id；场景把这一点报成一条警告。
- **`auth/pre-registration`**：只支持公开客户端。2026-07-28 的规范要求，带密钥的预先注册客户端，要绑定在颁发它的授权服务器上，这一点还没有做，所以带密钥的客户端栖序不接。

没通过的，都写在 `scripts/conformance_expected.yml` 里，每一条有原因。列表以外的东西失败了，运行就失败；列表里的东西开始通过了，运行也失败，那一条就该去掉，所以这份清单不会悄悄变旧。

这套测试还找出过一处真的缺口。规范要求，客户端把没有 `resultType` 的结果当作 `"complete"`；SDK 却会拒绝这样的结果。于是一个漏写这个词的服务器（新协议刚铺开的时候，这很容易漏），栖序一个工具也调不了。场景里，客户端发出的每一条消息都符合规范，客户端自己却在这一步崩了。现在传输层（`mcp_wire.py`）会把这个词补上：只补在对 2026-07-28 请求的回答里，也只在它缺失时才补，线路上别的东西都不碰。

套件的汇总是按检查项数的：检查项全过、客户端随后崩掉的场景，在汇总里还是 ✓。所以 `scripts/conformance.sh` 在汇总之后，会把每个通过的场景再单独跑一遍，看客户端是不是干净退出（现在是 31 个）。

## 出了问题

| 看到 | 怎么办 |
| --- | --- |
| `Sign in first: pa mcp login 名字` | 这个服务器要登录，运行那条命令 |
| 登录说端口不空闲 | 别的程序占了 33418；在 `[mcp]` 里写另一个 `oauth_port`，并在提供方那里登记新的回调地址 |
| 提供方说回调地址不对 | 登记 `http://127.0.0.1:33418/callback`（端口以你设置的为准） |
| 服务器连上了，却一个工具也没有 | `pin = "ask"` 时，要先 `pa mcp trust 名字`；`pa mcp tools 名字` 会说每个工具被怎样处理 |
| 一个问题没有到你这里 | 定时任务和 webhook 的运行，不会问；在聊天里或 `pa chat` 里叫它做，才会问你 |
| 想知道服务器说了什么、会什么 | `pa mcp info 名字`；程序自己的消息在 `logs/mcp-名字.log` |
| 服务器改了描述 | 工具被扣下，等 `pa mcp trust 名字` 再看一眼 |
