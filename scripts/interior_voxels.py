"""Export a merged sparse O-Voxel NPZ per Tribes mission for SDForcer."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import struct
import subprocess

import numpy as np

if __package__:
    from .build_ovoxel import EXE
    from .mission_interiors import Assets
else:
    from build_ovoxel import EXE
    from mission_interiors import Assets


CORNERS = np.array([
    [0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0],
    [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1],
], dtype=np.int32)


def dual_grid(points, faces, resolution):
    """Call the upstream CPU kernel with the mesh in [0, 1]^3."""
    payload = (struct.pack("<iii", len(points), len(faces), resolution)
               + points.astype("<f4", copy=False).tobytes()
               + faces.astype("<i4", copy=False).tobytes())
    raw = subprocess.check_output([str(EXE)], input=payload)
    # Five (N,3) buffers from mesh_to_flexible_dual_grid_cpu.
    types = ["<i4", "<f4", "?", "<f4", "<i4"]
    n, extra = divmod(len(raw), 3 * sum(np.dtype(t).itemsize for t in types))
    if extra or not n:
        raise ValueError("empty or truncated dual grid")
    arrays = []
    pos = 0
    for dtype in types:
        a = np.frombuffer(raw, dtype, 3 * n, pos).reshape(-1, 3)
        arrays.append(a)
        pos += a.nbytes
    coords, vertices, flags, hits, counts = arrays
    local = vertices * resolution - coords.astype(np.float32)
    if (coords.min() < 0 or coords.max() >= resolution or not np.isfinite(local).all()
            or not np.array_equal(flags, counts > 0) or not np.isfinite(hits).all()):
        raise ValueError("invalid O-Voxel grid")
    return dict(coord=coords.astype(np.uint16),
                vertices=np.rint(local.clip(0, 1) * 255).astype(np.uint8),
                intersected=(flags @ np.array([[1], [2], [4]], np.uint8)),
                edge_t=np.rint(hits.clip(0, 1) * 255).astype(np.uint8),
                edge_count=counts.clip(0, 255).astype(np.uint8))


def corner_distances(points, faces, coords, resolution):
    """SDForcer example_recon.py uses unsigned distances divided by four cells."""
    import open3d as o3d

    scene = o3d.t.geometry.RaycastingScene()
    scene.add_triangles(points.astype(np.float32), faces.astype(np.uint32))
    result = np.empty((len(coords), 8), dtype=np.float32)
    # Evaluate distinct corners in batches, without allocating a dense grid.
    stride = resolution + 1
    weights = np.array([stride * stride, stride, 1], dtype=np.int64)
    offsets = CORNERS @ weights
    for start in range(0, len(coords), 131072):
        block = coords[start:start + 131072]
        keys = (block @ weights)[:, None] + offsets
        unique, index = np.unique(keys, return_inverse=True)
        corners = np.stack([unique // stride**2, unique // stride % stride, unique % stride], axis=1)
        query = corners.astype(np.float32) / resolution
        d = scene.compute_distance(query, nthreads=4).numpy()
        result[start:start + len(block)] = d[index].reshape(-1, 8)
    result *= resolution / 4
    if not np.isfinite(result).all():
        raise ValueError("non-finite corner distances")
    return result.clip(0, 1)


def normalized(vertices):
    lo, hi = vertices.min(axis=0), vertices.max(axis=0)
    center = (lo + hi) / 2
    scale = np.float32(0.99999 / (hi - lo).max())
    return (vertices - center) * scale + 0.5, center, scale


def encoder_inputs(path, device="cuda"):
    """Return (dual vertices, edge flags, corner UDF) for SDForcerShapeEncoder."""
    import torch
    import sdforcer.modules.sparse as sp

    with np.load(path) as data:
        cells = torch.from_numpy(data["coord"].astype(np.int32))
        coords = torch.cat((torch.zeros_like(cells[:, :1]), cells), dim=1)
        local = torch.from_numpy(data["vertices"]).float() / 255
        flags = torch.from_numpy(data["intersected"]) & torch.tensor([1, 2, 4])
        udf = torch.from_numpy(data["vertex_sdf"])
    vertices = sp.SparseTensor(local, coords)
    return tuple(t.to(device) for t in (vertices, vertices.replace(flags.bool()), vertices.replace(udf)))


def choose_resolution(points, faces, scale, pitch, limit):
    # Projected area estimates how many lattice edges meet the mesh. This
    # avoids first allocating a multi-million-cell grid on unusually dense maps.
    a, b, c = points[faces].transpose(1, 0, 2)
    area = np.abs(np.cross(b - a, c - a)).sum(dtype=np.float64) * 0.5
    desired = int(np.ceil(1 / (scale * pitch * 16))) * 16
    budget = int(np.sqrt(limit / area) / 16) * 16
    # The latent exporter stores coordinates after 16x downsampling as uint8.
    return max(16, min(desired, budget, 4096))


def export(mission, assets, args):
    xyz, faces, info = assets.mesh(mission)
    if info["missing"] and not args.allow_missing:
        raise ValueError(f"{mission}: missing assets {info['missing']}")
    points, center, scale = normalized(xyz)
    res = choose_resolution(points, faces, scale, args.pitch, args.limit)
    while True:
        data = dual_grid(points, faces, res)
        count = len(data["coord"])
        if count <= args.limit:
            break
        res = int(res * np.sqrt(0.97 * args.limit / count) / 16) * 16
        if res < 16:
            raise ValueError(f"{mission}: voxel budget too small")
    data["vertex_sdf"] = corner_distances(points, faces, data["coord"], res)
    path = args.output / (mission.stem + ".npz")
    temp = path.with_suffix(".npz.tmp")
    with temp.open("wb") as f:
        np.savez_compressed(f, **data, resolution=np.int32(res), center=center, scale=scale)
    temp.replace(path)
    info.update(file=path.name, resolution=res, voxel_size=1 / (scale * res),
                active=count, triangles=len(faces), center=center.tolist(), scale=float(scale))
    print(f"{mission.stem}: {count} cells at {res}, {info['merged']}/{info['instances']} shapes", flush=True)
    return info


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("missions", type=Path, help="directory of .mis files")
    parser.add_argument("--assets", type=Path, action="append", default=[],
                        help="additional directory of .vol assets, repeatable")
    parser.add_argument("--extra-mission", type=Path, action="append", default=[])
    parser.add_argument("-o", "--output", type=Path, help="defaults to missions/interiors")
    parser.add_argument("--pitch", type=float, default=0.25, help="target world units per voxel")
    parser.add_argument("--limit", type=int, default=1_000_000, help="maximum active cells per map")
    parser.add_argument("--jobs", type=int, default=1)
    parser.add_argument("--allow-missing", action="store_true",
                        help="include incomplete missions and report missing assets in manifest.json")
    args = parser.parse_args()
    if not EXE.exists():
        parser.error("run python scripts/build_ovoxel.py first")
    if args.pitch <= 0 or args.limit <= 0 or args.jobs <= 0:
        parser.error("pitch, limit and jobs must be positive")
    missions = sorted(p for p in args.missions.iterdir() if p.suffix.lower() == ".mis")
    missions.extend(args.extra_mission)
    if not missions or len(set(m.stem.lower() for m in missions)) != len(missions):
        parser.error("expected at least one mission with unique output names")
    args.output = args.output or args.missions / "interiors"
    args.output.mkdir(parents=True, exist_ok=True)
    assets = Assets([args.missions, args.missions.parent, *args.assets])
    with ThreadPoolExecutor(args.jobs) as pool:
        results = list(pool.map(lambda path: export(path, assets, args), missions))
    report = dict(target_pitch=args.pitch, max_active=args.limit, maps=results)
    (args.output / "manifest.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    complete = sum(not entry["missing"] for entry in results)
    print(f"Wrote {len(results)} maps, {complete} complete")


if __name__ == "__main__":
    main()
