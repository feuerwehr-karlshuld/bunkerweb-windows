# BunkerWeb for Windows (unofficial native port)

This directory contains everything needed to build [BunkerWeb](https://github.com/bunkerity/bunkerweb) as a
**native Windows application**. It runs as Windows services, without containers, VMs or WSL.

The BunkerWeb sources are included as the git submodule [`../bunkerweb`](../bunkerweb). **The submodule is never modified.**
Every build copies `bunkerweb/src` and applies the Windows changes to the copy. The GitHub Actions
workflow [`.github/workflows/bunkerweb-windows.yml`](../.github/workflows/bunkerweb-windows.yml)
produces an Inno Setup installer `bunkerweb-<version>-win<N>-x64-setup.exe`.

> **Status:** experimental and unofficial. Bunkerity does not support it. The CI smoke test is meant to install
> the build on a clean Windows Server 2022 runner and proxy a request through it, but this is
> not a substitute for the upstream test suite. The pipeline was still being brought up when this was written, see
> [`../AGENTS.md`](../AGENTS.md#current-state). Validate your own use case before relying on it.

The operator documentation (installation, reverse proxy, Let's Encrypt) is in
[`../README.md`](../README.md). Contributors and coding agents: read [`../AGENTS.md`](../AGENTS.md) first.

---

## How the port works

BunkerWeb consists of:

- **nginx** with OpenResty's Lua modules plus a large amount of Lua code;
- a Python **scheduler** that generates the nginx configuration and runs jobs (Let's Encrypt, blacklists, ...);
- a Flask **web UI**;
- a FastAPI **API**.

All of it is written for Linux. The port keeps BunkerWeb's own code and Linux layout and bridges the gaps:

| Linux | Windows port |
|---|---|
| `/usr/share/bunkerweb`, `/etc/bunkerweb`, `/var/lib/bunkerweb`, ... | Everything lives under one root, `C:\bunkerweb\`, keeping the Linux sub-layout: `C:\bunkerweb\usr\share\bunkerweb`, `C:\bunkerweb\etc\bunkerweb`, `C:\bunkerweb\var\lib\bunkerweb`, ... At build time BunkerWeb's own POSIX paths are rewritten to `/bunkerweb/usr/share/bunkerweb`, `/bunkerweb/etc/bunkerweb`, ... (see below). Windows resolves such drive-less rooted paths against the current drive, and every service runs with working directory `C:\bunkerweb` (on `C:`), so they land in `C:\bunkerweb\...`. Nothing is installed in `C:\usr`, `C:\etc` or `C:\var`. |
| nginx + dynamic modules (OpenResty components) | `nginx.exe` built with MSYS2/GCC (UCRT). All modules are linked **statically**: lua, stream-lua, ndk, lua-upstream, headers-more, cookie-flag, brotli, zstd (against the vendored libzstd, static), ModSecurity-nginx. The response filter order (ModSecurity before brotli/zstd/gzip compress, as `load_module` order gives on Linux since 1.6.18) comes from the modules' own configure scripts; `build-native.sh` fails if it changes. |
| OpenSSL as a shared library used through LuaJIT FFI | OpenSSL is linked into `nginx.exe` (whole archive) and exported, so `ffi.C` finds `SSL_*` / `EVP_*`, as `lua-resty-openssl` expects. |
| libmodsecurity.so | `libModSecurity.dll` built with MSVC 2022 using ModSecurity's own `build/win32` (conan). nginx links it through the plain C API (`msc_*`). |
| `ffi.load("libz.so")`, `package.cpath` `*.so` | `wincompat.lua` translates library names and paths. The Lua C modules are real DLLs that keep their `.so` names. |
| `ffi.C.inet_pton/ntohl/setenv/environ/fopen/flock/open/write/...` (libc functions Windows' `ffi.C` does not see) | `winffi.lua`: `wincompat.lua` installs an `ffi` proxy as `package.loaded["ffi"]`, so every Lua library required afterwards resolves these through ws2_32, the UCRT (`open/write/close/getpid` -> `_open/...`, Linux `O_*` flags translated) or a small `flock`/`fopen` emulation. No call site is patched. |
| `os.rename` over an existing file (Lua) | `wincompat.lua` uses `MoveFileEx(MOVEFILE_REPLACE_EXISTING)`, the semantics of rename(2) (CrowdSec's enforcement checkpoints rely on it since 1.6.18). |
| `io.open(f, "w")` of binary data | `wincompat.lua` adds `b` to every writing mode (text mode would turn `0x0A` into `0x0D 0x0A` and corrupt uploaded archives). |
| `/proc/uptime` (Lua) | served by `wincompat.lua`'s `io.open` from `GetTickCount64` (Python side: patch `sync-tree-...`). |
| `io.popen` / `os.execute` of shell commands | `wincompat.lua` runs them through `busybox sh` (busybox-w32). |
| `kill -HUP <nginx>` (reload), `resty.signal`, `ngx.process.get_master_pid` | nginx for Windows signals through named events `Global\ngx_<signal>_<pid>`. `wincompat.lua` replaces `resty.signal` and `get_master_pid` at runtime; `bwsvc.py` uses the events too. |
| POSIX bits in Python (`fcntl`, `pwd`, `grp`, `os.getuid`, `os.kill(pid, 0)`, `SIGHUP`, ...) | `python-site/` shims, loaded through `sitecustomize`. |
| `Path("/x").is_absolute()` (BunkerWeb's rooted paths without drive, False on Windows since Python 3.13) | `sitecustomize.py` restores the pre-3.13 `ntpath.isabs` (a leading slash counts as absolute); the certbot entry point undoes it. |
| systemd units + `start.sh` / `bunkerweb-scheduler.sh` / `bunkerweb-ui.sh` / `bunkerweb-api.sh` | `share/windows/bwsvc.py`, a Python port of those scripts, started by [WinSW](https://github.com/winsw/winsw) services. Mirrors their 1.6.18 behaviour: env-file keys that change program execution (`PATH`, `PYTHON*`, ... plus `COMSPEC`, `SYSTEMROOT`, ...) are ignored, a preserved configuration that fails to start falls back to the loading configuration once, and database migrations run on a private copy of `alembic.ini`. |
| gunicorn | waitress (web UI) and uvicorn (API). |
| `systemctl reload bunkerweb-scheduler` | `bwctl reload-scheduler`, which uses a named event (ACL: SYSTEM and Administrators) and is mapped to the scheduler's SIGHUP handler. |
| Config generator's libssl probe for `ssl_ecdh_curve` (`find_library("ssl")`, `libssl.so.*`) | Loads the shipped `usr\sbin\libssl-3-x64.dll` (patch `templator-load-the-shipped-libssl-...`). |
| System OpenSSL (`libssl.a` of the distribution is linked into `nginx.exe`) | **Always the version BunkerWeb's own images require** (`libssl3>=X.Y.Z` in `bunkerweb/src/bw/Dockerfile`, 3.5.10 for BunkerWeb 1.6.21~rc1). Built from OpenSSL's official source tarball by `build-native.sh` (`OPENSSL_VERSION` + `OPENSSL_SHA256` in the workflow env) with the UCRT64 GCC of MSYS2, which cannot supply it itself (its archive stops at 3.5.4, its default is 4.x). Static archives go into `nginx.exe`, `openssl.exe` and `libssl-3-x64.dll` / `libcrypto-3-x64.dll` come from the same build. `check-openssl-pin.py` keeps the pin in step with BunkerWeb, see [OpenSSL: the version of BunkerWeb](#openssl-the-version-of-bunkerweb). |
| `DNS_RESOLVERS` default `127.0.0.11` (Docker's DNS) | Public resolvers, the same as the Linux packages (DNS4EU + Cloudflare; one-line replacement in `apply-windows-port.py`, step 3b). |
| `os.replace` over a live generated file | Retried for up to 20 s on `PermissionError` (patch `sync-tree-retry-replacing-...`), because Windows refuses to replace files that another process has open. |

The port is deliberately **layered**, from the most robust against upstream changes to the most fragile
(details and the ledger of every patch: [`patches/README.md`](patches/README.md)):

1. **Runtime shims** (`overlay/`): `wincompat.lua` + `winffi.lua` for Lua (ffi proxy, binary `io.open`, `resty.signal`,
   `get_master_pid`, `/proc/uptime`, busybox `popen`/`execute`) and `python-site/` for Python (POSIX modules,
   `subprocess`, `ntpath.isabs`). Nothing in BunkerWeb's sources is touched for these.
2. **Patch series** (`patches/*.patch`, git format-patch files): the multi-line changes with context. Eleven patches,
   listed in the [ledger](patches/README.md) (HTTP/3 off, the `HEALTHCHECK_PORT` setting, `sync_tree.py`, nginx's
   `configure` on win32, the ModSecurity-nginx `dd()` macro, `free()` in lua-resty-core's shdict, the Templator without
   `fork`, the zstd module's configure script, ...). Every patch states why it exists, its upstream status and how to tell it is obsolete.
3. **One-line replacements** in [`build/apply-windows-port.py`](build/apply-windows-port.py) (anchored and counted): no
   `load_module` lines, the `select` event model, no `reuseport`, `os.uname()` in `nginx.conf`, the early error log
   path for `nginx -t`, `require "bunkerweb.wincompat"` in `init_by_lua`, the `PYTHONPATH` separator and the hook
   interpreter of Let's Encrypt (forward slashes in `sys.executable`).
4. **The installation root** ([`build/pathrewrite.py`](build/pathrewrite.py)): every BunkerWeb-owned absolute path
   (`/etc/bunkerweb`, `/etc/nginx`, `/usr/share/bunkerweb`, `/var/{cache,tmp,lib,log,run}/bunkerweb`, `/tmp/bunkerweb`,
   `/var/www/html`) in `.py`, `.lua`, `.conf`, `.json`, `.modsec` files (and `.sh` helpers of the core plugins) is
   rewritten to the same path below `/bunkerweb`, including paths Python builds from parts
   (`join(sep, "usr", "share", ...)`). System paths (`/dev/null`, `/usr/bin/env`, ...) are left alone. The step lists
   every Linux path it deliberately skipped as a `NOTE`, and fails if key files were not rewritten. Files from
   `overlay/` are not rewritten, they already contain the final paths.

The ModSecurity CMake trim lives in [`build/patch-modsecurity.py`](build/patch-modsecurity.py), so the 20 minute
`modsecurity` build is only invalidated by changes that affect it. Overlay files must not replace upstream files: a
collision fails the build (`OVERLAY_OVERRIDES` in `apply-windows-port.py` lists deliberate exceptions, none today).

All ports of the port can be chosen in `variables.env`: `HTTP_PORT`, `HTTPS_PORT`, `API_HTTP_PORT` and
`HEALTHCHECK_PORT` (the health check port, hardcoded `127.0.0.1:6000` upstream; `bwsvc.py` and `bwctl.py` read the same
keys), and the web UI port, which is the port of `UI_HOST` (`bwsvc.py`; `UI_LISTEN_PORT`/`LISTEN_PORT` in `ui.env`
override it).

When upstream changes, the build fails loudly instead of producing a silently broken package: a patch that no longer
applies, a replacement whose anchor count changed, or a key file the path rewrite no longer reaches. The failure lists
everything at once.

### Fast checks without Windows

`bash windows/build/port-check.sh` (CI: [`port-check.yml`](../.github/workflows/port-check.yml), every push and nightly
against the newest BunkerWeb release, which opens an issue when the port no longer applies) needs only git and Python:

| Check | Script | Finds |
|---|---|---|
| unit tests | `build/test-port.py` (+ `test-winffi.lua`) | regressions in the path rewrite (golden cases), the `isabs` shim, the Lua ffi proxy (fake ffi in LuaJIT through `lupa`), the patch lint, the pin parsing of `tools-watch.py`, the Defender exclusion list (installer = `bwctl`, nothing beyond program/signature folders, ACLs restricted first) |
| licence texts | `build/collect-licenses.py --sources-only` | a shipped component whose licence text moved, a vendored component `build-native.sh` uses that the manifest does not know, a UI library that changed version (its text may not apply), a tampered verbatim text |
| OpenSSL pin | `build/check-openssl-pin.py` | the OpenSSL the port builds differs from the one BunkerWeb's images require (or BunkerWeb stopped pinning one) |
| patch series lint | `build/patchtool.py lint` | patches without reason / `Upstream:` / `Check:` lines |
| apply the port | `build/apply-windows-port.py` | stale patches and anchors, overlay collisions |
| static checks | `build/check-port.py` | every changed file still compiles (Python), parses (LuaJIT, Jinja2, JSON); `wincompat` is first in `init_by_lua`; no `reuseport` left |
| hazard scan | `build/scan-hazards.py` | new Linux-isms (libc symbols, shell commands, native libraries, `fork`, signals, ...) compared with `build/hazards.baseline.txt` |

A third nightly job of the same workflow, `tools-watch` (`build/tools-watch.py`, declined updates in `build/tools-watch.ignore`),
looks at what this repository pins itself rather than at BunkerWeb: every GitHub Action, WinSW, busybox-w32, waitress and the
OpenSSL patch releases of the pinned series (reported, but not taken on its own, see below). It keeps one
issue labelled `tooling-update` current and closes it when nothing is left. Its parsing of the pins is part of the unit tests.

None of this proves that the port *runs*: the smoke test of the main pipeline still does that.


### Directory layout

```
windows/
  build/
    apply-windows-port.py     patch a copy of bunkerweb/src: overlay, patch series, anchored one-line replacements, path rewrite
    pathrewrite.py            the /etc/bunkerweb -> /bunkerweb/etc/bunkerweb rewrite (import-safe, golden-tested)
    patchseries.py            lint + apply of the patch series (git apply, no fuzz)
    patchtool.py              import / export / lint of windows/patches (scratch git repo, 3-way rebase onto a new upstream)
    patch-modsecurity.py      the ModSecurity part of the patch (split off so the modsecurity build cache ignores the rest)
    port-check.sh             the fast checks below, in one command
    test-port.py, test-winffi.lua   unit tests (path rewrite, isabs shim, Lua ffi proxy)
    check-port.py             syntax checks of every file the port changed
    collect-licenses.py       third-party licence texts of the installer + the notice (stdlib only; stage.ps1 runs it); the gate for "every shipped component has its text"
    check-openssl-pin.py      the OpenSSL of the port is the version BunkerWeb's images require (offline; --online / --hash verify a tarball)
    scan-hazards.py, hazards.baseline.txt   new Linux-isms in upstream code, compared with a reviewed baseline
    tools-watch.py, tools-watch.ignore      nightly check for newer releases of the pinned tools and actions
    build-modsecurity.ps1     libModSecurity.dll (MSVC 2022 + conan + CMake)
    build-native.sh           nginx.exe, LuaJIT, cjson/gd, Lua libraries, runtime DLLs (MSYS2 UCRT64)
    build-python.ps1          private CPython + BunkerWeb requirements (+ certbot DNS alias patch)
    prepare-requirements.py   merges BunkerWeb's hashed requirement files (drops uvloop)
    stage.ps1                 assembles the tree that mirrors C:\bunkerweb\
  installer/bunkerweb.iss     Inno Setup 6 script
  licenses/                   components.json (what ships, under which licence, where the text comes from) + texts/ (verbatim texts, SHA-256 in the manifest)
  patches/                    the patch series (*.patch, .patches, BASE) and its ledger (README.md)
  overlay/
    src/bw/lua/bunkerweb/wincompat.lua     Lua compatibility layer (copied into the patched sources)
    src/bw/lua/bunkerweb/winffi.lua        the ffi proxy wincompat.lua installs (libc/winsock/UCRT lookups)
    python-site/                           sitecustomize.py, fcntl.py, pwd.py, grp.py
    share/windows/bwsvc.py                 service runner (nginx, scheduler, ui, api)
    share/windows/bwctl.py                 operator helper (status, reload, logs, ...)
    share/deps/python/bin/certbot          certbot entry point
    bin/bwctl.cmd, bin/bwcli.cmd           command wrappers (C:\bunkerweb\usr\bin is added to PATH)
  service/bunkerweb-*.xml     WinSW service definitions
```

### Installed layout

```
C:\bunkerweb\usr\share\bunkerweb\        BunkerWeb (same layout as the Linux packages) + python\ + windows\ + service\
C:\bunkerweb\usr\sbin\                   nginx.exe, lua51.dll, libModSecurity.dll, OpenSSL/PCRE2/... DLLs
C:\bunkerweb\usr\bin\                    busybox.exe, sh.exe, openssl.exe, sqlite3.exe, luajit.exe, bwctl.cmd, bwcli.cmd
C:\bunkerweb\etc\bunkerweb\              variables.env, scheduler.env, ui.env, api.env, configs\, plugins\   (kept)
C:\bunkerweb\etc\nginx\                  generated nginx configuration
C:\bunkerweb\var\lib\bunkerweb\          db.sqlite3, backups, job data                                      (kept)
C:\bunkerweb\var\cache\bunkerweb\        job cache, Let's Encrypt certificates                               (kept)
C:\bunkerweb\var\log\bunkerweb\          error.log, access.log, scheduler.log, ui.log, service\*.log        (kept)
```

The only things outside `C:\bunkerweb\` are the Windows service registrations, the PATH entry, the firewall rules, the
Microsoft Defender exclusions (task `defender`) and the uninstaller (`%ProgramData%\BunkerWeb\uninstall`).

**Permissions and antivirus.** The services run as LocalSystem, and a new top-level folder below `C:\` lets every user add files. So
`PrepareToInstall` in `bunkerweb.iss` (`SecureInstallRoot`) restricts the whole tree to Administrators and SYSTEM before anything is
extracted: owner Administrators, Users read/execute on `usr\` only, and explicit ACEs below the root reset on every install. Only then does
the `defender` task add the folder exclusions (`#define DefenderExclusions`: `usr\sbin`, `usr\bin`, `service`, `deps\lib`, the CRS data, the
BunkerNet cache). Defender quarantined `nginx.exe` (`Trojan:Win32/Bearfoos.A!ml`), a CRS data file and the BunkerNet report cache on a real
server, all false positives (README 5.1). `bwctl defender`/`bwctl status` compare Defender's exclusions with `DEFENDER_EXCLUSIONS` in
`bwctl.py` and list detections under `C:\bunkerweb`. `test-port.py` keeps both lists equal and only allows program and signature folders. The
smoke test checks the ACLs and the exclusions, and scans the program folders and the installer with fresh signatures
(`MpCmdRun -DisableRemediation`, which ignores exclusions). `build-native.sh` links a VERSIONINFO resource into every binary it compiles
(group "Windows version resources"). Nothing is code-signed; see AGENTS.md "Current state" for the signing assessment.

Windows services:

| Service | Start type | Purpose |
|---|---|---|
| `bunkerweb-nginx` | Automatic | nginx master process (`start.sh` equivalent) |
| `bunkerweb-scheduler` | Automatic (delayed) | configuration generation and jobs (Let's Encrypt, ...) |
| `bunkerweb-ui` | Automatic (delayed) / Disabled | web UI on `127.0.0.1`, port 7000 (the port of `UI_HOST`) |
| `bunkerweb-api` | Manual | optional REST API on `127.0.0.1:8888` |

---

## Building

### On GitHub Actions (normal way)

The workflow runs on `windows-2022` runners:

```mermaid
flowchart TD
    A[modsecurity: MSVC + conan] --> B[native: MSYS2 UCRT64 GCC]
    C[python: CPython + pip] --> D[package: stage + Inno Setup]
    B --> D
    D --> E[smoke-test: install, proxy a request, reload, restart, uninstall]
    E --> F[release: only for tags v*-winN]
```

The smoke test assumes no port number: it picks free TCP ports at run time (random, 20000-29999, test-bound first) for
HTTP, HTTPS, the web UI, the internal API, the health check and the test backend, writes them into `variables.env`, and
checks that the firewall rule, the listeners and the proxied requests use exactly those.

**Triggers:**
- `workflow_dispatch`, where you can set the port revision;
- pushes to `main` that touch `windows/**`, the submodule pointer or the workflow;
- pull requests that touch the same paths;
- tags.

**Artifacts:**
- `installer`: the setup exe and `SHA256SUMS.txt`;
- `stage`: the staged tree, useful to inspect a build;
- `smoke-test-logs`: BunkerWeb logs and the generated nginx configuration from the test install.

**Releases:** created by the `release` job (main only) as `v<bunkerweb-version>-win<N>`, for example `v1.6.17-win1`.
`<bunkerweb-version>` is `bunkerweb/src/VERSION` with `~` written as `-` (git tags cannot contain `~`): BunkerWeb
`1.6.18~rc5` gives `v1.6.18-rc5-win1`, `1.6.18` gives `v1.6.18-win1`. Builds of an upstream pre-release are published as
GitHub *pre-releases* and are never marked latest. The release is only published when the smoke test passes.

The first ModSecurity build compiles its conan dependencies (Poco, libcurl, libxml2, ...) and can take
a long time. They are cached afterwards.

**Build caches:** the three build jobs (`modsecurity`, `native`, `python`) and `package` (the finished installer) cache their output. The cache key is made of the
commit of the `bunkerweb` submodule, the files of this repository that influence that output (port script, build scripts, overlay
files) and `CACHE_VERSION` in the workflow. A run on an unchanged source restores the output instead of rebuilding it, which
turns a repeated run into a few minutes (package + smoke test). Changing the submodule or one of those files rebuilds only the
affected jobs. The caches are saved right after a successful build, so a failing `smoke-test` can be repeated on the same
commit without rebuilding anything. On an installer cache hit the `stage` artifact is not produced. The workflow file itself is
not part of the keys: bump `CACHE_VERSION` to force a full rebuild or after changing how a job builds. Release tags carry their own
port revision, so they rebuild the installer but reuse the `native` and `python` caches. Caches that were not used for 7 days are
evicted by GitHub.

### Locally

There is no supported local build. You can reproduce it on a Windows machine with:

- Visual Studio 2022 Build Tools;
- CMake;
- conan 2;
- MSYS2 with the UCRT64 packages listed in the workflow;
- Python 3.14;
- Inno Setup 6.

Run the same steps as the workflow, in this order:

1. `prepare-src`;
2. `build-modsecurity.ps1`;
3. `build-native.sh` in the UCRT64 shell;
4. `build-python.ps1`;
5. `stage.ps1`;
6. `ISCC`.

---

## Upgrading BunkerWeb

The nightly [`port-check`](../.github/workflows/port-check.yml) already tries the newest upstream release and opens an
issue labelled `upstream-update` when the port no longer applies, so the work usually starts before you look.

1. Move the submodule to the new release tag:
   ```sh
   git -C bunkerweb fetch --tags
   git -C bunkerweb checkout v1.6.20
   git add bunkerweb
   ```
2. Move the patch series with git's 3-way merge (nothing is written to `bunkerweb/`):
   ```sh
   python windows/build/patchtool.py import --force --rev v1.6.20
   #   conflict: resolve in build/patchwork, `git add`, `git rebase --continue`
   python windows/build/patchtool.py export
   ```
   Drop a patch whose `Check:` line says upstream has fixed the problem (`git rebase -i` in the scratch repo).
3. Run `bash windows/build/port-check.sh` (needs `pip install lupa jinja2`). Fix what it reports, in this order of
   preference: a shim in `overlay/`, a pattern in `pathrewrite.py`, a patch, a one-line replacement in
   `apply-windows-port.py`.
   It also compares the OpenSSL version of the port with the one BunkerWeb's images require; when that fails, follow
   [OpenSSL: the version of BunkerWeb](#openssl-the-version-of-bunkerweb) (two lines in the workflow, checked against the official tarball).
4. Read the **hazard scan** report: every new line is something upstream now does that nobody has looked at on Windows
   (a new libc function, shell command, native library, `fork`, signal, text-mode write, ...). Decide whether it needs
   a shim or patch; then refresh the baseline with `python windows/build/scan-hazards.py build/src --update` and commit it with the
   fix.
5. Push and let the main workflow run (it is the only place that runs the port): the smoke test decides.

Things that usually need attention on upgrades, which no Linux-side check can see:

- new dependencies in `src/deps/deps.json` (nginx modules or Lua libraries in `build-native.sh`);
- new Python requirements without Windows wheels;
- changes of how nginx is started, reloaded or health-checked;
- changes of the Linux service scripts (`src/linux/scripts/*.sh`, `src/common/helpers/utils.sh`) that `bwsvc.py` ports;
- a changed `load_module` order or new filter modules in `nginx.conf` (the static build gets its filter order from the module configs).

The 1.6.17 -> 1.6.18-rc5 upgrade needed: zstd (library + nginx module) in `build-native.sh`, the CrowdSec checkpoint
shims (`open/write/close/getpid`, `os.rename`), the new stream `reuseport` variable in `apply-windows-port.py`, the
Templator patch rebased onto upstream's explicit `fork` context, the 1.6.18 changes of `start.sh`/`bunkerweb-scheduler.sh`
in `bwsvc.py`, and release tags without `~`.

The 1.6.18-rc5 -> 1.6.18 upgrade needed nothing but the submodule move: the patches rebased without conflicts (only `BASE`
changed), `src/deps`, requirements, nginx/Lua sources and the Linux service scripts are identical, and the hazard baseline
was unchanged. Upstream changed Python only (blacklist job, scheduler push handling, UI easy mode, a version-stamp migration).

The 1.6.18 -> 1.6.19-rc1 upgrade rebased all 11 patches without conflicts (`BASE` updated to `v1.6.19-rc1`). Upstream
bumped vendored nginx to 1.30.8 (`build-native.sh` compiles `$D/nginx`), added `nginx-1.30.7` only for Fedora/Docker
and `-Wl,-Bsymbolic` for Linux `zlib`, changed `Database.py` / `model.py` / migrations, chunked large host lists in
`*.modsec-crs`, and added `skip_unchanged` in `pushswap.lua` / `api.lua` (which triggers on Windows because `INTEGRATION`
is `Linux`, shelling out via `busybox` to `sh`, `stat`, `readlink`, `printf`, `find`, `chmod`; `hazards.baseline.txt`
updated after review, and `chmod`/`stat`/`readlink`/`printf` added to the smoke test's busybox applet check).

The 1.6.19-rc1 -> 1.6.19 upgrade (via rc2) rebased all 11 patches without conflicts (only hunk offsets and `BASE` changed). It
needed two things: (1) upstream replaced the Let's Encrypt hook invocation with `hook_command()` (interpreter + script through
`shlex.quote`), so the two hook replacements of `apply-windows-port.py` became one that only turns the backslashes of
`sys.executable` into forward slashes (`shlex.quote` would single-quote a backslash path, which `cmd.exe` does not understand);
(2) the `DNS_RESOLVERS` default of the Linux packages moved from Quad9/Google to DNS4EU/Cloudflare, so step 3b and the
`bwsvc.py` defaults follow. No change in `src/deps` apart from libinjection (a plain C file list, built like before), no
new requirements, no change to the nginx/Lua loading order; new Lua/conf: `$bw_log_user` and `$auth_user` maps, the `dns_failures`
shared dict, `mtls_cache_digest` in the session-cache zone name (read-only listing of `var\cache\bunkerweb\mtls`), ALTCHA
templates. The hazard baseline only gained a false positive (`mtls.lua`, a log string).

The 1.6.19 -> 1.6.20 upgrade rebased all 11 patches without conflicts (only `BASE` changed). Upstream bumped vendored nginx
from 1.30.8 to 1.30.9 (`build-native.sh` compiles `$D/nginx`; `nginx-1.30.8` was added only for Fedora 44/45 and
`nginx-1.30.6`/`1.30.7` dropped), added `sqlite-libs>=3.54.1-r0` to its Alpine Docker images (on Windows, `sqlite3.exe`
comes from MSYS2's floating `sqlite3` package and Python uses bundled CPython 3.14), and added the 1.6.20 version-stamp
migrations (`Database.py`, `model.py`, 4 alembic files). OpenSSL stayed at 3.5.10, and no requirements, settings,
templates, Lua files, Linux scripts, anchored replacements or hazard baseline entries changed.

The 1.6.20 -> 1.6.21-rc1 upgrade rebased 10 of 11 patches cleanly and had one conflict in `common/gen/Templator.py`
(`templator-render-in-one-worker-thread-instead-of-forked.patch`): upstream added `initializer=self._init_worker` to set
`Templator._worker = self` for `@staticmethod _render_server_batch`, so `ThreadPoolExecutor(max_workers=1,
initializer=self._init_worker)` keeps it. Upstream updated `headers-more-nginx-module` (v0.42), `lua-resty-mlcache` (v2.8.0),
`lua-resty-openssl` (v1.10.1), `lua-resty-session` (v4.5.1), `lualogging` (v1.8.3), `mbedtls` (v4.3.0), `modsecurity-nginx`,
`zstd` (v1.6.0), and Python requirements (`certbot` 5.10.0, `fastapi` 0.163.2, etc.), and added `safe-fs.sh` to the Linux
service scripts. OpenSSL stayed at 3.5.10, `settings.json` did not change, and `hazards.baseline.txt` was updated for the
moved `crowdsec/.../iputils.lua`, `plugins.py` `is_absolute()`, `metrics.lua` string, `lua-resty-openssl` dev script, and
`scheduler/main.py` `write_text`.

### OpenSSL: the version of BunkerWeb

**The rule:** the port always builds the OpenSSL version that BunkerWeb's own images require, so that the TLS library under
`nginx.exe`, `lua-resty-openssl` and the `openssl` CLI is the one BunkerWeb is built and tested with. Not the newest, not what MSYS2 happens
to offer, not an LTS we like better: the same.

**Where BunkerWeb says which version it uses.** `bunkerweb/src/bw/Dockerfile` (the nginx image, the one that decides) and the scheduler, ui,
api, autoconf and all-in-one Dockerfiles install `"libcrypto3>=3.5.10-r0" "libssl3>=3.5.10-r0" "openssl>=3.5.10-r0"` from Alpine, with a CVE
comment, whenever a security release makes Alpine's default too old. The floor is the version BunkerWeb ships and tests with. (The Linux
packages use the distribution's own `libssl-dev`, which carries no version.)

**Where the port says it.** `OPENSSL_VERSION` and `OPENSSL_SHA256` in the `env` block of
`.github/workflows/bunkerweb-windows.yml`. `build/build-native.sh` downloads that release from GitHub (fallback: openssl.org), verifies the
SHA-256, builds it with MSYS2's UCRT64 GCC into a private directory and takes the headers, the static archives (linked into `nginx.exe`),
`openssl.exe`, `openssl.cnf` and the two DLLs from there, never from the MSYS2 prefix. At the end of the script `nginx -V` must say
`built with OpenSSL <version>` and the shipped DLLs must be the built ones; the smoke test checks the installed `openssl.exe` and
`nginx.exe` again. Why not a MSYS2 package: its archive stops at 3.5.4 (BunkerWeb needs 3.5.10), and the default moved to 4.x.

**What enforces it.** `build/check-openssl-pin.py` runs in `port-check.sh`, therefore on every push and in the nightly `upstream-watch` against the newest
BunkerWeb release. It fails when the two versions differ (in either direction), when BunkerWeb stops pinning `libssl3` in the nginx image
(then there is no version to follow, and a human has to decide the new source of truth), or when the hash is malformed. The nightly
`tools-watch` additionally lists newer *patch* releases of the pinned series, so that a security release does not go unnoticed; it never
changes the pin, and never proposes another series.

**When BunkerWeb raises its floor** (a new BunkerWeb release, or the nightly `upstream-update` issue):

1. `python windows/build/check-openssl-pin.py` names the version BunkerWeb requires now.
2. `python windows/build/check-openssl-pin.py --hash <that version>` downloads the release from GitHub *and* openssl.org, requires that both
   tarballs are identical and equal to the `.sha256` file OpenSSL publishes, and prints the two lines:
   ```yaml
   OPENSSL_VERSION: "3.5.11"
   OPENSSL_SHA256: "<64 hex digits>"
   ```
   Put them into the workflow `env`, together. (Never copy a hash from an issue or a guess.)
3. Same series (`3.5.x`): that is all, the native cache key contains `OPENSSL_SHA256`, so `nginx.exe` is rebuilt. Read the OpenSSL release
   notes (`NEWS.md` of the branch) for changes that touch what the port uses: the `ssl_ecdh_curve` probe (`SSL_CTX_ctrl`), `openssl.exe`
   options used by the jobs (`req`, `x509`, `crl`, `pkcs7`), CRL checking for mTLS.
4. **Another series** (BunkerWeb moves to 3.6, 4.0, ...): `build-native.sh` refuses everything but `3.x`, because the `libssl-3*.dll` globs, the Templator
   patch and the DLL names (`libssl-3-x64.dll`) assume the 3 series; a new major also needs a look at nginx, lua-nginx-module and
   lua-resty-openssl (`OPENSSL_4X` exists), at `OPENSSL_CONF`/`openssl.cnf`, and at the `--online` hash check. Do that deliberately, then relax the guard.
5. `bash windows/build/port-check.sh`, then CI: the `native` job is the first place that builds OpenSSL, and its log shows the version
   line and the `nginx -V` check.

**Deviating on purpose** (taking a security release before BunkerWeb does) is possible, but it is a decision against the rule: change the pin and
`check-openssl-pin.py` will fail on purpose; say in `AGENTS.md` "Current state" why, and what has to happen to return to lockstep.

Known limits of this setup (all CI-only): OpenSSL is compiled with the MSYS2 GCC and configured as `mingw64 shared no-tests no-docs`
(`--prefix=/bunkerweb/usr --openssldir=ssl`, so `OPENSSLDIR` is the rooted path `/bunkerweb/usr/ssl`, like every other path of the port; the services
also set `OPENSSL_CONF=C:\bunkerweb\usr\ssl\openssl.cnf`). The engines and the legacy provider are built but not shipped, as with the MSYS2 package before.

---

## Known limitations

- **Single nginx worker, `select()` event model.** nginx for Windows does not scale like nginx on Linux. Each worker
  is limited to about 4096 sockets (`FD_SETSIZE=4096` at build time). That is plenty for a typical on-premise
  reverse proxy, but not for high-traffic sites.
- **No HTTP/3 / QUIC**, no `reuseport`. nginx has no `http_v3_module` here, so the `http3` directive, `listen ... quic` and `$http3` are unknown: the patch `switch-http-3-quic-off-for-good` disables the templates' HTTP/3 blocks and gives the limiter an empty HTTP/3 key.
- **Not built:** luasocket, luasec and `lua-resty-signal`. BunkerWeb's core plugins do not need them, but third-party
  plugins might.
- **ModSecurity** is built from the vendored v3 sources with MSVC. The OWASP CRS is included. Performance on
  Windows has not been profiled.
- **Paths are fixed to `C:\bunkerweb`** (drive `C:`). Paths you write yourself (in `variables.env`, custom configs, plugins)
  must use `C:/bunkerweb/...` or `/bunkerweb/...`: only BunkerWeb's built-in defaults are rewritten at build time.
- **External plugins** that execute Linux binaries or shell scripts will not work unless busybox provides the tool.
- **Not code-signed.** Antivirus products may flag the binaries (false positives); the installer excludes its program folders from
  Microsoft Defender (task `defender`), other products need the exclusions by hand (README 5.1).
- **Unofficial:** do not open issues at bunkerity/bunkerweb for problems of this port.

## Licence

BunkerWeb is licensed under the **GNU Affero General Public License v3.0** (see
[`../bunkerweb/LICENSE.md`](../bunkerweb/LICENSE.md)). The Windows port is a modified version of BunkerWeb and is
distributed under the same licence.

If you distribute the installer, or let users interact with a modified BunkerWeb over a network, you must offer
the **complete corresponding source**. That source is this repository, including `windows/` and the
workflow, at the commit or tag the installer was built from, together with the referenced `bunkerweb`
submodule commit.

Keep this repository public, or provide the source in another way, whenever you distribute builds.

### Third-party licence texts in the installer

The installer carries code of many projects under their own licences (nginx and the OpenResty modules, OpenSSL, LuaJIT, ModSecurity and the libraries it
links, the MSYS2/MinGW libraries behind the DLLs, WinSW, busybox-w32, CPython and every Python package, the web UI's JavaScript libraries, ...). Apache-2.0,
the BSD and MIT licences, the GPL and CC BY ask whoever redistributes binaries to pass the licence text (and sometimes an attribution or the source) on, so
**the installer ships all of them**, below `C:\bunkerweb\usr\share\licenses\bunkerweb\`:

- `THIRD-PARTY-NOTICES.md`: the index. One table per group (what it is, version, licence, what it is used for, a link to the text), the AGPL source offer for
  this release, and the points that need a human to read them (below).
- one folder per group: `bunkerweb\` (AGPLv3), `vendored\` (what `build-native.sh` compiles), `native\` (OpenSSL, the MSYS2 packages),
  `modsecurity-deps\` (the conan packages linked into `libModSecurity.dll`), `python\` (CPython, every wheel's licence files), `ui\` (the web UI libraries),
  `tools\` (WinSW, busybox-w32), `bunkerweb-tree\` (OWASP CRS, topojson-client).

**How it is assembled** (all of it in `build/collect-licenses.py`, run by `stage.ps1` with the private CPython; stdlib only):

| Component | Where the text comes from |
|---|---|
| vendored sources (`bunkerweb/src/deps/src`) | the component's `LICENSE`/`COPYING` file; for the OpenResty modules that have none, the "Copyright and License" section of their README, extracted verbatim; `lbase64` and `luajit-geoip` have their own statements |
| OpenSSL | `LICENSE.txt` of the tarball that was built (`build-native.sh`) |
| MSYS2 libraries behind the shipped DLLs | the files each owning package installs below `share/licenses` (`pacman -Qo`/`-Ql` in `build-native.sh`), plus name, version and licence from `pacman -Qi` |
| libModSecurity's static dependencies | `<package folder>\licenses` of every conan package of the build (`build-modsecurity.ps1`, from `conan install --format=json`) |
| CPython and Python packages | `LICENSE.txt` of the runtime, the licence files in each `*.dist-info` |
| WinSW, busybox-w32, the UI libraries, ApexCharts | verbatim texts in `windows/licenses/texts/`, each with its SHA-256 and source in `windows/licenses/components.json` |

`windows/licenses/components.json` is the hand-maintained manifest: which vendored component is shipped, its licence, which file holds the text. It is **also a gate**:
`collect-licenses.py` fails the package job when something that ships has no licence text, when a text no longer matches the version it was taken from, or when
`build-native.sh` compiles a `deps/src/<dir>` the manifest does not know. `port-check.sh` runs the source part of it (`--sources-only`) on every push and in the
nightly `upstream-watch`, so a BunkerWeb upgrade that moves a licence file, adds a nginx module or a Lua library, or bumps a UI library shows up there first.

**What to do on a change:**

- *New vendored component* (BunkerWeb added a module or library, `build-native.sh` uses a new `$D/<dir>`): add it to `"vendored"` (licence from its text; `files`, or
  `extract` for a README section, or `block` for a statement inside a source file). The check names the directory.
- *A UI library or ApexCharts changed version* (the check string in `"ui_libraries"` no longer appears in the file): read the licence of the new version (ApexCharts
  changed its licence in 2026), fetch the text from the npm tarball of **that** version into `windows/licenses/texts/ui/`, update the entry (`version`, `check`, `texts`) and
  the SHA-256 in `static_texts`. A unit test ties the WinSW/busybox-w32 texts to their pins in the workflow, so bumping either also needs a look at its licence.
- *New Python dependency*: nothing, wheels bring their own files (the notice lists the ones that do not, under "Gaps").
- Static texts are verbatim: `.gitattributes` marks `windows/licenses/texts/**` as `-text`, edit them only by replacing them with a fresh copy and updating the hash.

**Things that need a human decision** (they are repeated at the top of the notice):

- **ApexCharts 6.x** (web UI) is no longer open source: a Community licence for organisations with less than US$2M annual revenue, paid licences otherwise, an OEM
  licence for redistribution. It comes from upstream BunkerWeb and cannot be changed here (`bunkerweb/` is read-only); the text ships and is flagged. If the licence
  does not fit your organisation, tell BunkerWeb, or see the "Not open source" note in `AGENTS.md`.
- **busybox-w32** is GPL v2 only: the notice names the source of the exact binary (the pinned commit), which is the offer for the source.
- **DB-IP Lite** databases (CC BY 4.0) need the attribution that the notice carries.
- The Microsoft Visual C++ runtime DLLs next to `libModSecurity.dll` are Microsoft's redistributable code, not open source; they are listed with the licence terms URL.

Bundled third-party components, in short (the notice is the complete list): nginx (BSD-2), the OpenResty modules (BSD-2), LuaJIT (MIT), OpenSSL (Apache-2.0),
ModSecurity (Apache-2.0), OWASP CRS (Apache-2.0), CPython (PSF), busybox-w32 (GPLv2), WinSW (MIT), the MSYS2/MinGW runtime libraries (various).
