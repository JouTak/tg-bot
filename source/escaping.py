"""Санитизация пользовательского контента для rich-markdown (sendRichMessage).

Правила рендерера (probe / probe2 / probe_quote):
- верхний уровень: парсятся HTML-подмножество И markdown (_ * ` ``` - [ ]),
  backslash-экранирование работает => sanitize() = html.escape + backslash;
- внутри <blockquote>: HTML парсится, markdown НЕ парсится, backslash НЕ
  работает => escape_html() = только html.escape;
- entity (&#95;, &lt; ...) декодируются и там, и там;
- ```-fence внутри <blockquote> не работает; <pre> внутри <blockquote> работает.
"""
import html
import re

import mistune

_FENCE_RE = re.compile(r"```(?P<lang>[\w+.#-]*)[ \t]*\r?\n(?P<body>.*?)```", re.S)
_PLACEHOLDER_RE = re.compile(r"\x00(\d+)\x00")


def sanitize(text) -> str:
    """Верхний уровень: html.escape + backslash для markdown-спецсимволов."""
    s = html.escape(str(text if text is not None else ""), quote=False)
    for ch in ("_", "*", "`"):
        s = s.replace(ch, "\\" + ch)
    return s


def escape_html(text) -> str:
    """Внутри <blockquote>: только html.escape (markdown там неактивен)."""
    return html.escape(str(text if text is not None else ""), quote=False)


def code_text(text) -> str:
    """Контент для <code>/<pre>: только html.escape."""
    return html.escape(str(text if text is not None else ""), quote=False)


def _blocks(text, esc, line_breaks=False):
    parts = []

    def repl(m):
        body = code_text(m.group("body"))
        lang = m.group("lang")
        if lang:
            parts.append(f'<pre><code class="language-{lang}">{body}</code></pre>')
        else:
            parts.append("<pre>" + body + "</pre>")
        return f"\x00{len(parts) - 1}\x00"

    s = _FENCE_RE.sub(repl, str(text if text is not None else ""))
    s = esc(s)
    if line_breaks:
        s = s.replace("\n", "<br>\n")
    return _PLACEHOLDER_RE.sub(lambda m: parts[int(m.group(1))], s)


def user_block(text) -> str:
    """Пользовательский блок верхнего уровня."""
    return _blocks(text, sanitize)


def deck_markdown(text) -> str:
    """Описание Deck: сохраняем markdown, но экранируем HTML."""
    return escape_html(text)


class _QuoteRenderer(mistune.HTMLRenderer):
    def block_quote(self, text):
        return text

    def linebreak(self):
        return '<br>\n'

    def softbreak(self):
        return '<br>\n'

    def image(self, text, url, title=None):
        return text


def _task_item(renderer, text, checked=False):
    checkbox = '<input type="checkbox"' + (' checked' if checked else '') + '>'
    if text.startswith('<p>'):
        text = text.replace('<p>', '<p>' + checkbox, 1)
    else:
        text = checkbox + text
    return '<li>' + text + '</li>\n'


_quote_markdown = mistune.create_markdown(
    renderer=_QuoteRenderer(escape=True), hard_wrap=True,
    plugins=['task_lists', 'strikethrough']
)
_quote_markdown.renderer.register('task_list_item', _task_item)


def user_block_q(text) -> str:
    """Преобразует Markdown пользователя в Rich HTML внутри <blockquote>."""
    return _quote_markdown(str(text if text is not None else '')).strip()
