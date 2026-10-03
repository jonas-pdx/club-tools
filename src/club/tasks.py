"""Reusable CE tasks and a pool-wide HTTP concurrency/rate limiter."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
import math
import random
import threading
import time
from typing import Callable

from requests.adapters import HTTPAdapter


def validate_limits(maxrequests, delay, jitter):
    if isinstance(maxrequests, bool) or not isinstance(maxrequests, int) or maxrequests < 1:
        raise ValueError('maxrequests must be a positive integer')
    for name, value in [('delay', delay), ('jitter', jitter)]:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
            raise ValueError(f'{name} must be a finite nonnegative number of seconds')


class RequestLimiter:
    """Limit in-flight requests and space starts globally within this pool.

    Limits may be changed while workers run. In-flight requests finish normally;
    new requests observe the updated cap and start interval.
    """
    def __init__(self, maxrequests=8, delay=0.25, jitter=0.25):
        self._condition = threading.Condition()
        self._active = 0
        self._last_start = None
        self._jitter_fraction = 0.0
        self.configure(maxrequests=maxrequests, delay=delay, jitter=jitter)

    def configure(self, *, maxrequests=None, delay=None, jitter=None):
        with self._condition:
            count = self.maxrequests if maxrequests is None else maxrequests
            pause = self.delay if delay is None else delay
            spread = self.jitter if jitter is None else jitter
            validate_limits(count, pause, spread)
            self.maxrequests, self.delay, self.jitter = count, pause, spread
            self._condition.notify_all()

    @contextmanager
    def slot(self):
        with self._condition:
            while True:
                remaining = 0 if self._last_start is None else (
                    self._last_start + self.delay + self._jitter_fraction * self.jitter - time.monotonic()
                )
                if self._active < self.maxrequests and remaining <= 0:
                    self._active += 1
                    self._last_start = time.monotonic()
                    self._jitter_fraction = random.random()
                    break
                self._condition.wait(timeout=max(remaining, 0.001) if self._active < self.maxrequests else None)
        try:
            yield
        finally:
            with self._condition:
                self._active -= 1
                self._condition.notify_all()


class LimitedAdapter(HTTPAdapter):
    """Every wire request, including redirect hops, consumes a shared slot."""
    def __init__(self, limiter):
        self.limiter = limiter
        super().__init__(max_retries=0)

    def send(self, request, **kwargs):
        if kwargs.get('stream'):
            raise ValueError('Streaming requests are not supported by the CE request limiter')
        with self.limiter.slot():
            response = super().send(request, **kwargs)
            # Keep the slot until the body finishes, not just until headers arrive.
            response.content
            return response


@dataclass(frozen=True)
class CETask:
    name: str
    operation: Callable


class CETaskPool:
    """Submit callable(client, ...) operations and collect concurrent Futures.

    Each worker owns its client/session. All workers share the HTTP limiter.
    A task may make several requests or return directly from a cache.
    """
    def __init__(self, options, *, workers=None):
        from .session import ClubClient
        self.options = options
        self.limiter = RequestLimiter(options.maxrequests, options.delay, options.jitter)
        self._local = threading.local()
        self._clients = []
        self._clients_lock = threading.Lock()
        self._client_type = ClubClient
        self._executor = ThreadPoolExecutor(max_workers=workers or options.maxrequests, thread_name_prefix='club')

    def _run(self, operation, args, kwargs):
        if not hasattr(self._local, 'client'):
            client = self._client_type(self.options, limiter=self.limiter)
            self._local.client = client
            with self._clients_lock:
                self._clients.append(client)
        return operation(self._local.client, *args, **kwargs)

    def submit(self, task, *args, **kwargs):
        operation = task.operation if isinstance(task, CETask) else task
        return self._executor.submit(self._run, operation, args, kwargs)

    def close(self, *, cancel_pending=False):
        self._executor.shutdown(wait=True, cancel_futures=cancel_pending)
        for client in self._clients:
            client.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
