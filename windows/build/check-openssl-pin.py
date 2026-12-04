#!/usr/bin/env python3
"""The OpenSSL of this port is ALWAYS the version BunkerWeb's own images require. This check enforces it.

  python windows/build/check-openssl-pin.py                 # offline, what port-check.sh runs
  python windows/build/check-openssl-pin.py --online        # also verify the pinned SHA-256 against openssl.org / GitHub
  python windows/build/check-openssl-pin.py --hash 3.5.11   # print the verified pin lines for a new version

Where the two sides live:

  BunkerWeb   bunkerweb/src/bw/Dockerfile (the nginx image) installs `"libssl3>=3.5.10-r0"` (and libcrypto3, openssl) with a CVE
              comment. That floor is the version BunkerWeb ships and tests with. The other Dockerfiles that carry the same kind of
              pin (scheduler, ui, api, autoconf, all-in-one) are compared too, but only as a warning: the nginx image decides.
  this port   OPENSSL_VERSION and OPENSSL_SHA256 in .github/workflows/bunkerweb-windows.yml, used by build-native.sh, which builds
              that release from OpenSSL's official source tarball (MSYS2 cannot provide it: its archive stops at 3.5.4).

The check fails when the two differ, in either direction, when BunkerWeb stops pinning OpenSSL (the rule needs a new source of
truth then) or when the pinned hash is malformed. It runs in port-check.sh, so it also runs in the nightly `upstream-watch`
against the newest BunkerWeb release and raises the `upstream-update` issue when BunkerWeb's floor moved.

Exit code: 0 ok, 1 the pin is wrong, unverifiable or one of the two sides cannot be found, 2 BunkerWeb's src directory is missing.
"""

import argparse
import hashlib
import re
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
WORKFLOW = ".github/workflows/bunkerweb-windows.yml"
AUTHORITATIVE = "bw/Dockerfile"  # relative to bunkerweb/src: the nginx image
README_SECTION = 'windows/README.md, section "OpenSSL: the version of BunkerWeb"'

VERSION_RE = re.compile(r'^\s*OPENSSL_VERSION:\s*"?(\d+\.\d+\.\d+)"?\s*(?:#.*)?$', re.M)
SHA256_RE = re.compile(r'^\s*OPENSSL_SHA256:\s*"?([0-9A-Fa-f]+)"?\s*(?:#.*)?$', re.M)
# RUN apk add --no-cache "libcrypto3>=3.5.10-r0" "libssl3>=3.5.10-r0" "openssl>=3.5.10-r0" # CVE-...
REQUIREMENT_RE = re.compile(r'"(libssl3|libcrypto3|openssl)>=(\d+\.\d+\.\d+)-r\d+"')


@dataclass(frozen=True)
class Requirement:
    path: str  # relative to bunkerweb/src
    line: int
    package: str
    version: str


def read_port_pin(repo=REPO):
    """(version, sha256) as the workflow pins them. LookupError when one is missing or malformed."""
    path = repo / WORKFLOW
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    version, sha = VERSION_RE.search(text), SHA256_RE.search(text)
    missing = []
    if not version:
        missing.append(f'OPENSSL_VERSION: "<x.y.z>" in {WORKFLOW}')
    if not sha:
        missing.append(f'OPENSSL_SHA256: "<64 hex digits>" in {WORKFLOW}')
    if missing:
        raise LookupError("not found (renamed? update check-openssl-pin.py, tools-watch.py and build-native.sh): " + "; ".join(missing))
    return version.group(1), sha.group(1)


def bunkerweb_requirements(src):
    """Every `"libssl3>=X.Y.Z-rN"`-style pin of the Dockerfiles of bunkerweb/src (vendored sources in deps/ are not BunkerWeb's)."""
    found = []
    for path in sorted(src.rglob("Dockerfile*")):
        rel = path.relative_to(src)
        if rel.parts[0] == "deps" or not path.is_file():
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if line.lstrip().startswith("#"):
                continue
            for package, version in REQUIREMENT_RE.findall(line):
                found.append(Requirement(rel.as_posix(), number, package, version))
    return found


def check(repo=REPO, src=None):
    """Returns (errors, warnings, summary). No errors means the port builds the version BunkerWeb requires."""
    src = src or repo / "bunkerweb" / "src"
    errors, warnings = [], []
    try:
        version, sha = read_port_pin(repo)
    except LookupError as exc:
        return [str(exc)], warnings, ""

    if len(sha) != 64:
        errors.append(f"OPENSSL_SHA256 in {WORKFLOW} is not a SHA-256 (64 hex digits): {sha!r}")

    requirements = bunkerweb_requirements(src)
    main = [r for r in requirements if r.path == AUTHORITATIVE and r.package == "libssl3"]
    if not main:
        errors.append(
            f"bunkerweb/src/{AUTHORITATIVE} no longer pins libssl3>=X.Y.Z, so there is no BunkerWeb version to follow. "
            f"Find out which OpenSSL BunkerWeb ships now, decide what the source of truth is, and teach this script (see {README_SECTION})."
        )
        return errors, warnings, ""
    required = main[0]

    for other in requirements:
        if other.version != required.version:
            warnings.append(
                f"bunkerweb/src/{other.path}:{other.line} requires {other.package}>={other.version}, "
                f"the nginx image ({AUTHORITATIVE}) requires {required.version}: following the nginx image"
            )

    if version != required.version:
        errors.append(
            f"BunkerWeb requires OpenSSL {required.version} (bunkerweb/src/{required.path}:{required.line}, `libssl3>={required.version}-rN`), "
            f"this port builds {version} ({WORKFLOW}).\n"
            f"  Take over BunkerWeb's version: python windows/build/check-openssl-pin.py --hash {required.version}\n"
            f"  prints the two lines to put into the workflow env (version and SHA-256 together). Then follow {README_SECTION}."
        )
    summary = f"OpenSSL {version}: the port builds the version BunkerWeb requires (libssl3>={required.version}-rN in bunkerweb/src/{required.path}:{required.line})"
    return errors, warnings, summary


# ------------------------------------------------------------------------------------------------ online verification
def release_urls(version):
    github = f"https://github.com/openssl/openssl/releases/download/openssl-{version}/openssl-{version}.tar.gz"
    mirror = f"https://www.openssl.org/source/openssl-{version}.tar.gz"
    return [github, mirror]


def download(url):
    request = urllib.request.Request(url, headers={"User-Agent": "bunkerweb-windows-check-openssl-pin"})
    with urllib.request.urlopen(request, timeout=120) as response:
        return response.read()


def verified_sha256(version):
    """SHA-256 of the real release tarball. It must be the same from GitHub and openssl.org, and equal the .sha256 file OpenSSL publishes."""
    hashes = {}
    for url in release_urls(version):
        hashes[url] = hashlib.sha256(download(url)).hexdigest()
    if len(set(hashes.values())) != 1:
        raise ValueError("the tarball differs between the sources: " + ", ".join(f"{url} = {sha}" for url, sha in hashes.items()))
    (computed,) = set(hashes.values())
    published = download(release_urls(version)[0] + ".sha256").decode("ascii", "replace").split()
    if not published or published[0].lower() != computed:
        raise ValueError(f"the computed SHA-256 {computed} differs from the published one ({published[:1]})")
    return computed


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--online", action="store_true", help="also download the pinned release and verify OPENSSL_SHA256")
    parser.add_argument("--hash", metavar="VERSION", help="download that release, verify it, print the workflow lines for it")
    parser.add_argument("--src", type=Path, help="BunkerWeb's src directory (default: bunkerweb/src)")
    args = parser.parse_args(argv)

    if args.hash:
        try:
            sha = verified_sha256(args.hash)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            print(f"cannot verify OpenSSL {args.hash}: {exc}", file=sys.stderr)
            return 1
        print(f'  OPENSSL_VERSION: "{args.hash}"')
        print(f'  OPENSSL_SHA256: "{sha}"')
        print("(the same tarball from GitHub and openssl.org, equal to the .sha256 OpenSSL publishes)")
        return 0

    src = args.src or REPO / "bunkerweb" / "src"
    if not src.is_dir():
        print(f"check-openssl-pin: {src} not found (is the bunkerweb submodule checked out?)", file=sys.stderr)
        return 2
    errors, warnings, summary = check(REPO, src)
    for warning in warnings:
        print(f"::warning::{warning}")
    if not errors and args.online:
        version, sha = read_port_pin()
        try:
            actual = verified_sha256(version)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            errors.append(f"cannot verify the pinned release online: {exc}")
        else:
            if actual != sha.lower():
                errors.append(f"OPENSSL_SHA256 ({sha}) is not the SHA-256 of openssl-{version}.tar.gz ({actual})")
    if errors:
        for error in errors:
            print(f"check-openssl-pin: {error}", file=sys.stderr)
        return 1
    print(summary)
    return 0


if __name__ == "__main__":
    sys.exit(main())
