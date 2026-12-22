"""Build the SDForcer CPU O-Voxel converter without the PyTorch/CUDA extension.

Run python scripts/build_ovoxel.py with Python 3.12+ and g++ on PATH.
Pinned sources and the executable stay in obj/ovoxel.
"""

import hashlib
import os
from pathlib import Path
import subprocess
import tarfile
from urllib.request import urlopen


BUILD = Path(__file__).resolve().parents[1] / "obj" / "ovoxel"
EXE = BUILD / ("dual_grid.exe" if os.name == "nt" else "dual_grid")
REV = "273023f54b9e8d6eadc70ba8a3e3fba506130111"


def dependency(name, url, digest):
    path = BUILD / name
    if path.exists():
        data = path.read_bytes()
    else:
        with urlopen(url, timeout=60) as response:
            data = response.read()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(f"unexpected contents for {name}")
    if not path.exists():
        path.write_bytes(data)
    return path


# Replace the torch tensor bindings only. Pass the same float32 unit-cube
# vertices and int32 triangles as mesh_to_flexible_dual_grid in SDForcer.
INPUT = r"""
#include <map>
#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#endif
int main() {
#ifdef _WIN32
    _setmode(_fileno(stdin), _O_BINARY);
    _setmode(_fileno(stdout), _O_BINARY);
#endif
    int N, F, R;
    auto read = [](auto *p, size_t n) { return fread(p, sizeof(*p), n, stdin) == n; };
    if (!read(&N, 1) || !read(&F, 1) || !read(&R, 1) || N <= 0 || F <= 0 || R <= 0) return 1;
    std::vector<float> vertices(size_t(N)*3);
    std::vector<int> faces(size_t(F)*3);
    if (!read(vertices.data(), vertices.size()) || !read(faces.data(), faces.size())) return 1;
    for (int index : faces) if (index < 0 || index >= N) return 1;
    const auto v_ptr = vertices.data();
    const auto f_ptr = faces.data();
    float voxel_size_ptr[] = {1.f/R, 1.f/R, 1.f/R};
    int grid_range_ptr[] = {0, 0, 0, R, R, R};
    float face_weight = 1.f, boundary_weight = .2f, regularization_weight = .01f;
    bool timing = false;
"""

OUTPUT = r"""
    static_assert(sizeof(int3)==12 && sizeof(float3)==12 && sizeof(bool3)==3);
    auto write = [](const auto &v) { fwrite(v.data(), sizeof(v[0]), v.size(), stdout); };
    write(voxels);
    write(dual_vertices);
    write(intersected);
    write(edge_t);
    write(edge_count);
    return ferror(stdout) ? 1 : 0;
}
"""


def main():
    BUILD.mkdir(parents=True, exist_ok=True)
    source = dependency(
        "flexible_dual_grid.cpp",
        f"https://raw.githubusercontent.com/Voxoul/SDForcer/{REV}/o-voxel/src/convert/flexible_dual_grid.cpp",
        "f83434acaeb4656780a1eaf0f8f614aa25abd560028a1b70f4e0ddc7c576fed5",
    )
    eigen = dependency(
        "eigen.tar.gz",
        "https://gitlab.com/libeigen/eigen/-/archive/3.4.0/eigen-3.4.0.tar.gz",
        "8586084f71f9bde545ee7fa6d00288b264a2b7ac3607b974e54d13e7162c1c72",
    )
    with tarfile.open(eigen) as archive:
        headers = [m for m in archive if m.isfile() and m.name.startswith("eigen-3.4.0/Eigen/")]
        archive.extractall(BUILD, members=headers, filter="data")

    cpp = source.read_text(encoding="utf-8").replace('#include "api.h"', '#include <iostream>')
    prefix = cpp[:cpp.index("std::array<int3, 2> quad_to_2tri")]
    kernel = cpp[cpp.index("    clock_t start, end;"):cpp.index("    return std::make_tuple(")]
    (BUILD / "main.cpp").write_text(prefix + INPUT + kernel + OUTPUT, encoding="utf-8")
    subprocess.run(["g++", "-std=c++17", "-O3", "-DNDEBUG", "-Ieigen-3.4.0",
                    "main.cpp", "-o", str(EXE)], cwd=BUILD, check=True)
    print(EXE)


if __name__ == "__main__":
    main()
