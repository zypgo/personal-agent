from __future__ import annotations

import base64
import os
import stat
from itertools import pairwise

import pytest

from personal_agent.core.media import (
    MISSING_PICTURE,
    OLD_PICTURE,
    SCHEME,
    MediaError,
    MediaStore,
    demoted,
    expand_media,
    image_part,
    sniff_image,
)

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 32
GIF = b"GIF89a" + b"\x00" * 32
WEBP = b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x00" * 32


@pytest.fixture
def store(tmp_path) -> MediaStore:
    return MediaStore(tmp_path / "media")


# ---- what counts as a picture ----------------------------------------------------------------
# ---- 什么算一张图片 ----
@pytest.mark.parametrize(
    ("data", "mime"),
    [(PNG, "image/png"), (JPEG, "image/jpeg"), (GIF, "image/gif"), (WEBP, "image/webp")],
)
def test_pictures_are_recognised_by_their_bytes(data, mime):
    assert sniff_image(data) == mime


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>",
        b"%PDF-1.7",
        b"MZ\x90\x00",
        b"RIFF\x00\x00\x00\x00WAVEfmt ",
    ],
)
def test_anything_else_is_refused_whatever_it_claims_to_be(data, store):
    assert sniff_image(data) is None
    with pytest.raises(MediaError):
        store.put(data)


# ---- storing ----------------------------------------------------------------------------------
def test_a_picture_is_stored_under_its_hash_and_privately(store):
    ref = store.put(PNG)
    assert ref.mime == "image/png" and ref.size == len(PNG)
    files = list(store.directory.iterdir())
    assert [f.name for f in files] == [f"{ref.id}.png"]
    assert stat.S_IMODE(files[0].stat().st_mode) == 0o600
    assert stat.S_IMODE(store.directory.stat().st_mode) == 0o700
    assert ref.to_json() == {"kind": "image", "id": ref.id, "mime": "image/png", "bytes": len(PNG)}


def test_the_same_picture_is_stored_once(store):
    assert store.put(JPEG).id == store.put(JPEG).id
    assert len(list(store.directory.iterdir())) == 1


def test_no_half_written_file_is_left_behind_if_writing_fails(store, monkeypatch):
    def broken(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", broken)
    with pytest.raises(OSError):
        store.put(PNG)
    assert list(store.directory.iterdir()) == []


def test_a_stored_picture_reads_back_identically(store):
    ref = store.put(WEBP)
    assert store.read(ref.id) == (WEBP, "image/webp")
    url = store.data_url(ref.id)
    assert url == "data:image/webp;base64," + base64.b64encode(WEBP).decode()


@pytest.mark.parametrize(
    "bad",
    [
        # 一张真实的图片，在媒体文件夹的上一层
        "../secret",  # a real picture, one level above the media folder
        "../../etc/passwd",
        "a" * 63,
        "A" * 64,
        "g" * 64,
        "",
        "x/../" + "a" * 64,
        "a" * 64 + ".png",
    ],
)
def test_an_id_that_is_not_a_hash_never_reaches_the_file_system(bad, store, tmp_path):
    # “..”只会穿过一个存在的文件夹
    store.directory.mkdir(parents=True)  # ".." only resolves through a folder that exists
    # 在媒体文件夹旁边：通过“../secret”可以到达
    (tmp_path / "secret.png").write_bytes(PNG)  # next to the media folder: reachable by "../secret"
    assert store.read(bad) is None
    assert store.data_url(bad) is None


def test_a_missing_picture_reads_as_none(store):
    assert store.read("a" * 64) is None


# ---- what the model is shown ------------------------------------------------------------------
# ---- 模型被展示什么 ----
def item(*media_ids, text="look"):
    return {
        "role": "user",
        "content": [{"type": "input_text", "text": text}, *(image_part(i) for i in media_ids)],
    }


def fake_urls(known):
    return lambda media_id: f"data:image/png;base64,{media_id}" if media_id in known else None


def test_only_the_newest_pictures_are_sent_and_older_ones_become_a_note():
    items = [item("a"), {"role": "assistant", "content": "ok"}, item("b", "c"), item("d")]
    shown = expand_media(items, fake_urls("abcd"), keep=2)
    urls = [
        part.get("image_url")
        for it in shown
        if isinstance(it["content"], list)
        for part in it["content"]
        if part["type"] == "input_image"
    ]
    assert urls == ["data:image/png;base64,c", "data:image/png;base64,d"]
    older = [
        p["text"] for p in shown[0]["content"] + shown[2]["content"] if p["type"] == "input_text"
    ]
    assert older.count(OLD_PICTURE) == 2  # "a" and "b"


def inline_ids(shown):
    """The ids of the pictures that went to the model as pictures, oldest first."""
    return [
        part["image_url"].rsplit(",", 1)[1]
        for it in shown
        if isinstance(it["content"], list)
        for part in it["content"]
        if part["type"] == "input_image"
    ]


@pytest.mark.parametrize(
    ("count", "keep", "slack", "gone"),
    [
        (1, 2, 0, 0),
        (3, 2, 0, 1),
        (9, 2, 0, 7),
        # with slack: up to keep + slack stay, then all but keep go at once
        (4, 2, 2, 0),
        (5, 2, 2, 3),
        (7, 2, 2, 3),
        (8, 2, 2, 6),
        (11, 2, 2, 9),
    ],
)
def test_old_pictures_become_notes_in_batches(count, keep, slack, gone):
    assert demoted(count, keep, slack) == gone


def test_with_slack_the_old_pictures_are_left_alone_until_a_batch_is_due():
    """Each new picture used to turn one old one into a note, which changed the prompt from that
    point on and cost the whole conversation its cache. Now that happens once in three pictures.

    以前每来一张新图片，就让一张旧的变成说明，提示词从那里往后全变了，整段对话的缓存就丢了。现在三张
    里才有一次。
    """
    ids = "abcdefghijklmnopqrstuvwxyz"

    def shown_for(count, slack):
        items = [item(ids[i]) for i in range(count)]
        return inline_ids(expand_media(items, fake_urls(ids), keep=2, slack=slack))

    def moves(slack):
        starts = [shown_for(n, slack)[0] for n in range(1, 21)]
        return sum(1 for a, b in pairwise(starts) if a != b)

    assert moves(0) == 18  # every new picture from the third on moves the oldest one that is kept
    assert moves(2) == 6  # only at the 5th, 8th, 11th, 14th, 17th and 20th
    for n in range(5, 21):
        shown = shown_for(n, 2)
        assert 2 <= len(shown) <= 4
        assert shown == list(ids[n - len(shown) : n])  # always the newest ones


async def test_a_conversation_sends_up_to_twice_the_pictures_it_is_set_to_between_batches(
    db, clock, store
):
    from personal_agent.core.sessions import SdkSession, SessionStore

    sessions = SessionStore(db, clock)
    pictures = [store.put(PNG + bytes([n])).id for n in range(6)]
    for media_id in pictures:
        sessions.append("s", [item(media_id)])
    session = SdkSession(sessions, "s", media=store, keep_images=2)

    shown = await session.get_items()
    assert len([1 for it in shown for part in it["content"] if part["type"] == "input_image"]) == 3
    notes = [part for it in shown for part in it["content"] if part.get("text") == OLD_PICTURE]
    assert len(notes) == 3


def test_keeping_none_turns_every_picture_into_a_note():
    shown = expand_media([item("a")], fake_urls("a"), keep=0)
    assert shown[0]["content"][1] == {"type": "input_text", "text": OLD_PICTURE}


def test_a_picture_that_vanished_from_disk_is_said_to_be_gone():
    shown = expand_media([item("a")], fake_urls(""), keep=2)
    assert shown[0]["content"][1] == {"type": "input_text", "text": MISSING_PICTURE}


def test_the_stored_items_are_never_changed():
    items = [item("a"), item("b")]
    snapshot = repr(items)
    expand_media(items, fake_urls("ab"), keep=1)
    assert repr(items) == snapshot
    assert items[0]["content"][1]["image_url"] == SCHEME + "a"


def test_items_without_pictures_pass_through_untouched():
    items = [
        {"role": "user", "content": "hi"},
        {"type": "function_call_output", "call_id": "1", "output": "x"},
    ]
    assert expand_media(items, fake_urls(""), keep=2) is items


def test_a_user_who_types_the_scheme_in_text_gets_no_file_read():
    # Only structured image parts are references; a typed "pa-media:..." is just text.
    # 只有结构化的图片部分才是引用；键入的“pa-media:...”只是文字。
    items = [{"role": "user", "content": [{"type": "input_text", "text": SCHEME + "a" * 64}]}]
    assert expand_media(items, fake_urls("a" * 64), keep=2) is items
