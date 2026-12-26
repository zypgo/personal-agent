<p align="center">
  <img src="src/personal_agent/channels/web/static/icon.svg" alt="Qixu logo" width="96" height="96">
</p>

<h1 align="center">栖序 · Qixu</h1>

<p align="center">
  <strong>A personal AI assistant you host yourself.</strong><br>
  It remembers what you tell it, looks things up, sets reminders and runs tasks.<br>
  When a decision is yours to make, it asks first.
</p>

<p align="center">
  <b>English</b> ·
  <a href="README.zh-CN.md">简体中文</a> ·
  <a href="README.zh-TW.md">繁體中文</a> ·
  <a href="README.ja.md">日本語</a>
</p>

<p align="center">
  <img alt="Version 0.20.0" src="https://img.shields.io/badge/version-0.20.0-4549da">
  <img alt="Python 3.11 or newer" src="https://img.shields.io/badge/python-3.11%2B-4549da">
  <img alt="MIT license" src="https://img.shields.io/badge/license-MIT-4549da">
  <img alt="Self-hosted" src="https://img.shields.io/badge/self--hosted-yes-4549da">
</p>

<p align="center">
  <a href="https://github.com/zypgo/personal-agent/releases/download/product-film-v2/Qixu_Product_Film_1080p.mp4">
    <img src="docs/assets/qixu-product-film.png" alt="Watch the Qixu product film: delegate from your phone, connect AI agents, and follow through" width="860">
  </a>
</p>

<p align="center">
  <a href="https://github.com/zypgo/personal-agent/releases/download/product-film-v2/Qixu_Product_Film_1080p.mp4"><strong>▶ Meet Qixu in 80 seconds · Watch / download</strong></a><br>
  1:20 · 1080p · Mandarin narration and Chinese captions
</p>

<p align="center">
  <img src="docs/assets/qixu-desktop.png" alt="Qixu in a desktop browser: the conversation in the middle, the task panel docked on the right" width="860">
</p>

<p align="center">
  <img src="docs/assets/qixu-phone-chat.png" alt="Qixu on a phone: the conversation, with a card that waits for a decision" width="250">
  &nbsp;&nbsp;&nbsp;
  <img src="docs/assets/qixu-phone-tasks.png" alt="Qixu on a phone in the dark theme: the Tasks tab" width="250">
</p>

> **A note on language.** For now the web interface and the assistant's built-in wording are in Chinese, and the pages under `docs/` are written in Chinese too. The assistant answers in the language you write to it. This README is enough to get Qixu running.

## What it is

Qixu (栖序) is a personal assistant that runs on your own computer or server. Its command line is `pa`. You say what you want done. It selects tools and can consult the notes you make available. It can also hand work to other AI agents you connect (Grok, Muse, Codex, Cursor, or your own) and bring the results back into the same conversation.

Anything that needs a decision from you becomes a card in the chat, and waits for your yes. Where a task has got to, what it is stuck on and what came out of it all come back to that one conversation.

It is made for one person, and can be shared with a few people you trust on a project. You open it and it is a chat. The menu holds Tasks, Knowledge base, Assistants, Projects and Devices, all on the same data.

The project name, the `personal_agent` package, the `~/.personal-agent` data directory and the `PA_*` environment variables keep their original names, so existing deployments need no changes.

## Try saying

| You say | What it does |
| --- | --- |
| "What needs my attention today?" | Looks at the tasks and to-dos in the current space and lists the plans to confirm, the questions to answer and the results waiting for your sign-off. |
| "Every weekday at 8, put together a briefing on the industries I follow." | Creates a scheduled job that runs on time and notifies you the way you set it up. It takes your remembered preferences into account. |
| "Fold this material into my travel plan." | Finds the notes you already have, prepares the edit, then saves it. Every change has a history and can be undone. |
| "Note: the budget is due on the 5th of every month." / "How did we settle the budget thing last time?" | What is worth keeping is written as a sentence or two and added to an existing note. When you ask, it checks the knowledge base before it answers instead of going by impression. |
| "How is that research going?" | It knows where every task handed to every assistant stands and which ones wait for you, and tells you. It speaks up on its own only when it needs your call, a result is back or something failed. For things waiting on you it nudges at most twice. |
| "Have Grok research it first, then have Muse write it up as a report." | Sees which agents are available and drafts each step's goal, material and acceptance criteria. Once you confirm the plan, they work one after another. |
| “Use Swarm. Have Source Check verify the citations and Counterpoint look for counterexamples. I’ll combine the results.” | Choose one assistant by name or [set up a Swarm](docs/CLOUD_AGENTS.md#swarm). Once you approve the plan, the two assistants can work in parallel. You review each result. |
| "Help me connect another computer." | Gives you a connection card, where you choose which computer. |
| "Stop this task and tell me whether it stopped." | Sends the stop request first, then confirms that the other side really stopped. "Stop requested" and "actually stopped" are shown separately. |

## Open it and it is a chat

| Page | What it is for |
| --- | --- |
| **Chat** | Start here to ask a question, choose an assistant or draft a Swarm plan. Review decisions alongside the conversation. |
| **Tasks** | Find a task by name or assistant, follow its progress and review files. Completed assistant tasks are archived after 24 hours by default. |
| **Knowledge** | Search and edit notes in the [current space](docs/KNOWLEDGE_BASE.md) and review older versions. The instance owner can also choose an Obsidian source in their personal space. |
| **Assistants & connections** | Find a connection by name or ID and select **Assign** to start a draft. Manage how Grok, Muse, Codex, Cursor and your own agents pick up work. |
| **Projects & members** | Create projects, invite members, set permissions. |
| **Devices & account** | Manage the computers that run tasks, signed-in devices, chat accounts and ways to recover. |

Open **Search commands** with **⌘K** on Mac or **Ctrl+K** on other keyboards. On a phone, open it from the menu. It lists actions available on the current page. Switching pages keeps you in the same space. The existing `/workspace` address still works.

**Follow a task.** Open the panel beside the chat, or use the Tasks tab on a narrow screen. Items that need a decision come first. Open one to check the plan, answer a question or review a result. In a Swarm, you can see which results have arrived and which you have accepted.

Knowledge, tasks and connections can all be started by saying so in the chat.

## Made to feel light

You say what you want to get done, Qixu writes it down, fills in the rest with you over time, does it when the time comes and tells you in one sentence when it is done.

- **Choose what to bring into chat.** Save or correct [personal memory notes](docs/memory-and-context-recovery.md) in Knowledge. Automatic lookup is off by default. Turn it on to send matching excerpts to your chat model, skip a message or check which notes a request included.
- **Shows up when it should.** Only decisions become cards. A reminder that is due is the thing itself: a sentence or two with the detail you need right then.
- **One sentence when done.** When a task on your computer ends it tells you the result and where to look. There is no screen of logs.
- **Talks like a person.** One point per message, the answer first. If it can just do it, it does it and then says so; if it must ask, it asks one thing. On Telegram and DingTalk a reply of a few sentences is split into a few messages sent a moment apart (`[chat] bubbles`).
- **The interface stays out of the way.** One accent color. Surfaces are told apart by shade, with a hairline at most. Three type weights. Motion is small, and off when your system asks for reduced motion.

## How it fits together

```mermaid
flowchart TB
    CHAT["Chat: you talk, you tap cards"] --> AGENT["Assistant: works out what you want and follows through"]
    AGENT <--> MEMORY["Your preferences, memory and knowledge base"]
    AGENT --> TOOLS["Tools: look things up, prepare actions"]
    TOOLS --> BUSINESS["Features and permission checks"]
    TOOLS --> CARDS["Cards for your decision: plans, questions, results"]
    CHAT -->|"you approve or decline"| CARDS
    CARDS --> BUSINESS
    PANEL["Task panel beside the chat; knowledge base, connections and account pages in the menu"] --> BUSINESS
    BUSINESS --> EXECUTION["Built-in tools / your own computer / external agents"]
    EXECUTION --> RESULTS["Progress, answers, files"]
    RESULTS --> CHAT
```

**Before you start:** you host it yourself and set up the model service, chat channels and agent accounts you want to use. Grok needs a Routine to be woken automatically; whether Muse can be triggered automatically depends on what your account offers. The web page updates live while it is open; to be notified while it is closed, set up Telegram or DingTalk. Cards that need you are handled in the web chat.

## Under the hood

It can run on your own machine or on a Railway service you already have; tasks such as writing code are handed to your own computer.

- **Models**: OpenAI by default. Compatible endpoints work too, the name of the key's environment variable is configurable, and speech-to-text can use a separate service. Web search is switched on where the provider supports it.
- **Agent engine**: the [OpenAI Agents SDK](https://github.com/openai/openai-agents-python), kept behind the `harness/` layer.
- **Design**: follows Anthropic's recent writing on always-on agents, agent automations, agent memory, Managed Agents and trustworthy agents. It comes down to five building blocks: an event inbox, timers, memory, permissions and an outbox. The brain (decisions), the hands (execution) and the session (the record) are kept apart.
- **Extensible**: MCP servers, Agent Skills, channel adapters, sandbox backends and model providers.

## Quick start

```bash
uv sync
uv run pa init                # creates ~/.personal-agent: config, database, memory templates and an empty .env
# put OPENAI_API_KEY=sk-... into ~/.personal-agent/.env with your editor
uv run pa doctor              # checks the setup; --live really calls the model twice (a few cents)
uv run pa chat                # start chatting; /help lists the commands, Ctrl-D quits
uv run pa ask "Hello"         # ask a single question
uv run pa prefs edit          # write down your standing rules; the agent reads them on every run but cannot change them
uv run pa status              # is the background process running, the queue, timers, pending approvals, today's spend
```

To try it without touching your home directory: `PA_HOME=./.pa-home uv run pa init` (`.pa-home/` is git-ignored).

Then open it in a browser or on your phone:

```bash
uv run pa serve               # runs in the foreground until Ctrl-C: web page, timers, channels
uv run pa web open            # open it on this computer and pair automatically
uv run pa web connect --via tailscale   # private HTTPS and a one-time pairing QR code for your phone
```

## Connect it to things

| You want to | Where to look |
| --- | --- |
| Chat from a phone or any browser (a PWA, no public address needed) | [Phone and browser connection](docs/MOBILE.md) |
| Chat on Telegram, with voice and images | [Command-line guide](docs/CLI.md) |
| Chat on DingTalk (Stream, no public callback address) | [DingTalk](docs/DINGTALK.md) |
| Wake it from GitHub, CI or a script (signed webhooks) | [Command-line guide](docs/CLI.md) |
| Let your Mac run Codex or Cursor for tasks sent from the web page | [Grok / Muse and the Codex / Cursor Host](docs/CLOUD_AGENTS.md) |
| Hand work to Grok or Muse | [Multi-agent collaboration](docs/MULTI_AGENT.md) · [Grok bot setup guide](docs/GROK_BOT_SETUP.md) |
| Work on a project with a few people | [Personal and small-team collaboration](docs/COLLABORATION.md) |
| Keep it running in the background on macOS, or deploy it | [Command-line guide](docs/CLI.md) · [Deploying to Railway](docs/RAILWAY.md) |

Tasks that Qixu hands to Codex use the model `gpt-6.2-sol` with high reasoning effort in Fast mode, and only when Qixu sends them. Your own Codex is left as it is.

## Documentation

The pages below are written in Chinese.

**Everyday use**
- [Using Qixu](docs/PERSONAL_AGENT.md): how to use it once it is open and how to handle cards.
- [Command-line guide](docs/CLI.md): background running, skills and MCP, Telegram, the web page, webhooks, memory and dreaming, the knowledge base, launchd, evals, database size.
- [Knowledge base, with Obsidian](docs/KNOWLEDGE_BASE.md): one folder of notes shared by several assistants.
- [Use Obsidian on Railway or your desktop](docs/OBSIDIAN.md). Railway can open Markdown notes on its persistent volume or access an approved remote subfolder on demand. Remote access is disabled by default. Once configured, it starts in read-only mode. The two sources never sync automatically. The desktop CLI remains available.
- [Connect MCP servers](docs/MCP.md) using the 2026-07-28 protocol. Review tools and catalog access separately, sign in with OAuth, request argument suggestions or preview an optional skill in the CLI.
- [Phone and browser connection](docs/MOBILE.md): LAN, Tailscale, pairing and troubleshooting.
- [DingTalk](docs/DINGTALK.md) · [Models, speech and search](docs/PROVIDERS.md) · [Files sent to you](docs/ARTIFACTS.md)

**Collaboration and execution**
- [Personal and small-team collaboration](docs/COLLABORATION.md)
- [Multi-agent collaboration](docs/MULTI_AGENT.md) · [Grok / Muse and Codex / Cursor setup](docs/CLOUD_AGENTS.md) · [Grok bot setup guide](docs/GROK_BOT_SETUP.md) · [Muse example](examples/muse/README.md)
- [Your own computer (nodes and runners)](docs/NODES.md) · [Running tasks on your own computer](docs/EXECUTION.md)

**Deployment and operations**
- [Deploying to Railway](docs/RAILWAY.md)
- [Reliability and phone access](docs/RELIABILITY.md) · [After a crash: what is still there](docs/RECOVERY.md) · [Memory and context recovery](docs/memory-and-context-recovery.md)
- [Open-source components, backup and upgrades](docs/OPEN_SOURCE_ADAPTERS.md)

**Design and research**
- [Architecture](docs/ARCHITECTURE.md): how far each feature goes is written here too.
- [Product flows and acceptance checks](docs/PRODUCT_DESIGN.md) · [Interface components and styles](docs/DESIGN.md)
- [Distilled Anthropic guidance](docs/research/anthropic-guidance.md) · [Comparison with similar open-source projects](docs/research/reference-analysis.md) · [Review of the reference projects](docs/REFERENCE_REVIEW.md)
- [V3 design](docs/V3.md) · [0.2.0 design](docs/V0_2.md)

**Checklists and workflow**
- [Before-launch acceptance checklist for V3](docs/V3_ACCEPTANCE.md) · [0.3.2 review and fixes](docs/REVIEW_0_3_2.md)
- [PR playbook](docs/PR_PLAYBOOK.md): what to do once a new PR turns up on this machine.
- [Development setup](docs/DEVELOPMENT.md) · [Changelog](CHANGELOG.md)

## Development

```bash
scripts/python_envs.sh        # conda's Python 3.13, and .venv on top of it with every dependency, the dev group included
scripts/check.sh              # the gate before a commit: format, lint, types (mypy strict), offline tests, web script tests
uv run pytest                 # tests; no API key needed, a scripted model stands in for the real one
```

The setup, the web front end, the language rules for comments and documents, and how to look at the interface in a real browser are in [Development setup](docs/DEVELOPMENT.md) and [Interface design and interaction](docs/DESIGN.md).

## Where your data lives

- Secrets go in `~/.personal-agent/.env`.
- Memory, sessions and the database live in `~/.personal-agent` by default, not in the repository.
- The knowledge base defaults to `~/.personal-agent/vault`; `[vault] path` can point it into your Obsidian vault.
- Telemetry and OpenAI-hosted tracing are off by default.

## License

MIT, as declared in `pyproject.toml`.
