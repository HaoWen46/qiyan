# -*- coding: utf-8 -*-
"""limits.fetch_ranged：大文件分段并行取。本地起一个认 Range 的小服务，不出网。"""
from __future__ import annotations

import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import limits  # noqa: E402

BLOB = bytes(range(256)) * 1200  # 307200 字节，每段内容都不一样，拼错顺序一定对不上


class _Ranged(BaseHTTPRequestHandler):
    """/file 认 Range；/moved 先 302 到 /file；/plain 不认 Range；/late 过 2.5 秒才应答；/drip 正文慢慢给；每个请求记一笔。
    stall 里登记的起点：第一次被要到时先睡 stall_s 秒（模拟一条卡住的连接），第二次起正常。"""
    hits: list[str] = []
    stall: set[int] = set()
    stall_s = 3.0
    stalled: set[int] = set()
    lock = threading.Lock()

    def log_message(self, *a):  # noqa: D401
        pass

    def do_GET(self):  # noqa: N802
        rng = self.headers.get("Range") or ""
        with self.lock:
            self.hits.append(f"{self.path} {rng}")
        if self.path == "/moved":
            self.send_response(302)
            self.send_header("Location", "/file")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path == "/late":            # 2.5 秒之后才开口；那时对方多半已经走了
            time.sleep(2.5)
            try:
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()
            except OSError:
                pass
            return
        if self.path == "/drip":            # 马上回响应头，正文分四次慢慢给（不认 Range）
            self.send_response(200)
            self.send_header("Content-Length", str(len(BLOB)))
            self.end_headers()
            step = len(BLOB) // 4
            try:
                for i in range(0, len(BLOB), step):
                    self.wfile.write(BLOB[i:i + step])
                    self.wfile.flush()
                    time.sleep(0.3)
            except OSError:
                pass
            return
        if self.path == "/plain" or not rng:
            try:
                self.send_response(200)
                self.send_header("Content-Length", str(len(BLOB)))
                self.end_headers()
                self.wfile.write(BLOB)
            except OSError:
                pass
            return
        s, e = (int(x) for x in rng.split("=", 1)[1].split("-"))
        e = min(e, len(BLOB) - 1)
        with self.lock:
            first = s in self.stall and s not in self.stalled
            if first:
                self.stalled.add(s)
        if first:
            time.sleep(self.stall_s)
        body = BLOB[s:e + 1]
        self.send_response(206)
        self.send_header("Content-Range", f"bytes {s}-{e}/{len(BLOB)}")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass


@pytest.fixture
def srv():
    _Ranged.hits, _Ranged.stall, _Ranged.stalled, _Ranged.stall_s = [], set(), set(), 3.0
    s = ThreadingHTTPServer(("127.0.0.1", 0), _Ranged)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{s.server_address[1]}"
    s.shutdown()
    s.server_close()


def test_pieces_come_back_in_order_through_a_redirect(srv):
    got = limits.fetch_ranged(srv + "/moved", {"User-Agent": "t"}, timeout=10, max_bytes=1_000_000, workers=6, chunk=40_000)
    assert got == BLOB
    ranged = [h for h in _Ranged.hits if h.startswith("/file bytes=")]
    assert "/file bytes=0-0" in ranged                      # 第一问只要一个字节，跟完重定向
    assert _Ranged.hits.count("/moved bytes=0-0") == 1      # 重定向只走一次，各段直接问最终地址
    assert len(ranged) >= 1 + 8                             # 307200 / 40000 → 8 段


def test_server_without_range_support_is_a_plain_download(srv):
    assert limits.fetch_ranged(srv + "/plain", timeout=10, max_bytes=1_000_000) == BLOB
    assert len(_Ranged.hits) == 1


def test_a_stalled_connection_does_not_hold_the_file(srv):
    """有一段的连接卡住 3 秒：空下来的线程重做这一段，整份在卡住的那条回来之前就齐了。"""
    _Ranged.stall = {80_000}
    t0 = time.monotonic()
    got = limits.fetch_ranged(srv + "/file", timeout=10, max_bytes=1_000_000, workers=4, chunk=40_000)
    assert got == BLOB and time.monotonic() - t0 < 2.5
    assert sum(1 for h in _Ranged.hits if h == "/file bytes=80000-119999") == 2


def test_size_and_time_limits(srv):
    with pytest.raises(limits.SizeLimitError):
        limits.fetch_ranged(srv + "/file", timeout=10, max_bytes=100_000)
    assert _Ranged.hits == ["/file bytes=0-0"]              # 知道总长度就停，一段正文都不取
    assert issubclass(limits.SizeLimitError, limits.ReadLimitError)
    _Ranged.stall, _Ranged.stall_s = set(range(0, len(BLOB), 40_000)), 5.0
    t0 = time.monotonic()
    with pytest.raises(limits.ReadLimitError) as exc:       # 每一段第一次都卡 5 秒：一秒的总时限到了就放弃
        limits.fetch_ranged(srv + "/file", timeout=1.0, max_bytes=1_000_000, workers=2, chunk=40_000)
    assert not isinstance(exc.value, limits.SizeLimitError) and time.monotonic() - t0 < 3


def test_answer_limit_gives_up_on_a_host_that_does_not_answer(srv):
    """调用方还有别的地址可试：这一处半秒没等到响应头就放弃，不等满总时限。"""
    t0 = time.monotonic()
    with pytest.raises(limits.ReadLimitError) as exc:
        limits.fetch_ranged(srv + "/late", timeout=10, max_bytes=1_000_000, answer=0.5)
    assert time.monotonic() - t0 < 2.0 and "没有等到响应" in str(exc.value)
    assert not isinstance(exc.value, limits.SizeLimitError)


def test_answer_limit_only_covers_the_response_headers(srv):
    """响应头马上到、正文要一秒多：answer 不管正文，照常取完。"""
    assert limits.fetch_ranged(srv + "/drip", timeout=10, max_bytes=1_000_000, answer=0.5) == BLOB
    assert limits.fetch_ranged(srv + "/file", timeout=10, max_bytes=1_000_000, answer=0.5) == BLOB


def test_answer_limit_also_bounds_the_dns_wait(srv, monkeypatch):
    """域名解析打断不了，看门狗关 socket 也管不到它：第一问的解析最多等 answer 秒；正文各段没有这个限制。"""
    real, waits = limits._resolve, []

    def spy(host, port, wait):
        waits.append(wait)
        return real(host, port, wait)
    monkeypatch.setattr(limits, "_resolve", spy)
    assert limits.fetch_ranged(srv + "/file", timeout=10, max_bytes=1_000_000, answer=0.5) == BLOB
    assert waits[0] <= 0.5 and len(waits) > 1 and min(waits[1:]) > 0.5

    def slow(host, port, wait):         # 解析 1.2 秒才回来
        time.sleep(min(wait, 1.2))
        if wait < 1.2:
            raise limits.ReadLimitError("超过总时限（域名解析）")
        return real(host, port, wait)
    monkeypatch.setattr(limits, "_resolve", slow)
    t0 = time.monotonic()
    with pytest.raises(limits.ReadLimitError) as exc:
        limits.fetch_ranged(srv + "/file", timeout=10, max_bytes=1_000_000, answer=0.3)
    assert time.monotonic() - t0 < 1.0 and "没有等到响应" in str(exc.value)


def test_refusal_classes():
    assert [limits.refusal(c) for c in (401, 403, 451)] == ["blocked"] * 3
    assert [limits.refusal(c) for c in (404, 410)] == ["gone"] * 2
    assert [limits.refusal(c) for c in (429, 500, 502, 503)] == [""] * 4
