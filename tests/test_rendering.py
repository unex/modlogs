import re

import pytest

from rendering import render_markdown

IMG = "<img src=x onerror=alert(1)>"


@pytest.mark.parametrize(
    "text",
    [
        IMG,
        "<script>alert(1)</script>",
        f"`{IMG}`",
        f"```html\n{IMG}\n```",
        f"```{IMG}```",
        f"```{IMG}",
        f"**{IMG}**",
        f"__{IMG}__",
        f"||{IMG}||",
        f"> {IMG}",
        f"[{IMG}](https://a.b)",
        '[x](https://a.b/"onmouseover="alert(1))',
        '[x](https://a.b "\\" onmouseover=alert(1) x=\\"")',
        f"![x](https://a.b/{IMG})",
        f"```a```{IMG}```b```",
    ],
)
def test_html_is_escaped(text):
    html = render_markdown(text)
    tags = re.findall(r"<[^>]*>", html)
    allowed = r'</?(p|br|strong|u|em|s|code|pre|blockquote|a|span)( [a-z]+="[^"]*")*\s*/?>'
    assert all(re.fullmatch(allowed, tag) for tag in tags), html
    assert not re.search(r'<[^>]*" on\w+=', html), html


@pytest.mark.parametrize("scheme", ["javascript", "JaVaScRiPt", "vbscript", "data", "file"])
def test_unsafe_links_are_not_links(scheme):
    assert "<a" not in render_markdown(f"[x]({scheme}:alert(1))")
    assert "<a" not in render_markdown(f"<{scheme}:alert(1)>")


@pytest.mark.parametrize(
    "text, html",
    [
        ("**a**", "<p><strong>a</strong></p>"),
        ("__a__", "<p><u>a</u></p>"),
        ("*a* _b_", "<p><em>a</em> <em>b</em></p>"),
        ("~~a~~", "<p><s>a</s></p>"),
        ("||a||", '<p><span class="spoiler">a</span></p>'),
        ("x ||**a** b|| y", '<p>x <span class="spoiler"><strong>a</strong> b</span> y</p>'),
        ("**bold *it* x**", "<p><strong>bold <em>it</em> x</strong></p>"),
        ("2 > 1", "<p>2 &gt; 1</p>"),
        ("**a > b**", "<p><strong>a &gt; b</strong></p>"),
        ("<@123>", "<p>&lt;@123&gt;</p>"),
        ("> a\n> b\nc", "<blockquote>a<br>\nb</blockquote><p>c</p>"),
        ("a\nb", "<p>a<br>\nb</p>"),
        ("a ```py\nx < 1\n``` b", "<p>a </p><pre><code>x &lt; 1\n</code></pre><p> b</p>"),
        ("", ""),
        (None, ""),
    ],
)
def test_formatting(text, html):
    assert render_markdown(text) == html


@pytest.mark.parametrize(
    "text",
    ["# a ##", "[a]: http://word", "```word", "||word", "||||word", "> " * 300 + "word",
     "    word", "1. word", "**word", "&amp; word", "| word | b |", "**a ||b** word||"],
)
def test_text_is_never_dropped(text):
    html = render_markdown(text)
    plain = re.sub(r"<[^>]*>", "", html)
    for word in re.findall(r"\w+", text):
        assert word in plain


def test_deep_nesting():
    text = "||*_" * 1000 + "word"
    assert "word" in render_markdown(text)
    assert "word" in render_markdown("[" * 2000 + "word" + "](x)" * 500)


def test_nothing_is_printed(capsys):
    render_markdown("private **message**")
    assert capsys.readouterr().out == ""
