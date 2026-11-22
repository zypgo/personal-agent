"""Readers for JSON, YAML and TOML that report a document nested too deeply the way they report any
other bad document.

All three readers recurse, and Python answers a nesting of a few thousand levels with
`RecursionError`, which is not a `ValueError` and so sails past every `except ValueError` that was
written for "the text is not valid". A web server, a webhook sender or a downloaded skill can send
such a document at no cost; a model can write one as tool arguments. Each reader here raises the
error type its library already raises, so existing handlers keep working.

JSON、YAML 和 TOML 的读取器，对嵌套过深的文档，和对其他任何坏文档一样地报告。

三种读取器都是递归的，而 Python 对几千层的嵌套，会以 `RecursionError` 回答，它不是 `ValueError`，所
以会从每一个为“文本无效”写的 `except ValueError` 旁边溜过去。一个 web 服务器、一个 webhook 发送方或
一个下载的技能，都可以毫无代价地发来这样的文档；模型也可以把它写成工具参数。这里的每个读取器，都抛出
它的库本来就抛的错误类型，所以已有的处理代码照样有效。
"""

from __future__ import annotations

import functools
import json
import tomllib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import yaml

TOO_DEEP = "nested too deeply"


def loads_json(text: str | bytes) -> Any:
    """`json.loads`, raising `ValueError` (as `json.JSONDecodeError` does) for too deep a nesting.

    `json.loads`，嵌套过深时抛出 `ValueError`（和 `json.JSONDecodeError` 一样）。
    """
    try:
        return json.loads(text)
    except RecursionError as exc:
        raise ValueError(TOO_DEEP) from exc


@functools.cache
def _flat_loader() -> type[yaml.SafeLoader]:
    # 不放在顶部：大多数命令从不读 YAML，而这个导入并不免费
    import yaml  # not at the top: most commands never read YAML, and the import is not free

    class FlatLoader(yaml.SafeLoader):
        """`SafeLoader` that refuses aliases (`*name`) and keeps dates as text.

        A document of a few hundred bytes can define each list as nine references to the one
        before ("billion laughs"); the loader shares them, so loading is instant, but anything
        that then walks, prints or validates the result takes longer than the machine has. Nothing
        this program reads (skill front matter, scenarios) has a use for an alias.

        Nothing has a use for a date type either, and `2023-02-30` would be an error in a field
        that is only ever shown: as text it stays what the author wrote.

        拒绝别名（`*name`）、并把日期当文本保留的 `SafeLoader`。

        一份只有几百字节的文档，就能把每个列表定义成对前一个的九次引用（“十亿次大笑”）；加载器是共享
        它们的，所以加载是瞬间的，但随后任何要遍历、打印或校验这个结果的东西，花的时间比这台机器拥有
        的还长。这个程序读取的任何东西（技能的头信息、场景），都用不上别名。

        日期类型也同样用不上，`2023-02-30` 在一个只用来显示的字段里会是个错误：当文本处理，它就保持
        作者写的样子。
        """

        yaml_implicit_resolvers = {
            first: [(tag, rule) for tag, rule in rules if tag != "tag:yaml.org,2002:timestamp"]
            for first, rules in yaml.SafeLoader.yaml_implicit_resolvers.items()
        }

        def compose_node(self, parent: Any, index: Any) -> Any:
            if self.check_event(yaml.AliasEvent):
                mark = self.peek_event().start_mark  # type: ignore[no-untyped-call]  # stub gap
                raise yaml.constructor.ConstructorError(
                    None, None, "aliases (*name) are not allowed", mark
                )
            return super().compose_node(parent, index)

    return FlatLoader


def load_yaml(text: str) -> Any:
    """`yaml.safe_load` without aliases, raising `yaml.YAMLError` for them, for too deep a nesting
    and for a number the machine cannot hold (a literal of thousands of digits).

    不带别名的 `yaml.safe_load`，遇到别名、嵌套过深，或者机器放不下的数字（几千位的字面量），抛出
    `yaml.YAMLError`。
    """
    import yaml

    try:
        return yaml.load(text, Loader=_flat_loader())  # noqa: S506 (a safe loader, see above)
    except RecursionError as exc:
        raise yaml.YAMLError(TOO_DEEP) from exc
    except (ValueError, OverflowError) as exc:
        raise yaml.YAMLError("a value in the document is out of range") from exc


def loads_toml(text: str) -> dict[str, Any]:
    """`tomllib.loads`, raising `tomllib.TOMLDecodeError` for too deep a nesting.

    `tomllib.loads`，嵌套过深时抛出 `tomllib.TOMLDecodeError`。
    """
    try:
        return tomllib.loads(text)
    except RecursionError as exc:
        raise tomllib.TOMLDecodeError(TOO_DEEP) from exc
