"""回归（2026-11-15 评测台 S13）：她写的代码落库时被「去黑话」清洗洗坏了。

一句「用 Python 写一个函数，判断字符串是不是回文」，存下来的回复里函数名 is_palindrome 变成了「内部项目」，
c.lower() 变成 c.lower（空括号被当成多余的括号删掉），代码块的反引号和缩进也没了。
清洗是防她把内部代号、路径说给他听的；代码块和行内代码要原样留着，正文里的内部代号照旧洗掉。
"""

from hakoniwa import nijika_bridge

CODE = '''来啦，很短的一个：

```python
def is_palindrome(s: str) -> bool:
    cleaned = [c.lower() for c in s if not c.isspace()]
    return cleaned == cleaned[::-1]
```

用 `is_palindrome("A man a plan")` 试一下就行。'''


def test_code_blocks_and_inline_code_survive_the_cleanup():
    assert nijika_bridge.public_reply(CODE) == CODE


def test_prose_jargon_is_still_cleaned_but_code_next_to_it_is_kept():
    text = CODE + "\n\n顺便：我查了 butler_runs 表里的记录，看了 ~/notebook/handoff.md。"
    out = nijika_bridge.public_reply(text)
    assert "def is_palindrome(s: str) -> bool:\n    cleaned = [c.lower() for c in s if not c.isspace()]" in out
    assert "`is_palindrome(\"A man a plan\")`" in out
    assert "butler_runs" not in out and "~/notebook" not in out
