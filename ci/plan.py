#!/usr/bin/env python3
"""Plan which packages to build, per architecture, in dependency order.

The order is derived from the PKGBUILDs themselves (depends, makedepends, checkdepends), the
same way makepkg -s resolves them, so there is no hand-written chain to maintain.

Build set:
  * explicit:   --packages "libindi kstars"  (or "all")
  * otherwise:  the packages/<dir> directories touched by the push (git diff BEFORE..SHA)
  * --dependents also adds everything that depends on them, directly or not.

For every architecture the build set is split into levels: a package is built only after the
packages of the set it needs. A dependency that is not in the set is expected to be in the
[astromatto] repository (already published), exactly as with a plain makepkg -s.

--aarch64-builder qemu only changes the timeouts: QEMU is several times slower than the native
runner, and a GitHub-hosted job cannot run longer than max_timeout (see ci/build-config.json).

Outputs (GITHUB_OUTPUT): has_<arch>, matrices_<arch> (JSON array, one {"include": [...]} per level),
aarch64_builder.
"""
import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PACKAGES = REPO / "packages"
ARCHES = ("x86_64", "aarch64")
MAX_LEVELS = 6  # number of level jobs available in .github/workflows/build-arch.yml

# Sources a PKGBUILD in a subshell and prints the fields that matter, one per line.
SNIPPET = r"""
cd "$1" || exit 1
CARCH="$2"
f() { source ./PKGBUILD >/dev/null 2>&1; }
f
printf 'pkgname\t%s\n' "${pkgname[*]}"
printf 'arch\t%s\n' "${arch[*]}"
printf 'depends\t%s\n' "${depends[*]}"
printf 'makedepends\t%s\n' "${makedepends[*]}"
printf 'checkdepends\t%s\n' "${checkdepends[*]}"
printf 'provides\t%s\n' "${provides[*]}"
"""


def fail(msg):
    print(f"::error::{msg}", file=sys.stderr)
    sys.exit(1)


def load_config():
    with open(REPO / "ci" / "build-config.json") as fh:
        return json.load(fh)


def package_dirs():
    return sorted(p.name for p in PACKAGES.iterdir() if (p / "PKGBUILD").is_file())


def read_pkgbuild(pkg, carch):
    res = subprocess.run(
        ["bash", "-c", SNIPPET, "plan", str(PACKAGES / pkg), carch],
        capture_output=True, text=True, timeout=60,
    )
    info = {}
    for line in res.stdout.splitlines():
        key, _, value = line.partition("\t")
        info[key] = value.split()
    if not info.get("pkgname"):
        fail(f"packages/{pkg}/PKGBUILD could not be read (no pkgname)")
    return info


def bare(dep):
    """'libindi>=2.2.6' -> 'libindi'"""
    return re.split(r"[<>=]", dep)[0]


def is_git(pkg):
    return pkg.endswith("-git")


class Graph:
    """Dependencies between the packages of this repository, for one architecture."""

    def __init__(self, arch, config):
        self.arch = arch
        self.info = {}
        excluded = {p for p, a in config.get("exclude_arch", {}).items() if arch in a}
        for pkg in package_dirs():
            if pkg in excluded:
                continue
            info = read_pkgbuild(pkg, arch)
            archs = info.get("arch", [])
            if arch in archs or "any" in archs:
                self.info[pkg] = info
        # package name (or provided name) -> directories that supply it
        self.providers = {}
        for pkg, info in self.info.items():
            for name in set(info["pkgname"]) | {bare(x) for x in info.get("provides", [])}:
                self.providers.setdefault(name, set()).add(pkg)
        self.deps = {pkg: self._resolve(pkg) for pkg in self.info}

    def supports(self, pkg):
        return pkg in self.info

    def _resolve(self, pkg):
        """Local packages that `pkg` needs, with one provider chosen per dependency."""
        found = set()
        info = self.info[pkg]
        for key in ("depends", "makedepends", "checkdepends"):
            for dep in info.get(key, []):
                candidates = self.providers.get(bare(dep), set()) - {pkg}
                if not candidates:
                    continue
                if len(candidates) > 1:
                    # e.g. libindi and libindi-git both provide "libindi": a -git package
                    # takes the -git provider, a stable one takes the stable provider
                    same = {c for c in candidates if is_git(c) == is_git(pkg)}
                    candidates = same or candidates
                if len(candidates) > 1:
                    exact = {c for c in candidates if bare(dep) in self.info[c]["pkgname"]}
                    candidates = exact or candidates
                found.add(sorted(candidates)[0])
        return found

    def dependents_closure(self, start):
        reverse = {}
        for pkg, deps in self.deps.items():
            for d in deps:
                reverse.setdefault(d, set()).add(pkg)
        result, todo = set(start), list(start)
        while todo:
            for nxt in reverse.get(todo.pop(), ()):
                if nxt not in result:
                    result.add(nxt)
                    todo.append(nxt)
        return result

    def ancestors(self, pkg):
        """Every local package that `pkg` needs, directly or through other local packages."""
        result, todo = set(), list(self.deps[pkg])
        while todo:
            dep = todo.pop()
            if dep not in result:
                result.add(dep)
                todo.extend(self.deps.get(dep, ()))
        return result

    def levels(self, selected):
        """Split `selected` into levels; edges only count between members of the set.

        A package gets every member of the set it needs, directly or not, as local dependencies:
        indi-3rdparty-drivers-git needs indi-3rdparty-libs-git, which needs libindi. Installing
        only the direct one would let pacman take libindi from the repositories (the stable one,
        or an older published version) instead of the libindi-git built in the same run.
        """
        local = {p: self.ancestors(p) & selected for p in selected}
        level = {}
        remaining = set(selected)
        current = 0
        while remaining:
            ready = sorted(p for p in remaining if all(d in level for d in local[p]))
            if not ready:
                fail(f"[{self.arch}] dependency cycle among: {', '.join(sorted(remaining))}")
            for p in ready:
                level[p] = current
            remaining -= set(ready)
            current += 1
        return [[p for p in sorted(selected) if level[p] == n] for n in range(current)], local


def timeout_for(config, pkg, qemu):
    minutes = config.get("timeouts", {}).get(pkg, config["default_timeout"])
    if qemu:
        q = config["qemu"]
        minutes = min(q["max_timeout"], minutes * q["timeout_factor"])
    return minutes


def git(*args):
    return subprocess.run(["git", "-C", str(REPO), *args], capture_output=True, text=True)


def changed_packages(before, sha):
    zeros = "0" * 40
    if before and before != zeros and git("cat-file", "-e", before).returncode == 0:
        base = before
    elif git("rev-parse", "--verify", f"{sha}~1").returncode == 0:
        base = f"{sha}~1"
    else:
        base = git("hash-object", "-t", "tree", "/dev/null").stdout.strip()
    out = git("diff", "--name-only", base, sha)
    if out.returncode != 0:
        fail(f"git diff {base} {sha} failed: {out.stderr.strip()}")
    names = set()
    for path in out.stdout.splitlines():
        parts = path.split("/")
        if len(parts) > 2 and parts[0] == "packages":
            names.add(parts[1])
    # a deleted package directory has no PKGBUILD any more: nothing to build
    return sorted(n for n in names if (PACKAGES / n / "PKGBUILD").is_file())


def write_output(name, value):
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a") as fh:
            fh.write(f"{name}={value}\n")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--packages", default="", help='space-separated package directories, or "all"')
    ap.add_argument("--arch", default="both", choices=("both",) + ARCHES)
    ap.add_argument("--dependents", action="store_true", help="also rebuild everything that depends on the set")
    ap.add_argument("--aarch64-builder", default="native", choices=("native", "qemu"))
    ap.add_argument("--before", default=os.environ.get("BEFORE_SHA", ""))
    ap.add_argument("--sha", default="HEAD")
    args = ap.parse_args()

    config = load_config()
    arches = ARCHES if args.arch == "both" else (args.arch,)
    graphs = {a: Graph(a, config) for a in arches}

    everything = package_dirs()
    if args.packages.strip() == "all":
        requested = everything
    elif args.packages.strip():
        requested = args.packages.split()
        unknown = [p for p in requested if p not in everything]
        if unknown:
            fail(f"unknown package(s): {', '.join(unknown)}")
    else:
        requested = changed_packages(args.before, args.sha)

    summary = ["## Build plan", ""]
    summary.append(f"Requested: {', '.join(requested) or 'nothing'}"
                   + (" (+ dependents)" if args.dependents else ""))
    summary.append(f"aarch64 builder: {args.aarch64_builder}")
    summary.append("")
    write_output("aarch64_builder", args.aarch64_builder)

    plan = {}
    for arch in ARCHES:
        matrices, count = [], 0
        if arch in graphs:
            graph = graphs[arch]
            selected = {p for p in requested if graph.supports(p)}
            if args.dependents:
                selected = graph.dependents_closure(selected)
            if selected:
                levels, local = graph.levels(selected)
                if len(levels) > MAX_LEVELS:
                    fail(f"[{arch}] {len(levels)} dependency levels, but build-arch.yml has {MAX_LEVELS}: "
                         "add one level job there and raise MAX_LEVELS in ci/plan.py")
                qemu = arch == "aarch64" and args.aarch64_builder == "qemu"
                for names in levels:
                    items = [{
                        "package": p,
                        "deps": " ".join(sorted(local[p])),
                        "timeout": timeout_for(config, p, qemu),
                    } for p in names]
                    count += len(items)
                    matrices.append({"include": items})
        plan[arch] = matrices
        write_output(f"has_{arch}", "true" if count else "false")
        write_output(f"matrices_{arch}", json.dumps(matrices, separators=(",", ":")))
        summary.append(f"### {arch}: {count} package(s)")
        for n, matrix in enumerate(matrices):
            for item in matrix["include"]:
                needs = f" (after {item['deps']})" if item["deps"] else ""
                summary.append(f"- level {n}: `{item['package']}`{needs}")
        if not count:
            summary.append("- nothing to build")
        summary.append("")

    text = "\n".join(summary)
    print(text)
    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        with open(step_summary, "a") as fh:
            fh.write(text + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
