"""Engine contracts and adapters. Delivery exceptions must reach the job owner.

Callbacks are injected at composition time; adapters never import bot.py and
never own global configuration, Telegram credentials or mutable job state.
"""
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Protocol


@dataclass(frozen=True)
class EngineRequest:
    bot: Any
    message: Any
    url: str
    strict: bool = True
    ladder: tuple[int, ...] = ()
    prefer_merge: bool = False
    audio: bool = False
    use_cache: bool = True


@dataclass(frozen=True)
class EngineResult:
    engine: str
    status: str
    sent_message: Any = None

    @property
    def terminal(self):
        return self.status in {"sent", "sent_silent", "toobig"}

    @property
    def delivered(self):
        return self.status in {"sent", "sent_silent"}


class Engine(Protocol):
    name: str

    async def run(self, request: EngineRequest) -> EngineResult: ...


class YtdlpEngine:
    name = "ytdlp"

    def __init__(self, video: Callable[..., Awaitable], audio: Callable[..., Awaitable], raw_video=None):
        self.video, self.audio = video, audio
        self.raw_video = raw_video

    async def run(self, request: EngineRequest) -> EngineResult:
        if request.audio:
            status, sent = await self.audio(request.bot, request.message, request.url)
        elif not request.use_cache and self.raw_video is not None:
            status, sent = await self.raw_video(request.bot, request.message, request.url,
                                               list(request.ladder), request.prefer_merge,
                                               allow_silent=not request.strict)
        else:
            status = await self.video(request.bot, request.message, request.url, request.url,
                                      list(request.ladder), request.prefer_merge,
                                      allow_silent=not request.strict)
            sent = None
        return EngineResult(self.name, status, sent)


class CobaltEngine:
    name = "cobalt"

    def __init__(self, send: Callable[..., Awaitable], enabled: Callable[[], bool], name="cobalt"):
        self.send, self.enabled = send, enabled
        self.name = name

    async def run(self, request: EngineRequest) -> EngineResult:
        if request.audio or not self.enabled():
            return EngineResult(self.name, "unavailable")
        sent = await self.send(request.bot, request.message, request.url, strict=request.strict)
        return EngineResult(self.name, "sent" if sent else "fail")


class TikwmEngine:
    name = "tikwm"

    def __init__(self, send: Callable[..., Awaitable]):
        self.send = send

    async def run(self, request: EngineRequest) -> EngineResult:
        if request.audio:
            return EngineResult(self.name, "unavailable")
        sent = await self.send(request.bot, request.message, request.url)
        return EngineResult(self.name, "sent" if sent else "fail")


class EngineRegistry:
    def __init__(self, engines: list[Engine]):
        self.engines = {engine.name: engine for engine in engines}
        if len(self.engines) != len(engines):
            raise ValueError("Duplicate engine name")

    async def run(self, name: str, request: EngineRequest) -> EngineResult:
        engine = self.engines.get(name)
        if engine is None:
            return EngineResult(name, "unavailable")
        return await engine.run(request)
