# -*- coding: utf-8 -*-
"""arXiv 没有网页版正文的论文改取 PDF 抽字；只有摘要时记下原因，加这条退路之前存的摘要不再锁七天。"""
import sqlite3
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import arxiv  # noqa: E402
import limits  # noqa: E402
import pdf  # noqa: E402
import reading  # noqa: E402
import sources  # noqa: E402
import store  # noqa: E402

AID = "2104.05314"
BODY = "1 Introduction\n" + ("A sentence taken from the PDF of the paper. " * 120)
WEEK, TEN_MIN = 7 * 24 * 3600, 600


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "arxiv.db")
    monkeypatch.setattr(arxiv, "CACHE_DIR", tmp_path / "cache")
    store.init_db()


def _upstream(monkeypatch, html=404, pdf_status=200, extract=None, meta=None):
    """假的 arXiv：html / pdf_status 是整数就回这个状态码（0 = 超时），是 bytes 就当响应正文。返回请求过的地址。"""
    calls: list[str] = []

    def get(url, timeout=20, max_bytes=0):
        calls.append(url)
        want = html if "/html/" in url else pdf_status
        if isinstance(want, bytes):
            return want
        if want != 200:
            raise arxiv.ArxivError(f"arXiv 返回 HTTP {want}" if want else "arXiv 响应超过总时限", want)
        return b"%PDF-1.7 fake"

    monkeypatch.setattr(arxiv, "_get", get)
    monkeypatch.setattr(pdf, "extract_pdf", extract or (lambda blob, deadline=None: {"text": BODY, "title": "Title In The PDF", "pages": 12}))
    monkeypatch.setattr(arxiv, "papers", meta or (lambda ids: [{"title": "From Meta", "summary": "abs", "url": "u"}]))
    return calls


def _lock(got) -> float:
    return got["retry_after"] - time.time()


def test_paper_without_a_web_version_is_read_from_its_pdf(monkeypatch):
    calls = _upstream(monkeypatch)
    got = arxiv.fulltext(AID, hint={"title": "Hint Title", "summary": "the abstract"})
    assert got["source"] == "pdf" and got["text"] == BODY and got["tables"] == []
    assert got["title"] == "Hint Title" and "retry_after" not in got and "reason" not in got
    assert calls == [f"https://arxiv.org/html/{AID}", f"https://arxiv.org/pdf/{AID}"]
    row = store.get_paper_text(AID)
    assert row["source"] == "pdf" and row["reason"] == "" and row["text"] == BODY
    assert arxiv.fulltext(AID)["source"] == "pdf"   # 存下来了：再打开不再问 arXiv
    assert len(calls) == 2
    assert sources.cached(AID)["source"] == "pdf"


def test_pdf_title_comes_from_the_metadata_then_from_the_pdf(monkeypatch):
    _upstream(monkeypatch)
    assert arxiv.fulltext(AID)["title"] == "From Meta"

    def down(ids):
        raise arxiv.ArxivError("连不上 arXiv")
    _upstream(monkeypatch, meta=down)
    assert arxiv.fulltext("2201.05852")["title"] == "Title In The PDF"


def test_withdrawn_paper_has_no_pdf_and_stays_an_abstract_for_a_week(monkeypatch):
    calls = _upstream(monkeypatch, pdf_status=404)
    got = arxiv.fulltext(AID, hint={"title": "T", "summary": "the abstract"})
    assert got["source"] == "abstract" and got["text"] == "the abstract" and got["reason"] == "no_pdf"
    assert WEEK - 60 < _lock(got) <= WEEK
    assert store.get_paper_text(AID)["reason"] == "no_pdf"
    assert arxiv.fulltext(AID)["source"] == "abstract" and len(calls) == 2   # 锁着：不再问


@pytest.mark.parametrize("status, reason, lock", [
    (0, "pdf_failed", TEN_MIN), (503, "pdf_failed", TEN_MIN), (429, "pdf_failed", TEN_MIN),
    (403, "pdf_blocked", WEEK), (410, "no_pdf", WEEK), (413, "pdf_too_big", WEEK),
])
def test_pdf_download_failures_are_classed_by_whether_a_retry_can_help(monkeypatch, status, reason, lock):
    _upstream(monkeypatch, pdf_status=status)
    got = arxiv.fulltext(AID, hint={"title": "T", "summary": "the abstract"})
    assert got["source"] == "abstract" and got["reason"] == reason
    assert lock - 60 < _lock(got) <= lock


@pytest.mark.parametrize("message, reason, lock", [
    ("超过 80 页", "pdf_unreadable", WEEK), ("没有文字层（扫描件）", "pdf_unreadable", WEEK),
    ("服务器还没装 PDF 解析", "pdf_failed", TEN_MIN),
])
def test_pdf_that_cannot_be_parsed(monkeypatch, message, reason, lock):
    def bad(blob, deadline=None):
        raise pdf.PdfError(message)
    _upstream(monkeypatch, extract=bad)
    got = arxiv.fulltext(AID, hint={"title": "T", "summary": "the abstract"})
    assert got["source"] == "abstract" and got["reason"] == reason
    assert lock - 60 < _lock(got) <= lock


def test_short_pdf_text_is_not_stored_as_full_text(monkeypatch):
    _upstream(monkeypatch, extract=lambda blob, deadline=None: {"text": "x" * 2000, "title": "", "pages": 1})
    got = arxiv.fulltext(AID, hint={"title": "T", "summary": "the abstract"})
    assert got["source"] == "abstract" and got["reason"] == "pdf_too_short"


@pytest.mark.parametrize("status", [0, 500, 503])
def test_web_version_that_only_failed_this_time_does_not_fall_back_to_the_pdf(monkeypatch, status):
    """网页版的正文带表格、分段干净；一次超时就把 PDF 抽的字永久存成正文，以后就再也换不回来了。"""
    calls = _upstream(monkeypatch, html=status)
    got = arxiv.fulltext(AID, hint={"title": "T", "summary": "the abstract"})
    assert got["source"] == "abstract" and got["reason"] == "html_failed"
    assert TEN_MIN - 60 < _lock(got) <= TEN_MIN
    assert calls == [f"https://arxiv.org/html/{AID}"]


def test_web_version_with_almost_no_text_also_tries_the_pdf(monkeypatch):
    calls = _upstream(monkeypatch, html=b"<html><body><article><p>Conversion failed.</p></article></body></html>")
    got = arxiv.fulltext(AID, hint={"title": "T", "summary": "the abstract"})
    assert got["source"] == "pdf" and calls[-1].endswith(f"/pdf/{AID}")


def test_web_version_is_still_preferred(monkeypatch):
    page = "<html><head><title>T</title></head><body><article><p>" + ("Full text sentence. " * 200) + "</p></article></body></html>"
    calls = _upstream(monkeypatch, html=page.encode())
    got = arxiv.fulltext(AID)
    assert got["source"] == "html" and calls == [f"https://arxiv.org/html/{AID}"]


def _put_abstract(aid, reason, days_left=6.0):
    store.put_paper_text(aid, {"id": aid, "title": "T", "source": "abstract", "text": "the abstract",
                               "url": f"https://arxiv.org/abs/{aid}", "retry_after": time.time() + days_left * 86400,
                               **({"reason": reason} if reason else {})})


def test_abstract_stored_before_this_change_is_retried_at_once(monkeypatch):
    """旧版遇到没有网页版的论文直接锁七天、不记原因。升级后这些行不用等锁过期：下次打开就去取 PDF。"""
    _put_abstract(AID, "")
    assert store.get_paper_text(AID)["reason"] == ""
    assert not arxiv.locked(store.get_paper_text(AID)) and not sources.abstract_locked(AID, store.get_paper_text(AID))
    assert arxiv.cached(AID) is None
    calls = _upstream(monkeypatch)
    assert arxiv.fulltext(AID)["source"] == "pdf" and len(calls) == 2
    assert store.get_paper_text(AID)["source"] == "pdf"


def test_abstract_stored_by_this_version_keeps_its_lock(monkeypatch):
    _put_abstract(AID, "no_pdf")
    calls = _upstream(monkeypatch)
    assert arxiv.locked(store.get_paper_text(AID)) and sources.abstract_locked(AID, store.get_paper_text(AID))
    assert arxiv.fulltext(AID)["source"] == "abstract" and calls == []
    _put_abstract("2201.05852", "no_pdf", days_left=-0.01)   # 锁到期了照常重取
    assert not arxiv.locked(store.get_paper_text("2201.05852"))


def test_lock_rule_for_other_sources_is_unchanged():
    """OSF / OpenAlex 的摘要行没有换取法，旧行（没记原因）照旧锁到期。"""
    for ref in ("openalex:W4390954339", "psyarxiv:abcde"):
        _put_abstract(ref, "")
        assert sources.abstract_locked(ref, store.get_paper_text(ref))
    _put_abstract("openalex:W1", "", days_left=-0.01)
    assert not sources.abstract_locked("openalex:W1", store.get_paper_text("openalex:W1"))
    assert not sources.abstract_locked(AID, None)


def test_prewarm_picks_up_old_arxiv_abstracts_and_skips_locked_ones(monkeypatch):
    monkeypatch.setattr(reading, "kits", lambda: {"k": {"papers": [
        {"arxiv_id": AID, "title": "old row"}, {"arxiv_id": "2201.05852", "title": "new row"}]}})
    monkeypatch.setattr(store, "paper_dir_counts", lambda: {})
    _put_abstract(AID, "")
    _put_abstract("2201.05852", "pdf_blocked")
    assert [aid for aid, _pin, _hint in reading.warm_targets()] == [AID]


def test_reason_is_only_kept_for_abstracts(monkeypatch):
    store.put_paper_text(AID, {"id": AID, "title": "T", "source": "pdf", "text": BODY, "reason": "pdf_failed"})
    assert store.get_paper_text(AID)["reason"] == ""


def test_old_database_gets_the_reason_column(tmp_path, monkeypatch):
    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE paper_text (arxiv_id TEXT PRIMARY KEY, sha TEXT NOT NULL DEFAULT '', source TEXT NOT NULL, "
                "title TEXT NOT NULL DEFAULT '', url TEXT NOT NULL DEFAULT '', text TEXT NOT NULL, tables TEXT NOT NULL DEFAULT '[]', "
                "retry_after REAL NOT NULL DEFAULT 0, bytes INTEGER NOT NULL DEFAULT 0, pinned INTEGER NOT NULL DEFAULT 0, fetched_at TEXT NOT NULL)")
    con.execute("INSERT INTO paper_text(arxiv_id, source, text, retry_after, fetched_at) VALUES(?,?,?,?,?)",
                (AID, "abstract", "the abstract", time.time() + 6 * 86400, "2026-11-28T05:56:00+00:00"))
    con.commit()
    con.close()
    monkeypatch.setattr(store, "DB_PATH", path)
    store.init_db()
    row = store.get_paper_text(AID)
    assert row["reason"] == "" and row["text"] == "the abstract"
    assert not arxiv.locked(row)
    store.init_db()   # 再启动一次不重复加列


def test_size_limit_from_arxiv_is_reported_as_413(monkeypatch):
    def too_big(req, timeout, max_bytes):
        raise limits.SizeLimitError("响应超过 9 MB")

    def too_slow(req, timeout, max_bytes):
        raise limits.ReadLimitError("超过总时限")
    monkeypatch.setattr(arxiv, "_LAST_CALL", [0.0])
    monkeypatch.setattr(arxiv, "fetch", too_big)
    with pytest.raises(arxiv.ArxivError) as big:
        arxiv._get("https://arxiv.org/pdf/x", timeout=1, max_bytes=10)
    assert big.value.status == 413
    monkeypatch.setattr(arxiv, "_LAST_CALL", [0.0])
    monkeypatch.setattr(arxiv, "fetch", too_slow)
    with pytest.raises(arxiv.ArxivError) as slow:
        arxiv._get("https://arxiv.org/pdf/x", timeout=1, max_bytes=10)
    assert slow.value.status == 0


def test_prewarm_report_says_why_papers_stayed_abstract_only(monkeypatch):
    from fastapi.testclient import TestClient
    import main
    monkeypatch.setenv("ADMIN_TOKEN", "a" * 32)
    results = {AID: {"source": "pdf", "text": BODY}, "2203.15646": {"source": "abstract", "reason": "no_pdf"},
               "2611.32374": {"source": "abstract", "reason": "pdf_failed"}, "2611.34196": {"source": "abstract", "reason": "html_failed"},
               "2611.34848": {"source": "abstract", "reason": "html_failed"}, "psyarxiv:abcde": {"source": "abstract"}}
    monkeypatch.setattr(reading, "warm_targets", lambda: [(aid, False, {}) for aid in results])
    monkeypatch.setattr(reading, "warm_fetch", lambda aid, hint=None: results[aid])
    r = TestClient(main.app).post("/api/admin/papers/warm?budget=60", headers={"X-Admin-Token": "a" * 32})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["done"] == 6 and body["abstract_only"] == 5
    assert body["why"] == {"no_pdf": 1, "pdf_failed": 1, "html_failed": 2, "unknown": 1}
