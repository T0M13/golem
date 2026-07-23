"""Read triangle count and texture size straight out of a .glb — stdlib only.

GLB layout: 12-byte header, then chunks. Chunk 0 is JSON, chunk 1 is BIN.
We parse the JSON for accessors/meshes, and sniff PNG/JPEG headers in the BIN
for texture dimensions.
"""
from __future__ import annotations

import json
import struct
from pathlib import Path


def _png_size(b: bytes) -> tuple[int, int] | None:
    if len(b) >= 24 and b[:8] == b"\x89PNG\r\n\x1a\n":
        w, h = struct.unpack(">II", b[16:24])
        return w, h
    return None


def _jpeg_size(b: bytes) -> tuple[int, int] | None:
    if len(b) < 4 or b[0:2] != b"\xff\xd8":
        return None
    i = 2
    while i < len(b) - 9:
        if b[i] != 0xFF:
            i += 1
            continue
        marker = b[i + 1]
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                      0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            h, w = struct.unpack(">HH", b[i + 5:i + 9])
            return w, h
        if i + 4 > len(b):
            break
        seg = struct.unpack(">H", b[i + 2:i + 4])[0]
        i += 2 + seg
    return None


def glb_stats(path: str | Path) -> dict:
    """Return {triangles, texture: 'WxH', texture_bytes, size_bytes} (best effort)."""
    out: dict = {}
    try:
        data = Path(path).read_bytes()
        out["size_bytes"] = len(data)
        if len(data) < 20 or data[:4] != b"glTF":
            return out
        offset = 12
        js = None
        binary = b""
        while offset + 8 <= len(data):
            clen, ctype = struct.unpack("<II", data[offset:offset + 8])
            chunk = data[offset + 8: offset + 8 + clen]
            if ctype == 0x4E4F534A:      # 'JSON'
                js = json.loads(chunk.decode("utf-8", "replace"))
            elif ctype == 0x004E4942:    # 'BIN'
                binary = chunk
            offset += 8 + clen + ((4 - clen % 4) % 4 if clen % 4 else 0)
        if not js:
            return out

        # triangles
        tris = 0
        accessors = js.get("accessors", [])
        for mesh in js.get("meshes", []):
            for prim in mesh.get("primitives", []):
                idx = prim.get("indices")
                if idx is not None and idx < len(accessors):
                    tris += accessors[idx].get("count", 0) // 3
                else:
                    pos = (prim.get("attributes") or {}).get("POSITION")
                    if pos is not None and pos < len(accessors):
                        tris += accessors[pos].get("count", 0) // 3
        if tris:
            out["triangles"] = tris

        # biggest texture
        views = js.get("bufferViews", [])
        best = None
        tex_bytes = 0
        for img in js.get("images", []):
            bv = img.get("bufferView")
            if bv is None or bv >= len(views):
                continue
            v = views[bv]
            start = v.get("byteOffset", 0)
            length = v.get("byteLength", 0)
            tex_bytes += length
            head = binary[start:start + 64]
            dims = _png_size(head) or _jpeg_size(binary[start:start + length])
            if dims and (best is None or dims[0] * dims[1] > best[0] * best[1]):
                best = dims
        if best:
            out["texture"] = f"{best[0]}x{best[1]}"
        if tex_bytes:
            out["texture_bytes"] = tex_bytes
    except Exception:
        pass
    return out
