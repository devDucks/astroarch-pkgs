#!/usr/bin/env bash
# ci/build-package.sh
#
# Builds a single Arch Linux package using makepkg inside an archlinux container.
# Must be run as root (the container default).
# Creates a non-root 'builder' user internally since makepkg refuses to run as root.
#
# Usage: build-package.sh <package-name>
#
# Environment variables:
#   LOCAL_PKG_DIR  Optional path to a directory containing .pkg.tar.zst or
#                  .pkg.tar.xz files to install via pacman -U before running
#                  makepkg. Used for chained builds (e.g. libindi before
#                  indi-3rdparty-libs, or cmake-python-distributions before simplejpeg).
#   LOCAL_DEPS     Space-separated package directories whose packages must be installed from
#                  LOCAL_PKG_DIR. When set (even empty), LOCAL_PKG_DIR holds one sub-directory
#                  per downloaded artifact (pkg-<package>-<arch>) and only the listed
#                  dependencies are installed. When unset, every package found directly in
#                  LOCAL_PKG_DIR is installed (legacy behaviour).
#   ASTROMATTO_REPO      Set to 1 to add the [astromatto] repository, so that dependencies which
#                        are published but not rebuilt in this run are resolved by makepkg -s.
#   ASTROMATTO_REPO_URL  Server line of that repository
#                        (default: http://astroarch.astromatto.com:9000/$arch).
#
# Per-package setup: if ci/hooks/<package>.sh exists it is run as root before the build.

set -euo pipefail

PKGNAME="${1:?Package name required}"
REPO_ROOT="$(pwd)"
PKG_DIR="${REPO_ROOT}/packages/${PKGNAME}"
LOCAL_PKG_DIR="${LOCAL_PKG_DIR:-}"

# Network steps only: three attempts, one and two minutes apart. The build itself never repeats.
retry() {
  local attempt
  for attempt in 1 2 3; do
    "$@" && return 0
    echo "==> Attempt ${attempt} of 3 failed: $1"
    [[ $attempt -eq 3 ]] || sleep $((attempt * 60))
  done
  return 1
}

# ── Validate ──────────────────────────────────────────────────────────────────
if [[ ! -f "${PKG_DIR}/PKGBUILD" ]]; then
  echo "ERROR: ${PKG_DIR}/PKGBUILD not found" >&2
  exit 1
fi

# ── Initialize pacman keyring ─────────────────────────────────────────────────
echo "==> Initializing pacman keyring"
pacman-key --init
pacman-key --populate archlinux

# ── [astromatto] repository (dependencies published by earlier runs) ──────────
if [[ "${ASTROMATTO_REPO:-}" == "1" ]] && ! grep -q '^\[astromatto\]' /etc/pacman.conf; then
  echo "==> Adding the [astromatto] repository"
  # $arch is expanded by pacman, not by the shell
  printf '\n[astromatto]\nSigLevel = Never\nServer = %s\n' \
    "${ASTROMATTO_REPO_URL:-http://astroarch.astromatto.com:9000/\$arch}" >> /etc/pacman.conf
fi

# ── Full system upgrade + base-devel ─────────────────────────────────────────
echo "==> Upgrading system and installing base-devel"
retry pacman -Syu --noconfirm --noprogressbar
retry pacman -S --noconfirm --noprogressbar --needed \
  base-devel \
  git \
  sudo \
  pipewire-jack

# ── Locale ─────────────────────────────────────────────────────────────────────
# libcamera and rpicam-apps need a generated en_US.UTF-8 locale; harmless for the others.
if command -v locale-gen >/dev/null 2>&1; then
  echo "en_US.UTF-8 UTF-8" > /etc/locale.gen
  locale-gen
fi

# ── Per-package setup hook ────────────────────────────────────────────────────
if [[ -f "${REPO_ROOT}/ci/hooks/${PKGNAME}.sh" ]]; then
  echo "==> Running hook ci/hooks/${PKGNAME}.sh"
  bash "${REPO_ROOT}/ci/hooks/${PKGNAME}.sh"
fi

# ── Install any locally-built prerequisite packages ───────────────────────────
if [[ -n "$LOCAL_PKG_DIR" && -d "$LOCAL_PKG_DIR" ]]; then
  shopt -s nullglob
  local_pkgs=()
  if [[ -n "${LOCAL_DEPS+x}" ]]; then
    # One sub-directory per artifact; install only what this package needs.
    for dep in $LOCAL_DEPS; do
      dep_dir="${LOCAL_PKG_DIR}/pkg-${dep}-$(uname -m)"
      found=0
      for f in "${dep_dir}"/*.pkg.tar.zst "${dep_dir}"/*.pkg.tar.xz; do
        [[ "$f" == *-debug-* ]] && continue
        local_pkgs+=("$f")
        found=1
      done
      if [[ $found -eq 0 ]]; then
        echo "ERROR: no packages found for dependency '${dep}' in ${dep_dir}" >&2
        exit 1
      fi
    done
  else
    local_pkgs=("${LOCAL_PKG_DIR}"/*.pkg.tar.zst "${LOCAL_PKG_DIR}"/*.pkg.tar.xz)
  fi
  shopt -u nullglob
  if [[ ${#local_pkgs[@]} -gt 0 ]]; then
    echo "==> Installing local prerequisite packages from ${LOCAL_PKG_DIR}"
    printf '    %s\n' "${local_pkgs[@]##*/}"
    pacman -U --noconfirm --noprogressbar "${local_pkgs[@]}"
  fi
fi

# ── Create non-root builder user ──────────────────────────────────────────────
echo "==> Creating builder user"
useradd -m builder
# Passwordless sudo for pacman only (makepkg -s calls pacman to install deps)
echo "builder ALL=(ALL) NOPASSWD: /usr/bin/pacman" > /etc/sudoers.d/builder-pacman
chmod 0440 /etc/sudoers.d/builder-pacman

# ── Copy the entire package directory to the builder's home ──────────────────
# makepkg writes src/ and pkg/ subdirectories here, and expects all source
# files (patches, .install, etc.) to be co-located with the PKGBUILD.
cp -r "${PKG_DIR}" /home/builder/pkgbuild
chown -R builder:builder /home/builder/pkgbuild

# ── Handle rustup makedepends ─────────────────────────────────────────────────
# rustup is in Arch's 'extra' repo (since 2024). Packages that list rustup as
# a makedep need an active Rust toolchain before makepkg runs.
if grep -q 'makedepends.*rustup\|rustup.*makedepends' "${PKG_DIR}/PKGBUILD" 2>/dev/null; then
  echo "==> rustup detected in makedepends — installing and activating stable toolchain"
  pacman -S --noconfirm --noprogressbar --needed rustup
  # Install the toolchain as builder so it lands in ~builder/.rustup
  su - builder -c "rustup default stable"
fi

# ── Install the dependencies and download the sources ─────────────────────────
# A git clone can hang for an hour and then fail: git gives up when a transfer stays below 1 kB/s
# for two minutes (variables, because makepkg ignores the git configuration of the user).
fetch() {
  su - builder -c "
    export GIT_HTTP_LOW_SPEED_LIMIT=1000 GIT_HTTP_LOW_SPEED_TIME=120
    cd /home/builder/pkgbuild && makepkg -s --verifysource --noconfirm --noprogressbar
  "
}
echo "==> Fetching dependencies and sources of ${PKGNAME}"
retry fetch

# ── Build ─────────────────────────────────────────────────────────────────────
echo "==> Building package: ${PKGNAME}"
su - builder -c "
  set -euo pipefail
  cd /home/builder/pkgbuild
  makepkg -s --noconfirm --noprogressbar --log
"

# ── Collect artifacts ─────────────────────────────────────────────────────────
echo "==> Copying built packages back to workspace"
find /home/builder/pkgbuild -maxdepth 1 \
  \( -name '*.pkg.tar.zst' -o -name '*.pkg.tar.xz' \) \
  -exec cp {} "${PKG_DIR}/" \;

echo "==> Built artifacts:"
ls -lh "${PKG_DIR}"/*.pkg.tar.*
