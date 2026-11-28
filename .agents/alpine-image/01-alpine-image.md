# 01-alpine-image: Alpine base images for Docker and CI

**TL;DR:** All Docker stages and the CI frontend test job now use Alpine (musl). The image shrinks from 429 MB to
336 MB (546 MB before the OpenCV work), and table extraction gets slightly faster (124 vs 140 ms/page).

## What changed
- Dockerfile: `node:26.13.0-alpine3.24` (web), `python:3.12-alpine3.24` (py, final). Build tools come from
  `apk` (`samurai` = ninja). The final image adds `poppler-utils libstdc++ mimalloc2` and `adduser -D -u 1000`.
- The runtime sets `LD_PRELOAD=/usr/lib/libmimalloc.so.2`. With musl's malloc, table extraction drops to
  257 ms/page; with mimalloc it runs at 124 ms/page.
- The uv cache mount in the Dockerfile now has its own id (`uv-alpine`), so a cached glibc OpenCV wheel can't be
  reused on musl.
- CI `test:frontend` uses `node:26.13.0-alpine3.24`. `test:backend` stays on Debian: scikit-learn (dev group,
  benchmark only) has no musllinux wheel and fails to build from source on Alpine.
- README (Setup + Docker) and AGENTS.md describe the musl setup.

## Assumptions
| Assumed | Why | If wrong / how to check |
|---|---|---|
| CI backend tests stay on glibc | No musl wheel for scikit-learn | Switch once scikit-learn ships musllinux wheels |
| mimalloc is preloaded for all processes | Simplest way to cover numpy and OpenCV | Drop `LD_PRELOAD` and compare with the benchmark |
| uid 1000 stays | The bind mount `./data/docker` is owned by uid 1000 | - |
| No glibc-only runtime deps | All runtime wheels have musllinux builds (verified by the build) | A new dep without a musl wheel will build from source or fail in the `py` stage |

## Files & tests
- `Dockerfile`, `.gitlab-ci.yml`, `README.md`, `AGENTS.md`
- Verified: image build, health check, uid/LD_PRELOAD/poppler/no compilers. A pipeline run (raw, cropped) on a
  real 19-page PDF gives geometry identical to the glibc build. Benchmark 124 ms/page. The frontend CI job ran
  locally on Alpine Node (biome + ng test).
