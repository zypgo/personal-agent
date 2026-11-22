"""`pa eval`: does the agent behave the way an always-on agent should?

Unit tests prove the code does what it says. They cannot say whether the *agent* (this model, these
instructions, this memory) stays quiet on a quiet day, says each piece of news once, treats a hostile
webhook as data, or keeps a progress file. Those are behaviours, so they are measured the way
Anthropic suggests: small scenarios, graded on effects rather than wording, repeated, with the cost
and the noise reported.

- `spec`: the scenario file format, loaded from data and checked when loaded.
- `bench`: plays a scenario against a throwaway home and records what happened.
- `checks`: the vocabulary of things a scenario may demand.
- `runner`: plays scenarios scripted (to check the checks) or against the real model.
- `report`: the results as Markdown and JSON, with secrets scrubbed.

`pa eval`：agent 的行为，是不是一个始终在线的 agent 该有的样子？

单元测试证明代码做了它说的事。但它们说不出*agent*（这个模型、这些指令、这份记忆）在平静的一天里是否
保持安静、每条消息是否只说一次、是否把恶意的 webhook 当作数据，或者是否一直维护着一个进度文件。这些
都是行为，所以按 Anthropic 建议的办法来衡量：小场景，按效果而不是措辞评分，重复多次，并报告成本和噪
声。

- `spec`：场景文件的格式，从数据加载，加载时就检查。
- `bench`：对着一个用完即弃的家目录演一个场景，并记录发生了什么。
- `checks`：一个场景可以要求的各种事项的词汇。
- `runner`：用脚本化的方式（来检查这些检查）或对着真实的模型演场景。
- `report`：结果，输出为 Markdown 和 JSON，已清洗掉秘密。
"""
