"""ComfyUI workflow builders for the image -> 3D pipeline.

Two graphs, both proven working against ComfyUI + ComfyUI-Hunyuan3DWrapper +
ComfyUI-UniRig:

  - build_mesh_workflow:   image -> textured-less 3D mesh -> export GLB (props)
  - build_rigged_workflow: image -> 3D mesh -> auto-rig (skeleton) -> FBX + GLB (characters)

Output filenames are made deterministic per job so the server can find the
result on disk without guessing ComfyUI's auto-increment counter.
"""
from __future__ import annotations

import json
from pathlib import Path

SHAPE_MODEL = "hunyuan3d-dit-v2-0-fp16.safetensors"
_TEXTURED_TEMPLATE = Path(__file__).resolve().parent / "textured_template.json"

# detail -> octree resolution (surface accuracy) + diffusion steps
DETAIL_PRESETS = {
    "fast": {"octree": 192, "steps": 20},
    "standard": {"octree": 256, "steps": 30},
    "high": {"octree": 320, "steps": 40},
}

# poly budget -> triangle count after decimation. Main geometry size lever.
POLY_PRESETS = {"lowpoly": 1500, "game": 8000, "detailed": 25000, "max": 50000}

# texture atlas resolution. Main texture size lever.
TEXTURE_PRESETS = {"512": 512, "1024": 1024, "2048": 2048}


def _faces_for(poly: str) -> int:
    return POLY_PRESETS.get(str(poly), POLY_PRESETS["game"])


def _tex_for(texture) -> int:
    return TEXTURE_PRESETS.get(str(texture), 1024)


def _shape_nodes(image_filename: str, seed: int, detail: str, poly: str = "game") -> dict:
    """Nodes 1-5: image -> cleaned TRIMESH (shared by both modes)."""
    p = DETAIL_PRESETS.get(detail, DETAIL_PRESETS["standard"])
    return {
        "1": {"class_type": "Hy3DModelLoader",
              "inputs": {"model": SHAPE_MODEL, "attention_mode": "sdpa"}},
        "2": {"class_type": "LoadImage",
              "inputs": {"image": image_filename}},
        "3": {"class_type": "Hy3DGenerateMesh",
              "inputs": {"pipeline": ["1", 0], "image": ["2", 0],
                         "guidance_scale": 5.5, "steps": p["steps"], "seed": seed}},
        "4": {"class_type": "Hy3DVAEDecode",
              "inputs": {"vae": ["1", 1], "latents": ["3", 0], "box_v": 1.01,
                         "octree_resolution": p["octree"], "num_chunks": 8000,
                         "mc_level": 0.0, "mc_algo": "mc"}},
        "5": {"class_type": "Hy3DPostprocessMesh",
              "inputs": {"trimesh": ["4", 0], "remove_floaters": True,
                         "remove_degenerate_faces": True, "reduce_faces": True,
                         "max_facenum": _faces_for(poly), "smooth_normals": True}},
    }


def build_mesh_workflow(image_filename: str, job_id: str, seed: int = 42,
                        detail: str = "standard", poly: str = "game") -> dict:
    wf = _shape_nodes(image_filename, seed, detail, poly)
    wf["6"] = {"class_type": "Hy3DExportMesh",
               "inputs": {"trimesh": ["5", 0],
                          "filename_prefix": f"3D/{job_id}",
                          "file_format": "glb"}}
    return wf


def build_rigged_workflow(image_filename: str, job_id: str, seed: int = 42,
                          detail: str = "standard", no_fingers: bool = False,
                          poly: str = "game", reset_to_rest: bool = False) -> dict:
    wf = _shape_nodes(image_filename, seed, detail, poly)
    # keep a plain GLB export too, so props-in-disguise still get a mesh file
    wf["6"] = {"class_type": "Hy3DExportMesh",
               "inputs": {"trimesh": ["5", 0],
                          "filename_prefix": f"3D/{job_id}",
                          "file_format": "glb"}}
    wf["41"] = {"class_type": "MIALoadModel",
                "inputs": {"precision": "fp32", "attn_backend": "auto"}}
    wf["42"] = {"class_type": "MIAAutoRig",
                "inputs": {"trimesh": ["5", 0], "model": ["41", 0],
                           "fbx_name": job_id, "no_fingers": no_fingers,
                           "use_normal": False, "reset_to_rest": reset_to_rest}}
    wf["10"] = {"class_type": "UniRigPreviewRiggedMesh",
                "inputs": {"fbx_output_path": ["42", 0]}}
    return wf


def build_textured_workflow(image_filename: str, job_id: str, seed: int = 42,
                            detail: str = "standard", poly: str = "game",
                            texture: str = "1024") -> dict:
    """Full Hunyuan3D texture pipeline: image colors baked onto the mesh -> textured GLB.

    Loaded from a proven template graph; only the image, seed, output name and the
    size knobs (poly budget, texture resolution) are patched.
    Peak VRAM ~5 GB on this pipeline.
    """
    wf = json.loads(_TEXTURED_TEMPLATE.read_text())
    render_size = {"fast": 512, "standard": 768, "high": 1024}.get(detail, 768)
    paint_steps = {"fast": 18, "standard": 25, "high": 30}.get(detail, 25)
    tex = _tex_for(texture)
    wf["13"]["inputs"]["image"] = image_filename
    wf["10"]["inputs"]["model"] = SHAPE_MODEL
    wf["79"]["inputs"]["render_size"] = render_size
    wf["79"]["inputs"]["texture_size"] = tex        # UV atlas the renderer bakes into
    wf["117"]["inputs"]["width"] = tex              # multiview resize before bake
    wf["117"]["inputs"]["height"] = tex
    wf["59"]["inputs"]["max_facenum"] = _faces_for(poly)
    wf["59"]["inputs"]["smooth_normals"] = True
    wf["88"]["inputs"]["steps"] = paint_steps
    wf["88"]["inputs"]["seed"] = seed
    wf["141"]["inputs"]["seed"] = seed
    wf["99"]["inputs"]["filename_prefix"] = f"3D/{job_id}"
    return wf


def build_textured_rigged_workflow(image_filename: str, job_id: str, seed: int = 42,
                                   detail: str = "standard", poly: str = "game",
                                   texture: str = "1024", no_fingers: bool = False,
                                   reset_to_rest: bool = False) -> dict:
    """Characters with BOTH colours and a skeleton.

    Runs the full texture pipeline, then feeds the *textured* mesh
    (Hy3DApplyTexture, node 98) into the Make-It-Animatable rigger, so the
    exported FBX/GLB carries both the texture and the skeleton.

    reset_to_rest=False keeps the mesh exactly as generated (important for
    characters with detached limbs - Rayman style - which get torn apart when
    the mesh is re-posed to a T-pose).
    """
    wf = build_textured_workflow(image_filename, job_id, seed=seed,
                                 detail=detail, poly=poly, texture=texture)
    wf["200"] = {"class_type": "MIALoadModel",
                 "inputs": {"precision": "fp32", "attn_backend": "auto"}}
    wf["201"] = {"class_type": "MIAAutoRig",
                 "inputs": {"trimesh": ["98", 0],          # textured mesh
                            "model": ["200", 0],
                            "fbx_name": job_id,
                            "no_fingers": no_fingers,
                            "use_normal": False,
                            "reset_to_rest": reset_to_rest}}
    wf["202"] = {"class_type": "UniRigPreviewRiggedMesh",
                 "inputs": {"fbx_output_path": ["201", 0]}}
    return wf


def expected_outputs(mode: str, job_id: str) -> dict:
    """Where each mode writes its files, relative to ComfyUI/output/.

    'preview' is the GLB the 3D viewer loads; 'downloads' are what the user grabs.
    ComfyUI's Hy3DExportMesh appends an auto-increment counter, so the mesh GLB is
    matched by glob prefix rather than an exact name.
    """
    if mode in ("rigged", "rigged_textured"):
        labels = ("Textured + rigged FBX", "Textured + rigged GLB") \
            if mode == "rigged_textured" else ("Rigged FBX", "Rigged GLB")
        return {
            "preview": f"{job_id}_mia.glb",
            "preview_glob": None,
            "downloads": [
                {"label": labels[0], "name": f"{job_id}_mia.fbx"},
                {"label": labels[1], "name": f"{job_id}_mia.glb"},
            ],
        }
    label = "Textured GLB" if mode == "textured" else "Mesh GLB"
    return {
        "preview": None,
        "preview_glob": f"3D/{job_id}_*.glb",
        "downloads": [{"label": label, "glob": f"3D/{job_id}_*.glb"}],
    }
