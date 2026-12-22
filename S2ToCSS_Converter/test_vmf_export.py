import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from s2css.vmf_export import MeshExportError, export_decoded_mesh, validate_convex_brush
from s2css.vmap_export import _weld_mesh_topology, _model_conversion_qualification


CUBE = {
    "origin": [100, 200, 300],
    "angles": [0, 0, 0],
    "scales": [1, 1, 1],
    "positions_local": [
        [-1, -1, 1], [1, -1, 1], [-1, 1, 1], [1, 1, -1],
        [-1, 1, -1], [1, 1, 1], [1, -1, -1], [-1, -1, -1],
    ],
    "face_loops": [
        [0, 1, 5, 2], [4, 3, 6, 7], [4, 7, 0, 2],
        [5, 1, 6, 3], [3, 4, 2, 5], [1, 0, 7, 6],
    ],
}


class VmfExportTests(unittest.TestCase):
    def test_closed_cube_exports_world_brush(self):
        with TemporaryDirectory() as tmp:
            output = Path(tmp) / "cube.vmf"
            report = export_decoded_mesh(CUBE, output)
            vmf = output.read_text(encoding="utf-8")
            self.assertTrue(report["valid"])
            self.assertEqual(report["vertex_count"], 8)
            self.assertEqual(report["face_count"], 6)
            self.assertIn('"classname" "worldspawn"', vmf)
            self.assertIn('"plane" "(99 201 301)', vmf)
            self.assertEqual(vmf.count('  side\n  {'), 6)
            self.assertLess(vmf.index('world\n{'), vmf.index(' solid\n {'))
            self.assertTrue(vmf.rstrip().endswith("}"))

    def test_welds_duplicate_vertex_records_into_closed_cube(self):
        # Source 2 sometimes stores each face with independent vertex indices.
        # The coordinates still describe a watertight cube and should qualify
        # for a brush rather than being sent through the model pipeline.
        vertices = []
        faces = []
        for source_face in CUBE["face_loops"]:
            face = []
            for vertex_index in source_face:
                face.append(len(vertices))
                vertices.append(CUBE["positions_local"][vertex_index])
            faces.append(face)

        welded, canonical_faces, source_faces, repair = _weld_mesh_topology(vertices, faces)
        report = validate_convex_brush(welded, canonical_faces)
        self.assertTrue(report["valid"], report["issues"])
        self.assertEqual(len(welded), 8)
        self.assertEqual(len(canonical_faces), 6)
        self.assertEqual(source_faces, list(range(6)))
        self.assertEqual(repair["welded_vertex_count"], 16)

    def test_open_mesh_is_rejected(self):
        with self.assertRaises(MeshExportError):
            export_decoded_mesh({
                "positions_local": [[0,0,0],[1,0,0],[0,1,0]],
                "face_loops": [[0,1,2]],
            }, Path("unused.vmf"))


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

    def test_bad_vertex_index_is_rejected(self):
        with self.assertRaises(MeshExportError):
            export_decoded_mesh({
                "positions_local": [[0,0,0],[1,0,0],[0,1,0]],
                "face_loops": [[0,1,8]],
            }, Path("unused.vmf"))

    def test_transform_origin_is_applied(self):
        with TemporaryDirectory() as tmp:
            output = Path(tmp) / "cube.vmf"
            export_decoded_mesh(CUBE, output)
            vmf = output.read_text(encoding="utf-8")
            self.assertIn("(99 199 301)", vmf)


if __name__ == "__main__":
    unittest.main()
