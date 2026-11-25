<#
.SYNOPSIS
  Desinstalle Jarvis proprement : montre d'abord ce qu'il a installe, demande un oui/non par element, puis supprime.
.DESCRIPTION
  Supprimer le dossier Jarvis ne suffit pas : des elements vivent HORS de ce dossier. Ce script les retrouve, les liste avec leur taille
  (sans rien supprimer), puis demande element par element. Rien n'est supprime avant la confirmation finale (taper SUPPRIMER).
  Les suppressions sont DEFINITIVES (pas de Corbeille : ce sont des dossiers de plusieurs Go).
    - propres a Jarvis (proposes avec "oui" par defaut) : raccourcis, modele de dictee Whisper, modele de voix XTTS, modele de langage Ollama, dossier de donnees place hors du dossier Jarvis ;
    - logiciels PARTAGES (proposes avec "non" par defaut, d'autres programmes peuvent s'en servir) : Ollama, Python 3.12, FFmpeg (installes par winget) ;
    - le dossier Jarvis lui-meme, en dernier (supprime des que la fenetre se ferme).
.PARAMETER Simulation  Montre la liste et s'arrete : rien n'est supprime.
.PARAMETER Tout        Repond "oui" a toutes les questions, y compris les logiciels partages et le dossier Jarvis (retour a zero complet). La confirmation finale reste demandee.
.PARAMETER Modele      Modele Ollama installe par Jarvis (defaut : qwen3:8b).
#>
[CmdletBinding()]
param(
    [switch]$Simulation,
    [switch]$Tout,
    [string]$Modele = "qwen3:8b"
)

$ErrorActionPreference = "Stop"
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }
$Racine = $PSScriptRoot
$VenvPy = Join-Path $Racine ".venv\Scripts\python.exe"

function Say($t)  { Write-Host ""; Write-Host "== $t" -ForegroundColor Cyan }
function Ok($t)   { Write-Host "   OK  $t" -ForegroundColor Green }
function Warn($t) { Write-Host "   !!  $t" -ForegroundColor Yellow }
function Info($t) { Write-Host "       $t" }

# Garde-fou : ce script ne travaille que dans un vrai dossier Jarvis.
if (-not (Test-Path -LiteralPath (Join-Path $Racine "jarvis_chat.py")) -or -not (Test-Path -LiteralPath (Join-Path $Racine "install.ps1"))) {
    throw "Ce script doit rester dans le dossier Jarvis (a cote de jarvis_chat.py et install.ps1)."
}

function Taille-Dossier([string]$chemin) {
    try {
        $somme = (Get-ChildItem -LiteralPath $chemin -Recurse -Force -File -ErrorAction SilentlyContinue | Measure-Object -Property Length -Sum).Sum
        if ($somme) { return [double]$somme }
    } catch { }
    return 0.0
}

function Taille-Lisible([double]$octets) {
    if ($octets -ge 1GB) { return ("{0:N1} Go" -f ($octets / 1GB)) }
    if ($octets -ge 1MB) { return ("{0:N0} Mo" -f ($octets / 1MB)) }
    return ("{0:N0} Ko" -f ($octets / 1KB))
}

function Ask-Oui([string]$question, [bool]$defautOui) {
    if ($Tout) { return $true }
    if ($defautOui) { $suffixe = "(O/n)" } else { $suffixe = "(o/N)" }
    $r = Read-Host "$question $suffixe"
    if (-not $r) { return $defautOui }
    return [bool]($r -match '^(o|oui|y|yes)$')
}

function Winget-Present([string]$id) {
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) { return $false }
    & winget list -e --id $id *> $null
    return ($LASTEXITCODE -eq 0)
}

function Dans-Dossier([string]$chemin, [string]$parent) {
    # vrai seulement si $chemin est STRICTEMENT a l'interieur de $parent
    $c = [IO.Path]::GetFullPath($chemin).TrimEnd('\') + '\'
    $p = [IO.Path]::GetFullPath($parent).TrimEnd('\') + '\'
    return ($c.Length -gt $p.Length -and $c.StartsWith($p, [StringComparison]::OrdinalIgnoreCase))
}

function Run-Ollama {
    & ollama rm $Modele
    if ($LASTEXITCODE -eq 0) { Ok "supprime : modele Ollama $Modele" } else { Warn "ollama n'a pas pu supprimer $Modele (code $LASTEXITCODE)." }
}

Say "Desinstallation de Jarvis ($Racine)"
if ($Simulation) { Info "Mode simulation : rien ne sera supprime." }

# ---------------------------------------------------------------- 1. ce qui existe (rien n'est supprime ici)
$elements = New-Object System.Collections.ArrayList

# raccourcis qui pointent vers CETTE installation (jamais le raccourci d'un autre lanceur)
try {
    $shell = New-Object -ComObject WScript.Shell
    foreach ($dossier in @([Environment]::GetFolderPath("Desktop"), [Environment]::GetFolderPath("Programs"))) {
        if (-not $dossier -or -not (Test-Path -LiteralPath $dossier)) { continue }
        foreach ($nom in @("Jarvis.lnk", "Jarvis (installation).lnk")) {
            $lnk = Join-Path $dossier $nom
            if (-not (Test-Path -LiteralPath $lnk)) { continue }
            $l = $shell.CreateShortcut($lnk)
            if (("$($l.Arguments)" -match "start_jarvis\.ps1") -and ("$($l.Arguments)".IndexOf($Racine, [StringComparison]::OrdinalIgnoreCase) -ge 0)) {
                [void]$elements.Add(@{ Nom = "Raccourci Jarvis ($lnk)"; Type = "fichier"; Chemin = $lnk; Taille = 0.0; Defaut = $true })
            }
        }
    }
} catch { Warn "Raccourcis non verifies : $($_.Exception.Message)" }

# modele de dictee (cache Hugging Face de l'utilisateur)
if ($env:HF_HOME) { $hub = Join-Path $env:HF_HOME "hub" } else { $hub = Join-Path $env:USERPROFILE ".cache\huggingface\hub" }
$whisper = Join-Path $hub "models--Systran--faster-whisper-medium"
if (Test-Path -LiteralPath $whisper) { [void]$elements.Add(@{ Nom = "Modele de dictee Whisper medium"; Type = "dossier"; Chemin = $whisper; Taille = (Taille-Dossier $whisper); Defaut = $true }) }

# modele de voix XTTS (si le studio vocal a ete installe)
if ($env:LOCALAPPDATA) {
    $xtts = Join-Path $env:LOCALAPPDATA "tts\tts_models--multilingual--multi-dataset--xtts_v2"
    if (Test-Path -LiteralPath $xtts) { [void]$elements.Add(@{ Nom = "Modele de voix XTTS-v2"; Type = "dossier"; Chemin = $xtts; Taille = (Taille-Dossier $xtts); Defaut = $true }) }
}

# modele de langage Ollama
$ollamaCmd = Get-Command ollama -ErrorAction SilentlyContinue
if ($ollamaCmd) {
    try {
        $liste = (& ollama list 2>$null) -join "`n"
        if ($liste -match [regex]::Escape($Modele)) { [void]$elements.Add(@{ Nom = "Modele de langage Ollama $Modele (environ 5 Go)"; Type = "ollama"; Chemin = $null; Taille = 0.0; Defaut = $true }) }
    } catch { }
}

# dossier de donnees place HORS du dossier Jarvis (option -DataRoot de l'installation)
if (Test-Path -LiteralPath $VenvPy) {
    try {
        $ligne = (& $VenvPy (Join-Path $Racine "jarvis_config.py") --show 2>$null) | Where-Object { $_ -like "dossier de donn*" } | Select-Object -First 1
        if ($ligne) {
            $donnees = ($ligne -replace '^[^:]*:\s*', '').Trim()
            if ($donnees -and (Test-Path -LiteralPath $donnees) -and -not (Dans-Dossier $donnees $Racine) -and ([IO.Path]::GetFullPath($donnees).TrimEnd('\').Length -gt 3)) {
                [void]$elements.Add(@{ Nom = "Dossier de donnees et moteurs (hors du dossier Jarvis)"; Type = "dossier"; Chemin = $donnees; Taille = (Taille-Dossier $donnees); Defaut = $true })
            }
        }
    } catch { }
}

# logiciels partages, installes par winget : NON par defaut
foreach ($w in @(@("Ollama (application)", "Ollama.Ollama"), @("Python 3.12", "Python.Python.3.12"), @("FFmpeg", "Gyan.FFmpeg"))) {
    if (Winget-Present $w[1]) { [void]$elements.Add(@{ Nom = "$($w[0]) - logiciel PARTAGE, d'autres programmes peuvent s'en servir"; Type = "winget"; Chemin = $w[1]; Taille = 0.0; Defaut = $false }) }
}

# le dossier Jarvis lui-meme (toujours en dernier)
$tailleRacine = Taille-Dossier $Racine
$elements.Add(@{ Nom = "Le dossier Jarvis lui-meme ($Racine) : environnement Python, navigateur, studios, reglages, conversations, journaux"; Type = "racine"; Chemin = $Racine; Taille = $tailleRacine; Defaut = $true }) | Out-Null

Say "Ce que Jarvis a installe sur cet ordinateur"
$n = 0
foreach ($e in $elements) {
    $n++
    if ($e.Taille -gt 0) { $t = " [" + (Taille-Lisible $e.Taille) + "]" } else { $t = "" }
    if ($e.Defaut) { $d = "propose : oui" } else { $d = "propose : non" }
    Info ("{0}. {1}{2}   ({3})" -f $n, $e.Nom, $t, $d)
}
Info ""
Warn "Les suppressions sont DEFINITIVES (pas de Corbeille)."

if ($Simulation) { Info ""; Ok "Simulation terminee : rien n'a ete supprime."; return }

# ---------------------------------------------------------------- 2. choix, element par element
$choisis = New-Object System.Collections.ArrayList
Say "Que supprimer ? (Entree = reponse proposee)"
foreach ($e in $elements) {
    if (Ask-Oui ("Supprimer : " + $e.Nom + " ?") $e.Defaut) { [void]$choisis.Add($e) }
}
if ($choisis.Count -eq 0) { Ok "Rien n'est supprime."; return }

Say "Recapitulatif : seront supprimes"
foreach ($e in $choisis) { Info ("- " + $e.Nom) }
$conf = Read-Host "Tape SUPPRIMER (en majuscules) pour lancer, ou Entree pour annuler"
if ($conf -cne "SUPPRIMER") { Warn "Annule : rien n'a ete supprime."; return }

# ---------------------------------------------------------------- 3. suppression
Say "Arret de Jarvis et de ses moteurs"
try {
    $mes = $PID
    foreach ($p in (Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $mes -and $_.ExecutablePath -and (Dans-Dossier $_.ExecutablePath $Racine) })) {
        try { Stop-Process -Id $p.ProcessId -Force -ErrorAction Stop; Info "arrete : $($p.Name)" } catch { }
    }
} catch { Warn "Arret des processus non verifie : $($_.Exception.Message)" }

$racineAFaire = $false
foreach ($e in $choisis) {
    try {
        switch ($e.Type) {
            "fichier" { Remove-Item -LiteralPath $e.Chemin -Force -ErrorAction Stop; Ok "supprime : $($e.Nom)" }
            "dossier" { Remove-Item -LiteralPath $e.Chemin -Recurse -Force -ErrorAction Stop; Ok "supprime : $($e.Nom)" }
            "ollama"  { Run-Ollama; }
            "winget"  {
                if ($e.Chemin -eq "Ollama.Ollama") { Get-Process -Name "ollama*" -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue }
                & winget uninstall -e --id $e.Chemin --silent
                if ($LASTEXITCODE -eq 0) { Ok "desinstalle : $($e.Chemin)" } else { Warn "winget n'a pas pu desinstaller $($e.Chemin) (code $LASTEXITCODE) : desinstalle-le a la main (Parametres > Applications)." }
            }
            "racine"  { $racineAFaire = $true }
        }
    } catch {
        Warn "Echec : $($e.Nom) -> $($_.Exception.Message)"
    }
}

# le dossier Jarvis : supprime par un petit programme separe, des que cette fenetre est fermee
if ($racineAFaire) {
    $complet = [IO.Path]::GetFullPath($Racine).TrimEnd('\')
    $sur = ($complet.Length -gt 6) -and ($complet -ne [IO.Path]::GetFullPath($env:USERPROFILE).TrimEnd('\')) -and ($complet -ne [IO.Path]::GetFullPath($env:SystemRoot).TrimEnd('\')) `
           -and (Test-Path -LiteralPath (Join-Path $complet "jarvis_chat.py")) -and (Test-Path -LiteralPath (Join-Path $complet "install.ps1")) -and (Test-Path -LiteralPath (Join-Path $complet "uninstall.ps1"))
    if (-not $sur) { Warn "Dossier non supprime par prudence (ce n'est pas un dossier Jarvis reconnu) : $complet" }
    else {
        $parent = 0
        try { $parent = [int](Get-CimInstance Win32_Process -Filter "ProcessId=$PID").ParentProcessId } catch { }
        $cmd = "if ($parent -gt 0) { Wait-Process -Id $parent -Timeout 180 -ErrorAction SilentlyContinue }; Start-Sleep -Seconds 2; Remove-Item -LiteralPath '$($complet.Replace("'", "''"))' -Recurse -Force -ErrorAction SilentlyContinue"
        Start-Process -FilePath "powershell.exe" -ArgumentList @("-NoProfile", "-WindowStyle", "Hidden", "-Command", $cmd) -WorkingDirectory $env:TEMP -WindowStyle Hidden
        Ok "Le dossier Jarvis sera supprime des que tu fermes cette fenetre."
    }
}

Say "Desinstallation terminee"
Info "Pour reinstaller : recopie le dossier Jarvis (ou le zip) puis double-clique sur Installer_Jarvis.bat."
