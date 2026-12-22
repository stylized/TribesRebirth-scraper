# Tribes

A project aimed at reconstructing the partial Tribes 1 source code from https://github.com/AltimorTASDK/TribesRebirth.

# Quickstart

1) Open Tribes.sln. This file was created using Visual Studio 2019.
2) Compile the Tribes project under the Debug configuration (x86). This build has been tested to run on a Windows 10 x64 machine.
3) Locate the output folder (~/bin/Debug/Tribes/) and copy an installation of Tribes. Version 1.11 has been tested to work.
4) Locate the output file (~/bin/Debug/Tribes/Tribes.exe) and right-click -> "Properties" -> "Compatibility" tab -> "Change high DPI settings" button -> Ensure "Override high DPI scaling behavior." is checked.
5) Locate the client preferences script (~/bin/Debug/Tribes/config/ClientPrefs.cs) and make sure the variable $pref::VideoFullScreen is assigned to "FALSE". Only windowed mode has been tested.
6) In Visual Studio you should now be able to run Tribes in the debugger.
7) Create an instance of actual Tribes (v1.11), and host a mission locally.
8) In the Debug version of Tribes you may now connect to the real Tribes server using the console (~) by typing:
```
connect("127.0.0.1:28001");
```

Alternatively, instead of steps 6-8, In the Debug instance of Tribes type in the console (~):
```
createServer(Raindance);
```
This will host a Raindance server on the Debug build. As of the time in writing this README, hosting has not been thoroughly tested.

## Dumping a recording

With a client open, run `dumpDemo("Recordings/scrim.rec");` to write `Recordings/scrim.json`. An optional second argument specifies another JSON path. An existing output file is overwritten. The scraper installation also supports `Tribes.exe +dump "Recordings/scrim.rec"` from its game directory. This starts headless playback and exits on completion.

The root object has a `matches` array. Each match has a `map` name and `ticks`. Each 32 ms tick has a `timeMs` relative to the start of the recording, including loading and observation, and two arrays.

- `remoteEvals` contains incoming calls in delivery order, with a numeric `sender`, a `command` without the `remote` prefix, and string `args` in their original order.
- `objects` contains client-visible players, projectiles, items, vehicles, moving platforms, sensors, turrets and observer cameras. Use `id` to track a live object. The engine can reuse IDs after deletion. Vectors are ordered x, y, z and angles are in radians.

For a player, use `before` and `move` to predict `after` **on the same tick**. Network corrections can change the next tick's starting state. A new ghost with no simulated move has a null `move`. An empty `name` means no player identity was available, as can happen for corpses.

`isLocal` identifies the current control object. For local players, `moveSequence` indexes the recorded moves starting at zero. If input runs out, prediction uses a neutral move and omits the sequence number. Remote moves omit trigger, item, pitch and turn inputs. Remote snapshots omit local contact history, traction, jump surface and recharge details.

The writer streams one tick per line. For large recordings, use a streaming JSON reader. The map name follows the ticks because the first mission information can arrive several seconds into playback.

## Exporting terrain heights

Run `python scripts/ted_heightmap.py path/to/base/missions` to write one
`terrain/<name>.json` per `.ted`. You can also pass a single file or set the
output directory with `-o`. The script uses the Python standard library and
supports GridFile v1 terrains with one repeating GridBlock v4 or v5.

`heights[y][x]` is the collision vertex's world Z, including any vertical
translation. Columns advance along +X and rows along +Y. Each step is
`square_size` world units. `origin` is the XYZ position of the first block in
the full grid. It comes from the matching `SimTerrain` in the same-stem
`.mis`. When `origin_mission` is null, the script uses the mission editor's
centered placement with Z = 0.

The matrix stores one block with both edges. A block of 256 squares has
257 vertices per side. `tiles` gives the repeat counts in X and Y. For an
exact vertex inside the grid, use the following Python code with the loaded
JSON object `terrain` and world coordinates `x`, `y`.

```python
rows = terrain["heights"]
ox, oy, _ = terrain["origin"]
step = terrain["square_size"]
ix = int((x - ox) / step) % (len(rows[0]) - 1)
iy = int((y - oy) / step) % (len(rows) - 1)
z = rows[iy][ix]
```

At a shared edge the game looks up the next block's first vertex. Keep
the last row and column when building triangles within a block, since
opposite edges can differ. The matrix includes vertices under empty
terrain squares and excludes buildings and other mission objects.

## Exporting interiors for SDForcer

The exporter reads `InteriorShape` placements from each mission, resolves the
mission-lit or base `.dis` file in the declared volumes and loads state zero's
highest detail `.dig` geometry. It transforms the surfaces into the game's
Z-up world coordinates before voxelizing all the shapes together. This
preserves their spacing and includes indoor surfaces. Terrain, movable
objects, props, textures, link surfaces and null materials are excluded.

Use Python 3.12, NumPy, Open3D and a C++17 g++ on PATH. The build script
downloads and verifies pinned copies of Eigen and the
[SDForcer CPU converter](https://github.com/Voxoul/SDForcer/blob/273023f54b9e8d6eadc70ba8a3e3fba506130111/o-voxel/src/convert/flexible_dual_grid.cpp).
It builds a standalone executable under `obj/ovoxel`. No GPU or model
checkpoint is needed for the export.

```powershell
python scripts/build_ovoxel.py
python scripts/interior_voxels.py path/to/base/missions --assets path/to/extra/volumes --jobs 3
```

The mission directory and its parent take priority over repeatable
`--assets` directories. `--extra-mission` adds a specific external `.mis`.
The default destination is `missions/interiors`. Inspect `manifest.json`
for each map's sources, shape counts, volume warnings, voxel spacing and
world transform. `--allow-missing` explicitly permits partial exports.
Exclude maps with a nonempty `missing` object when complete geometry matters.

### Reading a map

Each map has one compressed O-Voxel NPZ. `coord` contains integer XYZ cells.
`vertices` stores the local dual vertex as three bytes, and `intersected` packs
X, Y and Z edge flags into bits 0, 1 and 2. `edge_t` and `edge_count` store
crossing positions and counts. Following
[SDForcer's reconstruction example](https://github.com/Voxoul/SDForcer/blob/273023f54b9e8d6eadc70ba8a3e3fba506130111/example_recon.py),
`vertex_sdf` contains eight **unsigned** corner distances in Marching Cubes
order, divided by four voxel widths and clamped to one. The arrays are
aligned by row. The NPZ combines geometry and distances in one file.
Use the included loader in an SDForcer environment with a loaded shape encoder.

```python
from scripts.interior_voxels import encoder_inputs

z = encoder(*encoder_inputs("path/to/interiors/Raindance.npz"))
```

Recover the world position of every dual vertex with NumPy.

```python
import numpy as np

with np.load("path/to/interiors/Raindance.npz") as grid:
    unit = (grid["coord"] + grid["vertices"] / 255.0) / grid["resolution"]
    xyz = (unit - 0.5) / grid["scale"] + grid["center"]
```

### Resolution

Aim for **0.25 world units per voxel** where the cell budget permits.
`--pitch` sets that target. The converter chooses a multiple of 16 per
mission, up to 4096 for 8-bit latent coordinates after 16× downsampling.
Dense maps use a coarser pitch to fit `--limit`, which defaults to the
[training configuration's one million active cells](https://github.com/Voxoul/SDForcer/blob/273023f54b9e8d6eadc70ba8a3e3fba506130111/configs/scvae/sdforcer_shape_vae_f16c32_512.json).
The actual world spacing is `1 / (resolution * scale)`.

Run `python scripts/benchmark_interiors.py path/to/base/missions` to
compare uncapped targets on DangerousCrossing, Raindance, Snowblind,
Broadside and Stonehenge. The benchmark measures distance from source
vertices and triangle centers to reconstructed dual-grid triangles with
a fixed quad diagonal, before VAE encoding. The table pools distances
across the five maps and reports the median fraction of crossed grid
edges with multiple surface hits.

| Target spacing | Total active cells | Multiple hits | 95th percentile error | 99th percentile error |
|---:|---:|---:|---:|---:|
| 1 | 381,255 | 3.180% | 0.22704 | 0.35551 |
| 0.5 | 1,528,586 | 0.824% | 0.04098 | 0.13112 |
| 0.375 | 2,729,689 | 0.588% | 0.01915 | 0.07670 |
| 0.25 | 6,115,524 | 0.383% | 0.00479 | 0.03754 |
