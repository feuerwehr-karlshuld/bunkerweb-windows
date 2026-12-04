<#
.SYNOPSIS
  Builds libModSecurity.dll (ModSecurity v3, vendored in bunkerweb/src/deps/src/modsecurity) with MSVC.

.DESCRIPTION
  Uses ModSecurity's own Windows build (build/win32, conan 2 + CMake + Visual Studio 2022).
  The library is linked by the MinGW-built nginx through its plain C API (msc_*), both sides use
  the Universal CRT, so memory allocated by ModSecurity can be freed by nginx.

  Output (in -Out):
    libModSecurity.dll
    *.dll                Visual C++ runtime DLLs (Microsoft.VC143.CRT)
    licenses\            components.tsv + the licence texts of the conan packages linked into the DLL (read by collect-licenses.py)

.PARAMETER Src
  Path to the *patched copy* of bunkerweb/src (see patch-modsecurity.py).
#>
param(
    [Parameter(Mandatory)] [string] $Src,
    [Parameter(Mandatory)] [string] $Out
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

function Invoke-Checked {
    param([string] $What, [scriptblock] $Block)
    Write-Host "::group::$What"
    & $Block
    $code = $LASTEXITCODE
    Write-Host '::endgroup::'
    if ($code -ne 0) { throw "$What failed with exit code $code" }
}

$Src = (Resolve-Path $Src).Path
New-Item -ItemType Directory -Force -Path $Out | Out-Null
$Out = (Resolve-Path $Out).Path

$deps = Join-Path $Src 'deps\src'
$ms = Join-Path $deps 'modsecurity'
$win32 = Join-Path $ms 'build\win32'
$build = Join-Path $win32 'build'

# Same preparation as src/deps/install.sh: libinjection and mbedtls live in others/
foreach ($name in 'libinjection', 'mbedtls') {
    $target = Join-Path $ms "others\$name"
    $source = Join-Path $deps $name
    if (Test-Path $source) {
        if (Test-Path $target) { Remove-Item -Recurse -Force $target }
        Move-Item $source $target
    }
    if (-not (Test-Path (Join-Path $target '*'))) { throw "ModSecurity dependency $name is missing in $target" }
}

Invoke-Checked 'conan profile' { conan profile detect --force }

Push-Location $win32
try {
    Invoke-Checked 'conan install' {
        conan install . -s compiler.cppstd=17 --output-folder=build --build=missing `
            --settings=build_type=Release --settings=arch=x86_64
    }
    Invoke-Checked 'cmake configure' {
        cmake --fresh -S . -B build -G 'Visual Studio 17 2022' -A x64 `
            "-DCMAKE_TOOLCHAIN_FILE=$build\conan_toolchain.cmake" `
            -DUSE_ASAN=OFF -DWITH_LMDB=OFF -DWITH_LUA=ON -DWITH_LIBXML2=ON -DWITH_MAXMIND=ON -DWITH_CURL=ON
    }
    Invoke-Checked 'cmake build' {
        cmake --build build --config Release --target libModSecurity --parallel
    }
}
finally {
    Pop-Location
}

$dll = Get-ChildItem -Path $build -Recurse -Filter 'libModSecurity.dll' | Select-Object -First 1
if (-not $dll) { throw 'libModSecurity.dll was not produced' }
Copy-Item $dll.FullName $Out
Write-Host "libModSecurity.dll: $($dll.FullName) ($([math]::Round($dll.Length / 1MB, 1)) MB)"

# ------------------------------------------------------------------ licences of what is linked into the DLL
# libModSecurity.dll statically links the conan packages of build/win32/conanfile.txt (yajl, pcre2, libxml2, Lua, libcurl, lmdb, libmaxminddb, Poco, ...),
# whose licence texts have to ship with the installer. Every conan package carries its texts in <package folder>\licenses. They are collected here, next to
# the DLL, and travel through the native build into the stage tree (windows/build/collect-licenses.py reads <Out>\licenses\components.tsv and fails the
# package job when it is missing or empty). This step only warns: the 20 minute build above must not be lost over a licence file.
$licDir = Join-Path $Out 'licenses'
if (Test-Path $licDir) { Remove-Item -Recurse -Force $licDir }
New-Item -ItemType Directory -Force -Path $licDir | Out-Null
$rows = [System.Collections.Generic.List[string]]::new()
Push-Location $win32
try {
    # the same install again (everything is in the cache, nothing is rebuilt), this time asking for the resolved graph as JSON on stdout
    $json = conan install . -s compiler.cppstd=17 --output-folder=build --settings=build_type=Release --settings=arch=x86_64 --format=json 2>$null
    if ($LASTEXITCODE -ne 0) { throw "conan install --format=json exited with $LASTEXITCODE" }
    $graph = ($json -join "`n") | ConvertFrom-Json -AsHashtable
    foreach ($node in @($graph['graph']['nodes'].Values)) {
        $ref = [string]$node['ref']
        if ($ref -notmatch '^(?<name>[^/]+)/(?<version>[^#@\s]+)') { continue }   # the root (conanfile.txt) has no package
        $name = $Matches['name']; $version = $Matches['version']
        $folder = [string]$node['package_folder']
        if (-not $folder -and $node['package_id']) { $folder = (& conan cache path "$($ref):$($node['package_id'])" 2>$null | Select-Object -First 1) }
        $license = $node['license']
        $license = if ($license -is [System.Collections.IEnumerable] -and $license -isnot [string]) { ($license | ForEach-Object { [string]$_ }) -join ' OR ' } else { [string]$license }
        $url = [string]$node['homepage']
        if (-not $url) { $url = [string]$node['url'] }
        $textDir = "$name-$version"
        $target = Join-Path $licDir $textDir
        New-Item -ItemType Directory -Force -Path $target | Out-Null
        $texts = if ($folder) { Join-Path $folder 'licenses' } else { $null }
        if ($texts -and (Test-Path $texts)) { Copy-Item -Recurse -Force (Join-Path $texts '*') $target }
        $count = @(Get-ChildItem -Recurse -File $target).Count
        if ($count -eq 0) { Write-Host "::warning::conan package $name/$version has no licence text (package folder: $folder)" }
        Write-Host "  $name/$version [$license]: $count licence file(s)"
        $rows.Add((@('conan', $name, $version, ($license -replace "`t", ' '), $url, $textDir) -join "`t"))
    }
}
catch {
    Write-Host "::warning::could not collect the licences of libModSecurity's conan dependencies: $($_.Exception.Message)"
}
finally {
    Pop-Location
}
[System.IO.File]::WriteAllLines((Join-Path $licDir 'components.tsv'), $rows)   # UTF-8 without BOM, also fine for an empty list
Write-Host "licences of $($rows.Count) conan package(s) written to $licDir"

# Visual C++ runtime next to the DLL (nginx.exe lives in the same directory on the target)
$vswhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
$vs = & $vswhere -latest -products * -property installationPath
$crt = Get-ChildItem -Path (Join-Path $vs 'VC\Redist\MSVC') -Recurse -Directory -Filter 'Microsoft.VC14*.CRT' |
    Where-Object { $_.FullName -match '\\x64\\' -and $_.FullName -notmatch 'onecore|debug_nonredist' } |
    Sort-Object FullName -Descending | Select-Object -First 1
if (-not $crt) { throw 'Visual C++ runtime redistributables not found' }
Copy-Item (Join-Path $crt.FullName '*.dll') $Out
Write-Host "CRT: $($crt.FullName)"
Get-ChildItem $Out | Format-Table Name, Length
