import tempfile
import unittest.mock
import unittest
from tempfile import TemporaryDirectory
from pathlib import Path

from s2css.model_pipeline import (
    build_prop_entities,
    compile_qc,
    process_geometry_mesh_models,
    process_model_instances,
    extract_smd_material_names,
    find_model_source,
    safe_name,
    write_qc,
    resolve_studiomdl_executable,
    resolve_game_directory,
    resolve_blender_executable,
    scale_smd_geometry,
)

from s2css.blender_export import blender_compatible_dmx_bytes, normalize_smd_material_paths


class ModelPipelineTests(unittest.TestCase):
    def test_complex_mesh_package_is_inventoried_without_blender(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            package = root / "mesh_42.json"
            package.write_text('{"vertices": [[0,0,0]], "faces": [[0,0,0]]}', encoding="utf-8")
            report = {
                "meshes": [{
                    "status": "model_candidate",
                    "model_source_json": str(package),
                    "model_name": "mesh_42",
                    "cmapmesh_element_index": 42,
                }]
            }
            result = process_geometry_mesh_models(report, root / "out", toolchain={})
            self.assertEqual(len(result["models"]), 1)
            self.assertEqual(result["models"][0]["status"], "awaiting_blender_path")
            self.assertEqual(result["prop_entities"], [])

    def test_resolves_exact_relative_dmx_before_fbx(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "models/props").mkdir(parents=True)
            dmx = root / "models/props/crate.dmx"
            fbx = root / "models/props/crate.fbx"
            dmx.write_bytes(b"dmx")
            fbx.write_bytes(b"fbx")
            chosen, candidates = find_model_source(root, "models/props/crate.vmdl")
            self.assertEqual(chosen, dmx)
            self.assertEqual(len(candidates), 2)

    def test_finds_lod0_dmx_with_model_name_prefix(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "models/props").mkdir(parents=True)
            lod0 = root / "models/props/coral_3_1_scale2_bg_body_lod0.dmx"
            lod1 = root / "models/props/coral_3_1_scale2_bg_body_lod1.dmx"
            lod0.write_bytes(b"lod0")
            lod1.write_bytes(b"lod1")
            chosen, matches = find_model_source(root, "models/props/coral_3_1_scale2_bg.vmdl")
            self.assertEqual(chosen, lod0)
            self.assertEqual(len(matches), 2)

    def test_prefers_render_body_over_physics_dmx_candidate(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "models/props"
            folder.mkdir(parents=True)
            physics = folder / "crate_physics.dmx"
            body = folder / "crate_body_lod0.fbx"
            physics.write_bytes(b"physics")
            body.write_bytes(b"body")
            chosen, matches = find_model_source(root, "models/props/crate.vmdl")
            self.assertEqual(chosen, body)
            self.assertEqual(len(matches), 2)

    def test_finds_by_stem_when_source_tree_layout_differs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "exported").mkdir()
            fbx = root / "exported/Crate.FBX"
            fbx.write_bytes(b"fbx")
            chosen, _ = find_model_source(root, "models/props/crate.vmdl")
            self.assertEqual(chosen, fbx)

    def test_auto_detects_studiomdl_in_css_sibling_bin_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game = root / "Counter-Strike Source" / "cstrike"
            compiler = root / "Counter-Strike Source" / "bin" / "studiomdl.exe"
            game.mkdir(parents=True)
            compiler.parent.mkdir(parents=True)
            compiler.write_bytes(b"exe")
            self.assertEqual(resolve_studiomdl_executable("", game), str(compiler))

    def test_resolves_install_root_to_cstrike_gameinfo_directory(self):
        with TemporaryDirectory() as tmp:
            install = Path(tmp) / "Counter-Strike Source"
            game = install / "cstrike"
            game.mkdir(parents=True)
            (game / "gameinfo.txt").write_text('"GameInfo" {}', encoding="utf-8")
            self.assertEqual(resolve_game_directory(install), game)

    def test_prefers_configured_studiomdl_executable(self):
        with tempfile.TemporaryDirectory() as tmp:
            compiler = Path(tmp) / "custom" / "studiomdl.exe"
            compiler.parent.mkdir()
            compiler.write_bytes(b"exe")
            self.assertEqual(resolve_studiomdl_executable(compiler, ""), str(compiler))

    def test_qc_has_staticprop_and_collision_block(self):
        with tempfile.TemporaryDirectory() as tmp:
            qc = write_qc(Path(tmp) / "crate.qc", "crate_static", "crate.smd", True)
            text = qc.read_text(encoding="utf-8")
            self.assertIn('$modelname "s2_import/crate_static.mdl"', text)
            self.assertIn("$staticprop", text)
            self.assertIn('$cdmaterials "s2_import"', text)
            self.assertIn('$collisionmodel "crate.smd"', text)


    def test_compile_qc_recovers_models_written_under_duplicated_models_directory(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            game = root / "cstrike"
            game.mkdir(parents=True)
            (game / "gameinfo.txt").write_text('"GameInfo" {}', encoding="utf-8")
            compiler = root / "studiomdl.exe"
            qc = root / "converted" / "models" / "s2_import" / "crate_static.qc"
            output = root / "converted"
            compiler.write_bytes(b"exe")
            qc.parent.mkdir(parents=True)
            qc.write_text('$modelname "models/s2_import/crate_static.mdl"\\n', encoding="utf-8")
            compiled = game / "models" / "models" / "s2_import"
            compiled.mkdir(parents=True)
            for suffix in (".mdl", ".vvd", ".dx90.vtx"):
                (compiled / f"crate_static{suffix}").write_bytes(b"compiled")

            with unittest.mock.patch(
                "s2css.model_pipeline._run_logged_process",
                return_value=(unittest.mock.Mock(returncode=0), "compiler completed"),
            ):
                result = compile_qc(compiler, game, qc, output)

            staged = output / "models" / "s2_import"
            self.assertTrue((staged / "crate_static.mdl").is_file())
            self.assertTrue((staged / "crate_static.vvd").is_file())
            self.assertTrue((staged / "crate_static.dx90.vtx").is_file())
            self.assertEqual(Path(result["compiler_model_file"]), compiled / "crate_static.mdl")
            self.assertEqual(Path(result["model_file"]), staged / "crate_static.mdl")


    def test_small_open_fragment_is_not_auto_promoted_to_model(self):
        vertices = [[0, 0, 0], [8, 0, 0], [0, 8, 0]]
        faces = [[0, 1, 2]]
        validation = {"valid": False, "issues": ["3 boundary edge(s): mesh is open"]}
        result = _model_conversion_qualification(vertices, faces, validation)
        self.assertFalse(result["eligible"])
        self.assertEqual(result["policy"], "substantial-or-large-complex-geometry-v1")

    def test_large_open_surface_remains_eligible_for_model_conversion(self):
        vertices = [[0, 0, 0], [512, 0, 0], [512, 512, 0], [0, 512, 0]]
        faces = [[0, 1, 2], [0, 2, 3]]
        validation = {"valid": False, "issues": ["4 boundary edge(s): mesh is open"]}
        result = _model_conversion_qualification(vertices, faces, validation)
        self.assertTrue(result["eligible"])
        self.assertIn("large open surface", result["reasons"])

    def test_substantial_nonconvex_mesh_remains_eligible(self):
        vertices = [[i, 0, 0] for i in range(12)]
        faces = [[i, (i + 1) % 12, (i + 2) % 12] for i in range(8)]
        validation = {"valid": False, "issues": ["face 0: mesh crosses its face plane (not convex)"]}
        result = _model_conversion_qualification(vertices, faces, validation)
        self.assertTrue(result["eligible"])

    def test_builds_entity_only_for_compiled_model_with_unit_scale(self):
        rows = [{
            "source_model": "models/props/crate.vmdl",
            "source_entity_class": "prop_static",
            "element_index": 10,
            "origin": [1, 2, 3],
            "angles": [0, 90, 0],
            "scales": [1, 1, 1],
            "skin": "1",
        }]
        compiled = {"models/props/crate.vmdl": {"static": "models/s2_import/crate_static.mdl"}}
        warnings = []
        entities = build_prop_entities(rows, compiled, warnings)
        self.assertEqual(len(entities), 1)
        self.assertEqual(entities[0]["origin"], "1 2 3")
        self.assertEqual(entities[0]["skin"], "1")
        self.assertEqual(entities[0]["model"], "models/s2_import/crate_static.mdl")

    def test_extracts_smd_triangle_material_names(self):
        with TemporaryDirectory() as tmp:
            smd = Path(tmp) / "model.smd"
            smd.write_text(
                "version 1\ntriangles\nmodels/coral\n"
                "0 0 0 0 0 0 0 0 0\n0 0 0 0 0 0 0 0 0\n"
                "0 0 0 0 0 0 0 0 0\nend\n",
                encoding="utf-8",
            )
            self.assertEqual(extract_smd_material_names(smd), ["models/coral"])

    def test_normalizes_binary_seqids_header_without_changing_payload(self):
        payload = b"binary-data"
        header = b"<!-- dmx encoding binary_seqids 9 format model 22 -->"
        source = header + bytes([10, 0]) + payload
        normalized = blender_compatible_dmx_bytes(source)
        self.assertIn(b"dmx encoding binary 9 format model 22", normalized)
        self.assertTrue(normalized.endswith(payload))
        self.assertEqual(source.split(bytes([0]), 1)[1], payload)

    def test_leaves_regular_binary_dmx_unchanged(self):
        source = b"<!-- dmx encoding binary 9 format model 22 -->" + bytes([10, 0]) + b"payload"
        self.assertIs(blender_compatible_dmx_bytes(source), source)

    def test_normalizes_vmat_paths_in_smd_triangle_materials(self):
        with TemporaryDirectory() as tmp:
            smd = Path(tmp) / "model.smd"
            smd.write_text(
                "version 1\ntriangles\nmaterials/models/coral.vmat\n"
                "0 0 0 0 0 0 0 0 0\n0 0 0 0 0 0 0 0 0\n"
                "0 0 0 0 0 0 0 0 0\nend\n",
                encoding="utf-8",
            )
            changes = normalize_smd_material_paths(smd)
            self.assertEqual(changes[0]["smd_material"], "models/coral")
            self.assertIn("models/coral", smd.read_text(encoding="utf-8"))

    def test_preserves_model_prop_targetname_and_io(self):
        rows = [{
            "source_model": "models/props/crate.vmdl",
            "source_entity_class": "prop_static",
            "element_index": 10,
            "origin": [1, 2, 3], "angles": [0, 0, 0], "scales": [1, 1, 1],
            "targetname": "crate_target", "rendercolor": [255, 128, 0], "disableshadows": True, "solid": 0, "materialoverride": "materials/models/props/alt.vmat",
            "entity_properties": {
                "classname": "prop_static", "targetname": "crate_target",
                "connections": [{"output": "OnBreak", "target": "relay_a", "input": "Trigger"}],
            },
        }]
        compiled = {"models/props/crate.vmdl": {"static": "models/s2_import/crate_static.mdl"}}
        entities = build_prop_entities(rows, compiled, [])
        self.assertEqual(entities[0]["targetname"], "crate_target")
        self.assertEqual(entities[0]["rendercolor"], "255 128 0")
        self.assertEqual(entities[0]["disableshadows"], "1")
        self.assertEqual(entities[0]["solid"], "0")
        self.assertEqual(entities[0]["materialoverride"], "s2_import/models/props/alt")
        self.assertEqual(entities[0]["__connections__"][0]["output"], "OnBreak")

    def test_dynamic_override_uses_dynamic_model_variant(self):
        rows = [{
            "source_model": "models/props/crate.vmdl",
            "source_entity_class": "prop_dynamic_override",
            "origin": [0, 0, 0], "angles": [0, 0, 0], "scales": [1, 1, 1],
        }]
        compiled = {"models/props/crate.vmdl": {"dynamic": "models/s2_import/crate_dynamic.mdl"}}
        entities = build_prop_entities(rows, compiled, [])
        self.assertEqual(entities[0]["classname"], "prop_dynamic_override")
        self.assertEqual(entities[0]["model"], "models/s2_import/crate_dynamic.mdl")

    def test_non_unit_scale_requires_matching_baked_model_variant(self):
        rows = [{
            "source_model": "models/props/crate.vmdl",
            "source_entity_class": "prop_static",
            "origin": [1, 2, 3], "angles": [0, 0, 0], "scales": [2, 2, 2],
        }]
        compiled = {"models/props/crate.vmdl": {"static": "models/s2_import/crate_static.mdl"}}
        warnings = []
        self.assertEqual(build_prop_entities(rows, compiled, warnings), [])
        self.assertTrue(any("no compiled model variant exists for scale" in warning for warning in warnings))

    def test_invalid_instance_scale_is_reported_without_crashing_inventory(self):
        with TemporaryDirectory() as tmp:
            result = process_model_instances(tmp, [{
                "source_model": "models/props/missing.vmdl",
                "source_entity_class": "prop_static",
                "element_index": 77,
                "scales": ["not-a-number", 1, 1],
            }], Path(tmp) / "out", toolchain={})
            self.assertTrue(any("non-numeric value" in warning for warning in result["warnings"]))
            self.assertEqual(len(result["models"]), 1)



    def test_blender_executable_is_detected_from_environment(self):
        with TemporaryDirectory() as tmp:
            blender = Path(tmp) / "blender.exe"
            blender.write_bytes(b"test executable")
            with unittest.mock.patch.dict("os.environ", {"BLENDER_EXECUTABLE": str(blender)}):
                self.assertEqual(resolve_blender_executable(), str(blender.resolve()))

    def test_explicit_blender_path_takes_precedence(self):
        with TemporaryDirectory() as tmp:
            blender = Path(tmp) / "blender.exe"
            blender.write_bytes(b"test executable")
            self.assertEqual(resolve_blender_executable(blender), str(blender.resolve()))


    def test_negative_scale_reverses_smd_triangle_winding(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source.smd"
            target = root / "mirrored.smd"
            source.write_text(
                "version 1\ntriangles\nmaterial.vmt\n"
                "0 0 0 0 0 1 0 0 0 1\n"
                "0 1 0 0 0 1 1 0 0 1\n"
                "0 0 1 0 0 1 0 1 0 1\nend\n",
                encoding="utf-8",
            )
            scale_smd_geometry(source, target, (-1.0, 1.0, 1.0))
            rows = target.read_text(encoding="utf-8").splitlines()
            self.assertEqual(rows[3].split()[1:4], ["0", "0", "0"])
            self.assertEqual(rows[4].split()[1:4], ["0", "1", "0"])
            self.assertEqual(rows[5].split()[1:4], ["-1", "0", "0"])

if __name__ == "__main__":
    unittest.main()
