"""Secret redaction. Runs before anything is written to the archive, the memory database or the network.

The rules are deliberately conservative: a false positive costs a few characters of context, a
false negative can leak a credential.
"""
from __future__ import annotations

import re

MASK = "<redacted>"

# Each rule: (name, pattern, replacement). Replacements keep the key name so the text stays readable.
_RULES: list[tuple[str, re.Pattern[str], str]] = [
    ("private-key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S), MASK),
    ("aws-access-key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), MASK),
    ("github-token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}\b|\bgithub_pat_[A-Za-z0-9_]{40,}\b"), MASK),
    ("anthropic-key", re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{20,}\b"), MASK),
    ("openai-key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_\-]{32,}\b"), MASK),
    ("slack-token", re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}\b"), MASK),
    ("google-api-key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b"), MASK),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\b"), MASK),
    ("bearer", re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._~+/\-]{16,}=*"), r"\1" + MASK),
    ("url-credentials", re.compile(r"(?i)\b([a-z][a-z0-9+.\-]*://[^\s:/@]+:)[^\s@/]+(@)"), r"\1" + MASK + r"\2"),
    (
        "assignment",
        re.compile(
            r"""(?ix)
            \b((?:[a-z0-9_.\-]*(?:password|passwd|pwd|secret|token|api[_\-]?key|apikey|access[_\-]?key|private[_\-]?key|client[_\-]?secret|auth)[a-z0-9_.\-]*)
            ["']?\s*[:=]\s*)
            (?:"[^"\n]{4,}"|'[^'\n]{4,}'|[^\s"',;]{4,})
            """
        ),
        r"\1" + MASK,
    ),
]

# Values that look like an assignment of a secret but are obviously not one.
_HARMLESS = re.compile(r"(?i)^(?:true|false|null|none|undefined|\$\{?[A-Z_][A-Z0-9_]*\}?|<[^>]*>|\*+|x+)$")


def redact(text: str) -> tuple[str, int]:
    """Return the text with secrets masked and the number of replacements."""
    total = 0
    for name, pattern, replacement in _RULES:
        if name == "assignment":
            def repl(match: re.Match[str]) -> str:
                nonlocal total
                value = match.group(0)[len(match.group(1)):].strip("\"'")
                if _HARMLESS.match(value) or MASK in value:
                    return match.group(0)
                total += 1
                return match.group(1) + MASK
            text = pattern.sub(repl, text)
        else:
            text, count = pattern.subn(replacement, text)
            total += count
    return text, total
