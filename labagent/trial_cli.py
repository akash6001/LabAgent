"""Send one local dry-trial command to the running LabAgent console."""

import argparse
import asyncio
import json
import os
from contextlib import asynccontextmanager, suppress
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent / ".labagent"
_COMMANDS = ("watch", "pause", "status", "check", "pick", "stop")
_LINES = {(verb + "\n").encode(): verb for verb in _COMMANDS}
_UNIX = os.name == "posix" and hasattr(asyncio, "start_unix_server")


async def _watch_pick(reader, owner):
    # One command per connection. EOF, a broken stream or additional input
    # withdraws the waiting operator's request.
    with suppress(OSError):
        await reader.read(1)
    if not owner.cancelling():
        owner.cancel()


async def _handle(reader, writer, supervisor):
    watcher = None
    try:
        try:
            async with asyncio.timeout(5):
                verb = _LINES.get(await reader.readline())
            if verb is None:
                result = {"error": "Unknown dry-trial command."}
            else:
                if verb == "pick":
                    if reader.at_eof() or writer.is_closing():
                        return
                    watcher = asyncio.create_task(_watch_pick(reader, asyncio.current_task()))
                result = await supervisor.command(verb)
            reply = json.dumps(result, allow_nan=False).encode()
        except Exception:  # noqa: BLE001 - keep unexpected supervisor details off the socket
            reply = b'{"error":"Trial command failed. Check the arm and console."}'
        writer.write(reply + b"\n")
        await writer.drain()
    except OSError:
        pass
    finally:
        writer.close()
        if watcher:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)
        with suppress(OSError):
            await writer.wait_closed()


@asynccontextmanager
async def serve(root: Path, supervisor):
    """Run a private Unix socket for the lifespan of the local console."""
    if not _UNIX:
        yield
        return
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = root / "trial.sock"
    handlers = set()
    closing = False

    def accept(reader, writer):
        if closing:
            writer.close()
            return
        task = asyncio.create_task(_handle(reader, writer, supervisor))
        handlers.add(task)
        task.add_done_callback(handlers.discard)

    server = await asyncio.start_unix_server(
        accept, path=path, limit=32, start_serving=False, cleanup_socket=True
    )
    try:
        path.chmod(0o600)
        await server.start_serving()
        yield
    finally:
        closing = True
        server.close()
        server.close_clients()
        for task in handlers:
            if not task.cancelling():
                task.cancel()
        await asyncio.gather(*handlers, return_exceptions=True)
        await server.wait_closed()


async def _request(root, verb):
    if not _UNIX:
        return {"error": "Run this command in WSL or another Unix environment."}
    try:
        reader, writer = await asyncio.open_unix_connection(root / "trial.sock")
        try:
            writer.write((verb + "\n").encode())
            await writer.drain()
            result = json.loads(await reader.readline())
            if isinstance(result, dict):
                return result
        finally:
            writer.close()
            with suppress(OSError):
                await writer.wait_closed()
    except OSError, ValueError:
        pass
    return {"error": "No trial reply. Check the arm and the local LabAgent console."}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("verb", choices=_COMMANDS)
    verb = parser.parse_args(argv).verb
    try:
        result = asyncio.run(_request(_ROOT, verb))
    except KeyboardInterrupt:
        result = {"error": "Interrupted. Check the physical arm and console."}
    print(json.dumps(result, allow_nan=False))
    return int("error" in result)


if __name__ == "__main__":
    raise SystemExit(main())
