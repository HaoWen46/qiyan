# -*- coding: utf-8 -*-
"""论文页按来源给标签和原文链接：不再把 OSF 的 PDF 叫「你导入的 PDF」，不再一律写 arXiv。"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_card_page_labels_follow_source():
    app = (ROOT / "web" / "js" / "app.js").read_text(encoding="utf-8")
    for s in ("function sourceLabel(aid)", "function paperHome(aid, url)", "正文来自 PDF，引文可逐字核对",
              "你导入的 PDF · 只有你能看到", "${esc(sourceLabel(aid))} 原文 ↗", "在 ${sourceLabel(it.arxiv_id)} 读",
              '(p.lib === "html" || p.lib === "pdf") ? "有全文"', '(it.lib === "html" || it.lib === "pdf") ? "有全文"'):
        assert s in app, s
    for s in ("正在取原文（arXiv HTML 版", "在 arXiv 读\"", "稍后重试：https://arxiv.org/abs/${aid}"):
        assert s not in app, s


def test_pdf_text_flows_as_paragraphs():
    """PDF 抽出来的字每行都是硬换行：正文行排成行内接着流，新一段前垫空隙；每行仍是自己的节点（偏移、跳转不变）。"""
    app = (ROOT / "web" / "js" / "app.js").read_text(encoding="utf-8")
    css = (ROOT / "web" / "css" / "styles.css").read_text(encoding="utf-8")
    for s in ('const pdfFlow = paper.source === "pdf";', 'node.classList.add("pdf-line");', 'pane.appendChild(el("span", "pdf-gap"));',
              "prev.length < fullLine * 0.75", "lineIndex.push({ start: offBefore, end: off, node });"):
        assert s in app, s
    assert ".paper-text p.pdf-line { display: inline; }" in css and ".paper-text .pdf-gap { display: block;" in css


def test_list_badge_shows_for_pdf_full_text_too():
    """今日 / 研读列表每篇后面的「有全文 / 只有摘要」：正文从 PDF 取到的也要标「有全文」。
    原来外层条件只认 html 和 abstract，PDF 全文的论文什么都不标。"""
    app = (ROOT / "web" / "js" / "app.js").read_text(encoding="utf-8")
    assert 'if (p.lib === "html" || p.lib === "pdf" || p.lib === "abstract") {' in app
    assert 'if (it.lib === "html" || it.lib === "pdf" || it.lib === "abstract") {' in app
    assert 'if (p.lib === "html" || p.lib === "abstract") {' not in app
    assert 'if (it.lib === "html" || it.lib === "abstract") {' not in app
    assert 'badge.title = (p.lib === "html" || p.lib === "pdf") ? "全文已在站内，带读时引文可逐字核对"' in app


def test_abstract_only_note_says_which_kind_and_tool_layer_matches():
    """论文页「只取到摘要」后面说清是哪一种：这次没取下来（十分钟后重开会再取）还是这篇站内取不到。
    人工学生工具层照抄同样的句子。"""
    import sys
    sys.path.insert(0, str(ROOT / "server"))
    import mcp_student
    app = (ROOT / "web" / "js" / "app.js").read_text(encoding="utf-8")
    assert 'else if (paper.source !== "html") absNote = abstractOnlyNote(paper.reason);' in app
    assert 'return notes[reason] || "只取到摘要：正文引文核对不了，请先读原文";' in app
    for key, text in mcp_student._ABSTRACT_NOTES.items():
        assert f'{key}: "{text}"' in app, key                       # 页面和工具层一字不差
    assert mcp_student._ABSTRACT_DEFAULT in app
    assert mcp_student._abs_note({"source": "html"}) == "正文已取到，引文可逐字核对"
    assert mcp_student._abs_note({"source": "pdf"}) == "正文来自 PDF，引文可逐字核对"
    assert "过十分钟重开" in mcp_student._abs_note({"source": "abstract", "reason": "html_failed"})
    assert "请到原文去读" in mcp_student._abs_note({"source": "abstract", "reason": "pdf_blocked"})
    assert mcp_student._abs_note({"source": "abstract", "reason": ""}) == mcp_student._ABSTRACT_DEFAULT
    assert mcp_student._abs_note({"source": "abstract", "reason": "no_html"}) == mcp_student._ABSTRACT_DEFAULT
    for s in ("正文已取到，引文可逐字核对", "正文来自 PDF，引文可逐字核对"):
        assert s in app
