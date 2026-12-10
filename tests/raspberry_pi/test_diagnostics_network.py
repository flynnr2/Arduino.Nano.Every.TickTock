"""Synthetic loopback protocol tests; never contact the Pi or a LAN endpoint."""
import contextlib
import http.client
import importlib.util
import json
from pathlib import Path
import socket
from socketserver import BaseRequestHandler
import threading
import time

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / 'Raspberry.Pi/deploy/diagnostics_network.py'
SPEC = importlib.util.spec_from_file_location('diagnostics_network_test', SCRIPT)
network = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(network)


@contextlib.contextmanager
def local_server(handler=None):
    stop = threading.Event()
    server = network.Server('127.0.0.1', 0, time.monotonic() + 10)
    server.timeout = 0.02
    if handler is not None:
        server.RequestHandlerClass = handler
    def work():
        while not stop.is_set():
            server.handle_request()
    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        stop.set()
        thread.join(1)
        server.server_close()
        assert not thread.is_alive()


def endpoint(server):
    return f'http://127.0.0.1:{server.server_port}/fixture'


def request(server, method, path='/fixture', body=None, headers=None):
    connection = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=1)
    try:
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        return response.status, response.read(512)
    finally:
        connection.close()


def test_full_burst_transfers_only_fixed_synthetic_bytes_and_bounded_metrics():
    with local_server() as server:
        result = network.run_client(endpoint(server), time.monotonic() + 5, lambda: False)
    assert result['completed']
    assert result['received_bytes'] == result['sent_bytes'] == 16 * 1024 * 1024
    assert result['elapsed_seconds'] < 5
    assert len(json.dumps(result, allow_nan=False)) < 256


def test_listener_does_not_reverse_resolve_its_address(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail('synthetic listener attempted a reverse-DNS lookup')
    monkeypatch.setattr(network.socket, 'getfqdn', forbidden)
    with local_server() as server:
        code, body = request(server, 'POST', body=b'')
    assert code == 200 and json.loads(body) == {'received_bytes': 0}


@pytest.mark.parametrize('value', [
    'http://0.0.0.0:49179', 'http://8.8.8.8:49179', 'http://bench:49179',
    'https://192.168.1.2:49179', 'http://192.168.1.2',
    'http://user:NEVER_LOG_SECRET@192.168.1.2:49179',
    'http://192.168.1.2:49179/private', 'http://192.168.1.2:49179/?secret=value',
    'http://192.168.1.2:49179/#fragment', 'http://[::1]:49179',
])
def test_client_rejects_nonexplicit_or_private_data_endpoints_before_connect(value, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail('invalid endpoint attempted a connection')
    monkeypatch.setattr(network.socket, 'create_connection', forbidden)
    result = network.run_client(value, time.monotonic() + 1, lambda: False)
    assert not result['completed']
    assert result['error'] == 'invalid_protocol_or_endpoint'
    assert 'NEVER_LOG_SECRET' not in json.dumps(result)


@pytest.mark.parametrize('bind', ['0.0.0.0', '8.8.8.8', '::', 'localhost', '169.254.1.2'])
def test_server_requires_an_explicit_private_ipv4_bind(bind):
    with pytest.raises(ValueError):
        network.Server(bind, 0, time.monotonic() + 1)


@pytest.mark.parametrize('method,path,headers,body,status', [
    ('GET', '/../../etc/passwd', {}, None, 404),
    ('GET', '/fixture?file=/etc/passwd', {}, None, 404),
    ('GET', '/private', {}, None, 404),
    ('PUT', '/fixture', {}, None, 405),
    ('POST', '/fixture', {'Content-Length': '-1'}, None, 400),
    ('POST', '/fixture', {'Content-Length': 'garbage'}, None, 400),
    ('POST', '/fixture', {'Content-Length': str(network.TRANSFER_BYTES + 1)}, None, 413),
    ('POST', '/fixture', {'Content-Length': str(32 * 1024 * 1024)}, None, 413),
    ('POST', '/fixture', {'Transfer-Encoding': 'chunked'}, None, 400),
])
def test_server_rejects_arbitrary_paths_methods_and_unbounded_bodies(method, path, headers, body, status):
    with local_server() as server:
        code, response = request(server, method, path, body, headers)
    assert code == status and response == b''


def test_zero_length_health_probe_and_post_discard_never_echo_private_bytes(capsys):
    with local_server() as server:
        code, response = request(server, 'POST', body=b'')
        assert code == 200 and json.loads(response) == {'received_bytes': 0}
        code, response = request(server, 'POST', body=b'NEVER_LOG_OR_RETURN_SECRET')
        assert code == 200 and json.loads(response) == {'received_bytes': 26}
        assert b'SECRET' not in response
    output = capsys.readouterr()
    assert output.out == output.err == ''


@pytest.mark.parametrize('wire', [
    b'POST /fixture HTTP/1.0\r\n\r\n',
    b'POST /fixture HTTP/1.0\r\nContent-Length: 0\r\nContent-Length: 0\r\n\r\n',
    b'GET /fixture HTTP/1.0\r\nX-Large: ' + b'x' * (network.HEADER_BYTES + 1) + b'\r\n\r\n',
])
def test_missing_duplicate_or_oversized_headers_are_rejected(wire):
    with local_server() as server:
        with socket.create_connection(('127.0.0.1', server.server_port), timeout=1) as client:
            client.sendall(wire)
            assert client.recv(512).startswith(b'HTTP/1.0 400 ')


def test_at_most_two_handlers_even_with_slow_clients():
    lock, entered, active, peak = threading.Lock(), threading.Event(), [0], [0]
    class Counted(network.Handler):
        def handle(self):
            with lock:
                active[0] += 1
                peak[0] = max(peak[0], active[0])
                if active[0] == 2:
                    entered.set()
            try:
                super().handle()
            finally:
                with lock:
                    active[0] -= 1
    with local_server(Counted) as server:
        with contextlib.ExitStack() as stack:
            for _ in range(2):
                client = stack.enter_context(socket.create_connection(('127.0.0.1', server.server_port), timeout=1))
                client.sendall(b'GET /fixture HTTP/1.0\r\n')
            assert entered.wait(1)
            with socket.create_connection(('127.0.0.1', server.server_port), timeout=1) as third:
                third.sendall(b'POST /fixture HTTP/1.0\r\nContent-Length: 0\r\n\r\n')
                try:
                    assert third.recv(512) == b''
                except ConnectionResetError:
                    pass
            assert peak[0] == 2


@pytest.mark.parametrize('deadline,stop,error', [
    (-1, False, 'deadline_or_timeout'), (float('nan'), False, 'invalid_protocol_or_endpoint'),
    (None, False, 'invalid_protocol_or_endpoint'), (0, True, 'stopped'),
])
def test_client_honors_stop_or_invalid_deadline_before_network(deadline, stop, error, monkeypatch):
    monkeypatch.setattr(network.socket, 'create_connection', lambda *args, **kwargs:
                        pytest.fail('client ignored stop/deadline'))
    result = network.run_client('http://127.0.0.1:49179', deadline, lambda: stop)
    assert not result['completed'] and result['error'] == error


@pytest.mark.parametrize('use_internal_limit', [False, True])
def test_silent_peer_obeys_absolute_deadline_and_internal_wall_limit(use_internal_limit, monkeypatch):
    release = threading.Event()
    class Silent(BaseRequestHandler):
        def handle(self):
            release.wait(1)
    if use_internal_limit:
        monkeypatch.setattr(network, 'CLIENT_SECONDS', 0.1)
    try:
        with local_server(Silent) as server:
            deadline = time.monotonic() + (10 if use_internal_limit else 0.1)
            result = network.run_client(endpoint(server), deadline, lambda: False)
        assert not result['completed'] and result['error'] == 'deadline_or_timeout'
        assert result['elapsed_seconds'] < 0.6
    finally:
        release.set()


def test_client_checks_stop_between_transfer_chunks():
    checks = [0]
    def stop():
        checks[0] += 1
        return checks[0] > 12
    with local_server() as server:
        result = network.run_client(endpoint(server), time.monotonic() + 5, stop)
    assert not result['completed'] and result['error'] == 'stopped'
    assert 0 < result['received_bytes'] < network.TRANSFER_BYTES
    assert result['sent_bytes'] == 0


def test_client_rejects_redirect_and_wrong_fixture_instead_of_following():
    class Redirect(BaseRequestHandler):
        def handle(self):
            self.request.sendall(b'HTTP/1.0 302 Found\r\nLocation: http://8.8.8.8/private\r\nContent-Length: 0\r\n\r\n')
    with local_server(Redirect) as server:
        result = network.run_client(endpoint(server), time.monotonic() + 1, lambda: False)
    assert not result['completed'] and result['error'] == 'invalid_protocol_or_endpoint'
    assert result['received_bytes'] == result['sent_bytes'] == 0


@pytest.mark.parametrize('bad_size', [True, False])
def test_client_rejects_wrong_fixture_size_and_nonzero_data(bad_size):
    class WrongFixture(BaseRequestHandler):
        def handle(self):
            body = b'x'
            network.response(self.request, 200, body, time.monotonic() + 1,
                             lambda: False, 1 if bad_size else network.TRANSFER_BYTES)
    with local_server(WrongFixture) as server:
        result = network.run_client(endpoint(server), time.monotonic() + 1, lambda: False)
    assert not result['completed'] and result['error'] == 'invalid_protocol_or_endpoint'
    assert result['received_bytes'] == result['sent_bytes'] == 0


def test_finite_server_closes_listener_even_with_slow_incomplete_request(monkeypatch, capsys):
    ready, observed, errors = threading.Event(), [], []
    original = network.Server
    def server(*args):
        value = original(*args)
        observed.append(value)
        ready.set()
        return value
    monkeypatch.setattr(network, 'Server', server)
    def work():
        try:
            network.serve('127.0.0.1', 0, time.time() + 0.25)
        except Exception as exc:
            errors.append(exc)
    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    assert ready.wait(1)
    port = observed[0].server_port
    with socket.create_connection(('127.0.0.1', port), timeout=1) as slow:
        slow.sendall(b'GET /fixture HTTP/1.0\r\n')
        thread.join(1)
        assert not thread.is_alive() and not errors
        with pytest.raises(OSError):
            socket.create_connection(('127.0.0.1', port), timeout=0.1)
    events = [json.loads(line)['event'] for line in capsys.readouterr().out.splitlines()]
    assert events == ['synthetic_network_started', 'synthetic_network_stopped']


@pytest.mark.parametrize('offset', [-1, 0, float('nan'), network.SERVER_SECONDS + 1])
def test_server_rejects_nonfinite_or_unbounded_lifetime(offset, monkeypatch):
    monkeypatch.setattr(network, 'Server', lambda *args: pytest.fail('invalid lifetime opened listener'))
    with pytest.raises(ValueError):
        network.serve('127.0.0.1', 0, time.time() + offset)
