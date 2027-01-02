"""요청마다 인증서 목록을 다시 읽지 않는다 — 단, 검증은 그대로 한다 (ADR-0058).

`requests.get`은 부를 때마다 TLS 설정을 새로 만들고 CA 목록을 통째로 다시 읽는다. 종목
하나를 열면 네이버에만 수십 번 나가므로 그 읽기가 CPU의 대부분이었다. 무료 서버는 CPU가
0.1개라 그대로 옮기면 첫 분석이 분 단위가 된다.

여기서 지키는 것은 둘이다 — **다시 읽지 않는가**, 그리고 **그러면서도 검증을 끄지
않았는가**.
"""
from __future__ import annotations

import re
import socket
import ssl
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import requests

from src.data import http_client

ROOT = Path(__file__).resolve().parents[1]

# 방문자가 기다리는 길에 있는 모듈. 여기서 `requests.get`을 직접 부르면 되돌아간 것이다.
HOT_PATH = ("naver.py", "bonds.py", "kr_etf_provider.py", "kr_shares.py",
            "news.py", "opendart.py", "gemini.py")


class _CountingContext(ssl.SSLContext):
    """CA 목록을 몇 번 읽었는지 센다."""

    loads = 0

    def load_verify_locations(self, *args, **kwargs):
        type(self).loads += 1
        return super().load_verify_locations(*args, **kwargs)


class _NotTlsServer:
    """TLS가 아닌 답을 주고 끊는 서버 — 연결 시도까지만 가면 되므로 인증서가 필요 없다."""

    def __enter__(self):
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()
        return self

    def _serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                conn.recv(1024)
                conn.sendall(b"not tls\r\n")

    def __exit__(self, *exc):
        self.sock.close()


class SharedContextTests(unittest.TestCase):
    def test_requests_do_not_reload_the_ca_list(self):
        ctx = _CountingContext(ssl.PROTOCOL_TLS_CLIENT)
        _CountingContext.loads = 0
        with _NotTlsServer() as server, \
                patch.object(http_client, "_tls_context", return_value=ctx):
            for _ in range(3):
                with self.assertRaises(requests.exceptions.SSLError):
                    http_client.get(f"https://127.0.0.1:{server.port}/", timeout=5)
        self.assertEqual(_CountingContext.loads, 0)

    def test_later_connections_do_not_touch_the_shared_alpn_list(self):
        """urllib3는 연결마다 ALPN 목록을 다시 건다. 파이썬 3.12에서는 다른 스레드가 그 메모리를
        읽는 중에 풀릴 수 있다(gh-134698) — 한 번 건 뒤로는 손대지 않는다."""
        ctx = http_client._tls_context()
        with patch.object(ssl.SSLContext, "set_alpn_protocols") as underlying:
            ctx.set_alpn_protocols(["http/1.1"])
        underlying.assert_not_called()

    def test_a_proxy_uses_the_same_context(self):
        manager = http_client._SharedTLSAdapter().proxy_manager_for("http://127.0.0.1:3128")
        self.assertIs(manager.connection_pool_kw["ssl_context"], http_client._tls_context())

    def test_the_context_is_built_once(self):
        self.assertIs(http_client._tls_context(), http_client._tls_context())


class VerificationStaysOnTests(unittest.TestCase):
    def test_the_context_verifies_certificate_and_hostname(self):
        ctx = http_client._tls_context()
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)
        self.assertGreater(ctx.cert_store_stats()["x509_ca"], 50)

    def test_turning_verification_off_is_refused(self):
        """공유 설정이라 한 요청이 끄면 **모두가** 꺼진다 — 조용히 받아 주지 않는다."""
        with self.assertRaises(ValueError):
            http_client.get("https://127.0.0.1:9/", timeout=1, verify=False)
        self.assertEqual(http_client._tls_context().verify_mode, ssl.CERT_REQUIRED)

    def test_a_ca_bundle_from_the_environment_is_respected(self):
        """한글 경로 우회(ADR-0027)가 `CURL_CA_BUNDLE`을 건다 — requests와 같은 순서로 읽는다."""
        self.assertEqual(http_client._ca_path({"CURL_CA_BUNDLE": "b.pem"}), "b.pem")
        self.assertEqual(http_client._ca_path(
            {"REQUESTS_CA_BUNDLE": "a.pem", "CURL_CA_BUNDLE": "b.pem"}), "a.pem")
        self.assertEqual(http_client._ca_path({}), requests.certs.where())


class HotPathTests(unittest.TestCase):
    def test_hot_path_modules_go_through_the_shared_client(self):
        for name in HOT_PATH:
            src = (ROOT / "src" / "data" / name).read_text(encoding="utf-8")
            self.assertIsNone(re.search(r"\brequests\.(get|post)\(", src), name)


if __name__ == "__main__":
    unittest.main()
