"""Small, dependency-free syntax highlighting for fenced code blocks in tickets (LUNORA-112).

One combined regular expression per language finds comments, strings, keywords, numbers and a few
language-specific tokens; everything else stays plain text. The result is HTML built only from
escaped text and ``<span class="md-tok-…">`` elements with fixed class names, so it is as safe as
the escaped code itself. Unknown languages come back escaped without spans.
"""

import re

from django.utils.html import escape

# Token type -> CSS class suffix (md-tok-<type>), shared by every language.
TOKEN_TYPES = ("comment", "string", "keyword", "literal", "number", "property", "tag", "attr", "variable")

_NUMBER = r"\b(?:0[xX][0-9a-fA-F]+|\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\b"
_DQ = r'"(?:\\.|[^"\\\n])*"'
_SQ = r"'(?:\\.|[^'\\\n])*'"


def _words(words):
    return r"\b(?:" + "|".join(sorted(words.split(), key=len, reverse=True)) + r")\b"


def _language(*rules, flags=0):
    """Compile ``(type, pattern)`` rules, earlier ones winning, into one alternation."""
    parts = [f"(?P<{kind}{index}>{pattern})" for index, (kind, pattern) in enumerate(rules)]
    return re.compile("|".join(parts), flags | re.MULTILINE)


_JS_KEYWORDS = _words(
    "async await break case catch class const continue debugger default delete do else export extends "
    "finally for from function if import in instanceof let new of return static super switch this throw "
    "try typeof var void while with yield interface type enum implements private public protected readonly"
)

LANGUAGES = {
    "python": (
        "Python",
        _language(
            ("comment", r"#[^\n]*"),
            ("string", r"[rRbBfFuU]{0,2}(?:\"\"\"[\s\S]*?\"\"\"|'''[\s\S]*?''')"),
            ("string", r"[rRbBfFuU]{0,2}(?:" + _DQ + "|" + _SQ + ")"),
            ("variable", r"@[A-Za-z_][\w.]*"),
            (
                "keyword",
                _words(
                    "and as assert async await break class continue def del elif else except finally for from "
                    "global if import in is lambda match case nonlocal not or pass raise return try while with "
                    "yield"
                ),
            ),
            ("literal", _words("True False None self cls")),
            ("number", _NUMBER),
        ),
    ),
    "javascript": (
        "JavaScript",
        _language(
            ("comment", r"//[^\n]*|/\*[\s\S]*?\*/"),
            ("string", _DQ + "|" + _SQ + r"|`(?:\\.|[^`\\])*`"),
            ("keyword", _JS_KEYWORDS),
            ("literal", _words("true false null undefined NaN Infinity")),
            ("number", _NUMBER),
        ),
    ),
    "html": (
        "HTML",
        _language(
            ("comment", r"<!--[\s\S]*?-->"),
            ("tag", r"</?[A-Za-z][\w:.-]*|/?>|<!DOCTYPE[^>]*>"),
            ("attr", r"(?<=\s)[A-Za-z_:@][\w:.@-]*(?==)"),
            ("string", _DQ + "|" + _SQ),
        ),
    ),
    "css": (
        "CSS",
        _language(
            ("comment", r"/\*[\s\S]*?\*/"),
            ("string", _DQ + "|" + _SQ),
            ("keyword", r"@[\w-]+|!important"),
            ("property", r"(?<![\w-])--?[A-Za-z][\w-]*(?=\s*:)"),
            ("literal", r"#[0-9a-fA-F]{3,8}\b"),
            ("number", r"-?\b\d+(?:\.\d+)?(?:px|rem|em|%|vh|vw|s|ms|deg|fr)?\b"),
        ),
    ),
    "bash": (
        "Bash",
        _language(
            ("comment", r"(?<![^\s;])#[^\n]*"),
            ("string", _DQ + "|" + _SQ),
            ("variable", r"\$\{[^}\n]*\}|\$[A-Za-z_@?#*0-9][\w]*"),
            (
                "keyword",
                _words(
                    "if then else elif fi for while until do done case esac in function return export local "
                    "readonly set unset source sudo echo cd exit"
                ),
            ),
            ("attr", r"(?<=\s)--?[A-Za-z][\w-]*"),
            ("number", _NUMBER),
        ),
    ),
    "json": (
        "JSON",
        _language(
            ("property", _DQ + r"(?=\s*:)"),
            ("string", _DQ),
            ("literal", _words("true false null")),
            ("number", r"-?" + _NUMBER),
        ),
    ),
    "sql": (
        "SQL",
        _language(
            ("comment", r"--[^\n]*|/\*[\s\S]*?\*/"),
            ("string", _SQ),
            (
                "keyword",
                _words(
                    "select from where and or not in is null as join left right inner outer full on group by "
                    "order having limit offset insert into values update set delete create alter drop table "
                    "index view primary key foreign references distinct union all case when then else end "
                    "exists between like returning with asc desc default constraint unique"
                ),
            ),
            ("literal", _words("true false")),
            ("number", _NUMBER),
            flags=re.IGNORECASE,
        ),
    ),
}

ALIASES = {
    "py": "python",
    "python3": "python",
    "js": "javascript",
    "jsx": "javascript",
    "mjs": "javascript",
    "ts": "javascript",
    "tsx": "javascript",
    "typescript": "javascript",
    "xml": "html",
    "svg": "html",
    "django": "html",
    "jinja": "html",
    "sh": "bash",
    "shell": "bash",
    "zsh": "bash",
    "console": "bash",
    "postgres": "sql",
    "postgresql": "sql",
    "sqlite": "sql",
}

# How a few aliases are labelled, where the canonical language's name would be wrong.
LABELS = {"ts": "TypeScript", "tsx": "TypeScript", "typescript": "TypeScript", "xml": "XML", "svg": "SVG"}


def language_label(lang):
    """The name shown above a code block, or "" for none; unknown languages keep their own word."""
    lang = (lang or "").strip().lower()
    if not lang:
        return ""
    if lang in LABELS:
        return LABELS[lang]
    canonical = ALIASES.get(lang, lang)
    if canonical in LANGUAGES:
        return LANGUAGES[canonical][0]
    return lang


def highlight_code(code, lang):
    """``code`` as escaped HTML with token spans for ``lang`` (plain escaped text if unknown)."""
    canonical = ALIASES.get((lang or "").strip().lower(), (lang or "").strip().lower())
    if canonical not in LANGUAGES:
        return escape(code)
    pattern = LANGUAGES[canonical][1]
    parts = []
    last = 0
    for match in pattern.finditer(code):
        if match.start() == match.end():
            continue
        kind = match.lastgroup.rstrip("0123456789")
        parts.append(escape(code[last : match.start()]))
        parts.append(f'<span class="md-tok-{kind}">{escape(match.group(0))}</span>')
        last = match.end()
    parts.append(escape(code[last:]))
    return "".join(parts)
