#!/usr/bin/env python3
"""Assemble the third-party licence texts of the installer (stdlib only: stage.ps1 runs it with the private CPython).

  python windows/build/collect-licenses.py --out <stage>\\usr\\share\\licenses\\bunkerweb --src build/src --repo bunkerweb \\
      --native build/native --python build/python [--version 1.6.19 --revision 1 --source-url https://github.com/o/r --tag v1.6.19-win1]
  python windows/build/collect-licenses.py --sources-only --src build/src --repo bunkerweb     # what port-check.sh runs

The installer carries code of many projects. This script collects, in ONE place, the licence text of each of them and writes an
index (THIRD-PARTY-NOTICES.md) saying what it is, under which licence and where it ends up. Where the texts come from:

  windows/licenses/components.json   the curated manifest: which vendored component of bunkerweb/src/deps/src is shipped, under which
                                     licence, which file holds the text (a LICENSE file, or the "Copyright and License" section of
                                     its README for the OpenResty modules that have no LICENSE file), the UI libraries, the tools
  windows/licenses/texts/            verbatim texts that cannot come from the sources (WinSW and busybox-w32, which are downloaded
                                     as binaries, ApexCharts and the UI libraries, whose upstream text is not in the repository),
                                     each tied by SHA-256 to the version it was taken from
  <native>/licenses/                 build-native.sh: OpenSSL, the MSYS2 packages behind the shipped DLLs, and (from
                                     build-modsecurity.ps1) the conan packages linked into libModSecurity.dll
  <python>/                          CPython's LICENSE.txt and the licence files that every wheel carries in its *.dist-info

It is also the gate: it fails (exit code 1) when something that is shipped has no licence text, when a text no longer matches the
version it was taken from (the manifest says what to re-read), or when build-native.sh ships a vendored component the manifest does
not know. Things that are only a warning are listed in the notice itself ("no licence text packaged").
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
from dataclasses import dataclass, field
from email.parser import Parser
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
LICENSES = REPO / "windows" / "licenses"
MANIFEST = LICENSES / "components.json"
TEXTS = LICENSES / "texts"
NOTICES = "THIRD-PARTY-NOTICES.md"
LICENSE_FILE = re.compile(r"^(licen[sc]e|licence|copying|copyright|notice|unlicense|authors?)([-_.].*)?$", re.I)


class Problems:
    def __init__(self):
        self.errors, self.warnings = [], []

    def error(self, message):
        self.errors.append(message)

    def warn(self, message):
        self.warnings.append(message)


@dataclass
class Entry:
    section: str
    name: str
    license: str
    version: str = ""
    url: str = ""
    ships: str = ""
    files: list = field(default_factory=list)  # relative to the output directory, '/' separated
    note: str = ""


# ------------------------------------------------------------------------------------------------ helpers
def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read_manifest(path=MANIFEST):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def safe_name(text):
    return re.sub(r"[^A-Za-z0-9._+-]+", "-", text).strip("-") or "x"


def copy_file(source, out, relative, entry=None):
    """Copy one file to <out>/<relative> and record it on the entry."""
    target = out / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
    if entry is not None:
        entry.files.append(relative.as_posix() if isinstance(relative, Path) else relative)
    return target


def write_text(out, relative, text, entry=None):
    target = out / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8", newline="\n")
    if entry is not None:
        entry.files.append(str(relative).replace("\\", "/"))


def extract_section(text, heading):
    """The section of a Markdown file whose heading is `heading` (ATX '# Heading' or setext 'Heading' + '=====' underline), up to the next
    heading. LookupError when there is none. Used for the OpenResty READMEs that carry their BSD text under "Copyright and License"."""
    lines = text.splitlines()
    wanted = heading.strip().lower()
    underline = re.compile(r"^\s*(=+|-+)\s*$")
    start = None
    for i, line in enumerate(lines):
        title = line.strip().lstrip("#").strip().lower()
        if title != wanted:
            continue
        if line.lstrip().startswith("#") or (i + 1 < len(lines) and underline.match(lines[i + 1])):
            start = i
            break
    if start is None:
        raise LookupError(f"no section '{heading}'")
    end = len(lines)
    first = start + (2 if underline.match(lines[start + 1] if start + 1 < len(lines) else "") else 1)
    for j in range(first, len(lines)):
        line = lines[j]
        if re.match(r"^#{1,6}\s", line):
            end = j
            break
        if line.strip() and not underline.match(line) and j + 1 < len(lines) and underline.match(lines[j + 1]):
            end = j
            break
    # navigation of the README ("[Back to TOC](#table-of-contents)"), not part of the licence
    body = "\n".join(line for line in lines[start:end] if not re.match(r"^\s*\[Back to [^\]]*\]\([^)]*\)\s*$", line)).strip()
    if len(body) < 200:
        raise LookupError(f"the section '{heading}' is only {len(body)} characters long, not a licence text")
    return body + "\n"


def extract_block(text, marker, end_marker=None):
    """From the line that contains `marker` to the line that contains `end_marker` (inclusive), or to the end of the file. LookupError when
    the marker is missing. For licence statements that live in the middle or at the end of a source file."""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if marker in line:
            stop = len(lines)
            if end_marker:
                for j in range(i + 1, len(lines)):
                    if end_marker in lines[j]:
                        stop = j + 1
                        break
            block = "\n".join(lines[i:stop]).strip()
            if len(block) < 200:
                raise LookupError(f"the block starting at '{marker}' is only {len(block)} characters long")
            return block + "\n"
    raise LookupError(f"'{marker}' not found")


def split_name_version(label):
    """'Nginx v1.30.8' -> ('Nginx', 'v1.30.8'); 'lua-resty-random (latest commit)' -> ('lua-resty-random', '(latest commit)')."""
    match = re.match(r"^(.*?)\s+(v?\d[^\s]*.*|\(.*\))$", label)
    return (match.group(1), match.group(2)) if match else (label, "")


def deps_index(src):
    """id -> (name with version as deps.json writes it, url) from bunkerweb/src/deps/deps.json."""
    path = src / "deps" / "deps.json"
    index = {}
    if path.is_file():
        data = json.loads(path.read_text(encoding="utf-8"))
        for section in data.values():
            for item in section:
                if isinstance(item, dict) and item.get("id"):
                    index[item["id"]] = (item.get("name", item["id"]), str(item.get("url", "")).removesuffix(".git"))
    return index


def pin_version(name):
    """Version of a tool pin as the pipeline sees it (environment of the step, else the workflow file itself)."""
    env = {"winsw": "WINSW_URL", "busybox-w32": "BUSYBOX_URL"}.get(name)
    text = os.environ.get(env, "") if env else ""
    if not text:
        workflow = REPO / ".github" / "workflows" / "bunkerweb-windows.yml"
        match = re.search(rf"^\s*{env}:\s*(\S+)", workflow.read_text(encoding="utf-8"), re.M) if env and workflow.is_file() else None
        text = match.group(1) if match else ""
    if name == "winsw":
        match = re.search(r"/download/v([\d.]+)/", text)
    else:
        match = re.search(r"FRP-(\d+)-g([0-9a-f]+)", text)
    return match.groups() if match else None


# ------------------------------------------------------------------------------------------------ the parts
def static_text(manifest, name, problems):
    """Path of a verbatim text of windows/licenses/texts, after checking its SHA-256 against the manifest."""
    info = manifest["static_texts"].get(name)
    path = TEXTS / name
    if info is None:
        problems.error(f"windows/licenses/components.json does not list the text {name}")
        return None
    if not path.is_file():
        problems.error(f"windows/licenses/texts/{name} is missing")
        return None
    if sha256(path) != info["sha256"]:
        problems.error(f"windows/licenses/texts/{name} does not match its recorded SHA-256 (it must stay a verbatim copy of {info['source']})")
        return None
    return path


def collect_bunkerweb(manifest, repo, port_license, out, problems):
    entries = []
    entry = Entry("BunkerWeb for Windows", "BunkerWeb", "AGPL-3.0-only", url="https://github.com/bunkerity/bunkerweb",
                  ships="the whole of BunkerWeb (scheduler, UI, API, Lua plugins, core rules)",
                  note="The Windows port and this installer are a modified version of BunkerWeb under the same licence.")
    for source, relative in ((repo / "LICENSE.md", "bunkerweb/LICENSE.md"), (port_license, "bunkerweb/LICENSE-windows-port.txt")):
        if source and Path(source).is_file():
            copy_file(source, out, relative, entry)
        else:
            problems.error(f"the BunkerWeb licence file {source} is missing")
    entries.append(entry)
    return entries


def collect_vendored(manifest, src, out, problems):
    entries = []
    deps = deps_index(src)
    for item in manifest["vendored"]:
        directory = src / "deps" / "src" / item["dir"]
        label, url = deps.get(item.get("deps_id", item["id"]), (item["name"], item.get("url", "")))
        name, version = split_name_version(label)
        entry = Entry("Components compiled into the native binaries", name, item["license"], version=version, url=url, ships=item["ships"], note=item.get("note", ""))
        base = f"vendored/{item['id']}"
        if not directory.is_dir():
            problems.error(f"{item['id']}: {directory} does not exist (BunkerWeb moved or dropped it: update windows/licenses/components.json)")
            continue
        found = 0
        for name in item.get("files", []):
            if (directory / name).is_file():
                copy_file(directory / name, out, f"{base}/{name}", entry)
                found += 1
            else:
                problems.error(f"{item['id']}: {name} is missing in deps/src/{item['dir']} (upstream renamed it? update windows/licenses/components.json)")
        if "extract" in item:
            spec = item["extract"]
            try:
                text = (directory / spec["file"]).read_text(encoding="utf-8", errors="replace")
                section = extract_section(text, spec["heading"])
                header = (f"Extracted verbatim from {spec['file']} of {label} ({url}), section '{spec['heading']}':\n"
                          f"the project has no separate licence file.\n\n")
                write_text(out, f"{base}/LICENSE.extracted.txt", header + section, entry)
                found += 1
            except (OSError, LookupError) as exc:
                problems.error(f"{item['id']}: cannot extract the licence from {spec['file']}: {exc}")
        if "block" in item:
            spec = item["block"]
            try:
                text = (directory / spec["file"]).read_text(encoding="utf-8", errors="replace")
                block = extract_block(text, spec["marker"], spec.get("end_marker"))
                write_text(out, f"{base}/LICENSE-STATEMENT.txt",
                           f"The licence statement inside {spec['file']} of {label} ({url}), verbatim (the project has no separate licence file):\n\n" + block, entry)
                found += 1
            except (OSError, LookupError) as exc:
                problems.error(f"{item['id']}: cannot read the licence statement of {spec['file']}: {exc}")
        for name in item.get("evidence", []):
            if (directory / name).is_file():
                copy_file(directory / name, out, f"{base}/{name}", entry)
                found += 1
            else:
                problems.error(f"{item['id']}: the evidence file {name} is missing in deps/src/{item['dir']}")
        if not found:
            problems.error(f"{item['id']}: no licence text could be collected")
        entries.append(entry)
    return entries


def collect_src_texts(manifest, src, out, problems):
    """Licence files that already ship inside the BunkerWeb tree (OWASP CRS, a UI library), copied to the central place."""
    entries = []
    for item in manifest["bunkerweb_trees"]:
        source = src / item["file"]
        entry = Entry("Shipped inside the BunkerWeb tree", item["name"], item["license"], url=item["url"], ships=item["ships"], note=item.get("note", ""))
        if source.is_file():
            copy_file(source, out, f"bunkerweb-tree/{item['id']}/{source.name}", entry)
        else:
            problems.error(f"{item['id']}: {item['file']} is missing in the BunkerWeb sources (moved? update windows/licenses/components.json)")
        entries.append(entry)
    return entries


def collect_ui(manifest, src, out, problems):
    entries = []
    for item in manifest["ui_libraries"]:
        entry = Entry("Web UI libraries (JavaScript/CSS in ui/app/static/libs)", item["name"], item["license"], version=item["version"],
                      url=item["url"], ships=item["ships"], note=item.get("note", ""))
        check = item.get("check")
        if check:
            path = src / check["file"]
            if not path.is_file() or check["contains"] not in path.read_text(encoding="utf-8", errors="replace"):
                problems.error(
                    f"UI library {item['name']}: {check['file']} no longer says '{check['contains']}', so the licence text of "
                    f"{item['version']} in windows/licenses/texts may not be the one of the shipped version. Read the licence of the new "
                    f"version (ApexCharts changed its licence in 2026), then update windows/licenses/components.json and texts/."
                )
        else:
            entry.note = (entry.note + " " if entry.note else "") + "The version is not stated in the shipped file; the text is that of the version named here."
        for name in item["texts"]:
            path = static_text(manifest, name, problems)
            if path:
                copy_file(path, out, f"ui/{safe_name(item['name'])}/{Path(name).name}", entry)
        entries.append(entry)
    return entries


def collect_tools(manifest, out, problems):
    entries = []
    for item in manifest["tools"]:
        pin = pin_version(item["pin"]) if item.get("pin") else None
        version = item.get("version", "")
        if pin:
            version = f"FRP-{pin[0]}" if item["pin"] == "busybox-w32" else pin[0]
        entry = Entry("Tools shipped as binaries", item["name"], item["license"], version=version, url=item["url"], ships=item["ships"], note=item.get("note", ""))
        if item["pin"] == "busybox-w32" and pin:
            commit = pin[1]
            entry.note += (f" Source code of exactly this binary: https://github.com/rmyorston/busybox-w32/tree/{commit} "
                           f"(archive: https://github.com/rmyorston/busybox-w32/archive/{commit}.tar.gz), also from https://frippery.org/busybox/. "
                           "The binary in the installer is the unmodified upstream build.")
        path = static_text(manifest, item["text"], problems)
        if path:
            copy_file(path, out, f"tools/{safe_name(item['name'])}/{Path(item['text']).name}", entry)
        entries.append(entry)
    return entries


def collect_statements(manifest, out):
    entries = []
    for item in manifest["statements"]:
        entry = Entry(item["section"], item["name"], item["license"], url=item.get("url", ""), ships=item["ships"], note=item["note"])
        entries.append(entry)
    return entries


def read_tsv(path):
    rows = []
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip() and not line.startswith("#"):
                rows.append((line.split("\t") + [""] * 6)[:6])
    return rows


def collect_native(native, out, problems):
    """OpenSSL, the MSYS2 packages and the libModSecurity dependencies, as written by build-native.sh / build-modsecurity.ps1."""
    entries = []
    lic = native / "licenses"
    sources = (("", "native", "Libraries behind the native binaries (MSYS2 packages, OpenSSL)"),
               ("modsecurity", "modsecurity-deps", "Libraries linked into libModSecurity.dll (conan packages)"))
    seen = {"openssl": False, "conan": 0, "msys2": 0, "msys2_texts": 0}
    for sub, folder, section in sources:
        base = lic / sub if sub else lic
        rows = read_tsv(base / "components.tsv")
        if not rows and sub:
            problems.error(f"{base / 'components.tsv'} is missing or empty: libModSecurity.dll statically links third-party libraries "
                           "(Poco, curl, libxml2, ...), whose licence texts must ship (build-modsecurity.ps1 collects them from the conan packages)")
        for kind, name, version, license_, url, textdir in rows:
            entry = Entry(section, name, license_ or "see text", version=version, url=url,
                          ships={"openssl": "nginx.exe (static), openssl.exe, libssl/libcrypto DLLs", "msys2": "DLL/tool of the native build",
                                 "conan": "statically linked into libModSecurity.dll"}.get(kind, ""))
            directory = base / textdir if textdir else None
            files = sorted(p for p in directory.rglob("*") if p.is_file()) if directory and directory.is_dir() else []
            for path in files:
                copy_file(path, out, f"{folder}/{safe_name(name)}/{path.relative_to(directory).as_posix()}", entry)
            if kind == "openssl":
                seen["openssl"] = bool(files)
                if not files:
                    problems.error("OpenSSL: no licence text in the native build output (build-native.sh copies LICENSE.txt from the tarball)")
            elif kind == "conan":
                seen["conan"] += 1 if files else 0
                if not files:
                    problems.warn(f"{name} {version} (libModSecurity): no licence text found in its conan package")
            else:
                seen["msys2"] += 1
                seen["msys2_texts"] += 1 if files else 0
                if not files:
                    problems.warn(f"{name} {version} ({license_}): the MSYS2 package installs no licence text")
            if not files:
                entry.note = "No licence text was packaged by the distributor; see the project URL."
            entries.append(entry)
    if not seen["openssl"]:
        problems.error("the native build lists no OpenSSL licence text")
    if seen["msys2"] == 0:
        problems.error("the native build lists no MSYS2 package although DLLs of MSYS2 packages are shipped (build-native.sh 'licenses' group)")
    elif seen["msys2_texts"] == 0:
        problems.error("none of the MSYS2 packages behind the shipped DLLs came with a licence text (pacman -Ql parsing in build-native.sh?)")
    return entries


def parse_metadata(path):
    message = Parser().parsestr(path.read_text(encoding="utf-8", errors="replace"))
    name, version = message.get("Name", path.parent.name), message.get("Version", "")
    license_ = (message.get("License-Expression") or "").strip()
    if not license_:
        value = " ".join((message.get("License") or "").split())
        if value and len(value) <= 80:
            license_ = value
    if not license_:
        classifiers = [c.split("::")[-1].strip() for c in message.get_all("Classifier", []) if c.startswith("License ::")]
        license_ = " / ".join(c for c in classifiers if c != "OSI Approved") or "see the licence files"
    return name, version, license_, message.get("Home-page") or message.get("Project-URL", "")


def collect_python(python, out, problems):
    entries = []
    cpython = python / "python" / "LICENSE.txt"
    entry = Entry("Python runtime and packages", "CPython", "PSF-2.0", version=(python / "BUILDINFO-python").read_text(encoding="ascii").split("=", 1)[-1].strip()
                  if (python / "BUILDINFO-python").is_file() else "", url="https://www.python.org/", ships="the private Python runtime (usr\\share\\bunkerweb\\python)")
    if cpython.is_file():
        copy_file(cpython, out, "python/cpython/LICENSE.txt", entry)
    else:
        problems.error(f"{cpython} is missing: CPython's licence text must ship with the Python runtime")
    entries.append(entry)
    count = unlicensed = 0
    for site in (python / "deps" / "python", python / "python" / "Lib" / "site-packages"):
        for dist in sorted(site.glob("*.dist-info")) if site.is_dir() else []:
            if not (dist / "METADATA").is_file():
                continue
            name, version, license_, url = parse_metadata(dist / "METADATA")
            item = Entry("Python runtime and packages", name, license_, version=version, url=url,
                         ships="usr\\share\\bunkerweb\\deps\\python" if "deps" in site.parts else "usr\\share\\bunkerweb\\python\\Lib\\site-packages")
            folder = f"python/{safe_name(name)}-{safe_name(version)}"
            for path in sorted(p for p in dist.rglob("*") if p.is_file()):
                relative = path.relative_to(dist)
                if LICENSE_FILE.match(path.name) or "licenses" in relative.parts[:-1]:
                    copy_file(path, out, f"{folder}/{relative.as_posix()}", item)
            count += 1
            if not item.files:
                unlicensed += 1
                item.note = "The wheel carries no licence file; the licence above is what its metadata declares."
                problems.warn(f"Python package {name} {version} ships no licence file")
            entries.append(item)
    if count == 0:
        problems.error(f"no Python package metadata found below {python} (expected deps/python/*.dist-info)")
    return entries


# ------------------------------------------------------------------------------------------------ coverage check
def build_native_directories(build_native):
    """The vendored directories (deps/src/<dir>) that build-native.sh compiles or copies."""
    return sorted(set(re.findall(r"\$D/([A-Za-z0-9_.-]+)", build_native.read_text(encoding="utf-8"))))


def check_coverage(manifest, build_native, problems):
    known = {item["dir"] for item in manifest["vendored"]}
    for directory in build_native_directories(build_native):
        if directory not in known:
            problems.error(f"build-native.sh ships deps/src/{directory}, but windows/licenses/components.json has no licence entry for it "
                           f"(add it to \"vendored\": licence, files or extract)")


# ------------------------------------------------------------------------------------------------ the notice
def render_notices(entries, args, problems):
    lines = ["# Third-party notices", ""]
    release = f"BunkerWeb for Windows {args.version}" + (f" (port revision {args.revision})" if args.revision else "") if args.version else "BunkerWeb for Windows"
    lines += [
        f"{release} is an unofficial Windows build of [BunkerWeb](https://github.com/bunkerity/bunkerweb). It is licensed under the **GNU Affero General Public "
        "License v3** (see `bunkerweb/LICENSE.md`) and contains code of the projects listed below, each under its own licence. "
        "This directory holds the licence text of every one of them.",
        "",
    ]
    if args.source_url:
        tag = f", tag `{args.tag}`" if args.tag else ""
        lines += [f"**Source code.** The complete corresponding source of this build is {args.source_url}{tag} (this repository, including `windows/` and "
                  "the `bunkerweb` submodule at the commit of that tag). The pinned versions of everything that is built from source are in "
                  "`usr\\share\\bunkerweb\\windows\\BUILDINFO`.", ""]
    lines += [
        "**Please read.**",
        "",
        "- **ApexCharts** (web UI charts) is *not* under an open-source licence any more: since its 2026 releases it is dual-licensed (Community licence for "
        "organisations with less than US$2 million annual revenue, paid licences otherwise, OEM licence for redistribution to third parties). BunkerWeb "
        "ships it; the licence text is below. Check that your organisation qualifies, or contact ApexCharts.",
        "- **busybox-w32** is under the GPL v2 (only). The source of the exact binary is named in its entry.",
        "- **IP geolocation data** (`asn.mmdb`, `country.mmdb`) is *IP Geolocation by [DB-IP](https://db-ip.com)* under CC BY 4.0.",
        "",
    ]
    sections = []
    for entry in entries:
        if entry.section not in sections:
            sections.append(entry.section)
    for section in sections:
        group = [e for e in entries if e.section == section]
        lines += [f"## {section}", "", "| Component | Version | Licence | Used for | Licence text |", "|---|---|---|---|---|"]
        for entry in sorted(group, key=lambda e: e.name.lower()):
            name = f"[{entry.name}]({entry.url})" if entry.url.startswith("http") else entry.name
            texts = "<br>".join(f"[{f.rsplit('/', 1)[-1]}]({f})" for f in entry.files[:6])
            if len(entry.files) > 6:
                texts += f"<br>(+{len(entry.files) - 6} more in `{entry.files[0].rsplit('/', 1)[0]}`)"
            if not texts:
                texts = "—"
            note = f" {entry.note}" if entry.note else ""
            lines.append(f"| {name} | {entry.version.replace('|', '/')} | {entry.license.replace('|', '/')} | {entry.ships.replace('|', '/')}{note.replace('|', '/')} | {texts} |")
        lines.append("")
    if problems.warnings:
        lines += ["## Gaps", "", "Components that came without a licence text (their licence is named above and the project URL is the place to read it):", ""]
        lines += [f"- {w}" for w in sorted(set(problems.warnings))]
        lines.append("")
    return "\n".join(lines)


def collect(args, problems):
    manifest = read_manifest(args.manifest)
    src, repo = Path(args.src), Path(args.repo)
    out = Path(args.out)
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    check_coverage(manifest, REPO / "windows" / "build" / "build-native.sh", problems)
    entries = []
    entries += collect_bunkerweb(manifest, repo, args.port_license, out, problems)
    entries += collect_vendored(manifest, src, out, problems)
    entries += collect_src_texts(manifest, src, out, problems)
    entries += collect_ui(manifest, src, out, problems)
    entries += collect_tools(manifest, out, problems)
    entries += collect_statements(manifest, out)
    if not args.sources_only:
        entries += collect_native(Path(args.native), out, problems)
        entries += collect_python(Path(args.python), out, problems)
    write_text(out, NOTICES, render_notices(entries, args, problems))
    return entries


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", help="output directory (usr/share/licenses/bunkerweb of the stage tree)")
    parser.add_argument("--src", required=True, help="patched copy of bunkerweb/src (build/src)")
    parser.add_argument("--repo", default=str(REPO / "bunkerweb"), help="bunkerweb submodule root (LICENSE.md)")
    parser.add_argument("--port-license", default=str(REPO / "LICENSE"), help="LICENSE of this repository")
    parser.add_argument("--native", help="output of build-native.sh")
    parser.add_argument("--python", help="output of build-python.ps1")
    parser.add_argument("--manifest", default=str(MANIFEST))
    parser.add_argument("--sources-only", action="store_true", help="check only what comes from the sources (no native/python output needed)")
    parser.add_argument("--version", default="")
    parser.add_argument("--revision", default="")
    parser.add_argument("--source-url", default=os.environ.get("GITHUB_REPOSITORY") and f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/{os.environ['GITHUB_REPOSITORY']}" or "")
    parser.add_argument("--tag", default="")
    args = parser.parse_args(argv)
    if not args.sources_only and not (args.native and args.python):
        parser.error("--native and --python are required unless --sources-only is given")
    temp = None
    if args.sources_only:
        temp = tempfile.TemporaryDirectory()
        args.out = args.out or str(Path(temp.name) / "licenses")
    elif not args.out:
        parser.error("--out is required")
    problems = Problems()
    try:
        entries = collect(args, problems)
    finally:
        if temp is not None:
            temp.cleanup()
    for warning in sorted(set(problems.warnings)):
        print(f"::warning::{warning}")
    if problems.errors:
        for error in problems.errors:
            print(f"collect-licenses: {error}", file=sys.stderr)
        return 1
    files = sum(len(e.files) for e in entries)
    print(f"{len(entries)} components, {files} licence files{' (sources only)' if args.sources_only else ''}; "
          f"{len(problems.warnings)} warning(s)" + ("" if args.sources_only else f"; written to {args.out}"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
