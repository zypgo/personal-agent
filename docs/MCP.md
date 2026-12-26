# 连接 MCP 服务器

用 `pa mcp list` 查看本机已有连接和授权。列表中的 `stored locally, unverified` 只说明本地留有凭据。要主动检查某台服务器的能力，用 `pa mcp info 名字`。这条命令会连接目标，stdio 方式会启动对应程序。只添加你信任的程序和服务。

0.20 使用 [MCP 2026-07-28](https://modelcontextprotocol.io/specification/2026-07-28) 和 [Python SDK 2.4.1](https://github.com/modelcontextprotocol/python-sdk/releases/tag/v2.4.1)。默认先发现能力，必要时退回旧版 `initialize` 握手。固定现代协议日期时跳过发现，未探测的能力显示未知。可选扩展仍须双方支持，并受本地设置和当前权限约束。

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

`pa doctor` 离线检查配置、程序、凭据是否就位，按名称统计本地工具审阅记录。它不连接对端。工具审阅数为零时，纯目录服务仍可单独授权。用 `pa mcp list` 查看当前目录权限。

## 支持什么

| 能力 | 使用条件 |
| --- | --- |
| 传输 | stdio、Streamable HTTP。旧 SSE 仅用于兼容旧服务。 |
| 工具 | 按连接来源和实际定义审阅，变更后重新核对。服务端缓存不能推迟本地 `refresh_s` 复查。 |
| 清单变更 | 现代协议可通过 `subscriptions/listen` 接收，旧协议使用通知。失效后需重新取清单。 |
| 资源、资源模板、提示 | 三种清单分开检查和翻页。模型仅可在本次获准范围内读取。 |
| 参数补全 | 对方声明支持，且能唯一定位对应的提示或地址模板和参数。按次发送前缀。 |
| 进度 | 仅向能核实归属的本人网页会话报告本轮进度。缺少总量时只显示当前值。 |
| [扩展](https://modelcontextprotocol.io/extensions/overview) | Tasks 和 Skills 仍标为 Beta。长任务须双方协商。Skills 仅提供主人主动开启的静态预览。 |
| 交互与登录 | 支持表单、链接及 OAuth。主动网页登录、粘贴回调和客户端凭据的适用条件见下文。 |
| 模型回复、文件夹、日志 | 默认关闭，分别由 `sampling`、`roots` 和 `log_level` 控制。 |
| 一致性 | 连接层、产品授权和可选场景分开验收，见[对照官方一致性测试](#对照官方一致性测试)。 |

规范在 2026-07-28 把 roots、sampling、日志标成了“不推荐”。仍然有服务器在用，所以栖序接着，不过这三样都要你自己打开。

## 工具：先看后用

- **工具。** 默认 `pin = "ask"`。用 `pa mcp tools 名字` 检查，再用 `pa mcp trust 名字` 确认。仅查看不会写入授权。新服务使用 `--accept-first-listing`（`pin = "auto"`）只会在首次正常使用时接受工具，不会授权目录或启用技能。移除后同名重建需手动重审。来源或定义有变化、旧记录无法证明目标时，在重新确认前暂停使用相关工具。
- **目录。** 只有资源、模板或提示的服务也能单独接入。运行 `pa mcp trust 名字 --catalog`，只确认屏幕列出的种类。同一类后续内容可能变化，确认前请核实目标。单独运行 `trust 名字 --yes` 不会新增目录授权。 升级后如旧记录不能证明原目录范围，请重新审阅。
- **撤销。** `pa mcp revoke-catalog 名字` 不连接服务器。确认后停用模型的目录读取，保留工具和登录。要重新开放需再次确认目录。审阅期间变更或过期时，先重新查看当前清单。移除整个连接会一并清除工具和目录审阅记录。
- **使用范围。** `allow_tools`、`deny_tools` 和 `profiles` 限制模型能看见的工具。只把确实无副作用的工具加入 `read_only`。其余程序调用和网络写入按策略请求确认。外部内容按不可信资料处理。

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

下面的 `notes` 表示已经加入的示例服务器。请换成自己在 `pa mcp list` 看到的名称，目标、参数名和地址以实际清单为准。

```bash
pa mcp info notes
pa mcp resources notes
pa mcp templates notes
pa mcp read notes 'notes://items/one'
pa mcp prompts notes
pa mcp prompt notes summary --arg topic=week
pa mcp complete notes prompt summary topic we
pa mcp complete notes template 'notes://items/{id}' id ""
```

**看懂检查结果。** `resources` 同屏列出资源和地址模板，`templates` 只列模板。两者共用一项服务器声明，各自判断是否有内容。提示模板另列。看到 `unknown` 表示没有协商证据，`unsupported` 表示对方未声明，`not checked` 表示尚未检查，`check failed` 表示检查未得出结论。只有读完末页仍无内容才报空。

**翻页与读取。** 每种清单使用独立游标，遇到空页仍按续页标记继续。每次遍历每类最多 20 页，命令行每类最多收集 60 项，另受显示长度限制。未列尽会提示截断。检查和正式列出可能各发起一次遍历。读取时使用已列出的地址或可验证的简单模板路径，栖序不会自行访问目标字符串中的网址或本机路径。

**补全。** 第一种写法按提示名补全，第二种用原始地址模板。末尾的 `""` 明确发送空前缀，省略参数会报错。只把指定参数和前缀交给这台服务器，前缀最多 256 个字符，请勿填写秘密。最多接收 100 条建议。还有候选时可缩小范围重新询问，不会自动续取、读取候选或执行。

**主动审阅技能。** 在目标 `[[mcp.servers]]` 中单独设 `skills = true`，或添加连接时传 `--skills`。只有本人执行下面的命令才协商技能扩展。服务器须同时声明资源能力和 [Skills 扩展](https://modelcontextprotocol.io/extensions/skills/overview)。两项声明都满足时也不会自动授予助手读取普通资源的权限。

```bash
pa mcp skills notes
pa mcp skill notes weekly-review
```

第一条只显示名称、说明、大小和摘要。第二条重新列出，在同一连接内按名称唯一匹配，由你确认后再取静态 `SKILL.md`。清单有歧义、超限、动态文件、缺少摘要或内容与清单不符时停止。单文件预览上限 64 KiB。预览只显示外部文字，不安装、不执行、不读取附件，也不交给模型。

**长任务与进度。** 模型通过 `mcp_hub` 使用获准的目录动作和 `complete`。有些工具先返回长任务回执，超过 `task_wait_s` 仍未完成时，可用本地引用查原任务。请求取消后要等对端确认。进度达到总量、收到回执和最终完成分别判断。断线后先核对原任务，执行结果不明时不要重发。

**网页上的状态。** 个人空间的实例主人可以查看按权限汇总的 MCP 状态。查看状态不会发起连接、刷新、登录或读取私有清单。进度只带数字，离开会话或失去授权后清除。

## 登录（OAuth）

替你办事的远程服务（工单、邮箱、日历）通常不再给一个密钥让你贴进请求头，而是让人在浏览器里登录一次。栖序支持这种登录（OAuth 2.1，PKCE）。看你的情形，有四种做法：

| 情形 | 做法 |
| --- | --- |
| 你在自己的电脑上，有浏览器 | `pa mcp login 名字`：打开浏览器，登录之后自己回来 |
| 栖序跑在没有浏览器的机器上（Railway 的容器、远程主机） | `pa mcp login 名字 --paste`：打印一个地址，你在任何有浏览器的地方打开、登录，再把浏览器最后停在的地址贴回来 |
| 没有人：agent 自己是服务的一个“客户” | `auth = "client_credentials"`：用提供方发给 agent 的密钥或私钥，自己换令牌，没有登录这一步 |
| 提供方不让客户端自己注册 | 预先注册的客户端：`oauth_client_id`，有密钥的再加 `oauth_client_secret_env` 和 `oauth_issuer` |

```bash
pa mcp add tracker --url https://tracker.example.com/mcp --oauth
pa mcp login tracker           # 打印地址，并在浏览器里打开；登录之后会自己回来
pa mcp login tracker --no-browser   # 只打印地址，你自己打开
pa mcp login tracker --paste   # 没有浏览器的机器：见下面
pa mcp logout tracker          # 忘掉这个登录
```

- **只有 `pa mcp login` 会登录。** 栖序在运行当中建立的连接，从来不会打开浏览器、也不会等你：没有可用的令牌，就停下来，说“请运行 `pa mcp login 名字`”。
- **本地凭据。** 个人登录保存在 `PA_HOME/mcp-auth/名字.json`，权限 0600。只备份数据库不包含它。用 `pa mcp logout 名字` 清除本地授权。若清理未完成，或登录记录与凭据文件不一致，`pa mcp list` 会提示 `cleanup pending`。先检查文件权限，执行 `pa mcp logout 名字` 再重新登录。完成清理前会暂停使用，`pa mcp remove` 会保留该连接配置。退出本地登录后，仍可按需在服务提供方撤销授权。
- **验证与刷新。** 浏览器显示 `Response received` 时可以关闭标签页，回到终端查看结果。只有本次握手携带授权信息并收到有效响应，终端才会报告登录成功。仅有本地记录、公开握手成功、固定现代协议日期跳过发现时，均不足以证明登录有效。看到 `Sign-in not verified` 时，核实服务是否在发现或旧版初始化时要求授权，以及协议设置是否合适。令牌刷新仍受原签发方、登录和权限范围约束。
- **运行当中，提供方结束了这次登录**（比如你在它那边撤销了授权）：正在做的那次调用，告诉模型“要主人重新登录”（`pa mcp login 名字`），不会把它当成服务器写的错误；这一次运行也不会因此被标成读过外面的内容。
- **在别处登录了，不用重启。** 登录是另一个进程做的（比如下面进到容器里的 shell），正在运行的栖序下一次要用这个服务器时，会发现令牌文件变了，马上去连，不等退避结束。
- **注册与范围。** 允许动态注册时由客户端注册。提供方要求预先注册时填写 `oauth_client_id`。需要明确限制权限时设置 `oauth_scopes`，初次授权未配置时按发现结果请求。对已有授权，新的要求受下方确认规则约束。
- **回调地址是 `http://127.0.0.1:33418/callback`**（`[mcp] oauth_port` 改端口）。服务器会记住它注册过的地址，所以端口要一直不变；提供方要你登记重定向地址的，就登记这一个。端口被占了，`login` 会说，并告诉你改哪里。换了端口，之前注册的就作废，下一次登录重新注册。
- 再运行 `pa mcp login 名字` 会检查已有会话，必要时请求重新授权。要换账号，先 `pa mcp logout 名字`。更换登录身份或退出后，旧工具、目录和任务引用需要重新核对。

静态的令牌，仍然可以写成请求头：`headers = { Authorization = "Bearer ${TOKEN}" }`，`TOKEN` 放在 `.env` 里。同一个服务器，`auth` 和 `Authorization` 头只能选一个。

### 登录时要求更多权限

仅当实例主人主动运行 `pa mcp login 名字`，且输入、输出均连接交互终端时，才可确认一次新的授权要求。适用范围是能力发现 `server/discover` 或旧版初始化 `initialize` 中可核实的授权拒绝。正常登录不会为此列出工具。

核对服务名、方法、签发方、原有范围和本次要求。按回车默认拒绝。输入 `y` 或 `yes` 后才可继续授权，并仅允许重发一次同一条只读握手。固定了 `oauth_issuer` 就不能改签发方。已配置 `oauth_scopes` 时不能超出该范围。有路径的签发方只有在完整标识已绑定或与原签发方一致时才可以隐藏路径展示。无法核实、内容不能安全显示、授权已变化或遇到重复挑战时停止。

此确认不授予工具或目录权限。聊天、后台任务、客户端凭据登录均不提供这一确认入口。连接库在受控测试中可以复核其他请求，产品登录命令不会借此重发工具调用。

### 没有浏览器的机器（比如 Railway）

回调地址是这台机器自己的 `127.0.0.1`，一台没有浏览器的机器接不到。`--paste` 绕过这一点：浏览器在你手边的电脑上，回答由你手工带回来。

```bash
railway ssh                        # 进到跑着栖序的容器
pa mcp login tracker --paste       # 打印一个地址，等你贴
```

1. 在你自己的电脑上打开它打印的地址（先看一眼，是不是你要登录的那个服务），登录。
2. 浏览器随后会被送去 `http://127.0.0.1:33418/callback?code=…`。那个页面打不开，没关系，这是预期的：把地址栏里的整行地址复制下来。
3. 在终端粘贴完整回调地址并回车，也可粘贴完整查询串。每次只接收一行，含行尾最多 16 KiB，按 UTF-8 字节计。超限整行拒绝，请勿截短或转发回调内容。

验证成功后，登录信息保存在数据卷的 `mcp-auth/名字.json` 中，权限为 0600。命令最多等待输入 5 分钟。超时或验证失败不会保存这次的新凭据。

要让这条路走得通，容器里的 shell 和正在运行的栖序要用同一个 `PA_HOME`（Railway 上都是挂载的数据卷）。

### 让提供方认出栖序，不用注册

默认，栖序向提供方注册自己（动态注册）。2026-07-28 的规范把动态注册标成不推荐，更推荐**客户端 ID 元数据文档**：栖序的网页在 `/oauth/client-metadata.json` 提供一份很小的说明（名字和回调地址，别的什么也没有），提供方去读，就知道客户端是谁，不用注册。

```toml
[mcp]
client_metadata_url = "https://你的域名/oauth/client-metadata.json"
```

- 要是 https，而且提供方够得着：提供方要从网上取这个文件，所以只在栖序有公网地址时才有用（Railway 上有；只在你电脑上跑，没有；tailnet 里的名字，提供方也够不着）。
- 只有提供方说它支持这种文档（`client_id_metadata_document_supported`）时才用；不支持的，照旧注册。你自己写了 `oauth_client_id` 的，用你的。
- `pa doctor` 检查这个地址，是不是栖序的网页真的在提供的那个。

### 预先注册的客户端，带密钥

提供方不让客户端自己注册，给了你一个客户端 id，常常还有一个密钥：

```toml
[[mcp.servers]]
name = "tracker"
transport = "http"
url = "https://tracker.example.com/mcp"
auth = "oauth"
oauth_client_id = "owner-app"
oauth_client_secret_env = "TRACKER_SECRET"     # .env 里放密钥的变量名，不是密钥本身
oauth_issuer = "https://auth.example.com"      # 这个客户端属于的授权服务器
```

- **密钥只发给它所属的授权服务器**（2026-07-28 的规范要求）。所以有密钥就必须写 `oauth_issuer`：服务器指的授权服务器、或者授权服务器自称的名字，对不上这一个，栖序什么也不发，直接报错。
- **密钥只在环境变量里。** 不写进配置文件，不写进令牌文件，不进日志；`config.toml` 里写成密钥的样子，会被拒绝，错误信息里也不会把你输入的东西再说一遍。
- 提供方要把密钥放在请求体里（不是请求头）的，写 `oauth_auth_method = "client_secret_post"`。
- 配置里写明的客户端，比之前某次自动注册存下的优先。

也可以用命令写（变量名放进 `.env` 的值，命令不问、也不会写进文件）：

```bash
pa mcp add tracker --url https://tracker.example.com/mcp --oauth \
    --oauth-client-id owner-app --oauth-secret-env TRACKER_SECRET --oauth-issuer https://auth.example.com
```

### 没有人：agent 以自己的身份登录

给“服务对服务”用的：提供方发给 agent 一个密钥（或一把私钥），agent 自己换令牌，到期自己再换。没有浏览器，没有人，所以 Railway 上也能用。这是 MCP 的客户端凭据扩展（OAuth `client_credentials`）。

```toml
[[mcp.servers]]
name = "crm"
transport = "http"
url = "https://crm.example.com/mcp"
auth = "client_credentials"
oauth_client_id = "agent-7"
oauth_issuer = "https://auth.example.com"
oauth_client_secret_env = "CRM_SECRET"         # 或者：oauth_private_key_env = "CRM_KEY"
oauth_scopes = ["read"]
```

- 证明自己是谁，有两种：**密钥**（放在请求头里，`oauth_auth_method = "client_secret_post"` 的话放在请求体里），或者**私钥**：用它签一份很短的断言交给授权服务器（`private_key_jwt`）。RSA 和 P-256、P-384、P-521 的 EC 私钥都行，不要带口令。私钥放进 `.env` 时，换行写成 `\n`。
- `oauth_issuer` 必须写，理由同上：密钥和签名只会交给这一个授权服务器；断言的受众也是它。
- `pa mcp login 名字` 在这里只是试一次，告诉你提供方认不认这个凭据，不开浏览器；`--paste`、`--no-browser` 不适用。
- `pa doctor` 会发现读不出来的私钥、没设置的变量，不用等到半夜才知道。

```bash
pa mcp add crm --url https://crm.example.com/mcp --client-credentials \
    --oauth-client-id agent-7 --oauth-issuer https://auth.example.com --oauth-secret-env CRM_SECRET
```

## 设置

0.20 升级不会向现有配置写入 `skills` 或 `context_window`。切回 0.19.0 前，先暂停新提交、核对未决操作，在旧版配置副本中关闭 MCP。移除每个 `[[mcp.servers]]` 中的 `skills` 和 `[model.capabilities]` 中的 `context_window`。即使值为 `false`，旧版也会拒绝未知项。保留独立的 `[skills]`。详见[升级与回退](MULTI_AGENT.md#升级与回退)。

`pa mcp add` 会替你写好，也可以直接改 `config.toml`，改完重启 `pa serve`：

```toml
[mcp]
refresh_s = 300          # 工具清单最长多久问一次
oauth_port = 33418       # 登录时接浏览器回调的本机端口
# client_metadata_url = "https://…/oauth/client-metadata.json"   # 让提供方读客户端说明，不用注册（见上）

[[mcp.servers]]
name = "tracker"                       # 字母、数字、连字符，用在工具名 mcp__tracker__…
transport = "http"                     # "stdio"（默认）| "http" | "sse"
url = "https://tracker.example.com/mcp"
auth = "oauth"                         # "oauth"：人来登录（pa mcp login tracker）；"client_credentials"：agent 以自己的身份登录
# oauth_client_id = "..."              # 提供方发的客户端 id
# oauth_client_secret_env = "..."      # .env 里放客户端密钥的变量名
# oauth_issuer = "https://..."         # 这个客户端属于的授权服务器；有密钥或私钥就必须写
# oauth_auth_method = "client_secret_basic"   # 或 "client_secret_post"
# oauth_private_key_env = "..."        # 只用于 client_credentials：.env 里放 PEM 私钥的变量名
# oauth_scopes = ["read"]
enabled = true                         # false：留着设置，但不连
read_only = ["get_*", "list_*"]        # 这些工具只看，直接放行
trust_annotations = false              # true：相信服务器自己标的“只读”
allow_tools = []                       # 写了，就只提供这些
deny_tools = []                        # 这些不提供
pin = "ask"                            # 默认先审阅。auto 仅限首次自动接入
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
resources = true                       # 允许检查资源、地址模板和提示，仍须授权
skills = false                         # 本人显式查看技能元数据或审阅 SKILL.md
tasks = true                           # 须客户端和服务端共同声明
task_wait_s = 120                      # 最长等待时间，单位为秒
listen = true                          # 让它在清单变了的时候告诉我们
protocol = "auto"                      # "legacy"：只用旧的握手；写日期：固定那一版
```

stdio 的服务器用 `command`、`args`、`env`、`cwd` 代替 `url`、`headers`、`auth`（两边的字段不能混着写，写错了会说明）。`${NAME}` 从 `.env` 取值；`env`、`headers`、`args`、`url` 里不能写死像密钥的东西。纯 `http://` 只允许本机。

## 它不做什么

- **服务器没有沙箱。** 它们以你的权限运行，只带你列出的环境变量（加 `HOME`、`PATH`、`USER`、`LOGNAME`、`SHELL`、`TERM`）。沙箱是给模型写的命令用的，不是给你选择运行的程序用的。只接你信得过的。
- **一个起不来、或不再回答的服务器，只损失它自己的工具**，给模型一条说明，不会让整次运行失败。每个服务器各自退避重连（从 `retry_s` 起，最长十分钟）。
- **执行结果不明时先核对。** 工具调用发出后，协议头不一致、登录挑战或重定向都可能导致调用停止。对端可能已经执行。先查原任务或回执，勿凭一次报错重新提交。
- 尚未接入单项资源订阅、Events、MCP Apps 或远程技能安装。Skills 只支持上面的只读子集。
- 登录未接入企业托管授权、DPoP 和工作负载身份。请根据服务提供方的要求选择可用的登录方式。

## 对照官方一致性测试

[官方客户端一致性测试](https://github.com/modelcontextprotocol/conformance/releases/tag/v0.2.0) 检查连接层与模拟服务器之间的协议交互。产品另测工具审阅、授权撤销、会话隔离、命令行和进度。这些测试各自有覆盖范围。

0.15 发布记录中的 32/32 来自旧版套件。0.20 按[正式修订的场景清单](https://github.com/modelcontextprotocol/conformance/blob/v0.2.0/requirements/2026-07-28.yaml)区分必测、可选和旧握手场景。以每个场景的协议断言和客户端正常退出共同判断。可选扩展未覆盖的部分保留为未验证。

本地可单独跑 `tests/test_cli_mcp.py`、`tests/test_v4_local_mcp.py` 和 `tests/test_v4_local_login.py`。其中登录测试通过 SDK 与内存 HTTP 对端检查两种握手中的权限变更，模拟终端输入和粘贴回调。未使用真实账号、系统浏览器或回调端口。完整协议套件须按照 [conformance 脚本](../scripts/conformance.sh) 的运行条件单独执行。

<details>
<summary>复验客户端套件 0.2.0 的环境、命令与判定方法</summary>

**以下系统限制只用于复验。** 栖序的产品部署不受此 macOS 版本限制。

1. 使用非 root 用户、arm64 macOS（Darwin 内核 `27.3.0`），备好系统的 `sandbox-exec`、`lsof` 和 Node.js `22.14.0`。脚本默认从 PATH 找 `node`，可用 `CONFORMANCE_NODE` 指定可执行文件。
2. 用 CPython 3.13 虚拟环境（参考版本 `3.13.18`），按项目锁文件预装依赖。`CONFORMANCE_PYTHON` 默认为 `.venv/bin/python`，需指向基础解释器的 `bin/python3.13`。预检要求 `mcp`、`mcp-types` 均为 `2.4.1`，`httpx2`、`httpcore2` 均为 `2.16.0`，`openai-agents` 为 `0.24.0`。
3. 将已审核的 `@modelcontextprotocol/conformance@0.2.0` 正式 npm 包解到独立目录。保留原包全部文件，在 `package.json` 旁放入[同标签的原始锁文件](https://github.com/modelcontextprotocol/conformance/blob/v0.2.0/package-lock.json)。在此目录用 npm `10.9.2` 和已核对来源与完整性的离线缓存执行 `npm ci --offline --omit=dev --ignore-scripts --no-bin-links --engine-strict --no-audit --no-fund`，仅安装生产依赖。缓存放在目录外。
4. 保留 `package-lock.json` 和 `node_modules/.package-lock.json`，将整棵树设为只读。根目录和子目录权限均为 `0500`，普通文件均为 `0400`，共 4,171 个文件，不含链接或特殊文件。复验脚本不会下载或安装依赖。

[监督脚本](../scripts/conformance_supervisor.py) 会核对以下 SHA-256。目录摘要按 `verify_tree` 的相对路径、文件摘要和权限计算。任一项不匹配时停止，先核对环境和备料。

| 输入 | SHA-256 |
| --- | --- |
| Node 可执行文件 | `c583851fc85e4618b2374cda13399d59d373ad7cebfc4b55160820b88dcce67b` |
| 系统 `sandbox-exec` | `a78da0a30c6bf4dba6f1e21b5b25fbeaf2ec66b3e359acefd4a5f41eb57be6b5` |
| 完整只读树 | `e83d16c98facced603a0ddd794db9ac6c8ddbfc5e45c15c91015f102e680624e` |

**先做无监听预检。** 从项目根目录运行。将示例路径换成含 `dist/index.js` 的只读树的绝对路径，不经过符号链接。沙箱路径只用英文字母、数字、空格和 `/._-`。`--check` 核对输入、导入和语法，不运行协议场景。

```sh
export CONFORMANCE_DIR="/path/to/conformance-0.2.0"
scripts/conformance.sh --check
```

**允许隔离回环后再选一条。** 脚本逐场景启动临时进程，只开放本机 IPv4 回环，用合成数据分别核对 `2026-07-28` 和 `2025-11-25`。`--include-extras` 包含全部必测，并为每个日期另测无需签名的 `auth/client-credentials-basic` 和 `json-schema-2020-12-preservation`。

```sh
scripts/conformance.sh                   # 两个日期的必测
scripts/conformance.sh --include-extras  # 必测及每个日期的两个附加场景
```

**可选的合成签名。** 另需 `cryptography==50.0.2` 和 `PyJWT==2.15.1`。仅 `auth/client-credentials-jwt` 可用 `--ephemeral-key`，每次显式指定一个日期，不可与 `--include-extras` 合用。加上 `--check` 可先做无监听的签名环境预检。正式运行时，套件临时生成 ES256 测试密钥，经匿名管道传给客户端。不要提供真实凭据。复验旧版时将日期换为 `2025-11-25` 单独运行。

```sh
scripts/conformance.sh --scenario auth/client-credentials-jwt --spec-version 2026-07-28 --ephemeral-key
```

按日期查看汇总，必测与附加项分开记录。完整必测要求脚本退出码为 0、`source_matches_workspace` 为真、`failed` 和 `not_run` 均为 0。单项成功不能代替整轮。企业托管授权（`auth/enterprise-managed-authorization`）、工作负载身份联合（`auth/wif-jwt-bearer`，WIF）、`auth/dpop` 和 `auth/dpop-nonce` 暂不支持。

</details>

## 出了问题

| 看到 | 怎么办 |
| --- | --- |
| `Sign in first: pa mcp login 名字` | 这个服务器要登录，运行那条命令 |
| 登录说端口不空闲 | 别的程序占了 33418；在 `[mcp]` 里写另一个 `oauth_port`，并在提供方那里登记新的回调地址 |
| 在 Railway 上要登录 | `railway ssh` 进容器，运行 `pa mcp login 名字 --paste`；或者让提供方给 agent 一个客户端凭据，用 `auth = "client_credentials"` |
| `MY_SECRET is not set` | 变量没放进 `.env`（`pa doctor` 会指出是哪一个） |
| 授权服务器与登记值不一致 | 停止登录，核对提供方文档和 `oauth_issuer`。客户端密钥绑定指定的授权服务器。 |
| `review_required` 或 `stale` | 先核实原操作是否已经生效，再检查当前权限、连接来源和工具定义。 |
| 只看到工具，无法读取目录 | 查看 `pa mcp info 名字` 的分项结果和 `pa mcp list` 的授权。助手需要单独的目录审阅，`--accept-first-listing` 不包含这项权限。 |
| 提供方说 `invalid_client` | 密钥或私钥不对、放的方式不对（试试 `oauth_auth_method = "client_secret_post"`）、或客户端 id 写错了 |
| 提供方说回调地址不对 | 登记 `http://127.0.0.1:33418/callback`（端口以你设置的为准） |
| 服务器连上了，却一个工具也没有 | 先看 `pa mcp info 名字`。纯目录用 `pa mcp trust 名字 --catalog`。工具待审时用 `pa mcp tools 名字` 查看，再单独确认。 |
| 一个问题没有到你这里 | 定时任务和 webhook 的运行，不会问；在聊天里或 `pa chat` 里叫它做，才会问你 |
| 想知道服务器会什么 | 用 `pa mcp info 名字` 主动核实。连接错误只给出本地分类，避免把原始错误、输入或进程输出带到终端。 |
| 服务器改了描述 | 工具被扣下，等 `pa mcp trust 名字` 再看一眼 |
