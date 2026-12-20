# Converter guide

This guide describes the current implementation in this development branch. The converter is a best-effort porting tool, not a guaranteed one-click Source 2 → Source 1 conversion.

## 1. Prepare the input

Use an **editable** Source 2 Hammer `.vmap`, not only a compiled `.vmap_c`. When possible, select the extracted addon/project folder so the converter can resolve related model, material, and texture assets.

Keep the source project's relative asset structure intact. Model and material lookup depends on finding editable assets corresponding to the paths referenced by the VMAP.

## 2. Launch the GUI

From this directory, double-click `run_converter.bat`. The batch file starts `main.py` using the Windows Python launcher (`py -3`) and keeps the console open if the process exits with an error.

Alternatively:

```bat
py -3 main.py
```

Choose a single VMAP or a project folder, then choose an output directory. The GUI also exposes optional paths for the external model/material tools.

## 3. Configure optional tools

| Setting | What to select | Needed for |
| --- | --- | --- |
| Blender | `blender.exe` | Automated model/complex-mesh conversion |
| CS:S compiler | Compatible `studiomdl.exe` | Compiling generated SMD/QC assets |
| CS:S game directory | Folder containing the CS:S `gameinfo.txt` | Model compilation/staging |
| Source 2 materials folder | Addon's materials directory | Restricting material lookup to the selected addon |
| Material map JSON | Optional VMAT-to-existing-VMT mapping | Reusing known Source 1 materials |
| VTFCmd | `VTFCmd.exe` | Compiling supported loose raster textures to VTF |

Blender Source Tools must be installed in the Blender instance used by the converter. The model pipeline uses Blender in background mode and the Source Tools SMD exporter. If optional tools are not configured, inventory and intermediate reports can still be generated, but dependent conversion stages remain pending or are skipped.

## 4. What the pipeline does

### VMAP geometry

The parser reads editable binary-DMX VMAP data and decodes supported `CMapMesh` / polygon-mesh vertex and face-loop data. Candidate brushes are checked for conditions including closed manifold topology, planar faces, convexity, duplicate faces, and practical size limits.

Only geometry that passes the safety checks is written as VMF brushes. Skipped geometry is reported; the converter does not invent replacement geometry for failed decodes.

### Models and complex meshes

Referenced `.vmdl` assets are resolved to editable DMX/FBX sources where available. Blender imports the source, Blender Source Tools exports SMD, the converter writes QC, and `studiomdl.exe` can compile the result.

VMAP meshes that are not suitable as convex brushes can be packaged as intermediate geometry and passed through the Blender model path. The generated model manifest records compilation outcomes and collision fallback information. Some arbitrary, open, non-manifold, oversized, or otherwise problematic meshes will still fail or remain unconverted.

### Entities and I/O

The entity stage conservatively handles supported common Source 1 entity families and configurable substitutions. Current default light substitutions include:

- `light_omni2` → `light`
- `light_spot2` → `light_spot`
- `light_environment2` → `light_environment`

Project-specific substitutions can be configured in `entity_substitutions.json`. The converter preserves supported scalar keyvalues and recognizable output connections, including parameters, delays, and fire counts. Unknown Source 2 classes or connection structures are reported rather than guessed.

### Materials

The material stage parses supported text VMAT/KV3 data and maps recognized color, normal, emissive, and selected scalar parameters to VMT equivalents. It resolves loose raster/VTF texture dependencies and can invoke VTFCmd for supported raster-to-VTF conversion.

Generated brush materials use `LightmappedGeneric`; generated model materials use `VertexLitGeneric`. This is an approximation layer: Source 2 shader behavior and compiled `.vtex_c` extraction are not fully supported.

## 5. Reports and output review

The converter writes per-map reports/manifests for the stages that ran. Depending on the selected input and enabled tools, these include:

- Project inventory and transform inventory
- Mesh export/validation report
- Model instance inventory (JSON/CSV)
- Model pipeline manifest and tool diagnostic logs
- Material conversion report
- Entity conversion report, including skipped classes and unresolved output targets

Use these reports to distinguish successful conversion from pending, skipped, unresolved, and failed work. A generated VMF alone is not proof of a complete port.

Open the VMF in Hammer and inspect representative brushes, model positions/angles/scales, model collision, material assignments, lighting, entity properties, and I/O behavior. Then test the map in CS:S.

## 6. Run automated tests

From this directory:

```bat
py -m compileall -q s2css
py -m unittest -v test_model_inventory test_model_pipeline test_mesh_decode test_mesh_validate test_vmf_export test_mesh_schema test_material_conversion test_entity_conversion
py test_smoke.py
```

The unit tests primarily use synthetic fixtures. CI does not replace an end-to-end run against a real addon with the user's installed Blender, Source Tools, and CS:S compiler.

## 7. Current limitations

- Unsupported, open, non-manifold, non-planar, non-convex, oversized, or undecodable meshes may be skipped.
- Model source discovery requires editable DMX/FBX assets; compiled-only model sources may not be recoverable.
- Model placement and Source 2 → Source 1 coordinate/angle behavior still require real-map validation.
- Collision generation can fall back to a visual-only model if collision compilation fails.
- VMAT translation is best-effort; unsupported shader parameters and unavailable textures remain unresolved.
- Compiled `.vtex_c` extraction is not generally available.
- Source 2-specific entity behavior, unsupported I/O encodings, displacements, overlays, and specialized map features are not fully translated.

## 8. Troubleshooting

- **Blender is not detected:** browse directly to `blender.exe` in the GUI.
- **Model sources are missing:** verify that the editable DMX/FBX files are present under the selected project/addon tree and retain their relative paths.
- **Models compile without collision:** inspect the model pipeline manifest and saved Blender/`studiomdl` logs; the collision compile may have failed and triggered the visual-only fallback.
- **Materials are missing:** verify the selected Source 2 materials root and loose source texture files; inspect the material conversion report for unresolved VMAT/texture references.
- **Geometry is skipped:** check the mesh report for the validation reason. Skipping is intentional when the converter cannot safely construct a VMF solid.
- **Entity outputs do not connect:** inspect the entity report for unsupported connection encodings or output targets that could not be matched.

For bugs, include the relevant report and diagnostic log, plus the converter version/commit. Avoid uploading proprietary or unrelated addon assets unless necessary.
