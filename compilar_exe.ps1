# Compila PriceTec.exe (ícono en la bandeja) con el compilador de C# incluido en Windows.
# Uso:  .\compilar_exe.ps1
$ErrorActionPreference = "Stop"
$carpeta = $PSScriptRoot
$csc = Join-Path $env:WINDIR "Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if (-not (Test-Path $csc)) { $csc = Join-Path $env:WINDIR "Microsoft.NET\Framework\v4.0.30319\csc.exe" }
if (-not (Test-Path $csc)) { throw "No se encontró csc.exe (.NET Framework 4)." }

$salida = Join-Path $carpeta "PriceTec.exe"
& $csc /nologo /target:winexe /optimize+ /codepage:65001 `
    "/win32icon:$(Join-Path $carpeta 'pricetec.ico')" "/out:$salida" `
    /reference:System.Windows.Forms.dll /reference:System.Drawing.dll `
    (Join-Path $carpeta "lanzador\PriceTec.cs")
if ($LASTEXITCODE -ne 0) { throw "La compilación falló." }
Write-Host "Listo: $salida"
