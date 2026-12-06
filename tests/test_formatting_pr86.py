import os
import unittest

os.environ.setdefault('BOT_TOKEN', '123456:abcdefghijklmnopqrstuvwxyzABCDE')
os.environ.setdefault('BASE_URL', 'https://example.invalid')
os.environ.setdefault('NEXTCLOUD_USER', 'test')
os.environ.setdefault('NEXTCLOUD_PASS', 'test')
os.environ.setdefault('MYSQL_USER', 'test')
os.environ.setdefault('MYSQL_PASS', 'test')
os.environ.setdefault('MYSQL_DB', 'test')

from source.escaping import deck_markdown, sanitize, user_block_q  # noqa: E402
from source.scheduler import change_description  # noqa: E402


class FormattingPr86Tests(unittest.TestCase):
    def test_deck_description_keeps_markdown(self):
        text = '- item\n`inline_code` [link](https://example.org) <tag>'
        result = deck_markdown(text)
        self.assertIn('- item\n`inline_code` [link](https://example.org)', result)
        self.assertIn('&lt;tag&gt;', result)

    def test_fenced_code_keeps_language_and_indentation_in_quote(self):
        result = user_block_q('```python\n  x = 1\n    y = 2\n```', line_breaks=True)
        self.assertIn('<pre><code class="language-python">  x = 1\n    y = 2\n</code></pre>', result)
        self.assertNotIn('<br>', result)

    def test_description_diff_keeps_whole_code_block(self):
        old = 'same\n```python\n  x = 1\n    y = 2\n```\nsame again'
        new = 'same\n```python\n  x = 1\n    y = 3\n```\nsame again'
        result = change_description(old, new)
        self.assertIn('Удалено:<br>\n<blockquote expandable>', result)
        self.assertIn('Добавлено:<br>\n<blockquote expandable>', result)
        self.assertIn('language-python', result)
        self.assertIn('  x = 1\n    y = 2\n', result)
        self.assertIn('  x = 1\n    y = 3\n', result)
        self.assertNotIn('same again', result)
        self.assertNotIn('<s>', result)
        self.assertNotIn('<b>', result)

    def test_description_diff_keeps_line_breaks_and_checkbox_markers(self):
        result = change_description('before\n- [ ] first\n- [ ] second\nafter',
                                    'before\n- [x] first\n- [x] second\nafter')
        self.assertIn('- [ ] first<br>\n- [ ] second', result)
        self.assertIn('- [x] first<br>\n- [x] second', result)
        self.assertNotIn('before', result)
        self.assertNotIn('after', result)

    def test_title_underscores_are_escaped(self):
        self.assertEqual(sanitize('_KekYshkin_'), r'\_KekYshkin\_')


if __name__ == '__main__':
    unittest.main()
