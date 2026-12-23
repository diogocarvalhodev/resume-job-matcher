"""Event loop whose clock jumps to the next timer instead of waiting for it."""

import asyncio
import selectors
from concurrent.futures import ThreadPoolExecutor


class _JumpingSelector(selectors.DefaultSelector):
    loop: "VirtualClockLoop"

    def select(self, timeout=None):
        if timeout is None or timeout <= 0:
            return super().select(timeout)
        if self.loop.threads_running:
            # Real work, such as a query, takes no virtual time. Its end wakes the selector.
            return super().select(None)
        self.loop.advance(timeout)
        return super().select(0)


class VirtualClockLoop(asyncio.SelectorEventLoop):
    def __init__(self):
        self._now = 0.0
        self.threads_running = 0
        self._threads = ThreadPoolExecutor(max_workers=16)
        selector = _JumpingSelector()
        selector.loop = self
        super().__init__(selector)

    def time(self):
        return self._now

    def advance(self, seconds):
        self._now += seconds

    def run_in_executor(self, executor, func, *args):
        self.threads_running += 1
        work = self._threads.submit(func, *args)
        future = asyncio.wrap_future(work, loop=self)
        # Registered after wrap_future: the result reaches the loop before the count drops,
        # so the clock cannot jump between them. A cancelled wait still counts its thread.
        work.add_done_callback(lambda _: self.call_soon_threadsafe(self._thread_finished))
        return future

    def _thread_finished(self):
        self.threads_running -= 1

    def close(self):
        self._threads.shutdown()
        super().close()


def run(coroutine):
    with asyncio.Runner(loop_factory=VirtualClockLoop) as runner:
        return runner.run(coroutine)
