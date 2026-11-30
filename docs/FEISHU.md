# 飞书私聊

栖序通过应用机器人的长连接接收文字、富文本、图片和语音。输入 `/help` 可以查看命令。复杂回复会使用飞书 Card JSON 2.0，文字逐步出现，完成后在同一张卡片上展示指标、区块、表格或交互图表。执行审批沿用栖序的权限检查，只有绑定的主人能点击确认或拒绝。代理生成的卡片布局只接受声明式组件，链接要由读者点击。

## 创建应用并绑定

1. 在 [飞书开发者后台](https://open.feishu.cn/app) 创建应用机器人。用智能体应用创建入口时，可以预填机器人能力与以下权限。应用的可用范围设置为自己。
2. 在事件与回调中使用长连接。订阅 `im.message.receive_v1` 和 `card.action.trigger`。开通 `im:message.p2p_msg:readonly`、`im:message:send_as_bot`、`cardkit:card:write` 和 `im:resource`。根据后台的权限显示，选择允许创建和更新卡片的应用权限。开启机器人能力并发布应用。
3. 将 `FEISHU_APP_ID`、`FEISHU_APP_SECRET` 和机器人的应用下你的 `FEISHU_OWNER_OPEN_ID` 放到服务的私有环境变量。使用 SDK 创建时，可从注册结果取得应用下的创建者 Open ID。Open ID 需要属于这一个应用。
4. 本地在 `config.toml` 中设 `[feishu] enabled = true`，凭据放到 `$PA_HOME/.env`。Railway 上把 `PA_FEISHU_ENABLED` 设为 `1`，再部署服务。国际版 Lark 可设 `[feishu] region = "lark"`。
5. `pa channels test feishu` 检查网关，服务日志中出现 `Feishu private bot connected` 后，在机器人私聊发送 `/status`，再请栖序用合成数据做一个含表格和图表的卡片。

## 运行行为

- 私聊拥有独立会话。主人绑定由进程内的凭据和账号标识决定。群聊、其他账号、其他应用的消息和回调会被忽略。私聊记录随栖序的其他运行数据保存在服务的数据卷中。
- 使用 CardKit 的组件更新接口流式展示文字。最终回复走 Outbox，流式失败时仍可投递普通消息。`[feishu] stream_responses = false` 可以只投递最终卡片。
- 常用命令、审批、媒体尺寸和预算沿用栖序的规则。兼容旧客户端时可使用普通文本或 Markdown。飞书卡片需要客户端支持 Card JSON 2.0。

## 实现参考

飞书的 Python Channel SDK 提供了 CardKit 更新顺序和 WebSocket 事件协议的参考。它的发布版依赖 `websockets<16`，本项目沿用现有的 16.x 网络栈。运行端只使用飞书 OpenAPI 和长连接，创建应用可用隔离环境中的官方 OpenAPI SDK。 [Channel SDK](https://github.com/larksuite/channel-sdk-python) · [应用注册 SDK](https://github.com/larksuite/oapi-sdk-python) · [飞书流式更新指南](https://open.feishu.cn/document/cardkit-v1/streaming-updates-openapi-overview)
