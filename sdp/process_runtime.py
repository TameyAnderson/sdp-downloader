"""Bounded subprocess lifetimes and private credential snapshots."""
import asyncio
import os
import signal
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

@asynccontextmanager
async def managed_process(args, *, work_dir, media_gate, **kwargs):
    """Own subprocess lifetime and isolate yt-dlp's writable cookie jar per call."""
    proc = None
    # Cookies and child process lifetime must end together, including cancellation.
    with tempfile.TemporaryDirectory(prefix="vbot_process_", dir=work_dir) as work:
        args = list(args)
        if "--cookies" in args:
            index = args.index("--cookies") + 1
            snapshot = Path(work) / "session.txt"
            with snapshot.open("xb") as output:
                os.chmod(snapshot, 0o600)
                output.write(Path(args[index]).read_bytes())
            args[index] = str(snapshot)
        try:
            media = Path(args[0]).stem.lower() in {"ffmpeg", "ffprobe"}
            acquired = False
            if media:
                await media_gate.acquire()
                acquired = True
            proc = await asyncio.create_subprocess_exec(
                *args, start_new_session=(os.name != "nt"), **kwargs)
            yield proc
        finally:
            try:
                if proc is not None and proc.returncode is None:
                    try:
                        if os.name != "nt":
                            os.killpg(proc.pid, signal.SIGKILL)
                        else:
                            proc.kill()
                    except ProcessLookupError:
                        pass
                    await proc.wait()
            finally:
                if acquired:
                    media_gate.release()


async def capture_process(args, timeout, *, process_factory, download_limiter):
    async def run():
        async with process_factory(args, stdout=asyncio.subprocess.PIPE,
                                   stderr=asyncio.subprocess.DEVNULL) as proc:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
            if proc.returncode:
                raise RuntimeError("Media metadata process failed")
            return out, err
    if Path(args[0]).stem.lower() == "yt-dlp":
        async with download_limiter:
            return await run()
    return await run()
