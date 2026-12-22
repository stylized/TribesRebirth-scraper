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
