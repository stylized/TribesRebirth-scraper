"""Run with python -m unittest scripts.test_interior_voxels from the repo root."""

import struct
import unittest

import numpy as np

from scripts.interior_voxels import EXE, choose_resolution, corner_distances, dual_grid, normalized
from scripts.mission_interiors import geometry, geometry_name, rotation


def chunk(tag, data):
    return struct.pack("<4sI", tag, len(data)) + data


class InteriorTests(unittest.TestCase):
    def test_initial_state_lod(self):
        names = b"far.dig\0near.dig\0"
        state = struct.pack("<6I", 3, 1, 0, 0, 2, 2)
        lods = struct.pack("<8I", 200, 8, 0, 0, 0, 0, 0, 0)
        lighting = struct.pack("<3I", 0, 0, len(names))
        self.assertEqual(geometry_name(chunk(b"ITRs", state + lods + lighting + names)), "near.dig")

    def test_polygon_fan_and_bounds(self):
        header = struct.pack("<H12sIIf6f", 11, b"ITRGeometry", 7, 0, 1, 0, 0, -1, 1, 1, 1)
        counts = struct.pack("<9I", 3, 0, 0, 0, 0, 4, 4, 0, 0)
        surfaces = b"".join(struct.pack("<BB6xI4xB3x", flags, mat, 0, 4)
                            for flags, mat in [(0, 1), (1, 1), (0, 255)])
        indices = struct.pack("<8H", 0, 0, 1, 0, 2, 0, 3, 0)
        points = struct.pack("<12f", 0, 0, 0, 1, 0, 0, 1, 1, 0, 0, 1, 0)
        blob = header + counts + surfaces + indices + points + bytes(8)
        vertices, faces = geometry(chunk(b"PERS", blob))
        np.testing.assert_array_equal(faces, [[0, 1, 2], [0, 2, 3]])
        np.testing.assert_allclose(vertices[[0, 2]], [[-.0125, -.0125, 0], [1.0125, 1.0125, 0]])

    def test_world_placement_and_normalization(self):
        v = np.array([[1, 0, 0], [0, 2, 0], [0, 0, 1]], np.float32)
        world = v @ rotation([0, 0, np.pi / 2]) + np.array([4, -1, 2], np.float32)
        np.testing.assert_allclose(world, [[4, 0, 2], [2, -1, 2], [4, -1, 3]], atol=1e-6)
        p, center, scale = normalized(world)
        np.testing.assert_allclose((p - 0.5) / scale + center, world, atol=1e-6)
        self.assertTrue(np.all((p > 0) & (p < 1)))
        r = choose_resolution(p, np.array([[0, 1, 2]]), scale, .25, 1000000)
        self.assertEqual(r, 16)

    @unittest.skipUnless(EXE.exists(), "run scripts/build_ovoxel.py first")
    def test_horizontal_surface(self):
        points = np.array([[x, y, 0.4] for x, y in [(0, 0), (1, 0), (1, 1), (0, 1)]], np.float32)
        faces = np.array([[0, 1, 2], [0, 2, 3]], dtype=np.int32)
        grid = dual_grid(points, faces, 16)
        cells = grid["coord"]
        self.assertEqual(len(cells), 16 * 16)
        self.assertTrue(np.all(cells[:, 2] == 6))
        self.assertTrue(np.all(grid["vertices"][:, 2] == 102))
        self.assertEqual(np.count_nonzero(grid["intersected"] == 4), 15 * 15)
        udf = corner_distances(points, faces, cells, 16)
        np.testing.assert_allclose(udf[:, :4], 0.1, atol=1e-6)
        np.testing.assert_allclose(udf[:, 4:], 0.15, atol=1e-6)
