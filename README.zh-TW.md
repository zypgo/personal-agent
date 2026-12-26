<p align="center">
  <img src="src/personal_agent/channels/web/static/icon.svg" alt="栖序標誌" width="96" height="96">
</p>

<h1 align="center">栖序 · Qixu</h1>

<p align="center">
  <strong>自己部署的個人 AI 助理。</strong><br>
  它記得你交代過的事，能查資料、設提醒、跑任務。<br>
  遇到該由你拿主意的事，會先問你。
</p>

<p align="center">
  <a href="README.md">English</a> ·
  <a href="README.zh-CN.md">简体中文</a> ·
  <b>繁體中文</b> ·
  <a href="README.ja.md">日本語</a>
</p>

<p align="center">
  <img alt="版本 0.20.0" src="https://img.shields.io/badge/version-0.20.0-4549da">
  <img alt="Python 3.11 以上" src="https://img.shields.io/badge/python-3.11%2B-4549da">
  <img alt="MIT 授權" src="https://img.shields.io/badge/license-MIT-4549da">
  <img alt="自己部署" src="https://img.shields.io/badge/self--hosted-yes-4549da">
</p>

<p align="center">
  <a href="https://github.com/zypgo/personal-agent/releases/download/product-film-v2/Qixu_Product_Film_1080p.mp4">
    <img src="docs/assets/qixu-product-film.png" alt="觀看栖序產品宣傳片：手機派工、AI 接力、持續跟進" width="860">
  </a>
</p>

<p align="center">
  <a href="https://github.com/zypgo/personal-agent/releases/download/product-film-v2/Qixu_Product_Film_1080p.mp4"><strong>▶ 80 秒，認識栖序 · 觀看 / 下載</strong></a><br>
  1:20 · 1080p · 中文旁白與字幕
</p>

<p align="center">
  <img src="docs/assets/qixu-desktop.png" alt="桌面瀏覽器裡的栖序：對話在中間，任務面板固定在右側" width="860">
</p>

<p align="center">
  <img src="docs/assets/qixu-phone-chat.png" alt="手機上的栖序：對話，以及一張等你決定的卡片" width="250">
  &nbsp;&nbsp;&nbsp;
  <img src="docs/assets/qixu-phone-tasks.png" alt="手機上的栖序，深色外觀：任務分頁" width="250">
</p>

> **關於語言。** 目前網頁介面和助理內建的措辭是中文（簡體），`docs/` 裡的專題文件也只有簡體中文版。助理會用你寫給它的語言回答。看完這份 README，就能把栖序跑起來。

## 它是什麼

栖序是一個自己部署的個人 AI 助理，命令列叫 `pa`。你告訴它想完成什麼，它會挑合適的工具去辦，也能查閱你授權的資料，還可以請你接入的其他 AI（Grok、Muse、Codex、Cursor，或你自己的）一起做，再把結果帶回同一個對話裡。

需要你決定的事，會在對話裡變成一張卡片，等你點頭。事情做到哪了、卡在哪、結果是什麼，都會回到同一個對話裡。

主要給一個人用，也可以和幾位信得過的人一起做專案。打開就是聊天，選單裡有任務、知識庫、助理、專案、裝置幾個頁面，用的是同一份資料。

專案名稱、`personal_agent` 套件、`~/.personal-agent` 資料目錄和 `PA_*` 環境變數沿用原來的名字，舊的部署不用改。

## 試試這樣說

| 你說 | 它會怎麼做 |
| --- | --- |
| 「今天有什麼要我確認的？」 | 查看目前空間裡的任務和待辦，列出要你確認的計畫、要你回答的問題和等你驗收的成果。 |
| 「每個工作日早上八點，整理一份我關注的產業簡報。」 | 建立一個排程任務，時間到了自動執行，並依你設定的方式通知你。它會參考記住的你的偏好。 |
| 「把這段資料整理進旅行計畫。」 | 先找到知識庫裡已有的筆記，準備好修改內容，再存進去。每一筆都有歷史，隨時可以復原。 |
| 「記一下：預算每月五號提交。」「上次預算那件事是怎麼定的？」 | 值得留下的，寫成一兩句，加進知識庫裡已有的筆記；你問起來，它先翻知識庫再回答，不憑印象。 |
| 「那個調查做得怎麼樣了？」 | 它知道交給各個助理的每個任務做到哪了、哪些在等你，直接告訴你。只在需要你拿主意、結果交回來、沒做成的時候主動說，等你的事最多提醒兩次。 |
| 「讓 Grok 先調查，再讓 Muse 整理成報告。」 | 看有哪些 Agent 可以用，擬好每一步的目標、素材和驗收標準。你確認計畫後，依先後順序分頭去做。 |
| 「用 Swarm，讓『資料查核』核對出處，『獨立複查』找反例，我來彙整。」 | 在輸入框旁指定一位助手或選 [Swarm](docs/CLOUD_AGENTS.md#swarm)。你核准計畫後，兩位助手可以同步進行，各自交回成果供你驗收。 |
| 「幫我接入另一台電腦。」 | 給你一張接入卡片，在裡面選是哪台電腦。 |
| 「停掉這個任務，告訴我停下來沒有。」 | 先送出停止請求，再確認對方真的停了。「已請求停止」和「確實停了」分開顯示。 |

## 打開就是聊天

| 頁面 | 用來做什麼 |
| --- | --- |
| **對話** | 開啟後就能提問、指定助手或安排 Swarm 分工。需要你決定的事會顯示在對話中。 |
| **任務** | 依任務或助手搜尋，追蹤進度，查看檔案和成果。助手任務預設在結束 24 小時後自動收起。 |
| **知識庫** | 在[目前空間的知識庫](docs/KNOWLEDGE_BASE.md)搜尋、編輯筆記，查看歷史版本。服務擁有者也能在個人空間選擇 Obsidian 來源。 |
| **助手與連線** | 依名稱或連線編號搜尋，點「交辦」開啟草稿。可以管理 Grok、Muse、Codex、Cursor 和自建助理的接單方式。 |
| **專案與成員** | 建立專案、邀請成員、設定權限。 |
| **裝置與帳號** | 管理執行任務的電腦、已登入的裝置、聊天帳號和復原方式。 |

按 **⌘K** 或 **Ctrl+K** 開啟「搜尋指令」，在手機上也能從選單開啟。這裡只列出目前頁面可用的操作。換頁後仍在原本的空間，舊的 `/workspace` 網址仍可使用。

**追蹤任務。** 在對話右側開啟任務面板，窄螢幕則點「任務」分頁。等你處理的事排在前面。點開一項就能核對計畫、回答問題或驗收成果。Swarm 會分別顯示已交回和已驗收的進度。

知識庫、任務、連線這些事，都可以先在聊天裡說。

## 想做得輕

你把想完成的事說一遍，栖序記下來，之後在聊天裡一點一點補齊，到該做的時候去做，做完用一句話告訴你。

- **自己選擇把哪些記憶帶進對話。** 在「知識庫 → 記憶」儲存或修正[個人記憶](docs/memory-and-context-recovery.md)。自動查找預設關閉。開啟後，符合的片段會隨訊息傳給對話模型。你可以單次略過，也能查看這次帶入了哪些記憶。
- **該出現時才出現。** 要你決定的事才變成卡片。時間到的提醒就是那件事本身，一兩句話，附上當下用得上的細節。
- **做完只說一句。** 電腦上的任務結束了，會告訴你結果和去哪裡看，不會貼一整屏日誌。
- **像人一樣說話。** 一則訊息一個重點，先給答案；能直接做的先做完再說；要問就只問一個。在 Telegram 和釘釘上，幾句話的回覆會分成幾則，隔一會兒送出（`[chat] bubbles`）。
- **介面不搶戲。** 只有一個強調色，靠底色深淺分層，最多一條細線；字只有三種粗細；動態效果很小，系統開了「減少動態效果」就全部關掉。

## 整體結構

```mermaid
flowchart TB
    CHAT["聊天：你說話、點卡片"] --> AGENT["助理：弄清楚你要什麼，負責跟進"]
    AGENT <--> MEMORY["你的偏好、記憶和知識庫"]
    AGENT --> TOOLS["工具：查詢、準備操作"]
    TOOLS --> BUSINESS["業務功能和權限檢查"]
    TOOLS --> CARDS["要你決定的卡片：計畫、問題、成果"]
    CHAT -->|"你點頭或拒絕"| CARDS
    CARDS --> BUSINESS
    PANEL["對話旁的任務面板；選單裡的知識庫、連線、帳號頁面"] --> BUSINESS
    BUSINESS --> EXECUTION["內建工具 / 你自己的電腦 / 外部 Agent"]
    EXECUTION --> RESULTS["進度、回覆、檔案"]
    RESULTS --> CHAT
```

**開始之前**：你需要自己部署，並設定好要用的模型服務、聊天管道和 Agent 帳號。Grok 要自動被叫醒，得設定一個 Routine；Muse 能不能自動觸發，要看你的帳號有什麼功能。網頁開著時內容即時更新；頁面關著時想收到主動通知，要設定 Telegram 或釘釘。需要你操作的卡片，在網頁的「對話」裡處理。

## 用到了什麼

它可以跑在你自己的主機上，也可以跑在你已有的 Railway 服務上；寫程式這類任務，交給你自己的電腦去做。

- **模型**：預設用 OpenAI。也能接相容的介面，可以自訂金鑰的環境變數名稱，語音轉文字可以另外設定一個服務。連網搜尋依各服務商的支援情況開啟。
- **Agent 引擎**：[OpenAI Agents SDK](https://github.com/openai/openai-agents-python)，放在 `harness/` 這一層後面。
- **設計思路**：參考 Anthropic 近期關於常駐 Agent（always-on）、Agent 自動化（agent automations）、Agent 記憶（agent memory）、Managed Agents 和可信 Agent（trustworthy agents）的文章。落成五樣基礎件：事件收件匣、計時器、記憶、權限、寄件匣。大腦（決策）、雙手（動手執行）、工作階段（紀錄）三者分開。
- **可以擴充**：MCP 伺服器、Agent Skills、管道轉接器、沙盒後端、模型介面。

## 快速開始

```bash
uv sync
uv run pa init                # 建立 ~/.personal-agent：設定、資料庫、記憶範本和一個空的 .env
# 用編輯器把 OPENAI_API_KEY=sk-... 填進 ~/.personal-agent/.env
uv run pa doctor              # 檢查環境；加 --live 會真的呼叫兩次模型（幾美分）
uv run pa chat                # 開始聊天；/help 看指令，Ctrl-D 離開
uv run pa ask "你好"           # 只問一句
uv run pa prefs edit          # 寫下你的長期規則；agent 每次執行都會讀，但它自己改不了
uv run pa status              # 背景有沒有在跑、佇列、排程任務、待核准、今天花了多少
```

想先試用、又不想動你的家目錄：`PA_HOME=./.pa-home uv run pa init`（`.pa-home/` 已被 git 忽略）。

然後在瀏覽器或手機上打開：

```bash
uv run pa serve               # 前景常駐，Ctrl-C 結束：網頁、排程任務、管道都在裡面
uv run pa web open            # 直接在這台電腦上打開，並自動配對
uv run pa web connect --via tailscale   # 設好私有 HTTPS，並印出一次性的配對 QR Code，給手機掃
```

## 接上你要用的東西

| 想做什麼 | 看哪裡 |
| --- | --- |
| 用手機或任何瀏覽器聊（PWA，不需要公開網址） | [手機和瀏覽器連線](docs/MOBILE.md) |
| 用 Telegram 聊，文字、語音、圖片都行 | [命令列常用功能](docs/CLI.md) |
| 用釘釘聊（Stream 長連線，不需要公開的回呼網址） | [釘釘](docs/DINGTALK.md) |
| 讓 GitHub、CI 或腳本叫醒它（帶簽章的 Webhook） | [命令列常用功能](docs/CLI.md) |
| 讓你的 Mac 替網頁派來的任務跑 Codex 或 Cursor | [Grok / Muse 與 Codex / Cursor Host](docs/CLOUD_AGENTS.md) |
| 把工作交給 Grok 或 Muse | [多 Agent 協作](docs/MULTI_AGENT.md) · [Grok Bot 設定指南](docs/GROK_BOT_SETUP.md) |
| 和幾個人一起做專案 | [個人與小團隊協作](docs/COLLABORATION.md) |
| 在 macOS 上讓它一直在背景跑，或部署出去 | [命令列常用功能](docs/CLI.md) · [部署到 Railway](docs/RAILWAY.md) |

栖序派給 Codex 的任務，使用 `gpt-6.2-sol`、推理強度 `high`、Fast 模式，而且只在栖序派工作的時候這樣；你自己開啟的 Codex 維持原樣。

## 文件

下面的文件目前只有簡體中文版。

**日常使用**
- [使用指南](docs/PERSONAL_AGENT.md)：打開後怎麼用，卡片怎麼處理。
- [命令列常用功能](docs/CLI.md)：背景執行、技能和 MCP、Telegram、網頁、Webhook、記憶和做夢、知識庫、launchd、評測、資料庫大小。
- [知識庫：和 Obsidian 一起用](docs/KNOWLEDGE_BASE.md)：多個助理共用一個資料夾的筆記。
- [在 Railway 或桌面使用 Obsidian](docs/OBSIDIAN.md)。Railway 可直接使用持久儲存空間裡的 Markdown 筆記，也能按需存取遠端授權的共用子目錄。遠端預設未設定，連接後預設唯讀。兩個來源不會自動同步。桌面仍可使用官方 CLI。
- [連接 MCP 伺服器](docs/MCP.md)，依 2026-07-28 版協定分別審閱工具及目錄權限，使用 OAuth 登入，在命令列要求參數補全或視需要預覽技能。
- [手機和瀏覽器連線](docs/MOBILE.md)：區域網路、Tailscale、配對和排錯。
- [釘釘](docs/DINGTALK.md) · [模型、語音和搜尋服務](docs/PROVIDERS.md) · [把檔案傳給你](docs/ARTIFACTS.md)

**協作和執行**
- [個人與小團隊協作](docs/COLLABORATION.md)
- [多 Agent 協作](docs/MULTI_AGENT.md) · [Grok / Muse 與 Codex / Cursor 接入](docs/CLOUD_AGENTS.md) · [Grok Bot 設定指南](docs/GROK_BOT_SETUP.md) · [Muse 範例](examples/muse/README.md)
- [自己的電腦（節點和 Runner）](docs/NODES.md) · [在你自己的電腦上執行任務](docs/EXECUTION.md)

**部署和維護**
- [部署到 Railway](docs/RAILWAY.md)
- [可靠性與手機存取](docs/RELIABILITY.md) · [當機之後，什麼還在](docs/RECOVERY.md) · [記憶和上下文的復原](docs/memory-and-context-recovery.md)
- [開源元件、備份與升級](docs/OPEN_SOURCE_ADAPTERS.md)

**設計和調查**
- [架構設計](docs/ARCHITECTURE.md)：每項功能做到什麼程度，也寫在這裡。
- [產品流程與驗收](docs/PRODUCT_DESIGN.md) · [介面元件與樣式](docs/DESIGN.md)
- [Anthropic 指南提煉](docs/research/anthropic-guidance.md) · [同類開源專案比較](docs/research/reference-analysis.md) · [參考專案複核](docs/REFERENCE_REVIEW.md)
- [V3 設計](docs/V3.md) · [0.2.0 設計](docs/V0_2.md)

**驗收清單與開發流程**
- [V3 上線前驗收清單](docs/V3_ACCEPTANCE.md) · [0.3.2 審查與修復](docs/REVIEW_0_3_2.md)
- [PR 處理手冊](docs/PR_PLAYBOOK.md)：本機發現新 PR 之後怎麼辦
- [開發環境](docs/DEVELOPMENT.md) · [版本紀錄](CHANGELOG.md)

## 開發

```bash
scripts/python_envs.sh        # conda 的 Python 3.13，加上建在它上面的 .venv 和全部相依套件（含開發群組）
scripts/check.sh              # 提交前要過的一關：格式、lint、型別（mypy strict）、全部離線測試、網頁腳本測試
uv run pytest                 # 測試（不需要 API key，模型由腳本化的 ScriptedModel 代替）
```

開發環境、網頁前端、註解和文件的語言約定，以及怎麼在真實瀏覽器裡驗證介面，見[開發環境](docs/DEVELOPMENT.md)和[介面設計與互動](docs/DESIGN.md)。

## 資料放在哪

- 金鑰放 `~/.personal-agent/.env`。
- 記憶、工作階段和資料庫預設放在 `~/.personal-agent`，不在儲存庫裡。
- 知識庫預設在 `~/.personal-agent/vault`，`[vault] path` 可以指到你的 Obsidian 儲存庫裡。
- 遙測和 OpenAI 代管的 tracing 預設關閉。

## 授權

MIT，見 `pyproject.toml` 裡的宣告。
