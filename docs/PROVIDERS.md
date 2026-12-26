# 模型、语音和搜索服务

agent 跑在你自己的电脑上。有三样东西会发到你选的服务：模型、语音转文字，和托管的联网搜索。这份指南讲怎么配这三样，以及它们还共用哪些设置。

## 已经有能用的配置怎么办

除非你加了新的设置，否则什么都不会变：

- 文本模型的地址，来自 `[model] base_url`；没设的话，用 `OPENAI_BASE_URL`；再没有，就用 OpenAI 的默认地址。
- 密钥来自 `OPENAI_API_KEY`。
- 语音转文字，用和文本模型相同的地址和密钥。它的模型名，仍然来自 `[media] transcribe_model`。
- `model.main`、`model.fast` 和 `context.model`，只是在同一个地址上选模型名，不会换成别的服务商。

有两项检查，比以前更严：

- 如果你自己写了 OpenAI 官方的地址，现在必须有密钥。
- 托管搜索，不再提供给每一个只是实现了 Responses API 的服务器。

## 选择模型的密钥

`api_key_env` 是环境变量的**名字**，绝不是密钥本身：

```toml
[model]
base_url = "https://gateway.example/v1"
api_key_env = "MODEL_GATEWAY_KEY"
api = "responses"
main = "your-main-model"
fast = "your-fast-model"
```

把 `MODEL_GATEWAY_KEY` 放进 agent 自己的 `.env` 文件，或者进程的环境变量里。如果你指定了自定义的变量名，但它没设，就是错误：agent 绝不会悄悄退回去用 `OPENAI_API_KEY`。`pa doctor`、`pa service install` 和 `pa eval run --live`，找密钥的办法都一样。

为了兼容，用默认密钥名的自定义地址，可以不带密钥运行。这时 agent 发送的是 `not-needed`，本地服务器可以不理它。如果你的本地服务器不需要登录，但你又有云端的密钥，就给本地服务器单独起一个变量，值随便填。这样，不相干的云端密钥，不会跟着请求发给它。

密钥名只能用大写字母、数字和下划线，最长 64 个字符，不能以数字开头。密钥属于 agent 的 `.env`，`pa service install --pass-env` 会拒绝传这些变量。

## 本地文本模型，加单独的语音服务

```toml
[model]
base_url = "http://127.0.0.1:8000/v1"
api = "chat_completions"
api_key_env = "LOCAL_MODEL_AUTH"
main = "your-local-model"
fast = "your-local-model"

[media]
voice = true
transcribe_base_url = "https://api.openai.com/v1"
transcribe_api_key_env = "OPENAI_API_KEY"
transcribe_model = "gpt-transcribe"
```

agent 自己的 `.env` 里：

```dotenv
# 只有本地服务器不需要认证的时候，才能填个假值。
LOCAL_MODEL_AUTH=not-needed
OPENAI_API_KEY=put-your-speech-service-key-here
```

把模型名和地址，换成你的服务真正提供的。上面的语音模型，是本项目的默认值，不代表每个账号或兼容服务都有它。

语音设置怎么组合：

- `transcribe_base_url` 优先于模型的地址，也优先于 `OPENAI_BASE_URL`。
- `transcribe_api_key_env` 单独覆盖模型的密钥名。
- 没写的设置，继承对应的模型设置，所以已有的安装照常工作。
- 两个服务商不一样的时候，**两项**覆盖都要写，这样两者的对应关系才一目了然。

兼容 OpenAI 的语音服务，必须实现 `POST /audio/transcriptions`，并返回转写出来的 `text`。把文本模型指向一台新服务器，并不会让这台服务器有语音识别。`pa doctor` 会报告语音走哪条路、缺不缺密钥，但不会发送音频。

## 主模型的上下文窗口

从 0.20 起，可以在 `[model.capabilities]` 中用 `context_window` 指定主模型在当前端点可用的总令牌数。只填已核实的正整数。不确定时留空，程序不会按模型名称猜测上限。已有配置升级时不会自动补写这个值。

运行器在发送前估算指令、工具定义、对话、工具结果和预留输出的总量。必要时只缩短可以回读的旧工具结果。超过已设窗口仍放不下时，需要缩短输入或新开对话。摘要触发阈值与服务提供方的总窗口是两个独立设置。详见[运行预算](memory-and-context-recovery.md#上下文限制和用量)。

0.19.0 不识别 `context_window`。准备降级时只从旧版的配置副本移除此项，保留原有的 `hosted_web_search`。MCP 的独立检查见[升级与回退](MULTI_AGENT.md#升级与回退)。

## 告诉它托管搜索能不能用

托管搜索，要模型端点和工具设置都允许才行：

```toml
[model]
base_url = "https://gateway.example/v1"
api_key_env = "MODEL_GATEWAY_KEY"
api = "responses"

[model.capabilities]
hosted_web_search = true

[tools]
web_search = "auto"
```

| `model.capabilities.hosted_web_search` | 效果 |
| --- | --- |
| 没设 | 只对 OpenAI 官方的 `https://api.openai.com/v1` 自动打开，默认配置也算在内。 |
| `true` | 你是在告诉 agent：这个兼容 Responses 的服务，支持托管的 `web_search` 工具。agent 不会去测。 |
| `false` | 这个端点永远不提供托管搜索。 |

自动判断看的是最终地址，包括 `OPENAI_BASE_URL`。长得像的域名、别的端口、随便什么网关路径，都不算 OpenAI。Chat Completions 永远拿不到这个工具，它只存在于 Responses API 里，就算你把这项能力设成 `true`，也一样。

平时的限制，照样有效。`tools.web_search = "off"`、`deny` 规则和这次 run 的工具画像（profile），都能让搜索消失。`cached` 仍然会去查服务商的搜索索引，不是你本机上的离线缓存。`web_fetch` 和 `http_request` 是另外两个本地的 HTTP 客户端，托管搜索用不了的时候，它们照样开着。想加别的搜索服务，用 MCP 服务器，或者 Python 工具插件。现在还没有通用的 `SearchProvider` 注册表。

## 提示缓存：什么时候分层

OpenAI 的提示缓存，只读“开头一字不差”的部分，从第一个变了的字起，后面的一切都要重付。每次请求的开头是：工具、规则（固定的指令）、agent 自己的笔记（记忆索引和任务索引），然后才是对话。agent 每记一笔，笔记就变了，所以以前的做法是：每记一笔，下一次请求连规则、工具和整段对话一起重付。

现在开头被切成两层，各有各的保留时间：规则层（工具 + 固定的指令）默认保留 12 小时，笔记层保留 30 分钟。记一笔，只重付笔记层，几百个 token。第二天早上来的第一条消息，规则层也还在。实测的数字，在[提示词缓存：在真实 API 上量出来的结果](research/prompt-cache-calibration.md)里。

只有认得“缓存断点”的端点，才能这样做，所以默认（`cache_layout = "auto"`）是：

| 端点和型号 | 怎么发 |
| --- | --- |
| OpenAI 官方的 Responses API，`gpt-5.6` 及以后的型号 | 分层 |
| `gpt-5.5`、`gpt-5.4` 这些更早的型号（它们会拒绝断点） | 一整块指令，和以前一样 |
| `base_url` 指向的兼容服务，Chat Completions | 一整块指令，和以前一样 |

```toml
[model]
cache_layout = "auto"        # auto（默认）| layered | classic
cache_ttl = "12h"            # 规则层保留多久：12h（默认）或 30m

[memory]
freeze_view = true           # 一段对话里，笔记层保持开始时的样子（默认）
```

- `classic`：永远是一整块指令，任何端点都认。
- `layered`：永远分层。只给你确知懂 `prompt_cache_breakpoint` 的兼容端点用；不确定，就别设。
- 一个型号万一拒绝了断点（HTTP 400），这一次自动退回一整块指令重发，并在这个进程里记住，不再问第二次。
- `cache_ttl`：12 小时的写入价是 30 分钟的两倍，读取价一样。12 小时里有两次对话（每次都隔了半小时以上），大致打平；三次以上，更省。一个会被定时任务叫醒的 agent，一天远不止三次；一天只说一两句话、又没有定时任务的，设成 `30m`。
- `freeze_view`：一段对话里，agent 看到的笔记（记忆索引、未完成的任务），是对话开始时的样子；中途变了什么，在下一条消息里用一行告诉它，而不是改掉开头——开头一改，整段对话都要重付。对话被摘要、安静了半小时以上，或者过了 6 小时，才重新取一份。设成 `false`，每次都显示最新的，简单些，代价是每记一笔，整段对话重付一次。
- `prompt_cache_retention`：这是更早的做法。在量过的 `gpt-6.1-sol` 上，`in_memory` 直接被拒绝（HTTP 400），`24h` 什么也不改，写入记录里仍然是 30 分钟；所以分层的请求不再发它，只有没分层、又设了它的请求才会发。在更早的型号和兼容端点上有没有用，没有量过，设之前自己确认。

`uv run pa cache report` 看这些省了多少、哪里没读到；`uv run pa doctor` 里有一行，说明现在是分层还是一整块，以及为什么。

## Fast 模式：谁用，谁不用

默认的模型是 `gpt-6.2-sol`，推理强度 `high`，并且开着 OpenAI 的 Fast 模式（API 里是 `service_tier = "priority"`，响应里回显 `fast`）：回得更快，每一类 token 的价钱都是标准档的两倍。

```toml
[model]
service_tier = "fast"        # fast（默认）| default（标准档，不发这个参数）
```

- 只有和你的对话用它：`full` 那一类运行，对批准卡片的回答也算。定时任务、webhook、夜里的整理都按标准价，那些运行没人在等，快没有用。派给 Codex 的任务另算，见 [CLOUD_AGENTS](CLOUD_AGENTS.md)。
- 界线按“哪一类运行”划，不看当时有没有人在等，因为**缓存是按档分开的**：在 Fast 上写下的前缀，标准档读不到，反过来也一样（实测，见[研究笔记](research/prompt-cache-calibration.md)）。同一类运行固定在一档，缓存才留得住；你中途改了这个设置，改完的第一次请求会整份重写一次，`pa cache report` 里记为 `tier`。
- 只发给 OpenAI 官方的端点；`base_url` 指向兼容服务时，不带这个参数。`model.fast` 管的那些辅助小任务（摘要、守卫），永远是标准价。
- 账本的 `tier` 列记的是请求时要的档，费用按两倍算；`pa cache report` 会说 Fast 模式多花了多少。OpenAI 的说明（2026-11-29 查阅）里，流量涨得太快时，部分 Fast 请求会被降成标准速度、按标准价收费，响应里的档变成 `default`。记账不核对响应里报的档，碰到这种情况，账本会略高估；这种降档，我们没有碰到过。
- 想省钱，设成 `default`，所有运行都是标准价，其余不变。
- `gpt-6.2-sol` 还有更快的一档 Ultrafast（`service_tier = "ultrafast"`）：价钱是标准档的 3 倍（2027 年 2 月 28 日以前的促销价，3 月 1 日起是 6 倍），限额和 Standard、Fast 分开，OpenAI 建议配合 WebSocket 使用，否则网络开销会吃掉一部分速度。这一版没有接。
- 配置文件里已经写了 `main = "..."` 的，不会被改；要换到 `gpt-6.2-sol`，自己改这一行。

## 数据、费用和兼容性

- 模型端点会收到一次请求需要的东西：指令、历史、记住的上下文，和工具结果。当前上下文里的图片，随请求一起上传。
- 语音转写，会把音频字节发给你选的语音端点。转写出来的文字，再进入和模型的对话。在本地用 `ffmpeg` 转换音频，并不会让转写变成本地的。
- `store = false` 要求用无状态的 Responses 处理方式，SDK 的追踪是关的。
- 主模型和快速模型，仍然共用一套服务商设置。模型故障切换、按服务商分别定价，以及在服务商之间搬检查点，都不在范围内。如果一个模型的价格未知，agent 沿用 `pa doctor` 里说明的保守估价。所以，一个免费的本地模型，也可能用光 agent 估算出来的预算。
- 你选的端点，必须支持工具、历史回放、推理参数、图片，以及 Guardian（`auto` 模式的审阅模型）的结构化输出。`pa doctor --live` 会发两次要花钱的模型请求，来试工具和回放。
- 网页上的交互聊天，可以请求答案的流式预览。如果你的兼容端点只会返回完整的响应，就设 `[web] stream_responses = false`。最终答案仍然走可靠的投递路径。

如果你的语音服务用别的协议，就实现公开的 `Transcriber` 接口（`async transcribe(data, *, mime, name) -> str`），再用 `build_app(transcriber=...)` 传进去。如果你再加一个 `async aclose()`，服务停止的时候会调用它。这是代码层面的接入点；还不能安装一个语音服务，再在设置里选它。
