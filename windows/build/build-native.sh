#!/usr/bin/env bash
# BunkerWeb for Windows - native build (MSYS2 UCRT64 shell, GCC + UCRT)
#
# Builds from the *patched copy* of bunkerweb/src (see apply-windows-port.py):
#   * OpenSSL, from the official source tarball, in the version BunkerWeb's own images require (OPENSSL_VERSION/OPENSSL_SHA256
#     from the workflow env, checked against BunkerWeb by check-openssl-pin.py): static libs for nginx.exe, openssl.exe, DLLs
#   * LuaJIT (lua51.dll)
#   * nginx.exe with every module BunkerWeb loads dynamically on Linux linked in statically:
#     ngx_devel_kit, lua-nginx-module, stream-lua-nginx-module, lua-upstream-nginx-module,
#     headers-more, cookie-flag, brotli, zstd, ModSecurity-nginx (against the MSVC-built libModSecurity.dll)
#   * Lua C modules: cjson, gd
#   * pure Lua libraries (lua-resty-*, lualogging, geoip, base64, ffi-zlib, ...)
#   * runtime DLLs and tools (openssl.exe, sqlite3.exe, libmagic)
#
# Usage: build-native.sh <patched-src> <modsecurity-dir> <out-dir>
#   <modsecurity-dir> contains libModSecurity.dll (output of build-modsecurity.ps1)
#   Environment: OPENSSL_VERSION, OPENSSL_SHA256 (set by the workflow, required)
#
# Output layout (<out-dir>):
#   sbin/        nginx.exe, lua51.dll, all runtime DLLs (incl. libModSecurity + MSVC CRT)
#   bin/         openssl.exe, sqlite3.exe (+ DLLs they need are in sbin, both dirs are in PATH)
#   deps/lib/    libmaxminddb.so, lua/ (Lua modules, cjson.so, gd.so, libz.so)
#   ssl/         openssl.cnf
#   licenses/    components.tsv + licence texts of OpenSSL, the MSYS2 packages and libModSecurity's dependencies (collect-licenses.py)
#   misc/        magic.mgc
#   nginx-conf/  mime.types
#   BUILDINFO    versions

set -euo pipefail

if [ "$#" -ne 3 ]; then
	echo "usage: $0 <patched-src> <modsecurity-dir> <out-dir>" >&2
	exit 2
fi

SRC="$(cd "$1" && pwd)"
MODSEC="$(cd "$2" && pwd)"
mkdir -p "$3"
OUT="$(cd "$3" && pwd)"
D="$SRC/deps/src"
WORK="$OUT/.work"
NPROC="$(nproc)"
PREFIX_UCRT="${MINGW_PREFIX:-/ucrt64}"

LUA_OUT="$OUT/deps/lib/lua"
mkdir -p "$OUT/sbin" "$OUT/bin" "$LUA_OUT/resty" "$OUT/ssl" "$OUT/misc" "$OUT/nginx-conf" "$WORK"

# GCC >= 14 turns these into errors by default, the vendored C sources predate that
RELAXED_CFLAGS="-Wno-error=incompatible-pointer-types -Wno-error=int-conversion -Wno-error=implicit-function-declaration"

group() { echo "::group::$*"; }
endgroup() { echo "::endgroup::"; }

[ -f "$SRC/WINDOWS_PORT" ] || { echo "$SRC is not a patched copy (run apply-windows-port.py first)" >&2; exit 1; }
[ -f "$MODSEC/libModSecurity.dll" ] || { echo "libModSecurity.dll not found in $MODSEC" >&2; exit 1; }

# ------------------------------------------------------------------------------------- OpenSSL (BunkerWeb's version, from source)
: "${OPENSSL_VERSION:?OPENSSL_VERSION is not set (it comes from the workflow env)}"
: "${OPENSSL_SHA256:?OPENSSL_SHA256 is not set (it comes from the workflow env)}"
group "OpenSSL $OPENSSL_VERSION (built from source)"
# The port runs the OpenSSL that BunkerWeb's images are built with (their Dockerfiles require libssl3>=X.Y.Z, the pin in the
# workflow follows it, windows/build/check-openssl-pin.py enforces that). MSYS2 cannot supply it: its archive stops at 3.5.4 and its
# default is 4.x, so the official tarball is built here with MSYS2's UCRT64 GCC (OpenSSL's NOTES-WINDOWS.md, "Native builds using MinGW").
#
# The result lives in a private directory and is picked explicitly (include path, library files, DLLs): nothing may be taken from
# $PREFIX_UCRT, which can contain another OpenSSL as a dependency of some package. The checks at the end of the script prove it.
#
# --prefix/--openssldir are POSIX style on purpose: Configure decides with file_name_is_absolute() whether --openssldir is relative to
# the prefix, and a drive letter (C:/...) counts as relative. OPENSSLDIR therefore becomes /bunkerweb/usr/ssl, a rooted path that
# Windows resolves against the drive of the working directory (C:, see AGENTS.md rule 5), and it is where the installer puts
# openssl.cnf (the services also set OPENSSL_CONF explicitly). --libdir=lib because the mingw64 target defaults to lib64.
case "$OPENSSL_VERSION" in
	3.[0-9]*.[0-9]*) ;;
	*)
		echo "BunkerWeb requires OpenSSL $OPENSSL_VERSION, but this port is built for the OpenSSL 3 series (libssl-3*.dll globs below, the Templator patch)." >&2
		echo "Adapt the build to the new major (see 'OpenSSL: the version of BunkerWeb' in windows/README.md) before changing OPENSSL_VERSION." >&2
		exit 1
		;;
esac
OSSL_TARBALL="$WORK/openssl-$OPENSSL_VERSION.tar.gz"
OSSL_SRC="$WORK/openssl-src"
OSSL_STAGE="$WORK/openssl-stage"
OSSL_FETCHED=""
for url in \
	"https://github.com/openssl/openssl/releases/download/openssl-$OPENSSL_VERSION/openssl-$OPENSSL_VERSION.tar.gz" \
	"https://www.openssl.org/source/openssl-$OPENSSL_VERSION.tar.gz"; do
	rm -f "$OSSL_TARBALL"
	if curl -fsSL --retry 5 --retry-delay 5 -o "$OSSL_TARBALL" "$url" && echo "$OPENSSL_SHA256  $OSSL_TARBALL" | sha256sum -c -; then
		OSSL_FETCHED="$url"
		break
	fi
	echo "download or checksum of $url failed" >&2
done
[ -n "$OSSL_FETCHED" ] || { echo "could not get openssl-$OPENSSL_VERSION.tar.gz with the SHA-256 $OPENSSL_SHA256" >&2; exit 1; }
echo "OpenSSL $OPENSSL_VERSION from $OSSL_FETCHED"
rm -rf "$OSSL_SRC" "$OSSL_STAGE"
mkdir -p "$OSSL_SRC" "$OSSL_STAGE"
tar xzf "$OSSL_TARBALL" -C "$OSSL_SRC" --strip-components=1
(
	cd "$OSSL_SRC"
	# shared + static: nginx.exe links the static archives, openssl.exe and the config generator's libssl probe use the DLLs.
	# Default features, as upstream's packages (no no-legacy/no-engine): the engine and legacy modules are built but not shipped.
	perl Configure mingw64 shared no-tests no-docs --prefix=/bunkerweb/usr --libdir=lib --openssldir=ssl
	make -j"$NPROC" build_sw
	make install_sw install_ssldirs DESTDIR="$OSSL_STAGE"
)
OSSL="$OSSL_STAGE/bunkerweb/usr"
OSSL_INC="$(cygpath -m "$OSSL/include")"
OSSL_LIB="$(cygpath -m "$OSSL/lib")"
OSSL_BIN="$OSSL/bin"
for file in "$OSSL/include/openssl/ssl.h" "$OSSL/lib/libssl.a" "$OSSL/lib/libcrypto.a" "$OSSL_BIN/openssl.exe" \
	"$OSSL_BIN/libssl-3-x64.dll" "$OSSL_BIN/libcrypto-3-x64.dll" "$OSSL/ssl/openssl.cnf"; do
	[ -f "$file" ] || { echo "the OpenSSL build did not produce $file" >&2; find "$OSSL_STAGE" -type f | head -50 >&2; exit 1; }
done
OPENSSL_VERSION_LINE="$("$OSSL_BIN/openssl.exe" version | tr -d '\r')"
echo "$OPENSSL_VERSION_LINE"
case "$OPENSSL_VERSION_LINE" in
	"OpenSSL $OPENSSL_VERSION "*) ;;
	*) echo "built openssl.exe reports '$OPENSSL_VERSION_LINE', expected OpenSSL $OPENSSL_VERSION" >&2; exit 1 ;;
esac
"$OSSL_BIN/openssl.exe" version -d | tr -d '\r'
endgroup

# ------------------------------------------------------------------------------------- version resources
group "Windows version resources"
# Every binary this script compiles gets a VERSIONINFO resource (company, product, description, version, copyright), which
# Explorer shows under Properties > Details and which an operator can compare with THIRD-PARTY-NOTICES.md. Microsoft Defender's
# machine-learning detection quarantined our nginx.exe as Trojan:Win32/Bearfoos.A!ml; an unsigned binary without any metadata is
# reportedly more likely to trip such models. That is anecdotal, not proven, so this is a cheap mitigation, not a fix (see README 5.1).
# OpenSSL's own build already adds version resources to openssl.exe and its DLLs; MSYS2's DLLs and sqlite3.exe carry theirs.
# The object files are linked in: nginx through --with-ld-opt, LuaJIT through TARGET_SHLDFLAGS/TARGET_LDFLAGS, the Lua modules directly.
RES_DIR="$WORK/versioninfo"
rm -rf "$RES_DIR" && mkdir -p "$RES_DIR"
BW_VERSION="$(tr -d '\r\n' < "$SRC/VERSION")"
PORT_URL="${GITHUB_SERVER_URL:-https://github.com}/${GITHUB_REPOSITORY:-feuerwehr-karlshuld/bunkerweb-windows}"
# version of a component as BunkerWeb's deps.json names it ("LuaJIT v2.1-20261117" -> 2.1-20261117)
dep_version() {
	grep -A1 "\"id\": \"$1\"" "$SRC/deps/deps.json" | sed -n 's/.*"name": "[^"]* v\([^"]*\)".*/\1/p' | head -n 1
}
# the leading dotted numbers as the four 16-bit fields of FILEVERSION ("2.0.33r3+" -> 2,0,33,0; "1.6.18~rc5" -> 1,6,18,0)
numeric_version() {
	printf '%s\n' "$1" | sed 's/^\([0-9.]*\).*/\1/' | awk -F. '{ for (i = 1; i <= 4; i++) { n = ($i == "" ? 0 : $i + 0); if (n > 65535) n = 65535; printf "%s%d", (i > 1 ? "," : ""), n } }'
}
# versioninfo <name> <file name> <exe|dll> <description> <version> <copyright>: compiles <name>.o, prints its path (for gcc)
versioninfo() {
	local name="$1" file="$2" kind="$3" description="$4" version="${5:-unknown}" copyright="$6" type=0x1L
	[ "$kind" = dll ] && type=0x2L
	case "$description$version$copyright$file" in
		*'"'* | *'\'*) echo "versioninfo $name: quotes and backslashes are not allowed in resource strings" >&2; return 1 ;;
	esac
	cat > "$RES_DIR/$name.rc" <<EOF
1 VERSIONINFO
FILEVERSION $(numeric_version "$version")
PRODUCTVERSION $(numeric_version "$BW_VERSION")
FILEFLAGSMASK 0x3fL
FILEFLAGS 0x0L
FILEOS 0x40004L
FILETYPE $type
FILESUBTYPE 0x0L
BEGIN
  BLOCK "StringFileInfo"
  BEGIN
    BLOCK "040904b0"
    BEGIN
      VALUE "CompanyName", "BunkerWeb for Windows (unofficial port)"
      VALUE "FileDescription", "$description"
      VALUE "FileVersion", "$version"
      VALUE "InternalName", "${file%.*}"
      VALUE "LegalCopyright", "$copyright"
      VALUE "OriginalFilename", "$file"
      VALUE "ProductName", "BunkerWeb for Windows"
      VALUE "ProductVersion", "$BW_VERSION"
      VALUE "Comments", "Built from source by $PORT_URL. Licences: usr/share/licenses/bunkerweb/THIRD-PARTY-NOTICES.md"
    END
  END
  BLOCK "VarFileInfo"
  BEGIN
    VALUE "Translation", 0x409, 1200
  END
END
EOF
	(cd "$RES_DIR" && windres --input-format=rc --output-format=coff -i "$name.rc" -o "$name.o") >&2
	cygpath -m "$RES_DIR/$name.o"
}
NGINX_VERSION="$(sed -n 's/^#define NGINX_VERSION *"\(.*\)"/\1/p' "$D/nginx/src/core/nginx.h")"
LUAJIT_VERSION="$(dep_version luajit)"
RES_NGINX="$(versioninfo nginx nginx.exe exe "nginx web server and reverse proxy with the BunkerWeb modules, OpenSSL $OPENSSL_VERSION" \
	"$NGINX_VERSION" "Copyright (C) Igor Sysoev, Nginx, Inc. and the module authors; BSD-2-Clause and others, see Comments")"
RES_LUA51="$(versioninfo lua51 lua51.dll dll "LuaJIT (OpenResty branch) runtime" "$LUAJIT_VERSION" "Copyright (C) Mike Pall, Yichun Zhang; MIT")"
RES_LUAJIT="$(versioninfo luajit luajit.exe exe "LuaJIT (OpenResty branch) interpreter" "$LUAJIT_VERSION" "Copyright (C) Mike Pall, Yichun Zhang; MIT")"
RES_CJSON="$(versioninfo cjson cjson.so dll "lua-cjson (OpenResty), JSON for Lua" "$(dep_version lua-cjson)" "Copyright (C) Mark Pulford and contributors; MIT")"
RES_GD="$(versioninfo gd gd.so dll "lua-gd, GD graphics library binding for Lua" "$(dep_version lua-gd)" "Copyright (C) Alexandre Erwin Ittner and contributors; MIT")"
for object in "$RES_NGINX" "$RES_LUA51" "$RES_LUAJIT" "$RES_CJSON" "$RES_GD"; do
	[ -s "$(cygpath -u "$object")" ] || { echo "windres did not produce $object" >&2; exit 1; }
done
echo "BunkerWeb $BW_VERSION: nginx $NGINX_VERSION, LuaJIT $LUAJIT_VERSION, lua-cjson $(dep_version lua-cjson), lua-gd $(dep_version lua-gd)"
endgroup

# ------------------------------------------------------------------------------------- LuaJIT
group "LuaJIT"
make -C "$D/luajit" -j"$NPROC" CC=gcc BUILDMODE=dynamic TARGET_SHLDFLAGS="$RES_LUA51" TARGET_LDFLAGS="$RES_LUAJIT"
test -f "$D/luajit/src/lua51.dll"
cp "$D/luajit/src/lua51.dll" "$OUT/sbin/"
cp "$D/luajit/src/luajit.exe" "$OUT/bin/"
mkdir -p "$LUA_OUT/jit"
cp "$D/luajit/src/jit/"*.lua "$LUA_OUT/jit/"
LUAJIT_SRC="$D/luajit/src"
endgroup

# ------------------------------------------------------------------------------------- Lua C modules
group "lua-cjson"
(
	cd "$D/lua-cjson"
	# shellcheck disable=SC2086
	gcc -O2 -Wall $RELAXED_CFLAGS -shared -I"$LUAJIT_SRC" lua_cjson.c strbuf.c fpconv.c "$RES_CJSON" -L"$LUAJIT_SRC" -llua51 -o "$LUA_OUT/cjson.so"
	mkdir -p "$LUA_OUT/cjson"
	cp lua/cjson/util.lua "$LUA_OUT/cjson/"
)
endgroup

group "lua-gd"
(
	cd "$D/lua-gd"
	# The feature list matches what MSYS2's libgd provides; XPM is not available there.
	# shellcheck disable=SC2086
	gcc -O2 -Wall $RELAXED_CFLAGS -shared -I"$LUAJIT_SRC" '-DVERSION="2.0.33r3"' \
		-DGD_PNG -DGD_JPEG -DGD_GIF -DGD_FREETYPE -DGD_FONTCONFIG \
		luagd.c "$RES_GD" -L"$LUAJIT_SRC" -llua51 -lgd -o "$LUA_OUT/gd.so"
)
endgroup

# ------------------------------------------------------------------------------------- pure Lua libraries
group "Lua libraries"
cp -r "$D/lua-resty-core/lib/"* "$LUA_OUT/"
cp -r "$D/lua-resty-lrucache/lib/resty/"* "$LUA_OUT/resty/"
cp -r "$D/lua-resty-dns/lib/resty/"* "$LUA_OUT/resty/"
cp -r "$D/lua-resty-session/lib/resty/"* "$LUA_OUT/resty/"
cp -r "$D/lua-resty-random/lib/resty/"* "$LUA_OUT/resty/"
cp -r "$D/lua-resty-string/lib/resty/"* "$LUA_OUT/resty/"
cp -r "$D/lua-resty-http/lib/resty/"* "$LUA_OUT/resty/"
cp -r "$D/lua-resty-ipmatcher/resty/"* "$LUA_OUT/resty/"
cp -r "$D/lua-resty-redis/lib/resty/"* "$LUA_OUT/resty/"
cp -r "$D/lua-resty-upload/lib/resty/"* "$LUA_OUT/resty/"
cp -r "$D/lua-resty-lock/lib/resty/"* "$LUA_OUT/resty/"
cp -r "$D/lua-resty-openssl/lib/resty/"* "$LUA_OUT/resty/"
cp -r "$D/lua-resty-redis-connector/lib/resty/"* "$LUA_OUT/resty/"
cp -r "$D/lua-resty-mlcache/lib/resty/"* "$LUA_OUT/resty/"
cp -r "$D/lua-resty-template/lib/resty/"* "$LUA_OUT/resty/"
cp "$D/lua-resty-env/src/resty/env.lua" "$LUA_OUT/resty/"
cp "$D/resty-redis-cluster/lib/resty/rediscluster.lua" "$D/resty-redis-cluster/lib/resty/xmodem.lua" "$LUA_OUT/resty/"
cp -r "$D/lualogging/src/"* "$LUA_OUT/"
cp -r "$D/luajit-geoip/geoip" "$LUA_OUT/"
cp "$D/lbase64/base64.lua" "$LUA_OUT/"
cp "$D/lua-ffi-zlib/lib/ffi-zlib.lua" "$LUA_OUT/"
# lua-resty-signal (POSIX kill) is replaced by bunkerweb/wincompat.lua; luasocket/luasec are not
# used by BunkerWeb's core plugins and are not built.
endgroup

# ------------------------------------------------------------------------------------- libModSecurity import library
group "libModSecurity import library"
MODSEC_LIB="$WORK/modsecurity-lib"
rm -rf "$MODSEC_LIB" && mkdir -p "$MODSEC_LIB"
(
	cd "$MODSEC_LIB"
	cp "$MODSEC/libModSecurity.dll" .
	gendef - libModSecurity.dll > full.def
	{
		echo 'LIBRARY "libModSecurity.dll"'
		echo 'EXPORTS'
		grep -E '^msc_[A-Za-z0-9_]+' full.def | sed -e 's/[[:space:]]*;.*$//' -e 's/[[:space:]]*$//'
	} > modsecurity.def
	count="$(grep -c '^msc_' modsecurity.def || true)"
	echo "msc_* exports: $count"
	[ "$count" -gt 10 ] || { echo "libModSecurity.dll does not export the msc_* API" >&2; cat full.def | head -50; exit 1; }
	dlltool -d modsecurity.def -D libModSecurity.dll -l libmodsecurity.dll.a
	rm -f libModSecurity.dll
)
endgroup

# ------------------------------------------------------------------------------------- nginx
group "nginx: prepare sources"
cp "$SRC/deps/misc/ngx_http_modsecurity_access.c" "$D/modsecurity-nginx/src/"
mkdir -p "$D/ngx_brotli/deps"
if [ -d "$D/brotli" ] && [ ! -d "$D/ngx_brotli/deps/brotli/c" ]; then
	rm -rf "$D/ngx_brotli/deps/brotli"
	mv "$D/brotli" "$D/ngx_brotli/deps/brotli"
fi
# Zstandard (USE_ZSTD, since BunkerWeb 1.6.18): the vendored library as a static archive, linked into nginx.exe by
# zstd-nginx-module (ZSTD_INC/ZSTD_LIB, like upstream's src/deps/install.sh), so there is no libzstd DLL to ship.
make -C "$D/zstd/lib" -j"$NPROC" CC=gcc "CFLAGS=-O2" libzstd.a
test -f "$D/zstd/lib/libzstd.a"
cd "$D/nginx"
[ -f configure ] || cp auto/configure ./configure
chmod +x configure
echo "nginx $NGINX_VERSION"
endgroup

group "nginx: configure"
export LUAJIT_INC="$LUAJIT_SRC"
export LUAJIT_LIB="$LUAJIT_SRC"
export MODSECURITY_INC="$D/modsecurity/headers"
export MODSECURITY_LIB="$MODSEC_LIB"
export ZSTD_INC="$D/zstd/lib"
export ZSTD_LIB="$D/zstd/lib"

# Paths compiled into nginx.exe are rooted at C:/bunkerweb (the single installation root). BunkerWeb's
# generated configuration uses "/bunkerweb/..." paths (rewritten at build time by apply-windows-port.py),
# which nginx for Windows resolves against the drive of its prefix, i.e. C:.
#
# OpenSSL: -I puts the headers of the build above first in the include path (nginx's OpenSSL detection and the lua modules'
# feature tests compile against them) and -L lets configure's link test find the libraries. The final link uses the
# static archives by absolute path ("nginx: link OpenSSL statically"). The version check in "verify" proves that
# nothing else was picked up. $RES_NGINX is the version resource (nginx's gcc build links no resource of its own:
# auto/cc/gcc does not set NGX_RES, only the MSVC/BCC builds compile src/os/win32/nginx.rc).
./configure \
	--with-cc=gcc \
	--with-cc-opt="-I$OSSL_INC -O2 -DFD_SETSIZE=4096 -std=gnu11 -Wno-error $RELAXED_CFLAGS -Wno-deprecated-declarations" \
	--with-ld-opt="-L$OSSL_LIB $RES_NGINX" \
	--prefix=C:/bunkerweb/usr/share/bunkerweb \
	--sbin-path=C:/bunkerweb/usr/sbin/nginx.exe \
	--conf-path=C:/bunkerweb/etc/nginx/nginx.conf \
	--pid-path=C:/bunkerweb/var/run/bunkerweb/nginx.pid \
	--lock-path=C:/bunkerweb/var/run/bunkerweb/nginx.lock \
	--error-log-path=C:/bunkerweb/var/log/bunkerweb/error.log \
	--http-log-path=C:/bunkerweb/var/log/bunkerweb/access.log \
	--http-client-body-temp-path=C:/bunkerweb/var/tmp/bunkerweb/client_temp \
	--http-proxy-temp-path=C:/bunkerweb/var/tmp/bunkerweb/proxy_temp \
	--http-fastcgi-temp-path=C:/bunkerweb/var/tmp/bunkerweb/fastcgi_temp \
	--http-uwsgi-temp-path=C:/bunkerweb/var/tmp/bunkerweb/uwsgi_temp \
	--http-scgi-temp-path=C:/bunkerweb/var/tmp/bunkerweb/scgi_temp \
	--with-select_module \
	--with-pcre-jit \
	--with-http_ssl_module \
	--with-http_v2_module \
	--with-http_realip_module \
	--with-http_addition_module \
	--with-http_sub_module \
	--with-http_dav_module \
	--with-http_flv_module \
	--with-http_mp4_module \
	--with-http_gunzip_module \
	--with-http_gzip_static_module \
	--with-http_auth_request_module \
	--with-http_random_index_module \
	--with-http_secure_link_module \
	--with-http_slice_module \
	--with-http_stub_status_module \
	--with-stream \
	--with-stream_ssl_module \
	--with-stream_realip_module \
	--with-stream_ssl_preread_module \
	--add-module="$D/ngx_devel_kit" \
	--add-module="$D/lua-nginx-module" \
	--add-module="$D/stream-lua-nginx-module" \
	--add-module="$D/lua-upstream-nginx-module" \
	--add-module="$D/headers-more-nginx-module" \
	--add-module="$D/nginx_cookie_flag_module" \
	--add-module="$D/ngx_brotli" \
	--add-module="$D/zstd-nginx-module" \
	--add-module="$D/modsecurity-nginx" \
	|| { echo "--- objs/autoconf.err (tail) ---"; tail -n 80 objs/autoconf.err || true; exit 1; }
endgroup

group "nginx: configure sanity"
# nginx sources every module's config script in ONE shell and auto/feature defines $ngx_feature_name whenever a test passes:
# a module that forgets to set its own name defines the previous module's (zstd-nginx-module made stream-lua believe it has
# sigaction()/SA_RESTART, which MinGW does not, see windows/patches). Both lua modules' own tests report "not found" on
# win32, so neither macro may be defined.
for macro in NGX_HTTP_LUA_HAVE_SA_RESTART NGX_STREAM_LUA_HAVE_SA_RESTART; do
	if grep -q "$macro" objs/ngx_auto_config.h; then
		echo "objs/ngx_auto_config.h defines $macro although the SA_RESTART test said 'not found' (a module's config leaks its predecessor's feature name):" >&2
		grep -n "$macro" objs/ngx_auto_config.h >&2
		exit 1
	fi
done
endgroup

group "nginx: link OpenSSL statically"
# lua-resty-openssl calls libcrypto/libssl through ffi.C. On Windows ffi.C only sees symbols
# exported by the executable, so OpenSSL is linked into nginx.exe (whole archive) and exported
# together with nginx's own symbols (--export-all-symbols, needed by lua-resty-core as well).
SSL_A="$OSSL_LIB/libssl.a"
CRYPTO_A="$OSSL_LIB/libcrypto.a"
[ -f "$SSL_A" ] && [ -f "$CRYPTO_A" ] || { echo "static OpenSSL libraries not found" >&2; exit 1; }
grep -q -- '-lssl -lcrypto' objs/Makefile || { echo "objs/Makefile: '-lssl -lcrypto' not found" >&2; grep -n 'lssl\|lcrypto' objs/Makefile || true; exit 1; }
sed -i \
	-e "s#-lssl -lcrypto#-Wl,--whole-archive $SSL_A $CRYPTO_A -Wl,--no-whole-archive -lbcrypt -lcrypt32 -luser32 -lgdi32 -ladvapi32 -lws2_32#" \
	objs/Makefile
grep -n 'whole-archive' objs/Makefile
endgroup

group "nginx: response filter order"
# ModSecurity must see response bodies before they are compressed (BunkerWeb 1.6.18 fixed this on Linux by loading the
# compression modules before ModSecurity). With static modules the order comes from the modules' own config scripts:
# brotli and zstd insert themselves right after gzip, ModSecurity right before postpone. In ngx_modules[] a later filter
# runs earlier, so the required order is gzip < brotli < zstd < modsecurity < postpone.
filter_order="$(grep -oE '&ngx_http_(gzip|brotli|zstd|modsecurity|postpone)_filter_module|&ngx_http_modsecurity_module' objs/ngx_modules.c \
	| sed -e 's/^&ngx_http_//' -e 's/_filter_module$//' -e 's/_module$//' | tr '\n' ' ')"
echo "filter order: $filter_order"
[ "$filter_order" = "gzip brotli zstd modsecurity postpone " ] || {
	echo "unexpected response filter order (want: gzip brotli zstd modsecurity postpone), ModSecurity would inspect compressed bodies" >&2
	exit 1
}
endgroup

group "nginx: build"
# Build the "binary" target only: the default target also builds the man page, whose source
# (docs/man/nginx.8) is not part of the nginx copy vendored by BunkerWeb. The configure run
# above has no dynamic modules, so there is nothing else to build.
make -j"$NPROC" -f objs/Makefile binary
test -f objs/nginx.exe
cp objs/nginx.exe "$OUT/sbin/"
cp conf/mime.types "$OUT/nginx-conf/"
endgroup

# ------------------------------------------------------------------------------------- runtime DLLs and tools
group "runtime DLLs and tools"
# OpenSSL comes from the build above, never from $PREFIX_UCRT (which may hold another version as some package's dependency)
cp "$OSSL_BIN/openssl.exe" "$OUT/bin/"
cp "$PREFIX_UCRT/bin/sqlite3.exe" "$OUT/bin/"
cp "$OSSL/ssl/openssl.cnf" "$OUT/ssl/"
MAGIC_MGC="$(ls "$PREFIX_UCRT"/share/misc/magic.mgc 2>/dev/null || true)"
[ -n "$MAGIC_MGC" ] && cp "$MAGIC_MGC" "$OUT/misc/"

# libraries BunkerWeb's Lua code loads with ffi.load() under fixed Linux names
cp "$PREFIX_UCRT/bin/zlib1.dll" "$LUA_OUT/libz.so"
MMDB_DLL="$(ls "$PREFIX_UCRT"/bin/libmaxminddb*.dll | head -n 1)"
cp "$MMDB_DLL" "$OUT/deps/lib/libmaxminddb.so"

# libmagic for python-magic (it looks for libmagic-1.dll / magic1.dll on PATH)
for dll in "$PREFIX_UCRT"/bin/libmagic*.dll; do
	[ -f "$dll" ] && cp "$dll" "$OUT/sbin/"
done

# Every MinGW DLL any of our binaries needs, transitively. (MSYS2's ldd only lists the direct imports of a binary:
# libgd.dll was copied, but not the libpng/libjpeg/freetype/... behind it, so LuaJIT could not load gd.so.)
# objdump reads the import table, the DLLs that exist in the MinGW bin directory are the ones to ship, everything
# else (kernel32, api-ms-win-*, ucrtbase, the MSVC runtime that comes with libModSecurity) is Windows' or already shipped.
# The OpenSSL DLLs are looked up in the private OpenSSL build first, so a same-named DLL of an MSYS2 package can never win.
locate_dll() {
	if [ -f "$OSSL_BIN/$1" ]; then echo "$OSSL_BIN/$1"; elif [ -f "$PREFIX_UCRT/bin/$1" ]; then echo "$PREFIX_UCRT/bin/$1"; fi
}
imports_in_prefix() {
	local name path
	objdump -p "$1" 2>/dev/null | awk '/DLL Name:/ {print $3}' | tr -d '\r' | while read -r name; do
		path="$(locate_dll "$name")"
		if [ -n "$path" ]; then echo "$path"; fi
	done || true
}
copy_dll_closure() {
	local queue=("$@") seen=" " file dll
	while [ "${#queue[@]}" -gt 0 ]; do
		file="${queue[0]}"
		queue=("${queue[@]:1}")
		while read -r dll; do
			[ -n "$dll" ] || continue
			case "$seen" in *" $dll "*) continue ;; esac
			seen="$seen$dll "
			[ -f "$OUT/sbin/$(basename "$dll")" ] || cp "$dll" "$OUT/sbin/"
			queue+=("$dll")
		done < <(imports_in_prefix "$file")
	done
}
# libssl is not imported by nginx.exe (OpenSSL is linked in statically) but the config generator loads it for its
# ssl_ecdh_curve probe (patched in apply-windows-port.py, step 12c), so it is a root of the closure and must exist
for dll in "$OSSL_BIN"/libssl-3*.dll "$OSSL_BIN"/libcrypto-3*.dll; do
	[ -f "$dll" ] && cp "$dll" "$OUT/sbin/"
done
compgen -G "$OUT/sbin/libssl-3*.dll" > /dev/null || { echo "libssl-3*.dll is missing from sbin (ssl_ecdh_curve probe)" >&2; exit 1; }
compgen -G "$OUT/sbin/libcrypto-3*.dll" > /dev/null || { echo "libcrypto-3*.dll is missing from sbin (openssl.exe, libssl)" >&2; exit 1; }
roots=()
for binary in "$OUT/sbin/nginx.exe" "$OUT/sbin/lua51.dll" "$LUA_OUT/cjson.so" "$LUA_OUT/gd.so" \
	"$OUT/bin/openssl.exe" "$OUT/bin/sqlite3.exe" "$OUT/deps/lib/libmaxminddb.so" "$OUT/sbin/"libmagic*.dll "$OUT/sbin/"libssl-3*.dll; do
	if [ -f "$binary" ]; then roots+=("$binary"); fi
done
copy_dll_closure "${roots[@]}"

cp "$MODSEC/"*.dll "$OUT/sbin/"
endgroup

# ------------------------------------------------------------------------------------- licences
group "licences of OpenSSL, the MSYS2 packages and the libModSecurity dependencies"
# What this build ships besides the vendored BunkerWeb sources (whose licences collect-licenses.py takes from the source tree): OpenSSL, the DLLs and
# tools that come from MSYS2 packages, and whatever is linked into libModSecurity.dll (build-modsecurity.ps1 collects those from the conan packages).
# stage.ps1 hands this directory to windows/build/collect-licenses.py, which is the gate: a missing text fails the package job with a clear message.
# Here a package without a licence file is only reported, so one odd package does not cost a 20 minute native build.
LIC="$OUT/licenses"
rm -rf "$LIC"
mkdir -p "$LIC/openssl" "$LIC/msys2"
: > "$LIC/components.tsv"

# OpenSSL (Apache-2.0): the text of the tarball that was built, never what some package happens to carry
cp "$OSSL_SRC/LICENSE.txt" "$LIC/openssl/LICENSE.txt"
printf 'openssl\tOpenSSL\t%s\tApache-2.0\thttps://www.openssl.org/\topenssl\n' "$OPENSSL_VERSION" >> "$LIC/components.tsv"

# Everything shipped from the MinGW prefix: the DLLs of sbin (the closure above), sqlite3.exe, libmaxminddb, zlib, magic.mgc. The OpenSSL DLLs are
# ours (they are also in $OSSL_BIN), and libModSecurity's DLLs are not in the prefix.
shipped=()
for file in "$OUT/sbin/"*.dll; do
	name="$(basename "$file")"
	[ -f "$OSSL_BIN/$name" ] && continue
	[ -f "$PREFIX_UCRT/bin/$name" ] && shipped+=("$PREFIX_UCRT/bin/$name")
done
shipped+=("$PREFIX_UCRT/bin/sqlite3.exe" "$MMDB_DLL" "$PREFIX_UCRT/bin/zlib1.dll")
[ -n "$MAGIC_MGC" ] && shipped+=("$MAGIC_MGC")
packages=()
while IFS= read -r package; do
	[ -n "$package" ] && packages+=("$package")
done < <(for file in "${shipped[@]}"; do
	pacman -Qoq "$file" 2>/dev/null || echo "::warning::no MSYS2 package owns $file, so its licence is not listed" >&2
done | sort -u)
echo "${#shipped[@]} files from the MinGW prefix belong to ${#packages[@]} MSYS2 packages"
withtext=0
for package in "${packages[@]}"; do
	info="$(pacman -Qi "$package")"
	version="$(printf '%s\n' "$info" | sed -n 's/^Version *: *//p' | head -n 1 | tr -d '\r')"
	license="$(printf '%s\n' "$info" | sed -n 's/^Licenses *: *//p' | head -n 1 | tr -d '\r')"
	url="$(printf '%s\n' "$info" | sed -n 's/^URL *: *//p' | head -n 1 | tr -d '\r')"
	dest="$LIC/msys2/$package"
	mkdir -p "$dest"
	# the files the package itself installs below share/licenses (MSYS2 packaging policy), kept with their sub-path
	while IFS= read -r path; do
		[ -f "$path" ] || continue
		rel="${path#*/share/licenses/}"
		mkdir -p "$dest/$(dirname "$rel")"
		cp "$path" "$dest/$rel"
	done < <(pacman -Ql "$package" | sed -n 's/^[^ ]* //p' | grep '/share/licenses/' || true)
	count="$(find "$dest" -type f | wc -l)"
	if [ "$count" -gt 0 ]; then withtext=$((withtext + 1)); else echo "::warning::MSYS2 package $package ($license) installs no licence text"; fi
	printf 'msys2\t%s\t%s\t%s\t%s\tmsys2/%s\n' "$package" "$version" "$license" "$url" "$package" >> "$LIC/components.tsv"
	echo "  $package $version [$license]: $count licence file(s)"
done
[ "$withtext" -gt 0 ] || { echo "no MSYS2 package came with a licence text: the pacman -Ql parsing above is wrong" >&2; exit 1; }

# libModSecurity.dll statically links conan packages (Poco, libcurl, libxml2, Lua, ...): build-modsecurity.ps1 wrote their licences next to the DLL
if [ -f "$MODSEC/licenses/components.tsv" ]; then
	cp -r "$MODSEC/licenses" "$LIC/modsecurity"
	echo "libModSecurity dependencies: $(grep -c . "$LIC/modsecurity/components.tsv") package(s)"
else
	echo "::warning::$MODSEC/licenses/components.tsv is missing: build-modsecurity.ps1 did not collect the licences of libModSecurity's dependencies"
fi
endgroup

group "verify"
cd "$OUT/sbin"
NGINX_V="$(PATH="$OUT/sbin:$PATH" ./nginx.exe -V 2>&1)"
echo "$NGINX_V"
# nginx prints the version of the OpenSSL headers it was compiled against. If an OpenSSL of an MSYS2 package had been picked up
# instead of the one built above, this is where it shows.
case "$NGINX_V" in
	*"built with OpenSSL $OPENSSL_VERSION "*) ;;
	*) echo "nginx.exe was not built with OpenSSL $OPENSSL_VERSION (see 'built with OpenSSL' above)" >&2; exit 1 ;;
esac
case "$NGINX_V" in
	*"running with OpenSSL"*) echo "nginx.exe runs with a different OpenSSL than it was built with" >&2; exit 1 ;;
esac
for dll in libssl-3-x64.dll libcrypto-3-x64.dll; do
	cmp -s "$OSSL_BIN/$dll" "$OUT/sbin/$dll" || { echo "$dll in sbin is not the one of the OpenSSL $OPENSSL_VERSION build" >&2; exit 1; }
done
[ "$(PATH="$OUT/sbin:$PATH" "$OUT/bin/openssl.exe" version | tr -d '\r' | cut -d' ' -f1-2)" = "OpenSSL $OPENSSL_VERSION" ] \
	|| { echo "the shipped openssl.exe does not report OpenSSL $OPENSSL_VERSION" >&2; exit 1; }
echo "OpenSSL $OPENSSL_VERSION in nginx.exe, openssl.exe and the DLLs"
missing="$(PATH="$OUT/sbin:$PATH" ldd ./nginx.exe | grep -i 'not found' || true)"
if [ -n "$missing" ]; then
	echo "nginx.exe has unresolved DLLs:" >&2
	echo "$missing" >&2
	exit 1
fi
objdump -p nginx.exe > "$WORK/nginx-exports.txt"
for symbol in OpenSSL_version_num SSL_CTX_new EVP_PKEY_new ngx_http_lua_ffi_get_resp_status ngx_http_lua_ffi_ssl_get_client_hello_ext; do
	grep -qE "[][[:space:]]${symbol}[[:space:]]*\$" "$WORK/nginx-exports.txt" || { echo "nginx.exe does not export $symbol (needed by ffi.C)" >&2; exit 1; }
done
echo "nginx.exe exports the OpenSSL and lua-resty-core FFI symbols"
# every import of everything we ship that comes from the MinGW prefix (or the OpenSSL build) must sit next to nginx.exe (found through PATH/app dir)
unresolved=0
for binary in "$OUT/sbin/"*.dll "$OUT/sbin/nginx.exe" "$LUA_OUT/cjson.so" "$LUA_OUT/gd.so" "$OUT/deps/lib/libmaxminddb.so" "$OUT/bin/"*.exe; do
	[ -f "$binary" ] || continue
	while read -r name; do
		if [ -n "$(locate_dll "$name")" ] && [ ! -f "$OUT/sbin/$name" ]; then
			echo "$(basename "$binary") imports $name, which is not in sbin" >&2
			unresolved=1
		fi
	done < <(objdump -p "$binary" 2>/dev/null | awk '/DLL Name:/ {print $3}' | tr -d '\r')
done
[ "$unresolved" -eq 0 ] || exit 1
echo "all MinGW DLL imports are shipped in sbin"
# the version resources of "Windows version resources" made it into the binaries (a .rsrc section; nginx.exe had none before)
for binary in "$OUT/sbin/nginx.exe" "$OUT/sbin/lua51.dll" "$OUT/bin/luajit.exe" "$LUA_OUT/cjson.so" "$LUA_OUT/gd.so"; do
	objdump -h "$binary" | grep -q '\.rsrc' || { echo "$(basename "$binary") has no resource section: the version resource was not linked in" >&2; exit 1; }
done
echo "version resources are linked into nginx.exe, lua51.dll, luajit.exe, cjson.so and gd.so"
{
	echo "nginx=$NGINX_VERSION"
	echo "luajit=$(cd "$D/luajit" && cat .relver 2>/dev/null || echo unknown)"
	echo "zstd=$(sed -n 's/^#define ZSTD_VERSION_\(MAJOR\|MINOR\|RELEASE\) *\([0-9]*\).*/\2/p' "$D/zstd/lib/zstd.h" | paste -sd. -)"
	echo "openssl=$("$OUT/bin/openssl.exe" version 2>/dev/null | tr -d '\r' || echo unknown)"
	echo "openssl-source-sha256=$OPENSSL_SHA256"
	echo "msys2-ucrt64-gcc=$(gcc -dumpversion)"
} > "$OUT/BUILDINFO"
cat "$OUT/BUILDINFO"
ls -la "$OUT/sbin"
rm -rf "$WORK"
endgroup
