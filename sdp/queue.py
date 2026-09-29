"""Application component; no entry-point imports."""
import asyncio
from contextlib import asynccontextmanager


class FairJobQueue:
    """Round-robin users; FIFO within each user, with bounded global execution."""
    def __init__(self, limits):
        self.limits = limits
        self.waiting = {}
        self.running = {}
        self.last_user = None

    def pump(self):
        while sum(self.running.values()) < self.limits("max_concurrent"):
            users = [uid for uid in self.waiting
                     if self.running.get(uid, 0) < self.limits("max_per_user")]
            eligible = next((uid for uid in users if uid != self.last_user), users[0] if users else None)
            if eligible is None:
                return
            queue = self.waiting.pop(eligible)
            future = queue.pop(0)
            if queue:
                self.waiting[eligible] = queue
            if future.cancelled():
                continue
            self.running[eligible] = self.running.get(eligible, 0) + 1
            self.last_user = eligible
            future.set_result(None)

    @asynccontextmanager
    async def slot(self, uid):
        future = asyncio.get_running_loop().create_future()
        self.waiting.setdefault(uid, []).append(future)
        self.pump()
        try:
            await future
            yield
        finally:
            queue = self.waiting.get(uid, [])
            if future in queue:
                queue.remove(future)
                if not queue:
                    self.waiting.pop(uid, None)
            elif future.done() and not future.cancelled():
                self.running[uid] -= 1
                if not self.running[uid]:
                    del self.running[uid]
            self.pump()
