"""Read the static InteriorShape mesh of a Tribes 1 mission in world XYZ."""

from collections import Counter
from functools import lru_cache
import re
import struct
from threading import Lock

import numpy as np

if __package__:
    from .ted_heightmap import chunk
else:
    from ted_heightmap import chunk


def volume_files(path):
    """Read interior assets from the PVOL directory (Core/code/volstrm.cpp)."""
    data = path.read_bytes()
    magic, offset = struct.unpack_from("<4sI", data)
    if magic != b"PVOL":
        raise ValueError(f"{path}: expected PVOL")
    names, offset = chunk(data, offset, b"vols")
    entries, _ = chunk(data, offset, b"voli")
    for index, start, size, compression in struct.iter_unpack("<4xIIIB", entries):
        if index == 0xffffffff:
            continue
        name = names[index:names.index(0, index)].decode("latin1").lower()
        if name.endswith((".dis", ".dig")):
            entry, _ = chunk(data, start, b"VBLK")
            if compression or len(entry) != size:
                raise ValueError(f"{path}: unsupported volume entry {name}")
            yield name, entry


def geometry_name(data):
    """ITRShape::read. State zero's first LOD is the most detailed."""
    shape, _ = chunk(data, 0, b"ITRs")
    version, states, _, first_lod, count = struct.unpack_from("<5I", shape)
    if version != 3 or not states or not count:
        raise ValueError("invalid ITRShape v3")
    pos = 8 + states * 12
    lods, = struct.unpack_from("<I", shape, pos)
    offset, = struct.unpack_from("<I", shape, pos + 8 + first_lod * 16)
    pos += 4 + lods * 16
    for _ in range(2):  # LOD light states, then light state names
        length, = struct.unpack_from("<I", shape, pos)
        pos += 4 + length * 4
    length, = struct.unpack_from("<I", shape, pos)
    names = shape[pos + 4:pos + 4 + length]
    return names[offset:names.index(0, offset)].decode("latin1").lower()


@lru_cache(maxsize=None)
def geometry(data):
    """ITRGeometry::read and ITRInstance::getPolys, including box-face jitter."""
    blob, _ = chunk(data, 0, b"PERS")
    if not blob.startswith(b"\x0b\0ITRGeometry\0\x07\0\0\0"):
        raise ValueError("expected ITRGeometry v7")
    bounds = np.frombuffer(blob, "<f4", 6, 26).reshape(2, 3)
    ns, nodes, solid, empty, bits, nv, n3, n2, planes = struct.unpack_from("<9I", blob, 50)
    start = 86 + ns * 20 + nodes * 8 + solid * 12 + empty * 44 + bits
    if start + 4 * nv + 12 * n3 + 8 * n2 + 16 * planes + 8 != len(blob):
        raise ValueError("inconsistent ITRGeometry array sizes")
    indices = np.frombuffer(blob, "<u2", 2 * nv, start)[::2]
    xyz = np.frombuffer(blob, "<f4", 3 * n3, start + 4 * nv).reshape(-1, 3).copy()
    xyz[xyz == bounds[0]] -= 0.0125
    xyz[xyz == bounds[1]] += 0.0125

    # Surfaces are convex polygon fans with shared point indices. Link and
    # null-material surfaces are BSP helpers, excluded by getPolys.
    faces = []
    for i in range(ns):
        flags, material, first, count = struct.unpack_from("<BB6xI4xB", blob, 86 + 20 * i)
        if flags & 1 or material == 255:
            continue
        if first + count > nv or count < 3:
            raise ValueError("invalid surface vertex range")
        poly = indices[first:first + count]
        faces.extend((poly[0], poly[j], poly[j + 1]) for j in range(1, count - 1))
    faces = np.asarray(faces, dtype=np.int32).reshape(-1, 3)
    a, b, c = xyz[faces].transpose(1, 0, 2)
    faces = faces[np.any(np.cross(b - a, c - a), axis=1)]
    used, remap = np.unique(faces, return_inverse=True)
    return xyz[used], remap.reshape(-1, 3).astype(np.int32)


def rotation(angles):
    """Row-vector matrix from darkstar/Ml/Code/m_matf.asm, m_RMat3F_set."""
    sx, sy, sz = np.sin(angles)
    cx, cy, cz = np.cos(angles)
    return np.array([
        [cy*cz - sy*sz*sx, cy*sz + sy*cz*sx, -cx*sy],
        [-cx*sz, cx*cz, sx],
        [sy*cz + cy*sz*sx, sy*sz - cy*cz*sx, cx*cy],
    ], dtype=np.float32)


def objects(text, kind):
    pattern = rf'(?ims)^[ \t]*instant\s+{kind}\b[^\r\n]*?\{{(.*?)^[ \t]*\}};'
    for body in re.findall(pattern, text):
        yield {k.lower(): v for k, v in re.findall(r'(\w+)\s*=\s*"([^"]*)"', body)}


class Assets:
    def __init__(self, directories):
        self.paths = {}
        self.loaded = {}
        self.lock = Lock()
        for folder in directories:
            for path in folder.iterdir():
                if path.suffix.lower() == ".vol" and path.is_file():
                    self.paths.setdefault(path.name.lower(), path)

    def load(self, path):
        with self.lock:
            if path not in self.loaded:
                try:
                    self.loaded[path] = dict(volume_files(path)), None
                except (ValueError, struct.error) as exc:
                    # A broken lighting volume can still have all its unlit base shapes.
                    self.loaded[path] = {}, str(exc)
            return self.loaded[path]

    def mesh(self, mission):
        text = mission.read_text(encoding="latin1")
        resources = {}
        issues = {}
        for volume in objects(text, "SimVolume"):
            name = volume["filename"].replace("\\", "/").split("/")[-1].lower()
            if not name.endswith(".vol"):
                continue
            if name not in self.paths:
                issues[name] = "missing volume"
                continue
            path = self.paths[name]
            files, error = self.load(path)
            if error:
                issues[name] = error
            for key, value in files.items():
                resources[key] = (path, value)

        sources = set()
        missing = Counter()
        vertices, faces = [], []
        total = 0
        size = 0
        for obj in objects(text, "InteriorShape"):
            total += 1
            name = obj["filename"].lower()
            # InteriorShape::getBaseFilename removes the mission lighting suffix.
            base = re.sub(r"\.\d+\.dis$", ".dis", name)
            shape = resources.get(name) or resources.get(base)
            if not shape:
                missing[name] += 1
                continue
            dig = geometry_name(shape[1])
            if dig not in resources:
                missing[dig] += 1
                continue
            path, data = resources[dig]
            sources.update((str(shape[0]), str(path)))
            points, triangles = geometry(data)
            if not len(triangles):
                raise ValueError(f"{mission}: no material surfaces for {name}")
            angles = np.array(obj["rotation"].split(), dtype=np.float32)
            position = np.array(obj["position"].split(), dtype=np.float32)
            vertices.append(points @ rotation(angles) + position)
            faces.append(triangles + size)
            size += len(points)
        info = dict(mission=str(mission), instances=total, merged=len(vertices),
                    missing=dict(missing), sources=sorted(sources), volume_issues=issues)
        if not vertices:
            raise ValueError(f"{mission}: no interior geometry, {missing}")
        return np.concatenate(vertices), np.concatenate(faces), info
