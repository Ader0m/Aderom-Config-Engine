# -*- coding: utf-8 -*-
"""Порт лексера LTX/DLTX для UI.

UI не импортирует ``core`` напрямую: app-слой отдаёт только стили и
построчный токенизатор. Здесь же живёт чистый фоновый разбор 64-КБ
порций для процессного пула: UI-поток только применяет готовые стили к
видимой области редактора.
"""

from __future__ import annotations

from core.api.syntax import (
    STYLE_ASSIGN,
    STYLE_COMMENT,
    STYLE_CONSTANT,
    STYLE_DEFAULT,
    STYLE_DIRECTIVE,
    STYLE_INCLUDE_PATH,
    STYLE_KEY,
    STYLE_KEY_DELETE,
    STYLE_KEY_INSERT,
    STYLE_KEY_REMOVE,
    STYLE_LIST_VALUE,
    STYLE_NUMBER,
    STYLE_PARENT,
    STYLE_PARENT_DELETE,
    STYLE_SECTION,
    STYLE_SECTION_DELETE,
    STYLE_SECTION_OVERRIDE,
    STYLE_SECTION_SAFE,
    STYLE_VALUE,
    tokenize_line,
)

LTX_CHUNK_BYTES = 64 * 1024


def can_use_process_tokenizer():
    """Доступен ли spawn-процесс для фоновой покраски (не в UI-потоке)."""
    from core.api.parallel import can_spawn_processes

    return bool(can_spawn_processes())


def split_ltx_chunks(text, chunk_bytes=LTX_CHUNK_BYTES):
    """Разбить UTF-8 текст на порции по границам строк.

    Возвращает кортеж ``(offset_bytes, raw_bytes)``. Порция не режет
    многобайтовый символ и, по возможности, заканчивается переводом
    строки. Одна строка длиннее ``chunk_bytes`` забирается целиком.
    """
    raw = str(text or "").encode("utf-8")
    total = len(raw)
    if not total:
        return ()
    chunk_bytes = max(1, int(chunk_bytes))
    chunks = []
    start = 0
    while start < total:
        end = min(start + chunk_bytes, total)
        if end < total:
            newline = raw.rfind(b"\n", start, end)
            if newline >= start:
                end = newline + 1
            else:
                newline = raw.find(b"\n", end)
                end = newline + 1 if newline != -1 else total
        chunks.append((start, raw[start:end]))
        start = end
    return tuple(chunks)


def _append_run(runs, length, style):
    length = int(length)
    if length <= 0:
        return
    if runs and runs[-1][1] == style:
        runs[-1] = (runs[-1][0] + length, style)
    else:
        runs.append((length, style))


def encode_style_runs(runs):
    """Упаковать ``(byte_length, style)`` в компактные байты для IPC."""
    out = bytearray()
    for length, style in runs or ():
        value = int(length)
        if value <= 0:
            continue
        while value >= 0x80:
            out.append((value & 0x7F) | 0x80)
            value >>= 7
        out.append(value)
        out.append(int(style) & 0xFF)
    return bytes(out)


def decode_style_runs(data):
    """Распаковать стили, полученные из фонового процесса."""
    raw = bytes(data or b"")
    runs = []
    index = 0
    size = len(raw)
    while index < size:
        value = 0
        shift = 0
        while index < size:
            byte = raw[index]
            index += 1
            value |= (byte & 0x7F) << shift
            if not (byte & 0x80):
                break
            shift += 7
        if index >= size or value <= 0:
            break
        style = raw[index]
        index += 1
        runs.append((value, style))
    return tuple(runs)


def tokenize_ltx_bytes(offset, raw):
    """Разметить одну порцию байт LTX/DLTX.

    Возвращает ``(offset, byte_length, encoded_runs)`` — чистый результат
    для передачи из дочернего процесса в UI-поток.
    """
    offset = int(offset)
    raw = bytes(raw or b"")
    text = raw.decode("utf-8", errors="replace")
    tokens = []
    position = 0
    for line in text.splitlines(keepends=True):
        for token_start, token_end, style in tokenize_line(line):
            tokens.append((
                position + token_start,
                position + token_end,
                style,
            ))
        position += len(line)

    runs = []
    cursor = 0
    for token_start, token_end, style in tokens:
        if token_start > cursor:
            _append_run(
                runs,
                len(text[cursor:token_start].encode("utf-8")),
                STYLE_DEFAULT,
            )
        _append_run(
            runs,
            len(text[token_start:token_end].encode("utf-8")),
            style,
        )
        cursor = token_end
    if cursor < len(text):
        _append_run(
            runs,
            len(text[cursor:].encode("utf-8")),
            STYLE_DEFAULT,
        )
    byte_length = sum(length for length, _style in runs)
    return offset, byte_length, encode_style_runs(runs)


def tokenize_ltx_chunk(job):
    """Top-level worker процессного пула: одна 64-КБ порция текста."""
    offset, raw = job
    return tokenize_ltx_bytes(offset, raw)


__all__ = [
    "LTX_CHUNK_BYTES",
    "STYLE_ASSIGN",
    "STYLE_COMMENT",
    "STYLE_CONSTANT",
    "STYLE_DEFAULT",
    "STYLE_DIRECTIVE",
    "STYLE_INCLUDE_PATH",
    "STYLE_KEY",
    "STYLE_KEY_DELETE",
    "STYLE_KEY_INSERT",
    "STYLE_KEY_REMOVE",
    "STYLE_LIST_VALUE",
    "STYLE_NUMBER",
    "STYLE_PARENT",
    "STYLE_PARENT_DELETE",
    "STYLE_SECTION",
    "STYLE_SECTION_DELETE",
    "STYLE_SECTION_OVERRIDE",
    "STYLE_SECTION_SAFE",
    "STYLE_VALUE",
    "can_use_process_tokenizer",
    "decode_style_runs",
    "encode_style_runs",
    "split_ltx_chunks",
    "tokenize_line",
    "tokenize_ltx_bytes",
    "tokenize_ltx_chunk",
]
