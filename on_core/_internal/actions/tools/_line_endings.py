"""Line-ending detection and normalization shared by file edit tools."""

from __future__ import annotations


def detect_newline(data: bytes) -> str:
    """Return the file's dominant line ending.

    CRLF is checked before lone CR because it contains LF; a lone CR is the
    classic Mac style. A file with no line break gets LF as the safe default.
    """
    if b"\r\n" in data:
        return "\r\n"
    if b"\r" in data:
        return "\r"
    return "\n"


def normalize_newlines(text: str) -> str:
    """Normalize CRLF and lone CR to LF for matching."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def restore_newlines(text: str, eol: str) -> str:
    """Convert LF back to the file's original line ending before writing."""
    return text if eol == "\n" else text.replace("\n", eol)
