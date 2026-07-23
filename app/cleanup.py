"""Remove the flat 'floor' slab that image-to-3D sometimes reconstructs.

When the source picture has a shadow or ground under the subject, Hunyuan3D can
turn it into a thin horizontal plate stuck to the bottom of the model. This finds
that plate and deletes it, while protecting the subject's own base (feet, etc.).

The check that keeps it safe: a real floor spreads out WIDER than the subject just
above it. If the flat bottom is not clearly wider than the body, nothing is removed.
"""
from __future__ import annotations

from pathlib import Path


def remove_ground_plane_mesh(mesh, verbose: bool = False):
    """Return (mesh, faces_removed). Works on a trimesh.Trimesh."""
    import numpy as np

    V = mesh.vertices
    F = mesh.faces
    if len(F) == 0:
        return mesh, 0

    fn = mesh.face_normals
    fc = mesh.triangles_center

    best = None  # (n_removed, mask)
    for up in range(3):                       # try every axis as "up"
        lo = float(V[:, up].min())
        hi = float(V[:, up].max())
        H = hi - lo
        if H <= 1e-9:
            continue
        ax = [a for a in range(3) if a != up]

        horizontal = np.abs(fn[:, up]) > 0.80          # face lies flat
        bottom = fc[:, up] < lo + 0.06 * H             # near the very base
        cand = horizontal & bottom
        if cand.sum() < 0.01 * len(F):
            continue

        # body footprint in the band just above the base
        band = (V[:, up] > lo + 0.06 * H) & (V[:, up] < lo + 0.30 * H)
        body = np.ptp(V[band][:, ax], axis=0) if band.sum() > 10 else np.ptp(V[:, ax], axis=0)
        fv = np.unique(F[cand].ravel())
        floor = np.ptp(V[fv][:, ax], axis=0)

        # only a floor if the flat bottom clearly overhangs the body
        if np.all(body > 0) and np.all(floor > body * 1.15):
            n = int(cand.sum())
            if best is None or n > best[0]:
                best = (n, cand)

    if best is None:
        if verbose:
            print("[cleanup] no floor plane detected")
        return mesh, 0

    out = mesh.copy()
    out.update_faces(~best[1])                 # keeps UVs / texture
    out.remove_unreferenced_vertices()
    if verbose:
        print(f"[cleanup] removed {best[0]} floor faces")
    return out, best[0]


def clean_glb_file(path: str | Path, verbose: bool = False) -> int:
    """Load a .glb, strip a floor plane if present, save it back. Returns faces removed.

    Best-effort: any failure leaves the original file untouched.
    """
    try:
        import trimesh
    except ImportError:
        return 0
    path = Path(path)
    try:
        scene = trimesh.load(str(path))
        if isinstance(scene, trimesh.Scene):
            # single-mesh models are the common case; skip multi-mesh scenes
            geoms = list(scene.geometry.values())
            if len(geoms) != 1:
                return 0
            mesh = geoms[0]
        else:
            mesh = scene
        cleaned, removed = remove_ground_plane_mesh(mesh, verbose=verbose)
        if removed > 0:
            cleaned.export(str(path))
        return removed
    except Exception as exc:  # noqa: BLE001
        if verbose:
            print("[cleanup] skipped:", exc)
        return 0
