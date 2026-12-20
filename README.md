# Source 2 → Source 1 Map Converter

A Windows GUI and batch-processing tool for converting **editable Source 2 Hammer projects** into a best-effort **Source 1 / Counter-Strike: Source VMF and asset set**.

The converter is under active development. It supports selected VMAP geometry, model workflows, entity and I/O conversion, and best-effort material conversion. It does not guarantee a complete or playable port of every Source 2 map.

## Quick start

1. Download or clone this repository.
2. Open the `S2ToCSS_Converter` folder.
3. Run `run_converter.bat`.
4. Select either an editable `.vmap` file or the extracted addon/project folder.
5. Select an output folder, configure optional external tools if needed, and start conversion.
6. Review the generated VMF and conversion reports before opening the map in Hammer.

**Input requirement:** use the editable `.vmap` and provide the associated addon content where possible. Compiled-only map files and missing source assets limit what can be recovered.

### Requirements

- Windows
- Python 3.10 or newer (Python 3.11 is used in CI)
- Optional Python packages listed in `S2ToCSS_Converter/requirements.txt`

Install the Python dependencies from the converter folder:

```bat
py -m pip install -r requirements.txt
```

The main GUI and DMX/VMAP processing use Python modules in the `s2css` package. Source 2 Viewer is not required by the editable-VMAP geometry path.

## Optional toolchain

Configure these paths in the GUI when using the related workflows:

| Tool | Purpose |
| --- | --- |
| Blender | Headless mesh construction/import and export |
| Blender Source Tools | DMX import and SMD export in Blender |
| CS:S `studiomdl.exe` | Compile Source 1 model assets |
| CS:S game directory | Model/material compilation and staging target |
| VTFCmd | Convert supported loose raster textures to VTF |

The converter can still inventory model references and write intermediate manifests when the model toolchain is not configured. Keep the editable source assets in their original relative folder structure to improve model and material discovery.

## Conversion capabilities

- **VMAP geometry:** Parse editable binary-DMX VMAP data, decode supported `CMapMesh` polygon topology, apply decoded transforms, validate candidate geometry, and export supported closed convex meshes as VMF brushes.
- **Model instances:** Inventory referenced model assets, resolve editable DMX/FBX sources, and optionally run the Blender Source Tools → SMD/QC → `studiomdl` pipeline.
- **Complex meshes:** Package supported VMAP meshes that are unsuitable as convex VMF brushes for the Blender model-conversion path.
- **Entities and I/O:** Convert a conservative set of common entity classes, apply configurable Source 2 → Source 1 class substitutions, preserve supported keyvalues, and serialize recognizable output connections.
- **Materials:** Convert recognized text VMAT/KV3 parameters into best-effort VMTs, resolve loose texture dependencies, and optionally compile raster textures to VTF.
- **Diagnostics:** Write mesh, model, entity, material, and conversion reports describing exported, skipped, unresolved, and failed items.

For implementation details and exact output/report names, see the [converter guide](S2ToCSS_Converter/README.md).

## Run tests

From `S2ToCSS_Converter`:

```bat
py -m compileall -q s2css
py -m unittest -v test_model_inventory test_model_pipeline test_mesh_decode test_mesh_validate test_vmf_export test_mesh_schema test_material_conversion test_entity_conversion
py test_smoke.py
```

GitHub Actions runs the same checks on Windows for pushes and pull requests.

## Known limitations

- Only geometry that passes the exporter’s topology, manifold, planarity, convexity, and size checks is emitted as a brush. Other geometry may be skipped or require model conversion/manual repair.
- VMAT → VMT conversion is a compatibility layer, not a full Source 2 shader implementation. Unknown parameters and missing textures are reported.
- Compiled `.vtex_c` extraction is not generally supported; loose source textures and editable addon assets are preferred.
- Source 2 entity behavior, unsupported entity classes and I/O encodings, displacements, overlays, and other specialized map systems are not fully translated.
- Model transforms, angle conventions, lighting, material appearance, collision, and entity behavior require inspection in Hammer and in-game.

A green automated test run confirms the tested code paths, **not** that a converted map is complete or playable. Always inspect the generated VMF and reports before compiling or publishing.

## Repository layout

```text
.
├── .github/workflows/       # Windows CI
├── README.md                # Project overview and quick start
└── S2ToCSS_Converter/
    ├── s2css/               # Converter implementation
    ├── test_*.py            # Unit and smoke tests
    ├── main.py              # GUI entry point
    ├── run_converter.bat    # Windows launcher
    ├── requirements.txt     # Optional Python dependencies
    └── README.md            # Detailed usage and pipeline guide
```
