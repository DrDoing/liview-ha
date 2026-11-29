# Vorschau: liview-ha lokal mit den Bildern von HAOS, nur lesend ueber die Samba-Freigabe.
# Es wird nichts aufgenommen und nichts auf die Freigabe geschrieben. Videos, Vorschaubilder
# und Protokoll landen in vorschau-media\ im Repo.
# Aufruf: powershell -File dev\vorschau.ps1 -Quelle \\<HA-IP>\media\liview
param(
    [Parameter(Mandatory = $true)][string]$Quelle,
    [int]$Port = 8097
)
$ErrorActionPreference = "Stop"
$repo = Split-Path $PSScriptRoot -Parent
$python = Join-Path $repo ".venv\Scripts\python.exe"

if (-not (Test-Path (Join-Path $Quelle "liview.db"))) {
    throw "Keine liview-Ablage unter $Quelle - ist die Freigabe erreichbar?"
}
if (-not (Test-Path $python)) {
    Write-Host "Lege .venv an (einmalig) ..."
    py -3.12 -m venv (Join-Path $repo ".venv")
    & $python -m pip install --quiet -r (Join-Path $repo "liview-ha\requirements.txt") imageio-ffmpeg
}

$env:LIVIEW_SOURCE = $Quelle
$env:LIVIEW_OUTPUT = Join-Path $repo "vorschau-media"
$env:LIVIEW_PORT = "$Port"
$env:LIVIEW_FFMPEG = & $python -c "import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())"
$env:PYTHONPATH = Join-Path $repo "liview-ha"
& $python -m app.main
