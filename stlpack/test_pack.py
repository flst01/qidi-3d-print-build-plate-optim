"""Run from this directory with python -m unittest. No slicer or CAD needed."""
import json
from pathlib import Path
import tempfile
import unittest
from zipfile import ZipFile

import numpy as np

from pack import inputs, prepare
from packing import orient, read_stl, yaw_matrix
import qidi


def brick(x, y, z):
    points = np.array([[0, 0, 0], [x, 0, 0], [x, y, 0], [0, y, 0],
                       [0, 0, z], [x, 0, z], [x, y, z], [0, y, z]], float)
    return points[[[0, 2, 1], [0, 3, 2], [4, 5, 6], [4, 6, 7],
                   [0, 1, 5], [0, 5, 4], [1, 2, 6], [1, 6, 5],
                   [2, 3, 7], [2, 7, 6], [3, 0, 4], [3, 4, 7]]]


class Packing(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.mesh = brick(30, 20, 4)
        self.path = self.root / "block.STL"
        with self.path.open("w") as out:
            print("solid block", file=out)
            for tri in self.mesh:
                print("facet normal 0 0 0\nouter loop", file=out)
                for vertex in tri:
                    print("vertex", *vertex, file=out)
                print("endloop\nendfacet", file=out)
            print("endsolid block", file=out)
        self.job = json.loads(Path(__file__).with_name("plus5.json").read_text())

    def test_formats_and_duplicates(self):
        binary = self.root / "part.stl"
        with binary.open("wb") as stream:
            stream.write(b"solid".ljust(80) + len(self.mesh).to_bytes(4, "little"))
            for tri in self.mesh:
                stream.write(bytes(12) + tri.astype("<f4").tobytes() + bytes(2))
        np.testing.assert_equal(read_stl(binary), read_stl(self.path))
        plates = prepare(inputs([self.root, binary]), self.job)
        self.assertEqual({p.part.name for p in plates[0]}, {"block", "part", "part-2"})

    def test_oblique_and_up_override(self):
        tilted = self.mesh @ yaw_matrix(23)[:, [2, 1, 0]] @ yaw_matrix(31) + [50, -20, 100]
        p = orient("tilted", tilted, "auto", (31, 21, 5))
        self.assertAlmostEqual(p.height, 4)
        np.testing.assert_allclose(p.options[0][:2], [30, 20], atol=.001)
        self.job["up"]["block.STL"] = "x"
        self.assertAlmostEqual(prepare([self.path], self.job)[0][0].part.height, 30)

    def test_low_support_face(self):
        # Wide flange must face down even if imported upside down.
        mesh = np.concatenate([brick(30, 30, 2), brick(5, 5, 10) + [12, 12, 2]])
        mesh[:, :, 1:] *= -1
        self.assertEqual(orient("flange", mesh, "auto", (40, 40, 40)).up, (0, 0, -1))

    def test_rotation_exact_fit_and_overflow(self):
        # 2 x 20 with a 2 mm gap, 1 mm margin on each side.
        self.job.update(bed=[44, 32, 4], margin=1, gap=2)
        plates = prepare([self.path] * 5, self.job)
        self.assertEqual(list(map(len, plates)), [2, 2, 1])
        self.assertEqual(plates[0][0].yaw, 90)
        for plate in plates:
            for p in plate:
                self.assertAlmostEqual(p.triangles()[:, :, 2].min(), 0)
        qidi.write_layout(self.root / "layout.3mf", plates, self.job["bed"])
        with ZipFile(self.root / "layout.3mf") as archive:
            self.assertIsNone(archive.testzip())
            self.assertEqual(archive.read("Metadata/model_settings.config").count(b"<model_instance>"), 5)

    def test_diagonal_and_oversize(self):
        p = orient("bar", brick(36, 2, 1), "z", (30, 30, 5))
        self.assertTrue(all(yaw % 90 for _, _, yaw in p.options))
        with self.assertRaises(ValueError):
            orient("bar", self.mesh, "auto", (20, 10, 3))

    def test_brim_and_invalid_inputs(self):
        self.job["settings"].update(brim_type="outer_only", brim_width="5")
        prepare([self.path], self.job)
        self.assertGreater(self.job["gap"], 10)
        self.job["gap"] = -1
        with self.assertRaises(ValueError):
            prepare([self.path], self.job)
        self.path.write_bytes(b"truncated")
        with self.assertRaises(ValueError):
            read_stl(self.path)

    def test_finalize_settings_repairs_qidi_metadata(self):
        job = self.job
        job["settings"].update(
            layer_height="0.1", initial_layer_print_height="0.1",
            sparse_infill_density="100%", skin_infill_density="100%",
            skeleton_infill_density="100%", sparse_infill_pattern="concentric",
            wall_loops="3", wall_sequence="inner-outer-inner wall")
        project = {
            "layer_height": "0.2", "different_settings_to_system": ["", "", ""],
            "machine_start_gcode": "; LAYER_HEIGHT: 0.2\nG1 Z0.6",
        }
        plate = {"bbox_objects": [{"name": "block", "layer_height": 0.2}]}
        path = self.root / "project.3mf"
        with ZipFile(path, "w") as archive:
            archive.writestr("Metadata/project_settings.config", json.dumps(project))
            archive.writestr("Metadata/plate_1.json", json.dumps(plate))
        qidi.finalize_settings(path, job)
        with ZipFile(path) as archive:
            saved = json.loads(archive.read("Metadata/project_settings.config"))
            saved_plate = json.loads(archive.read("Metadata/plate_1.json"))
        self.assertEqual(saved["layer_height"], "0.1")
        self.assertEqual(saved["initial_layer_print_height"], "0.1")
        self.assertEqual(saved["skin_infill_density"], "100%")
        self.assertEqual(saved["skeleton_infill_density"], "100%")
        self.assertEqual(set(saved["different_settings_to_system"][0].split(";")),
                         set(job["settings"]))
        self.assertEqual(saved_plate["bbox_objects"][0]["layer_height"], 0.1)
        self.assertIn("; LAYER_HEIGHT: 0.1", saved["machine_start_gcode"])

    def test_verify_rejects_moved_object(self):
        plates = prepare([self.path], self.job)
        job = self.job
        config = dict(job["settings"], printer_settings_id=job["machine"],
                      print_settings_id=job["process"], filament_settings_id=[job["filament"]],
                      print_sequence="by layer")
        with ZipFile(self.root / "project.3mf", "w") as project:
            project.writestr("Metadata/project_settings.config", json.dumps(config))
            project.writestr("Metadata/plate_1.gcode", "; test")
        obj = dict(name="block", bbox=dict(x=0, y=0, z=0, width=30, depth=20, height=4))
        result = dict(return_code=0, sliced_plates=[dict(id=1, objects=[obj])])
        (self.root / "result.json").write_text(json.dumps(result))
        with self.assertRaisesRegex(ValueError, "moved"):
            qidi.verify(self.root, job, plates)


if __name__ == "__main__":
    unittest.main()
