"""Current comparison in RAM; only results and provenance may be persisted."""
import json
import hashlib
import os
from pathlib import Path
import socket
import socketserver
import stat
import threading

MAX_BYTES=1024**2


def result_record(context):
    """Keep the clock-side outcome and witnesses, never external sample series."""
    value=json.loads(json.dumps(context))
    for event in value.get('events',[]):
        if event.get('station_minutes') or event.get('chart'):event['trace_unavailable']=True
        event.pop('station_minutes',None)
        event.pop('chart',None)
    return value


def _socket_path(path):
    path=Path(path)
    if len(os.fsencode(path))<96:return path
    # Unix socket names have a much smaller limit than ordinary file paths.
    root=Path('/tmp')/f'pendulum-watch-{os.getuid()}'
    if root.is_symlink():raise ValueError('Unsafe comparison socket directory')
    root.mkdir(mode=0o700,exist_ok=True)
    if root.stat().st_uid!=os.getuid():raise ValueError('Comparison socket directory has another owner')
    root.chmod(0o700)
    return root/(hashlib.sha256(str(path.resolve()).encode()).hexdigest()[:24]+'.sock')


class MemoryContext:
    def __init__(self,path):
        self.path=_socket_path(path);self.payload=b'{}';self.lock=threading.Lock();self.server=None

    def publish(self,context):
        data=json.dumps(context,allow_nan=False).encode()
        if len(data)>MAX_BYTES:raise ValueError('Current comparison exceeds its RAM allowance')
        with self.lock:self.payload=data

    def read(self):
        with self.lock:return json.loads(self.payload)

    def start(self):
        self.path.parent.mkdir(parents=True,exist_ok=True)
        if self.path.exists():
            if not stat.S_ISSOCK(self.path.lstat().st_mode):raise ValueError('Unexpected file at comparison socket')
            self.path.unlink()
        parent=self
        class Handler(socketserver.BaseRequestHandler):
            def handle(self):
                self.request.settimeout(2)
                with parent.lock:data=parent.payload
                self.request.sendall(data)
        class Server(socketserver.ThreadingMixIn,socketserver.UnixStreamServer):
            daemon_threads=True
        self.server=Server(str(self.path),Handler);self.path.chmod(0o600)
        threading.Thread(target=self.server.serve_forever,daemon=True).start()
        return self

    def close(self):
        if self.server:self.server.shutdown();self.server.server_close()
        self.path.unlink(missing_ok=True)


def read_current(path):
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as connection:
        connection.settimeout(.5);connection.connect(str(_socket_path(path)));data=bytearray()
        while len(data)<=MAX_BYTES:
            block=connection.recv(min(65536,MAX_BYTES+1-len(data)))
            if not block:break
            data.extend(block)
    if len(data)>MAX_BYTES:raise ValueError('Current comparison exceeds its RAM allowance')
    return json.loads(data)
