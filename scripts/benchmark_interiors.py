"""Compare Tribes brush detail against the decoded dual grid, before the VAE."""

import argparse
from pathlib import Path

import numpy as np
import open3d as o3d

if __package__:
    from .interior_voxels import dual_grid, normalized
    from .mission_interiors import Assets
else:
    from interior_voxels import dual_grid, normalized
    from mission_interiors import Assets


def reconstructed_mesh(grid, resolution):
    """Connect the four dual vertices around each owned edge."""
    cells = grid["coord"].astype(np.int64)
    vertices = (cells + grid["vertices"] / 255.0) / resolution
    strides = np.array([resolution**2, resolution, 1], np.int64)
    keys = cells @ strides
    order = keys.argsort()
    keys = keys[order]
    assert np.all(np.diff(keys) > 0)
    triangles = []
    for axis in range(3):
        owners = keys[grid["edge_count"][order, axis] > 0]
        a, b = np.delete(strides, axis)
        quads = owners[:, None] + [0, a, a + b, b]
        index = np.searchsorted(keys, quads)
        assert np.array_equal(keys[index], quads)
        # Hold the diagonal fixed across resolutions to isolate sampling error.
        triangles.extend([index[:, [0, 1, 2]], index[:, [0, 2, 3]]])
    return vertices[order].astype(np.float32), np.concatenate(triangles).astype(np.uint32)


def measure(mesh, pitch):
    vertices, faces, _ = mesh
    points, _, scale = normalized(vertices)
    resolution = int(np.ceil(1 / (pitch * scale * 16))) * 16
    grid = dual_grid(points, faces, resolution)
    dual, triangles = reconstructed_mesh(grid, resolution)
    scene = o3d.t.geometry.RaycastingScene()
    scene.add_triangles(dual, triangles)
    # Test actual brush corners and triangle centers. Area-weighted random
    # samples would mostly test big flat walls and floors.
    query = np.concatenate([points, points[faces].mean(axis=1)])
    distance = scene.compute_distance(query).numpy() / scale
    hits = grid["edge_count"]
    return resolution, len(dual), np.sum(hits > 1) / np.sum(hits > 0), distance


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("missions", type=Path)
    parser.add_argument("--assets", type=Path, action="append", default=[])
    args = parser.parse_args()
    assets = Assets([args.missions, args.missions.parent, *args.assets])
    names = ["DangerousCrossing", "Raindance", "Snowblind", "Broadside", "Stonehenge"]
    meshes = [assets.mesh(args.missions / (name + ".mis")) for name in names]
    for _, _, info in meshes:
        if info["missing"]:
            raise ValueError(f"{info['mission']}: missing assets {info['missing']}")
    print("target_pitch,active_cells,median_multi_hit_pct,p95_world_error,p99_world_error")
    for pitch in (1, 0.5, 0.375, 0.25):
        results = [measure(mesh, pitch) for mesh in meshes]
        _, sizes, rates, errors = zip(*results)
        p95, p99 = np.percentile(np.concatenate(errors), [95, 99])
        print(f"{pitch},{sum(sizes)},{100*np.median(rates):.3f},{p95:.5f},{p99:.5f}", flush=True)


if __name__ == "__main__":
    main()
