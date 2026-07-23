"""Minimal ComfyUI HTTP client (stdlib only). Adapted from the Prism project."""
from __future__ import annotations

import json
import mimetypes
import uuid
from urllib import error, parse, request


class ComfyError(RuntimeError):
    pass


def _http_error_detail(exc: error.HTTPError) -> str:
    try:
        body = exc.read().decode("utf-8", "replace")
    except Exception:
        return f"HTTP {exc.code}"
    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        return f"HTTP {exc.code}: {body[:300]}" if body else f"HTTP {exc.code}"
    parts: list[str] = []
    top = payload.get("error")
    if isinstance(top, dict) and top.get("message"):
        parts.append(str(top["message"]))
    elif isinstance(top, str) and top:
        parts.append(top)
    for node_id, node_error in (payload.get("node_errors") or {}).items():
        class_type = node_error.get("class_type", f"node {node_id}")
        for item in node_error.get("errors", []):
            msg = item.get("message") or item.get("type") or ""
            detail = item.get("details") or ""
            parts.append(f"{class_type}: {msg} {detail}".strip())
    return "; ".join(parts) if parts else f"HTTP {exc.code}"


class ComfyClient:
    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")

    def _url(self, path: str) -> str:
        return f"{self.base_url}{path}"

    def json_request(self, method: str, path: str, payload: dict | None = None, timeout: int = 10) -> dict:
        data = None
        headers = {"Accept": "application/json"}
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = request.Request(self._url(path), data=data, method=method, headers=headers)
        try:
            with request.urlopen(req, timeout=timeout) as response:
                raw = response.read()
        except error.HTTPError as exc:
            raise ComfyError(_http_error_detail(exc)) from exc
        except (error.URLError, TimeoutError, OSError) as exc:
            raise ComfyError(str(exc)) from exc
        if not raw:
            return {}
        try:
            return json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError as exc:
            raise ComfyError(f"Invalid ComfyUI JSON from {path}") from exc

    def is_up(self) -> bool:
        try:
            self.json_request("GET", "/system_stats", timeout=2)
            return True
        except ComfyError:
            return False

    def system_stats(self, timeout: float = 2.0) -> dict | None:
        try:
            return self.json_request("GET", "/system_stats", timeout=timeout)
        except ComfyError:
            return None

    def object_info(self, class_type: str) -> dict | None:
        try:
            return self.json_request("GET", f"/object_info/{parse.quote(class_type)}", timeout=5)
        except ComfyError:
            return None

    def queue_prompt(self, workflow: dict, client_id: str | None = None) -> dict:
        return self.json_request(
            "POST", "/prompt",
            {"prompt": workflow, "client_id": client_id or str(uuid.uuid4())},
            timeout=30,
        )

    def history(self, prompt_id: str) -> dict:
        return self.json_request("GET", f"/history/{parse.quote(prompt_id)}", timeout=10)

    def queue(self) -> dict | None:
        try:
            return self.json_request("GET", "/queue", timeout=5)
        except ComfyError:
            return None

    def interrupt(self) -> None:
        try:
            self.json_request("POST", "/interrupt", {}, timeout=5)
        except ComfyError:
            pass

    def upload_image(self, data: bytes, filename: str, overwrite: bool = True, subfolder: str = "") -> dict:
        boundary = f"----golem-{uuid.uuid4().hex}"
        mime = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        chunks = [
            f"--{boundary}\r\n".encode(),
            f'Content-Disposition: form-data; name="image"; filename="{filename}"\r\n'.encode(),
            f"Content-Type: {mime}\r\n\r\n".encode(),
            data,
            b"\r\n",
            f"--{boundary}\r\n".encode(),
            b'Content-Disposition: form-data; name="type"\r\n\r\ninput\r\n',
            f"--{boundary}\r\n".encode(),
            f'Content-Disposition: form-data; name="subfolder"\r\n\r\n{subfolder}\r\n'.encode(),
            f"--{boundary}\r\n".encode(),
            b'Content-Disposition: form-data; name="overwrite"\r\n\r\n',
            (b"true" if overwrite else b"false"),
            b"\r\n",
            f"--{boundary}--\r\n".encode(),
        ]
        body = b"".join(chunks)
        req = request.Request(
            self._url("/upload/image"), data=body, method="POST",
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
        try:
            with request.urlopen(req, timeout=60) as response:
                raw = response.read()
        except error.URLError as exc:
            raise ComfyError(str(exc)) from exc
        return json.loads(raw.decode("utf-8")) if raw else {}

