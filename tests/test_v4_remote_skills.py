"""Only the explicitly reviewed SKILL.md may cross this synthetic SDK connection."""

from __future__ import annotations

import hashlib

import mcp_types as types
import pytest
from mcp.extensions.skills.client import SkillsClientExtension
from mcp.extensions.skills.types import (
    EXTENSION_ID,
    GetSkillRequestParams,
    GetSkillResult,
    ListSkillsRequestParams,
    ListSkillsResult,
    Skill,
    SkillResource,
)
from mcp.server.mcpserver import Extension, MCPServer, MethodBinding

from personal_agent.plugins import mcp_conn, mcp_skills
from test_v4_remote import connected

URI = "skill://example/demo/SKILL.md"
TEXT = "---\nname: demo\ndescription: Preview\n---\n# 外部文本\n[attachment](notes.md)\n"


def item(uri, raw):
    return SkillResource(uri=uri, digest="sha256:" + hashlib.sha256(raw).hexdigest(), size=len(raw))


def manifest(text=TEXT, *, uri=URI, attachment=b"note", dynamic=False):
    resources = [item(uri, text.encode()), item(uri.replace("SKILL.md", "notes.md"), attachment)]
    return Skill(
        uri=uri,
        frontmatter={"name": "demo", "description": "Preview"},
        resources="dynamic" if dynamic else resources,
    )


class SkillsPeer(Extension):
    identifier = EXTENSION_ID

    def __init__(self):
        self.current = manifest()
        self.pages = {None: ([self.current], None)}
        self.text = TEXT
        self.requests = []
        self.reads = []
        self.get_hook = lambda: None
        self.server = MCPServer("skills", extensions=[self])

        @self.server.resource(URI)
        def skill() -> str:
            self.reads.append(URI)
            return self.text

        @self.server.resource(URI.replace("SKILL.md", "notes.md"))
        def attachment() -> str:
            self.reads.append("unexpected")
            return "note"

    def methods(self):
        return [
            MethodBinding("skills/list", ListSkillsRequestParams, self.listing),
            MethodBinding("skills/get", GetSkillRequestParams, self.get),
        ]

    async def listing(self, ctx, params):
        cursor = params.cursor if params else None
        self.requests.append(("skills/list", cursor))
        entries, following = self.pages[cursor]
        return ListSkillsResult(skills=entries, next_cursor=following)

    async def get(self, ctx, params):
        self.requests.append(("skills/get", params.uri))
        self.get_hook()
        return GetSkillResult(skill=self.current)


def enabled():
    return mcp_conn.Handlers(skills=True)


async def test_read_only_review_gets_one_skill_file_after_a_complete_listing():
    peer = SkillsPeer()
    peer.pages = {None: ([], "second"), "second": ([peer.current], None)}
    async with connected(peer.server, handlers=enabled()) as conn:
        assert conn.facts.skills
        with mcp_conn.request_guard(lambda: None):
            first = await conn.list_skills()
            assert first.items == () and first.next_cursor == "second"
            assert peer.requests == [("skills/list", None)]
            second = await conn.list_skills(first.next_cursor)
            [entry] = second.items
            assert (entry.name, entry.description, entry.uri) == ("demo", "Preview", URI)
            assert (
                entry.size == len(TEXT.encode()) and entry.digest == item(URI, TEXT.encode()).digest
            )
            assert not peer.reads
            preview = await conn.preview_skill(URI)
    assert preview == mcp_skills.SkillPreview("demo", TEXT, entry.size, entry.digest)
    assert peer.requests == [("skills/list", None), ("skills/list", "second"), ("skills/get", URI)]
    assert peer.reads == [URI] and TEXT not in repr(preview)


async def test_registration_and_owner_guard_are_independently_required():
    peer = SkillsPeer()
    for handlers in (None, mcp_conn.Handlers(extensions=[SkillsClientExtension()])):
        async with connected(peer.server, handlers=handlers) as conn:
            assert not conn.facts.skills and EXTENSION_ID not in conn.facts.client_extensions
            with (
                mcp_conn.request_guard(lambda: None),
                pytest.raises(mcp_conn.McpOperationError, match="disabled"),
            ):
                await conn.list_skills()
    async with connected(peer.server, handlers=enabled()) as conn:
        with pytest.raises(mcp_conn.McpOperationError, match="disabled"):
            await conn.list_skills()
        with (
            mcp_conn.request_guard(lambda: None),
            pytest.raises(mcp_conn.McpOperationError, match="stale"),
        ):
            await conn.preview_skill(URI)
    assert not peer.requests and not peer.reads


@pytest.mark.parametrize("case", ["pending", "dynamic", "too_large", "unknown", "wrong_cursor"])
async def test_unavailable_previews_send_neither_get_nor_read(case):
    peer = SkillsPeer()
    entry = manifest(TEXT * 2000 if case == "too_large" else TEXT, dynamic=case == "dynamic")
    peer.pages = {None: ([entry], "more" if case in ("pending", "wrong_cursor") else None)}
    async with connected(peer.server, handlers=enabled()) as conn:
        with mcp_conn.request_guard(lambda: None):
            page = await conn.list_skills()
            if case == "dynamic":
                assert page.items[0].size is page.items[0].digest is None
            with pytest.raises(mcp_conn.McpOperationError):
                if case == "wrong_cursor":
                    await conn.list_skills("foreign")
                else:
                    await conn.preview_skill(URI + "/other" if case == "unknown" else URI)
    assert peer.requests == [("skills/list", None)] and not peer.reads


@pytest.mark.parametrize("case", ["attachment", "frontmatter", "uri", "revoked"])
async def test_manifest_and_authority_are_checked_again_before_reading(case):
    peer = SkillsPeer()
    active = True

    def check():
        if not active:
            raise PermissionError("secret marker")

    def revoke():
        nonlocal active
        active = False

    async with connected(peer.server, handlers=enabled()) as conn:
        with (
            pytest.raises(mcp_conn.McpOperationError, match=r"^stale$"),
            mcp_conn.request_guard(check),
        ):
            await conn.list_skills()
            if case == "attachment":
                peer.current = manifest(attachment=b"other")
            elif case == "frontmatter":
                peer.current.frontmatter["description"] = "substituted"
            elif case == "uri":
                peer.current = manifest(uri="skill://elsewhere/demo/SKILL.md")
            else:
                peer.get_hook = revoke
            await conn.preview_skill(URI)
    assert peer.requests == [("skills/list", None), ("skills/get", URI)]
    assert not peer.reads


@pytest.mark.parametrize("case", ["digest", "frontmatter", "extra", "wrong_uri"])
async def test_skill_bytes_identity_and_frontmatter_must_match_the_listing(case):
    peer = SkillsPeer()
    if case == "digest":
        peer.text = TEXT.replace("notes", "extra")
    elif case == "frontmatter":
        peer.text = TEXT.replace("Preview", "Changed")
        peer.current = manifest(peer.text)
        peer.pages = {None: ([peer.current], None)}
    else:

        async def inject(message, send):
            result = await send(message)
            if message.method == "resources/read":
                matching = types.TextResourceContents(uri=URI, text=TEXT)
                wrong = types.TextResourceContents(uri="skill://elsewhere/demo/SKILL.md", text=TEXT)
                return types.ReadResourceResult(
                    contents=[matching, wrong] if case == "extra" else [wrong]
                )
            return result

        peer.server.middleware.append(inject)
    async with connected(peer.server, handlers=enabled()) as conn:
        with mcp_conn.request_guard(lambda: None):
            await conn.list_skills()
            with pytest.raises(mcp_conn.McpOperationError, match=r"^integrity$"):
                await conn.preview_skill(URI)
    assert peer.reads == [URI]


@pytest.mark.parametrize("case", ["repeat", "ambiguous", "cycle"])
async def test_ambiguous_pages_invalidate_prior_evidence(case):
    peer = SkillsPeer()
    other = manifest(uri="skill://other/demo/SKILL.md") if case == "ambiguous" else peer.current
    peer.pages = {
        None: ([peer.current], "next"),
        "next": ([other], "next" if case == "cycle" else None),
    }
    async with connected(peer.server, handlers=enabled()) as conn:
        with mcp_conn.request_guard(lambda: None):
            await conn.list_skills()
            with pytest.raises(
                mcp_conn.McpOperationError,
                match="invalid_cursor" if case == "cycle" else "integrity",
            ):
                await conn.list_skills("next")
            with pytest.raises(mcp_conn.McpOperationError, match="stale"):
                await conn.preview_skill(URI)
    assert not peer.reads
