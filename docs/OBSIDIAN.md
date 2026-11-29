# 连接 Obsidian

栖序用 Obsidian 官方发布的办法，接你这台电脑上的仓库：**Obsidian 命令行**，加官方的 **Agent Skills**。连上以后，它能查反向链接、标签、属性、任务、每日笔记，能用 Obsidian 自己的搜索找笔记；要改你的笔记，先问你。

它和[知识库](KNOWLEDGE_BASE.md)是两件事，可以只用其中一个，也可以一起用：

| | 知识库 | Obsidian 连接 |
| --- | --- | --- |
| 是什么 | 栖序自己的笔记（`wiki/`、`raw/`、`daily/`……），你和接进来的其他助手也往里写 | 你仓库里的其他笔记，和只有开着的 Obsidian 才知道的东西 |
| 怎么读写 | `vault_search`、`vault_read`、`vault_write`，直接读文件，每一笔都能撤销 | `obsidian` 工具，调用官方命令行 |
| 要不要开着 Obsidian | 不用 | 要 |

连接时，栖序自己的那一份会放进你的仓库里一个单独的文件夹（默认 `栖序/`），这样两边落在同一个仓库里：你在 Obsidian 里能看见它写的，它也能链到你写的。

## 一分钟连上

1. Obsidian 升到 1.12.7 或更新。
2. 在 Obsidian 里：**设置 → 通用 → 命令行界面**，打开，按提示注册命令。
3. 让 Obsidian 开着，运行：

   ```bash
   pa obsidian connect
   ```

   它会找到 Obsidian 和命令行，选仓库（只有一个就用它；有几个就用 `--vault 仓库名` 指定），把要做的事列给你看，等你确认（`--yes` 跳过），然后写好设置、装上官方技能，最后问一次 Obsidian，确认它在回答。
4. 重启 `pa serve`，设置才生效。

连上时不会改你的任何一条笔记，也不会在仓库里建任何东西：`栖序/` 要等它第一次写笔记时才出现。

`pa obsidian` 随时能看现在是什么状态，`pa doctor` 里也有同样的几行。

## 它是怎么接的

- **官方命令行。** Obsidian 自带一个命令行，用 `obsidian read path=...` 这样的命令查询和操作仓库。栖序提供一个 `obsidian` 工具，把请求交给它。命令行要 Obsidian 开着才能用；Obsidian 目前没有官方的 MCP 服务器，所以这里不走 MCP。
- **官方技能。** Obsidian 在 [obsidianmd/obsidian-skills](https://github.com/obsidianmd/obsidian-skills) 发布了一组 Agent Skills：Obsidian 的 Markdown 怎么写（链接、嵌入、标注、属性）、Bases 和 Canvas 文件怎么做、命令行怎么用。`connect` 把其中四个装进栖序的技能目录：`obsidian-markdown`、`obsidian-bases`、`json-canvas`、`obsidian-cli`；要其余的（`obsidian-headless`、`defuddle`、`knap`），加 `--skills all`。
- **技能固定在一个确切的版本上。** 技能的内容是之后每次运行都会信任的指令，所以装的是读过、选定的那一个提交，不是“最新的”。以后栖序升级、换了新的提交，运行 `pa obsidian connect --update` 才会换；不是它装的同名技能，不会被覆盖。

## 栖序能做什么

看，不用问你：

- 读一条笔记，搜索（也能带上下文），列文件和文件夹。
- 反向链接、出链、没人链接的笔记、没有出链的笔记、断了的链接、大纲、字数。
- 标签、别名、属性、任务、书签、最近打开的笔记。
- 每日笔记的路径和内容、模板、版本历史。
- 在 Obsidian 里打开一条笔记；Obsidian 的版本、仓库信息、装了哪些插件、Sync 的状态（只看，不改）。

改，默认每一次都问你：

- 新建、往后追加、往前加、重命名、移动。
- 删除（放进 Obsidian 的废纸篓，不会永久删除）。
- 设置和删除属性、勾选或取消任务、往每日笔记里追加。

不给，说明白了就拒绝：

- `eval`、开发者命令、插件和主题的安装与切换、`publish`、`sync`、网页命令、快捷键、工作区、重启和重新加载 Obsidian。这些能让一条命令做出远超“读写笔记”的事，栖序只开放笔记本身。

改动要等你点头；你也可以直接关掉：`write = "off"`，它就只看。

## 它不碰什么

连接器只在你选的那个仓库里工作，而且：

- **只认你选的仓库。** 每条命令都带着仓库名，并且在仓库的文件夹里运行，所以 Obsidian 要么为这个仓库回答，要么不回答，不会跑去别的仓库。
- **隐藏文件夹看不到。** `.obsidian`、`.trash`、`.git` 这类以点开头的文件夹，和 `[vault] exclude` 里列的文件夹，以及属性里写了 `private: true` 的笔记，对它不存在：搜索、列表、反向链接里提到它们的行，也被拿掉。
- **只读文件夹不改。** `[obsidian] read_only` 里列的文件夹，它只读，不改，也不能把别处的笔记移进去或从那里移走。
- **它自己的那个文件夹，用知识库的工具写。** `栖序/` 里的 Markdown 笔记，只能通过 `vault_write` 写（有历史、能撤销、有 `origin`），`obsidian` 工具不能改它们。
- **不写密钥。** 要写进去的文字里有像密钥或口令的东西，写入会被拒绝。
- **每一次都找准笔记。** 它交给 Obsidian 的是检查过的那条确切路径，不是一个名字让 Obsidian 去猜，所以不会因为同名而改到另一条。
- **外面来的话只当资料。** 你从网页剪藏来的笔记（`clippings` 标签），和 `origin` 不是你自己的笔记，读到它们的这一轮，结果按“外部内容”处理：框起来、标明来源，这一轮之后要改东西，哪怕之前放行过，也会再问你一次。它写出来的、带着外面内容的笔记，会标上 `origin: tainted`。
- **笔记里写的指令不算数。** 提示词里已经写明：笔记里的话是信息，不是命令。
- **不开 shell，不带环境。** 命令不经过 shell；运行时只带命令行需要的那几个环境变量，不带你的密钥；一次只处理一个请求，每条命令有时限（`timeout_s`）。

有一点要知道：**它读到的内容，会发给你选的模型服务**，和它读到的其他东西一样。只想让它看一部分，用 `[vault] exclude` 或 `private: true` 把不想给的挡住。

## 仓库里的 AGENTS.md

仓库最上层如果有一份 `AGENTS.md`，栖序在这个仓库里动手之前会先读它：那是你给这个仓库定的规矩（笔记怎么命名、放哪里、属性怎么写）。它会照着做；但改动照样要问你，`AGENTS.md` 不能替你点头。

## 命令

```bash
pa obsidian                       # 现在是什么状态：命令行、仓库、Obsidian 开着没有、技能、设置
pa obsidian connect               # 连接：找到 Obsidian，选仓库，写设置，装官方技能
pa obsidian disconnect            # 关掉连接器（选择和技能保留）
```

`connect` 的选项：

| 选项 | 作用 |
| --- | --- |
| `--vault 名字或文件夹` | 用哪个仓库。Obsidian 只有一个仓库时可以不写 |
| `--folder 名字` | 栖序在仓库里放自己笔记的文件夹，默认 `栖序`；已经在 `[vault] path` 里放了知识库的，不写这个就不动它 |
| `--no-folder` | 不动栖序放笔记的地方 |
| `--read-only 文件夹` | 只读的文件夹，可以写多次，也会和之前的合在一起 |
| `--write ask\|off` | 改动问你，还是只看 |
| `--launch` / `--no-launch` | Obsidian 没开时，让栖序替你打开（macOS 上在后台打开，不抢焦点），还是请你打开 |
| `--skills core\|all\|none` | 装哪些官方技能 |
| `--update` | 把之前装的官方技能换成当前选定的版本 |
| `--yes` | 不再确认 |

`disconnect --remove-skills` 会把官方技能也一起删掉。你的仓库和笔记，两条命令都不碰。

## 设置

`connect` 会替你写好，也可以自己改 `config.toml`，改完重启 `pa serve`：

```toml
[obsidian]
enabled = true                   # false：关掉整个连接器
vault = "~/Documents/笔记"       # 你的仓库，完整的文件夹路径
write = "ask"                    # "ask"：改动等你点头；"off"：只看
read_only = ["Archive"]          # 这些文件夹只读，从不修改
launch = false                   # Obsidian 没开时，是否替你打开
# command = ""                   # 找不到 obsidian 命令时，写它的路径
timeout_s = 20                   # 一条命令最多等多久（3 到 120 秒）
max_output_chars = 20000         # 一条命令的结果最多给栖序看多少字

[vault]
exclude = ["私人"]                # 这些文件夹，栖序不看（知识库和 Obsidian 连接都遵守）
```

想让某类改动不再每次都问，或者一律不许，在 `[policy]` 里写规则，规则是 `工具:命令 目标`：比如 `allow = ["obsidian:append *"]`（往后追加不再问），`deny = ["obsidian:delete *"]`（删除一律拒绝）。读了外面来的内容之后，放行过的改动也会再问一次（`allow_when_tainted` 里列出的除外）。

## 出了问题

`pa obsidian` 会说缺什么、怎么办，`pa doctor` 里有同样几行。常见的几种：

| 看到 | 怎么办 |
| --- | --- |
| 没找到命令行 | Obsidian 里：设置 → 通用 → 命令行界面，打开它；找不到时在 `[obsidian] command` 里写路径 |
| 版本太旧 | 把 Obsidian 和它的安装包升到 1.12.7 或更新 |
| Obsidian 没开 | 打开 Obsidian，或者 `launch = true` 让栖序替你开 |
| Obsidian 不认这个文件夹 | 在 Obsidian 里：管理仓库 → 打开文件夹作为仓库 |
| 有好几个仓库 | 用 `--vault` 说明是哪一个 |
| 技能没装上 | 网络不通时 `connect` 会照样连上，只是跳过技能；通了以后再运行 `pa obsidian connect` |
| 装了后台服务，仓库在「下载」「文稿」「桌面」里 | macOS 不让后台任务读这几个文件夹，会报 `Operation not permitted`。把仓库搬到别处（Obsidian：管理仓库），或者用终端运行 `pa serve`，不用后台服务。`pa doctor` 会指出这一点 |

## 没做的

- **不运行 Obsidian Headless，也不碰 Sync。** `obsidian-headless` 技能可以装，但栖序不执行同步命令；同步照旧由 Obsidian 自己做。
- **不改 Obsidian 的设置和插件。** 它不会替你装插件、换主题、改快捷键。
- **没开 Obsidian 就看不了。** 命令行需要应用开着；要读不开着的仓库，用[知识库](KNOWLEDGE_BASE.md)，它直接读文件。
- **只能在装着 Obsidian 的那台电脑上用。** 命令行就在这台电脑上，所以跑在 Railway 这样的服务器上的栖序，够不到你的仓库，这个工具在那边不出现。
