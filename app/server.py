"""Golem - turn a picture into a 3D model you can animate.

A small local web app over ComfyUI's image->3D pipeline.
Zero runtime dependencies: Python standard library + static HTML/CSS/JS.

Run:  python -m app.server
"""
from __future__ import annotations

import base64
import json
import mimetypes
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .comfy_client import ComfyClient, ComfyError
from .glbinfo import glb_stats
from .packaging import make_unrigged_zip
from .workflows import (build_mesh_workflow, build_rigged_workflow,
                        build_textured_workflow, build_textured_rigged_workflow,
                        expected_outputs)

# ---------------------------------------------------------------- settings
ROOT = Path(__file__).resolve().parents[1]
STATIC = Path(__file__).resolve().parent / "static"
DATA = ROOT / "data"
DATA.mkdir(exist_ok=True)

APP_HOST = os.environ.get("GOLEM_HOST", "127.0.0.1")
APP_PORT = int(os.environ.get("GOLEM_PORT", "7861"))
COMFY_URL = os.environ.get("GOLEM_COMFY_URL", "http://127.0.0.1:8188")
COMFY_PORT = COMFY_URL.rsplit(":", 1)[-1]

# Idle shutdown: if no browser tab has checked in for this long, Golem exits
# (and stops the ComfyUI it started). 0 disables it.
IDLE_TIMEOUT = float(os.environ.get("GOLEM_IDLE_TIMEOUT", "180"))


def _find_comfy() -> Path:
    """Use an existing ComfyUI if there is one, otherwise our own copy."""
    env = os.environ.get("GOLEM_COMFY_PATH")
    candidates = [Path(env)] if env else []
    saved = ROOT / "comfy-path.txt"           # written by setup
    if saved.is_file():
        try:
            line = saved.read_text(encoding="utf-8").strip()
            if line:
                candidates.append(Path(line))
        except OSError:
            pass
    candidates += [
        ROOT / "vendor" / "ComfyUI",          # installed by setup
        Path(r"C:\AI\ComfyUI"),
        Path.home() / "ComfyUI",
    ]
    for c in candidates:
        try:
            if (c / "main.py").is_file():
                return c.resolve()
        except OSError:
            continue
    return (ROOT / "vendor" / "ComfyUI").resolve()


COMFY_PATH = _find_comfy()

comfy = ComfyClient(COMFY_URL)
JOBS: dict[str, dict] = {}
_JOBS_LOCK = threading.Lock()

# Last time a browser tab said "I'm still here" (see /api/ping).
LAST_SEEN = time.time()
BUSY = False            # never idle-quit in the middle of a generation
_CLOSED = False         # set when the page sends its unload beacon


def _touch(closed: bool = False) -> None:
    global LAST_SEEN, _CLOSED
    _CLOSED = closed
    LAST_SEEN = time.time()

# Only ever one ComfyUI child, and only one caller may start it at a time.
_COMFY_LOCK = threading.Lock()
_COMFY_PROC: subprocess.Popen | None = None
COMFY_PID_FILE = DATA / "comfy.pid"


def _port_busy(host: str, port: int) -> bool:
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.6)
        return s.connect_ex((host, int(port))) == 0


# ---------------------------------------------------------------- comfy autostart
def ensure_comfy(max_wait: float = 180.0) -> bool:
    """Start ComfyUI if it isn't running. Never starts a second copy."""
    global _COMFY_PROC
    if comfy.is_up():
        return True
    with _COMFY_LOCK:
        # re-check inside the lock: another request may have started it
        if comfy.is_up():
            return True
        if _COMFY_PROC is not None and _COMFY_PROC.poll() is None:
            # our child is already booting - just wait for it
            pass
        elif _port_busy("127.0.0.1", COMFY_PORT):
            # something else holds the port; don't pile another process on top
            return False
        else:
            py = COMFY_PATH / "venv" / "Scripts" / "python.exe"
            if not py.exists() or not (COMFY_PATH / "main.py").exists():
                return False
            log = open(DATA / "comfy.log", "ab")
            try:
                _COMFY_PROC = subprocess.Popen(
                    [str(py), "main.py", "--listen", "127.0.0.1", "--port", str(COMFY_PORT)],
                    cwd=str(COMFY_PATH), stdout=log, stderr=log,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                COMFY_PID_FILE.write_text(str(_COMFY_PROC.pid))
            except OSError:
                return False
        deadline = time.time() + max_wait
        while time.time() < deadline:
            if comfy.is_up():
                return True
            if _COMFY_PROC is not None and _COMFY_PROC.poll() is not None:
                return False        # it died while starting
            time.sleep(2)
    return False


def stop_comfy() -> None:
    """Shut down the ComfyUI we started (frees several GB of RAM/VRAM)."""
    global _COMFY_PROC
    if _COMFY_PROC is not None and _COMFY_PROC.poll() is None:
        try:
            _COMFY_PROC.terminate()
            _COMFY_PROC.wait(timeout=15)
        except Exception:
            try:
                _COMFY_PROC.kill()
            except Exception:
                pass
    _COMFY_PROC = None
    try:
        COMFY_PID_FILE.unlink()
    except OSError:
        pass


# ---------------------------------------------------------------- job helpers
def _output_dir() -> Path:
    return COMFY_PATH / "output"


def _find_one(glob_pat: str | None) -> Path | None:
    if not glob_pat:
        return None
    matches = sorted(_output_dir().glob(glob_pat))
    return matches[-1] if matches else None


def _job_public(job: dict) -> dict:
    out = {k: job[k] for k in ("id", "mode", "status", "detail", "error") if k in job}
    out["elapsed"] = round(time.time() - job["created"], 1) if job.get("status") in ("queued", "running") \
        else job.get("duration")
    if job.get("status") == "done":
        out["preview_url"] = f"/api/model/{job['id']}" if job.get("preview_file") else None
        out["downloads"] = [
            {"label": d["label"], "url": f"/api/download/{job['id']}/{i}"}
            for i, d in enumerate(job.get("downloads", []))
        ]
        out["stats"] = job.get("stats")
    return out


def _resolve_outputs(job: dict) -> None:
    """After success, locate files on disk and record preview + downloads."""
    spec = expected_outputs(job["mode"], job["id"])
    downloads = []
    preview_file = None
    if job["mode"] in ("rigged", "rigged_textured"):
        glb = _output_dir() / spec["preview"]
        if glb.exists():
            preview_file = glb
        for d in spec["downloads"]:
            f = _output_dir() / d["name"]
            if f.exists():
                downloads.append({"label": d["label"], "path": str(f), "name": f.name})
    else:
        glb = _find_one(spec["preview_glob"])
        if glb:
            # strip any reconstructed floor/shadow slab before showing/serving it
            try:
                from .cleanup import clean_glb_file
                clean_glb_file(glb)
            except Exception:
                pass
            preview_file = glb
            label = spec["downloads"][0]["label"] if spec.get("downloads") else "Mesh GLB"
            downloads.append({"label": label, "path": str(glb), "name": glb.name})
    # An unrigged, textured mesh that online auto-riggers can bone up themselves.
    # Both textured modes leave one at output/3D/<job>_*.glb.
    if job["mode"] in ("textured", "rigged_textured"):
        rig_free = _find_one(f"3D/{job['id']}_*.glb")
        if rig_free:
            downloads.append({
                "label": "Unrigged mesh (ZIP)",
                "kind": "unrigged_zip",
                "src": str(rig_free),
                "path": str(_output_dir() / f"{job['id']}_unrigged.zip"),
                "name": f"{job['id']}_unrigged.zip",
            })

    job["preview_file"] = str(preview_file) if preview_file else None
    job["downloads"] = downloads
    # light stats for the UI: size, triangle count, texture resolution
    if preview_file:
        stats = glb_stats(preview_file)
        try:
            stats["size_mb"] = round(preview_file.stat().st_size / 1e6, 2)
        except OSError:
            pass
        job["stats"] = stats


def _poll_job(job: dict) -> None:
    """Advance a job's status by querying ComfyUI."""
    if job["status"] in ("done", "error"):
        return
    pid = job.get("prompt_id")
    if not pid:
        return
    try:
        hist = comfy.history(pid)
    except ComfyError:
        return
    entry = hist.get(pid)
    if not entry:
        # not in history yet -> queued or running
        q = comfy.queue() or {}
        running = any((item[1] == pid) for item in q.get("queue_running", []) if len(item) > 1)
        job["status"] = "running" if running else "queued"
        return
    status = entry.get("status", {})
    sstr = status.get("status_str")
    if sstr == "success" or status.get("completed"):
        job["status"] = "done"
        job["duration"] = round(time.time() - job["created"], 1)
        _resolve_outputs(job)
    elif sstr == "error":
        job["status"] = "error"
        job["duration"] = round(time.time() - job["created"], 1)
        job["error"] = _extract_error(status)
    else:
        job["status"] = "running"


def _extract_error(status: dict) -> str:
    for name, payload in status.get("messages", []):
        if name == "execution_error":
            node = payload.get("node_type", "?")
            msg = (payload.get("exception_message") or "").strip()
            return f"{node}: {msg}" if msg else f"failed in {node}"
    return "generation failed"


# ---------------------------------------------------------------- request handler
class Handler(BaseHTTPRequestHandler):
    server_version = "Golem"

    def log_message(self, *a):  # quiet
        pass

    def handle_one_request(self):
        """Swallow client-side disconnects (tab closed / refreshed mid-poll)."""
        try:
            super().handle_one_request()
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            self.close_connection = True

    # -- helpers
    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None):
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            # browser went away before we finished writing - nothing to do
            self.close_connection = True

    def _json(self, code: int, obj: dict):
        self._send(code, json.dumps(obj).encode("utf-8"), "application/json")

    def _read_body(self) -> bytes:
        length = int(self.headers.get("Content-Length", "0") or "0")
        return self.rfile.read(length) if length else b""

    # -- routing
    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/" or path == "/index.html":
            return self._serve_static("index.html")
        if path == "/api/status":
            return self._api_status()
        if path == "/api/ping":
            _touch()
            return self._json(200, {"ok": True})
        m = re.match(r"^/api/jobs/([\w\-]+)$", path)
        if m:
            return self._api_job(m.group(1))
        m = re.match(r"^/api/model/([\w\-]+)$", path)
        if m:
            return self._api_model(m.group(1))
        m = re.match(r"^/api/download/([\w\-]+)/(\d+)$", path)
        if m:
            return self._api_download(m.group(1), int(m.group(2)))
        if path.startswith("/static/"):
            return self._serve_static(path[len("/static/"):])
        if path == "/favicon.svg":
            return self._serve_static("favicon.svg")
        self._json(404, {"error": "not found"})

    def do_HEAD(self):
        self.do_GET()

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        if path == "/api/generate":
            return self._api_generate()
        if path == "/api/comfy-start":
            ok = ensure_comfy()
            return self._json(200 if ok else 503, {"comfy_up": ok})
        if path == "/api/closing":
            # sendBeacon on tab close: start the idle countdown immediately
            global LAST_SEEN
            LAST_SEEN = time.time() - max(IDLE_TIMEOUT - 10, 0)
            return self._json(200, {"ok": True})
        self._json(404, {"error": "not found"})

    # -- static
    def _serve_static(self, rel: str):
        rel = rel.lstrip("/")
        target = (STATIC / rel).resolve()
        if not str(target).startswith(str(STATIC.resolve())) or not target.is_file():
            return self._json(404, {"error": "not found"})
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if target.suffix == ".js":
            ctype = "application/javascript"
        self._send(200, target.read_bytes(), ctype)

    # -- api
    def _api_status(self):
        up = comfy.is_up()
        gpu = None
        if up:
            stats = comfy.system_stats() or {}
            devs = stats.get("devices") or []
            if devs:
                gpu = devs[0].get("name")
        model_ok = (COMFY_PATH / "models" / "diffusion_models" /
                    "hunyuan3d-dit-v2-0-fp16.safetensors").exists()
        self._json(200, {"comfy_up": up, "gpu": gpu, "shape_model": model_ok,
                         "comfy_path": str(COMFY_PATH)})

    def _api_generate(self):
        try:
            payload = json.loads(self._read_body() or b"{}")
        except json.JSONDecodeError:
            return self._json(400, {"error": "bad json"})
        data_url = payload.get("image_data") or ""
        mode = payload.get("mode", "mesh")
        detail = payload.get("detail", "standard")
        poly = payload.get("poly", "game")
        texture = str(payload.get("texture", "1024"))
        no_fingers = bool(payload.get("no_fingers", False))
        seed = int(payload.get("seed", 42))
        if mode not in ("mesh", "textured", "rigged", "rigged_textured"):
            return self._json(400, {"error": "unknown mode"})
        m = re.match(r"^data:(image/\w+);base64,(.+)$", data_url, re.DOTALL)
        if not m:
            return self._json(400, {"error": "image required (data URL)"})
        try:
            img_bytes = base64.b64decode(m.group(2))
        except Exception:
            return self._json(400, {"error": "bad image data"})

        if not comfy.is_up():
            if not ensure_comfy():
                return self._json(503, {"error": "ComfyUI is not running and could not be started"})

        job_id = "golem" + uuid.uuid4().hex[:10]
        ext = "png" if "png" in m.group(1) else "jpg"
        up_name = f"{job_id}.{ext}"
        try:
            comfy.upload_image(img_bytes, up_name)
        except ComfyError as exc:
            return self._json(502, {"error": f"upload failed: {exc}"})

        if mode == "rigged_textured":
            wf = build_textured_rigged_workflow(up_name, job_id, seed=seed, detail=detail,
                                                poly=poly, texture=texture,
                                                no_fingers=no_fingers)
        elif mode == "rigged":
            wf = build_rigged_workflow(up_name, job_id, seed=seed, detail=detail,
                                       no_fingers=no_fingers, poly=poly)
        elif mode == "textured":
            wf = build_textured_workflow(up_name, job_id, seed=seed, detail=detail,
                                         poly=poly, texture=texture)
        else:
            wf = build_mesh_workflow(up_name, job_id, seed=seed, detail=detail, poly=poly)

        try:
            res = comfy.queue_prompt(wf)
        except ComfyError as exc:
            return self._json(502, {"error": f"queue failed: {exc}"})
        prompt_id = res.get("prompt_id")
        if not prompt_id:
            return self._json(502, {"error": "ComfyUI did not return a prompt id"})

        job = {"id": job_id, "prompt_id": prompt_id, "mode": mode, "detail": detail,
               "created": time.time(), "status": "queued", "error": None}
        with _JOBS_LOCK:
            JOBS[job_id] = job
        self._json(200, {"job_id": job_id})

    def _api_job(self, job_id: str):
        global BUSY
        job = JOBS.get(job_id)
        if not job:
            return self._json(404, {"error": "unknown job"})
        _touch()
        with _JOBS_LOCK:
            _poll_job(job)
        # a generation is in flight -> never idle-quit underneath it
        BUSY = any(j.get("status") in ("queued", "running") for j in JOBS.values())
        self._json(200, _job_public(job))

    def _api_model(self, job_id: str):
        job = JOBS.get(job_id)
        if not job or not job.get("preview_file"):
            return self._json(404, {"error": "no preview"})
        p = Path(job["preview_file"])
        if not p.is_file():
            return self._json(404, {"error": "file missing"})
        self._send(200, p.read_bytes(), "model/gltf-binary")

    def _api_download(self, job_id: str, idx: int):
        job = JOBS.get(job_id)
        if not job:
            return self._json(404, {"error": "unknown job"})
        downloads = job.get("downloads", [])
        if idx < 0 or idx >= len(downloads):
            return self._json(404, {"error": "no such file"})
        entry = downloads[idx]
        p = Path(entry["path"])
        # the unrigged zip is built on first request (a few seconds)
        if entry.get("kind") == "unrigged_zip" and not p.is_file():
            ok, detail = make_unrigged_zip(entry["src"], p, name=job["id"])
            if not ok:
                return self._json(500, {"error": f"could not build zip: {detail}"})
        if not p.is_file():
            return self._json(404, {"error": "file missing"})
        ctype = "application/octet-stream"
        self._send(200, p.read_bytes(), ctype,
                   {"Content-Disposition": f'attachment; filename="{downloads[idx]["name"]}"'})


def _idle_watchdog(httpd) -> None:
    """Shut down once every browser tab has gone away.

    The page pings while it is open and sends a final 'closing' beacon on
    unload, so Golem (and ComfyUI, several GB of RAM/VRAM) does not sit
    running after you close the tab.
    """
    if IDLE_TIMEOUT <= 0:
        return
    while True:
        time.sleep(5)
        if BUSY:
            continue
        if time.time() - LAST_SEEN > IDLE_TIMEOUT:
            print(f"\nNo browser for {int(IDLE_TIMEOUT)}s - shutting down.")
            threading.Thread(target=httpd.shutdown, daemon=True).start()
            return


class SingleInstanceServer(ThreadingHTTPServer):
    # On Windows SO_REUSEADDR lets a SECOND process bind a port that is already
    # in use, which silently stacks duplicate servers (and duplicate ComfyUIs).
    # Refusing to reuse the address makes a second launch fail loudly instead.
    allow_reuse_address = False
    daemon_threads = True


def main():
    keep_comfy = "--keep-comfy" in sys.argv

    # Make sure ComfyUI goes away on Ctrl+C, window close or SIGTERM, so we
    # never leave multi-GB processes behind.
    if not keep_comfy:
        import atexit, signal
        atexit.register(stop_comfy)
        for sig in ("SIGINT", "SIGTERM", "SIGBREAK"):
            s = getattr(signal, sig, None)
            if s is not None:
                try:
                    signal.signal(s, lambda *_: sys.exit(0))
                except (ValueError, OSError):
                    pass

    # ---- single instance guard: never run two Forge3D servers ----
    if _port_busy(APP_HOST, APP_PORT):
        print(f"Golem is already running at http://{APP_HOST}:{APP_PORT}")
        print("Use that window/tab, or run 'Stop Golem.cmd' first.")
        if "--open" in sys.argv:
            import webbrowser
            webbrowser.open(f"http://{APP_HOST}:{APP_PORT}")
        return
    try:
        httpd = SingleInstanceServer((APP_HOST, APP_PORT), Handler)
    except OSError:
        print(f"Port {APP_PORT} is already in use - Golem is probably running.")
        return

    print(f"Golem   ->  http://{APP_HOST}:{APP_PORT}")
    print(f"ComfyUI   :  {COMFY_URL}   (path: {COMFY_PATH})")
    if comfy.is_up():
        print("ComfyUI is already running - reusing it (no second copy started).")
    else:
        print("ComfyUI is not running; it starts automatically on your first generation.")
    print("Press Ctrl+C to stop."
          + ("" if keep_comfy else "  ComfyUI stops with it, freeing RAM and VRAM."))

    if IDLE_TIMEOUT > 0:
        print(f"Closing the browser tab stops Golem automatically "
              f"(after {int(IDLE_TIMEOUT)}s).")
        threading.Thread(target=_idle_watchdog, args=(httpd,), daemon=True).start()

    if "--open" in sys.argv:
        import webbrowser
        threading.Timer(1.0, lambda: webbrowser.open(f"http://{APP_HOST}:{APP_PORT}")).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        try:
            httpd.server_close()
        except Exception:
            pass
        if not keep_comfy and _COMFY_PROC is not None:
            print("\nStopping the 3D engine ...")
            stop_comfy()
        print("Golem stopped.")


if __name__ == "__main__":
    main()

