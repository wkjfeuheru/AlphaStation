import time

import httpx
import pytest

from finance_multiagent.shared.errors import DomainError
from finance_multiagent.infrastructure.mcp.client import McpClient
from finance_multiagent.infrastructure.mcp.client import SseMcpClient


class SlowStream(httpx.SyncByteStream):
    def __init__(self, chunks):
        self.chunks = chunks
        self.closed = False

    def __iter__(self):
        for chunk in self.chunks:
            time.sleep(.01)
            yield chunk

    def close(self):
        self.closed = True


@pytest.mark.parametrize('content_type,chunk', [
    ('text/event-stream', b': heartbeat\n\n'),
    ('text/event-stream', b': unfinished'),
    ('application/json', b' '),
])
def test_stream_activity_cannot_extend_total_deadline(content_type, chunk):
    stream = SlowStream([chunk]*40)
    client = McpClient('http://test/mcp', timeout=.05)
    client._client.close()
    client._client = httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200,
        headers={'content-type': content_type}, stream=stream)))
    started = time.monotonic()
    try:
        with pytest.raises(DomainError) as caught:
            client.call_tool('test', {})
        assert caught.value.code == 'upstream_timeout'
        assert time.monotonic()-started < .25
        assert stream.closed
    finally:
        client.close()


def test_tool_discovery_pages_share_one_deadline():
    count = 0
    def reply(request):
        nonlocal count
        import json
        payload = json.loads(request.content)
        count += 1
        time.sleep(.02)
        return httpx.Response(200, json={'jsonrpc': '2.0', 'id': payload['id'],
            'result': {'tools': [], 'nextCursor': str(count) if count < 15 else None}})
    client = McpClient('http://test/mcp', timeout=.05)
    client._initialized = True
    client._client.close()
    client._client = httpx.Client(transport=httpx.MockTransport(reply))
    try:
        with pytest.raises(DomainError) as caught:
            client.list_tools()
        assert caught.value.code == 'upstream_timeout' and count < 10
    finally:
        client.close()


def test_legacy_sse_heartbeats_also_have_deadline():
    stream = SlowStream([b'event: endpoint\ndata: /messages\n\n']+[b': heartbeat\n\n']*40)
    def reply(request):
        return (httpx.Response(200, headers={'content-type': 'text/event-stream'}, stream=stream)
                if request.method == 'GET' else httpx.Response(202))
    client = SseMcpClient('http://test/sse', timeout=.05)
    client._client.close()
    client._client = httpx.Client(transport=httpx.MockTransport(reply))
    try:
        with pytest.raises(DomainError) as caught:
            client.call_tool('test', {})
        assert caught.value.code == 'upstream_timeout'
    finally:
        client.close()


@pytest.mark.parametrize('phase', ['headers', 'body', 'legacy_ack'])
def test_real_socket_deadline_interrupts_slow_streams(phase):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread
    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'
        def log_message(self, *_):
            pass
        def do_GET(self):
            self.close_connection = True
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.end_headers()
            self.wfile.write(b'event: endpoint\ndata: /messages\n\n')
            self.wfile.flush()
            time.sleep(1.2)
        def do_POST(self):
            self.close_connection = True
            self.rfile.read(int(self.headers.get('Content-Length', '0')))
            try:
                if phase == 'headers':
                    self.wfile.write(b'HTTP/1.1 200 OK\r\nX-Slow: ')
                else:
                    self.send_response(202 if phase == 'legacy_ack' else 200)
                    self.send_header('Content-Type', 'text/event-stream')
                    self.end_headers()
                for _ in range(60):
                    self.wfile.write(b'x' if phase == 'headers' else b': heartbeat\n\n')
                    self.wfile.flush()
                    time.sleep(.02)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = Thread(target=lambda: server.serve_forever(poll_interval=.01), daemon=True)
    thread.start()
    cls = SseMcpClient if phase == 'legacy_ack' else McpClient
    client = cls(f'http://127.0.0.1:{server.server_port}/mcp', timeout=.3, total_timeout=.12)
    started = time.monotonic()
    try:
        with pytest.raises(DomainError) as caught:
            client.call_tool('test', {})
        assert caught.value.code == 'upstream_timeout'
        assert time.monotonic() - started < .8
    finally:
        client.close()
        server.shutdown()
        server.server_close()
        thread.join()
