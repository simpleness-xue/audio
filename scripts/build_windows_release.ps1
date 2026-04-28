Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$mainScript = Join-Path $root "main.py"
$assetsDir = Join-Path $root "assets"
$modelsDir = Join-Path $root "models"
$toolsDir = Join-Path $root "tools"
$webStaticDir = Join-Path $root "src\webapp\static"
$trimSampleDirName = "$([char]0x672C)$([char]0x5730)$([char]0x6837)$([char]0x672C)$([char]0x96C6)"
$trimSampleDir = Join-Path $root $trimSampleDirName
$iconPath = Join-Path $assetsDir "app_logo.ico"
$qaTemplateSourceDir = Get-ChildItem -LiteralPath $root -Directory |
  Where-Object { $_.Name -eq "QA模板" -or $_.Name -like "QA*" } |
  Select-Object -First 1 -ExpandProperty FullName
$qaTemplateBuildRoot = Join-Path $root "temp\qa_templates_bundle"
$qaTemplateBuildDir = Join-Path $qaTemplateBuildRoot "qa_templates"

if (-not $qaTemplateSourceDir) {
  $qaTemplateSourceDir = Get-ChildItem -LiteralPath $root -Directory |
    Where-Object { $_.Name -eq "QA模板" -or $_.Name -eq "qa_templates" } |
    Select-Object -First 1 -ExpandProperty FullName
}

Write-Host "[build] project root: $root"

if (-not $qaTemplateSourceDir) {
  throw "[build] QA template directory is missing under project root"
}

if (Test-Path $qaTemplateBuildRoot) {
  Remove-Item -LiteralPath $qaTemplateBuildRoot -Recurse -Force -ErrorAction SilentlyContinue
}
New-Item -ItemType Directory -Path $qaTemplateBuildDir -Force | Out-Null
Get-ChildItem -LiteralPath $qaTemplateSourceDir -Force | Copy-Item -Destination $qaTemplateBuildDir -Recurse -Force
Write-Host "[build] staged QA templates: $qaTemplateSourceDir -> $qaTemplateBuildDir"

python --version

$runtimeCheckCode = @'
import importlib.util
import sys
mods = 'PySide6,numpy,soundfile,pandas,openpyxl,xlrd,torch,torchaudio,df'.split(',')
sys.exit(0 if all(importlib.util.find_spec(m) for m in mods) else 1)
'@
python -c $runtimeCheckCode 2>$null
if ($LASTEXITCODE -ne 0) {
  Write-Host "[build] runtime dependencies missing, install from requirements.txt"
  python -m pip install -r requirements.txt
} else {
  Write-Host "[build] runtime dependencies already available, skip pip install"
}

$speechCheckCode = @'
import importlib.util
import sys
mods = 'funasr,modelscope,onnxruntime,tiktoken,addict,more_itertools'.split(',')
sys.exit(0 if all(importlib.util.find_spec(m) for m in mods) else 1)
'@
python -c $speechCheckCode 2>$null
if ($LASTEXITCODE -ne 0) {
  Write-Host "[build] speech runtime dependencies missing, install from requirements.txt"
  python -m pip install -r requirements.txt
} else {
  Write-Host "[build] speech runtime dependencies already available, skip pip install"
}

python -m PyInstaller --version 2>$null
if ($LASTEXITCODE -ne 0) {
  Write-Host "[build] PyInstaller missing, install it now"
  python -m pip install pyinstaller
} else {
  Write-Host "[build] PyInstaller already available"
}

python scripts/prepare_runtime_bundle.py
python scripts/verify_runtime_bundle.py

$releaseRoot = Join-Path $root "dist"
$distDir = Join-Path $releaseRoot "AudioCNTool"
$buildDir = Join-Path $root "build"

if (Test-Path $distDir) {
  try {
    Remove-Item -LiteralPath $distDir -Recurse -Force -ErrorAction Stop
  } catch {
    $timestamp = Get-Date -Format "yyyyMMdd_HHmmss"
    $releaseRoot = Join-Path $root ("dist_rebuild_" + $timestamp)
    $distDir = Join-Path $releaseRoot "AudioCNTool"
    $buildDir = Join-Path $root ("build_rebuild_" + $timestamp)
    Write-Host "[warn] existing release directory is locked, switch to alternate output root: $releaseRoot"
  }
}

if (Test-Path $buildDir) {
  try {
    Remove-Item -LiteralPath $buildDir -Recurse -Force -ErrorAction Stop
  } catch {
    if ($buildDir -eq (Join-Path $root "build")) {
      $timestamp = Get-Date -Format "yyyyMMdd_HHmmss"
      $buildDir = Join-Path $root ("build_rebuild_" + $timestamp)
      if ($releaseRoot -eq (Join-Path $root "dist")) {
        $releaseRoot = Join-Path $root ("dist_rebuild_" + $timestamp)
        $distDir = Join-Path $releaseRoot "AudioCNTool"
      }
      Write-Host "[warn] existing build directory is locked, switch to alternate build root: $buildDir"
    } else {
      throw
    }
  }
}

$pyinstallerArgs = @(
  "--noconfirm",
  "--clean",
  "--windowed",
  "--name", "AudioCNTool",
  "--icon", $iconPath,
  "--distpath", $releaseRoot,
  "--workpath", $buildDir,
  "--specpath", $buildDir,
  "--collect-all", "torchaudio",
  "--collect-all", "funasr",
  "--collect-all", "modelscope",
  "--collect-all", "onnxruntime",
  "--collect-all", "tiktoken",
  "--hidden-import", "xlrd",
  "--hidden-import", "addict",
  "--hidden-import", "more_itertools",
  "--add-data", "${assetsDir};assets",
  "--add-data", "${modelsDir};models",
  "--add-data", "${toolsDir};tools",
  "--add-data", "${qaTemplateBuildDir};qa_templates",
  "--add-data", "${webStaticDir};src/webapp/static"
)

if (Test-Path $trimSampleDir) {
  $pyinstallerArgs += @("--add-data", ("{0};{1}" -f $trimSampleDir, $trimSampleDirName))
  Write-Host "[build] include default trim samples: $trimSampleDir"
}

$dfCheckCode = @'
import importlib.util
import sys
sys.exit(0 if importlib.util.find_spec('df') else 1)
'@
python -c $dfCheckCode
if ($LASTEXITCODE -eq 0) {
  $pyinstallerArgs += @("--collect-all", "df")
  Write-Host "[build] detected DeepFilterNet runtime, include module: df"
} else {
  Write-Host "[build] DeepFilterNet runtime not found, skip module collection"
}

$pyinstallerArgs += $mainScript
python scripts/pyinstaller_tempname_build.py @pyinstallerArgs
if ($LASTEXITCODE -ne 0) {
  Write-Host "[warn] temp-name PyInstaller build failed, retry with no-resource fallback"
  $fallbackTimestamp = Get-Date -Format "yyyyMMdd_HHmmss"
  $fallbackReleaseRoot = Join-Path $root ("dist_fallback_" + $fallbackTimestamp)
  $fallbackBuildDir = Join-Path $root ("build_fallback_" + $fallbackTimestamp)
  $fallbackArgs = @(
    "--noconfirm",
    "--clean",
    "--windowed",
    "--name", "AudioCNTool",
    "--icon", $iconPath,
    "--distpath", $fallbackReleaseRoot,
    "--workpath", $fallbackBuildDir,
    "--specpath", $fallbackBuildDir,
    "--collect-all", "torchaudio",
    "--collect-all", "funasr",
    "--collect-all", "modelscope",
    "--collect-all", "onnxruntime",
    "--collect-all", "tiktoken",
    "--hidden-import", "xlrd",
    "--hidden-import", "addict",
    "--hidden-import", "more_itertools",
    "--add-data", "${assetsDir};assets",
    "--add-data", "${modelsDir};models",
    "--add-data", "${toolsDir};tools",
    "--add-data", "${qaTemplateBuildDir};qa_templates",
    "--add-data", "${webStaticDir};src/webapp/static"
  )
  if (Test-Path $trimSampleDir) {
    $fallbackArgs += @("--add-data", ("{0};{1}" -f $trimSampleDir, $trimSampleDirName))
  }
  python -c $dfCheckCode
  if ($LASTEXITCODE -eq 0) {
    $fallbackArgs += @("--collect-all", "df")
  }
  $fallbackArgs += $mainScript
  python scripts/pyinstaller_noresource_build.py @fallbackArgs
  if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller fallback build failed with exit code $LASTEXITCODE"
  }
  $releaseRoot = $fallbackReleaseRoot
  $distDir = Join-Path $releaseRoot "AudioCNTool"
}

$releaseDir = $distDir
$internalDir = Join-Path $releaseDir "_internal"
if (Test-Path $internalDir) {
  Get-ChildItem -Path $internalDir -Filter "api-ms-win-*.dll" -File -ErrorAction SilentlyContinue |
    Remove-Item -Force -ErrorAction SilentlyContinue
  Remove-Item -LiteralPath (Join-Path $internalDir "ucrtbase.dll") -Force -ErrorAction SilentlyContinue
  Write-Host "[build] pruned app-local Windows API/UCRT DLLs for better Win10 compatibility"
}

$sidecarManifestPath = Join-Path $releaseDir "AudioCNTool.exe.manifest"
$sidecarManifest = @"
<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0">
  <assemblyIdentity
    type="win32"
    name="AudioCNTool"
    version="1.0.0.0"
    processorArchitecture="amd64" />
  <description>AudioCNTool</description>
  <dependency>
    <dependentAssembly>
      <assemblyIdentity
        type="win32"
        name="Microsoft.Windows.Common-Controls"
        version="6.0.0.0"
        processorArchitecture="*"
        publicKeyToken="6595b64144ccf1df"
        language="*" />
    </dependentAssembly>
  </dependency>
  <trustInfo xmlns="urn:schemas-microsoft-com:asm.v3">
    <security>
      <requestedPrivileges>
        <requestedExecutionLevel level="asInvoker" uiAccess="false" />
      </requestedPrivileges>
    </security>
  </trustInfo>
  <compatibility xmlns="urn:schemas-microsoft-com:compatibility.v1">
    <application>
      <supportedOS Id="{8e0f7a12-bfb3-4fe8-b9a5-48fd50a15a9a}" />
      <supportedOS Id="{1f676c76-80e1-4239-95bb-83d0f6d0da78}" />
      <supportedOS Id="{4f476546-9378-4f1b-8f66-8c0c1e3d6d6a}" />
      <supportedOS Id="{35138b9a-5d96-4fbd-8e2d-a2440225f93a}" />
      <supportedOS Id="{e2011457-1546-43c5-a5fe-008deee3d3f0}" />
    </application>
  </compatibility>
</assembly>
"@
Set-Content -LiteralPath $sidecarManifestPath -Value $sidecarManifest -Encoding UTF8
Write-Host "[build] wrote sidecar manifest: $sidecarManifestPath"

$archivePath = Join-Path $releaseRoot "AudioCNTool-portable.zip"
if (Test-Path $archivePath) { Remove-Item -LiteralPath $archivePath -Force }
$zipCode = @'
import sys
import zipfile
from pathlib import Path

source = Path(sys.argv[1])
target = Path(sys.argv[2])
root = source.parent
if target.exists():
    target.unlink()

with zipfile.ZipFile(target, 'w', compression=zipfile.ZIP_DEFLATED, allowZip64=True) as archive:
    for path in sorted(source.rglob('*')):
        if path.is_file():
            archive.write(path, path.relative_to(root).as_posix())
'@
Write-Host "[build] compress portable archive with ZIP64 support"
python -c $zipCode $releaseDir $archivePath
if ($LASTEXITCODE -ne 0) {
  throw "portable archive compression failed with exit code $LASTEXITCODE"
}

Write-Host "[ok] build complete. output: $releaseDir"
Write-Host "[ok] portable archive: $archivePath"
