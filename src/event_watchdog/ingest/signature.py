"""Normalize an error message into a stable signature (template).

`Timeout after 3012ms calling card-processor request_id=r-81f2` and
`Timeout after 2990ms calling card-processor request_id=r-1aa0` share one signature:
`Timeout after <n>ms calling card-processor`.
"""

import re

MAX_SIGNATURE_LEN = 255

_SUBS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b(?:request_id|latency_ms|trace_id|span_id|user_id)=\S+"), ""),
    (re.compile(r"\b[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}\b"), "<uuid>"),
    (re.compile(r"\b0x[0-9a-fA-F]+\b"), "<hex>"),
    (re.compile(r"\b[0-9a-fA-F]{12,}\b"), "<hex>"),
    (re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b"), "<ip>"),
    (re.compile(r"'[^']*'|\"[^\"]*\""), "<str>"),
    (re.compile(r"\d+(?:\.\d+)?"), "<n>"),
    (re.compile(r"\s+"), " "),
]


def error_signature(message: str) -> str:
    sig = message
    for pattern, repl in _SUBS:
        sig = pattern.sub(repl, sig)
    return sig.strip()[:MAX_SIGNATURE_LEN] or "<empty>"
