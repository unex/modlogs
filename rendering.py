import re
from html import escape
from typing import Optional

from markdown_it import MarkdownIt

# Log pages are evidence, so the renderer must never drop text. Only inline
# rules are enabled: anything not recognised is shown as escaped plain text.
CODE_BLOCK = re.compile(r"```(?:[\w+#.-]+\n)?(.*?)```", re.DOTALL)


def _spoiler(state, silent):
    start = state.pos + 2
    if not state.src.startswith("||", state.pos):
        return False

    end = state.src.find("||", start, state.posMax)
    if end <= start:
        return False

    if not silent:
        pos_max = state.posMax
        state.pos, state.posMax = start, end
        state.push("spoiler_open", "span", 1).attrSet("class", "spoiler")
        state.md.inline.tokenize(state)
        state.push("spoiler_close", "span", -1)
        state.posMax = pos_max

    state.pos = end + 2
    return True


def _strong_tag(renderer, tokens, idx, options, env):
    # Discord uses __text__ for underline, where Markdown uses it for bold
    tag = "u" if tokens[idx].markup == "__" else "strong"
    return f"<{tag}>" if tokens[idx].nesting == 1 else f"</{tag}>"


def _link_open(renderer, tokens, idx, options, env):
    tokens[idx].attrSet("target", "_blank")
    tokens[idx].attrSet("rel", "noopener noreferrer")
    return renderer.renderToken(tokens, idx, options, env)


_md = MarkdownIt("zero", {"html": False, "breaks": True}).enable(
    ["newline", "escape", "backticks", "strikethrough", "emphasis", "link", "autolink"]
)
_md.inline.add_terminator_char("|")
_md.inline.ruler.before("emphasis", "spoiler", _spoiler)
_md.add_render_rule("strong_open", _strong_tag)
_md.add_render_rule("strong_close", _strong_tag)
_md.add_render_rule("link_open", _link_open)


def _render_text(text: str) -> str:
    """Render text without code blocks, grouping "> " lines into quotes."""
    html = []
    group, quoted = [], False

    def flush():
        content = "\n".join(group)
        if content.strip():
            tag = "blockquote" if quoted else "p"
            html.append(f"<{tag}>{_md.renderInline(content)}</{tag}>")

    for line in text.split("\n"):
        is_quote = line.startswith("> ")
        if is_quote != quoted:
            flush()
            group, quoted = [], is_quote
        group.append(line[2:] if is_quote else line)

    flush()
    return "".join(html)


def render_markdown(text: Optional[str]) -> str:
    """Convert Discord markdown to HTML that is safe to output unescaped."""
    html = []
    pos = 0
    text = text or ""

    for match in CODE_BLOCK.finditer(text):
        html.append(_render_text(text[pos : match.start()]))
        html.append(f"<pre><code>{escape(match[1])}</code></pre>")
        pos = match.end()

    html.append(_render_text(text[pos:]))
    return "".join(html)
