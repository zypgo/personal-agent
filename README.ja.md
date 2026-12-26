<p align="center">
  <img src="src/personal_agent/channels/web/static/icon.svg" alt="栖序のロゴ" width="96" height="96">
</p>

<h1 align="center">栖序 · Qixu</h1>

<p align="center">
  <strong>自分でホストする、パーソナル AI アシスタント。</strong><br>
  頼んだことを覚えていて、調べもの、リマインダー、タスクの実行までこなします。<br>
  あなたが決めるべきことは、先にあなたに聞きます。
</p>

<p align="center">
  <a href="README.md">English</a> ·
  <a href="README.zh-CN.md">简体中文</a> ·
  <a href="README.zh-TW.md">繁體中文</a> ·
  <b>日本語</b>
</p>

<p align="center">
  <img alt="バージョン 0.20.0" src="https://img.shields.io/badge/version-0.20.0-4549da">
  <img alt="Python 3.11 以上" src="https://img.shields.io/badge/python-3.11%2B-4549da">
  <img alt="MIT ライセンス" src="https://img.shields.io/badge/license-MIT-4549da">
  <img alt="セルフホスト" src="https://img.shields.io/badge/self--hosted-yes-4549da">
</p>

<p align="center">
  <a href="https://github.com/zypgo/personal-agent/releases/download/product-film-v2/Qixu_Product_Film_1080p.mp4">
    <img src="docs/assets/qixu-product-film.png" alt="Qixu の製品紹介動画：スマートフォンで依頼、AI が連携、進捗を追跡" width="860">
  </a>
</p>

<p align="center">
  <a href="https://github.com/zypgo/personal-agent/releases/download/product-film-v2/Qixu_Product_Film_1080p.mp4"><strong>▶ 80 秒でわかる Qixu · 視聴 / ダウンロード</strong></a><br>
  1:20 · 1080p · 中国語ナレーション・字幕
</p>

<p align="center">
  <img src="docs/assets/qixu-desktop.png" alt="デスクトップのブラウザで見る栖序：中央に会話、右側にタスクパネル" width="860">
</p>

<p align="center">
  <img src="docs/assets/qixu-phone-chat.png" alt="スマートフォンで見る栖序：会話と、判断を待つカード" width="250">
  &nbsp;&nbsp;&nbsp;
  <img src="docs/assets/qixu-phone-tasks.png" alt="スマートフォンのダークテーマで見る栖序：タスクのタブ" width="250">
</p>

> **言語について。** 現時点では、Web 画面とアシスタントに組み込まれた文言は中国語（簡体字）で、`docs/` 以下の個別ドキュメントも簡体字中国語のみです。アシスタントは、あなたが書いた言語で返事をします。この README だけで、栖序を動かすところまで進めます。

## これは何か

栖序（Qixu）は、自分のパソコンやサーバーで動かすパーソナルアシスタントです。コマンドは `pa`。やりたいことを伝えると、適切な道具を選んで進めます。許可した資料を参照することもできます。つないである他の AI エージェント（Grok、Muse、Codex、Cursor、自作のもの）に仕事を任せ、結果を同じ会話に戻すこともできます。

あなたの判断が要ることは、会話の中でカードになり、あなたの OK を待ちます。どこまで進んだか、どこで止まっているか、結果はどうだったか。すべて同じ会話に戻ってきます。

基本は一人で使うものですが、信頼できる数人とプロジェクトを共有することもできます。開けばチャットで、メニューにはタスク、ナレッジベース、アシスタント、プロジェクト、デバイスのページがあり、どれも同じデータを使います。

プロジェクト名、`personal_agent` パッケージ、`~/.personal-agent` データディレクトリ、`PA_*` 環境変数は従来の名前のままなので、既存の環境を変える必要はありません。

## こう話しかけてみてください

| あなたの言葉 | 栖序がすること |
| --- | --- |
| 「今日、私が確認することは？」 | 今のスペースにあるタスクと ToDo を調べ、確認待ちの計画、答えが要る質問、受け入れ待ちの成果を並べます。 |
| 「平日の朝 8 時に、追っている業界のブリーフィングをまとめて。」 | 定期ジョブを作り、時刻になれば自動で実行して、設定した方法で知らせます。覚えているあなたの好みも踏まえます。 |
| 「この資料を旅行プランにまとめて。」 | ナレッジベースにある既存のノートを探し、変更案を用意してから保存します。変更はすべて履歴に残り、いつでも元に戻せます。 |
| 「メモ：予算は毎月 5 日に提出。」「前に予算の件はどう決めたっけ？」 | 残す価値のあることは一、二文にして既存のノートに追記します。聞かれたときは、思い込みではなくナレッジベースを調べてから答えます。 |
| 「あの調査、どうなった？」 | 各アシスタントに任せたタスクの進み具合と、あなたを待っているものを把握していて、そのまま答えます。自分から話しかけるのは、判断が要るとき、結果が戻ったとき、うまくいかなかったときだけ。あなた待ちのものは、催促も最大 2 回までです。 |
| 「まず Grok に調べさせて、そのあと Muse にレポートにまとめさせて。」 | 使えるエージェントを確かめ、各ステップの目的、素材、受け入れ基準の案を作ります。計画をあなたが確認したら、順番に進めます。 |
| 「Swarm で『資料確認』に出典の照合を、『検証担当』に反例探しを頼んで。まとめは自分でやるよ。」 | 入力欄の横でアシスタントを 1 人指定するか、[Swarm](docs/CLOUD_AGENTS.md#swarm) を選びます。計画を承認すると 2 人が並行して作業でき、成果を個別に確認できます。 |
| 「もう 1 台のパソコンをつなぎたい。」 | 接続カードを出します。そこでどのパソコンかを選びます。 |
| 「このタスクを止めて、止まったか教えて。」 | まず停止を依頼し、そのあと相手が本当に止まったかを確かめます。「停止を依頼した」と「実際に止まった」は別々に表示します。 |

## 開けばチャット

| ページ | 使いどころ |
| --- | --- |
| **チャット** | 質問したり、担当を指定したり、Swarm の分担を決めたりできます。判断が必要な項目は会話の中に表示されます。 |
| **タスク** | タスク名や担当で検索し、進捗やファイル、成果を確認できます。初期設定では、アシスタントのタスクは終了から 24 時間後にアーカイブされます。 |
| **ナレッジ** | [現在のスペースのノート](docs/KNOWLEDGE_BASE.md)を検索、編集し、履歴を確認できます。サービスの所有者は個人スペースで Obsidian の参照先も選べます。 |
| **アシスタントと接続** | 名前や接続 ID で検索し、「依頼」を選ぶと下書きが開きます。Grok、Muse、Codex、Cursor、自作エージェントの受け取り方も設定できます。 |
| **プロジェクトとメンバー** | プロジェクトの作成、メンバーの招待、権限の設定。 |
| **デバイスとアカウント** | タスクを実行するパソコン、ログイン中のデバイス、チャットのアカウント、復旧方法を管理します。 |

**⌘K** または **Ctrl+K** で「コマンドを検索」を開くと、今のページで使える操作が表示されます。スマートフォンではメニューから開けます。ページを移動してもスペースは変わりません。従来の `/workspace` も使えます。

**タスクの進み具合を確認する。** 会話の右側にあるパネルを開きます。画面が狭いときは「タスク」タブを選びます。対応が必要なものが先頭に並び、計画の確認、質問への回答、成果の検収ができます。Swarm では提出済みと検収済みの件数を別々に確認できます。

ナレッジベース、タスク、接続のことも、まずチャットで話しかければ始められます。

## 軽く使えるように

やりたいことを一度話せば、栖序が書き留め、あとはチャットで少しずつ補い、時が来たら実行して、終わったら一言で知らせます。

- **会話に使う記憶を選ぶ。** ナレッジの「メモリ」で[個人の記憶](docs/memory-and-context-recovery.md)を保存、修正できます。自動検索は初期設定でオフです。オンにすると、一致した抜粋がメッセージと一緒に対話モデルに送られます。送信ごとに検索を省いたり、どの記憶が送られたかを確認したりできます。
- **出るべきときだけ出る。** 判断が要ることだけがカードになります。時刻になったリマインダーは、そのことそのもの。一、二文で、そのとき役に立つ細かい点を添えます。
- **終わったら一言だけ。** パソコン上のタスクが終わったら、結果と見に行く場所を知らせます。ログを画面いっぱいに貼ることはしません。
- **人のように話す。** 1 通に要点は 1 つで、答えが先。すぐできることは、やってから伝えます。聞くときは 1 つだけ。Telegram と DingTalk では、数文の返信を数通に分け、少し間をあけて送ります（`[chat] bubbles`）。
- **画面は主張しない。** アクセントカラーは 1 色。面は色の濃淡で分け、線を引くとしても細い線 1 本まで。文字の太さは 3 種類。動きは小さく、システムで「視差効果を減らす」がオンなら、すべて止まります。

## 全体の構成

```mermaid
flowchart TB
    CHAT["チャット：話しかけ、カードを押す"] --> AGENT["アシスタント：望みを把握し、最後まで見届ける"]
    AGENT <--> MEMORY["あなたの好み、記憶、ナレッジベース"]
    AGENT --> TOOLS["ツール：調べる、操作を準備する"]
    TOOLS --> BUSINESS["機能と権限チェック"]
    TOOLS --> CARDS["判断を待つカード：計画、質問、成果"]
    CHAT -->|"承認または却下"| CARDS
    CARDS --> BUSINESS
    PANEL["会話の横のタスクパネル。メニューにはナレッジベース、接続、アカウントのページ"] --> BUSINESS
    BUSINESS --> EXECUTION["内蔵ツール / 自分のパソコン / 外部エージェント"]
    EXECUTION --> RESULTS["進捗、返答、ファイル"]
    RESULTS --> CHAT
```

**始める前に**：自分でホストし、使いたいモデルサービス、チャットチャネル、エージェントのアカウントを設定してください。Grok を自動で起こすには Routine の設定が必要で、Muse を自動で動かせるかはアカウントの機能しだいです。Web ページは開いている間リアルタイムに更新されます。閉じている間も通知を受け取りたいなら、Telegram か DingTalk を設定してください。あなたの操作が要るカードは、Web の「会話」で処理します。

## 使っているもの

自分のマシンでも、すでにお持ちの Railway のサービスでも動かせます。コードを書くようなタスクは、自分のパソコンに任せます。

- **モデル**：既定は OpenAI。互換のあるエンドポイントも使え、キーの環境変数名は変更でき、音声のテキスト変換は別のサービスを指定できます。Web 検索は、プロバイダーが対応している範囲で有効になります。
- **エージェントエンジン**：[OpenAI Agents SDK](https://github.com/openai/openai-agents-python)。`harness/` 層の内側に置いています。
- **設計の考え方**：Anthropic の最近の記事（常駐エージェント、エージェントの自動化、エージェントの記憶、Managed Agents、信頼できるエージェント）を参考にしました。形にしたのは 5 つの土台です。イベントの受信箱、タイマー、記憶、権限、送信箱。頭脳（判断）、手（実行）、セッション（記録）は切り離しています。
- **拡張できる**：MCP サーバー、Agent Skills、チャネルアダプター、サンドボックスのバックエンド、モデルのインターフェース。

## クイックスタート

```bash
uv sync
uv run pa init                # ~/.personal-agent を作成：設定、データベース、記憶のテンプレート、空の .env
# エディターで OPENAI_API_KEY=sk-... を ~/.personal-agent/.env に書き込む
uv run pa doctor              # 環境を確認。--live を付けると実際にモデルを 2 回呼ぶ（数セント）
uv run pa chat                # チャット開始。/help でコマンド一覧、Ctrl-D で終了
uv run pa ask "こんにちは"      # 一言だけ聞く
uv run pa prefs edit          # 長期のルールを書く。エージェントは毎回読むが、自分では変更できない
uv run pa status              # バックグラウンドの稼働、キュー、タイマー、承認待ち、今日の使用額
```

ホームディレクトリに触れずに試すには：`PA_HOME=./.pa-home uv run pa init`（`.pa-home/` は git の対象外です）。

そのあと、ブラウザやスマートフォンで開きます。

```bash
uv run pa serve               # フォアグラウンドで常駐、Ctrl-C で終了：Web、タイマー、チャネルがここで動く
uv run pa web open            # このパソコンで開き、自動でペアリング
uv run pa web connect --via tailscale   # プライベート HTTPS を設定し、スマートフォン用の 1 回限りのペアリング QR コードを表示
```

## つなぎたいものに合わせて

| やりたいこと | 参照先 |
| --- | --- |
| スマートフォンや任意のブラウザでチャットする（PWA。公開アドレス不要） | [スマートフォンとブラウザの接続](docs/MOBILE.md) |
| Telegram でチャットする（テキスト、音声、画像） | [コマンドラインの使い方](docs/CLI.md) |
| DingTalk でチャットする（Stream 接続。公開コールバックアドレス不要） | [DingTalk](docs/DINGTALK.md) |
| GitHub、CI、スクリプトから起こす（署名付き Webhook） | [コマンドラインの使い方](docs/CLI.md) |
| Web から送ったタスクを、自分の Mac で Codex や Cursor に実行させる | [Grok / Muse と Codex / Cursor Host](docs/CLOUD_AGENTS.md) |
| Grok や Muse に仕事を任せる | [マルチエージェント連携](docs/MULTI_AGENT.md) · [Grok Bot 設定ガイド](docs/GROK_BOT_SETUP.md) |
| 数人でプロジェクトを進める | [個人と小規模チームでの共同作業](docs/COLLABORATION.md) |
| macOS でバックグラウンドに常駐させる、またはデプロイする | [コマンドラインの使い方](docs/CLI.md) · [Railway へのデプロイ](docs/RAILWAY.md) |

栖序が Codex に任せるタスクは、モデル `gpt-6.2-sol`、推論の強さ `high`、Fast モードで実行します。ただし、栖序が仕事を送るときだけです。あなたが自分で開く Codex は、そのままです。

## ドキュメント

以下のドキュメントは、現時点では簡体字中国語のみです。

**日常の使い方**
- [栖序の使い方](docs/PERSONAL_AGENT.md)：開いたあとの使い方と、カードの扱い方。
- [コマンドラインの使い方](docs/CLI.md)：バックグラウンド実行、スキルと MCP、Telegram、Web、Webhook、記憶と「夢」、ナレッジベース、launchd、評価、データベースのサイズ。
- [ナレッジベース：Obsidian と一緒に使う](docs/KNOWLEDGE_BASE.md)：複数のアシスタントが 1 つのフォルダのノートを共有します。
- [Railway またはデスクトップで Obsidian を使う](docs/OBSIDIAN.md)。Railway の永続ボリュームにある Markdown ノートを直接開けます。必要に応じて、許可したリモートの共有サブフォルダーにもアクセスできます。リモート接続は初期状態では未設定で、設定後も既定では読み取り専用です。両者は自動同期されません。デスクトップでは引き続き公式 CLI を利用できます。
- [MCP サーバーとつなぐ](docs/MCP.md)。2026-07-28 版のプロトコルに対応し、ツールとカタログの権限を別々に確認できます。OAuth ログインのほか、コマンドラインから引数の補完やスキルのプレビューをリクエストできます。
- [スマートフォンとブラウザの接続](docs/MOBILE.md)：LAN、Tailscale、ペアリング、トラブルシューティング。
- [DingTalk](docs/DINGTALK.md) · [モデル、音声、検索サービス](docs/PROVIDERS.md) · [ファイルを受け取る](docs/ARTIFACTS.md)

**共同作業と実行**
- [個人と小規模チームでの共同作業](docs/COLLABORATION.md)
- [マルチエージェント連携](docs/MULTI_AGENT.md) · [Grok / Muse と Codex / Cursor の接続](docs/CLOUD_AGENTS.md) · [Grok Bot 設定ガイド](docs/GROK_BOT_SETUP.md) · [Muse のサンプル](examples/muse/README.md)
- [自分のパソコン（ノードと Runner）](docs/NODES.md) · [自分のパソコンでタスクを実行する](docs/EXECUTION.md)

**デプロイと運用**
- [Railway へのデプロイ](docs/RAILWAY.md)
- [信頼性とスマートフォンからのアクセス](docs/RELIABILITY.md) · [クラッシュのあと、何が残るか](docs/RECOVERY.md) · [記憶とコンテキストの復旧](docs/memory-and-context-recovery.md)
- [オープンソース部品、バックアップ、アップグレード](docs/OPEN_SOURCE_ADAPTERS.md)

**設計と調査**
- [アーキテクチャ](docs/ARCHITECTURE.md)：各機能がどこまでできているかも、ここに書いてあります。
- [操作の流れと受け入れ基準](docs/PRODUCT_DESIGN.md) · [画面の部品とスタイル](docs/DESIGN.md)
- [Anthropic のガイダンスの要点](docs/research/anthropic-guidance.md) · [類似のオープンソースプロジェクトとの比較](docs/research/reference-analysis.md) · [参考プロジェクトの見直し](docs/REFERENCE_REVIEW.md)
- [V3 の設計](docs/V3.md) · [0.2.0 の設計](docs/V0_2.md)

**チェックリストと開発の流れ**
- [V3 公開前の受け入れチェックリスト](docs/V3_ACCEPTANCE.md) · [0.3.2 のレビューと修正](docs/REVIEW_0_3_2.md)
- [PR の扱い方](docs/PR_PLAYBOOK.md)：このマシンで新しい PR を見つけたあとの手順
- [開発環境](docs/DEVELOPMENT.md) · [変更履歴](CHANGELOG.md)

## 開発

```bash
scripts/python_envs.sh        # conda の Python 3.13 と、その上に作る .venv（開発グループを含むすべての依存関係）
scripts/check.sh              # コミット前に通す関門：フォーマット、lint、型（mypy strict）、オフラインの全テスト、Web スクリプトのテスト
uv run pytest                 # テスト（API キーは不要。モデルはスクリプト化した ScriptedModel が代わりを務めます）
```

開発環境、Web フロントエンド、コメントとドキュメントの言語のルール、実際のブラウザで画面を確かめる方法は、[開発環境](docs/DEVELOPMENT.md)と[画面デザインと操作](docs/DESIGN.md)にあります。

## データの置き場所

- シークレットは `~/.personal-agent/.env` に置きます。
- 記憶、セッション、データベースは、既定で `~/.personal-agent` にあり、リポジトリの中にはありません。
- ナレッジベースは既定で `~/.personal-agent/vault`。`[vault] path` で Obsidian の vault の中に向けられます。
- テレメトリと OpenAI のホスト型トレーシングは、既定でオフです。

## ライセンス

MIT。`pyproject.toml` に宣言しています。
