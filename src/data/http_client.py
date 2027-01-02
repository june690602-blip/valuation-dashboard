"""`requests.get`·`post`와 똑같이 쓰되, 인증서 목록은 한 번만 읽는다 (ADR-0058).

## 왜 필요한가

`requests.get`은 부를 때마다 TLS 설정을 새로 만들고 CA 목록 파일을 통째로 다시 읽는다.
한 번이면 티가 안 나지만 한국 종목 하나를 열면 네이버에만 수십 번 나간다. 실측(같은 PC ·
네이버 50건): **CPU 22초 → 0.2초.** 분석 계산이 아니라 이 읽기가 CPU의 대부분이었다.
CPU가 0.1개인 무료 서버에서는 그 차이가 그대로 방문자의 대기가 된다.

## 무엇을 바꾸지 않았나

- **검증은 그대로 한다.** 인증서도 호스트 이름도 본다. 같은 목록을 다시 읽지 않을 뿐이다.
- **연결은 재사용하지 않는다.** 재사용하면 더 빠르지만, 서버가 막 끊은 연결을 집어 실패하는
  경우가 새로 생긴다. 원천이 무료라 실패를 늘리지 않는 쪽을 골랐다. 쿠키도 요청끼리 섞이지
  않는다 — `requests.get`이 원래 그렇다.
"""
from __future__ import annotations

import os
from functools import lru_cache

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.ssl_ import create_urllib3_context


def _ca_path(env=None) -> str:
    """requests가 고르는 것과 같은 CA 목록. 환경변수를 존중한다(한글 경로 우회 · ADR-0027)."""
    env = os.environ if env is None else env
    return env.get("REQUESTS_CA_BUNDLE") or env.get("CURL_CA_BUNDLE") or requests.certs.where()


@lru_cache(maxsize=1)
def _tls_context():
    """프로세스에 하나뿐인 TLS 설정. urllib3가 스스로 만들 때와 같은 설정에 목록만 얹는다."""
    ctx = create_urllib3_context()
    ctx.load_verify_locations(_ca_path())
    # urllib3는 연결마다 이 목록을 다시 건다. 설정을 나눠 쓰면 다른 스레드가 읽는 메모리를
    # 푸는 셈이라(파이썬 3.12 · gh-134698) 한 번만 걸고 뒤의 호출은 흘려보낸다.
    ctx.set_alpn_protocols(["http/1.1"])
    ctx.set_alpn_protocols = lambda _protocols: None
    return ctx


class _SharedTLSAdapter(HTTPAdapter):
    def init_poolmanager(self, *args, **kwargs):
        kwargs["ssl_context"] = _tls_context()
        super().init_poolmanager(*args, **kwargs)

    def proxy_manager_for(self, proxy, **kwargs):
        return super().proxy_manager_for(proxy, ssl_context=_tls_context(), **kwargs)

    def cert_verify(self, conn, url, verify, cert):
        if not verify:
            # 설정이 하나뿐이라 한 요청이 끄면 모두가 꺼진다.
            raise ValueError("공유 TLS 설정에서는 인증서 검증을 끌 수 없습니다.")
        super().cert_verify(conn, url, verify, cert)
        # 여기 경로가 남아 있으면 urllib3가 연결마다 목록을 다시 읽는다. 이미 읽어 두었다.
        conn.ca_certs = None


def _request(method: str, url: str, **kwargs) -> requests.Response:
    with requests.Session() as session:
        session.mount("https://", _SharedTLSAdapter())
        return session.request(method, url, **kwargs)


def get(url: str, **kwargs) -> requests.Response:
    return _request("GET", url, **kwargs)


def post(url: str, **kwargs) -> requests.Response:
    return _request("POST", url, **kwargs)
