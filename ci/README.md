# CI for astroarch-pkgs

One path from a change in `packages/` to the `[astromatto]` repository:

```
push / manual run
   │
   ▼
plan            ci/plan.py: which packages, in which order (from the PKGBUILDs)
   │
   ├─▶ build [x86_64]    build-arch.yml: level 0 → level 1 → …   (ubuntu-latest)
   └─▶ build [aarch64]   build-arch.yml: level 0 → level 1 → …   (self-hosted, native)
                         or build-arch-qemu.yml                    (GitHub-hosted, QEMU fallback)
          │
          ▼  only if every build of that architecture succeeded
       publish           upload.yml: collision check → rsync → update the database
```

| File | Role |
|---|---|
| `.github/workflows/build.yml` | Entry point: push, manual run, or called by another workflow |
| `.github/workflows/build-arch.yml` | Builds one architecture, level by level |
| `.github/workflows/build-arch-qemu.yml` | Same levels for aarch64 under QEMU, the fallback builder |
| `.github/actions/build-package/` | Builds one package and uploads its artifact |
| `.github/workflows/upload.yml` | The only job that writes packages to the server |
| `.github/workflows/update-db.yml` | Rebuilds a database by hand (same lock as upload) |
| `.github/workflows/weekly-git.yml` | Schedule + list of `-git` packages, calls `build.yml` |
| `ci/plan.py` | Build set, dependency order, matrices |
| `ci/build-package.sh` | `makepkg` in a container |
| `ci/build-config.json` | Timeouts, architectures a package must not be built for |
| `ci/hooks/<package>.sh` | Extra setup run as root before one package is built |

## Dependency order

The order comes from the PKGBUILDs (`depends`, `makedepends`, `checkdepends`), as `makepkg -s`
resolves them. Nothing is listed by hand.

* The build set is the packages touched by the push (all the commits of the push, not only the
  last one), or the packages given to a manual run, or `all`. `dependents` adds everything that
  depends on them.
* Inside the set, a package waits for the packages of the set it needs and gets them from the
  artifacts of the same run (`LOCAL_DEPS`), never from the repository.
* A dependency that is **not** in the set comes from `[astromatto]`, like with a plain
  `makepkg -s`. It must therefore have been published once (for example `fxload`).
* A name provided by several packages (`libindi` is also provided by `libindi-git`) resolves to
  the `-git` provider for a `-git` package and to the stable one otherwise.
* Only the architectures in `arch=()` are built. A package can be skipped for one architecture
  with `exclude_arch` in `ci/build-config.json` (currently empty).

Try a plan locally, no build involved:

```
python3 ci/plan.py --packages "libindi kstars"
python3 ci/plan.py --packages libindi --dependents --arch aarch64
python3 ci/plan.py --packages all
python3 ci/plan.py --before <sha> --sha <sha>
```

Dependencies must be declared in the global arrays of the PKGBUILD. One set only inside a
`package_*()` function is not seen by the planner: it gives no build order and is not followed
by `dependents`. That is why `pins` declares its runtime dependencies, `pins-opencv` included,
at the top of its PKGBUILD.

## Publishing

* `build.yml` runs by hand (or called by another workflow) and publishes only with `publish`.
  `upload.yml` publishes only builds of `main`. (Until the switch, the older workflows still
  build on push; they never publish.)
* aarch64 native builds of two runs never overlap (`astromatto-aarch64-native` group): the
  self-hosted runners share one small machine.
* Publication is per architecture and all or nothing: one failed build of an architecture
  publishes nothing for it.
* One writer at a time per architecture (`astromatto-repo-<arch>`, shared by `upload.yml` and
  `update-db.yml`). GitHub keeps only one run waiting per group: if a waiting run is replaced,
  publish it again with `upload.yml` and its `run_id`.
* A package file that is already on the server is never replaced (clients that cached it would
  fail its checksum): it is skipped with a warning and the rest is published. Bump
  `pkgver`/`pkgrel` to replace a package (`overwrite` exists for emergencies).
* Files are put in place at the end of the transfer (`--delay-updates`), then the database is
  rebuilt by the server script.

## Adding things

* **Slow package**: add its timeout to `ci/build-config.json` (default 90 minutes).
* **Special setup**: add `ci/hooks/<package>.sh` (see the pigpio hooks of the INDI drivers).
* **More levels**: if `plan.py` reports more levels than `build-arch.yml` has jobs, copy the last
  job there and raise `MAX_LEVELS` in `plan.py` (today's longest chain has 4 levels, there are 6).
* **Another aarch64 builder**: `runs-on` and `image` in `build-arch.yml` are the only place.

## aarch64 builder: native, with QEMU as the fallback

The native self-hosted runner is the default. The QEMU builder uses the same plan, the same
script and the same artifacts, but runs on a GitHub-hosted runner under emulation. Choose it:

* for one manual run: the `aarch64_builder` input of **Build and publish packages**;
* for every push, until you switch back: the repository variable `AARCH64_BUILDER` set to
  `qemu` (Settings > Secrets and variables > Actions > Variables).

There is no automatic failover: GitHub cannot tell that a self-hosted runner is offline, the
job simply stays queued. Limits of QEMU: it is several times slower (libindi: 2 h 49) and a
GitHub-hosted job stops after 6 hours, so timeouts are multiplied by 4 and capped at 360
minutes (`qemu` in `build-config.json`). `kstars` and `pins-opencv` may not fit.

## What it replaces

| Removed | Replaced by |
|---|---|
| `build-packages.yml` (x86_64 on push) | `build.yml` |
| `build-packages-aarch64.yml` (native aarch64 on push) | `build.yml` |
| `test_build_aarch64.yml` (QEMU) | `build.yml` (native runner; QEMU kept as a fallback in `build-arch-qemu.yml`) |
| `indi.yml`, `kstars.yml` (hand-written chains) | `build.yml` with the packages of the chain |
| `pins.yml`, `astroarch-onboarding.yml` | `build.yml` (`pins`, `pins-opencv`, `ckbcomp`, `astroarch-onboarding` are ordinary packages) |
| `compare-libindi-qemu.yml` (one-off) | nothing |
| `ci/detect-changes.sh`, `ci/detect-changes-aarch64.sh` | `ci/plan.py` |

Rebuild a chain by hand: run **Build and publish packages** with
`packages: libindi indi-3rdparty-libs indi-3rdparty-drivers kstars`.

## Suggested pull requests

1. **One writer, no silent overwrite**: `upload.yml` and `update-db.yml` only. Protects every
   existing path at once.
2. **Planner and builders**: `ci/plan.py`, `ci/build-config.json`, `ci/build-package.sh`, hooks,
   the action, `build-arch.yml`, `build-arch-qemu.yml`, `build.yml`. Land it publishing only on manual request
   (`if:` of the publish jobs reduced to `inputs.publish == true`), next to the old workflows.
3. **Switch**: enable publishing on `main`, make `weekly-git.yml` a caller, delete the old
   workflows and detect scripts.
4. **Docs**: `CLAUDE.md`, `README.md`.
