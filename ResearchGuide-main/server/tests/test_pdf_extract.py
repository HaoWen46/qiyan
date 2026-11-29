# -*- coding: utf-8 -*-
"""pdf.extract_pdf：抽出来的文字里不留控制字符。用假的 pypdf，不依赖解析库装没装。"""
from __future__ import annotations

import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pdf  # noqa: E402


class _Page:
    def __init__(self, text):
        self.text = text

    def extract_text(self):
        return self.text


def _reader(pages, title=""):
    class Reader:
        is_encrypted = False
        metadata = types.SimpleNamespace(title=title)

        def __init__(self, fh):
            self.pages = [_Page(t) for t in pages]
    return types.SimpleNamespace(PdfReader=Reader)


def test_control_characters_are_dropped_from_pdf_text(monkeypatch):
    """2026-11-29 实测 openalex:W4383312630 的公式里有 56 个 \\x00（减号的字形查不到字符）：去掉；换行、制表、回车照留，换页换成换行。"""
    pages = ["yt\x00 1 + \x02x\n" + "word " * 500, "second\tpage\r\nline\x0c\x7f\x85" + "more " * 200]
    monkeypatch.setitem(sys.modules, "pypdf", _reader(pages, title="A\x00 title"))
    got = pdf.extract_pdf(b"%PDF fake")
    assert got["text"].startswith("yt 1 + x\n") and "second\tpage\r\nline\n\nmore " in got["text"]
    assert not [ch for ch in got["text"] if ord(ch) < 32 and ch not in "\n\t\r"]
    assert got["title"] == "A title" and got["pages"] == 2
    assert pdf.clean_text("a\x00b\nc\td") == "ab\nc\td"
    # 换页、垂直制表、NEL：splitlines 把它们当断行，换成换行，行的划分不变
    assert pdf.clean_text("p1\x0cp2\x0bp3\x85p4") == "p1\np2\np3\np4"


def test_a_sentence_that_had_a_nul_can_be_quoted():
    """带 \\x00 的那一句，学生照页面打出来的字在原文里找不到；清掉以后找得到。"""
    import quotes
    body = ("1 Introduction\n" + "filler sentence about the economy and energy. " * 60
            + "\nThe lagged term yt\x00 1 enters the model with a positive sign in every specification we estimate.\n"
            + "more filler text here. " * 60)
    typed = "The lagged term yt 1 enters the model with a positive sign in every specification we estimate."
    assert quotes.locate(typed, {"id": "x", "text": body, "source": "pdf"})["found"] is False
    assert quotes.locate(typed, {"id": "x", "text": pdf.clean_text(body), "source": "pdf"})["found"] is True
