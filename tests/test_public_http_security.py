"""No external requests or production settings; DNS and TCP delegates are controlled."""
import socket
import ssl
from types import SimpleNamespace
from unittest import TestCase, main
from unittest.mock import MagicMock, patch

import httpcore
import httpx

from progcons import public_http as m


def dns(addresses):
    return [(socket.AF_INET6 if ':' in address else socket.AF_INET,socket.SOCK_STREAM,
             socket.IPPROTO_TCP,'',(address,443,0,0) if ':' in address else (address,443)) for address in addresses]


class RecordedStream(httpcore.NetworkStream):
    def __init__(self,data):
        self.inner=httpcore.MockStream([data]);self.written=[];self.tls=[]
    def read(self,max_bytes,timeout=None):return self.inner.read(max_bytes,timeout)
    def write(self,buffer,timeout=None):self.written.append(buffer);return self.inner.write(buffer,timeout)
    def close(self):return self.inner.close()
    def start_tls(self,ssl_context,server_hostname=None,timeout=None):
        self.tls.append((ssl_context,server_hostname));return self
    def get_extra_info(self,info):return None


class PublicHTTPTests(TestCase):
    def test_invalid_schemes_ports_userinfo_and_internal_literals_are_blocked_without_dns(self):
        urls=['file:///etc/passwd','ftp://news.publisher.com/a','http://u:p@news.publisher.com',
              'http://localhost/','http://localhost./','http://a.local/','http://metadata.google.internal/',
              'http://127.0.0.1/','http://127.1/','http://2130706433/','http://169.254.169.254/',
              'http://10.0.0.1/','http://192.168.0.78/','http://100.100.100.200/',
              'http://168.63.129.16/','http://[::1]/','http://[::ffff:127.0.0.1]/',
              'http://[fe80::1%25eth0]/','http://[2002:7f00:1::]/','http://[64:ff9b::7f00:1]/',
              'https://news.publisher.com:5432/']
        with patch.object(m.socket,'getaddrinfo') as resolve:
            for url in urls:
                with self.subTest(url=url),self.assertRaises(m.UnsafeURL):m.validate_url(url)
        resolve.assert_not_called()

    def test_private_dns_and_mixed_public_private_answers_are_rejected_before_tcp(self):
        for addresses in (['127.0.0.1'],['169.254.169.254'],['10.0.0.1'],['::1'],['8.8.8.8','192.168.0.78']):
            backend=m.PublicBackend();backend.backend=MagicMock()
            with self.subTest(addresses=addresses),patch.object(m.socket,'getaddrinfo',return_value=dns(addresses)),self.assertRaises(m.UnsafeURL):
                backend.connect_tcp('news.publisher.com',443,timeout=2)
            backend.backend.connect_tcp.assert_not_called()

    def test_checked_ip_not_domain_is_used_for_tcp_and_original_tls_sni_host_are_preserved(self):
        stream=RecordedStream(b'HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok')
        backend=MagicMock();backend.connect_tcp.return_value=stream
        with patch.object(m.httpcore,'SyncBackend',return_value=backend), \
             patch.object(m.socket,'getaddrinfo',return_value=dns(['8.8.8.8'])) as resolve:
            response=m.public_get('https://news.publisher.com/story?q=1',headers={'Host':'wrong.internal'})
        self.assertEqual(response.text,'ok');self.assertEqual(str(response.url),'https://news.publisher.com/story?q=1')
        self.assertEqual(backend.connect_tcp.call_args.args,('8.8.8.8',443));resolve.assert_called_once()
        self.assertIn(b'Host: news.publisher.com',b''.join(stream.written))
        context,hostname=stream.tls[0]
        self.assertEqual(hostname,'news.publisher.com');self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode,ssl.CERT_REQUIRED)

    def test_domain_rebinding_on_redirect_cannot_create_second_tcp_connection(self):
        stream=RecordedStream(b'HTTP/1.1 302 Found\r\nLocation: https://news.publisher.com/next\r\nContent-Length: 0\r\nConnection: close\r\n\r\n')
        backend=MagicMock();backend.connect_tcp.return_value=stream
        with patch.object(m.httpcore,'SyncBackend',return_value=backend), \
             patch.object(m.socket,'getaddrinfo',side_effect=[dns(['8.8.8.8']),dns(['127.0.0.1'])]), \
             self.assertRaises(m.UnsafeURL):m.public_get('https://news.publisher.com/')
        backend.connect_tcp.assert_called_once()

    def test_redirect_to_literal_metadata_is_rejected_before_follow_request(self):
        seen=[]
        def handler(request):
            seen.append(str(request.url));return httpx.Response(302,headers={'Location':'http://169.254.169.254/latest/meta-data/'})
        with patch.object(m,'PublicTransport',return_value=httpx.MockTransport(handler)),self.assertRaises(m.UnsafeURL):
            m.public_get('https://news.publisher.com/')
        self.assertEqual(len(seen),1)

    def test_cross_origin_redirect_drops_keys_cookie_referer_and_custom_secret_headers(self):
        seen=[]
        def handler(request):
            seen.append(request)
            if len(seen)==1:
                return httpx.Response(302,headers={'Location':'https://other.publisher.com/next',
                    'Set-Cookie':'session=server-secret; Domain=.publisher.com; Path=/'})
            return httpx.Response(200,text='ok')
        headers={'Authorization':'KakaoAK secret','X-NCP-APIGW-API-KEY':'naver-secret',
                 'X-NCP-APIGW-API-KEY-ID':'id-secret','Cookie':'user=secret',
                 'Referer':'https://private.publisher.com/token','X-Custom-Secret':'secret','User-Agent':'test-agent'}
        with patch.object(m,'PublicTransport',return_value=httpx.MockTransport(handler)):
            result=m.public_get('https://news.publisher.com/start',headers=headers,params={'query':'fixture'})
        self.assertEqual(result.status_code,200);self.assertIn('query=fixture',str(seen[0].url))
        for name in ('authorization','x-ncp-apigw-api-key','x-ncp-apigw-api-key-id','cookie','referer','x-custom-secret'):
            self.assertNotIn(name,seen[1].headers)
        self.assertEqual(seen[1].headers['host'],'other.publisher.com')
        self.assertEqual(seen[1].headers['user-agent'],'test-agent');self.assertNotIn('query=',str(seen[1].url))

    def test_same_origin_redirect_preserves_api_credentials(self):
        seen=[]
        def handler(request):
            seen.append(request)
            return httpx.Response(307,headers={'Location':'/next'}) if len(seen)==1 else httpx.Response(200,text='ok')
        with patch.object(m,'PublicTransport',return_value=httpx.MockTransport(handler)):
            m.public_get('https://news.publisher.com/',headers={'X-NCP-APIGW-API-KEY':'fixture'})
        self.assertEqual(seen[1].headers['x-ncp-apigw-api-key'],'fixture')

    def test_https_downgrade_and_redirect_loop_are_bounded(self):
        for location,count in (('http://news.publisher.com/next',1),('/loop',5)):
            transport=httpx.MockTransport(lambda request, location=location:httpx.Response(302,headers={'Location':location}))
            with patch.object(m,'PublicTransport',return_value=transport),patch.object(transport,'handle_request',wraps=transport.handle_request) as send, \
                 self.assertRaises(m.UnsafeURL):m.public_get('https://news.publisher.com/')
            self.assertEqual(send.call_count,count)

    def test_domain_policy_is_rechecked_for_each_redirect_before_following(self):
        seen=[]
        def authorize(url):
            if httpx.URL(url).host!='news.publisher.com':raise ValueError('domain not allowed')
        def handler(request):
            seen.append(request);return httpx.Response(302,headers={'Location':'https://other.publisher.com/'})
        with patch.object(m,'PublicTransport',return_value=httpx.MockTransport(handler)),self.assertRaises(ValueError):
            m.public_get('https://news.publisher.com/',authorize=authorize)
        self.assertEqual(len(seen),1)

    def test_environment_proxy_is_not_used_by_news_client(self):
        client=httpx.Client
        with patch.dict('os.environ',{'HTTP_PROXY':'http://127.0.0.1:9','HTTPS_PROXY':'http://127.0.0.1:9'}), \
             patch.object(m,'PublicTransport',return_value=httpx.MockTransport(lambda request:httpx.Response(200))), \
             patch.object(m.httpx,'Client',wraps=client) as construct:
            self.assertEqual(m.public_get('https://news.publisher.com/').status_code,200)
        self.assertIs(construct.call_args.kwargs['trust_env'],False)

    def test_connect_timeout_is_mapped_to_existing_httpx_exception_type(self):
        backend=MagicMock();backend.connect_tcp.side_effect=httpcore.ConnectTimeout('fixture')
        with patch.object(m.httpcore,'SyncBackend',return_value=backend),patch.object(m.socket,'getaddrinfo',return_value=dns(['8.8.8.8'])), \
             self.assertRaises(httpx.ConnectTimeout):m.public_get('https://news.publisher.com/')

    def test_public_ipv6_and_ipv4_fallback_use_only_validated_numeric_addresses(self):
        backend=m.PublicBackend();backend.backend=MagicMock()
        backend.backend.connect_tcp.side_effect=[httpcore.ConnectError('IPv6 fixture failure'),'stream']
        with patch.object(m.socket,'getaddrinfo',return_value=dns(['2606:4700:4700::1111','8.8.8.8'])):
            self.assertEqual(backend.connect_tcp('news.publisher.com',443,timeout=2),'stream')
        self.assertEqual([c.args[0] for c in backend.backend.connect_tcp.call_args_list],['2606:4700:4700::1111','8.8.8.8'])

    def test_unix_socket_and_arbitrary_transport_methods_are_not_supported(self):
        with self.assertRaises(m.UnsafeURL):m.PublicBackend().connect_unix_socket('/var/run/docker.sock')
        with m.PublicTransport() as transport,self.assertRaises(m.UnsafeURL):
            transport.handle_request(httpx.Request('POST','https://news.publisher.com/'))

    def test_collector_uses_checked_fetch_and_does_not_retry_rejected_destination(self):
        from progcons.collectors import base
        from progcons.collectors.base import Collector
        class Dummy(Collector):
            def collect(self):return []
        collector=Dummy(SimpleNamespace(allowed_domains=[]),SimpleNamespace(user_agent='test',request_timeout_seconds=1))
        with patch.object(base,'wait_for_provider'),patch.object(base,'public_get',side_effect=m.UnsafeURL('fixture')) as get, \
             self.assertRaises(m.UnsafeURL):collector.get('http://127.0.0.1/')
        get.assert_called_once()

    def test_body_hydration_uses_checked_fetch_with_deadline_and_domain_callback(self):
        import progcons.article_bodies as body
        response=httpx.Response(200,text='html',request=httpx.Request('GET','https://news.publisher.com/'))
        settings=SimpleNamespace(user_agent='test',article_body_timeout_seconds=4)
        with patch.object(body,'public_get',return_value=response) as get,patch.object(body.trafilatura,'extract',return_value='fixture article'):
            self.assertEqual(body._fetch_body(settings,SimpleNamespace(url='https://news.publisher.com/'),None),'fixture article')
        self.assertEqual(get.call_args.kwargs['total_timeout'],4)
        self.assertTrue(callable(get.call_args.kwargs['authorize']))

    def test_comment_and_ranking_adapters_use_checked_fetch(self):
        import progcons.comment_candidates as candidates
        import progcons.naver_comments as comments
        response=httpx.Response(200,text='<html></html>',request=httpx.Request('GET','https://news.naver.com/'))
        settings=SimpleNamespace(user_agent='test',request_timeout_seconds=1,naver_comment_template_id='fixture',
                                 naver_comment_request_delay_seconds=0,naver_comment_ranking_url='https://news.naver.com/',
                                 naver_comment_candidate_max_articles=1)
        with patch('progcons.provider_pacing.wait_for_provider'),patch('progcons.provider_pacing.observe_provider_response'), \
             patch.object(comments,'public_get',return_value=response) as get:
            comments.NaverCommentClient(settings)._get(comments.NaverArticleRef(1,1,'123:456','https://news.naver.com/'),page=1,page_size=1)
        get.assert_called_once()
        with patch.object(candidates,'public_get',return_value=response) as get:
            self.assertEqual(candidates.NaverCommentRankingClient(settings).fetch(),[])
        get.assert_called_once()

    def test_unprotected_browser_path_fails_before_browser_start(self):
        from progcons.collectors.browser import BrowserCollector
        with self.assertRaisesRegex(RuntimeError,'SEC-07'):
            BrowserCollector(SimpleNamespace(),SimpleNamespace()).collect()

    def test_real_local_tls_handshake_checks_certificate_hostname(self):
        import http.server
        import subprocess
        import tempfile
        import threading
        from pathlib import Path
        with tempfile.TemporaryDirectory() as temporary:
            key=Path(temporary)/'key.pem';cert=Path(temporary)/'cert.pem'
            subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','1',
                            '-subj','/CN=news.publisher.com','-addext','subjectAltName=DNS:news.publisher.com',
                            '-keyout',str(key),'-out',str(cert)],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            class Handler(http.server.BaseHTTPRequestHandler):
                def do_GET(self):
                    self.send_response(200);self.send_header('Content-Length','2');self.end_headers();self.wfile.write(b'ok')
                def log_message(self,*args):pass
            server=http.server.HTTPServer(('127.0.0.1',0),Handler)
            context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);context.load_cert_chain(cert,key)
            server.socket=context.wrap_socket(server.socket,server_side=True)
            worker=threading.Thread(target=server.serve_forever,daemon=True);worker.start()
            real_backend=httpcore.SyncBackend()
            client_context=ssl.create_default_context(cafile=str(cert))
            # Only this test delegate maps a validated public fixture IP to our loopback TLS fixture.
            # Production PublicBackend still supplies the validated numeric destination.
            def connect(host,port,**kwargs):
                self.assertEqual(host,'8.8.8.8')
                return real_backend.connect_tcp('127.0.0.1',server.server_port,**kwargs)
            backend=MagicMock();backend.connect_tcp.side_effect=connect
            try:
                with patch.object(m.httpcore,'SyncBackend',return_value=backend), \
                     patch.object(m.socket,'getaddrinfo',side_effect=lambda host,port,*args,**kwargs:
                         dns(['8.8.8.8']) if host!='127.0.0.1' else self.original_getaddrinfo(host,port,*args,**kwargs)), \
                     patch.object(m.ssl,'create_default_context',return_value=client_context):
                    self.assertEqual(m.public_get('https://news.publisher.com/').text,'ok')
                    with self.assertRaises(httpx.ConnectError):m.public_get('https://other.publisher.com/')
            finally:server.shutdown();worker.join();server.server_close()

    original_getaddrinfo=staticmethod(socket.getaddrinfo)


if __name__=='__main__':main()
