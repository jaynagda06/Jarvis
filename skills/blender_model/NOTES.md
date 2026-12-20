# Blender 3D Model — how Jarvis does it

## What this skill does
Turns a plain-language request ("design a 3D model of a pencil") into a real
`.blend` file (and preview PNG) using headless Blender:

```
blender --background --factory-startup --python-exit-code 1 --python script.py
```

The script reads `JARVIS_BLEND_OUT` / `JARVIS_RENDER_OUT` from the environment.

## How the script is chosen
1. **Local LLM** (`brain.available`): asked for a complete bpy script for the
   requested object, colours, size and detail level. The script is checked with
   an AST whitelist (`validate_bpy_script`) — only `bpy`, `bmesh`, `math`,
   `mathutils`, `random`; no `eval/exec/os/subprocess/network`, no file access.
   A save/render footer is appended if the model forgot it.
2. **Built-in procedural templates** (`templates.py`): deterministic scripts for
   `pencil`, `mug`/`cup`, `table`/`desk`, `dice`, `chair`. Used when there is no
   LLM, or as a fallback if the LLM script fails validation or crashes Blender.

## Building blocks (Blender 4.x, bpy)
- Start empty: `bpy.ops.wm.read_factory_settings(use_empty=True)`.
- Primitives: `bpy.ops.mesh.primitive_cylinder_add(vertices=, radius=, depth=,
  location=, rotation=)`, `primitive_cone_add(radius1=, radius2=, ...)`,
  `primitive_uv_sphere_add(segments=, ring_count=, radius=)`,
  `primitive_torus_add(major_radius=, minor_radius=, major_segments=, ...)`,
  `primitive_cube_add(size=1.0)` then set `obj.scale` and apply scale.
- Materials: `Principled BSDF` inputs — Base Color, Roughness, Metallic, and for
  Blender 4.x emission use `Emission Color` + `Emission Strength`.
- Smooth shading: set `polygon.use_smooth = True` on round parts (or add Bevel
  modifier); cylinders look faceted otherwise.
- Pencil anatomy: hexagonal lacquer shaft (6-vertex cylinder, rotated 30°),
  wooden cone collar, graphite cone tip, metal ferrule with crimp rings, pink
  rubber eraser. Classic proportions: diameter ≈ 7.5 % of length.
- Mug: outer cylinder + inner boolean cut (EXACT solver), torus rim, half-torus
  handle on +X, coffee disc inside.

## Studio setup used by templates
- Cycles CPU, denoising, AgX view transform, 960×720 PNG.
- Dark warm world background; ground plane; 3 area lights (key warm, fill cool,
  rim amber); camera with 52–58 mm lens aimed with
  `Vector(target - loc).to_track_quat("-Z", "Y")`.
- Tip: keep Cycles samples low (24–48) for quick CPU renders; enable the
  denoiser instead of more samples.

## Failure modes
- `blender.exe` missing → skill reports `needs_blender` (set
  `skills.blender.executable` or install Blender).
- LLM script invalid or crashes → automatic fallback to template (if supported).
- Render can fail on GPU-less machines if `scene.cycles.device = "GPU"`; keep CPU.
- `scene.cycles.use_denoising = True` needs a denoiser build (OpenImageDenoise
  ships with official Blender builds).

## Tests / dry-run
`context.dry_run = true` (or `skills.blender.dry_run: true`) writes `script.py`
into `output/blender/<object>_<timestamp>/` without launching Blender.
