"""The page's own files: all there, small enough to read, obeying the page's own security rules, and
safe from whatever the agent happens to be called. The JavaScript is exercised by Node's test runner
(`tests/js`), which this file runs when Node is installed.

页面自己的文件：都在，小到可以读完，遵守页面自己的安全规则，而且不管 agent 碰巧叫什么名字，都是安全
的。JavaScript 由 Node 的测试运行器（`tests/js`）来检验，这个文件在安装了 Node 时会运行它。
"""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
import struct
import subprocess
import zlib
from contextlib import closing
from html.parser import HTMLParser
from pathlib import Path

import pytest

from personal_agent.channels.web.api import STATIC_DIR, load_assets, page_title
from personal_agent.channels.web.security import CSP
from web_fake import Web

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = sorted(path.name for path in STATIC_DIR.glob("*.js"))
HOSTILE = "\"><script>alert(1)</script>&'\\ \u00e9\u4e2d {{version}} \n"


@pytest.fixture(scope="module")
def assets():
    found, version = load_assets()
    return found, version


def url_to_name(url: str) -> str | None:
    """Which asset a root-relative URL asks for, the way the server routes them.

    一个以根为起点的相对 URL 要的是哪个资源，按服务器路由它们的方式。
    """
    path = url.split("#")[0].split("?")[0]
    if path == "/workspace":
        return "workbench.html"
    if path == "/":
        return "index.html"
    if path in ("/sw.js", "/manifest.webmanifest"):
        return path[1:]
    if path.startswith("/static/"):
        return path[len("/static/") :]
    return None


class Page(HTMLParser):
    def __init__(self, source: str) -> None:
        super().__init__(convert_charrefs=True)
        self.tags: list[tuple[str, dict[str, str | None]]] = []
        self.title = ""
        self._in_title = False
        self.script_text = ""
        self._in_script = False
        self.feed(source)

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))
        self._in_title = tag == "title"
        self._in_script = tag == "script"

    def handle_endtag(self, tag):
        self._in_title = self._in_script = False

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        if self._in_script:
            self.script_text += data

    def named(self, tag: str) -> list[dict[str, str | None]]:
        return [attrs for name, attrs in self.tags if name == tag]


def page_of(assets):
    return Page(assets[0]["index.html"].body.decode())


# ---- the look is something the page promises, so it is checked like anything else -----------------
# ---- 外观是页面所承诺的东西，所以它和别的一切一样被检查 ----
def stylesheet(assets, name: str) -> str:
    return assets[0][name].body.decode()


def rgb(value: str) -> tuple[int, int, int]:
    value = value.lstrip("#")
    if len(value) == 3:
        value = "".join(character * 2 for character in value)
    return int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)


def luminance(colour: tuple[int, int, int]) -> float:
    def channel(level: int) -> float:
        level /= 255
        return level / 12.92 if level <= 0.03928 else ((level + 0.055) / 1.055) ** 2.4

    red, green, blue = (channel(level) for level in colour)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def contrast(first: tuple[int, int, int], second: tuple[int, int, int]) -> float:
    lighter, darker = sorted((luminance(first), luminance(second)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


def palette(tokens: str) -> dict[str, tuple[tuple[int, int, int], tuple[int, int, int]]]:
    """Every colour token as (light, dark), read from the stylesheet the pages actually load.

    每个颜色令牌，写成（浅色，深色），读自页面实际加载的样式表。
    """
    colours: dict[str, tuple[tuple[int, int, int], tuple[int, int, int]]] = {}
    hex_colour = r"(#[0-9a-fA-F]{3}(?:[0-9a-fA-F]{3})?)"
    for name, light, dark in re.findall(
        rf"--([\w-]+)\s*:\s*light-dark\(\s*{hex_colour}\s*,\s*{hex_colour}\s*\)", tokens
    ):
        colours[name] = (rgb(light), rgb(dark))
    return colours


# 文字颜色，以及它被设在什么上面：普通文字需要 4.5 比 1
SURFACES = ("canvas", "surface", "surface-2", "surface-3", "sidebar", "hover", "accent-soft")
READABLE_TEXT = [
    (text, ground) for text in ("ink", "ink-2", "ink-3", "accent") for ground in SURFACES
] + [
    ("accent-ink", "accent"),
    ("accent-ink", "accent-strong"),
    ("danger", "surface"),
    ("danger", "surface-2"),
    ("danger", "danger-soft"),
    ("ok", "surface"),
    ("ok", "ok-soft"),
    ("warn", "warn-bg"),
]


@pytest.mark.parametrize("theme", [0, 1], ids=["light", "dark"])
def test_the_palette_is_readable_in_both_themes(assets, theme):
    colours = palette(stylesheet(assets, "tokens.css"))
    for text, ground in READABLE_TEXT:
        ratio = contrast(colours[text][theme], colours[ground][theme])
        assert ratio >= 4.5, f"{text} on {ground} is {ratio:.2f} to 1"
    for ground in SURFACES:
        ratio = contrast(colours["focus"][theme], colours[ground][theme])
        assert ratio >= 3.0, f"focus on {ground} is {ratio:.2f} to 1"
    # 叶子永远不是文字，但它必须被看到
    for ground in ("canvas", "surface"):  # the leaf is never text, but it has to be seen
        ratio = contrast(colours["leaf"][theme], colours[ground][theme])
        assert ratio >= 3.0, f"the leaf on {ground} is {ratio:.2f} to 1"


def test_the_icon_tile_keeps_its_mark_readable(assets):
    tokens = stylesheet(assets, "tokens.css")
    tile = dict(re.findall(r"--(tile-[\w-]+)\s*:\s*(#[0-9a-fA-F]{6})\s*;", tokens))
    # 在两个主题里都是深色，所以一项检查就够了
    for ground in ("tile-from", "tile-via", "tile-to"):  # dark in both themes, so one check does
        for mark in ("tile-ink", "tile-leaf"):
            ratio = contrast(rgb(tile[mark]), rgb(tile[ground]))
            assert ratio >= 3.0, f"{mark} on {ground} is {ratio:.2f} to 1"


def test_a_browser_without_light_dark_gets_exactly_the_light_theme(assets):
    tokens = stylesheet(assets, "tokens.css")
    colours = palette(tokens)
    plain = dict(
        re.findall(r"--([\w-]+)\s*:\s*(#[0-9a-fA-F]{3,6})\s*;", tokens[: tokens.index("@supports")])
    )
    assert plain, "the fallback palette is missing"
    assert colours.keys() <= plain.keys(), colours.keys() - plain.keys()
    for name, (light, _dark) in colours.items():
        assert rgb(plain[name]) == light, (
            f"--{name} falls back to a colour the light theme does not use"
        )


def styles_of(assets) -> dict[str, str]:
    """Every stylesheet the pages load, without its comments.

    页面加载的每一份样式表，去掉它的注释。
    """
    return {
        name: re.sub(r"/\*.*?\*/", "", asset.body.decode(), flags=re.S)
        for name, asset in assets[0].items()
        if name.endswith(".css")
    }


def test_type_uses_the_three_shared_weights(assets):
    shared = {"var(--w-regular)", "var(--w-medium)", "var(--w-strong)"}
    for name, text in styles_of(assets).items():
        if name == "tokens.css":
            continue
        for weight in re.findall(r"font-weight:\s*([^;]+);", text):
            assert weight.strip() in shared, (
                f"{name}: font-weight {weight.strip()} is off the scale"
            )


def test_colour_is_only_ever_chosen_in_the_tokens(assets):
    for name, text in styles_of(assets).items():
        if name == "tokens.css":
            continue
        for value in re.findall(r"[\w-]+\s*:\s*([^;{}]+);", text):
            found = re.findall(r"#[0-9a-fA-F]{3,8}\b|\b(?:rgba?|hsla?|oklch|oklab)\(", value)
            assert not found, f"{name}: a colour of its own ({found[0]}) in `{value.strip()}`"


def test_every_variable_a_stylesheet_reads_is_defined(assets):
    styles = styles_of(assets)
    defined = {name for text in styles.values() for name in re.findall(r"(--[\w-]+)\s*:", text)}
    # 有几个在页面运行时被设置（一个面板的拖动）
    for name, asset in assets[0].items():  # a few are set while the page runs (a sheet's drag)
        if name.endswith(".js"):
            defined |= set(re.findall(r'setProperty\??\.?\(\s*"(--[\w-]+)"', asset.body.decode()))
    for file, text in styles.items():
        for used in re.findall(r"var\((--[\w-]+)", text):
            assert used in defined, f"{file}: var({used}) is not defined anywhere"


def test_only_the_leaf_is_allowed_to_overshoot(assets):
    for name, text in styles_of(assets).items():
        if name == "tokens.css":
            continue
        for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", text):
            if "var(--spring-leaf)" in body:
                assert "leaf" in selector, f"{name}: `{selector.strip()}` should not bounce"


def rules_of(text: str) -> list[tuple[str, str]]:
    """The style rules of a stylesheet that has no comments, those inside `@media` and `@supports` too.

    一份没有注释的样式表里的规则，`@media` 和 `@supports` 里面的也算。
    """
    found: list[tuple[str, str]] = []
    position = 0
    while (start := text.find("{", position)) >= 0:
        selector = " ".join(text[position:start].split())
        depth, end = 1, start + 1
        while depth and end < len(text):
            depth += {"{": 1, "}": -1}.get(text[end], 0)
            end += 1
        body = text[start + 1 : end - 1]
        if selector.startswith(("@media", "@supports", "@container", "@layer")):
            found.extend(rules_of(body))
        elif not selector.startswith("@"):
            found.append((selector, body))
        position = end
    return found


def test_a_pseudo_element_that_is_placed_has_an_element_to_be_placed_against(assets):
    """`position: absolute` on a `::before` or `::after` is measured from the nearest positioned
    element. If its owner is not one, a larger tap area or a connecting line is measured from
    something far away: the "go" button of a task row once swallowed every tap on the whole row.

    `::before` 或 `::after` 上的 `position: absolute`，是从最近的有定位的元素量起的。它的主人如果
    不是，更大的点击区域或者连接线，就会从远处的某个东西量起：任务行上的「去处理」按钮，就曾经吞掉过
    整行的每一次点击。
    """
    state = re.compile(
        r":(?:not|is|where|nth-child)\([^)]*\)|:(?:hover|focus|focus-visible|active|first-child|last-child)"
    )
    for name, text in styles_of(assets).items():
        rules = rules_of(text)
        anchored = {
            state.sub("", part.strip())
            for selector, body in rules
            if re.search(r"position:\s*(?:relative|absolute|fixed|sticky)", body)
            for part in selector.split(",")
            if "::" not in part
        }
        for selector, body in rules:
            if not re.search(r"position:\s*(?:absolute|fixed)", body):
                continue
            for part in selector.split(","):
                owner = re.match(r"(.*?)::(?:before|after)$", part.strip())
                if owner:
                    assert state.sub("", owner.group(1)) in anchored, (
                        f"{name}: `{part.strip()}` is placed against an element that is not positioned"
                    )


@pytest.mark.parametrize("name", ["index.html", "workbench.html"])
def test_every_page_starts_from_the_shared_tokens(assets, name):
    links = [
        attrs["href"] or ""
        for attrs in Page(assets[0][name].body.decode()).named("link")
        if attrs.get("rel") == "stylesheet"
    ]
    assert links and links[0].split("?")[0] == "/static/tokens.css", links


def test_motion_is_never_forced_on_people_who_asked_for_less(assets):
    tokens = stylesheet(assets, "tokens.css")
    reduced = re.search(
        r"@media \(prefers-reduced-motion: reduce\) \{\s*\*,\s*\*::before,\s*\*::after \{(.*?)\}",
        tokens,
        re.S,
    )
    assert reduced, "one rule has to slow every animation and transition down for those who ask"
    for declaration in (
        "animation-duration: 0.001ms !important",
        "transition-duration: 0.001ms !important",
    ):
        assert declaration in reduced.group(1)
    for name, asset in assets[0].items():
        if not name.endswith(".css"):
            continue
        text = asset.body.decode()
        assert not re.search(r"animation(?:-iteration-count)?\s*:[^;{}]*\binfinite\b", text), name
        for match in re.finditer(r"@view-transition", text):
            before = text[: match.start()]
            assert "(prefers-reduced-motion: no-preference)" in before[before.rindex("@media") :], (
                f"{name}: cross-page transitions are only for people who welcome motion"
            )


def test_both_pages_share_keyboard_focus_touch_targets_and_safe_areas(assets):
    tokens = styles_of(assets)["tokens.css"]
    assert re.search(r":focus-visible\s*\{[^}]*outline:\s*2px solid var\(--focus\)", tokens)
    assert "(forced-colors: active)" in tokens and "(prefers-contrast: more)" in tokens
    for edge in ("left", "right", "top", "bottom"):
        assert f"env(safe-area-inset-{edge}" in tokens
    assert re.search(r"--control-h:\s*max\(44px,\s*[\d.]+rem\)", tokens)
    durations = dict(re.findall(r"--t-(fast|base|slow):\s*(\d+)ms", tokens))
    assert 120 <= int(durations["fast"]) <= int(durations["base"]) <= int(durations["slow"]) <= 220


def test_the_narrow_drawer_keeps_horizontal_drags_for_itself(assets):
    shell = stylesheet(assets, "product-shell.css")
    narrow = re.sub(r"/\*.*?\*/", "", shell[shell.index("@media (max-width: 820px)") :], flags=re.S)
    rule = re.search(r"([^{}]+)\{\s*touch-action: pan-y pinch-zoom;\s*\}", narrow)
    assert rule, (
        "without this the browser claims the horizontal drag and the swipe never reaches the drawer"
    )
    selectors = {selector.strip() for selector in rule.group(1).split(",")}
    # Opening needs the page's own surfaces to stay with the drawer; closing needs the drawer and the
    # veil over the page too (a swipe closed was once claimed by the browser because they were missing).
    # 打开时，需要页面自己的那些表面，跟抽屉待在一起；关闭时，还需要抽屉和页面上的那层幕布（一次滑动
    # 关闭，曾经被浏览器占去，因为它们不在）。
    assert {
        ".product-main",
        ".log",
        ".shell",
        ".product-drawer",
        ".product-drawer-overlay",
    } <= selectors


# ---- everything it needs is there ---------------------------------------------------------------
# ---- 它需要的一切都在那里 ----
def test_the_page_is_made_of_exactly_the_expected_files(assets):
    assert sorted(assets[0]) == [
        "activity.js",
        "api.js",
        "app.js",
        "apple-touch-icon.png",
        "assistant.css",
        "assistant.js",
        "audio-metadata.js",
        "chat-layout.js",
        "chat-memory.js",
        "format.js",
        "icon-192.png",
        "icon-512.png",
        "icon-maskable-512.png",
        "icon.svg",
        "index.html",
        "manifest.webmanifest",
        "markdown-parser.js",
        "md.js",
        "media.js",
        "memory.css",
        "memory.js",
        "obsidian.css",
        "obsidian.js",
        "orchestration.css",
        "orchestration.js",
        "pairing-swifts.webp",
        "product-shell.css",
        "product-shell.js",
        "query.js",
        "sheet.js",
        "store.js",
        "style.css",
        "sw.js",
        "task-model.js",
        "tokens.css",
        "vault.js",
        "workbench.css",
        "workbench.html",
        "workbench.js",
    ]


@pytest.mark.parametrize("name", ["index.html", "workbench.html"])
def test_every_file_the_page_asks_for_is_served(assets, name):
    found, _ = assets
    page = Page(found[name].body.decode())
    wanted = [a["href"] for a in page.named("link") if a.get("href")]
    wanted += [a["src"] for a in page.named("script") if a.get("src")]
    assert len(wanted) >= 5
    for url in wanted:
        assert url.startswith("/") and not url.startswith("//"), f"{url} is not on this origin"
        assert url_to_name(url) in found, f"{url} is not served"


@pytest.mark.parametrize("name", ["index.html", "workbench.html"])
def test_both_entry_points_share_the_theme_and_allow_phone_zoom(assets, name):
    page = Page(assets[0][name].body.decode())
    fields = page.named("meta")
    [viewport] = [item["content"] for item in fields if item.get("name") == "viewport"]
    options = dict(part.strip().split("=", 1) for part in viewport.split(","))
    assert options["width"] == "device-width" and options["viewport-fit"] == "cover"
    assert float(options["initial-scale"]) == 1
    assert options.get("user-scalable", "yes").lower() in {"yes", "1"}
    assert "maximum-scale" not in options
    [scheme] = [item["content"] for item in fields if item.get("name") == "color-scheme"]
    assert set(scheme.split()) == {"light", "dark"}
    canvas = palette(stylesheet(assets, "tokens.css"))["canvas"]
    for theme, expected in zip(("light", "dark"), canvas, strict=True):
        [colour] = [
            item["content"]
            for item in fields
            if item.get("name") == "theme-color"
            and re.fullmatch(rf"\(prefers-color-scheme:\s*{theme}\)", item.get("media", ""))
        ]
        assert rgb(colour) == expected
    ids = [attrs["id"] for _, attrs in page.tags if "id" in attrs]
    assert all(ids) and len(ids) == len(set(ids))


def test_every_script_the_page_imports_is_served(assets):
    found, _ = assets
    imports = 0
    for name, asset in found.items():
        if not name.endswith(".js") or name == "sw.js":
            continue
        for target in re.findall(r"""from\s+["']\./([\w.-]+)["']""", asset.body.decode()):
            imports += 1
            assert target in found, f"{name} imports ./{target}"
    assert imports >= 5


def shell_urls(assets) -> list[str]:
    source = assets[0]["sw.js"].body.decode()
    shell = re.search(r"const SHELL = \[(.*?)\];", source, re.S).group(1)
    return re.findall(r"""["'`]([^"'`]+)["'`]""", shell)


def test_the_service_worker_keeps_only_files_that_exist(assets):
    found, _ = assets
    urls = shell_urls(assets)
    assert "/" in urls and len(urls) >= 8
    assert len(urls) == len(set(urls))
    for url in urls:
        assert "#" not in url and ("?" not in url or url.split("?", 1)[1] == "v=${VERSION}")
        assert url_to_name(url.replace("${VERSION}", "x")) in found, url


def test_the_service_worker_keeps_every_script_the_page_needs_to_start(assets):
    found, _ = assets
    kept = {url_to_name(url) for url in shell_urls(assets)}
    needed = {name for name in found if name.endswith(".js") and name != "sw.js"}
    assert needed <= kept


def test_offline_shell_includes_both_pages_their_styles_and_every_installed_icon(assets):
    found, _ = assets
    cached = {url_to_name(url) for url in shell_urls(assets)}
    needed = {"index.html", "workbench.html", "manifest.webmanifest"}
    for name in ("index.html", "workbench.html"):
        page = Page(found[name].body.decode())
        needed.update(url_to_name(tag["href"]) for tag in page.named("link") if "href" in tag)
    manifest = json.loads(found["manifest.webmanifest"].body)
    needed.update(url_to_name(icon["src"]) for icon in manifest["icons"])
    assert None not in cached and None not in needed
    assert needed <= cached, needed - cached


def test_memory_assets_are_public_but_the_personal_routes_are_never_cached(assets, make_app):
    found, _ = assets
    shell = [url_to_name(url) for url in shell_urls(assets)]
    names = ("chat-memory.js", "memory.js", "memory.css")
    assert all(shell.count(name) == 1 for name in names)
    for page in ("index.html", "workbench.html"):
        links = Page(found[page].body.decode()).named("link")
        assert any(
            tag.get("rel") == "stylesheet" and url_to_name(tag["href"]) == "memory.css"
            for tag in links
        )

    # Exercise the actual static and private routes before and after pairing.
    # 公开资源可以复用，配对前的拒绝和配对后的私人响应都不能缓存。
    web = Web(make_app())
    with closing(web.client) as client:
        for name in names:
            path, asset = f"/static/{name}", found[name]
            served = client.get(path)
            assert served.status_code == 200 and served.content == asset.body
            assert served.headers["content-type"] == asset.content_type
            assert served.headers["x-content-type-options"] == "nosniff"
            assert served.headers["etag"] == asset.etag
            cached = client.get(path, headers={"If-None-Match": asset.etag})
            assert cached.status_code == 304 and not cached.content

        api = "/api/v3/memory"
        params = {}
        for status in (401, 403, 200):
            if status == 403:
                web.pair()
            if status == 200:
                session = client.get("/api/session").json()
                params = {"space": session["space_id"], "page_context": session["page_context"]}
            response = client.get(
                api, params=params, headers={"If-None-Match": found["memory.js"].etag}
            )
            assert response.status_code == status
            assert "no-store" in response.headers["cache-control"]
            assert "etag" not in response.headers
            if status == 200:
                assert response.json() == {"enabled": False, "version": 0}


def test_note_tools_only_cache_public_assets_and_use_the_same_origin_api(assets):
    found, _ = assets
    cached = {url_to_name(url) for url in shell_urls(assets)}
    assert {"obsidian.js", "obsidian.css"} <= cached
    source = COMMENTS.sub(" ", found["obsidian.js"].body.decode())
    assert "/api/v3/obsidian" in source
    assert not re.search(r"\b(?:fetch|EventSource|WebSocket|sendBeacon|setInterval)\s*\(", source)
    # The expandable setup guide may name three deployment settings. Never accept their
    # values, a key/value mapping, or a way to collect credentials in the browser.
    # 展开的接入说明可列出三个部署变量名。网页不接收变量值、键值映射或凭据。
    prefix = "PA_OBSIDIAN_REMOTE_"
    names = re.findall(r"""(["'])(PA_OBSIDIAN_REMOTE_(?:URL|TOKEN|FOLDER))\1(?!\s*[:+=])""", source)
    assert len(names) == source.upper().count(prefix)
    if names:
        assert sorted(name for _, name in names) == [
            prefix + key for key in ("FOLDER", "TOKEN", "URL")
        ]
    assert not re.search(r"\bAuthorization\b|\bBearer\s", source, re.I)
    assert not re.search(r"/api/v3/obsidian[^\s\"`']*\?", source)
    assert "obsidian.js" in found["workbench.js"].body.decode()
    assert "obsidian.css" in found["workbench.html"].body.decode()


def test_the_manifest_is_valid_and_its_icons_are_real_pictures_of_the_size_it_claims(assets):
    found, _ = assets
    manifest = json.loads(found["manifest.webmanifest"].body)
    assert manifest["display"] == "standalone" and manifest["start_url"] == "/"
    assert manifest["id"] == manifest["scope"] == "/"
    light = palette(stylesheet(assets, "tokens.css"))["canvas"][0]
    assert rgb(manifest["theme_color"]) == rgb(manifest["background_color"]) == light
    assert manifest["name"] == manifest["short_name"] == "栖序"
    purposes = {(i["sizes"], i.get("purpose")) for i in manifest["icons"]}
    assert {("192x192", "any"), ("512x512", "any"), ("512x512", "maskable")} <= purposes
    for icon in manifest["icons"]:
        assert icon["type"] == "image/png"
        body = found[url_to_name(icon["src"])].body
        assert body[:8] == b"\x89PNG\r\n\x1a\n"
        width, height = struct.unpack(">II", body[16:24])
        assert f"{width}x{height}" == icon["sizes"], icon["src"]


def test_the_home_screen_icon_for_ios_is_a_180_pixel_picture(assets):
    found, _ = assets
    page = page_of(assets)
    metadata = {tag.get("name"): tag.get("content") for tag in page.named("meta")}
    assert metadata["apple-mobile-web-app-capable"] == metadata["mobile-web-app-capable"] == "yes"
    assert metadata["apple-mobile-web-app-title"] == "栖序"
    assert [tag.get("href") for tag in page.named("link") if tag.get("rel") == "manifest"] == [
        "/manifest.webmanifest"
    ]
    link = next(a for a in page.named("link") if a.get("rel") == "apple-touch-icon")
    body = found[url_to_name(link["href"])].body
    assert body[:8] == b"\x89PNG\r\n\x1a\n" and struct.unpack(">II", body[16:24]) == (180, 180)


def png_chunks(body: bytes) -> list[tuple[bytes, bytes]]:
    assert body[:8] == b"\x89PNG\r\n\x1a\n"
    offset = 8
    chunks = []
    while offset < len(body):
        length, kind = struct.unpack_from(">I4s", body, offset)
        end = offset + 8 + length
        assert kind in {b"IHDR", b"IDAT", b"IEND"}, "unexpected PNG metadata or extension"
        assert zlib.crc32(body[offset + 4 : end]) == struct.unpack_from(">I", body, end)[0]
        chunks.append((kind, body[offset + 8 : end]))
        offset = end + 4
    assert chunks[0][0] == b"IHDR" and chunks[-1] == (b"IEND", b"")
    assert len(chunks) >= 3 and all(kind == b"IDAT" for kind, _ in chunks[1:-1])
    return chunks


def test_pairing_art_is_a_small_transparent_image_loaded_only_on_demand(assets, make_app):
    found, _ = assets
    name = "pairing-swifts.webp"
    art = found[name]
    assert art.content_type == "image/webp" and len(art.body) <= 120 * 1024
    client = Web(make_app()).client
    response = client.get(f"/static/{name}")
    assert response.status_code == 200 and response.content == art.body
    assert response.headers["content-type"] == art.content_type
    assert response.headers["x-content-type-options"] == "nosniff"
    assert client.get(f"/static/{name}", headers={"If-None-Match": art.etag}).status_code == 304
    # A single still frame with transparency, no EXIF, profile, XMP or trailing data.
    # 单张透明静帧，不携带 EXIF、颜色配置、XMP 或尾部数据。
    body = response.content
    assert struct.unpack_from("<4sI4s", body) == (b"RIFF", len(body) - 8, b"WEBP")
    offset = 12
    chunks = []
    while offset < len(body):
        kind, size = struct.unpack_from("<4sI", body, offset)
        assert size > 0
        chunks.append((kind, body[offset + 8 : offset + 8 + size]))
        offset += 8 + size + (size % 2)
    assert offset == len(body)
    assert [kind for kind, _ in chunks] == [b"VP8X", b"ALPH", b"VP8 "]
    header, frame = chunks[0][1], chunks[-1][1]
    assert len(header) == 10 and header[:4] == b"\x10\0\0\0"
    assert all(int.from_bytes(header[i : i + 3], "little") + 1 == 720 for i in (4, 7))
    assert frame[3:6] == b"\x9d\x01\x2a" and struct.unpack_from("<HH", frame, 6) == (720, 720)
    assert name not in {url_to_name(url) for url in shell_urls(assets)}
    for path, asset in found.items():
        if path.endswith((".html", ".css", ".webmanifest")):
            assert name not in asset.body.decode(), f"{path} loads the pairing art for everyone"
    for path in ("app.js", "workbench.js"):
        assert f"/static/{name}" in found[path].body.decode()
    page = Page(found["workbench.html"].body.decode())
    [image] = [item for item in page.named("img") if item.get("id") == "login-swifts"]
    assert image.get("alt") == "" and "src" not in image


def test_the_png_icons_are_what_the_script_draws_from_the_svg():
    """So that a changed icon.svg can't leave stale pictures behind (or a rerun undo it).

    这样，一个改过的 icon.svg 就不会留下过期的图片（重新运行也不会把它撤销）。
    """
    spec = importlib.util.spec_from_file_location("make_icons", ROOT / "scripts/make_icons.py")
    assert spec and spec.loader
    drawing = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(drawing)

    def pixels(body: bytes) -> bytes:
        return zlib.decompress(b"".join(data for kind, data in png_chunks(body) if kind == b"IDAT"))

    for name, size, bleed in drawing.ICONS:
        drawn = drawing.render(STATIC_DIR / "icon.svg", size, bleed=bleed)
        committed = pixels((STATIC_DIR / name).read_bytes())
        assert len(committed) == len(drawn), name
        # Float rounding can differ by a level between machines; a different picture differs a lot.
        # 浮点数的舍入，在不同的机器之间可能差一个等级；一幅不同的图，差别会大得多。
        worst = max(abs(a - b) for a, b in zip(committed, drawn, strict=True))
        assert worst <= 1, (
            f"{name} is out of step with icon.svg: uv run python scripts/make_icons.py"
        )


def test_the_svg_icon_is_a_picture_and_nothing_that_could_run(assets):
    svg = assets[0]["icon.svg"].body.decode().lower()
    assert svg.lstrip().startswith(("<svg", "<?xml"))
    for bad in ("<script", "onload", "onclick", "javascript:", "<foreignobject", "href="):
        assert bad not in svg


def test_served_types_match_the_files(assets):
    types = {name: asset.content_type for name, asset in assets[0].items()}
    assert types["app.js"].startswith("text/javascript")
    assert types["style.css"].startswith("text/css")
    assert types["index.html"].startswith("text/html")
    assert types["manifest.webmanifest"] == "application/manifest+json"
    assert types["icon.svg"] == "image/svg+xml" and types["icon-192.png"] == "image/png"


# ---- the page obeys its own security policy ------------------------------------------------------------
# ---- 页面遵守它自己的安全策略 ----
@pytest.mark.parametrize("name", ["index.html", "workbench.html"])
def test_the_page_has_no_inline_script_style_or_event_handler_for_the_policy_to_forbid(
    assets, name
):
    page = Page(assets[0][name].body.decode())
    scripts = page.named("script")
    assert [s.get("type") for s in scripts] == ["module"] and all(s.get("src") for s in scripts)
    assert not page.script_text.strip()
    assert not page.named("style") and not page.named("iframe") and not page.named("object")
    assert not page.named("embed") and not page.named("base")
    if name == "index.html":
        assert not page.named("form")
    else:
        assert not any(form.get("action") for form in page.named("form"))
    for tag, attrs in page.tags:
        for name, value in attrs.items():
            assert not name.startswith("on"), f"<{tag} {name}>"
            assert name != "style", f"<{tag} style=...> is blocked by the policy"
            assert "javascript:" not in (value or "").lower()


def test_the_policy_allows_nothing_remote_and_no_inline_code():
    directives = dict(part.split(" ", 1) for part in CSP.split("; "))
    assert directives["default-src"] == "'none'"
    for name in (
        "script-src",
        "style-src",
        "connect-src",
        "font-src",
        "worker-src",
        "manifest-src",
    ):
        assert directives[name] == "'self'", name
    assert directives["img-src"].split() == ["'self'", "blob:", "data:"]
    assert "unsafe" not in CSP and "http" not in CSP and "*" not in CSP


def test_the_files_name_no_address_but_this_server(assets):
    # 一个从不被抓取的 XML 名字
    namespace = "http://www.w3.org/2000/svg"  # an XML name that is never fetched
    for name, asset in assets[0].items():
        if name.endswith((".js", ".css", ".html", ".webmanifest")):
            for url in re.findall(r"https?://[\w.\-/%:~?#=&@]+", asset.body.decode()):
                assert url == namespace, f"{name} mentions {url}"


COMMENTS = re.compile(r"(^|\s)//[^\n]*|/\*.*?\*/", re.S)
FORBIDDEN_CODE = [
    "innerHTML",
    "outerHTML",
    "insertAdjacentHTML",
    "document.write",
    "eval(",
    "new Function",
    'setTimeout("',
    'setInterval("',
    "srcdoc",
    "javascript:",
    'setAttribute("style"',
    "importScripts",
    "XMLHttpRequest",
    "WebSocket",
    "postMessage",
    'localStorage.setItem("token',
]


@pytest.mark.parametrize("name", SCRIPTS)
def test_the_scripts_never_turn_text_into_markup_or_code(assets, name):
    code = COMMENTS.sub(" ", assets[0][name].body.decode())
    if name == "markdown-parser.js":
        # Upstream mdurl explicitly lists JavaScript among hostless protocols. Match only that
        # exact two-entry data table; keep all executable sinks and other scheme literals banned.
        # DOM-level malicious/encoded link tests still require the app's safeUrl whitelist.
        # 上游的 mdurl 明确把 JavaScript 列在无主机的协议里。只匹配那一张恰好两个条目的数据表；所有
        # 可执行的接收点和其他协议字面量，依然禁止。DOM 层面的恶意/编码链接测试，仍然需要应用的
        # safeUrl 白名单。
        code, tables = re.subn(r'\bjavascript: !0,\s*"javascript:": !0', "", code)
        assert tables == 1
    for bad in FORBIDDEN_CODE:
        assert bad not in code, f"{name} uses {bad}"


def test_bundled_adapters_are_complete_browser_modules(assets):
    for name in ("query.js", "markdown-parser.js"):
        code = assets[0][name].body.decode()
        # 光靠 Node 测试，会把这个浏览器崩溃藏起来
        assert "process.env" not in code  # Node tests alone would hide this browser crash
        assert not re.search(r"\b(?:from|import)\s*\(?\s*['\"](?:@|node:|https?:)", code)
        assert len(code) < 200_000


def test_the_page_keeps_nothing_secret_where_a_script_could_read_it(assets):
    # Only appearance and panel state may survive a session. Check optional chaining and
    # named constants as well so that adding a new key cannot silently bypass this check.
    # 只有外观和面板状态可以跨会话保留。可选链和具名常量也要查，以免新键被漏掉。
    allowed = {
        "app.js": {"pa-theme"},
        "product-shell.js": {"pa-theme", "pa-navigation"},
        "chat-layout.js": {"pa-tasks-panel"},
    }
    access = re.compile(
        r"""\blocalStorage\??\.(?:set|get|remove)Item\(\s*["']([^"']+)["']\s*[,)]"""
    )
    for name in SCRIPTS:
        code = COMMENTS.sub(" ", assets[0][name].body.decode())
        assert not re.search(r"document\.cookie|\b(?:indexedDB|sessionStorage)\b", code), name
        if name == "chat-layout.js":
            [key] = re.findall(r"""\bconst STORE_KEY\s*=\s*["']([^"']+)["']""", code)
            code = re.sub(r"\bSTORE_KEY\b", json.dumps(key), code)
        keys = access.findall(code)
        assert len(keys) == len(re.findall(r"\blocalStorage\b", code)), name
        assert set(keys) == allowed.get(name, set()), name


# ---- the agent's name cannot break out of the page or its manifest ----------------------------------------
# ---- agent 的名字，不能冲破页面或它的清单 ----
def test_a_hostile_agent_name_is_text_in_the_page_and_never_markup():
    found, _ = load_assets(agent=HOSTILE)
    page = Page(found["index.html"].body.decode())
    assert page.title == HOSTILE + " · 栖序"
    titles = [
        a["content"] for a in page.named("meta") if a.get("name") == "apple-mobile-web-app-title"
    ]
    assert titles == [
        "栖序"
        # 主屏幕上的标签属于产品，不管 agent 叫什么
    ]  # the home-screen label is the product's, whatever the agent is called
    assert [s.get("src") for s in page.named("script")] == [
        next(s["src"] for s in page.named("script"))
    ]
    assert not page.script_text.strip()
    assert b"<script>alert" not in found["index.html"].body


def test_the_agent_name_stays_out_of_the_manifest():
    found, _ = load_assets(agent=HOSTILE)
    manifest = json.loads(found["manifest.webmanifest"].body)
    assert manifest["name"] == manifest["short_name"] == "栖序"
    assert len(manifest["icons"]) == 3  # nothing else in the file moved / 文件里别的东西都没动


def test_the_name_is_never_read_as_a_placeholder_itself():
    found, version = load_assets(agent="{{version}}")
    assert Page(found["index.html"].body.decode()).title == "{{version}} · 栖序"
    assert version != "{{version}}"


def test_the_tab_is_titled_with_the_product_and_the_agent_name_comes_first():
    assert page_title("Sam") == "Sam · 栖序"
    # 一个以产品命名的 agent，不会被说两遍
    assert page_title("栖序") == "栖序"  # an agent named after the product is not said twice
    assert page_title("") == "栖序"


def test_no_placeholder_is_left_unfilled(assets):
    for name in ("index.html", "sw.js", "manifest.webmanifest"):
        assert b"{{" not in assets[0][name].body, name


# ---- the version: changes when anything the page shows changes ------------------------------------------------
# ---- 版本：页面显示的任何东西变了，它就会变 ----
def test_the_version_is_stable_for_the_same_files_and_name():
    assert load_assets(agent="Sam")[1] == load_assets(agent="Sam")[1]
    assert re.fullmatch(r"[0-9a-f]{12}", load_assets(agent="Sam")[1])


def test_a_different_name_is_a_different_version_so_phones_fetch_the_page_again():
    one, version_one = load_assets(agent="Sam")
    two, version_two = load_assets(agent="Grace")
    assert version_one != version_two
    assert one["index.html"].etag != two["index.html"].etag
    # 工作者的缓存名跟着它一起变
    assert one["sw.js"].etag != two["sw.js"].etag  # the worker's cache name moves with it


def test_changing_any_file_changes_the_version(tmp_path):
    copy = tmp_path / "static"
    shutil.copytree(STATIC_DIR, copy)
    before = load_assets(copy, agent="Sam")[1]
    (copy / "style.css").write_text((copy / "style.css").read_text() + "\n/* edit */\n")
    assert load_assets(copy, agent="Sam")[1] != before


def test_the_version_is_what_the_page_and_its_worker_carry(assets):
    found, version = assets
    page = page_of(assets)
    urls = [a["href"] for a in page.named("link") if "style.css" in (a.get("href") or "")]
    urls += [a["src"] for a in page.named("script")]
    assert urls and all(u.endswith(f"?v={version}") for u in urls)
    assert f'const VERSION = "{version}"' in found["sw.js"].body.decode()


def test_every_file_has_its_own_validator_so_unchanged_files_are_not_resent(assets):
    etags = [a.etag for a in assets[0].values()]
    assert all(re.fullmatch(r'"[0-9a-f]{20}"', e) for e in etags)
    assert len(set(etags)) == len(etags)


def test_hidden_files_and_unknown_kinds_in_the_folder_are_not_served(tmp_path):
    copy = tmp_path / "static"
    shutil.copytree(STATIC_DIR, copy)
    (copy / ".secret.js").write_text("nope")
    (copy / "notes.txt").write_text("nope")
    (copy / "backup.js~").write_text("nope")
    found, _ = load_assets(copy)
    assert ".secret.js" not in found and "notes.txt" not in found and "backup.js~" not in found


# ---- the scripts run under Node's test runner -------------------------------------------------------------------
# ---- 这些脚本在 Node 的测试运行器下运行 ----
def node_major() -> int | None:
    node = shutil.which("node")
    if not node:
        return None
    out = subprocess.run([node, "--version"], capture_output=True, text=True, check=False).stdout
    match = re.match(r"v(\d+)", out.strip())
    return int(match.group(1)) if match else None


needs_node = pytest.mark.skipif(
    (node_major() or 0) < 22, reason="the page's script tests need Node 22 or newer"
)


@needs_node
@pytest.mark.parametrize("name", SCRIPTS)
def test_every_script_parses(name):
    result = subprocess.run(
        ["node", "--check", str(STATIC_DIR / name)], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr


@needs_node
def test_the_scripts_own_tests_pass():
    result = subprocess.run(
        ["node", "--test", "--test-reporter=tap", "./tests/js/*.test.mjs"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-2000:]
    passed = re.search(r"# pass (\d+)", result.stdout)
    # 一个什么也没匹配上的 glob，也会“通过”
    assert passed and int(passed.group(1)) >= 70  # a glob that matched nothing would also "pass"
