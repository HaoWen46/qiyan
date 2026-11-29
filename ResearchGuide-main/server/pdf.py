# -*- coding: utf-8 -*-
"""导入 PDF：抽文字层。页数 / 字数 / 加密在这里拦。"""
from __future__ import annotations

import re
import time
from io import BytesIO
from typing import Any

_BREAK = re.compile(r"[\x0b\x0c\x1c-\x1e\x85]")
_CTRL = re.compile(r"[\x00-\x08\x0e-\x1b\x1f\x7f-\x84\x86-\x9f]")


def clean_text(text: str) -> str:
    """去掉控制字符（换行、制表、回车留着；换页、垂直制表这类 str.splitlines 当成断行的换成换行）。
    字体里查不到对应字符的字形（公式里的减号、连字）抽出来常是 \\x00：页面上是看不见的字符，学生抄不出来，
    原句核对也就对不上；SQLite 的 length() 数到它就停。"""
    return _CTRL.sub("", _BREAK.sub("\n", text))


class PdfError(Exception):
    pass


def extract_pdf(data: bytes, deadline: float | None = None) -> dict[str, Any]:
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise PdfError("服务器还没装 PDF 解析") from exc
    try:
        reader = PdfReader(BytesIO(data))
    except Exception as exc:
        raise PdfError("读不了这份 PDF") from exc
    if getattr(reader, "is_encrypted", False):
        raise PdfError("这份 PDF 要密码")
    pages = list(reader.pages)
    if len(pages) > 80:
        raise PdfError("超过 80 页")
    parts: list[str] = []
    for page in pages:
        if deadline and time.time() > deadline:
            raise PdfError("解析超过 30 秒")
        try:
            parts.append(page.extract_text() or "")
        except Exception:
            parts.append("")
    text = clean_text("\n".join(parts))
    if len(text) > 600_000:
        raise PdfError("文字太多")
    if len(text.strip()) == 0:
        raise PdfError("没有文字层（扫描件）")
    if len(text) < 2000:
        raise PdfError(f"文字太少（{len(text)} 字，至少 2000）")
    title = ""
    meta = getattr(reader, "metadata", None)
    if meta is not None:
        title = clean_text(str(getattr(meta, "title", "") or ""))[:200]
    return {"text": text, "pages": len(pages), "title": title}
