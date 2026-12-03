<#
.SYNOPSIS
  Installation de Jarvis sur une machine Windows 11 (aucune donnee personnelle, aucun chemin ecrit en dur).

.DESCRIPTION
  Depuis le dossier de Jarvis, dans PowerShell :
      powershell -ExecutionPolicy Bypass -File .\install.ps1                 # base : Python, dependances, Ollama + modele
      powershell -ExecutionPolicy Bypass -File .\install.ps1 -Navigateur     # + navigateur pilote (Chromium)
      powershell -ExecutionPolicy Bypass -File .\install.ps1 -Tout           # tout, sauf les moteurs carte graphique en option
      powershell -ExecutionPolicy Bypass -File .\install.ps1 -Chatterbox     # + second moteur du studio vocal, usage commercial possible (MIT)
      powershell -ExecutionPolicy Bypass -File .\install.ps1 -Verifier       # ne change rien : dit ce qui est pret, ce qui manque

  Les etapes deja faites sont reprises sans rien casser (relancer le script est sans danger).
  Les moteurs (Navigateur, Voix, Audio, Photo) vont dans le dossier de donnees : -DataRoot "D:\Jarvis_data"
  (sinon variable JARVIS_DATA_ROOT, sinon le reglage deja enregistre, sinon le sous-dossier "data" du projet).

.PARAMETER DataRoot       Dossier des donnees et moteurs de Jarvis.
.PARAMETER Modele         Modele Ollama a telecharger (defaut : qwen3:8b, environ 5 Go).
.PARAMETER Cuda           Installe les bibliotheques CUDA 12 / cuDNN 9 via pip (dictee sur carte NVIDIA, sans installer le kit CUDA).
.PARAMETER Navigateur     Navigateur pilote par Jarvis (Playwright + Chromium, environ 300 Mo).
.PARAMETER Voix           Studio vocal XTTS-v2, moteur processeur.     -VoixGpu : moteur carte NVIDIA (PyTorch CUDA).
.PARAMETER Chatterbox     Studio vocal, second moteur Chatterbox multilingue (licence MIT : usage commercial possible, reglage d'emotion). Environnement a part (VoiceTTS\venv_chatterbox), environ 12 Go. Pas compris dans -Tout.
.PARAMETER Audio          Studio audio (separation voix/instruments), moteur processeur.  -AudioGpu : DirectML (carte graphique).
.PARAMETER Photo          Studio photo (SDXL, carte NVIDIA, environ 8 Go de modele).
.PARAMETER Retouche       Moteur de retouche de zone (SDXL inpainting, environ 5 Go) ; demande -Photo deja installe.
.PARAMETER Auto          Installation simple en un geste (utilisee par Installer_Jarvis.bat) : base + navigateur + raccourci + Ollama (winget) + bibliotheques CUDA si la carte NVIDIA est assez recente (capacite de calcul 5.0 minimum).
.PARAMETER Raccourci      Cree le raccourci "Jarvis" sur le Bureau et dans le menu Demarrer (a epingler ensuite a la barre des taches : voir la fin du script).
.PARAMETER InstallerOllama  Installe Ollama avec winget s'il est absent.
.PARAMETER SansModele     Ne telecharge pas le modele Ollama.
.PARAMETER SansDictee     Ne telecharge pas a l'avance le modele de dictee (Whisper medium, environ 1,5 Go) : il se telecharge alors a la premiere dictee.
.PARAMETER Verifier       Controle seulement.

  NOTE HONNETE : la base, le navigateur et le controle (-Verifier) viennent de l'installation reelle de l'auteur.
  Les moteurs Voix, Audio, Photo et Retouche n'ont pas encore ete rejoues sur une machine vierge : si une etape echoue,
  le script le dit en clair et s'arrete sur cette etape, sans toucher au reste.
#>
[CmdletBinding()]
param(
    [string]$DataRoot = "",
    [string]$Modele = "qwen3:8b",
    [switch]$Cuda,
    [switch]$Navigateur,
    [switch]$Voix,
    [switch]$VoixGpu,
    [switch]$Chatterbox,
    [switch]$Audio,
    [switch]$AudioGpu,
    [switch]$Photo,
    [switch]$Retouche,
    [switch]$Tout,
    [switch]$Raccourci,
    [switch]$Auto,
    [switch]$InstallerOllama,
    [switch]$SansModele,
    [switch]$SansDictee,
    [switch]$Verifier
)

$ErrorActionPreference = "Stop"
# Accents et barres de progression lisibles : la fenetre et les programmes lances (Python, Node) parlent tous en UTF-8
$env:PYTHONIOENCODING = "utf-8"
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }
$Racine = $PSScriptRoot
# V8.81 : tout ce qui s'affiche est aussi garde dans jarvis_installation.log (a cote de ce fichier) pour pouvoir diagnostiquer apres coup.
$JournalInstall = Join-Path $PSScriptRoot "jarvis_installation.log"
try {
    if ((Test-Path $JournalInstall) -and ((Get-Item $JournalInstall).Length -gt 2MB)) { Move-Item -Force $JournalInstall "$JournalInstall.old" }
    Start-Transcript -Path $JournalInstall -Append | Out-Null
    Write-Host "(journal de cette installation : $JournalInstall)"
} catch { }
$Venv = Join-Path $Racine ".venv"
$VenvPy = Join-Path $Venv "Scripts\python.exe"
if ($Tout) { $Navigateur = $true; $Voix = $true; $Audio = $true; $Photo = $true; $Retouche = $true; $Raccourci = $true }
if ($Auto) {
    $Navigateur = $true; $Raccourci = $true; $InstallerOllama = $true
}
if ($VoixGpu) { $Voix = $true }
if ($Retouche) { $Photo = $true }

function Say($t)  { Write-Host ""; Write-Host "== $t" -ForegroundColor Cyan }
function Ok($t)   { Write-Host "   OK  $t" -ForegroundColor Green }
function Warn($t) { Write-Host "   !!  $t" -ForegroundColor Yellow }
function Info($t) { Write-Host "       $t" }

function Run([string]$exe, [string[]]$arguments) {
    # Out-Host : la sortie du programme s'affiche mais n'est pas "retournee" par la fonction (sinon New-EngineVenv renverrait tout le texte de pip au lieu du seul chemin de python.exe)
    & $exe @arguments | Out-Host
    if ($LASTEXITCODE -ne 0) { throw "Commande en echec ($LASTEXITCODE) : $exe $($arguments -join ' ')" }
}

function Update-PathFromRegistry {
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")
}

function Find-Python {
    $candidates = @(@("py", "-3.12"), @("py", "-3.13"), @("py", "-3.11"), @("python"))
    # Python officiel : Windows garde la liste des installations dans le registre (c'est l'endroit prevu pour les retrouver, meme hors du PATH)
    foreach ($racine in @("HKCU:\Software\Python\PythonCore", "HKLM:\Software\Python\PythonCore", "HKLM:\Software\WOW6432Node\Python\PythonCore")) {
        if (-not (Test-Path $racine)) { continue }
        foreach ($cle in (Get-ChildItem $racine -ErrorAction SilentlyContinue)) {
            if ($cle.PSChildName -notmatch '^3\.(1[0-3])') { continue }
            try {
                $info = Get-Item (Join-Path $racine "$($cle.PSChildName)\InstallPath") -ErrorAction Stop
                $exe = $info.GetValue("ExecutablePath")
                if (-not $exe) { $exe = Join-Path ([string]$info.GetValue("")) "python.exe" }
                if ($exe -and (Test-Path $exe)) { $candidates += , @($exe) }
            } catch { }
        }
    }
    foreach ($v in @("312", "313", "311")) {
        foreach ($base in @((Join-Path $env:LOCALAPPDATA "Programs\Python\Python$v"), (Join-Path $env:ProgramFiles "Python$v"))) {
            $exe = Join-Path $base "python.exe"
            if (Test-Path $exe) { $candidates += , @($exe) }
        }
    }
    foreach ($c in $candidates) {
        try {
            $exe = $c[0]; $pre = @(); if ($c.Count -gt 1) { $pre = @($c[1]) }
            $v = (& $exe @pre -c "import sys;print('%d.%d' % sys.version_info[:2])" 2>$null)
            if ($LASTEXITCODE -eq 0 -and $v -match '^3\.(1[0-3])$') {
                $real = (& $exe @pre -c "import sys;print(sys.executable)").Trim()
                return @{ Exe = $real; Version = $v }
            }
        } catch { }
    }
    return $null
}

function Resolve-DataRoot {
    $ErrorActionPreference = "Continue"   # un programme qui ecrit sur sa sortie d'erreur ne doit pas faire echouer le script
    if ($DataRoot) { return $DataRoot }
    if ($env:JARVIS_DATA_ROOT) { return $env:JARVIS_DATA_ROOT }
    if (Test-Path $VenvPy) {
        $line = (& $VenvPy (Join-Path $Racine "jarvis_config.py") --show 2>$null) | Where-Object { $_ -like "dossier de donn*" } | Select-Object -First 1
        if ($line) { return ($line -replace '^[^:]*:\s*', '').Trim() }
    }
    return (Join-Path $Racine "data")
}

function Test-CudaGpu {
    # CUDA 12 / cuDNN 9 demandent une carte NVIDIA recente (capacite de calcul 5.0 minimum, generation Maxwell, 2014).
    # Une carte plus ancienne, ou absente : pas de bibliotheques CUDA, la dictee utilise le processeur.
    $ErrorActionPreference = "Continue"
    if (-not (Get-Command nvidia-smi -ErrorAction SilentlyContinue)) { return $false }
    $cap = "$(& nvidia-smi --query-gpu=compute_cap --format=csv,noheader 2>$null | Select-Object -First 1)".Trim()
    $val = 0.0
    if ([double]::TryParse($cap, [Globalization.NumberStyles]::Float, [Globalization.CultureInfo]::InvariantCulture, [ref]$val)) { return ($val -ge 5.0) }
    # pilote trop ancien pour repondre a cette question : on juge sur le nom de la carte
    $nom = "$(& nvidia-smi --query-gpu=name --format=csv,noheader 2>$null | Select-Object -First 1)"
    return [bool]($nom -match 'RTX|GTX\s*(9[5-9]\d|1\d{3})')
}

function Test-OllamaUp {
    try { Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/version" -TimeoutSec 3 | Out-Null; return $true } catch { return $false }
}

function Start-OllamaServer {
    # Juste apres son installation, Ollama met quelques secondes a demarrer (ou ne demarre pas) : on attend, puis on le lance nous-memes.
    if (Test-OllamaUp) { return $true }
    Info "Ollama ne repond pas encore : attente (l'application demarre de son cote)..."
    for ($i = 0; $i -lt 8; $i++) { Start-Sleep -Seconds 2; if (Test-OllamaUp) { return $true } }
    $exe = (Get-Command ollama -ErrorAction SilentlyContinue).Source
    if ($exe) {
        Info "Demarrage du service Ollama..."
        Start-Process -FilePath $exe -ArgumentList "serve" -WindowStyle Hidden
        for ($i = 0; $i -lt 20; $i++) { Start-Sleep -Seconds 2; if (Test-OllamaUp) { return $true } }
    }
    return $false
}

function Get-OllamaModels {
    # Par l'interface web d'Ollama : pas de programme a lancer, donc pas d'erreur de console quand le service est arrete.
    try { return @((Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 10).models | ForEach-Object { $_.name }) } catch { return @() }
}

function Test-ModeleOllama([string]$nom) {
    $noms = Get-OllamaModels
    return (($noms -contains $nom) -or ($noms -contains "${nom}:latest"))
}

# ---------------------------------------------------------------- controle seulement
if ($Verifier) {
    $ErrorActionPreference = "Continue"   # simple controle : rien ne doit s'interrompre sur un message d'erreur de programme
    Say "Controle de l'installation (rien n'est modifie)"
    $py = Find-Python
    if ($py) { Ok "Python $($py.Version) : $($py.Exe)" } else { Warn "Python 3.10 a 3.13 introuvable (recommande : 3.12, https://www.python.org/downloads/)" }
    if (Test-Path $VenvPy) {
        Ok "Environnement du projet : $Venv"
        & $VenvPy -c "import faster_whisper, ddgs, uiautomation; print('dependances de base : presentes')" 2>$null
        if ($LASTEXITCODE -ne 0) { Warn "Dependances de base incompletes : relance install.ps1" } else { Ok "dependances de base presentes" }
    } else { Warn "Environnement absent : lance install.ps1" }
    $data = Resolve-DataRoot
    Info "Dossier de donnees : $data"
    foreach ($m in @(@("Navigateur", "Navigateur\installe.ok"), @("Voix (processeur)", "VoiceTTS\venv\Scripts\python.exe"), @("Voix (carte)", "VoiceTTS\venv_gpu\Scripts\python.exe"), @("Voix Chatterbox (usage commercial)", "VoiceTTS\venv_chatterbox\installe.ok"),
                     @("Audio (processeur)", "AudioSeparation\venv\Scripts\audio-separator.exe"), @("Audio (DirectML)", "AudioSeparation\venv_gpu\Scripts\audio-separator.exe"),
                     @("Photo", "ImageStudio\modeles\sdxl-base-1.0\model_index.json"), @("Retouche", "ImageStudio\modeles\sdxl-inpainting-0.1\unet\config.json"))) {
        if (Test-Path (Join-Path $data $m[1])) { Ok "$($m[0]) : installe" } else { Info "$($m[0]) : non installe (optionnel)" }
    }
    if (Get-Command ollama -ErrorAction SilentlyContinue) {
        Ok "Ollama present"
        if (-not (Test-OllamaUp)) { Warn "Ollama est installe mais ne repond pas : lance l'application Ollama (menu Demarrer)." }
        elseif (Test-ModeleOllama $Modele) { Ok "modele $Modele present" } else { Warn "modele $Modele absent : ollama pull $Modele" }
    } else { Warn "Ollama absent (https://ollama.com/download ou : winget install -e --id Ollama.Ollama)" }
    if (Test-Path (Join-Path ([Environment]::GetFolderPath("Desktop")) "Jarvis.lnk")) { Ok "Raccourci Jarvis sur le Bureau" } else { Info "Pas de raccourci sur le Bureau (optionnel) : install.ps1 -Raccourci" }
    if (Get-Command ffmpeg -ErrorAction SilentlyContinue) { Ok "FFmpeg present" } else { Info "FFmpeg absent (utile aux studios audio/vocal et à l Atelier de coupe) : winget install -e --id Gyan.FFmpeg" }
    if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) { Ok ("Carte NVIDIA : " + ((& nvidia-smi --query-gpu=name,memory.total --format=csv,noheader) -join " | ")) } else { Info "Pas de carte NVIDIA detectee : la dictee utilisera le processeur (plus lent)" }
    return
}

# ---------------------------------------------------------------- choix des studios optionnels (installation simple seulement)
# Les questions sont posees ICI, avant tout telechargement : ensuite l'installation tourne sans rien demander. Reponse par defaut = non.
# Pas de question si un studio est deja demande par une option (-Voix, -Audio, -Photo, -Retouche, -Tout) ou si la console n'est pas interactive.
function Test-LiensSymboliques {
    # Les modeles Hugging Face (voix, images) sont ranges avec des liens symboliques : Windows ne les autorise a un compte normal que si le Mode developpeur est actif (ou en administrateur).
    $ErrorActionPreference = "Continue"
    $dossier = Join-Path $env:TEMP ("jarvis_lien_test_" + [guid]::NewGuid().ToString("N"))
    try {
        New-Item -ItemType Directory -Path $dossier -Force | Out-Null
        $cible = Join-Path $dossier "cible.txt"
        Set-Content -Path $cible -Value "x"
        New-Item -ItemType SymbolicLink -Path (Join-Path $dossier "lien.txt") -Target $cible -ErrorAction Stop | Out-Null
        return $true
    } catch { return $false }
    finally { Remove-Item -LiteralPath $dossier -Recurse -Force -ErrorAction SilentlyContinue }
}

function Ask-Oui([string]$question) {
    $r = Read-Host $question
    return [bool]($r -match '^(o|oui|y|yes)$')
}
function Get-EspaceLibreGo([string]$chemin) {
    # espace libre (en Go) du disque qui porte ce dossier ; -1 si on ne sait pas (dossier reseau...)
    try {
        $racineDisque = [System.IO.Path]::GetPathRoot([System.IO.Path]::GetFullPath($chemin))
        return [int][math]::Floor((New-Object System.IO.DriveInfo($racineDisque)).AvailableFreeSpace / 1GB)
    } catch { return -1 }
}

function Verifier-Espace([string]$nom, [int]$besoinGo) {
    # arrete proprement UN studio (pas toute l'installation) si le disque choisi est trop plein
    $libre = Get-EspaceLibreGo $dossierDonnees
    if ($libre -ge 0 -and $libre -lt $besoinGo) {
        $disque = [System.IO.Path]::GetPathRoot([System.IO.Path]::GetFullPath($dossierDonnees))
        throw "Espace disque insuffisant sur $disque : $nom demande environ $besoinGo Go, il reste $libre Go. Libere de la place, ou installe Jarvis sur un autre disque (option -DataRoot)."
    }
}

# Tout ce qui se telecharge (pip, modeles, fichiers temporaires) reste sur le disque des donnees de Jarvis :
# par defaut Windows met le temporaire de pip et les modeles dans le profil de l'utilisateur (disque C:), qui deborde vite.
$dossierDonnees = Resolve-DataRoot
$dossierCache = Join-Path $dossierDonnees "cache"
try {
    foreach ($sous in @("tmp", "pip", "huggingface", "tts")) { New-Item -ItemType Directory -Force -Path (Join-Path $dossierCache $sous) | Out-Null }
    $env:TEMP = Join-Path $dossierCache "tmp"
    $env:TMP = $env:TEMP
    $env:PIP_CACHE_DIR = Join-Path $dossierCache "pip"
    $env:HF_HOME = Join-Path $dossierCache "huggingface"
    $env:TTS_HOME = Join-Path $dossierCache "tts"
} catch {
    Warn "Impossible de ranger les telechargements dans $dossierCache : ils iront dans le profil de l'utilisateur (disque C:)."
}

$LicenceVoixAcceptee = $false
if ($Auto -and -not ($Tout -or $Voix -or $Audio -or $Photo -or $Retouche)) {
    $interactif = [Environment]::UserInteractive
    try { if ([Console]::IsInputRedirected) { $interactif = $false } } catch { }
    if ($interactif) {
        Say "Studios optionnels (reponse par defaut : non, appuie simplement sur Entree)"
        $libreMenu = Get-EspaceLibreGo $dossierDonnees
        if ($libreMenu -ge 0) { Info "Disque d'installation ($([System.IO.Path]::GetPathRoot([System.IO.Path]::GetFullPath($dossierDonnees)))) : $libreMenu Go libres. Tout y est installe : Jarvis, les moteurs, les modeles telecharges et les fichiers temporaires." }
        Info "La base (chat, dictee, navigateur, modules) s'installe dans tous les cas. Les studios ci-dessous sont lourds : choisis ceux que tu veux."
        Info "Tu pourras en ajouter plus tard avec install.ps1 -Voix, -Audio, -Photo ou -Retouche."
        Warn "Les installateurs des studios n'ont pas encore ete rejoues sur une machine vierge : si l'un echoue, le reste de Jarvis n'est pas touche."
        $gpuNvidia = Test-CudaGpu
        Info ""
        Info "Studio vocal : voix clonee XTTS-v2 (environ 2 Go de modele, plus le moteur)."
        if (-not (Test-LiensSymboliques)) {
            Warn "Windows n'autorise pas les liens symboliques pour ce compte : le modele de voix sera telecharge par copie de fichiers (plus lourd sur le disque)."
            Warn "Pour les autoriser : Mode developpeur (Windows + R, taper ms-settings:developers ; Systeme > Avance > Pour les developpeurs), ou installateur lance en administrateur. Si le Mode developpeur est deja actif, une regle de securite de Windows l'interdit."
        }
        Warn "Le modele XTTS-v2 est sous licence CPML (usage NON commercial) : https://coqui.ai/cpml"
        if (Ask-Oui "Installer le studio vocal ET accepter cette licence ? (o/N)") {
            $Voix = $true; $LicenceVoixAcceptee = $true
            if ($gpuNvidia) { $VoixGpu = $true }
        }
        Info ""
        Info "Studio audio : separer voix et instruments, transcrire des chansons (le modele de separation se telecharge a la premiere utilisation)."
        if (Ask-Oui "Installer le studio audio ? (o/N)") {
            $Audio = $true
            if ($gpuNvidia) { $AudioGpu = $true }
        }
        Info ""
        Info "Studio photo : generation d'images Stable Diffusion XL (environ 8 Go de modele, carte NVIDIA necessaire)."
        if (-not $gpuNvidia) { Warn "Aucune carte NVIDIA compatible detectee : le studio photo ne serait pas utilisable sur cet ordinateur." }
        if (Ask-Oui "Installer le studio photo ? (o/N)") { $Photo = $true }
        if ($Photo) {
            Info ""
            Info "Retouche de zone : retoucher une partie d'une image (environ 5 Go de plus)."
            if (Ask-Oui "Installer la retouche ? (o/N)") { $Retouche = $true }
        }
        Info ""
    } else {
        Info "Console non interactive : aucun studio optionnel installe (ajoute-les avec install.ps1 -Voix, -Audio, -Photo ou -Retouche)."
    }
}

# ---------------------------------------------------------------- 1. Python et dependances
if ($Auto -and -not $Cuda) {
    if (Test-CudaGpu) { $Cuda = $true }
    elseif (Get-Command nvidia-smi -ErrorAction SilentlyContinue) { Info "Carte NVIDIA ancienne ou non reconnue : pas de bibliotheques CUDA, la dictee utilisera le processeur (plus lent)." }
}
Say "1/6  Python et dependances de base"
$py = Find-Python
if (-not $py -and $Auto -and (Get-Command winget -ErrorAction SilentlyContinue)) {
    Info "Python 3.12 est absent : installation avec winget (quelques minutes)..."
    Run "winget" @("install", "-e", "--id", "Python.Python.3.12", "--accept-package-agreements", "--accept-source-agreements")
    Update-PathFromRegistry
    $py = Find-Python
}
if (-not $py) { throw "Python 3.10 a 3.13 introuvable. Installe Python 3.12 (https://www.python.org/downloads/, coche 'Add to PATH') puis relance ce script." }
if ($py.Version -ne "3.12") { Warn "Python $($py.Version) detecte ; Jarvis est developpe et teste avec 3.12." } else { Ok "Python $($py.Version)" }
if (-not (Test-Path $VenvPy)) { Run $py.Exe @("-m", "venv", $Venv) }
Run $VenvPy @("-m", "pip", "install", "--upgrade", "pip")
Run $VenvPy @("-m", "pip", "install", "-r", (Join-Path $Racine "requirements.txt"))
Ok "environnement : $Venv"

if ($Cuda) {
    Say "Bibliotheques CUDA 12 / cuDNN 9 pour la dictee sur carte NVIDIA"
    Run $VenvPy @("-m", "pip", "install", "nvidia-cublas-cu12", "nvidia-cudnn-cu12==9.*")
    Ok "installees dans l'environnement (le lanceur les ajoute au PATH)"
}

if (-not $SansDictee) {
    Say "Modele de dictee (Whisper medium, environ 1,5 Go, une seule fois)"
    $env:HF_HUB_DISABLE_SYMLINKS_WARNING = "1"
    try {
        Run $VenvPy @("-c", "from faster_whisper.utils import download_model as d; print('modele de dictee pret :', d('medium'))")
        Ok "modele de dictee present"
    } catch {
        Warn "Telechargement du modele de dictee impossible maintenant (connexion ?) : il sera telecharge a la premiere dictee."
    }
}

# ---------------------------------------------------------------- 2. dossier de donnees
Say "2/6  Dossier de donnees et reglages"
$data = Resolve-DataRoot
if ($DataRoot) { Run $VenvPy @((Join-Path $Racine "jarvis_config.py"), "--data-root", $DataRoot) | Out-Null }
New-Item -ItemType Directory -Force -Path $data | Out-Null
$cfg = Join-Path $Racine "jarvis_config.json"
if (-not (Test-Path $cfg) -and -not $env:JARVIS_CONFIG) {
    Copy-Item (Join-Path $Racine "config.example.json") $cfg
    Warn "jarvis_config.json cree (sans prenom ni ville) : au premier demarrage, Jarvis te pose ses questions de base (prenom, Internet, ville) ; tu pourras tout changer ensuite en le disant dans le chat."
}
Ok "donnees : $data"

# ---------------------------------------------------------------- 3. Ollama et modele
Say "3/6  Ollama et modele de langage"
if (-not (Get-Command ollama -ErrorAction SilentlyContinue)) {
    if ($InstallerOllama -and (Get-Command winget -ErrorAction SilentlyContinue)) {
        Run "winget" @("install", "-e", "--id", "Ollama.Ollama", "--accept-package-agreements", "--accept-source-agreements")
        $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")
    }
}
if (Get-Command ollama -ErrorAction SilentlyContinue) {
    Ok "Ollama present"
    if (-not $SansModele) {
        if (-not (Start-OllamaServer)) {
            Warn "Ollama est installe mais ne repond pas (http://127.0.0.1:11434). Lance l'application Ollama (menu Demarrer), attends son icone pres de l'horloge, puis relance ce script : le modele $Modele sera alors telecharge."
        }
        elseif (Test-ModeleOllama $Modele) { Ok "modele $Modele deja present" }
        else {
            $libreOllama = Get-EspaceLibreGo (Join-Path $env:USERPROFILE ".ollama")
            if ($libreOllama -ge 0 -and $libreOllama -lt 8) { Warn "Ollama range ses modeles dans ton profil Windows ($([System.IO.Path]::GetPathRoot($env:USERPROFILE))) : il n'y reste que $libreOllama Go pour le modele $Modele (environ 5 Go). Libere de la place avant de continuer." }
            Info "Telechargement de $Modele (plusieurs Go, reprise possible)..."; Run "ollama" @("pull", $Modele); Ok "modele $Modele"
        }
    }
} else {
    Warn "Ollama est absent : installe-le (https://ollama.com/download) ou relance avec -InstallerOllama, puis : ollama pull $Modele"
}
if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue)) { Info "FFmpeg absent (utile aux studios audio/vocal et à l Atelier de coupe) : winget install -e --id Gyan.FFmpeg" }

# ---------------------------------------------------------------- 4. moteurs optionnels
function New-EngineVenv([string]$dir) {
    New-Item -ItemType Directory -Force -Path $dir | Out-Null
    $p = Join-Path $dir "Scripts\python.exe"
    if (-not (Test-Path $p)) { Run $py.Exe @("-m", "venv", $dir) }
    Run $p @("-m", "pip", "install", "--upgrade", "pip")
    return $p
}

if ($Navigateur) {
    Say "4/6  Navigateur (Playwright + Chromium, lecture seule)"
    $root = Join-Path $data "Navigateur"
    $p = New-EngineVenv (Join-Path $root "venv")
    $env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $root "navigateurs"
    Remove-Item (Join-Path $root "installe.ok") -ErrorAction SilentlyContinue
    Run $p @("-m", "pip", "install", "playwright")
    Run $p @("-m", "playwright", "install", "chromium")
    Run $p @("-c", "from playwright.sync_api import sync_playwright as s; p=s().start(); b=p.chromium.launch(headless=True); pg=b.new_page(); pg.goto('data:text/html,<title>ok</title>'); t=pg.title(); b.close(); p.stop(); raise SystemExit(0 if t=='ok' else 1)")
    Set-Content -Path (Join-Path $root "installe.ok") -Value "ok"
    Ok "Chromium repond (tout est dans $root)"
}

$StudiosEnEchec = @()
function Echec-Studio([string]$nom, $erreur) {
    $script:StudiosEnEchec += $nom
    Warn "$nom : l'installation a echoue (le reste de Jarvis n'est pas touche)."
    Warn ("Cause : " + ("$($erreur.Exception.Message)" -split "`n" | Select-Object -First 2) -join " ")
    if ("$($erreur.Exception.Message)" -match "1314|privil") { Warn "Windows refuse les liens symboliques (Mode developpeur : Windows + R, ms-settings:developers ; ou installateur lance en administrateur). Envoie le texte de l'erreur pour qu'on corrige." }
}

if ($Voix) {
    try {
        Say "4/6  Studio vocal XTTS-v2"
        Verifier-Espace "le studio vocal" $(if ($VoixGpu) { 13 } else { 8 })
        Warn "Le modele XTTS-v2 est sous licence CPML (usage NON commercial) : https://coqui.ai/cpml"
        if ($LicenceVoixAcceptee) { $reponse = "o" } else { $reponse = Read-Host "Tu l'as lue et tu l'acceptes ? (o/N)" }
        if ($reponse -notmatch '^(o|oui|y|yes)$') { Warn "Studio vocal ignore (licence non acceptee)." }
        else {
            $root = Join-Path $data "VoiceTTS"
            $cpu = New-EngineVenv (Join-Path $root "venv")
            Run $cpu @("-m", "pip", "install", "-r", (Join-Path $Racine "engines\voice_tts\requirements_cpu.txt"), "--extra-index-url", "https://download.pytorch.org/whl/cpu")
            $moteur = $cpu
            if ($VoixGpu) {
                $gpu = New-EngineVenv (Join-Path $root "venv_gpu")
                Run $gpu @("-m", "pip", "install", "torch", "torchaudio", "--index-url", "https://download.pytorch.org/whl/cu128")
                Run $gpu @("-m", "pip", "install", "-r", (Join-Path $Racine "engines\voice_tts\requirements_gpu.txt"))
                $moteur = $gpu
            }
            Info "Telechargement du modele XTTS-v2 (environ 2 Go, une seule fois)..."
            $env:COQUI_TOS_AGREED = "1"
            # sans le privilege des liens symboliques (Windows, compte normal), huggingface_hub plante (WinError 1314) : on lui dit de COPIER les fichiers a la place
            $sansLiens = "exec('try:\n import huggingface_hub.file_download as f\n f.are_symlinks_supported = lambda *a, **k: False\nexcept Exception: pass')"
            Run $moteur @("-c", "$sansLiens; from TTS.api import TTS; TTS('tts_models/multilingual/multi-dataset/xtts_v2'); print('modele pret')")
            Remove-Item Env:\COQUI_TOS_AGREED -ErrorAction SilentlyContinue
            Ok "Studio vocal installe dans $root"
        }
    } catch {
        Echec-Studio "Studio vocal" $_
    }
}

if ($Chatterbox) {
    try {
        Say "4/6  Studio vocal : moteur Chatterbox (usage commercial possible)"
        Verifier-Espace "le moteur Chatterbox" 12
        Info "Licence du moteur : MIT (usage commercial autorise). Chaque audio porte un filigrane inaudible PerTh (Resemble AI) : il n'est pas retire."
        Info "Rappel : la licence d'une VOIX clonee est une autre question (il faut le droit d'utiliser la voix de depart)."
        $root = Join-Path $data "VoiceTTS"
        $cb = New-EngineVenv (Join-Path $root "venv_chatterbox")
        Remove-Item (Join-Path $root "venv_chatterbox\installe.ok") -ErrorAction SilentlyContinue
        # PyTorch d'abord, choisi selon la carte : Chatterbox est livre pour torch 2.6.0 (carte NVIDIA jusqu'a la serie 40, ou processeur).
        # Serie RTX 50 (capacite de calcul 12) : torch 2.6.0 ne la gere pas, on prend la version recente (non verifiee par l'auteur : le chargement du modele ci-dessous tranche).
        $cap = 0.0
        if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
            $capTexte = "$(& nvidia-smi --query-gpu=compute_cap --format=csv,noheader 2>$null | Select-Object -First 1)".Trim()
            [void][double]::TryParse($capTexte, [Globalization.NumberStyles]::Float, [Globalization.CultureInfo]::InvariantCulture, [ref]$cap)
        }
        if ($cap -ge 12.0) {
            Warn "Carte NVIDIA tres recente (capacite $cap) : PyTorch recent (CUDA 12.8), combinaison non verifiee par l'auteur."
            Run $cb @("-m", "pip", "install", "torch", "torchaudio", "--index-url", "https://download.pytorch.org/whl/cu128")
        } elseif (Test-CudaGpu) {
            Info "Carte NVIDIA detectee : PyTorch 2.6.0 CUDA 12.4."
            Run $cb @("-m", "pip", "install", "torch==2.6.0", "torchaudio==2.6.0", "--index-url", "https://download.pytorch.org/whl/cu124")
        } else {
            Warn "Pas de carte NVIDIA exploitable : Chatterbox tournera sur le processeur (lent, plusieurs fois la duree de l'audio)."
            Run $cb @("-m", "pip", "install", "torch==2.6.0", "torchaudio==2.6.0", "--index-url", "https://download.pytorch.org/whl/cpu")
        }
        Run $cb @("-m", "pip", "install", "-r", (Join-Path $Racine "engines\voice_tts\requirements_chatterbox.txt"))
        # --no-deps : chatterbox-tts demande gradio et la compilation de spacy-pkuseg, inutiles ici ; ses vraies dependances sont dans le fichier ci-dessus
        Run $cb @("-m", "pip", "install", "--no-deps", "chatterbox-tts==0.1.7", "resemble-perth")
        # langues facultatives : un echec ne bloque rien (le texte de la langue concernee est alors traite sans cet outil)
        foreach ($facultatif in @("spacy-pkuseg", "dicta-onnx", "russian-text-stresser")) {
            try { Run $cb @("-m", "pip", "install", $facultatif) } catch { Warn "Outil facultatif $facultatif non installe (chinois / hebreu / russe un peu moins bien traites) : le reste fonctionne." }
        }
        $serviceCb = Join-Path $Racine "engines\voice_tts\jarvis_chatterbox_service.py"
        Info "Telechargement et chargement reel du modele Chatterbox (plusieurs Go, une seule fois)..."
        # les poids vont dans <donnees>\cache\huggingface (HF_HOME fixe plus haut) : c'est le dossier que Jarvis donne au service quand il le lance, donc un seul telechargement
        $env:JARVIS_TTS_ROOT = $root
        try { Run $cb @($serviceCb, "--check") } finally { Remove-Item Env:\JARVIS_TTS_ROOT -ErrorAction SilentlyContinue }
        Set-Content -Path (Join-Path $root "venv_chatterbox\installe.ok") -Value "ok"
        Ok "Moteur Chatterbox installe et verifie dans $root. Dans le Studio vocal, choisis-le dans la ligne du haut."
    } catch {
        Echec-Studio "Moteur Chatterbox" $_
    }
}

if ($Audio) {
    try {
        Say "4/6  Studio audio (separation voix / instruments)"
        Verifier-Espace "le studio audio" 5
        $root = Join-Path $data "AudioSeparation"
        $cpu = New-EngineVenv (Join-Path $root "venv")
        Run $cpu @("-m", "pip", "install", "audio-separator[cpu]")
        if ($AudioGpu) {
            $gpu = New-EngineVenv (Join-Path $root "venv_gpu")
            Run $gpu @("-m", "pip", "install", "audio-separator[dml]")
        }
        Ok "Studio audio installe dans $root (le modele de separation se telecharge a la premiere utilisation)"
    } catch {
        Echec-Studio "Studio audio" $_
    }
}

if ($Photo) {
    try {
        Say "4/6  Studio photo (SDXL, carte NVIDIA)"
        Verifier-Espace "le studio photo" 18
        $root = Join-Path $data "ImageStudio"
        $p = New-EngineVenv (Join-Path $root "venv")
        Run $p @("-m", "pip", "install", "torch", "--index-url", "https://download.pytorch.org/whl/cu128")
        Run $p @("-m", "pip", "install", "diffusers", "transformers", "accelerate", "safetensors", "pillow", "huggingface_hub")
        $base = Join-Path $root "modeles\sdxl-base-1.0"
        if (-not (Test-Path (Join-Path $base "model_index.json"))) {
            Info "Telechargement de SDXL base 1.0 (environ 7 Go, reprise possible)..."
            $code = "from huggingface_hub import snapshot_download as d; d('stabilityai/stable-diffusion-xl-base-1.0', local_dir=r'$base', allow_patterns=['model_index.json','scheduler/*','tokenizer/*','tokenizer_2/*','text_encoder/config.json','text_encoder/model.fp16.safetensors','text_encoder_2/config.json','text_encoder_2/model.fp16.safetensors','unet/config.json','unet/diffusion_pytorch_model.fp16.safetensors','vae/config.json','vae/diffusion_pytorch_model.fp16.safetensors'])"
            Run $p @("-c", $code)
        }
        Run $p @("-c", "import torch; print('PyTorch', torch.__version__, 'carte visible :', torch.cuda.is_available())")
        Ok "Studio photo installe dans $root"
    } catch {
        Echec-Studio "Studio photo" $_
    }
}

if ($Retouche) {
    try {
        Say "4/6  Retouche de zone (SDXL inpainting 0.1, environ 5 Go)"
        Verifier-Espace "la retouche de zone" 8
        $root = Join-Path $data "ImageStudio"
        $p = Join-Path $root "venv\Scripts\python.exe"
        $dirInpaint = Join-Path $root "modeles\sdxl-inpainting-0.1"
        if (-not (Test-Path $p)) { throw "Le Studio photo n'est pas installe : lance d'abord install.ps1 -Photo." }
        Run $p @("-c", "from huggingface_hub import snapshot_download as d; d('diffusers/stable-diffusion-xl-1.0-inpainting-0.1', local_dir=r'$dirInpaint', allow_patterns=['unet/config.json','unet/diffusion_pytorch_model.fp16.safetensors']); print('Telechargement termine')")
        $f = Join-Path $dirInpaint "unet\diffusion_pytorch_model.fp16.safetensors"
        if (-not (Test-Path $f) -or (Get-Item $f).Length -lt 4000000000) { throw "Le modele de retouche est incomplet : relance install.ps1 -Retouche (le telechargement reprend)." }
        Ok "Retouche de zone installee (modele sdxl-inpainting-0.1)"
    } catch {
        Echec-Studio "Retouche de zone" $_
    }
}

if ($Raccourci) {
    Say "Raccourci Jarvis (Bureau et menu Demarrer)"
    $icone = Join-Path $Racine "jarvis.ico"
    $shell = New-Object -ComObject WScript.Shell
    foreach ($dossier in @([Environment]::GetFolderPath("Desktop"), [Environment]::GetFolderPath("Programs"))) {
        if (-not $dossier -or -not (Test-Path $dossier)) { continue }
        # Ne jamais ecraser un raccourci qui n'est pas le notre (ex. celui d'un autre lanceur Jarvis).
        $nom = "Jarvis.lnk"
        $existant = Join-Path $dossier $nom
        if (Test-Path $existant) {
            $ancien = $shell.CreateShortcut($existant)
            if ("$($ancien.TargetPath) $($ancien.Arguments)" -notmatch "start_jarvis\.ps1") {
                $nom = "Jarvis (installation).lnk"
                Info "Un raccourci 'Jarvis' different existe deja dans $dossier : il est conserve, le nouveau s'appelle '$nom'."
            }
        }
        $lien = $shell.CreateShortcut((Join-Path $dossier $nom))
        $lien.TargetPath = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
        $lien.Arguments = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$(Join-Path $Racine 'start_jarvis.ps1')`""
        $lien.WorkingDirectory = $Racine
        $lien.IconLocation = "$icone,0"
        $lien.Description = "Lance Jarvis (assistant local) et ouvre l'interface"
        $lien.Save()
        Ok "raccourci cree : $(Join-Path $dossier $nom)"
    }
    Info "Barre des taches : Windows 11 n'autorise pas un programme a s'y epingler lui-meme. Clic droit sur le raccourci Jarvis du Bureau,"
    Info "puis 'Epingler a la barre des taches' (ou 'Afficher plus d'options' > 'Epingler a la barre des taches')."
}

# ---------------------------------------------------------------- 5. controle et fin
# fichiers temporaires et cache de telechargement de pip : plus utiles une fois l'installation finie (ils pesaient plusieurs Go)
foreach ($sous in @("tmp", "pip")) { Remove-Item -LiteralPath (Join-Path $dossierCache $sous) -Recurse -Force -ErrorAction SilentlyContinue }
Say "5/6  Controle"
Run $VenvPy @((Join-Path $Racine "jarvis_config.py"), "--show")
Say "6/6  Termine"
try { Stop-Transcript | Out-Null } catch { }
Ok "Lance Jarvis avec Demarrer_Jarvis.bat (ou : powershell -File .\start_jarvis.ps1), puis ouvre http://127.0.0.1:8765"
Info "Controle a tout moment : powershell -ExecutionPolicy Bypass -File .\install.ps1 -Verifier"
if ($StudiosEnEchec.Count -gt 0) { Warn ("Studios dont l'installation a echoue : " + ($StudiosEnEchec -join ", ") + " - relance install.ps1 avec leur option une fois le probleme corrige.") }
$absents = @()
if (-not $Voix) { $absents += "-Voix" }
if (-not $Chatterbox) { $absents += "-Chatterbox" }
if (-not $Audio) { $absents += "-Audio" }
if (-not $Photo) { $absents += "-Photo" }
if (-not $Retouche) { $absents += "-Retouche" }
if ($absents.Count -gt 0) { Info "Studios non installes (a la demande) : pour en ajouter, powershell -ExecutionPolicy Bypass -File .\install.ps1 puis l'option voulue : $($absents -join ', ')" }
