"""Pictures the owner sends.

A picture is stored once, under its content hash, in a private directory. The session log refers
to it (`pa-media:<hash>`) instead of holding the bytes, so the log stays small and a copy of it
never contains a photo. Only when a request is built does a reference become an inline image, and
only for the newest few: every request re-sends what it carries, so a long conversation must not
keep paying for pictures that were only relevant a day ago.

主人发来的图片。

一张图片按它内容的哈希，只存一份，放在一个私有目录里。会话日志引用它（`pa-media:<hash>`），而不是存
放字节，这样日志保持很小，日志的副本里也永远不会有照片。只有在构造请求的时候，一个引用才会变成内嵌的
图片，而且只给最新的几张：每个请求都会把它带着的东西重新发一遍，所以一段很长的对话，不能一直为只和一
天前有关的图片付费。
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import os
import re
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCHEME = "pa-media:"
IMAGE_EXT = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "image/gif": "gif"}
_ID = re.compile(r"[0-9a-f]{64}")

OLD_PICTURE = (
    "[A picture the owner sent earlier is no longer attached, to save space. "
    "Ask the owner to send it again if you need to look at it.]"
)
MISSING_PICTURE = "[A picture the owner sent earlier is no longer available.]"


class MediaError(ValueError):
    """The upload is not usable. The message is safe to show the owner.

    这个上传的文件用不了。这条消息可以放心展示给主人。
    """


def sniff_image(data: bytes) -> str | None:
    """The image type by its first bytes (never by a name or a type the sender claims).

    按开头的几个字节判断图片类型（绝不看发送者声称的名字或类型）。
    """
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    return None


@dataclass(frozen=True)
class MediaRef:
    id: str
    mime: str
    size: int

    def to_json(self) -> dict[str, Any]:
        return {"kind": "image", "id": self.id, "mime": self.mime, "bytes": self.size}


class MediaStore:
    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def put(self, data: bytes) -> MediaRef:
        mime = sniff_image(data)
        if mime is None:
            raise MediaError("That file is not a picture I can read (JPEG, PNG, WebP or GIF).")
        digest = hashlib.sha256(data).hexdigest()
        target = self.directory / f"{digest}.{IMAGE_EXT[mime]}"
        if not target.exists():
            self.directory.mkdir(parents=True, exist_ok=True)
            with contextlib.suppress(OSError):
                self.directory.chmod(0o700)
            fd, tmp = tempfile.mkstemp(dir=self.directory, prefix=".incoming-")
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(data)
                os.chmod(tmp, 0o600)
                os.replace(tmp, target)
            except BaseException:
                with contextlib.suppress(OSError):
                    os.unlink(tmp)
                raise
        return MediaRef(digest, mime, len(data))

    def read(self, media_id: str) -> tuple[bytes, str] | None:
        """The bytes and type of a stored picture, or None if there is no such picture.

        一张已存图片的字节和类型；没有这张图片就返回 None。
        """
        if not _ID.fullmatch(media_id):
            # id 是一个哈希；别的东西都可能是路径
            return None  # an id is a hash; anything else could be a path
        for mime, ext in IMAGE_EXT.items():
            path = self.directory / f"{media_id}.{ext}"
            try:
                return path.read_bytes(), mime
            except OSError:
                continue
        return None

    def data_url(self, media_id: str) -> str | None:
        found = self.read(media_id)
        if found is None:
            return None
        data, mime = found
        return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


# ---- what the model is shown -------------------------------------------------------------
# ---- 展示给模型的内容 ----
def image_part(media_id: str) -> dict[str, str]:
    return {"type": "input_image", "image_url": SCHEME + media_id, "detail": "auto"}


def _reference(part: Any) -> str | None:
    if isinstance(part, dict) and part.get("type") == "input_image":
        url = part.get("image_url")
        if isinstance(url, str) and url.startswith(SCHEME):
            return url[len(SCHEME) :]
    return None


def demoted(count: int, keep: int, slack: int) -> int:
    """How many of the oldest of `count` pictures are a note instead of a picture.

    With no slack that is simply everything beyond the newest `keep`, so every new picture turns
    one more old one into a note, which changes the prompt from that old picture on: a provider's
    prompt cache reads nothing past the first change. With slack the notes come in batches: the
    pictures kept go from `keep` up to `keep + slack` and then drop back to `keep` all at once, so
    the prompt holds still for `slack` pictures out of every `slack + 1`.

    `count` 张图片里，最旧的有多少张是一条说明而不是图片。

    没有宽余时，就是最新的 `keep` 张之外的全部，所以每来一张新图片，就让又一张旧图片变成说明，从那张
    旧图片起，提示词就变了：服务商的提示词缓存，从第一处变化起就什么也读不到。有宽余时，说明是成批出现
    的：保留的图片从 `keep` 张涨到 `keep + slack` 张，再一下子落回 `keep` 张，所以每 `slack + 1` 张里，
    有 `slack` 张，提示词保持不动。
    """
    extra = count - keep - slack
    block = slack + 1
    return block * -(-extra // block) if extra > 0 else 0


def expand_media(
    items: list[dict[str, Any]],
    data_url: Callable[[str], str | None],
    keep: int,
    slack: int = 0,
) -> list[dict[str, Any]]:
    """The items as the model should see them: the newest `keep` pictures inline (up to
    `keep + slack` between two batches, see `demoted`), older ones as a note. The stored items are
    not changed.

    模型该看到的那些条目：最新的 `keep` 张图片内嵌（两批之间最多 `keep + slack` 张，见 `demoted`），
    更早的变成一条说明。已存的条目不会被改动。
    """
    where: list[tuple[int, int, str]] = []
    for i, item in enumerate(items):
        content = item.get("content")
        if isinstance(content, list):
            for j, part in enumerate(content):
                media_id = _reference(part)
                if media_id is not None:
                    where.append((i, j, media_id))
    if not where:
        return items
    newest = (
        {(i, j) for i, j, _ in where[demoted(len(where), keep, slack) :]} if keep > 0 else set()
    )
    out = list(items)
    for i, j, media_id in where:
        if out[i] is items[i]:
            out[i] = {**items[i], "content": list(items[i]["content"])}
        if (i, j) in newest:
            url = data_url(media_id)
            replacement: dict[str, Any] = (
                {**items[i]["content"][j], "image_url": url}
                if url
                else {"type": "input_text", "text": MISSING_PICTURE}
            )
        else:
            replacement = {"type": "input_text", "text": OLD_PICTURE}
        out[i]["content"][j] = replacement
    return out
