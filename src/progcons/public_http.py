"""Public-only synchronous news fetching; DNS checks are pinned to TCP connects.

Only article/search/comment collectors use this transport. DB, Redis, local API
and configured LLM clients keep their existing networking.
"""
from __future__ import annotations

import ipaddress
import socket
import ssl
import time
from contextlib import contextmanager
from urllib.parse import urlsplit

import certifi
import httpcore
import httpx


class UnsafeURL(ValueError):
    """Destination rejected before an HTTP connection is made."""


def public_ip(value):
    address=ipaddress.ip_address(value)
    if isinstance(address,ipaddress.IPv6Address):
        if address.ipv4_mapped:return public_ip(str(address.ipv4_mapped))
        # Transition routes may embed destinations with different address policy.
        if address.sixtofour or address.teredo:return False
        if address in ipaddress.ip_network('64:ff9b::/96') or address in ipaddress.ip_network('64:ff9b:1::/48'):
            return False
    if isinstance(address,ipaddress.IPv4Address):
        if address==ipaddress.ip_address('168.63.129.16'):return False  # Azure platform virtual address
        if address in ipaddress.ip_network('192.0.0.0/24') or address in ipaddress.ip_network('192.88.99.0/24'):
            return False
    return address.is_global and not (address.is_multicast or address.is_reserved or address.is_unspecified)


def validate_url(value):
    try:
        url=httpx.URL(value);parts=urlsplit(str(url));host=(url.host or '').lower().rstrip('.')
        if url.scheme not in ('http','https') or not host or parts.username is not None or parts.password is not None:
            raise UnsafeURL('SEC-07: 공개 HTTP(S) URL만 사용할 수 있습니다.')
        if (url.port or (443 if url.scheme=='https' else 80)) not in (80,443):
            raise UnsafeURL('SEC-07: 뉴스 수집은 80/443 포트만 허용합니다.')
        if '%' in host or host=='localhost' or host.endswith(('.localhost','.local','.internal','.test','.invalid','.example')):
            raise UnsafeURL('SEC-07: 로컬/특수 호스트는 허용하지 않습니다.')
        try:address=ipaddress.ip_address(host)
        except ValueError:
            if all(char in '0123456789.' for char in host):
                raise UnsafeURL('SEC-07: 축약/비표준 숫자 IP 표기는 허용하지 않습니다.')
            if '.' not in host or host in ('example.com','example.org','example.net'):
                raise UnsafeURL('SEC-07: 공개 호스트 이름이 필요합니다.')
        else:
            if not public_ip(str(address)):raise UnsafeURL('SEC-07: 공개 IP가 아닙니다.')
        return url.copy_with(fragment=None)
    except (httpx.InvalidURL,UnicodeError) as exc:
        raise UnsafeURL('SEC-07: URL 형식이 올바르지 않습니다.') from exc


def is_public_url(value):
    """Cheap syntax/literal-IP prefilter; DNS policy is enforced at TCP connect."""
    try:validate_url(value);return True
    except (UnsafeURL,ValueError,TypeError):return False


def resolve_public(host,port):
    try:records=socket.getaddrinfo(host,port,type=socket.SOCK_STREAM,proto=socket.IPPROTO_TCP)
    except OSError as exc:raise httpcore.ConnectError('News destination DNS resolution failed') from exc
    addresses=list(dict.fromkeys(row[4][0] for row in records))
    if not addresses or any(not public_ip(value) for value in addresses):
        raise UnsafeURL('SEC-07: DNS 결과에 비공개/특수 IP가 포함되어 있습니다.')
    return addresses


class PublicBackend(httpcore.NetworkBackend):
    def __init__(self):self.backend=httpcore.SyncBackend()

    def connect_tcp(self,host,port,timeout=None,local_address=None,socket_options=None):
        if port not in (80,443) or local_address is not None:
            raise UnsafeURL('SEC-07: 지원하지 않는 TCP 목적지 설정입니다.')
        started=time.monotonic();addresses=resolve_public(host,port);last=None
        for address in addresses:
            remaining=None if timeout is None else timeout-(time.monotonic()-started)
            if remaining is not None and remaining<=0:raise httpcore.ConnectTimeout('News connection deadline exceeded')
            try:
                # Numeric IP is used here. The original host remains in httpcore's
                # request origin, Host header and TLS server_hostname.
                return self.backend.connect_tcp(address,port,timeout=remaining,socket_options=socket_options)
            except (httpcore.ConnectError,httpcore.ConnectTimeout) as exc:last=exc
        raise last or httpcore.ConnectError('No public news address connected')

    def connect_unix_socket(self,*args,**kwargs):raise UnsafeURL('SEC-07: Unix socket 수집은 허용하지 않습니다.')
    def sleep(self,seconds):time.sleep(seconds)


@contextmanager
def mapped_errors():
    try:yield
    except (httpcore.TimeoutException,httpcore.NetworkError,httpcore.ProtocolError,
            httpcore.ProxyError,httpcore.UnsupportedProtocol) as exc:
        # Preserve callers' httpx retry/error behavior without importing private HTTPX APIs.
        names=('ConnectTimeout','ReadTimeout','WriteTimeout','PoolTimeout','ConnectError','ReadError',
               'WriteError','LocalProtocolError','RemoteProtocolError','UnsupportedProtocol','ProxyError')
        kind=next((getattr(httpx,name) for name in names if isinstance(exc,getattr(httpcore,name))),httpx.TransportError)
        raise kind(str(exc)) from exc


class CoreStream(httpx.SyncByteStream):
    def __init__(self,stream):self.stream=stream
    def __iter__(self):
        with mapped_errors():yield from self.stream
    def close(self):
        with mapped_errors():self.stream.close()


class PublicTransport(httpx.BaseTransport):
    def __init__(self):
        self.pool=httpcore.ConnectionPool(
            ssl_context=ssl.create_default_context(cafile=certifi.where()),
            network_backend=PublicBackend(),max_connections=4,max_keepalive_connections=0,
            retries=0,http1=True,http2=False)

    def handle_request(self,request):
        url=validate_url(request.url)
        if request.method!='GET':raise UnsafeURL('SEC-07: 뉴스 수집 transport는 GET 전용입니다.')
        core_request=httpcore.Request(method=request.method,
            url=httpcore.URL(scheme=url.raw_scheme,host=url.raw_host,port=url.port,target=url.raw_path),
            headers=request.headers.raw,content=request.stream,extensions=request.extensions)
        with mapped_errors():response=self.pool.handle_request(core_request)
        return httpx.Response(response.status,headers=response.headers,stream=CoreStream(response.stream),
                              extensions=response.extensions)

    def close(self):
        with mapped_errors():self.pool.close()


def origin(url):return (url.scheme,url.host,url.port or (443 if url.scheme=='https' else 80))


def public_get(url,*,headers=None,params=None,timeout=30,authorize=None,before_request=None,
               after_response=None,total_timeout=None,max_redirects=4):
    """GET with checked redirects; never accept a caller-supplied proxy/transport/auth override."""
    current=validate_url(url);deadline=None if total_timeout is None else time.monotonic()+total_timeout
    with httpx.Client(transport=PublicTransport(),trust_env=False,follow_redirects=False,timeout=timeout) as client:
        safe_headers=httpx.Headers(headers or {})
        safe_headers.pop('Host',None)
        request=client.build_request('GET',current,headers=safe_headers,params=params)
        for hop in range(max_redirects+1):
            validate_url(request.url)
            if authorize:authorize(str(request.url))
            if before_request:before_request(str(request.url))
            remaining=timeout if deadline is None else min(timeout,deadline-time.monotonic())
            if remaining<=0:raise httpx.TimeoutException('News request deadline exceeded')
            request.extensions['timeout']={'connect':remaining,'read':remaining,'write':remaining,'pool':remaining}
            response=client.send(request,follow_redirects=False)
            if after_response:after_response(str(request.url),response)
            if response.status_code not in (301,302,303,307,308):return response
            response.close()
            if hop==max_redirects:raise UnsafeURL('SEC-07: 리디렉션 한도를 초과했습니다.')
            location=response.headers.get('location')
            if not location:raise UnsafeURL('SEC-07: 리디렉션 목적지가 없습니다.')
            destination=validate_url(request.url.join(location))
            if request.url.scheme=='https' and destination.scheme=='http':
                raise UnsafeURL('SEC-07: HTTPS에서 HTTP로의 이동은 허용하지 않습니다.')
            next_headers=request.headers
            if origin(destination)!=origin(request.url):
                client.cookies.clear()
                next_headers={k:v for k,v in request.headers.items() if k.lower() in ('user-agent','accept','accept-language','accept-encoding')}
            request=client.build_request('GET',destination,headers=next_headers)
    raise UnsafeURL('SEC-07: 리디렉션 처리를 완료하지 못했습니다.')
