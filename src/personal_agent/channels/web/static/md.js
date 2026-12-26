// markdown-it supplies bounded syntax tokens. This renderer only constructs allowlisted DOM
// elements with textContent: it never consumes HTML and never loads a model-supplied image.
// markdown-it 提供有界的语法 token。这个渲染器只构造白名单里的 DOM 元素，并用 textContent：它从不消
// 费 HTML，也从不加载模型提供的图片。
import { MAX_CHARS, parseInline, parseMarkdown, safeUrl } from "./markdown-parser.js";
export { MAX_CHARS, parseInline, parseMarkdown, safeUrl };

// ---------------------------------------------------------------------------------------------
// DOM
// ---------------------------------------------------------------------------------------------
function el(doc, tag, className, ...kids) {
  const node = doc.createElement(tag);
  if (className) node.setAttribute("class", className);
  for (const kid of kids) node.append(kid);
  return node;
}

const text = (doc, value) => doc.createTextNode(value);

function plain(nodes) {
  return nodes
    .map((n) => (n.kids ? plain(n.kids) : n.t === "text" || n.t === "code" ? n.v : n.t === "br" ? " " : ""))
    .join("");
}

function inlineNodes(doc, nodes, plainLinks) {
  const out = [];
  for (const node of nodes) {
    switch (node.t) {
      case "text":
        out.push(text(doc, node.v));
        break;
      case "br":
        out.push(el(doc, "br"));
        break;
      case "code": {
        const code = el(doc, "code", "inline");
        code.textContent = node.v;
        out.push(code);
        break;
      }
      case "strong":
      case "em":
      case "del":
        out.push(el(doc, node.t, "", ...inlineNodes(doc, node.kids, plainLinks)));
        break;
      case "link": {
        if (plainLinks) {
          out.push(text(doc, plain(node.kids)));
          break;
        }
        const href = safeUrl(node.href);
        const kids = inlineNodes(doc, node.kids, plainLinks);
        if (href === null) {
          out.push(...kids);
          break;
        }
        const link = el(doc, "a", "", ...kids);
        link.setAttribute("href", href);
        link.setAttribute("target", "_blank");
        link.setAttribute("rel", "noopener noreferrer nofollow");
        out.push(link);
        const url = new URL(href);
        if (url.protocol !== "mailto:" && plain(node.kids).trim() !== node.href.trim()) {
          // where it really goes, in case the words say something else
          // 它真正去往的地方，以防文字说的是别的
          const host = el(doc, "span", "host");
          host.textContent = url.hostname.replace(/^www\./, "");
          out.push(host);
        }
        break;
      }
      case "image": {
        if (plainLinks) {
          out.push(text(doc, node.alt || "图片"));
          break;
        }
        // never loaded: only said what it was, and where
        // 从不加载：只说明它是什么，和它在哪里
        const href = safeUrl(node.href);
        const label = el(doc, "span", "image-ref");
        label.textContent = node.alt ? `图片：${node.alt}` : "图片";
        if (href) {
          const link = el(doc, "a", "", label);
          link.setAttribute("href", href);
          link.setAttribute("target", "_blank");
          link.setAttribute("rel", "noopener noreferrer nofollow");
          out.push(link);
        } else {
          out.push(label);
        }
        break;
      }
      default:
        break;
    }
  }
  return out;
}

function blockNodes(doc, blocks, plainLinks) {
  const out = [];
  for (const block of blocks) {
    switch (block.type) {
      case "p":
        out.push(el(doc, "p", "", ...inlineNodes(doc, block.inline, plainLinks)));
        break;
      case "h":
        out.push(el(doc, `h${Math.min(block.level + 1, 6)}`, "", ...inlineNodes(doc, block.inline, plainLinks)));
        break;
      case "hr":
        out.push(el(doc, "hr"));
        break;
      case "quote":
        out.push(el(doc, "blockquote", "", ...blockNodes(doc, block.blocks, plainLinks)));
        break;
      case "code": {
        const bar = el(doc, "div", "code-bar");
        const lang = el(doc, "span", "lang");
        lang.textContent = block.lang;
        const copy = el(doc, "button", "copy");
        copy.setAttribute("type", "button");
        copy.setAttribute("data-copy", "");
        copy.setAttribute("aria-label", "复制代码");
        copy.textContent = "复制";
        bar.append(lang, copy);
        const code = el(doc, "code", "");
        code.textContent = block.text;
        const pre = el(doc, "pre", "", code);
        pre.setAttribute("tabindex", "0");
        pre.setAttribute("aria-label", "代码");
        out.push(el(doc, "div", "code", bar, pre));
        break;
      }
      case "list": {
        const list = el(doc, block.ordered ? "ol" : "ul", "");
        if (block.ordered && block.start !== 1) list.setAttribute("start", String(block.start));
        for (const item of block.items) {
          const li = el(doc, "li", item.task ? `task ${item.task}` : "", ...blockNodes(doc, item.blocks, plainLinks));
          if (item.task) li.setAttribute("data-task", item.task);
          list.append(li);
        }
        out.push(list);
        break;
      }
      case "table": {
        const head = el(doc, "tr", "");
        block.head.forEach((cell, i) => {
          const th = el(doc, "th", block.align[i] ? `al-${block.align[i]}` : "", ...inlineNodes(doc, cell, plainLinks));
          th.setAttribute("scope", "col");
          head.append(th);
        });
        const body = el(doc, "tbody", "");
        for (const row of block.rows) {
          const tr = el(doc, "tr", "");
          row.forEach((cell, i) => {
            tr.append(el(doc, "td", block.align[i] ? `al-${block.align[i]}` : "", ...inlineNodes(doc, cell, plainLinks)));
          });
          body.append(tr);
        }
        const table = el(doc, "table", "", el(doc, "thead", "", head), body);
        // Horizontal scrolling stays inside this focusable region, including on a narrow phone.
        // 窄屏时横向滚动留在这个可聚焦的区域内。
        const wrap = el(doc, "div", "table-wrap", table);
        wrap.setAttribute("tabindex", "0");
        wrap.setAttribute("role", "region");
        wrap.setAttribute("aria-label", "数据表");
        out.push(wrap);
        break;
      }
      case "cut": {
        const note = el(doc, "p", "cut");
        note.textContent = `… 还有 ${block.hidden.toLocaleString("zh-CN")} 个字符未显示`;
        out.push(note);
        break;
      }
      default:
        break;
    }
  }
  return out;
}

/**
 * A fragment of `doc` showing `source`. Nothing in it can run, load or navigate on its own.
 * In plainLinks mode, link labels and image alternatives are text and never produce a URL element.
 *
 * `doc` 的一个片段，显示 `source`。其中没有任何东西能自己运行、加载或导航。
 * plainLinks 模式下，链接标题和图片替代文字均为文本，不构造带网址的元素。
 */
export function renderMarkdown(doc, source, { plainLinks = false } = {}) {
  const fragment = doc.createDocumentFragment();
  for (const node of blockNodes(doc, parseMarkdown(source), plainLinks)) fragment.append(node);
  return fragment;
}
