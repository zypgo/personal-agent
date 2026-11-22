# 开发环境

## 准备和检查

```bash
uv sync                       # Python 3.13 加全部依赖（含开发组）
scripts/check.sh              # 提交前要过的一关：格式、lint、类型（mypy strict）、全部离线测试、网页脚本测试；--fast 不跑测试
scripts/check.sh --python 3.11   # 在声明的最低 Python 版本上跑整套测试（用私有环境，不动 .venv）
uv run pytest                 # 测试（不需要 API key，模型由脚本化的 ScriptedModel 代替；有没关掉的文件或连接，测试就算失败）
HYPOTHESIS_PROFILE=ci uv run pytest tests -n 4          # 属性测试用固定的随机用例，红了能重现（scripts/check.sh 用的就是这个）
HYPOTHESIS_PROFILE=thorough uv run pytest tests -n 4    # 同样的属性，多跑很多组随机用例
node --test tests/js/*.test.mjs   # 网页前端的纯逻辑测试
uv run pa eval run            # 内置行为场景的“判分自检”（不联网）；加 --live 才用真实模型
PA_LIVE=1 uv run pytest tests/live   # 用真实 OPENAI_API_KEY 做端到端验证（会花钱；key 只从环境读）
uv run python scripts/mutation/run.py scripts/mutation/lists/iteration7_data.py   # 变异验证：故意把保护代码改坏，测试必须失败
uv run mypy                   # 整个包都在 strict 下
uv run pa --version
scripts/fetch_references.sh   # 重新拉取只读的参考项目到 references/
.venv/bin/python scripts/pr_watch.py watch            # 在本机监测 GitHub 新 PR，来一个就打印一行事件；在 Cursor 里把它当后台任务盯着，处理办法见 PR_PLAYBOOK.md
.venv/bin/python scripts/github_export.py --dry-run   # 推送到 GitHub 之前的检查（去掉 workflow 文件，查隐私和密钥）；去掉 --dry-run 才真的推送
```

## 网页前端

网页是不用构建就能跑的 PWA：`src/personal_agent/channels/web/static/` 里是原生 JS 模块和 CSS。只有少数几个用 TypeScript 写的小模块放在 `frontend/`，由 Vite 构建到同一个目录，生成的 `query.js`、`markdown-parser.js` 不要手改。

```bash
npm ci                        # 只在改前端时需要；运行服务不需要 Node
npm run check                 # 接口契约、类型、构建产物是否一致，再跑全部网页脚本测试
npm run build                 # 重新生成构建产物
```

界面的规矩（令牌、宽度和布局、对话气泡、任务面板、无障碍）和怎么在真实浏览器里验证，见 [界面设计与交互](DESIGN.md)。

## 文档和注释的语言

- README 有四个语言版本：[English](../README.md)（默认）、[简体中文](../README.zh-CN.md)、[繁體中文](../README.zh-TW.md)、[日本語](../README.ja.md)。改了一个，其余三个一起改；每个版本顶部都有互相跳转的链接，GitHub 页面上点一下就能切换。
- 代码注释、模块说明和文档字符串，英文和中文各写一遍，英文在前：先写英文，紧跟着写中文；行内注释写成“英文 / 中文”，一行放不下，中文放到上一行。改代码时照这样写，英文原文别动。
- 会出现在界面、命令行帮助、模型工具说明和接口定义里的文字，不另加一种语言：加了会改变用户或模型看到的内容，也会让 `contracts.mjs --check` 和接口测试报告变化。具体是：函数工具、命令行命令和回调、MCP 的工具/资源/提示、会进接口定义的 schema 类的文档字符串。
- 另外这些保持原样：`src/personal_agent/agent_adapters/bridge.py`（使用者按它的 SHA-256 固定它，也不能改它的文档字符串，命令行的帮助用的就是它）、`scripts/github_export.py`、`tests/fixtures/**`、`docs/licenses/`、`THIRD_PARTY_NOTICES.txt`，以及由 `frontend/*.ts` 生成的 `query.js`、`markdown-parser.js`（改 `.ts` 里的注释，不会进到生成的文件里）。
- `docs/` 里的专题文档目前只有中文版；README 的“快速开始”已经够跑起来，细节再去看这些文档。

## 推到 GitHub

推到 GitHub 只经过 `scripts/github_export.py`。它读的私有配置（隐私名单、gitleaks 的放行名单）放在 `~/.config/pa-export/`，不在仓库里。先用 `--dry-run` 看它会检查什么、推什么，再去掉 `--dry-run` 真的推。
