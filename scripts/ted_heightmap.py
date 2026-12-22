#!/usr/bin/env python3
"""Dump Tribes 1 terrain vertices from .ted volumes to terrain/<stem>.json.

    python scripts/ted_heightmap.py path/to/base/missions
    python scripts/ted_heightmap.py path/to/Raindance.ted -o output

heights[y][x] is world Z, including the far edges of one repeating block.
origin is the SimTerrain position of the first block in the whole grid.
Advance square_size world units per vertex along +X or +Y. Adjacent blocks
start (row length - 1) squares apart, and tiles gives their count in X, Y.
If origin_mission is null the grid uses the mission editor's centered default.
"""

import argparse
import io
import json
import re
import struct
import sys
from bisect import bisect_left, bisect_right
from pathlib import Path


# darkstar/Core/code/{lzhuff,lzhrstrm}.cpp. The adaptive Huffman alphabet
# consists of 256 literal bytes and match lengths 3..60.
WINDOW = 4096
SYMBOLS = 256 + 58
NODES = SYMBOLS * 2 - 1
ROOT = NODES - 1
BITS = [tuple((byte >> shift) & 1 for shift in reversed(range(8))) for byte in range(256)]


def bitstream(stream):
    while byte := stream.read(1):
        yield from BITS[byte[0]]
    raise ValueError("truncated LZH stream")


def distance(bits):
    # Canonical code for the upper six bits, then six unencoded bits.
    code = next(bits) * 4 + next(bits) * 2 + next(bits)
    base = 0
    for count in (1, 3, 8, 12, 24, 16):  # number of codes of length 3..8
        if code < count:
            break
        base += count
        code = (code - count) * 2 + next(bits)
    value = base + code
    for _ in range(6):
        value = value * 2 + next(bits)
    return value + 1


def build_tree(freq, child):
    """Build from frequency-sorted leaves. Siblings occupy adjacent slots."""
    for left in range(0, ROOT, 2):
        weight = freq[left] + freq[left + 1]
        index = bisect_right(freq, weight)
        freq.insert(index, weight)
        child.insert(index, left)

    parent = [0] * (NODES + SYMBOLS)
    for node, left in enumerate(child):
        parent[left] = node
        if left < NODES:
            parent[left + 1] = node
    return parent


def decompress(stream, size):
    bits = bitstream(stream)
    freq = [1] * SYMBOLS
    child = list(range(NODES, NODES + SYMBOLS))
    parent = build_tree(freq, child)
    # Keep the output itself as the sliding window, seeded with spaces.
    output = bytearray(b" " * WINDOW)
    while len(output) < WINDOW + size:
        leaf = child[ROOT]
        while leaf < NODES:
            leaf = child[leaf + next(bits)]

        if freq[ROOT] == 0x8000:
            # LZHuffman::reconst halves leaf counts, preserving tie order.
            freq = [(f + 1) // 2 for f, c in zip(freq, child) if c >= NODES]
            child = [c for c in child if c >= NODES]
            parent = build_tree(freq, child)

        # Increment each ancestor, swapping subtrees to keep counts sorted.
        node = parent[leaf]
        while node != ROOT:
            weight = freq[node] + 1
            if weight > freq[node + 1]:
                other = bisect_left(freq, weight, node + 1) - 1
                a, b = child[node], child[other]
                child[node], child[other] = b, a
                parent[a], parent[b] = other, node
                if a < NODES:
                    parent[a + 1] = other
                if b < NODES:
                    parent[b + 1] = node
                node = other
            freq[node] = weight
            node = parent[node]
        freq[ROOT] += 1

        symbol = leaf - NODES
        if symbol < 256:
            output.append(symbol)
        else:
            offset = distance(bits)
            for _ in range(symbol - 256 + 3):  # matches can overlap
                output.append(output[-offset])

    # LZHuffman::flush appends a zero byte after the last padded byte.
    if len(output) != WINDOW + size or stream.read(1) != b"\0":
        raise ValueError("invalid LZH block ending")
    return output[WINDOW:]


def chunk(data, pos, tag):
    kind, size = struct.unpack_from("<4sI", data, pos)
    mask = 3 if size & 0x80000000 else 1  # DWORD or WORD alignment
    end = pos + 8 + (size & 0x7fffffff)
    if kind != tag or end > len(data):
        raise ValueError(f"missing or truncated {tag!r} at offset {pos}")
    return data[pos + 8:end], (end + mask) & ~mask


def grid_chunks(data):
    """Use the PVOL directory, since internal filenames can differ from the .ted."""
    tag, pos = struct.unpack_from("<4sI", data)
    if tag != b"PVOL":
        raise ValueError("expected a PVOL terrain volume")
    names, pos = chunk(data, pos, b"vols")
    entries, _ = chunk(data, pos, b"voli")
    grid = {}
    for name_pos, offset, size, compression in struct.iter_unpack("<4xIIIB", entries):
        end = names.index(b"\0", name_pos)
        name = names[name_pos:end].decode("latin1")
        tag = {".dtf": b"GFIL", ".dtb": b"GBLK"}.get(name[-4:].lower())
        if tag is None:
            continue
        block, _ = chunk(data, offset, b"VBLK")
        if compression or len(block) != size or tag in grid:
            raise ValueError("expected one uncompressed grid file and one grid block")
        payload, _ = chunk(block, 0, tag)
        grid[tag] = name, payload
    if len(grid) != 2:
        raise ValueError("missing grid file or grid block")
    grid_name, grid_file = grid[b"GFIL"]
    return grid_name, grid_file, grid[b"GBLK"][1]


def terrain_origin(path, grid_name, centered):
    """Use the matching SimTerrain, falling back to newMission.cs placement."""
    mission = path.with_suffix(".mis")
    if mission.is_file():
        text = mission.read_text(encoding="latin1")
        for body in re.findall(r"(?ims)^\s*instant\s+SimTerrain\b.*?\{(.*?)^\s*};", text):
            fields = {k.lower(): v for k, v in re.findall(r'(\w+)\s*=\s*"([^"]*)"', body)}
            name = fields.get("tedfilename", "").replace("\\", "/").split("/")[-1]
            if name.lower() != grid_name.lower():
                continue
            if any(map(float, fields.get("rotation", "0 0 0").split())):
                raise ValueError("rotated terrain is unsupported")
            x, y, z = map(float, fields.get("position", "0 0 0").split())
            return [x, y, z], mission.name
    return centered, None


def read_grid(grid):
    # GridFile::read follows the material name with lastBlockId, detailCount,
    # scale, bounds, origin, height range, size, pattern and row-major IDs.
    version, name_size = struct.unpack_from("<II", grid)
    params = struct.Struct("<4xII40xIII")
    detail, scale, nx, ny, pattern = params.unpack_from(grid, 8 + name_size)
    start = 8 + name_size + params.size
    ids = grid[start:start + nx * ny * 4]
    if version != 1 or pattern != 0 or not nx or not ny:
        raise ValueError("expected a repeating GridFile v1")
    if len(ids) != nx * ny * 4 or any(ids):
        raise ValueError("expected a GridFile v1 with block 0 repeated throughout")
    if not 1 <= detail <= 10 or scale > 30:
        raise ValueError("invalid terrain detail or scale")
    return detail, 1 << scale, nx, ny


def read_heights(block, detail):
    # GridBlock::read stores (width+1)*(height+1) floats before materials.
    header = struct.Struct("<I16xI4x2fIII")
    version, levels, low, high, width, height, size = header.unpack_from(block)
    if version not in (4, 5) or levels != detail:
        raise ValueError("unsupported or inconsistent GridBlock")
    if width != height or width != 1 << (detail - 1):
        raise ValueError("invalid grid block dimensions")
    if size != 4 * (width + 1) * (height + 1):
        raise ValueError("invalid height buffer size")
    stream = io.BytesIO(block[header.size:])
    raw = decompress(stream, size)
    if stream.read(4) != struct.pack("<I", width * height * 2):
        raise ValueError("missing material map after heights")
    rows = list(struct.iter_unpack(f"<{width + 1}f", raw))
    if min(map(min, rows)) != low or max(map(max, rows)) != high:
        raise ValueError("heights disagree with GridBlock range")
    return rows


def heightmap(path):
    grid_name, grid, block = grid_chunks(path.read_bytes())
    detail, spacing, nx, ny = read_grid(grid)
    rows = read_heights(block, detail)
    # GridCollision::GetHeight uses these floats directly, even below zero.
    block_size = (len(rows) - 1) * spacing
    centered = [-nx * block_size / 2, -ny * block_size / 2, 0]
    origin, mission = terrain_origin(path, grid_name, centered)
    if origin[2]:
        rows = [[z + origin[2] for z in row] for row in rows]
    return {
        "origin": origin,
        "origin_mission": mission,
        "square_size": spacing,
        "tiles": [nx, ny],
        "heights": rows,
    }


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("source", type=Path, help=".ted file or directory of .ted files")
    parser.add_argument("-o", "--output", type=Path, help="default is terrain beside inputs")
    args = parser.parse_args()
    if args.source.is_dir():
        paths = sorted(p for p in args.source.iterdir() if p.suffix.lower() == ".ted" and p.is_file())
    else:
        paths = [args.source]
    if not paths:
        parser.error("no .ted files found")
    out = args.output or paths[0].parent / "terrain"
    out.mkdir(parents=True, exist_ok=True)
    errors = 0
    for path in paths:
        try:
            data = json.dumps(heightmap(path), allow_nan=False, separators=(",", ":"))
            (out / (path.stem + ".json")).write_text(data + "\n", encoding="utf-8")
        except (OSError, ValueError, struct.error) as exc:
            print(f"{path}: {exc}", file=sys.stderr)
            errors += 1
    print(f"Exported {len(paths) - errors}/{len(paths)} heightmaps to {out}")
    return int(bool(errors))


if __name__ == "__main__":
    sys.exit(main())
