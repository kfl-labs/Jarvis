<#
.SYNOPSIS
  Lance Jarvis (sans fenetre) et ouvre l'interface. Aucun chemin de machine ecrit en dur.
.DESCRIPTION
  - Python : .venv (cree par install.ps1) ; a defaut un dossier "venv".
  - FFmpeg : cherche d'abord dans le PATH, puis dans l'installation winget (Gyan.FFmpeg).
  - CUDA/cuDNN : les bibliotheques installees par "install.ps1 -Cuda" sont ajoutees au PATH ;
    pour d'autres emplacements, definis la variable d'environnement JARVIS_EXTRA_PATH (dossiers separes par ;).
  - Si Jarvis tourne deja, ouvre seulement l'interface.
#>
$ErrorActionPreference = "Stop"
$Racine = $PSScriptRoot
$Url = "http://127.0.0.1:8765"

function Alerte($t) {
    Add-Type -AssemblyName System.Windows.Forms
    [System.Windows.Forms.MessageBox]::Show($t, "Jarvis", "OK", "Error") | Out-Null
}

# La page d'accueil est la seule route sans jeton de session : /api/status renvoie 403 au lanceur.
function Jarvis-Repond {
    try { return ((Invoke-WebRequest -Uri "$Url/" -UseBasicParsing -TimeoutSec 1).StatusCode -eq 200) } catch { return $false }
}

if (-not (Jarvis-Repond)) {
    $pyw = @((Join-Path $Racine ".venv\Scripts\pythonw.exe"), (Join-Path $Racine "venv\Scripts\pythonw.exe")) | Where-Object { Test-Path $_ } | Select-Object -First 1
    if (-not $pyw) { Alerte "Environnement Python introuvable. Lance d'abord install.ps1 (voir le README)."; exit 1 }
    if (-not (Test-Path (Join-Path $Racine "jarvis_chat.py"))) { Alerte "jarvis_chat.py introuvable dans $Racine"; exit 1 }

    Write-Host ""
    Write-Host "  Jarvis demarre... l'interface s'ouvre toute seule (la premiere fois, compter jusqu'a une minute)."
    Write-Host "  Cette fenetre se ferme d'elle-meme : ne la ferme pas avant l'ouverture de la page."

    $ajouts = @()
    if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue)) {
        $winget = Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Packages"
        if (Test-Path $winget) {
            $ff = Get-ChildItem -Path $winget -Filter "ffmpeg.exe" -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1
            if ($ff) { $ajouts += $ff.DirectoryName }
        }
    }
    foreach ($racineVenv in @((Join-Path $Racine ".venv"), (Join-Path $Racine "venv"))) {
        $nvidia = Join-Path $racineVenv "Lib\site-packages\nvidia"
        if (Test-Path $nvidia) { $ajouts += (Get-ChildItem -Path $nvidia -Directory | ForEach-Object { Join-Path $_.FullName "bin" } | Where-Object { Test-Path $_ }) }
    }
    if ($env:JARVIS_EXTRA_PATH) { $ajouts += ($env:JARVIS_EXTRA_PATH -split ";" | Where-Object { $_ }) }
    if ($ajouts.Count -gt 0) { $env:Path = (($ajouts | Select-Object -Unique) -join ";") + ";" + $env:Path }

    Start-Process -FilePath $pyw -ArgumentList @("`"$(Join-Path $Racine 'jarvis_chat.py')`"") -WorkingDirectory $Racine -WindowStyle Hidden
    $limite = (Get-Date).AddSeconds(120)
    while ((Get-Date) -lt $limite -and -not (Jarvis-Repond)) { Start-Sleep -Milliseconds 500 }
    if (-not (Jarvis-Repond)) { Alerte "Jarvis ne repond pas au bout de 2 minutes. Les messages d'erreur sont dans :`n$(Join-Path $Racine 'jarvis_chat.log')"; exit 1 }
}
Start-Process $Url
