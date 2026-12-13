#!/usr/bin/env python3
"""Fast, platform independent tests of the Windows port (no Windows, no build needed).

  python windows/build/test-port.py            # everything
  python windows/build/test-port.py -k winffi  # a subset (unittest pattern)

* path rewrite (pathrewrite.py): golden cases, idempotence, what must NOT be touched
* patch series tooling (patchseries.py): lint rules
* tools-watch.py (nightly update check of the pinned tools): finds every pin, version comparison, ignore file
* check-openssl-pin.py: the port's OpenSSL is the version BunkerWeb's images require (match, drift both ways, vanished pin)
* collect-licenses.py: the third-party licence texts of the installer (extraction from READMEs, the manifest against the real
  BunkerWeb sources, the gate on missing texts, the verbatim texts tied to the pinned tools)
* Python isabs shim (python-site/sitecustomize.py) against pathlib's Windows flavour
* Microsoft Defender exclusions: installer (bunkerweb.iss) and `bwctl defender` (bwctl.py) use the same, safe list
* Lua ffi proxy (winffi.lua) with a fake ffi, run in LuaJIT through lupa (skipped, loudly, when lupa is missing;
  set BW_REQUIRE_LUPA=1 to make that an error, CI does)
"""

import importlib.util
import ntpath
import os
import sys
import tempfile
import unittest
from pathlib import Path, PureWindowsPath

BUILD = Path(__file__).resolve().parent
WINDOWS = BUILD.parent
sys.path.insert(0, str(BUILD))

import pathrewrite  # noqa: E402
import patchseries  # noqa: E402


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class PathRewrite(unittest.TestCase):
    def rw(self, text, suffix=".py"):
        return pathrewrite.rewrite_text(text, suffix)[0]

    def test_plain_paths(self):
        self.assertEqual(self.rw('"/etc/bunkerweb/variables.env"'), '"/bunkerweb/etc/bunkerweb/variables.env"')
        self.assertEqual(self.rw("/usr/share/bunkerweb/core"), "/bunkerweb/usr/share/bunkerweb/core")
        self.assertEqual(self.rw("/var/cache/bunkerweb/x /var/tmp/bunkerweb/y"), "/bunkerweb/var/cache/bunkerweb/x /bunkerweb/var/tmp/bunkerweb/y")
        self.assertEqual(self.rw("/var/www/html/index"), "/bunkerweb/var/www/html/index")
        self.assertEqual(self.rw("/etc/nginx/nginx.conf"), "/bunkerweb/etc/nginx/nginx.conf")

    def test_urls_and_templates(self):
        self.assertEqual(self.rw("sqlite:////var/lib/bunkerweb/db.sqlite3"), "sqlite:///" + "/bunkerweb/var/lib/bunkerweb/db.sqlite3")
        self.assertEqual(self.rw("{% if x %}/var/www/html{% endif %}", ".conf"), "{% if x %}/bunkerweb/var/www/html{% endif %}")

    def test_relative_to_something_is_untouched(self):
        for text in ("{{ root }}/etc/bunkerweb/x", "$HOME/etc/bunkerweb", "a/etc/bunkerweb", "~/etc/bunkerweb", "x)/etc/bunkerweb", "my-/etc/bunkerweb"):
            self.assertEqual(self.rw(text), text, text)

    def test_system_paths_are_untouched(self):
        for text in ("/dev/null", "/usr/bin/env", "/etc/os-release", "/proc/uptime", "/var/log/syslog", "/usr/local/etc/nginx/nginx.conf"):
            self.assertEqual(self.rw(text), text)

    def test_idempotent(self):
        once = self.rw('open("/etc/bunkerweb/x"); Path("/", "etc", "bunkerweb"); join(sep, "usr", "share", "bunkerweb")')
        self.assertEqual(self.rw(once), once)

    def test_path_parts_only_in_python(self):
        text = 'join(sep, "usr", "share", "bunkerweb", "core")'
        self.assertEqual(self.rw(text), 'join(sep, "bunkerweb", "usr", "share", "bunkerweb", "core")')
        self.assertEqual(self.rw(text, ".lua"), text)
        self.assertEqual(self.rw('Path("/", "etc", "nginx")'), 'Path("/", "bunkerweb", "etc", "nginx")')

    def test_counts(self):
        _, count = pathrewrite.rewrite_text("/etc/bunkerweb /usr/share/bunkerweb")
        self.assertEqual(count, 2)

    def test_skipped_locations_report(self):
        self.assertEqual(pathrewrite.skipped_locations("/bunkerweb/etc/bunkerweb ok"), [])
        self.assertTrue(pathrewrite.skipped_locations("{{ x }}/etc/bunkerweb"))

    def test_rewrite_tree(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp)
            (src / "common").mkdir()
            (src / "deps").mkdir()
            (src / "common" / "a.py").write_text('p = "/etc/bunkerweb"\r\n', newline="")
            (src / "common" / "b.png").write_bytes(b"/etc/bunkerweb")
            (src / "deps" / "c.py").write_text('p = "/etc/bunkerweb"\n')
            (src / "common" / "skip.py").write_text('p = "/etc/bunkerweb"\n')
            done = pathrewrite.rewrite_tree(src, skip={(src / "common" / "skip.py").resolve()})
            self.assertEqual(done, {"common/a.py": 1})
            self.assertEqual((src / "common" / "a.py").read_bytes(), b'p = "/bunkerweb/etc/bunkerweb"\r\n')  # CRLF kept
            self.assertEqual((src / "deps" / "c.py").read_text(), 'p = "/etc/bunkerweb"\n')
            self.assertEqual((src / "common" / "skip.py").read_text(), 'p = "/etc/bunkerweb"\n')


class PatchSeriesLint(unittest.TestCase):
    GOOD = (
        "From 0000000000000000000000000000000000000000 Mon Sep 17 00:00:00 2001\n"
        "From: A <a@b.c>\nDate: Thu, 1 Jan 2026 00:00:00 +0000\nSubject: [PATCH] A subject\n\n"
        "Why this exists, written so that a reader a year from now understands it.\n\n"
        "Upstream: not submitted\nCheck: grep the symbol\n---\n a.txt | 2 +-\n\n"
        "diff --git a/a.txt b/a.txt\n--- a/a.txt\n+++ b/a.txt\n@@ -1 +1 @@\n-a\n+b\n"
    )

    def lint(self, text):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "x.patch").write_text(text)
            (Path(tmp) / ".patches").write_text("x.patch\n")
            return patchseries.lint(Path(tmp))

    def test_good_patch_passes(self):
        self.assertEqual(self.lint(self.GOOD), [])

    def test_missing_metadata_fails(self):
        self.assertTrue(self.lint(self.GOOD.replace("Upstream: not submitted\n", "")))
        self.assertTrue(self.lint(self.GOOD.replace("Check: grep the symbol\n", "")))
        self.assertTrue(self.lint(self.GOOD.replace("Why this exists, written so that a reader a year from now understands it.", "short")))


class IsabsShim(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = load_module("bw_sitecustomize", WINDOWS / "overlay" / "python-site" / "sitecustomize.py")

    def test_rooted_paths_are_absolute(self):
        original = ntpath.isabs
        ntpath.isabs = self.module._rooted_isabs(original)
        try:
            for path in ("/bunkerweb/x", "\\bunkerweb\\x", "C:/x", "C:\\x", "//server/share"):
                self.assertTrue(ntpath.isabs(path), path)
                self.assertTrue(PureWindowsPath(path).is_absolute(), path)
            self.assertTrue(ntpath.isabs(b"/bunkerweb"))
            for path in ("x", "x/y", "C:x", "", "..\\x"):
                self.assertFalse(ntpath.isabs(path), path)
                self.assertFalse(PureWindowsPath(path).is_absolute(), path)
            self.assertTrue(ntpath.isabs(PureWindowsPath("/x")))
        finally:
            ntpath.isabs = original

    def test_original_is_restorable(self):
        original = ntpath.isabs
        shim = self.module._rooted_isabs(original)
        self.assertTrue(shim("/x"))
        self.assertEqual(original("C:/x"), True)  # the original is untouched by creating the shim


class WinffiLua(unittest.TestCase):
    def test_winffi(self):
        try:
            from lupa.luajit21 import LuaRuntime
        except ImportError:
            try:
                from lupa import LuaRuntime
            except ImportError:
                if os.environ.get("BW_REQUIRE_LUPA"):
                    self.fail("lupa is not installed (pip install lupa)")
                self.skipTest("lupa is not installed (pip install lupa); the winffi tests did not run")
        lua = LuaRuntime(unpack_returned_tuples=True)
        overlay = (WINDOWS / "overlay" / "src" / "bw" / "lua").as_posix()
        chunk = (BUILD / "test-winffi.lua").read_text(encoding="utf-8")
        failures = lua.eval("function(src, dir) return load(src, '@test-winffi.lua')(dir) end")(chunk, overlay)
        self.assertEqual([failure for failure in failures.values()], [])

    def test_wincompat_is_inert_outside_windows(self):
        try:
            from lupa.luajit21 import LuaRuntime
        except ImportError:
            self.skipTest("lupa/LuaJIT is not installed")
        lua = LuaRuntime(unpack_returned_tuples=True)
        overlay = (WINDOWS / "overlay" / "src" / "bw" / "lua").as_posix()
        result = lua.execute(
            "local ffi = require 'ffi'\n"
            f"package.path = '{overlay}/?.lua;' .. package.path\n"
            "local m = require 'bunkerweb.wincompat'\n"
            "return jit.os, next(m) == nil, package.loaded.ffi == ffi"
        )
        jit_os, empty, ffi_untouched = result
        if jit_os != "Windows":
            self.assertTrue(empty)
            self.assertTrue(ffi_untouched)


class DefenderExclusions(unittest.TestCase):
    """The installer's Defender exclusions (bunkerweb.iss) and what `bwctl defender` checks (bwctl.py) are the same list, and stay safe."""

    ISS = WINDOWS / "installer" / "bunkerweb.iss"
    BWCTL = WINDOWS / "overlay" / "share" / "windows" / "bwctl.py"

    @classmethod
    def setUpClass(cls):
        import ast
        import re

        cls.iss = cls.ISS.read_text(encoding="utf-8")
        define = re.search(r'^#define DefenderExclusions "(.*)"$', cls.iss, re.M)
        cls.installer = re.findall(r"'([^']+)'", define.group(1)) if define else []
        tree = ast.parse(cls.BWCTL.read_text(encoding="utf-8"))
        values = [node.value for node in tree.body if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "DEFENDER_EXCLUSIONS" for t in node.targets)]
        cls.bwctl = list(ast.literal_eval(values[0])) if values else []

    def test_lists_are_equal(self):
        self.assertTrue(self.installer, "#define DefenderExclusions not found in bunkerweb.iss")
        self.assertTrue(self.bwctl, "DEFENDER_EXCLUSIONS not found in bwctl.py")
        self.assertEqual(self.installer, self.bwctl)

    def test_only_program_and_signature_folders(self):
        # Python (site-packages, .pth files), the configuration, the data and the logs must stay scanned
        for path in self.installer:
            self.assertTrue(path.startswith("C:\\bunkerweb\\"), path)
            lowered = path.lower()
            for forbidden in ("\\python", "\\etc\\", "\\var\\lib", "\\var\\log", "\\var\\tmp", "\\var\\www"):
                self.assertNotIn(forbidden, lowered, path)
            self.assertNotIn(lowered.rstrip("\\"), ("c:\\bunkerweb", "c:\\bunkerweb\\usr", "c:\\bunkerweb\\usr\\share\\bunkerweb"), path)

    def test_install_and_uninstall_use_the_list(self):
        self.assertIn("Remove-MpPreference -ExclusionPath {#DefenderExclusions}", self.iss)
        self.assertIn("{#StringChange(DefenderExclusions,", self.iss)

    def test_permissions_are_restricted_before_anything_is_excluded(self):
        # an exclusion of a folder that non-administrators can write to would hide what they put there
        body = self.iss[self.iss.index("function PrepareToInstall"):]
        body = body[: body.index("\nend;")]
        self.assertIn("SecureInstallRoot()", body)
        self.assertLess(body.index("SecureInstallRoot()"), body.index("ExcludeFromDefender()"))
        self.assertLess(body.index("exit;"), body.index("ExcludeFromDefender()"))  # a failed ACL step stops the installation


class ToolsWatch(unittest.TestCase):
    """tools-watch.py (nightly update check of the pinned tools): the offline parts."""

    @classmethod
    def setUpClass(cls):
        cls.tw = load_module("bw_tools_watch", BUILD / "tools-watch.py")

    def test_every_pin_is_found(self):
        # if a pin is renamed or reformatted the nightly check must fail loudly, not go quiet
        pins = self.tw.find_pins()
        names = {pin.name for pin in pins}
        self.assertTrue({"winsw", "busybox-w32", "waitress", "openssl", "actions/checkout", "actions/cache"} <= names, names)
        by_name = {pin.name: pin.current for pin in pins}
        self.assertRegex(by_name["winsw"], r"^\d+\.\d+\.\d+$")
        self.assertRegex(by_name["busybox-w32"], r"^\d+$")
        self.assertRegex(by_name["waitress"], r"^\d+\.\d+\.\d+$")
        self.assertRegex(by_name["openssl"], r"^3\.\d+\.\d+$")  # nginx.exe links the 3.x series, build-native.sh refuses anything else
        self.assertNotIn("msys2-openssl", names)  # OpenSSL is built from source since 1.6.19, not taken from MSYS2

    def test_local_actions_are_not_pins(self):
        self.assertFalse([pin for pin in self.tw.find_pins() if pin.name.startswith(".")])

    def test_missing_pin_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".github" / "workflows").mkdir(parents=True)
            (root / ".github" / "workflows" / "w.yml").write_text("jobs: {}\n", encoding="utf-8")
            (root / "windows" / "build").mkdir(parents=True)
            (root / "windows" / "build" / "build-python.ps1").write_text("", encoding="utf-8")
            with self.assertRaises(LookupError) as raised:
                self.tw.find_pins(root)
        self.assertIn("WINSW_URL", str(raised.exception))

    def test_action_versions(self):
        outdated = self.tw.action_is_outdated
        self.assertFalse(outdated("v7", "v7.0.1"))  # a major pin follows its own releases
        self.assertFalse(outdated("v7", "v7.9.0"))
        self.assertTrue(outdated("v7", "v8.0.0"))
        self.assertTrue(outdated("v7.0.1", "v7.0.2"))  # an exact pin follows nothing
        self.assertFalse(outdated("v7.0.2", "v7.0.2"))
        self.assertFalse(outdated("main", "v8.0.0"))  # a branch or a SHA cannot be compared
        self.assertFalse(outdated("5f09fb446" * 4, "v8.0.0"))

    def test_plain_versions(self):
        self.assertTrue(self.tw.version_is_newer("3.0.2", "3.0.10"))  # numeric, not alphabetical
        self.assertFalse(self.tw.version_is_newer("3.0.2", "3.0.2"))
        self.assertFalse(self.tw.version_is_newer("3.0.2", "3.0.2rc1"))

    def test_openssl_series(self):
        newest = self.tw.newest_patch_in_series
        tags = ["openssl-3.5.0", "openssl-3.5.9", "openssl-3.5.10", "openssl-3.5.11-alpha1", "openssl-3.5.0-beta1", "openssl-3.6.5", "openssl-4.1.1", "openssl-3.5"]
        self.assertEqual(newest(tags, "3.5.9"), "3.5.10")  # numeric, not alphabetical: 3.5.10 > 3.5.9
        self.assertEqual(newest(tags, "3.5.10"), "3.5.10")  # prereleases and other series never count
        self.assertEqual(newest(tags, "3.6.1"), "3.6.5")
        self.assertIsNone(newest(["openssl-4.1.1"], "3.5.10"))  # nothing in the series: the lookup reports an error, not an update

    def test_ignore_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ignore"
            path.write_text("# comment\n\nwinsw 2.13.0  # why\nactions/checkout v8.0.0\n", encoding="utf-8")
            self.assertEqual(self.tw.read_ignore(path), {("winsw", "2.13.0"), ("actions/checkout", "8.0.0")})
        # what the repository ships must parse as well
        self.assertIsInstance(self.tw.read_ignore(), set)


class LicenseCollector(unittest.TestCase):
    """collect-licenses.py: the third-party licence texts of the installer, and the gate that keeps them complete."""

    @classmethod
    def setUpClass(cls):
        cls.cl = load_module("bw_collect_licenses", BUILD / "collect-licenses.py")
        cls.manifest = cls.cl.read_manifest()
        cls.repo = WINDOWS.parent
        cls.src = cls.repo / "bunkerweb" / "src"

    def collect(self, tmp, manifest=None, src=None, native=None, python=None, sources_only=True, **extra):
        """Runs the collector the way stage.ps1 does; returns (problems, entries, output directory)."""
        path = Path(tmp) / "manifest.json"
        import json

        path.write_text(json.dumps(manifest or self.manifest), encoding="utf-8")
        out = Path(tmp) / "out"
        argv = ["--manifest", str(path), "--src", str(src or self.src), "--repo", str(self.repo / "bunkerweb"), "--out", str(out)]
        if sources_only:
            argv.append("--sources-only")
        else:
            argv += ["--native", str(native), "--python", str(python)]
        for key, value in extra.items():
            argv += [f"--{key.replace('_', '-')}", value]
        args = self.cl.argparse.ArgumentParser()
        for flag in ("--manifest", "--src", "--repo", "--out", "--native", "--python", "--version", "--revision", "--source-url", "--tag", "--port-license"):
            args.add_argument(flag, default="")
        args.add_argument("--sources-only", action="store_true")
        parsed = args.parse_args(argv)
        parsed.port_license = parsed.port_license or str(self.repo / "LICENSE")
        problems = self.cl.Problems()
        entries = self.cl.collect(parsed, problems)
        return problems, entries, out

    def needs_submodule(self):
        if not (self.src / "deps" / "deps.json").is_file():
            self.skipTest("the bunkerweb submodule is not checked out")

    # ---- the pure helpers
    def test_extract_section_setext_and_atx(self):
        body = "BSD text. " * 40
        setext = f"Intro\n=====\n\nx\n\nCopyright and License\n=====================\n\n{body}\n\n[Back to TOC](#table-of-contents)\n\nSee Also\n========\n\nother\n"
        got = self.cl.extract_section(setext, "Copyright and License")
        self.assertIn("BSD text.", got)
        self.assertNotIn("Back to TOC", got)  # the README's navigation is not part of the licence
        self.assertNotIn("other", got)  # stops at the next heading
        atx = f"# Title\n\ntext\n\n# Licence\n\n{body}\n\n# Author\n\nsomeone\n"
        got = self.cl.extract_section(atx, "Licence")
        self.assertIn("BSD text.", got)
        self.assertNotIn("someone", got)

    def test_extract_section_refuses_what_is_not_a_licence(self):
        with self.assertRaises(LookupError):
            self.cl.extract_section("# Title\n\ntext\n", "Licence")  # no such section
        with self.assertRaises(LookupError):
            self.cl.extract_section("# Licence\n\nMIT\n", "Licence")  # a one-word mention is not a text

    def test_extract_block(self):
        text = "header\n" + "--[[\nThis software is available under 2 licenses\n" + "licence body line\n" * 20 + "--]]\n"
        self.assertTrue(self.cl.extract_block(text, "available under 2 licenses").startswith("This software"))
        with self.assertRaises(LookupError):
            self.cl.extract_block(text, "not there")

    def test_split_name_version(self):
        split = self.cl.split_name_version
        self.assertEqual(split("Nginx v1.30.8"), ("Nginx", "v1.30.8"))
        self.assertEqual(split("lua-resty-random (latest commit)"), ("lua-resty-random", "(latest commit)"))
        self.assertEqual(split("Lua"), ("Lua", ""))

    # ---- the real sources: what port-check.sh relies on after a BunkerWeb upgrade
    def test_manifest_matches_the_bunkerweb_sources(self):
        self.needs_submodule()
        with tempfile.TemporaryDirectory() as tmp:
            problems, entries, out = self.collect(tmp)
            self.assertEqual(problems.errors, [])
            notice = (out / "THIRD-PARTY-NOTICES.md").read_text(encoding="utf-8")
            for word in ("nginx", "LuaJIT", "lua-nginx-module", "ApexCharts", "busybox-w32", "WinSW", "DB-IP"):
                self.assertIn(word, notice)
            # the OpenResty modules without a LICENSE file carry their BSD text in the README: it was extracted, verbatim
            extracted = (out / "vendored" / "lua-nginx-module" / "LICENSE.extracted.txt").read_text(encoding="utf-8")
            self.assertIn("Redistributions in binary form must reproduce", extracted)
            self.assertIn("THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS", extracted)

    def test_every_component_build_native_ships_has_a_licence_entry(self):
        problems = self.cl.Problems()
        self.cl.check_coverage(self.manifest, WINDOWS / "build" / "build-native.sh", problems)
        self.assertEqual(problems.errors, [])
        shipped = self.cl.build_native_directories(WINDOWS / "build" / "build-native.sh")
        self.assertGreater(len(shipped), 30)  # the regex still finds the $D/<dir> uses

    def test_a_new_vendored_component_without_an_entry_fails(self):
        manifest = {**self.manifest, "vendored": [v for v in self.manifest["vendored"] if v["dir"] != "zstd-nginx-module"]}
        problems = self.cl.Problems()
        self.cl.check_coverage(manifest, WINDOWS / "build" / "build-native.sh", problems)
        self.assertEqual(len(problems.errors), 1)
        self.assertIn("zstd-nginx-module", problems.errors[0])

    def test_verbatim_texts_are_unchanged_and_tied_to_the_pinned_tools(self):
        tools = load_module("bw_tools_watch_lic", BUILD / "tools-watch.py")
        pins = {pin.name: pin.current for pin in tools.find_pins()}
        for name, info in self.manifest["static_texts"].items():
            path = self.cl.TEXTS / name
            self.assertTrue(path.is_file(), name)
            self.assertEqual(self.cl.sha256(path), info["sha256"], f"{name} must stay a verbatim copy of {info['source']}")
            binding = info.get("for")
            if binding:
                # bumping WinSW or busybox-w32 must come with a look at its licence text (then update `for` and the hash)
                self.assertEqual(pins[binding["pin"]], binding["version"],
                                 f"{binding['pin']} is now {pins[binding['pin']]}: re-read its licence, refresh windows/licenses/texts/{name} and `for` in components.json")

    def test_ui_library_licence_checks_fail_when_a_library_changes(self):
        self.needs_submodule()
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "src"
            for item in self.manifest["ui_libraries"]:
                if "check" in item:
                    target = fake / item["check"]["file"]
                    target.parent.mkdir(parents=True, exist_ok=True)
                    existing = target.read_text(encoding="utf-8") if target.is_file() else ""  # the DataTables bundle holds three libraries
                    target.write_text(existing + f"/* {item['check']['contains']} */\n", encoding="utf-8")
            apex = fake / "ui/app/static/libs/apexcharts/apexcharts.min.js"
            apex.write_text("/*! ApexCharts v7.0.0 */", encoding="utf-8")  # a BunkerWeb upgrade bumped it
            problems = self.cl.Problems()
            self.cl.collect_ui(self.manifest, fake, Path(tmp) / "o", problems)
            self.assertEqual(len(problems.errors), 1)
            self.assertIn("ApexCharts", problems.errors[0])
            self.assertIn("licence", problems.errors[0])

    # ---- the whole collection, with fake build outputs
    def fake_native(self, tmp, with_openssl=True, with_conan=True, msys2_texts=True):
        native = Path(tmp) / "native"
        lic = native / "licenses"
        rows = []
        if with_openssl:
            (lic / "openssl").mkdir(parents=True)
            (lic / "openssl" / "LICENSE.txt").write_text("Apache License 2.0 ...", encoding="utf-8")
            rows.append("openssl\tOpenSSL\t3.5.10\tApache-2.0\thttps://www.openssl.org/\topenssl")
        for package in ("mingw-w64-ucrt-x86_64-zlib", "mingw-w64-ucrt-x86_64-nolicense"):
            directory = lic / "msys2" / package
            directory.mkdir(parents=True)
            if msys2_texts and "zlib" in package:
                (directory / "zlib").mkdir()
                (directory / "zlib" / "LICENSE").write_text("zlib licence", encoding="utf-8")
            rows.append(f"msys2\t{package}\t1.3-1\tZlib\thttps://zlib.net\tmsys2/{package}")
        (lic / "components.tsv").write_text("\n".join(rows) + "\n", encoding="utf-8")
        if with_conan:
            (lic / "modsecurity" / "poco-1.14.2").mkdir(parents=True)
            (lic / "modsecurity" / "poco-1.14.2" / "LICENSE").write_text("BSL-1.0", encoding="utf-8")
            (lic / "modsecurity" / "components.tsv").write_text("conan\tpoco\t1.14.2\tBSL-1.0\thttps://pocoproject.org\tpoco-1.14.2\n", encoding="utf-8")
        return native

    def fake_python(self, tmp, cpython=True, wheel_license=True):
        python = Path(tmp) / "python"
        (python / "python").mkdir(parents=True)
        if cpython:
            (python / "python" / "LICENSE.txt").write_text("PSF", encoding="utf-8")
        (python / "BUILDINFO-python").write_text("python=3.14.10", encoding="ascii")
        site = python / "deps" / "python"
        for name, version, expr, has_text in (("flask", "3.1.0", "BSD-3-Clause", wheel_license), ("nolicensepkg", "1.0", "MIT", False)):
            dist = site / f"{name}-{version}.dist-info"
            dist.mkdir(parents=True)
            (dist / "METADATA").write_text(f"Metadata-Version: 2.4\nName: {name}\nVersion: {version}\nLicense-Expression: {expr}\n", encoding="utf-8")
            if has_text:
                (dist / "licenses").mkdir()
                (dist / "licenses" / "LICENSE.txt").write_text("BSD", encoding="utf-8")
        return python

    def run_full(self, tmp, **kwargs):
        native = kwargs.pop("native", None) or self.fake_native(tmp)
        python = kwargs.pop("python", None) or self.fake_python(tmp)
        return self.collect(tmp, sources_only=False, native=native, python=python, version="1.6.19", revision="1",
                            source_url="https://github.com/example/bunkerweb-windows", tag="v1.6.19-win1", **kwargs)

    def test_full_collection(self):
        self.needs_submodule()
        with tempfile.TemporaryDirectory() as tmp:
            problems, entries, out = self.run_full(tmp)
            self.assertEqual(problems.errors, [])
            self.assertTrue((out / "native" / "OpenSSL" / "LICENSE.txt").is_file())
            self.assertTrue((out / "native" / "mingw-w64-ucrt-x86_64-zlib" / "zlib" / "LICENSE").is_file())
            self.assertTrue((out / "modsecurity-deps" / "poco" / "LICENSE").is_file())
            self.assertTrue((out / "python" / "cpython" / "LICENSE.txt").is_file())
            self.assertTrue((out / "python" / "flask-3.1.0" / "licenses" / "LICENSE.txt").is_file())
            notice = (out / THIRD_PARTY).read_text(encoding="utf-8")
            self.assertIn("BunkerWeb for Windows 1.6.19 (port revision 1)", notice)
            self.assertIn("https://github.com/example/bunkerweb-windows, tag `v1.6.19-win1`", notice)  # the AGPL source offer names this release
            self.assertRegex(notice, r"OpenSSL\]\(https://www.openssl.org/\) \| 3\.5\.10 \| Apache-2.0")
            self.assertIn("FRP-6354", notice)  # busybox: the version of the pin, and the source of exactly that build
            self.assertIn("github.com/rmyorston/busybox-w32/tree/5f09fb446", notice)
            # packages that come without a text are listed, not hidden
            self.assertIn("nolicensepkg", notice)
            self.assertIn("mingw-w64-ucrt-x86_64-nolicense", notice)
            self.assertEqual(len(problems.warnings), 2)  # the MSYS2 package and the wheel without a text, nothing else

    def test_the_notice_links_only_to_files_that_exist(self):
        self.needs_submodule()
        import re

        with tempfile.TemporaryDirectory() as tmp:
            problems, _, out = self.run_full(tmp)
            notice = (out / THIRD_PARTY).read_text(encoding="utf-8")
            links = {m for m in re.findall(r"\]\(((?!https?:)[^)#]+)\)", notice)}
            self.assertGreater(len(links), 50)
            self.assertEqual([link for link in links if not (out / link).is_file()], [])

    def test_missing_licence_texts_fail_the_gate(self):
        self.needs_submodule()
        cases = {
            "OpenSSL": dict(native=lambda t: self.fake_native(t, with_openssl=False)),
            "libModSecurity": dict(native=lambda t: self.fake_native(t, with_conan=False)),
            "MSYS2": dict(native=lambda t: self.fake_native(t, msys2_texts=False)),
            "CPython": dict(python=lambda t: self.fake_python(t, cpython=False)),
        }
        for label, kwargs in cases.items():
            with self.subTest(label), tempfile.TemporaryDirectory() as tmp:
                resolved = {key: factory(tmp) for key, factory in kwargs.items()}
                problems, _, _ = self.run_full(tmp, **resolved)
                self.assertTrue(problems.errors, f"a build without the {label} licence texts must fail")

    def test_a_moved_licence_source_fails_with_a_message_that_names_the_component(self):
        self.needs_submodule()
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "src"
            (fake / "deps").mkdir(parents=True)
            import shutil

            shutil.copytree(self.src / "deps" / "src" / "nginx", fake / "deps" / "src" / "nginx")
            (fake / "deps" / "src" / "nginx" / "LICENSE").unlink()
            problems, _, _ = self.collect(tmp, src=fake)
            joined = "\n".join(problems.errors)
            self.assertIn("nginx: LICENSE is missing", joined)

    def test_tampered_static_text_fails(self):
        self.needs_submodule()
        manifest = json_copy(self.manifest)
        manifest["static_texts"]["WinSW-MIT.txt"]["sha256"] = "0" * 64
        with tempfile.TemporaryDirectory() as tmp:
            problems, _, _ = self.collect(tmp, manifest=manifest)
            self.assertTrue(any("WinSW-MIT.txt" in e and "SHA-256" in e for e in problems.errors), problems.errors)


THIRD_PARTY = "THIRD-PARTY-NOTICES.md"


def json_copy(value):
    import json

    return json.loads(json.dumps(value))


class OpensslPin(unittest.TestCase):
    """check-openssl-pin.py: the OpenSSL of the port is the version BunkerWeb's images require."""

    @classmethod
    def setUpClass(cls):
        cls.cop = load_module("bw_check_openssl_pin", BUILD / "check-openssl-pin.py")

    SHA = "a" * 64
    NGINX_IMAGE = (
        'FROM nginx:1.30.8-alpine-slim\n'
        'RUN apk add --no-cache "libexpat>=2.11.0-r0" # CVE-1\n'
        'RUN apk add --no-cache "libcrypto3>={v}-r0" "libssl3>={v}-r0" "openssl>={v}-r0" # CVE-2, CVE-3\n'
    )

    def tree(self, tmp, port_version="3.5.10", port_sha=SHA, nginx_floor="3.5.10", others=None, nginx_image=None):
        """A fake repo: the workflow with the pin, and bunkerweb/src with Dockerfiles."""
        root = Path(tmp)
        (root / ".github" / "workflows").mkdir(parents=True)
        lines = ["env:"]
        if port_version is not None:
            lines.append(f'  OPENSSL_VERSION: "{port_version}"')
        if port_sha is not None:
            lines.append(f'  OPENSSL_SHA256: "{port_sha}"')
        (root / ".github" / "workflows" / "bunkerweb-windows.yml").write_text("\n".join(lines) + "\n", encoding="utf-8")
        src = root / "bunkerweb" / "src"
        (src / "bw").mkdir(parents=True)
        text = nginx_image if nginx_image is not None else self.NGINX_IMAGE.format(v=nginx_floor)
        (src / "bw" / "Dockerfile").write_text(text, encoding="utf-8")
        for name, floor in (others or {}).items():
            (src / name).mkdir(parents=True, exist_ok=True)
            (src / name / "Dockerfile").write_text(f'RUN apk add --no-cache "libssl3>={floor}-r0"\n', encoding="utf-8")
        return root, src

    def run_check(self, **kwargs):
        with tempfile.TemporaryDirectory() as tmp:
            root, src = self.tree(tmp, **kwargs)
            return self.cop.check(root, src)

    def test_matching_versions_pass(self):
        errors, warnings, summary = self.run_check()
        self.assertEqual((errors, warnings), ([], []))
        self.assertIn("3.5.10", summary)

    def test_port_behind_bunkerweb_fails_and_names_the_fix(self):
        errors, _, _ = self.run_check(port_version="3.5.9", nginx_floor="3.5.10")
        self.assertEqual(len(errors), 1)
        self.assertIn("BunkerWeb requires OpenSSL 3.5.10", errors[0])
        self.assertIn("this port builds 3.5.9", errors[0])
        self.assertIn("--hash 3.5.10", errors[0])  # the command that prints the lines to put into the workflow

    def test_port_ahead_of_bunkerweb_fails_too(self):
        # "the same version" is exact: a newer patch release than BunkerWeb's floor is a deliberate deviation, not a default
        errors, _, _ = self.run_check(port_version="3.5.11", nginx_floor="3.5.10")
        self.assertEqual(len(errors), 1)
        self.assertIn("this port builds 3.5.11", errors[0])

    def test_other_series_fails(self):
        errors, _, _ = self.run_check(port_version="3.6.5", nginx_floor="3.5.10")
        self.assertEqual(len(errors), 1)

    def test_bunkerweb_without_a_pin_fails_instead_of_passing(self):
        errors, _, summary = self.run_check(nginx_image="FROM nginx:1.30.8-alpine-slim\nRUN apk add --no-cache openssl\n")
        self.assertEqual(len(errors), 1)
        self.assertIn("no longer pins libssl3", errors[0])
        self.assertEqual(summary, "")

    def test_commented_out_pin_is_not_a_pin(self):
        errors, _, _ = self.run_check(nginx_image='# RUN apk add "libssl3>=3.5.10-r0"\nFROM x\n')
        self.assertEqual(len(errors), 1)
        self.assertIn("no longer pins libssl3", errors[0])

    def test_missing_or_malformed_port_pin_fails(self):
        for kwargs in ({"port_version": None}, {"port_sha": None}):
            errors, _, _ = self.run_check(**kwargs)
            self.assertEqual(len(errors), 1, kwargs)
            self.assertIn("not found", errors[0])
        errors, _, _ = self.run_check(port_sha="abc123")
        self.assertTrue(any("not a SHA-256" in error for error in errors), errors)

    def test_other_images_disagreeing_only_warn(self):
        # the nginx image decides, the other images are compared for information
        errors, warnings, _ = self.run_check(others={"ui": "3.5.9", "scheduler": "3.5.10"})
        self.assertEqual(errors, [])
        self.assertEqual(len(warnings), 1)
        self.assertIn("ui/Dockerfile", warnings[0])

    def test_vendored_dependencies_are_not_bunkerwebs_pins(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, src = self.tree(tmp)
            (src / "deps" / "src" / "x").mkdir(parents=True)
            (src / "deps" / "src" / "x" / "Dockerfile").write_text('RUN apk add "libssl3>=1.0.0-r0"\n', encoding="utf-8")
            self.assertEqual(self.cop.check(root, src)[:2], ([], []))

    def test_what_the_repository_ships_is_consistent(self):
        # the real workflow carries the pin in the format both this script and tools-watch.py read
        version, sha = self.cop.read_port_pin()
        self.assertRegex(version, r"^3\.\d+\.\d+$")
        self.assertRegex(sha, r"^[0-9a-f]{64}$")


if __name__ == "__main__":
    unittest.main(verbosity=2)
