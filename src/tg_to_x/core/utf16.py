from __future__ import annotations


def utf16_len(text: str) -> int:
    """Returns the length of `text` in UTF-16 code units (matching Telegram Bot API offsets)."""
    return len(text.encode("utf-16-le")) // 2


def build_utf16_index_maps(text: str) -> tuple[list[int], dict[int, int]]:
    """
    Builds bidirectional mappings between Python code-point indices and UTF-16 code-unit offsets.

    Returns:
      - py_to_u16: list of length `len(text) + 1`, where `py_to_u16[i]` is the UTF-16 offset of `text[:i]`.
      - u16_to_py: mapping from every valid UTF-16 boundary offset to its Python index.
    """
    py_to_u16: list[int] = [0] * (len(text) + 1)
    u16_to_py: dict[int, int] = {0: 0}
    u16 = 0
    for idx, ch in enumerate(text):
        u16 += 2 if ord(ch) > 0xFFFF else 1
        py_to_u16[idx + 1] = u16
        u16_to_py[u16] = idx + 1
    return py_to_u16, u16_to_py


def utf16_offset_to_py(text: str, utf16_offset: int, u16_to_py: dict[int, int] | None = None) -> int:
    """Converts a UTF-16 code-unit offset to a clamped Python string index."""
    if utf16_offset <= 0:
        return 0
    if u16_to_py is not None:
        if utf16_offset in u16_to_py:
            return u16_to_py[utf16_offset]
        # If offset falls inside a surrogate pair, snap to the nearest preceding valid boundary
        if utf16_offset - 1 in u16_to_py:
            return u16_to_py[utf16_offset - 1]
        return len(text)

    u16 = 0
    for idx, ch in enumerate(text):
        step = 2 if ord(ch) > 0xFFFF else 1
        if u16 + step > utf16_offset:
            return idx
        u16 += step
        if u16 == utf16_offset:
            return idx + 1
    return len(text)


def utf16_slice(text: str, start_u16: int, end_u16: int) -> str:
    """Slices `text` using Telegram UTF-16 code-unit offsets."""
    _, u16_to_py = build_utf16_index_maps(text)
    py_start = utf16_offset_to_py(text, start_u16, u16_to_py)
    py_end = utf16_offset_to_py(text, end_u16, u16_to_py)
    return text[py_start:py_end]
