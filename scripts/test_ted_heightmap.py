"""Run from the repository root with python -m unittest scripts.test_ted_heightmap."""

import io
import struct
import tempfile
import unittest
from pathlib import Path

from scripts.ted_heightmap import decompress, heightmap


def sample_volume():
    """A two-square grid with distinct far edges, repeated three times each way."""
    # LZHWStream output for nine little-endian floats, in the order tested below.
    compressed = bytes.fromhex("c662fb1330e1ce736fbdd3997df68c018672e3c0e597003c1b20350b9000")
    grid = struct.pack("<IIIII40xIII36xIII", 1, 0, 1, 2, 3, 3, 3, 0, 1, 0, 0)
    block = struct.pack("<I16sii2fIII", 5, b"block-0", 2, -1, -3.5, 9, 2, 2, 36)
    block += compressed + struct.pack("<I", 8)  # start of material map

    def chunk(tag, data):
        return struct.pack("<4sI", tag, len(data)) + data

    dtf = chunk(b"GFIL", grid)
    dtb = chunk(b"GBLK", block)
    body = chunk(b"VBLK", dtf) + chunk(b"VBLK", dtb)
    entries = struct.pack("<4xIIIB", 0, 8, len(dtf), 0)
    entries += struct.pack("<4xIIIB", 6, 16 + len(dtf), len(dtb), 0)
    directory = chunk(b"vols", b"a.dtf\0a#0.dtb\0") + chunk(b"voli", entries)
    return struct.pack("<4sI", b"PVOL", 8 + len(body)) + body + directory


class TerrainTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "renamed.ted"
        self.path.write_bytes(sample_volume())

    def test_vertices_and_default_placement(self):
        data = heightmap(self.path)
        self.assertEqual(data["square_size"], 8)
        self.assertEqual(data["tiles"], [3, 3])
        self.assertEqual(data["origin"], [-24, -24, 0])
        self.assertIsNone(data["origin_mission"])
        self.assertEqual(data["heights"], [(-3.5, 9, 7.25), (2, 1, 2), (5, 6, 6.125)])

    def test_matching_mission_translation(self):
        self.path.with_suffix(".mis").write_text(
            'instant SimTerrain "Terrain" {\n'
            '    tedFileName = "A.dtf";\n'
            '    position = "-14 32 1.5";\n'
            '};\n'
        )
        data = heightmap(self.path)
        self.assertEqual(data["origin_mission"], "renamed.mis")
        self.assertEqual(data["origin"], [-14, 32, 1.5])
        self.assertEqual(data["heights"][0][0], -2)
        self.assertEqual(data["heights"][2][1], 7.5)

    def test_lzh_history_and_overlapping_copies(self):
        compressed = bytes.fromhex("c51df371401cd00000")
        self.assertEqual(decompress(io.BytesIO(compressed), 180), b" " * 60 + b"A" * 120)
        with self.assertRaises(ValueError):
            decompress(io.BytesIO(compressed[:-2]), 180)
