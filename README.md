# Source 2 → Source 1 Map Converter

A Windows GUI converter for editable Source 2 Hammer projects (VMAP + addon assets) targeting Source 1 VMF and Counter-Strike: Source assets.

The project is an actively developed, best-effort porter. It can convert supported world geometry, preserve and translate a growing set of entities and I/O connections, translate supported VMAT materials, and optionally compile model assets through Blender and the CS:S toolchain. It does **not** guarantee that every Source 2 map feature or shader can be reproduced exactly in Source 1.

## Quick start (Windows)

1. Download or clone this repository.
2. Open `S2ToCSS_Converter`.
3. Run `run_converter.bat`.
4. Select an editable `.vmap` file or the extracted addon/project folder. Include the addon's associated content assets so referenced models, materials, and textures can be resolved.
5. Choose an output folder and start the conversion. Progress, warnings, and errors are shown in the GUI; inspect the generated reports alongside the VMF.

Python 3.10+ is recommended. Install optional Python dependencies from the converter directory:

```bat
py -m pip install -r requirements.txt
```

The native VMAP/DMX parser and main conversion stages use Python modules in `S2ToCSS_Converter/s2css`. Source 2 Viewer is not a required runtime dependency for the editable-VMAP geometry path.

## Current conversion pipeline

- **VMAP geometry:** Reads editable binary-DMX VMAP files, decodes supported CMapMesh polygon topology, applies instance transforms, validates candidate brushes, and exports supported closed convex meshes to VMF.
- **Complex meshes and model instances:** Inventories model-backed entities and can hand editable DMX/FBX sources to Blender + Blender Source Tools, export SMD/QC, and compile CS:S models with `studiomdl.exe`. Complex VMAP meshes can also be sent through the Blender model path.
- **Entities and I/O:** Converts a conservative set of common entity classes, applies configurable class substitutions (including Source 2 light-class mappings), preserves supported keyvalues, and writes recognizable output connections.
- **Materials and textures:** Parses supported text VMAT/KV3 parameters, generates best-effort VMTs, resolves loose texture sources, and can use VTFCmd to produce VTF files.
- **Reports:** Writes conversion, mesh-validation, entity, material, model-inventory, and model-pipeline reports so skipped or unresolved content is visible instead of silently guessed.

## Optional external tools

The GUI accepts paths for the optional model/material toolchain:

- Blender (the development setup used Blender 5.0.1).
- Blender Source Tools installed in Blender (for DMX import and SMD export).
- A Counter-Strike: Source-compatible `studiomdl.exe` and CS:S game folder.
- `VTFCmd.exe` for compiling loose raster textures to VTF.

The model pipeline can still inventory references and write intermediate manifests when the external tool paths are not configured. Toolchain outputs should be reviewed before using them in a final map.

## Validation

Run the automated checks from `S2ToCSS_Converter`:

```bat
py -m compileall -q s2css
py -m unittest -v test_model_inventory test_model_pipeline test_mesh_decode test_mesh_validate test_vmf_export test_mesh_schema test_material_conversion test_entity_conversion
py test_smoke.py
```

GitHub Actions runs these checks on Windows for pushes and pull requests.

## Important limitations

- Geometry is exported as VMF brushes only when it passes topology, planarity, manifold, convexity, and size checks. Unsupported geometry is reported and may require model conversion or manual work.
- Source 2 shader behavior is not fully reproducible in Source 1. VMAT conversion is best-effort; unknown parameters and missing texture sources are reported.
- Compiled `.vtex_c` extraction is not a universal supported path; provide editable addon assets and loose source textures where possible.
- Entity class behavior, output encodings, model placements, angle conventions, lighting units, collision, and non-unit model scales need map-specific validation in Hammer and CS:S.
- Displacements, overlays, and various Source 2-specific systems are not fully translated.

**Always inspect the generated VMF and reports in Hammer before compiling or publishing.** A successful conversion run means files were generated, not that the resulting map is complete or playable.
