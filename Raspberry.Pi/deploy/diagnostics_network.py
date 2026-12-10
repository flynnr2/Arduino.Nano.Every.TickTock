#!/usr/bin/env python3
"""Finite, synthetic LAN transfer load; no files, proxies, credentials or redirects."""
import argparse
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer
import ipaddress
import json
import math
import socket
from socketserver import BaseRequestHandler, TCPServer
import threading
import time
from urllib.parse import urlsplit

TRANSFER_BYTES = 16 * 1024 * 1024
CHUNK_BYTES = 64 * 1024
HEADER_BYTES = 16 * 1024
SOCKET_SECONDS = 2
CLIENT_SECONDS = 25
SERVER_SECONDS = 9 * 60 * 60
ZEROS = bytes(CHUNK_BYTES)
LAN = tuple(ipaddress.ip_network(value) for value in
            ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', '127.0.0.0/8'))


def private_ip(value):
    address = ipaddress.ip_address(value)
    if address.version != 4 or not any(address in network for network in LAN):
        raise ValueError('explicit_private_ipv4_required')
    return str(address)


def target(endpoint):
    parsed = urlsplit(endpoint)
    if (parsed.scheme != 'http' or parsed.username is not None or parsed.password is not None or
            parsed.path not in ('', '/', '/fixture') or parsed.query or parsed.fragment):
        raise ValueError('invalid_endpoint')
    host = private_ip(parsed.hostname or '')
    port = parsed.port
    if port is None or not 1 <= port <= 65535:
        raise ValueError('explicit_port_required')
    return host, port


def check(sock, deadline, stop):
    remaining = deadline - time.monotonic()
    if stop():
        raise InterruptedError('stopped')
    if remaining <= 0:
        raise TimeoutError('deadline')
    sock.settimeout(min(SOCKET_SECONDS, remaining))


def receive(sock, size, deadline, stop):
    check(sock, deadline, stop)
    value = sock.recv(size)
    if not value:
        raise ConnectionError('unexpected_eof')
    return value


def send(sock, value, deadline, stop):
    check(sock, deadline, stop)
    sock.sendall(value)


def headers(sock, deadline, stop):
    raw = bytearray()
    while b'\r\n\r\n' not in raw:
        raw.extend(receive(sock, 4096, deadline, stop))
        if len(raw.split(b'\r\n\r\n', 1)[0]) > HEADER_BYTES:
            raise ValueError('headers_too_large')
    head, body = bytes(raw).split(b'\r\n\r\n', 1)
    lines = head.decode('ascii').split('\r\n')
    fields = {}
    for line in lines[1:]:
        key, separator, value = line.partition(':')
        key = key.lower()
        if not separator or not key or key in fields:
            raise ValueError('invalid_headers')
        fields[key] = value.strip()
    if 'transfer-encoding' in fields:
        raise ValueError('transfer_encoding_forbidden')
    return lines[0], fields, body


def length(fields, maximum):
    value = fields.get('content-length', '')
    if not value or len(value) > 8 or any(c not in '0123456789' for c in value):
        raise ValueError('invalid_content_length')
    count = int(value)
    if count > maximum:
        raise OverflowError('content_length_limit')
    return count


def response(sock, code, body, deadline, stop, content_length=None):
    size = len(body) if content_length is None else content_length
    head = (f'HTTP/1.0 {code} Result\r\nContent-Length: {size}\r\n'
            'Connection: close\r\nX-Pendulum-Synthetic: zeros-v1\r\n\r\n').encode('ascii')
    send(sock, head, deadline, stop)
    if body:
        send(sock, body, deadline, stop)


class Handler(BaseRequestHandler):
    def handle(self):
        sock, server = self.request, self.server
        deadline, stop = server.deadline, lambda: time.monotonic() >= server.deadline
        try:
            first, fields, initial = headers(sock, deadline, stop)
            parts = first.split(' ')
            if len(parts) != 3 or parts[2] not in ('HTTP/1.0', 'HTTP/1.1'):
                raise ValueError('invalid_request')
            method, path, _ = parts
            if path != '/fixture':
                response(sock, 404, b'', deadline, stop)
            elif method == 'GET':
                if initial or ('content-length' in fields and length(fields, 0) != 0):
                    raise ValueError('get_body_forbidden')
                response(sock, 200, b'', deadline, stop, TRANSFER_BYTES)
                for _ in range(TRANSFER_BYTES // CHUNK_BYTES):
                    send(sock, ZEROS, deadline, stop)
            elif method == 'POST':
                expected = length(fields, TRANSFER_BYTES)
                if len(initial) > expected:
                    raise ValueError('excess_body')
                received = len(initial)
                while received < expected:
                    received += len(receive(sock, min(CHUNK_BYTES, expected - received), deadline, stop))
                body = json.dumps({'received_bytes': received}, separators=(',', ':')).encode('ascii')
                response(sock, 200, body, deadline, stop)
            else:
                response(sock, 405, b'', deadline, stop)
        except (OSError, ValueError, OverflowError) as exc:
            try:
                response(sock, 413 if isinstance(exc, OverflowError) else 400, b'', deadline, stop)
            except OSError:
                pass


class Server(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False
    request_queue_size = 2

    def __init__(self, bind, port, deadline):
        self.deadline = deadline
        self.slots = threading.BoundedSemaphore(2)
        super().__init__((private_ip(bind), port), Handler)
        self.timeout = 0.25

    def server_bind(self):
        TCPServer.server_bind(self)
        # HTTPServer normally reverse-resolves its bind address; this fixture
        # needs no DNS, and a resolver must not delay its finite lifetime.
        self.server_name, self.server_port = self.server_address[:2]

    def process_request(self, request, address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()

    def handle_error(self, request, address):
        pass  # No request paths, bodies or unbounded per-request logging.


def serve(bind, port, until):
    seconds = until - time.time()
    if not math.isfinite(seconds) or not 0 < seconds <= SERVER_SECONDS:
        raise ValueError('serve_until_must_be_future_within_nine_hours')
    with Server(bind, port, time.monotonic() + seconds) as server:
        print(json.dumps({'event': 'synthetic_network_started', 'port': server.server_port}), flush=True)
        while time.monotonic() < server.deadline:
            server.timeout = min(0.25, max(0, server.deadline - time.monotonic()))
            server.handle_request()
    print(json.dumps({'event': 'synthetic_network_stopped'}), flush=True)


def run_client(endpoint, deadline, stop_callback):
    """One GET+POST, <=32 MiB, <=25s and the caller's absolute monotonic deadline.

    sent_bytes counts completed chunks; a failing final send may have sent a partial chunk.
    No response body, endpoint, headers or exception text enters returned metrics.
    """
    started = time.monotonic()
    metrics = dict(completed=False, received_bytes=0, sent_bytes=0)
    try:
        host, port = target(endpoint)
        if not isinstance(deadline, (int, float)) or isinstance(deadline, bool) or not math.isfinite(deadline):
            raise ValueError('invalid_deadline')
        deadline = min(deadline, started + CLIENT_SECONDS)
        for method in ('GET', 'POST'):
            if stop_callback():
                raise InterruptedError('stopped')
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError('deadline')
            with socket.create_connection((host, port), timeout=min(SOCKET_SECONDS, remaining)) as sock:
                request = (f'{method} /fixture HTTP/1.0\r\nHost: {host}:{port}\r\n'
                           'Connection: close\r\n' +
                           (f'Content-Length: {TRANSFER_BYTES}\r\n' if method == 'POST' else '') + '\r\n')
                send(sock, request.encode('ascii'), deadline, stop_callback)
                if method == 'POST':
                    for _ in range(TRANSFER_BYTES // CHUNK_BYTES):
                        send(sock, ZEROS, deadline, stop_callback)
                        metrics['sent_bytes'] += CHUNK_BYTES
                first, fields, initial = headers(sock, deadline, stop_callback)
                if first not in ('HTTP/1.0 200 Result', 'HTTP/1.1 200 Result') or fields.get('x-pendulum-synthetic') != 'zeros-v1':
                    raise ValueError('invalid_fixture_response')
                expected = length(fields, TRANSFER_BYTES if method == 'GET' else 256)
                if method == 'GET' and expected != TRANSFER_BYTES or len(initial) > expected:
                    raise ValueError('invalid_fixture_size')
                received, body = 0, bytearray()
                chunk = initial
                while received < expected:
                    if not chunk:
                        chunk = receive(sock, min(CHUNK_BYTES, expected - received), deadline, stop_callback)
                    received += len(chunk)
                    if method == 'GET':
                        if chunk != ZEROS[:len(chunk)]:
                            raise ValueError('non_synthetic_fixture')
                        metrics['received_bytes'] += len(chunk)
                    else:
                        body.extend(chunk)
                    chunk = b''
                if method == 'POST' and json.loads(body).get('received_bytes') != TRANSFER_BYTES:
                    raise ValueError('invalid_post_acknowledgement')
        if stop_callback():
            raise InterruptedError('stopped')
        if time.monotonic() >= deadline:
            raise TimeoutError('deadline')
        metrics['completed'] = True
    except (OSError, ValueError, OverflowError, TypeError, AttributeError) as exc:
        metrics['error'] = ('stopped' if isinstance(exc, InterruptedError) else
                            'deadline_or_timeout' if isinstance(exc, TimeoutError) else
                            'invalid_protocol_or_endpoint' if isinstance(exc, (ValueError, TypeError, AttributeError)) else
                            'connection_error')
    metrics['elapsed_seconds'] = time.monotonic() - started
    return metrics


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bind', required=True, help='Explicit private IPv4 address; never a wildcard')
    parser.add_argument('--port', type=int, required=True)
    parser.add_argument('--serve-until', required=True, help='Timezone-aware ISO UTC end, at most nine hours away')
    args = parser.parse_args()
    try:
        end = datetime.fromisoformat(args.serve_until.replace('Z', '+00:00'))
        if end.tzinfo is None or end.utcoffset() != timezone.utc.utcoffset(end) or not 1 <= args.port <= 65535:
            raise ValueError('invalid_end_or_port')
        serve(args.bind, args.port, end.timestamp())
    except (OSError, ValueError) as exc:
        parser.exit(2, f'{type(exc).__name__}: invalid bind, port or finite UTC end\n')
