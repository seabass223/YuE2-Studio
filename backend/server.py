"""YuE2 Studio backend: REST + WebSocket API, the MCP endpoint and the built SPA on one port.

The page keeps a WebSocket open. The process exits IDLE_GRACE seconds after the last page
disconnected and the queue ran out, so reopening the studio soon after closing it is instant and
queued songs finish with the window closed. If no page ever connects, it exits after STARTUP_GRACE.
MCP clients (/mcp) keep it alive too: for MCP_GRACE seconds after their last request, and for as
long as a song they started is queued or generating.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import uvicorn
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask

import library
import mcp_server
import transcribe
from engine import ROOT, Engine, ensure_mp3

HOST, PORT = "127.0.0.1", int(os.environ.get("YUE2_PORT", "7862"))
IDLE_GRACE = int(os.environ.get("YUE2_IDLE_SECONDS", "600"))
STARTUP_GRACE = 180
MCP_GRACE = 300
DIST = ROOT / "frontend" / "dist"
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
NO_CACHE = {"Cache-Control": "no-cache"}  # revalidate: a draft's full-quality render replaces files

engine = Engine()
mcp, mcp_jobs = mcp_server.build(engine, base_url=f"http://{HOST}:{PORT}")
mcp_http = mcp.streamable_http_app()  # Host/Origin checks default to loopback only


@contextlib.asynccontextmanager
async def lifespan(_app):
    async with mcp.session_manager.run():  # a mounted sub-app's own lifespan never runs
        yield


app = FastAPI(title="YuE2 Studio", lifespan=lifespan)
server: uvicorn.Server | None = None


class Presence:
    def __init__(self):
        self.clients = 0
        self.last_seen = time.time()
        self.ever_connected = False
        self.mcp_seen = 0.0

    def watch(self):
        while True:
            time.sleep(2)
            if self.clients or engine.active() or mcp_jobs.active() or time.time() - self.mcp_seen < MCP_GRACE:
                continue
            with engine.lock:
                last_job = max((job.finished_at or 0 for job in engine.finished), default=0)
            idle = time.time() - max(self.last_seen, last_job)
            if idle > (IDLE_GRACE if self.ever_connected else STARTUP_GRACE):
                print(f"No open pages for {idle:.0f}s; shutting down", flush=True)
                engine.cancel()
                if server is not None:
                    server.should_exit = True
                time.sleep(10)
                os._exit(0)  # generation thread may be mid-kernel; don't wait on it


presence = Presence()


def _loopback(origin: str | None) -> bool:
    return not origin or urlsplit(origin).hostname in LOOPBACK


class Guard:
    """Stamps MCP requests for Presence, and refuses state-changing /api requests from other sites'
    pages: any page on the web can POST to 127.0.0.1. The studio and its dev server are loopback
    pages and pass. Plain ASGI, so it never buffers the SSE responses."""

    def __init__(self, inner):
        self.inner = inner

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            if scope["path"] == "/mcp":
                presence.mcp_seen = time.time()
            elif scope["path"].startswith("/api/") and scope["method"] not in ("GET", "HEAD", "OPTIONS"):
                origin = dict(scope["headers"]).get(b"origin")
                if not _loopback(origin.decode("latin-1") if origin else None):
                    await JSONResponse({"detail": "Cross-site request refused"}, status_code=403)(scope, receive, send)
                    return
        await self.inner(scope, receive, send)


app.add_middleware(Guard)
app.router.routes.extend(mcp_http.routes)  # POST/GET/DELETE /mcp; must precede the SPA catch-all


def call(fn, *args, **kwargs):
    """Runs a library or queue operation, turning its errors into HTTP answers."""
    try:
        return fn(*args, **kwargs)
    except FileNotFoundError:
        raise HTTPException(404, "Song not found")
    except ValueError as exc:  # bad input, including library.LibraryError
        raise HTTPException(400, str(exc))
    except (RuntimeError, OSError) as exc:  # busy, or a file in use
        raise HTTPException(409, str(exc))


async def body(request: Request) -> dict:
    try:
        data = await request.json()
    except ValueError:  # no body
        return {}
    if not isinstance(data, dict):
        raise HTTPException(400, "Expected a JSON object")
    return data


def track_filename(track_id: str, suffix: str) -> str:
    try:
        name = engine.library.item(track_id)["name"]
    except FileNotFoundError:
        name = track_id
    return library.safe_filename(name, track_id) + suffix


@app.get("/api/health")
def health():
    return {"ok": True, "app": "yue2-studio"}


@app.get("/api/status")
def status():
    return engine.snapshot()


# Queue ------------------------------------------------------------------------------------------

@app.post("/api/generate")
async def generate(request: Request):
    """Queues the song (`takes` of them, 1-8) and returns the jobs."""
    raw = await body(request)
    takes, folder = raw.pop("takes", 1), raw.pop("folder", "")
    jobs = call(engine.enqueue, raw, takes=takes, folder=folder)
    return {"jobs": [job.view(engine.estimator) for job in jobs]}


@app.post("/api/cancel")
async def cancel(request: Request):
    """Stops the running job, or the job with this {"id"}: running, or waiting in the queue."""
    return {"ok": engine.cancel((await body(request)).get("id"))}


@app.post("/api/queue/clear")
def clear_queue():
    return {"cleared": engine.clear_queue()}


@app.post("/api/transcribe")
async def transcribe_audio(request: Request, name: str = "audio"):
    """Import from audio. The request body is the audio file itself; returns the transcription job,
    whose result (on the WebSocket) holds the melody score."""
    reason = transcribe.unavailable_reason()
    if reason:
        raise HTTPException(503, reason)
    name = Path(name).name[:120] or "audio"
    directory, path = transcribe.new_import(name)
    try:
        size = 0
        with path.open("wb") as out:
            async for chunk in request.stream():
                size += len(chunk)
                if size > transcribe.MAX_UPLOAD:
                    raise HTTPException(413, f"{name} is over {transcribe.MAX_UPLOAD >> 20} MB")
                out.write(chunk)
        if not size:
            raise HTTPException(400, f"{name} is empty")
        return call(engine.start_transcription, path, name).view(engine.estimator)
    except BaseException:
        shutil.rmtree(directory, ignore_errors=True)
        raise


# Library ----------------------------------------------------------------------------------------

@app.get("/api/library")
def library_snapshot():
    """Every song (newest first) and every folder."""
    return engine.library.snapshot()


@app.get("/api/tracks")
def tracks():
    return engine.tracks()


@app.patch("/api/tracks/{track_id}")
async def update_track(track_id: str, request: Request):
    """Sets any of name, folder, starred and tags."""
    return call(engine.library.update, [track_id], await body(request))[0]


@app.post("/api/tracks/update")
async def update_tracks(request: Request):
    """{"ids": [...], "patch": {...}}: the same change for several songs (move, star, tags)."""
    data = await body(request)
    return {"tracks": call(engine.library.update, list(data.get("ids") or []), data.get("patch") or {})}


@app.delete("/api/tracks/{track_id}")
def delete_track(track_id: str):
    """Sends the song to the Recycle Bin."""
    return {"deleted": call(engine.delete, [track_id])}


@app.post("/api/tracks/delete")
async def delete_tracks(request: Request):
    return {"deleted": call(engine.delete, list((await body(request)).get("ids") or []))}


@app.post("/api/tracks/{track_id}/take")
def another_take(track_id: str):
    """Queues a song with this one's settings and a new seed."""
    return call(engine.another_take, track_id).view(engine.estimator)


@app.post("/api/tracks/{track_id}/finalize")
def finalize(track_id: str):
    """Queues a draft's full-quality render."""
    return call(engine.finalize, track_id).view(engine.estimator)


def explorer(arguments: str):
    subprocess.Popen(f"explorer.exe {arguments}")


@app.post("/api/tracks/{track_id}/reveal")
def reveal(track_id: str):
    """Opens the song's folder in Explorer with its audio file selected."""
    audio = call(engine.track_dir, track_id) / "audio.flac"
    explorer(f'/select,"{audio}"')
    return {"ok": True}


@app.post("/api/library/open")
def open_library(path: str = ""):
    """Opens the library (or one of its folders) in Explorer."""
    explorer(f'"{call(engine.library.folder_dir, path).resolve()}"')
    return {"ok": True}


@app.post("/api/library/folders")
async def create_folder(request: Request):
    return {"path": call(engine.library.create_folder, (await body(request)).get("path"))}


@app.patch("/api/library/folders")
async def rename_folder(request: Request):
    data = await body(request)
    return {"path": call(engine.library.rename_folder, data.get("path"), data.get("new_path"))}


@app.delete("/api/library/folders")
def delete_folder(path: str, songs: str = "keep"):
    """songs=keep moves the folder's songs up to its parent; songs=recycle sends them to the Recycle Bin."""
    if songs not in ("keep", "recycle"):
        raise HTTPException(400, "songs must be keep or recycle")
    return call(engine.library.delete_folder, path, songs)


# Files ------------------------------------------------------------------------------------------

def _track_file(track_id, name):
    try:
        path = engine.track_dir(track_id) / name
    except FileNotFoundError:
        raise HTTPException(404, "Track not found")
    if not path.is_file():
        raise HTTPException(404, "File not found")
    return path


@app.get("/api/tracks/{track_id}/audio.flac")
def track_audio(track_id: str, download: bool = False):
    path = _track_file(track_id, "audio.flac")
    return FileResponse(path, media_type="audio/flac", headers=NO_CACHE,
                        filename=track_filename(track_id, ".flac") if download else None)


@app.get("/api/tracks/{track_id}/audio.mp3")
def track_mp3(track_id: str):
    """320 kbps MP3, encoded from the FLAC on first request and cached next to it."""
    mp3 = ensure_mp3(_track_file(track_id, "audio.flac").parent)
    return FileResponse(mp3, media_type="audio/mpeg", headers=NO_CACHE, filename=track_filename(track_id, ".mp3"))


@app.get("/api/tracks/{track_id}/score.abc")
def track_score(track_id: str):
    return FileResponse(_track_file(track_id, "score.abc"), media_type="text/plain; charset=utf-8",
                        headers=NO_CACHE, filename=track_filename(track_id, ".abc"))


@app.get("/api/tracks/{track_id}/waveform")
def track_waveform(track_id: str):
    """The player's waveform columns: 6 x 4096 little-endian float32 (see library.wave_columns)."""
    return FileResponse(call(engine.library.waveform, track_id), media_type="application/octet-stream",
                        headers=NO_CACHE)


@app.get("/api/tracks/{track_id}/export")
def export(track_id: str, format: str = "mp3", bits: int = 24, rate: int | None = None, bitrate: int = 320,
           normalize: str | None = None, filename: str | None = None):
    """A converted copy of the song: MP3 (128-320 kbps), FLAC (16/24-bit) or WAV (16/24-bit, 32-bit
    float), at 48 or 44.1 kHz, optionally normalized (peak:-1, lufs:-14, ...). Notes about the
    conversion come back in the X-Export-Notes header (JSON)."""
    directory = call(engine.track_dir, track_id)
    call(library.check_export, format, bits, rate, bitrate, normalize)
    handle, temp = tempfile.mkstemp(suffix="." + format, prefix="yue2-export-")
    os.close(handle)
    try:
        notes = call(library.export_audio, directory, Path(temp), fmt=format, bits=bits, rate=rate,
                     bitrate=bitrate, normalize=normalize)
    except BaseException:
        os.unlink(temp)
        raise
    name = library.safe_filename(Path(filename).stem if filename else engine.library.item(track_id)["name"], track_id)
    return FileResponse(temp, media_type=library.EXPORT_TYPES[format], filename=f"{name}.{format}",
                        headers={"X-Export-Notes": json.dumps(notes), **NO_CACHE},
                        background=BackgroundTask(os.unlink, temp))


# Live status ------------------------------------------------------------------------------------

@app.websocket("/api/ws")
async def ws(socket: WebSocket):
    if not _loopback(socket.headers.get("origin")):  # another site's page reading the studio's state
        await socket.close(code=4403)
        return
    await socket.accept()
    presence.clients += 1
    presence.ever_connected = True
    last = None
    try:
        while True:
            snapshot = json.dumps(engine.snapshot())
            if snapshot != last:
                await socket.send_text(snapshot)
                last = snapshot
            try:  # also notices a closed socket promptly
                await asyncio.wait_for(socket.receive_text(), timeout=0.5)
            except asyncio.TimeoutError:
                pass
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        presence.clients -= 1
        presence.last_seen = time.time()


if DIST.is_dir():
    app.mount("/assets", StaticFiles(directory=DIST / "assets"), name="assets")

    @app.get("/{path:path}")
    def spa(path: str):
        candidate = (DIST / path).resolve()
        if path and candidate.is_file() and candidate.is_relative_to(DIST.resolve()):
            return FileResponse(candidate)
        return FileResponse(DIST / "index.html")


def main():
    global server
    # pythonw has no console; keep logs in a file.
    if sys.stdout is None or sys.stderr is None:
        (ROOT / "logs").mkdir(exist_ok=True)
        log = open(ROOT / "logs" / "backend.log", "a", buffering=1, encoding="utf-8")
        sys.stdout = sys.stderr = log
    # Windows' proactor loop logs a ConnectionResetError traceback whenever a tab closes abruptly.
    logging.getLogger("asyncio").setLevel(logging.CRITICAL)
    engine.start()
    threading.Thread(target=presence.watch, name="presence", daemon=True).start()
    server = uvicorn.Server(uvicorn.Config(app, host=HOST, port=PORT, log_level="warning", access_log=False))
    server.run()


if __name__ == "__main__":
    main()
