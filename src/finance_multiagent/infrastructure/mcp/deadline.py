"""Bound a synchronous MCP operation, including continuously active response bodies."""
from functools import wraps
import socket
from threading import Lock, Timer
from time import monotonic

import httpx

from finance_multiagent.shared.errors import DomainError


class Deadline:
    def __init__(self, seconds):
        self.end = monotonic() + seconds
        self._sockets = set()
        self._lock = Lock()
        self._timer = Timer(seconds, self._abort_read)
        self._timer.daemon = True
        self._timer.start()

    def check(self):
        if monotonic() >= self.end:
            raise DomainError('upstream_timeout', '数据源响应超过总时限', retryable=True)

    def timeout(self, value):
        self.check()
        remaining = self.end - monotonic()
        values = httpx.Timeout(value).as_dict()
        return httpx.Timeout(**{k: min(v, remaining) if v is not None else remaining for k, v in values.items()})

    def watch(self, response):
        network = response.extensions.get('network_stream')
        if network:
            self.watch_socket(network.get_extra_info('socket'))
        self.check()

    def watch_socket(self, connection):
        with self._lock:
            if connection is not None:
                self._sockets.add(connection)
                if monotonic() >= self.end:
                    self._shutdown(connection)
        self.check()

    @staticmethod
    def _shutdown(connection):
        try:
            connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def _abort_read(self):
        # Interrupt a silent body read too; checking only yielded SSE events would
        # miss comment heartbeats and a peer that stops between two messages.
        with self._lock:
            for connection in self._sockets:
                self._shutdown(connection)

    def close(self):
        self._timer.cancel()
        self._timer.join()


class CheckedStream(httpx.SyncByteStream):
    def __init__(self, stream, check):
        self.stream, self.check = stream, check

    def __iter__(self):
        for chunk in self.stream:
            self.check()
            yield chunk
        self.check()

    def close(self):
        self.stream.close()


def bounded(method):
    @wraps(method)
    def run(self, *args, **kwargs):
        if self._deadline is not None:
            self._deadline.check()
            return method(self, *args, **kwargs)
        deadline = self._deadline = Deadline(self.total_timeout)
        try:
            self._sockets = {connection for connection in self._sockets if connection.fileno() >= 0}
            for connection in self._sockets:
                deadline.watch_socket(connection)
            result = method(self, *args, **kwargs)
            deadline.check()
            return result
        except Exception:
            deadline.check()
            raise
        finally:
            deadline.close()
            self._deadline = None
    return run
