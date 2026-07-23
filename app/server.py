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
import shutil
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
QUEUE_JOB_TIMEOUT = float(os.environ.get("GOLEM_QUEUE_JOB_TIMEOUT", "7200"))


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

# Persistent unattended queue. Source images are copied into queue/inputs and
# finished assets into collections/<collection>/<asset>/, so closing the
# browser never loses a batch.
QUEUE_ROOT = DATA / "queue"
QUEUE_INPUTS = QUEUE_ROOT / "inputs"
QUEUE_FILE = QUEUE_ROOT / "state.json"
INBOX = DATA / "inbox"
COLLECTIONS = DATA / "collections"
for _folder in (QUEUE_ROOT, QUEUE_INPUTS, INBOX, COLLECTIONS):
    _folder.mkdir(parents=True, exist_ok=True)

_QUEUE_LOCK = threading.RLock()
_QUEUE_WAKE = threading.Event()
_QUEUE_THREAD: threading.Thread | None = None


def _default_queue() -> dict:
    return {
        "running": False,
        "collection": "Fruit Collection",
        "created": time.time(),
        "finished": None,
        "items": [],
    }


def _load_queue() -> dict:
    if not QUEUE_FILE.is_file():
        return _default_queue()
    try:
        state = json.loads(QUEUE_FILE.read_text(encoding="utf-8"))
        if not isinstance(state, dict) or not isinstance(state.get("items"), list):
            raise ValueError("invalid queue state")
    except (OSError, ValueError, json.JSONDecodeError):
        return _default_queue()
    # A process may have been closed during generation. Safely resume that item.
    for item in state["items"]:
        if item.get("status") in ("uploading", "queued", "running", "saving"):
            item["status"] = "pending"
            item["error"] = "Golem restarted; job returned to the queue"
            item.pop("job_id", None)
    state.setdefault("running", False)
    state.setdefault("collection", "Fruit Collection")
    state.setdefault("finished", None)
    return state


QUEUE = _load_queue()


def _save_queue_locked() -> None:
    """Atomically persist QUEUE. Caller must hold _QUEUE_LOCK."""
    tmp = QUEUE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(QUEUE, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, QUEUE_FILE)


def _safe_name(value: str, fallback: str = "asset") -> str:
    value = re.sub(r"[^\w\- ]+", "", str(value), flags=re.UNICODE).strip()
    value = re.sub(r"[\s_]+", "-", value).strip("-").lower()
    return value[:80] or fallback


def _queue_counts_locked() -> dict:
    counts = {key: 0 for key in ("pending", "uploading", "queued", "running",
                                 "saving", "done", "failed")}
    for item in QUEUE["items"]:
        status = item.get("status", "pending")
        counts[status] = counts.get(status, 0) + 1
    counts["total"] = len(QUEUE["items"])
    return counts


def _queue_public() -> dict:
    with _QUEUE_LOCK:
        items = []
        for source in QUEUE["items"]:
            item = {
                key: source[key]
                for key in ("id", "name", "description", "status", "error", "attempts",
                            "max_retries", "mode", "detail", "poly", "texture", "seed",
                            "created", "duration", "output_dir", "stats")
                if key in source
            }
            item["source_url"] = f"/api/queue/source/{source['id']}"
            if source.get("status") == "done":
                item["preview_url"] = (
                    f"/api/queue/model/{source['id']}" if source.get("preview_file") else None
                )
                item["downloads"] = [
                    {
                        "label": entry["label"],
                        "url": f"/api/queue/download/{source['id']}/{index}",
                    }
                    for index, entry in enumerate(source.get("downloads", []))
                ]
            items.append(item)
        return {
            "running": bool(QUEUE.get("running")),
            "collection": QUEUE.get("collection", "Fruit Collection"),
            "output_root": str(COLLECTIONS.resolve()),
            "inbox": str(INBOX.resolve()),
            "counts": _queue_counts_locked(),
            "items": items,
        }


def _queue_item(item_id: str) -> dict | None:
    with _QUEUE_LOCK:
        return next((item for item in QUEUE["items"] if item.get("id") == item_id), None)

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


def _decode_image_data(data_url: str) -> tuple[bytes, str]:
    match = re.match(r"^data:(image/[\w.+-]+);base64,(.+)$", data_url or "", re.DOTALL)
    if not match:
        raise ValueError("image required (data URL)")
    try:
        return base64.b64decode(match.group(2), validate=True), match.group(1).lower()
    except Exception as exc:
        raise ValueError("bad image data") from exc


def _image_extension(mime: str) -> str:
    return {
        "image/png": "png",
        "image/jpeg": "jpg",
        "image/jpg": "jpg",
        "image/webp": "webp",
    }.get(mime.lower(), "png")


def _build_workflow(up_name: str, job_id: str, options: dict) -> dict:
    mode = options["mode"]
    common = {
        "seed": options["seed"],
        "detail": options["detail"],
        "poly": options["poly"],
    }
    if mode == "rigged_textured":
        return build_textured_rigged_workflow(
            up_name, job_id, texture=options["texture"],
            no_fingers=options["no_fingers"], **common,
        )
    if mode == "rigged":
        return build_rigged_workflow(
            up_name, job_id, no_fingers=options["no_fingers"], **common,
        )
    if mode == "textured":
        return build_textured_workflow(
            up_name, job_id, texture=options["texture"], **common,
        )
    return build_mesh_workflow(up_name, job_id, **common)


def _generation_options(payload: dict) -> dict:
    mode = str(payload.get("mode", "textured"))
    if mode not in ("mesh", "textured", "rigged", "rigged_textured"):
        raise ValueError("unknown mode")
    detail = str(payload.get("detail", "standard"))
    poly = str(payload.get("poly", "game"))
    texture = str(payload.get("texture", "1024"))
    if detail not in ("fast", "standard", "high"):
        raise ValueError("unknown detail preset")
    if poly not in ("lowpoly", "game", "detailed", "max"):
        raise ValueError("unknown poly preset")
    if texture not in ("512", "1024", "2048"):
        raise ValueError("unknown texture preset")
    try:
        seed = max(0, int(payload.get("seed", 42)))
        max_retries = min(5, max(0, int(payload.get("max_retries", 1))))
    except (TypeError, ValueError) as exc:
        raise ValueError("seed and retries must be numbers") from exc
    return {
        "mode": mode,
        "detail": detail,
        "poly": poly,
        "texture": texture,
        "seed": seed,
        "no_fingers": bool(payload.get("no_fingers", False)),
        "max_retries": max_retries,
    }


def _start_generation(img_bytes: bytes, mime: str, options: dict) -> dict:
    """Upload one image and submit its ComfyUI workflow."""
    if not comfy.is_up() and not ensure_comfy():
        raise ComfyError("ComfyUI is not running and could not be started")

    job_id = "golem" + uuid.uuid4().hex[:10]
    up_name = f"{job_id}.{_image_extension(mime)}"
    comfy.upload_image(img_bytes, up_name)
    workflow = _build_workflow(up_name, job_id, options)
    response = comfy.queue_prompt(workflow)
    prompt_id = response.get("prompt_id")
    if not prompt_id:
        raise ComfyError("ComfyUI did not return a prompt id")

    job = {
        "id": job_id,
        "prompt_id": prompt_id,
        "mode": options["mode"],
        "detail": options["detail"],
        "created": time.time(),
        "status": "queued",
        "error": None,
    }
    with _JOBS_LOCK:
        JOBS[job_id] = job
    return job


def _unique_asset_slug_locked(name: str) -> str:
    base = _safe_name(name)
    used = {item.get("slug") for item in QUEUE["items"]}
    collection_dir = COLLECTIONS / _safe_name(QUEUE.get("collection", "Fruit Collection"),
                                               "collection")
    slug = base
    number = 2
    while slug in used or (collection_dir / slug).exists():
        slug = f"{base}-{number}"
        number += 1
    return slug


def _add_queue_image(name: str, description: str, img_bytes: bytes, mime: str,
                     options: dict) -> dict:
    if not img_bytes:
        raise ValueError("empty image")
    if len(img_bytes) > 30 * 1024 * 1024:
        raise ValueError("image is larger than 30 MB")
    with _QUEUE_LOCK:
        item_id = "item" + uuid.uuid4().hex[:10]
        slug = _unique_asset_slug_locked(name)
        source = QUEUE_INPUTS / f"{item_id}-{slug}.{_image_extension(mime)}"
        source.write_bytes(img_bytes)
        item = {
            "id": item_id,
            "name": (name or slug).strip()[:120],
            "slug": slug,
            "description": (description or "").strip()[:500],
            "source": str(source),
            "mime": mime,
            "status": "pending",
            "error": None,
            "attempts": 0,
            "created": time.time(),
            **options,
        }
        QUEUE["items"].append(item)
        QUEUE["finished"] = None
        _save_queue_locked()
    _QUEUE_WAKE.set()
    return item


def _scan_inbox(options: dict | None = None) -> int:
    """Move loose images from data/inbox into the persistent queue."""
    options = options or _generation_options({})
    added = 0
    for source in sorted(INBOX.iterdir()):
        if not source.is_file() or source.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp"):
            continue
        mime = mimetypes.guess_type(str(source))[0] or "image/png"
        description_file = source.with_suffix(".txt")
        description = ""
        if description_file.is_file():
            try:
                description = description_file.read_text(encoding="utf-8").strip()
            except OSError:
                pass
        try:
            item = _add_queue_image(source.stem, description, source.read_bytes(), mime, options)
            queued_source = Path(item["source"])
            # _add_queue_image already copied the bytes; remove the inbox copy so
            # it is not imported again. The queue copy remains available.
            if queued_source.is_file():
                source.unlink()
                if description_file.is_file():
                    description_file.unlink()
            added += 1
        except (OSError, ValueError):
            continue
    return added


def _copy_queue_outputs(item: dict, job: dict) -> None:
    collection = _safe_name(item.get("collection") or QUEUE.get("collection", "Fruit Collection"),
                            "collection")
    target = COLLECTIONS / collection / item["slug"]
    if target.exists() and not item.get("output_dir"):
        base = item["slug"]
        number = 2
        while target.exists():
            item["slug"] = f"{base}-{number}"
            target = COLLECTIONS / collection / item["slug"]
            number += 1
    target.mkdir(parents=True, exist_ok=True)

    source = Path(item["source"])
    if source.is_file():
        shutil.copy2(source, target / f"source{source.suffix.lower()}")

    saved: list[dict] = []
    preview_saved: Path | None = None
    for index, entry in enumerate(job.get("downloads", [])):
        src = Path(entry["path"])
        if entry.get("kind") == "unrigged_zip" and not src.is_file():
            ok, detail = make_unrigged_zip(entry["src"], src, name=item["slug"])
            if not ok:
                raise OSError(f"could not build unrigged ZIP: {detail}")
        if not src.is_file():
            continue
        suffix = src.suffix.lower()
        if entry.get("kind") == "unrigged_zip":
            filename = f"{item['slug']}-unrigged.zip"
        elif index and suffix == ".glb":
            filename = f"{item['slug']}-{index + 1}.glb"
        else:
            filename = f"{item['slug']}{suffix}"
        destination = target / filename
        shutil.copy2(src, destination)
        saved.append({"label": entry["label"], "path": str(destination), "name": filename})
        if suffix == ".glb" and preview_saved is None:
            preview_saved = destination

    # A preview can occasionally exist even if a workflow download declaration
    # changes. Preserve it so the collection remains inspectable.
    original_preview = Path(job["preview_file"]) if job.get("preview_file") else None
    if preview_saved is None and original_preview and original_preview.is_file():
        preview_saved = target / f"{item['slug']}.glb"
        shutil.copy2(original_preview, preview_saved)
        saved.append({"label": "Model GLB", "path": str(preview_saved),
                      "name": preview_saved.name})

    metadata = {
        "name": item["name"],
        "description": item.get("description", ""),
        "source": source.name,
        "mode": item["mode"],
        "detail": item["detail"],
        "poly": item["poly"],
        "texture": item["texture"],
        "seed": item["seed"],
        "stats": job.get("stats"),
        "generated": time.time(),
    }
    (target / "metadata.json").write_text(
        json.dumps(metadata, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    item["output_dir"] = str(target.resolve())
    item["downloads"] = saved
    item["preview_file"] = str(preview_saved) if preview_saved else None
    item["stats"] = job.get("stats")


def _set_queue_item_status(item: dict, status: str, error: str | None = None) -> None:
    with _QUEUE_LOCK:
        item["status"] = status
        item["error"] = error
        _save_queue_locked()


def _run_queue_item(item: dict) -> None:
    started = time.time()
    item["attempts"] = int(item.get("attempts", 0)) + 1
    item.setdefault("collection", QUEUE.get("collection", "Fruit Collection"))
    _set_queue_item_status(item, "uploading")
    source = Path(item["source"])
    options = {key: item[key] for key in (
        "mode", "detail", "poly", "texture", "seed", "no_fingers", "max_retries"
    )}
    try:
        job = _start_generation(source.read_bytes(), item.get("mime", "image/png"), options)
        with _QUEUE_LOCK:
            item["job_id"] = job["id"]
            item["status"] = "queued"
            _save_queue_locked()
        while job["status"] not in ("done", "error"):
            time.sleep(2)
            if QUEUE_JOB_TIMEOUT > 0 and time.time() - started > QUEUE_JOB_TIMEOUT:
                comfy.interrupt()
                job["status"] = "error"
                job["error"] = "queue timeout"
                raise ComfyError(
                    f"generation exceeded the {int(QUEUE_JOB_TIMEOUT)} second queue timeout"
                )
            with _JOBS_LOCK:
                _poll_job(job)
            status = job["status"] if job["status"] in ("queued", "running") else item["status"]
            if status != item.get("status"):
                _set_queue_item_status(item, status)
        if job["status"] == "error":
            raise ComfyError(job.get("error") or "generation failed")
        _set_queue_item_status(item, "saving")
        _copy_queue_outputs(item, job)
        with _QUEUE_LOCK:
            item["status"] = "done"
            item["error"] = None
            item["duration"] = round(time.time() - started, 1)
            _save_queue_locked()
    except (ComfyError, OSError, ValueError) as exc:
        with _QUEUE_LOCK:
            item["duration"] = round(time.time() - started, 1)
            item["error"] = str(exc)
            if item["attempts"] <= int(item.get("max_retries", 1)):
                item["status"] = "pending"
            else:
                item["status"] = "failed"
            _save_queue_locked()


def _queue_worker() -> None:
    global BUSY
    while True:
        _QUEUE_WAKE.wait()
        _QUEUE_WAKE.clear()
        while True:
            with _QUEUE_LOCK:
                if not QUEUE.get("running"):
                    BUSY = any(j.get("status") in ("queued", "running") for j in JOBS.values())
                    break
                item = next((candidate for candidate in QUEUE["items"]
                             if candidate.get("status") == "pending"), None)
                if item is None:
                    QUEUE["running"] = False
                    QUEUE["finished"] = time.time()
                    _save_queue_locked()
                    BUSY = any(j.get("status") in ("queued", "running") for j in JOBS.values())
                    break
                BUSY = True
            _run_queue_item(item)


def _ensure_queue_thread() -> None:
    global _QUEUE_THREAD
    if _QUEUE_THREAD is None or not _QUEUE_THREAD.is_alive():
        _QUEUE_THREAD = threading.Thread(target=_queue_worker, name="golem-queue", daemon=True)
        _QUEUE_THREAD.start()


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
        if path == "/api/queue":
            return self._json(200, _queue_public())
        if path == "/api/ping":
            _touch()
            return self._json(200, {"ok": True})
        m = re.match(r"^/api/queue/source/([\w\-]+)$", path)
        if m:
            return self._api_queue_file(m.group(1), "source")
        m = re.match(r"^/api/queue/model/([\w\-]+)$", path)
        if m:
            return self._api_queue_file(m.group(1), "model")
        m = re.match(r"^/api/queue/download/([\w\-]+)/(\d+)$", path)
        if m:
            return self._api_queue_download(m.group(1), int(m.group(2)))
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
        if path == "/api/queue/add":
            return self._api_queue_add()
        if path == "/api/queue/start":
            return self._api_queue_start()
        if path == "/api/queue/pause":
            return self._api_queue_pause()
        if path == "/api/queue/retry-failed":
            return self._api_queue_retry_failed()
        if path == "/api/queue/scan":
            return self._api_queue_scan()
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
        try:
            img_bytes, mime = _decode_image_data(payload.get("image_data") or "")
            options = _generation_options(payload)
            job = _start_generation(img_bytes, mime, options)
        except ValueError as exc:
            return self._json(400, {"error": str(exc)})
        except ComfyError as exc:
            return self._json(502, {"error": str(exc)})
        self._json(200, {"job_id": job["id"]})

    def _api_queue_add(self):
        try:
            payload = json.loads(self._read_body() or b"{}")
            img_bytes, mime = _decode_image_data(payload.get("image_data") or "")
            options = _generation_options(payload)
            item = _add_queue_image(
                str(payload.get("name") or "Untitled asset"),
                str(payload.get("description") or ""),
                img_bytes,
                mime,
                options,
            )
        except json.JSONDecodeError:
            return self._json(400, {"error": "bad json"})
        except ValueError as exc:
            return self._json(400, {"error": str(exc)})
        return self._json(200, {"item_id": item["id"], "queue": _queue_public()})

    def _api_queue_start(self):
        try:
            payload = json.loads(self._read_body() or b"{}")
            options = _generation_options(payload)
        except json.JSONDecodeError:
            return self._json(400, {"error": "bad json"})
        except ValueError as exc:
            return self._json(400, {"error": str(exc)})
        collection = str(payload.get("collection") or "Fruit Collection").strip()[:100]
        _scan_inbox(options)
        with _QUEUE_LOCK:
            if not any(item.get("status") == "pending" for item in QUEUE["items"]):
                return self._json(409, {"error": "there are no pending items",
                                        "queue": _queue_public()})
            QUEUE["collection"] = collection or "Fruit Collection"
            for item in QUEUE["items"]:
                if item.get("status") == "pending":
                    item["collection"] = QUEUE["collection"]
            QUEUE["running"] = True
            QUEUE["finished"] = None
            _save_queue_locked()
        _ensure_queue_thread()
        _QUEUE_WAKE.set()
        return self._json(200, _queue_public())

    def _api_queue_pause(self):
        with _QUEUE_LOCK:
            QUEUE["running"] = False
            _save_queue_locked()
        return self._json(200, _queue_public())

    def _api_queue_retry_failed(self):
        retried = 0
        with _QUEUE_LOCK:
            for item in QUEUE["items"]:
                if item.get("status") == "failed":
                    item["status"] = "pending"
                    item["error"] = None
                    item["attempts"] = 0
                    retried += 1
            _save_queue_locked()
        return self._json(200, {"retried": retried, "queue": _queue_public()})

    def _api_queue_scan(self):
        try:
            payload = json.loads(self._read_body() or b"{}")
            options = _generation_options(payload)
        except json.JSONDecodeError:
            return self._json(400, {"error": "bad json"})
        except ValueError as exc:
            return self._json(400, {"error": str(exc)})
        added = _scan_inbox(options)
        return self._json(200, {"added": added, "queue": _queue_public()})

    def _api_queue_file(self, item_id: str, kind: str):
        item = _queue_item(item_id)
        if not item:
            return self._json(404, {"error": "unknown queue item"})
        raw_path = item.get("source") if kind == "source" else item.get("preview_file")
        if not raw_path:
            return self._json(404, {"error": f"no {kind} file"})
        path = Path(raw_path)
        if not path.is_file():
            return self._json(404, {"error": "file missing"})
        ctype = (mimetypes.guess_type(str(path))[0] or "application/octet-stream"
                 if kind == "source" else "model/gltf-binary")
        self._send(200, path.read_bytes(), ctype)

    def _api_queue_download(self, item_id: str, index: int):
        item = _queue_item(item_id)
        if not item:
            return self._json(404, {"error": "unknown queue item"})
        downloads = item.get("downloads", [])
        if index < 0 or index >= len(downloads):
            return self._json(404, {"error": "no such file"})
        path = Path(downloads[index]["path"])
        if not path.is_file():
            return self._json(404, {"error": "file missing"})
        self._send(
            200,
            path.read_bytes(),
            "application/octet-stream",
            {"Content-Disposition": f'attachment; filename="{downloads[index]["name"]}"'},
        )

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

    _ensure_queue_thread()
    if QUEUE.get("running"):
        print("Resuming the unattended queue from its saved state.")
        _QUEUE_WAKE.set()

    if IDLE_TIMEOUT > 0:
        print(f"Closing the browser tab stops Golem automatically after idle "
              f"{int(IDLE_TIMEOUT)}s (active queues keep it alive).")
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
