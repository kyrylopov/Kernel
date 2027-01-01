"""Shared secret policy for Kernel Code. Values are replaced in full, never abbreviated."""
from __future__ import annotations

import re

from backend import core

REDACTED = "[СКРЫТО]"

# Handle complete and unfinished blocks before the shared log formatter. The
# latter retains a PEM label, which is not useful in model or terminal output.
_BEGIN = re.compile(r"-----BEGIN (?:[A-Z0-9-]+ )*(?:PRIVATE KEY|PGP PRIVATE KEY BLOCK)-----")
_END = re.compile(r"-----END (?:[A-Z0-9-]+ )*(?:PRIVATE KEY|PGP PRIVATE KEY BLOCK)-----")
_TOKEN = re.compile(
    r"(?<![A-Za-z0-9])(?:"
    r"sk-(?!(?:[a-z]{1,15}-)+[a-z]{1,15}(?![\w-]))[A-Za-z0-9_-]{12,}|"
    r"(?:gh[pousr]_|github_pat_|hf_|glpat-|npm_|sk_live_|rk_live_)[a-zA-Z0-9_-]{16,}|"
    r"(?:AKIA|ASIA)[A-Z0-9]{16}|"
    r"eyJ[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{2,}\.[A-Za-z0-9_-]{3,})"
)
_HEADER = re.compile(
    r"(?im)^([ \t]*(?:proxy-authorization|authorization|cookie|set-cookie|x-api-key|x-auth-token)"
    r"[ \t]*:[ \t]*)([^\r\n]+)"
)
_USERINFO = re.compile(r"(?i)(\b[a-z][a-z0-9+.-]{0,20}://)[^\s/@?#:]+:[^\s/@?#]+@")
_QUERY = re.compile(
    r"(?i)([?&](?:access_token|refresh_token|id_token|token|key|api[_-]?key|sig|signature|"
    r"x-amz-signature|x-amz-security-token|password)=)([^\s&'\"#]+)"
)
# The shared source-code detector handles types, references and ordinary words.
# Also inspect compound settings such as DB_PASSWORD and refreshToken, where
# generic word boundaries don't separate the credential name.
_SETTING = re.compile(
    r"(?i)\b((?:[a-z][a-z0-9_]{0,60}_)?"
    r"(?:password|passwd|secret|token|api[_-]?key|(?:access|refresh|auth|id|session)[_-]?token|"
    r"(?:client|app)[_-]?secret|(?:private|secret|access|secret_access|session)[_-]?key|aws_access_key_id))"
    r"\b[\"']?([ \t]*[:=][ \t]*)"
)
_VALUE = re.compile(r"""(["'])([^\r\n"']+)\1|[^\s"'&,\x60;]+""")
_PLACEHOLDER = re.compile(
    r"(?i)^(?:\$\w+|\$[{(].*|%[\w]+%|<[^>]+>|\[СКРЫТО\]|[*]+|"
    r"(?:your|example|sample|replace|insert|dummy|placeholder|change[-_]?me)(?:[-_].*)?|"
    r"none|null|true|false|string|str|undefined)$"
)


def _redact_blocks(text):
    if "-----BEGIN " not in text:
        return text
    parts, offset = [], 0
    while start := _BEGIN.search(text, offset):
        end = _END.search(text, start.end())
        parts.extend((text[offset:start.start()], REDACTED))
        offset = end.end() if end else len(text)
    return "".join(parts) + text[offset:]


def _redact_settings(text):
    parts, offset = [], 0
    for setting in _SETTING.finditer(text):
        if setting.start() < offset:
            continue
        match = _VALUE.match(text, setting.end())
        if not match:
            continue
        value = match[2] or match[0]
        if _PLACEHOLDER.fullmatch(value):
            continue
        name, separator = setting.groups()
        literal = separator == "=" and text[match.end():match.end() + 1] != ","
        # A quoted environment credential can be a plain word or passphrase.
        # Source-code identifiers and ordinary "token" labels still need the
        # heuristic, so that a type or an expression isn't treated as a value.
        env_value = (name.isupper() and
                     (match[1] or (literal and re.fullmatch(r"[a-zA-Z0-9_+/=-]+", value))))
        if not env_value and not core.looks_like_secret(name, value, quoted=bool(match[1]), literal=literal):
            continue
        start = match.start(2) if match[1] else match.start()
        parts.extend((text[offset:start], REDACTED))
        offset = start + len(value)
    return "".join(parts) + text[offset:]


def clean_code(text) -> str:
    """Mask a recognized credential before persistence, display or inclusion in a prompt."""
    value = _redact_blocks(str(text or ""))
    value = _TOKEN.sub(REDACTED, value)
    value = _USERINFO.sub(r"\1" + REDACTED + "@", value)
    value = _QUERY.sub(r"\1" + REDACTED, value)
    value = _HEADER.sub(r"\1" + REDACTED, value)
    value = _redact_settings(value)
    return core.redact_secrets(value, code=True, mask=lambda _: REDACTED)


class ConfidentialStream:
    """Per-pipe state for PEM blocks and lines split by the terminal byte limit."""

    def __init__(self):
        self.private_block = False
        self.continuation = False

    def consume(self, text: str, truncated: bool = False) -> str:
        private = self.private_block
        start = _BEGIN.search(text)
        if start or private:
            self.private_block = _END.search(text, start.end() if start else 0) is None
        partial = self.continuation or truncated
        self.continuation = truncated
        if private or partial:
            return REDACTED
        return clean_code(text)
