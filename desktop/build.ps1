# Build, run or publish the window of Disc Diffraction Studio with the .NET 10 SDK.
#   .\build.ps1                 build (Release) into desktop\a
#   .\build.ps1 run [args]      start the built program
#   .\build.ps1 publish        self-contained folder dist\DiscDiffractStudio (the engine goes into its engine\ folder:
#                               scripts\build_engine.py)
#   .\build.ps1 portable [dir]  one DiscDiffractStudio.exe in dist\DiscDiffractStudio-portable, holding the folder made by
#                               publish (default dist\DiscDiffractStudio, with its engine); unpacked once on the first start
# The SDK: `dotnet` on the PATH, or the dotnet.exe named by HOLO_DOTNET (an SDK unpacked somewhere, used as it is).
# A NuGet configuration of your own (an offline package cache, say) is used when desktop\nuget.local.config exists;
# otherwise the default package source (nuget.org) restores the runtime packs a self-contained publish needs.
param([string]$Task = "build", [Parameter(ValueFromRemainingArguments = $true)] $Rest)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$dn = if ($env:HOLO_DOTNET) { $env:HOLO_DOTNET } else { 'dotnet' }
$env:DOTNET_CLI_TELEMETRY_OPTOUT = '1'
$env:DOTNET_NOLOGO = '1'
$env:DOTNET_SKIP_FIRST_TIME_EXPERIENCE = '1'
$env:DOTNET_CLI_WORKLOAD_UPDATE_NOTIFY_DISABLE = '1'
$env:MSBUILDDISABLENODEREUSE = '1'
$env:DOTNET_CLI_UI_LANGUAGE = 'en'
if ($env:HOLO_DOTNET) { $env:DOTNET_MULTILEVEL_LOOKUP = '0' }
$proj = Join-Path $root 'DiscDiffractStudio\DiscDiffractStudio.csproj'
$localCfg = Join-Path $root 'nuget.local.config'
$cfg = @()
if (Test-Path $localCfg) {
    # a developer's own setup (an offline package cache, say): the CLI's state kept next to it too
    $cfg = @('--configfile', $localCfg)
    $env:DOTNET_CLI_HOME = Join-Path $root '.dotnet_home'
}
$art = Join-Path $root 'a'
$exe = Join-Path $art 'bin\DiscDiffractStudio\release\DiscDiffractStudio.exe'
function Use-Runtime { if ($env:HOLO_DOTNET) { $env:DOTNET_ROOT = Split-Path $env:HOLO_DOTNET } }
switch ($Task) {
    'build' {
        & $dn restore $proj @cfg --artifacts-path $art -p:NuGetAudit=false
        if ($LASTEXITCODE) { exit $LASTEXITCODE }
        & $dn build $proj -c Release --no-restore --artifacts-path $art -nodeReuse:false -p:UseSharedCompilation=false
        exit $LASTEXITCODE
    }
    'run' {
        Use-Runtime
        & $exe @Rest
        exit $LASTEXITCODE
    }
    'publish' {
        & $dn restore $proj -r win-x64 @cfg --artifacts-path $art -p:NuGetAudit=false
        if ($LASTEXITCODE) { exit $LASTEXITCODE }
        $out = Join-Path (Split-Path $root) 'dist\DiscDiffractStudio'
        & $dn publish $proj -c Release -r win-x64 --self-contained true --no-restore --artifacts-path $art -o $out -nodeReuse:false -p:UseSharedCompilation=false
        exit $LASTEXITCODE
    }
    'portable' {
        $from = if ($Rest) { (Resolve-Path $Rest[0]).Path } else { Join-Path (Split-Path $root) 'dist\DiscDiffractStudio' }
        if (-not (Test-Path (Join-Path $from 'engine\DiscDiffractStudioEngine.exe'))) { throw "no packaged engine in $from (publish and scripts\build_engine.py first)" }
        & $dn restore $proj -r win-x64 @cfg --artifacts-path $art -p:NuGetAudit=false
        if ($LASTEXITCODE) { exit $LASTEXITCODE }
        $out = Join-Path (Split-Path $root) 'dist\DiscDiffractStudio-portable'
        if (Test-Path $out) { Remove-Item $out -Recurse -Force }
        & $dn publish $proj -c Release -r win-x64 --self-contained true --no-restore --artifacts-path $art -o $out -nodeReuse:false -p:UseSharedCompilation=false `
            -p:PublishSingleFile=true -p:IncludeAllContentForSelfExtract=true -p:EnableCompressionInSingleFile=true "-p:PortableFrom=$from"
        exit $LASTEXITCODE
    }
    default { throw "unknown task $Task" }
}
