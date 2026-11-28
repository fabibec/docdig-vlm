# 01-minimal-opencv: build a minimal OpenCV from source with uv

**TL;DR:** uv now compiles OpenCV from the PyPI sdist with only the modules we use. That cuts OpenCV from 172 MB
to 60 MB and the image from 546 MB to 429 MB, and the pipeline runs at the same speed or slightly faster.

## What changed
- `pyproject.toml`: `no-binary-package = ["opencv-python-headless"]` + `[tool.uv.extra-build-variables]` with
  `CMAKE_ARGS`. Build list: core, imgproc, imgcodecs (+ geometry, features). JPEG/PNG/zlib/HarfBuzz use the bundled
  copies (`OPENCV_FORCE_3RDPARTY_BUILD`). Video, dnn, GUI, TIFF/WebP/AVIF/EXR, OpenCL and LAPACK are off.
  SIMD dispatch, pthreads and IPP-ICV stay on.
- No build script and nothing in git: the wheel lives in the uv cache, and `uv.lock` is unchanged.
- Dockerfile `py` stage installs `g++ make cmake ninja-build nasm`. The final image has no compilers.
- CI `test:backend` installs the same tools. Its uv cache key now includes `pyproject.toml`.
- README "Setup" and AGENTS.md "Gotchas" describe the build, the tools it needs and how to rebuild.

## Measurements (AMD Ryzen 7640U, 9 real pages, `extract_printed_table`, median of 5)
| Build | ms/page |
|---|---|
| PyPI wheel | 142-144 |
| Minimal, glibc (IPP on or off) | 139-140 |
| Minimal, Alpine/musl, plain | 257 |
| Minimal, Alpine/musl + mimalloc (LD_PRELOAD) | 124-130 |

## Assumptions
| Assumed | Why | If wrong / how to check |
|---|---|---|
| IPP stays on (+26 MB) | It brought no gain on this AMD CPU, but the server may be Intel | Run the benchmark on the server; if there's no gain, set `-DWITH_IPP=OFF` |
| `features` + `geometry` are built | OpenCV's typing-stub generator hard-codes `Feature2D` and breaks without them. ty needs the stubs | Drop them once upstream fixes the generator |
| HarfBuzz is on | `cv2.putText` needs it in OpenCV 5 (`--draw-rows`, test_cli) | - |
| JPEG/PNG are the only codecs | The code only reads and writes `.jpg` | A new format fails at runtime: enable it in `CMAKE_ARGS` |
| `nasm` is installed wherever OpenCV is built | Without it libjpeg-turbo has no SIMD and JPEG is 2-5x slower | Check `cv2.getBuildInformation()` for "SIMD Support: YES" |

## Files & tests
- `pyproject.toml`, `Dockerfile`, `.gitlab-ci.yml`, `README.md`, `AGENTS.md`
- Tests: full suite (471) passes against the minimal build; ty and ruff are clean; `uv lock --check` passes.
  The Docker image built and passed the health check.

## Open questions
- Alpine: works, but needs `nasm` in the build stage and mimalloc in the runtime image (`apk add mimalloc2`,
  `ENV LD_PRELOAD=/usr/lib/libmimalloc.so.2`). Otherwise it's about 2x slower than glibc.
- uv's wheel cache ignores system tools. After adding a build tool, clean the cache (Docker: new cache mount id
  or `--no-cache`).
