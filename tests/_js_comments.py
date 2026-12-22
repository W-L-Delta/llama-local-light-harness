# -*- coding: utf-8 -*-
"""JS 注释剥离（字符串/正则感知）：前端 i18n / 引用守卫共用。

逐字符扫描：
- 单/双引号与模板字符串里的 `//`、`/*` 原样保留——模板里 `accept="image/*"`
  不能当作块注释开头（否则后续整段代码/中文被吞，守卫失明）；
- 正则字面量（如 /```/、/^[.\\s]+|...$/）里的引号/反引号不会误开字符串，
  区分正则与除号按前一个有效 token 判断；
- 只把真正的注释内容换成空格，换行保留，行号不变。
"""

_KEYWORDS = frozenset((
    "return", "typeof", "instanceof", "in", "of", "new", "delete", "void",
    "throw", "case", "do", "else", "yield", "await",
))
_PUNCT = frozenset("([{,;:=!&|?~+-*%^<>")


def _regex_allowed(last):
    if not last:
        return True
    if last.startswith("word:"):
        return last[5:] in _KEYWORDS
    return last in _PUNCT


def strip_js_comments(text):
    out = []
    i, n = 0, len(text)
    state = "code"
    quote = ""
    last = ""            # 上一个有效 token：单字符 / "word:xxx" / "value"
    in_class = False     # 正则里的 [...] 字符类
    while i < n:
        c = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if state == "code":
            if c == "/" and nxt == "*":
                state = "block"
                out.append("  ")
                i += 2
                continue
            if c == "/" and nxt == "/":
                state = "line"
                out.append("  ")
                i += 2
                continue
            if c in ("'", '"', "`"):
                state = "str"
                quote = c
                out.append(c)
                i += 1
                continue
            if c == "/":
                if _regex_allowed(last):
                    state = "regex"
                    in_class = False
                    out.append(c)
                    i += 1
                    continue
                out.append(c)
                last = "/"
                i += 1
                continue
            if c.isalnum() or c in "_$":
                j = i
                while j < n and (text[j].isalnum() or text[j] in "_$"):
                    j += 1
                word = text[i:j]
                out.append(word)
                last = "word:" + word
                i = j
                continue
            out.append(c)
            if not c.isspace():
                last = c
            i += 1
            continue
        if state == "block":
            if c == "*" and nxt == "/":
                state = "code"
                out.append("  ")
                i += 2
                continue
            out.append("\n" if c == "\n" else " ")
            i += 1
            continue
        if state == "line":
            if c == "\n":
                state = "code"
                out.append("\n")
            else:
                out.append(" ")
            i += 1
            continue
        if state == "regex":
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if c == "\n":       # 正则不能跨行：异常输入回 code，避免吞掉后文
                state = "code"
                last = "value"
                i += 1
                continue
            if c == "[":
                in_class = True
            elif c == "]":
                in_class = False
            elif c == "/" and not in_class:
                state = "code"
                last = "value"
            i += 1
            continue
        # 字符串 / 模板字符串：只处理转义与闭合引号，内部一律原样保留
        out.append(c)
        if c == "\\" and i + 1 < n:
            out.append(text[i + 1])
            i += 2
            continue
        if c == quote:
            state = "code"
            last = "value"
        i += 1
    return "".join(out)
