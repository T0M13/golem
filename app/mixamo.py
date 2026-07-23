"""Package a textured mesh for Mixamo's auto-rigger.

Mixamo rigs an *unrigged* mesh: you upload the model, place a few markers
(chin, wrists, elbows, knees, groin) and it generates its own skeleton and
skin weights. That gives far better animation than uploading a mesh that is
already rigged, which fights Mixamo's own rig.

Mixamo accepts .obj/.fbx and .zip. We emit a zip containing OBJ + MTL +
texture so the colours survive the upload (a lone .fbx leaves its texture
behind in a sibling .fbm folder, which is why models arrive white).
"""
from __future__ import annotations

import zipfile
from pathlib import Path


def make_mixamo_zip(glb_path: str | Path, out_zip: str | Path,
                    name: str = "model") -> tuple[bool, str]:
    """Convert a textured GLB into an OBJ+MTL+texture zip for Mixamo."""
    glb_path, out_zip = Path(glb_path), Path(out_zip)
    try:
        import trimesh  # optional; present in the ComfyUI venv
    except ImportError:
        return False, "trimesh not available"
    if not glb_path.is_file():
        return False, "source mesh missing"

    try:
        scene = trimesh.load(str(glb_path))
        # bake node transforms so the mesh keeps its pose/orientation
        if isinstance(scene, trimesh.Scene):
            parts = []
            for gname, geom in scene.geometry.items():
                g = geom.copy()
                try:
                    g.apply_transform(scene.graph.get(gname)[0])
                except Exception:
                    pass
                parts.append(g)
            mesh = trimesh.util.concatenate(parts) if len(parts) > 1 else parts[0]
        else:
            mesh = scene

        tmp = out_zip.parent / f"_{name}_mixamo"
        tmp.mkdir(parents=True, exist_ok=True)
        obj_path = tmp / f"{name}.obj"
        # trimesh writes the .obj, its .mtl and the texture image next to it
        mesh.export(str(obj_path))

        written = sorted(p for p in tmp.iterdir() if p.is_file())
        if not written:
            return False, "export produced no files"
        out_zip.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED) as zf:
            for p in written:
                zf.write(p, arcname=p.name)
        for p in written:
            try:
                p.unlink()
            except OSError:
                pass
        try:
            tmp.rmdir()
        except OSError:
            pass
        return True, ", ".join(p.name for p in written)
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)
