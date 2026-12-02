"""Écran de Jarvis — module autonome (V0.1.0) : « ce que Jarvis voit » (niveau de risque 0 : LIRE, rien n'est cliqué ni tapé).

Jarvis lit la structure réelle des fenêtres de Windows par UI Automation (celle que lisent aussi les lecteurs d'écran) : fenêtres
ouvertes, boutons, champs, onglets, menus, cases à cocher, liens, avec leur nom. C'est la base de l'automatisation Windows : plus tard,
il pourra cliquer par le NOM d'un bouton au lieu de deviner sur une image.
Règles de sécurité : lecture seule ; le contenu des champs n'est lu que sur demande explicite (« avec les valeurs ») et JAMAIS pour un champ
de mot de passe ; rien n'est enregistré, rien n'est envoyé sur Internet ; la fenêtre de Jarvis lui-même est ignorée par défaut ;
le journal garde seulement le titre de la fenêtre et le nombre d'éléments. Windows seulement (PowerShell + .NET UI Automation, fournis
avec Windows, rien à installer). Un script fixe est lancé : aucune donnée de la conversation n'y est jamais interprétée comme commande.
Contrat avec Jarvis : voir le commentaire « MODULES » de jarvis_chat.py.
"""
from pathlib import Path
import json
import os
import re
import subprocess
import tempfile
import threading
import time
import unicodedata

MODULE = {"id": "ecran", "name": "Écran", "icon": "👁", "version": "0.9.5",
          "title": "Écran — ce que Jarvis voit", "chat_first": r"^(?:attends?|attendez|patiente\w*)\b.*\b(?:ouvre\w*|ouvert\w*|ouverture|lance\w*|affiche\w*|apparai\w+|ferme\w*|fermeture|disparai\w+|disparu|termine\w*)\b|\b(?:que|qu) (?:vois|voit) ?tu\b|\bce que tu vois\b|\bdecris (?:moi )?(?:l.?ecran|la fenetre|ce que tu vois)|\bregarde (?:l.?ecran|la fenetre)\b|\bquels? (?:boutons|champs|onglets|menus|liens)\b.*\bfenetre\b|\bdiagnosti(?:c|ques?) (?:de |d )?(?:l.?)?ecran\b|^(?:oui|ouais|ok|okay|non|annule|d accord|vas y|confirme|go)\b|^dans (?:le |la |l )?(?:champ|zone|barre|case)\b.*\b(?:tape|ecris|saisis|entre|remplis)\b|^(?:tapes? sur|clique|cliquer|clic|appuie sur (?!la touche)|appuyer sur (?!la touche)|coche|decoche)\b|^(?:tape|ecris|saisis|remplis|entre)\b.*\bdans (?:le |la |l )?(?:champ|zone|barre|case)\b|\brecherche (?:de |du |d )?(?:la )?(?:windows|barre des taches|menu demarrer)\b|^(?:jarvis )?(?:(?:peux|pourrais|pouvez) (?:tu|vous) )?(?:mets|met|mettre|place|places|placer|colle|colles|coller|positionne|positionnes|positionner|pousse|pousses|affiche|afficher|installe)\b.*\b(?:a|sur|vers) (?:la )?(?:moitie |partie |cote )?(?:de (?:l )?ecran )?(?:a )?(?:gauche|droite)\b|\bcote a cote\b|\b(?:barre des taches|zone de notifications?|icones? cachees?|systray)\b|\b(?:volume|luminosite|sourdine)\b|\b(?:mode|theme) (?:sombres?|clair(?:e|s|es)?|noir(?:e|s|es)?|dark|fonce(?:e|s|es)?|blanc(?:he)?|lumineu(?:x|se)|light)\b|\b(?:windows|le pc|l ordinateur) (?:en|au) (?:sombre|clair|claire)\b|^(?:jarvis )?(?:coupe|coupes|remets|reactive|baisse|monte|augmente|diminue) (?:le )?son\b|^(?:jarvis )?(?:un peu |beaucoup )?(?:plus|moins) fort\b|^(?:jarvis )?(?:mute|silence)\b"}
# V8.80 — règle fondamentale 11 (licence commerciale) : ce que ce module utilise et ce que la licence en autorise. Cette déclaration est lue par le cœur de Jarvis (jarvis_chat.py, « RÈGLE FONDAMENTALE 11 ») : badge à côté du titre, case, chat, /api/licences.
MODULE["licence"] = {"composants": [], "note": "Aucun modèle d'IA : ce module lit les fenêtres de Windows et règle le volume, la luminosité et le mode clair / sombre."}

_R_VOIR = r"\b(?:que|qu) (?:vois|voit) ?tu\b|\bce que tu vois\b|\bdecris (?:moi )?(?:l.?ecran|la fenetre|ce que tu vois)|\bregarde (?:l.?ecran|la fenetre)\b|\bquels? (?:boutons|champs|onglets|menus|liens)\b.*\bfenetre\b|\bdiagnosti(?:c|ques?) (?:de |d )?(?:l.?)?ecran\b"
UIA_TIMEOUT = 20
MAX_ITEMS = 300
SKIP_TITLES = "Jarvis|Program Manager|Barre des tâches|Taskbar|Paramètres de Windows"
SKIP_PROC = "chrome|msedge|firefox|brave|opera|vivaldi|claude"          # navigateurs / Electron : jamais lus (accessibilité = ralentissement)
DEFAULT_SKIP_PROC = "ApplicationFrameHost|SystemSettings|TextInputHost|NVIDIA Overlay|Taskmgr|TeamViewer|ShellExperienceHost|SearchHost"   # jamais choisis PAR DÉFAUT (mais lisibles si tu les nommes)
SKIP_RE = r"^(?:Program Manager|Barre des tâches|Taskbar)$"
_RUN_HOOK = [None]            # tests : remplace l'appel à PowerShell
_CTX = [None]

PS_SCRIPT = r'''
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
function Out-Json($o) { $o | ConvertTo-Json -Compress -Depth 6 }
function Num($v) { if ([double]::IsInfinity([double]$v) -or [double]::IsNaN([double]$v)) { return 0 } else { return [int]$v } }
try {
  $mode = $env:JARVIS_UIA_MODE
  $want = $env:JARVIS_UIA_TITLE
  $max = [int]$env:JARVIS_UIA_MAX
  $skip = ($env:JARVIS_UIA_SKIP -split '\|') | Where-Object { $_ }
  $skipProc = ($env:JARVIS_UIA_SKIPPROC -split '\|') | Where-Object { $_ }
  $defSkip = ($env:JARVIS_UIA_DEFSKIP -split '\|') | Where-Object { $_ }
  $withValues = ($env:JARVIS_UIA_VALUES -eq '1')
  # Liste des fenêtres SANS UI Automation (Get-Process) : interroger Chrome/Electron par UIA réveille leur mode « accessibilité » et les ralentit.
  $procs = @(Get-Process | Where-Object { $_.MainWindowHandle -ne 0 -and $_.MainWindowTitle } | ForEach-Object { [pscustomobject]@{ title = [string]$_.MainWindowTitle; process = [string]$_.ProcessName; handle = $_.MainWindowHandle; off = $false } })
  # V0.5.0 : Get-Process ne voit qu'UNE fenêtre par processus ; les applications Windows modernes (Calculatrice, Paramètres, Photos…) partagent ApplicationFrameHost, donc leurs fenêtres
  # manquaient dès que deux d'entre elles étaient ouvertes. On ajoute les fenêtres de premier niveau vues par EnumWindows (API Windows : AUCUN appel UI Automation, donc rien ne réveille
  # le mode « accessibilité » de Chrome). Rien n'est retiré à la liste d'origine : en cas d'échec, l'ancienne liste reste.
  try {
    Add-Type -TypeDefinition @"
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;
public static class JvEnum {
  delegate bool EnumProc(IntPtr h, IntPtr l);
  [DllImport("user32.dll")] static extern bool EnumWindows(EnumProc p, IntPtr l);
  [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr h);
  [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetWindowText(IntPtr h, StringBuilder sb, int n);
  [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
  [DllImport("dwmapi.dll")] static extern int DwmGetWindowAttribute(IntPtr h, int attr, out int val, int size);
  public static string[][] Top() {
    List<string[]> r = new List<string[]>();
    EnumProc cb = delegate(IntPtr h, IntPtr l) {
      if (IsWindowVisible(h)) {
        StringBuilder sb = new StringBuilder(256);
        GetWindowText(h, sb, 256);
        if (sb.Length > 0) {
          uint pid; GetWindowThreadProcessId(h, out pid);
          int cloaked = 0;
          try { DwmGetWindowAttribute(h, 14, out cloaked, 4); } catch (Exception) { }
          r.Add(new string[] { h.ToInt64().ToString(), sb.ToString(), pid.ToString(), cloaked != 0 ? "1" : "0" });
        }
      }
      return true;
    };
    EnumWindows(cb, IntPtr.Zero);
    return r.ToArray();
  }
}
"@
    $pnames = @{}
    foreach ($pp in (Get-Process)) { $pnames[[int]$pp.Id] = [string]$pp.ProcessName }
    $have = @{}
    foreach ($w0 in $procs) { $have[[string]($w0.handle.ToInt64())] = $true }
    $more = New-Object System.Collections.ArrayList
    foreach ($row in [JvEnum]::Top()) {
      if (-not $have.ContainsKey([string]$row[0])) {
        $pn0 = ''
        if ($pnames.ContainsKey([int]$row[2])) { $pn0 = $pnames[[int]$row[2]] }
        [void]$more.Add([pscustomobject]@{ title = [string]$row[1]; process = $pn0; handle = [IntPtr][int64]$row[0]; off = ($row[3] -eq '1') })
        $have[[string]$row[0]] = $true
      }
    }
    $procs = @($procs) + @($more)
  } catch {}
  if ($mode -eq 'windows') {
    $list = @($procs | ForEach-Object { [pscustomobject]@{ title = $_.title; process = $_.process; offscreen = [bool]$_.off; w = 0; h = 0 } })
    Out-Json @{ ok = $true; windows = $list }
    exit 0
  }
  $target = $null
  foreach ($w in $procs) {
    if ($want) { if ($w.title.Contains($want)) { $target = $w; break } }
    else {
      $bad = ($skipProc -contains $w.process) -or ($defSkip -contains $w.process)
      foreach ($s in $skip) { if ($w.title -like "*$s*") { $bad = $true } }
      if (-not $bad) { $target = $w; break }
    }
  }
  if ($null -eq $target) { Out-Json @{ ok = $false; error = 'Aucune fenêtre correspondante.' }; exit 0 }
  if ($skipProc -contains $target.process) {
    Out-Json @{ ok = $false; error = ('Je ne lis pas ' + $target.process + ' : lire un navigateur ou une application Electron par UI Automation le ralentit (mode accessibilité) et gêne le micro de Jarvis. Choisis une autre fenêtre.') }
    exit 0
  }
  Add-Type -AssemblyName UIAutomationClient
  Add-Type -AssemblyName UIAutomationTypes
  $AE = [System.Windows.Automation.AutomationElement]
  $root = $AE::FromHandle([IntPtr]$target.handle)
  $r0 = $root.Current.BoundingRectangle
  $walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
  if ($mode -eq 'act') {
    $wantName = [string]$env:JARVIS_UIA_NAME; $wantType = [string]$env:JARVIS_UIA_TYPE; $nth = [int]$env:JARVIS_UIA_NTH; $op = [string]$env:JARVIS_UIA_OP; $text = [string]$env:JARVIS_UIA_TEXT
    $found = $null; $k = 0; $count = 0
    $st2 = New-Object System.Collections.Stack
    $st2.Push(@($root, 0))
    while ($st2.Count -gt 0 -and $null -eq $found -and $count -lt 3000) {
      $pair = $st2.Pop(); $el = $pair[0]; $d = [int]$pair[1]; $count++
      try { $c = $el.Current } catch { continue }
      if ($d -gt 0) {
        $type = ([string]$c.ControlType.ProgrammaticName) -replace 'ControlType\.', ''
        if ($type -eq $wantType -and ([string]$c.Name) -ceq $wantName) { if ($k -eq $nth) { $found = $el } else { $k++ } }
      }
      if ($null -eq $found -and $d -lt 14) {
        $list = New-Object System.Collections.ArrayList
        try {
          $child = $walker.GetFirstChild($el)
          while ($null -ne $child -and $list.Count -lt 200) { [void]$list.Add($child); $child = $walker.GetNextSibling($child) }
        } catch {}
        for ($i = $list.Count - 1; $i -ge 0; $i--) { $st2.Push(@($list[$i], ($d + 1))) }
      }
    }
    if ($null -eq $found) { Out-Json @{ ok = $false; error = 'Élément introuvable (la fenêtre a changé depuis ma proposition).' }; exit 0 }
    $c = $found.Current
    if (-not $c.IsEnabled) { Out-Json @{ ok = $false; error = 'Cet élément est grisé (désactivé).' }; exit 0 }
    $p = $null; $how = ''
    if ($op -eq 'type') {
      if ($c.IsPassword) { Out-Json @{ ok = $false; error = 'Champ de mot de passe : je n''y écris jamais.' }; exit 0 }
      if (-not $found.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$p)) { Out-Json @{ ok = $false; error = 'Ce champ ne se laisse pas remplir par UI Automation (je ne tape pas à l''aveugle).' }; exit 0 }
      if ($p.Current.IsReadOnly) { Out-Json @{ ok = $false; error = 'Ce champ est en lecture seule.' }; exit 0 }
      $p.SetValue($text); $how = 'valeur'
      $after = [string]$p.Current.Value
      Out-Json @{ ok = $true; how = $how; value = $after }
      exit 0
    }
    if ($found.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$p)) { $p.Invoke(); $how = 'clic' }
    elseif ($found.TryGetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern, [ref]$p)) { $p.Toggle(); $how = 'bascule' }
    elseif ($found.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$p)) { $p.Select(); $how = 'sélection' }
    elseif ($found.TryGetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern, [ref]$p)) { $p.Expand(); $how = 'ouverture' }
    else { Out-Json @{ ok = $false; error = 'Cet élément ne se clique pas par UI Automation (je ne clique pas à l''aveugle avec la souris).' }; exit 0 }
    $tg = $null; $q = $null
    try { if ($found.TryGetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern, [ref]$q)) { $tg = [string]$q.Current.ToggleState } } catch {}
    Out-Json @{ ok = $true; how = $how; toggle = $tg }
    exit 0
  }
  $items = New-Object System.Collections.ArrayList
  $stack = New-Object System.Collections.Stack
  $stack.Push(@($root, 0))
  while ($stack.Count -gt 0 -and $items.Count -lt $max) {
    $pair = $stack.Pop(); $el = $pair[0]; $d = [int]$pair[1]
    try { $c = $el.Current } catch { continue }
    if ($d -gt 0) {
      $type = ([string]$c.ControlType.ProgrammaticName) -replace 'ControlType\.', ''
      $r = $c.BoundingRectangle
      $o = [ordered]@{ type = $type; name = [string]$c.Name; id = [string]$c.AutomationId; enabled = [bool]$c.IsEnabled; offscreen = [bool]$c.IsOffscreen; password = [bool]$c.IsPassword; x = (Num $r.X); y = (Num $r.Y); w = (Num $r.Width); h = (Num $r.Height) }
      try {
        $p = $null
        if ($el.TryGetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern, [ref]$p)) { $o['toggle'] = [string]$p.Current.ToggleState }
      } catch {}
      try {
        $p = $null
        if ($el.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$p)) { $o['selected'] = [bool]$p.Current.IsSelected }
      } catch {}
      if ($withValues -and -not $c.IsPassword) {
        try {
          $p = $null
          if ($el.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$p)) { $v = [string]$p.Current.Value; if ($v.Length -gt 120) { $v = $v.Substring(0, 120) }; $o['value'] = $v }
        } catch {}
      }
      [void]$items.Add([pscustomobject]$o)
    }
    if ($d -lt 14) {
      $list = New-Object System.Collections.ArrayList
      try {
        $child = $walker.GetFirstChild($el)
        while ($null -ne $child -and $list.Count -lt 200) { [void]$list.Add($child); $child = $walker.GetNextSibling($child) }
      } catch {}
      for ($i = $list.Count - 1; $i -ge 0; $i--) { $stack.Push(@($list[$i], ($d + 1))) }
    }
  }
  Out-Json @{ ok = $true; window = @{ title = $target.title; process = $target.process; x = (Num $r0.X); y = (Num $r0.Y); w = (Num $r0.Width); h = (Num $r0.Height) }; items = @($items); truncated = ($items.Count -ge $max) }
} catch {
  Out-Json @{ ok = $false; error = ($_.Exception.Message + ' @ ligne ' + $_.InvocationInfo.ScriptLineNumber) }
}
'''


class UiaError(Exception):
    pass


def _fold(text):
    t = unicodedata.normalize("NFKD", str(text or "").lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", t)).strip()


def _as_list(x):
    if x is None:
        return []
    return x if isinstance(x, list) else [x]


_LOCK = threading.Lock()                # une seule lecture à la fois : jamais deux PowerShell en parallèle
_PROC = [None]
_STOPPED = [False]
LOW_PRIORITY = 0x00004000               # BELOW_NORMAL_PRIORITY_CLASS : la lecture ne vole jamais le processeur à Jarvis, à Whisper ni au micro


def _script_path():
    """Écrit le script une seule fois (et le réécrit s'il a changé) dans le dossier temporaire."""
    tmp = Path(tempfile.gettempdir()) / "jarvis_uia.ps1"
    text = "\ufeff" + PS_SCRIPT                                              # BOM : PowerShell 5 lit alors l'UTF-8 (accents)
    try:
        if not tmp.exists() or tmp.read_text(encoding="utf-8") != text:
            tmp.write_text(text, encoding="utf-8")
    except OSError:
        tmp.write_text(text, encoding="utf-8")
    return tmp


def _run_uia(mode, title="", values=False, maxn=MAX_ITEMS, extra=None, timeout=None):
    """Lance le script fixe d'UI Automation ; renvoie le dictionnaire lu. Lève UiaError avec le texte COMPLET de l'échec."""
    if _RUN_HOOK[0] is not None:
        return _RUN_HOOK[0](mode, title, values, maxn, extra) if extra else _RUN_HOOK[0](mode, title, values, maxn)
    if os.name != "nt":
        raise UiaError("La lecture de l'écran ne fonctionne que sous Windows.")
    if not _LOCK.acquire(timeout=1):
        raise UiaError("Une lecture de l'écran est déjà en cours : réessaie dans un instant.")
    try:
        _STOPPED[0] = False
        env = dict(os.environ, JARVIS_UIA_MODE=mode, JARVIS_UIA_TITLE=str(title or ""), JARVIS_UIA_MAX=str(int(maxn)),
                   JARVIS_UIA_SKIP=SKIP_TITLES, JARVIS_UIA_SKIPPROC=SKIP_PROC, JARVIS_UIA_DEFSKIP=DEFAULT_SKIP_PROC, JARVIS_UIA_VALUES="1" if values else "0")
        for k, v in (extra or {}).items():
            env["JARVIS_UIA_" + k.upper()] = str(v)
        cmd = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(_script_path())]
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | LOW_PRIORITY
        try:
            _PROC[0] = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, creationflags=flags)
            out_b, err_b = _PROC[0].communicate(timeout=timeout or UIA_TIMEOUT)
            code = _PROC[0].returncode
        except subprocess.TimeoutExpired:
            _kill()
            if mode == "act":
                raise UiaError("Pas de réponse de la fenêtre après l'action (souvent une boîte de dialogue qui s'est ouverte et attend). L'action a peut-être été faite : regarde l'écran.")
            raise UiaError("La lecture de l'écran a dépassé %d secondes (fenêtre trop lourde ou Windows occupé) : elle a été arrêtée." % (timeout or UIA_TIMEOUT))
        except OSError as exc:
            raise UiaError("PowerShell est introuvable ou ne démarre pas : %s" % exc)
        finally:
            _PROC[0] = None
        if _STOPPED[0]:
            raise UiaError("Lecture de l'écran arrêtée.")
        out = out_b.decode("utf-8", errors="replace")
        err = err_b.decode("utf-8", errors="replace").strip()
        line = next((l for l in reversed(out.splitlines()) if l.strip().startswith("{")), "")
        if not line:
            raise UiaError("PowerShell n'a rien renvoyé d'exploitable. Code %s. Sortie : %s | Erreurs : %s" % (code, out.strip()[:600], err[:600]))
        try:
            data = json.loads(line)
        except ValueError:
            raise UiaError("Réponse illisible de PowerShell : " + line[:300])
        if not data.get("ok"):
            raise UiaError(str(data.get("error") or "échec inconnu"))
        return data
    finally:
        _LOCK.release()


def _kill():
    proc = _PROC[0]
    if proc is not None and proc.poll() is None:
        try:
            proc.kill()
        except OSError:
            pass


def emergency_stop():
    """Arrêt d'urgence de Jarvis (mot « stop », Échap, ⛔) : tue la lecture en cours. Renvoie la liste de ce qui a été arrêté (comme les autres modules)."""
    running = _PROC[0] is not None
    _STOPPED[0] = True
    _kill()
    out = ["lecture de l'écran"] if running else []
    if _CHAIN_RUN:
        _CHAIN_STOP.set()
        out.append("enchaînement de gestes")
    for k, v in list(_PENDING.items()):
        if (v.get("a") or {}).get("op") == "ws_enter":
            _PENDING.pop(k, None)
            out.append("ouverture proposée dans la recherche Windows")
    _WS_LAST.clear()
    if _WAITING[0] > 0:
        _WAIT_STOP.set()
        out.append("attente d'une fenêtre")
    return out


def list_windows():
    data = _run_uia("windows")
    out = []
    for w in _as_list(data.get("windows")):
        if isinstance(w, dict) and w.get("title"):
            out.append({"title": str(w["title"]), "process": str(w.get("process", "")), "offscreen": bool(w.get("offscreen")),
                        "w": int(w.get("w") or 0), "h": int(w.get("h") or 0)})
    return out


_PLACE_NAMES = {"document": "documents", "documents": "documents", "image": "images", "images": "images", "photo": "images", "photos": "images", "bureau": "bureau",
                "telechargement": "telechargements", "telechargements": "telechargements", "video": "videos", "videos": "videos", "musique": "musique", "musiques": "musique"}


def _place_wanted(wanted):
    """« mes documents » / « Images » / « le bureau » -> nom du dossier Windows (« documents »…), '' si ce n'est pas un dossier personnel."""
    w = re.sub(r"^(?:(?:le|la|les|l|mon|ma|mes)\s+)+", "", _fold(wanted))
    return _PLACE_NAMES[w] if w in ("documents", "images", "photos", "bureau", "telechargements", "videos", "musique") else ""


def _place_of_window(x):
    """Nom du dossier affiché par une fenêtre de l'Explorateur (« Documents : Explorateur de fichiers » -> « documents »), '' pour toute autre fenêtre."""
    if not re.search(r"explorer", str(x.get("process", "")), re.I):
        return ""
    f = re.sub(r"\s+(?:explorateur de fichiers|file explorer|explorer)$", "", _fold(x.get("title", "")))
    return re.sub(r"\s+et \d+ autres? onglets?$", "", f).strip()


def _title_in(wins, wanted):
    """Titre d'une fenêtre de la liste dont le nom contient les mots demandés (sans accents ni tirets), '' si aucune.
    V0.9.4 : un DOSSIER personnel (documents, images, bureau, téléchargements…) ne se trouve que dans une fenêtre de l'Explorateur de ce nom : le mot « documents » dans le titre
    d'une page Web ou d'une autre application (« Les documents utiles… ») ne le désigne jamais."""
    w = _fold(wanted)
    if not w:
        return ""
    place = _place_wanted(wanted)
    if place:
        for x in wins:
            if _place_of_window(x) == place:
                return x["title"]
        return ""
    for x in wins:
        if w in _fold(x["title"]):
            return x["title"]
    words = w.split()
    for x in wins:
        f = _fold(x["title"])
        if words and all(k in f for k in words):
            return x["title"]
    return ""


def _match_title(wanted):
    """Titre exact d'une fenêtre ouverte dont le nom contient les mots demandés (sans accents ni tirets : « bloc notes » trouve « Bloc‑notes »)."""
    w = _fold(wanted)
    if not w:
        return ""
    wins = [x for x in list_windows() if not x["offscreen"] and not re.search(SKIP_RE, x["title"], re.I)]
    found = _title_in(wins, wanted)
    if found:
        return found
    raise UiaError("Aucune fenêtre ouverte ne ressemble à « %s ». Fenêtres visibles : %s." % (wanted, " ; ".join(_short(x["title"], 40) for x in wins[:8]) or "aucune"))


def see_window(title="", values=False):
    if title:
        title = _match_title(title)
    data = _run_uia("tree", title, values)
    items = [i for i in _as_list(data.get("items")) if isinstance(i, dict)]
    return {"window": data.get("window") or {}, "items": items, "truncated": bool(data.get("truncated"))}


_LABELS = [("Button", "bouton", "boutons"), ("SplitButton", "bouton", "boutons"), ("Edit", "champ de saisie", "champs de saisie"), ("ComboBox", "liste déroulante", "listes déroulantes"),
           ("CheckBox", "case à cocher", "cases à cocher"), ("RadioButton", "bouton radio", "boutons radio"), ("Hyperlink", "lien", "liens"),
           ("TabItem", "onglet", "onglets"), ("MenuItem", "élément de menu", "éléments de menu"), ("ListItem", "élément de liste", "éléments de liste"),
           ("TreeItem", "élément d'arborescence", "éléments d'arborescence"), ("Slider", "curseur", "curseurs"), ("Document", "zone de document", "zones de document")]


def _short(name, n=38):
    name = re.sub(r"\s+", " ", str(name or "")).strip()
    return name if len(name) <= n else name[:n - 1] + "…"


def describe(view, values=False, limit=10):
    """Texte français de ce qui est vu. Ne contient jamais le contenu d'un champ de mot de passe."""
    win = view.get("window") or {}
    items = view.get("items") or []
    head = "Fenêtre « %s »%s." % (_short(win.get("title", "?"), 70), (" (%s)" % win["process"]) if win.get("process") else "")
    if not items:
        return head + " Je ne vois aucun élément lisible : cette application n'expose probablement pas ses contrôles (jeu, logiciel dessiné à la main). Plus tard, la vision locale pourra la regarder en image."
    lines = [head + " Je vois %d éléments%s :" % (len(items), " (liste coupée)" if view.get("truncated") else "")]
    seen_labels = set()
    for kind, one, many in _LABELS:
        if one in seen_labels:
            continue
        group = [i for i in items if i.get("type") in ([kind, "SplitButton"] if kind == "Button" else [kind]) and not i.get("offscreen")]
        if not group:
            continue
        seen_labels.add(one)
        shown = []
        for i in group[:limit]:
            nm = _short(i.get("name")) or "(sans nom)"
            tags = []
            if not i.get("enabled", True):
                tags.append("grisé")
            if i.get("toggle") == "On":
                tags.append("coché")
            if i.get("selected"):
                tags.append("actif")
            if i.get("password"):
                tags.append("mot de passe, contenu jamais lu")
            elif values and i.get("value"):
                tags.append("contenu : « %s »" % _short(i["value"], 50))
            shown.append(nm + (" (%s)" % ", ".join(tags) if tags else ""))
        more = len(group) - limit
        lines.append("• %d %s : %s%s" % (len(group), one if len(group) == 1 else many, " ; ".join(shown), " … et %d autres" % more if more > 0 else ""))
    texts = [i for i in items if i.get("type") == "Text" and i.get("name") and not i.get("offscreen")]
    if texts:
        lines.append("• Textes affichés (%d) : %s%s" % (len(texts), " | ".join(_short(t["name"], 45) for t in texts[:6]), " …" if len(texts) > 6 else ""))
    return "\n".join(lines)


def _decide_target(message):
    """Nom de fenêtre demandé dans la phrase (« décris la fenêtre Bloc-notes », « que vois-tu dans Fusion 360 ») ; vide = la fenêtre active (hors Jarvis)."""
    message = re.split(r"[.!?;]", str(message or "").strip(), maxsplit=1)[0]          # seulement la première phrase (« Décris la fenêtre. Ah zut… »)
    m = re.search(r"\b(?:la fenetre|fenetre|dans|sur|de)\s+(?:la\s+|le\s+|l\s+)?(?:fenetre\s+)?(.+?)(?:\s+avec\b.*)?$", _fold(message))
    if not m:
        return ""
    name = re.sub(r"^(?:(?:de la|de l|du|des|au|aux|a la|a l|de|la|le|les|l|d)\s+)+", "", m.group(1).strip())
    stop = {"ecran", "mon ecran", "l ecran", "ce ecran", "active", "la fenetre active", "fenetre active", "mon pc", "ordinateur", "windows", "tout", "cette fenetre", "cette", "la", "le", "les"}
    if name in stop or len(name) < 2:
        return ""
    return name


# ---------------------------------------------------------------- V0.3.0 : « attends que le Bloc-notes s'ouvre » (lecture seule, durée bornée)
WAIT_DEFAULT = 20                # secondes
WAIT_MAX = 60
WAIT_STEP = 1.0
_WAIT_STOP = threading.Event()
_WAITING = [0]
_R_WAIT = re.compile(r"^(?:attends?|attendez|patiente\w*|reste\w* en attente)\s+(?:(?:jusqu a ce que|jusqu a ce qu|que|qu)\s+|(?:l ouverture|la fermeture) (?:de |du |des |d )?)(.+?)"
                     r"(?:\s+(?:s ouvre\w*|soit(?:ent)? ouvert\w*|soit(?:ent)? lance\w*|soit(?:ent)? affiche\w*|apparai\w+|s affiche\w*|se lance\w*|se ferme\w*|soit(?:ent)? ferme\w*|disparai\w+|ait disparu|se termine\w*))?"
                     r"(?:\s+(?:pendant|pendant au plus|pendant maximum|au maximum|maximum|max|jusqu a)\s+(\d{1,3})\s*(secondes?|sec|s|minutes?|min)\b)?\s*$")
_R_WAIT_CLOSE = re.compile(r"\b(?:se ferme\w*|soit(?:ent)? ferme\w*|disparai\w+|ait disparu|se termine\w*|la fermeture)\b")


def parse_wait(message):
    """(fenêtre, 'open'|'close', secondes) ou None."""
    f = _fold(re.split(r"[\n.!?;]", str(message or "").strip(), maxsplit=1)[0])
    if len(f) > 160 or not re.match(r"^(?:attends?|attendez|patiente|patientez|reste|restez)\b", f):
        return None
    m = _R_WAIT.match(f)
    if not m:
        return None
    name = re.sub(r"^(?:(?:la|le|les|l|une|un)\s+)?(?:fenetre|application|appli|logiciel|programme)\s+(?:de |du |d |des )?", "", m.group(1).strip())
    name = re.sub(r"^(?:(?:la|le|les|l|de la|de l|du|des|d)\s+)+", "", name).strip()
    name = re.sub(r"\s+(?:fenetre|application|appli)$", "", name).strip()
    if len(name) < 2 or name in ("ecran", "pc", "ordinateur", "windows", "un peu", "moment", "minute", "seconde", "secondes", "instant", "une seconde", "une minute", "un instant", "un moment"):
        return None
    if not re.search(r"\b(?:ouvre\w*|ouvert\w*|ouverture|lance\w*|affiche\w*|apparai\w+|ferme\w*|fermeture|disparai\w+|disparu|termine\w*)\b", f):
        return None
    close = bool(_R_WAIT_CLOSE.search(f))
    secs = WAIT_DEFAULT
    if m.group(2):
        n = int(m.group(2))
        secs = n * 60 if str(m.group(3)).startswith("min") else n
    return name, ("close" if close else "open"), max(3, min(WAIT_MAX, secs))


def wait_for_window(name, mode="open", timeout=WAIT_DEFAULT, step=WAIT_STEP, sleep=time.sleep):
    """Surveille la liste des fenêtres (lecture seule : rien n'est cliqué ni écrit). Renvoie (état, titre, secondes).
    état : 'ok' (apparue / disparue), 'timeout', 'stop' (arrêt d'urgence). Une lecture ratée ne casse pas l'attente (3 ratées de suite : UiaError)."""
    _WAIT_STOP.clear()
    _WAITING[0] += 1
    t0, errors = time.time(), 0
    try:
        while True:
            if _WAIT_STOP.is_set():
                return "stop", "", time.time() - t0
            try:
                wins = [x for x in list_windows() if not x["offscreen"] and not re.search(SKIP_RE, x["title"], re.I)]
                errors = 0
                title = _title_in(wins, name)
                if (mode == "open" and title) or (mode == "close" and not title):
                    return "ok", title, time.time() - t0
            except UiaError as exc:
                errors += 1
                if errors >= 3 or "sous Windows" in str(exc):
                    raise
            if time.time() - t0 >= timeout:
                return "timeout", "", time.time() - t0
            sleep(step)
    finally:
        _WAITING[0] -= 1


def _wait_chat(ctx, message):
    got = parse_wait(message)
    if not got:
        return None
    name, mode, secs = got
    try:
        state, title, took = wait_for_window(name, mode, secs)
    except UiaError as exc:
        return "Je n'ai pas pu surveiller les fenêtres : %s" % exc
    what = "s'est ouverte" if mode == "open" else "s'est fermée"
    try:
        ctx.garde_log("écran:attente", name, 0, "%s après %.0f s" % ({"ok": what, "timeout": "délai dépassé", "stop": "arrêtée"}[state], took))
    except Exception:
        pass
    if state == "ok":
        if mode == "open":
            return "La fenêtre « %s » s'est ouverte (après %.0f s). Je n'ai rien cliqué ni écrit ; dis-moi la suite (par exemple « que vois-tu dans %s »)." % (_short(title, 60), took, _short(name, 30))
        return "La fenêtre « %s » est fermée (après %.0f s)." % (_short(name, 40), took)
    if state == "stop":
        return "Attente arrêtée : je ne surveille plus « %s »." % _short(name, 40)
    return "Après %d s, la fenêtre « %s » %s. J'arrête d'attendre, rien n'a été fait d'autre." % (round(took), _short(name, 40), "n'est toujours pas ouverte" if mode == "open" else "est toujours ouverte")


# ---------------------------------------------------------------- agir : cliquer / taper (niveau 2 : plan + « oui »)
CLICK_TYPES = ("Button", "SplitButton", "MenuItem", "TabItem", "CheckBox", "RadioButton", "Hyperlink", "ListItem", "TreeItem")
TYPE_TYPES = ("Edit", "ComboBox", "Document")
_PENDING = {}                    # conversation -> action en attente de « oui »
_MSGNO = {}
PENDING_TTL = 120
_YES = {"oui", "ouais", "ok", "okay", "d accord", "vas y", "yes", "oui vas y", "go", "allez", "confirme", "oui clique", "oui tape"}
_STRONG_YES = {"oui je confirme", "oui confirme"}
_NO = {"non", "annule", "annuler", "stop", "laisse tomber", "non merci", "finalement non", "nan"}
_RISKY = re.compile(r"supprim|efface|delete|remove|retire|envoy|send|pay|achet|buy|command|order|desinstall|uninstall|format|reinitial|reset|vider|valider|quitter|fermer sans|ecraser|remplacer tout|publier|poster")
_R_CLICK = re.compile(r"^(?:clique|cliquer|clic|tapes? sur|appuie sur(?! la touche| une touche)|appuyer sur(?! la touche| une touche)|coche|decoche)\s*(?:sur\s+)?(?:le |la |l |les |un |une )?(?:bouton |onglet |menu |case |lien |element |option )?(.+)$")
_R_TYPE = re.compile(r"^(?:tape|ecris|saisis|remplis|entre)\s+[\"«“']?(.+?)[\"»”']?\s+dans\s+(?:le |la |l )?(?:champ|zone|barre|case)\s+(?:de |du |d |des )?(.+)$", re.I)
_R_FIELD_FIRST = re.compile(r"^dans\s+(?:le |la |l )?(?:champ|zone|barre|case)\s+(?:de |du |d |des )?(.+?)\s*[,;:]?\s+(?:tape|[eé]cris|saisis|entre|remplis)\s+[\"«“']?(.+?)[\"»”']?\s*[.!?]?$", re.I)
_WIN_SEARCH_MSG = ("Pour la recherche de Windows, dis par exemple « tape Documents dans la recherche Windows » : je l'ouvre avec Windows + S, je tape, je relis, et je n'appuie sur Entrée qu'après ton « oui ». "
                   "Je n'ai rien écrit.")
_WIN_SPLIT = re.compile(r"\s+(?:dans|sur|de|du)\s+(?:la\s+|le\s+|l\s+)?(?:fenetre|application|appli|logiciel)\s+(?:de\s+|du\s+)?(.+)$|\s+(?:dans|sur)\s+(.+)$")


def on_message(conversation_id):
    _MSGNO[conversation_id] = _MSGNO.get(conversation_id, 0) + 1


def _split_window(rest):
    """« enregistrer dans la fenetre bloc notes » -> (« enregistrer », « bloc notes »)."""
    m = _WIN_SPLIT.search(rest)
    if not m:
        return rest.strip(), ""
    return rest[:m.start()].strip(), (m.group(1) or m.group(2) or "").strip()


def parse_action(message):
    """(op, nom d'élément, texte, fenêtre) ou None. op = 'click' | 'type'. Le texte à taper garde sa casse d'origine."""
    raw = re.split(r"[\n]", str(message or "").strip(), maxsplit=1)[0].strip()
    f = _fold(raw)
    if len(raw) > 400:
        return None
    mf = _R_FIELD_FIRST.match(raw)
    if mf:
        name, win = _split_window(_fold(mf.group(1)))
        return ("type", name, mf.group(2).strip(), win) if name else None
    mt = _R_TYPE.match(raw) if re.match(r"^(?:tape|[eé]cris|saisis|remplis|entre)\b(?!s? sur\b)", raw, re.I) else None
    if mt:
        text = mt.group(1).strip()
        name, win = _split_window(_fold(mt.group(2)))
        if not name:
            return None
        return ("type", name, text, win)
    mc = _R_CLICK.match(f)
    if mc:
        name, win = _split_window(mc.group(1))
        if not name:
            return None
        return ("click", name, "", win)
    return None


def _candidates(items, name, types):
    n = _fold(name)
    if not n:
        return []
    ok = [i for i in items if i.get("type") in types and not i.get("offscreen") and not i.get("password") and _fold(i.get("name"))]
    exact = [i for i in ok if _fold(i["name"]) == n]
    if exact:
        return exact
    part = [i for i in ok if n in _fold(i["name"])]
    if part:
        return part
    words = n.split()
    return [i for i in ok if all(w in _fold(i["name"]) for w in words)] if len(words) > 1 else []


def build_action(op, name, text, win):
    """Prépare l'action SANS rien faire : lit la fenêtre, trouve l'élément. Lève UiaError (message clair) si impossible ou ambigu."""
    return _build_from_view(op, name, text, see_window(win, False))


def _build_from_view(op, name, text, view, allow_risky=False):
    """Même chose à partir d'une lecture déjà faite (un enchaînement lit la fenêtre UNE fois pour plusieurs clics). V0.5.0 : repli par identifiant (« 7 » = num7Button)."""
    items = view["items"]
    types = CLICK_TYPES if op == "click" else TYPE_TYPES
    cands = _candidates(items, name, types)
    if not cands and op == "click":
        cands = _alias_candidates(items, name)
    title = (view.get("window") or {}).get("title", "?")
    if not cands:
        names = []
        for i in items:
            if i.get("type") in types and not i.get("offscreen") and i.get("name") and i["name"] not in names:
                names.append(i["name"])
        raise UiaError("Je ne trouve pas « %s » dans la fenêtre « %s ». %s" % (name, _short(title, 50), ("Disponibles : " + " ; ".join(_short(n, 30) for n in names[:10]) + ".") if names else "Je n'y vois aucun élément de ce genre."))
    if len(cands) > 1:
        raise UiaError("Plusieurs éléments correspondent à « %s » dans « %s » : %s. Dis-moi lequel, avec son nom complet." % (name, _short(title, 50), " ; ".join(_short(c["name"], 30) for c in cands[:8])))
    c = cands[0]
    if not c.get("enabled", True):
        raise UiaError("« %s » est grisé (désactivé) dans « %s » : je n'y touche pas." % (_short(c["name"], 40), _short(title, 50)))
    nth = sum(1 for i in items if i.get("type") == c["type"] and i.get("name") == c["name"] and items.index(i) < items.index(c))
    risky = bool(_RISKY.search(_fold(c["name"]))) if (op == "click" and not allow_risky) else False
    return {"op": op, "window": title, "name": c["name"], "type": c["type"], "nth": nth, "text": text, "risky": risky, "t": time.time()}


def describe_action(a):
    if a["op"] == "chain":
        return _chain_plan_text(a["steps"])
    if a["op"] == "tb_click":
        lines = ["Je vais actionner le bouton « %s » de la barre des tâches (commande « Invoquer » par UI Automation, sans souris), puis vérifier quelle fenêtre est au premier plan. RIEN n'est encore fait." % _short(a["name"], 60)]
        lines.append("⚠ ATTENTION : ce nom ressemble à une action sensible. Pour confirmer, réponds exactement « oui je confirme » (un simple « oui » ne suffit pas), ou « non »." if a.get("risky") else "Tu confirmes ? (oui / non) Dis « arrête tout » pour interrompre.")
        return "\n".join(lines)
    if a["op"] == "set" and a["spec"].get("fuzzy"):
        return ("Je n'ai pas bien compris le début de ta phrase (« %s »). Je crois que tu veux régler %s à %s %%. RIEN n'est encore fait. Tu confirmes ? (oui / non)"
                % (_short(a["spec"]["fuzzy"], 60), _set_label_of(a["spec"]), a["spec"]["value"]))
    if a["op"] == "set":
        return "Je vais régler %s à %s %% (c'est très fort). RIEN n'est encore fait. Tu confirmes ? (oui / non)" % (_set_label_of(a["spec"]), a["spec"]["value"])
    if a["op"] == "ws_enter":
        lines = ["Je vais rouvrir la recherche Windows si besoin, retaper « %s », vérifier que le premier résultat est toujours « %s », puis appuyer sur Entrée pour l'ouvrir. RIEN n'est encore fait." % (_short(a["text"], 60), _short(a["name"], 60))]
        if a.get("risky"):
            lines.append("⚠ ATTENTION : ce nom ressemble à une action sensible (suppression, désinstallation, réinitialisation…). Pour confirmer, réponds exactement « oui je confirme » (un simple « oui » ne suffit pas), ou « non ».")
        else:
            lines.append("Tu confirmes ? (oui / non) Dis « arrête tout » pour interrompre.")
        return "\n".join(lines)
    kind = {"Button": "le bouton", "SplitButton": "le bouton", "MenuItem": "l'élément de menu", "TabItem": "l'onglet", "CheckBox": "la case", "RadioButton": "le bouton radio",
            "Hyperlink": "le lien", "ListItem": "l'élément de liste", "TreeItem": "l'élément d'arborescence", "Edit": "le champ", "ComboBox": "le champ", "Document": "la zone de texte"}.get(a["type"], "l'élément")
    if a["op"] == "type":
        lines = ["Je vais écrire « %s » dans %s « %s » de la fenêtre « %s » (le contenu actuel du champ sera remplacé). RIEN n'est encore fait." % (_short(a["text"], 80), kind, _short(a["name"], 50), _short(a["window"], 60))]
    else:
        lines = ["Je vais agir sur %s « %s » de la fenêtre « %s » (clic par UI Automation, sans souris). RIEN n'est encore fait." % (kind, _short(a["name"], 50), _short(a["window"], 60))]
    if a.get("risky"):
        lines.append("⚠ ATTENTION : ce nom ressemble à une action sensible (suppression, envoi, paiement, fermeture…). Pour confirmer, réponds exactement « oui je confirme » (un simple « oui » ne suffit pas), ou « non ».")
    else:
        lines.append("Tu confirmes ? (oui / non) Dis « arrête tout » pour interrompre.")
    return "\n".join(lines)


def execute_action(a, ctx=None):
    """Exécute puis VÉRIFIE (relit l'état réel). Renvoie le texte du résultat."""
    try:
        if ctx is not None and getattr(ctx, "garde_stopped", None) and ctx.garde_stopped():
            return "Arrêt demandé : je n'ai rien fait."
    except Exception:
        pass
    if a["op"] == "ws_enter":
        return _ws_enter(a, ctx)
    if a["op"] == "tb_click":
        return _tb_click(a, ctx)
    if a["op"] == "set":
        ok, text = _set_do(ctx, a["spec"], a.get("cid"))
        return ("✔ " if ok else "✘ ") + text[:1].upper() + text[1:] + "."
    extra = {"name": a["name"], "type": a["type"], "nth": a["nth"], "op": a["op"], "text": a.get("text", "")}
    try:
        data = _run_uia("act", a["window"], False, MAX_ITEMS, extra, timeout=10)
    except UiaError as exc:
        _log(ctx, a, "échec : %s" % exc)
        return "Je n'ai PAS pu le faire : %s" % exc
    if a["op"] == "type":
        got = str(data.get("value", ""))
        ok = got.strip() == a["text"].strip()
        _log(ctx, a, "texte écrit, vérifié" if ok else "texte écrit, NON vérifié")
        if ok:
            return "C'est fait et vérifié : j'ai relu le champ « %s », il contient bien « %s »." % (_short(a["name"], 40), _short(got, 80))
        return "J'ai écrit dans « %s », mais en relisant le champ je ne retrouve pas exactement le texte (il contient : « %s »). Vérifie à l'écran." % (_short(a["name"], 40), _short(got, 80))
    tg = data.get("toggle")
    _log(ctx, a, "action %s" % data.get("how", "?"))
    extra_txt = (" État de la case maintenant : %s." % ("cochée" if tg == "On" else "décochée" if tg == "Off" else tg)) if tg else ""
    return "C'est fait (%s sur « %s » dans « %s »).%s Regarde l'écran pour confirmer, ou dis « que vois-tu » pour que je relise la fenêtre." % (data.get("how", "action"), _short(a["name"], 40), _short(a["window"], 50), extra_txt)


def _log(ctx, a, detail):
    try:
        ctx.garde_log("écran:" + a["op"], a["window"], 2, "%s — %s" % (_short(a["name"], 40), detail))
    except Exception:
        pass


def _confirm(ctx, cid, message):
    pend = _PENDING.get(cid)
    if not pend:
        return None
    f = _fold(message)
    expired = time.time() - pend["t"] > PENDING_TTL
    yes, no = f in _YES or f in _STRONG_YES, f in _NO
    if expired or _MSGNO.get(cid, 0) != pend["no"] + 1:
        if expired:
            _PENDING.pop(cid, None)
            return "Ma proposition d'action sur l'écran n'est plus valable : je n'ai RIEN fait. Redis ta demande." if yes else None
        if yes:
            pend["no"] = _MSGNO.get(cid, 0)
            return "Tu as écrit autre chose entre ma proposition et ton « oui » : par sécurité je n'ai RIEN fait. Je te la remets :\n" + describe_action(pend["a"])
        return None
    if yes and pend["a"].get("risky") and f not in _STRONG_YES:
        pend["no"] = _MSGNO.get(cid, 0)
        return "Action sensible : pour la faire, réponds exactement « oui je confirme » ; sinon « non »."
    if yes:
        _PENDING.pop(cid, None)
        if pend["a"].get("op") == "chain":
            return _chain_start(ctx, cid, pend["a"])
        return execute_action(pend["a"], ctx)
    if no:
        _PENDING.pop(cid, None)
        return "C'est noté : je ne touche à rien."
    return None


# ---------------------------------------------------------------- V0.4.0 : la recherche de Windows (Windows + S), pilotée par un script SÉPARÉ du lecteur d'écran
# Règles : (1) Jarvis n'appuie sur AUCUNE touche tant qu'il n'a pas vérifié que la recherche Windows est au premier plan ; (2) il relit ce qui est tapé ;
# (3) il n'appuie sur Entrée qu'après un « oui » (le premier résultat doit être resté le même) ; (4) seules 4 touches sont jamais envoyées : Windows + S, Ctrl + A, Échap, Entrée.
WS_TIMEOUT = 40
WS_TEXT_MAX = 120
_WS_HOOK = [None]                # tests : remplace l'appel à PowerShell (mode, texte, attendu, entrée, dump)
_WS_LAST = {}                    # conversation -> dernière saisie faite (pour « ouvre le premier résultat »)
WS_LAST_TTL = 120

WS_SCRIPT = r'''$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
function Out-Json($o) { $o | ConvertTo-Json -Compress -Depth 6 }
try {
  $mode = [string]$env:JARVIS_WS_MODE
  $text = [string]$env:JARVIS_WS_TEXT
  $expect = [string]$env:JARVIS_WS_EXPECT
  $enter = ([string]$env:JARVIS_WS_ENTER -eq '1')
  $dump = ([string]$env:JARVIS_WS_DUMP -eq '1')
  $searchProcs = @('SearchHost', 'SearchApp', 'SearchUI', 'StartMenuExperienceHost')
  Add-Type -AssemblyName UIAutomationClient
  Add-Type -AssemblyName UIAutomationTypes
  Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
using System.Text;
public static class JvKeys {
  [StructLayout(LayoutKind.Sequential)] public struct MOUSEINPUT { public int dx; public int dy; public uint mouseData; public uint dwFlags; public uint time; public IntPtr dwExtraInfo; }
  [StructLayout(LayoutKind.Sequential)] public struct KEYBDINPUT { public ushort wVk; public ushort wScan; public uint dwFlags; public uint time; public IntPtr dwExtraInfo; }
  [StructLayout(LayoutKind.Explicit)] public struct INPUTUNION { [FieldOffset(0)] public MOUSEINPUT mi; [FieldOffset(0)] public KEYBDINPUT ki; }
  [StructLayout(LayoutKind.Sequential)] public struct INPUT { public uint type; public INPUTUNION u; }
  [DllImport("user32.dll", SetLastError = true)] public static extern uint SendInput(uint n, INPUT[] inputs, int size);
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
  [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetWindowText(IntPtr h, StringBuilder sb, int max);
  [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetClassName(IntPtr h, StringBuilder sb, int max);
  static INPUT Key(ushort vk, ushort scan, uint flags) {
    INPUT i = new INPUT();
    i.type = 1;
    i.u.ki.wVk = vk; i.u.ki.wScan = scan; i.u.ki.dwFlags = flags;
    return i;
  }
  public static uint Chord(ushort[] vks) {
    INPUT[] a = new INPUT[vks.Length * 2];
    for (int k = 0; k < vks.Length; k++) { a[k] = Key(vks[k], 0, 0); a[a.Length - 1 - k] = Key(vks[k], 0, 2); }
    return SendInput((uint)a.Length, a, Marshal.SizeOf(typeof(INPUT)));
  }
  public static uint Unicode(char ch) {
    INPUT[] a = new INPUT[2];
    a[0] = Key(0, (ushort)ch, 4);
    a[1] = Key(0, (ushort)ch, 6);
    return SendInput(2, a, Marshal.SizeOf(typeof(INPUT)));
  }
}
"@
  function Get-Fg {
    $h = [JvKeys]::GetForegroundWindow()
    if ($h -eq [IntPtr]::Zero) { return [pscustomobject]@{ handle = [IntPtr]::Zero; process = ''; title = ''; cls = ''; inSearch = $false } }
    $procId = [uint32]0
    [void][JvKeys]::GetWindowThreadProcessId($h, [ref]$procId)
    $name = ''
    try { $name = [string](Get-Process -Id ([int]$procId)).ProcessName } catch {}
    $sb = New-Object System.Text.StringBuilder 256
    [void][JvKeys]::GetWindowText($h, $sb, 256)
    $t = $sb.ToString()
    $sb2 = New-Object System.Text.StringBuilder 256
    [void][JvKeys]::GetClassName($h, $sb2, 256)
    return [pscustomobject]@{ handle = $h; process = $name; title = $t; cls = $sb2.ToString(); inSearch = ($searchProcs -contains $name) }
  }
  function Fg-Text($fg) { return ('premier plan : processus « ' + $fg.process + ' », titre « ' + $fg.title + ' », classe « ' + $fg.cls + ' »') }
  function Wait-Search($want, $ms) {
    $end = (Get-Date).AddMilliseconds($ms)
    do { $fg = Get-Fg; if ($fg.inSearch -eq $want) { return $fg }; Start-Sleep -Milliseconds 100 } while ((Get-Date) -lt $end)
    return (Get-Fg)
  }
  function Press($vks) { $n = [JvKeys]::Chord([uint16[]]$vks); if ($n -eq 0) { throw 'Windows a refusé l''envoi des touches (une fenêtre lancée en administrateur est peut-être au premier plan).' } }
  function Find-Edit($fgHandle) {
    $AE = [System.Windows.Automation.AutomationElement]
    $root = $AE::FromHandle($fgHandle)
    $cond = [System.Windows.Automation.PropertyCondition]::new([System.Windows.Automation.AutomationElement]::ControlTypeProperty, [System.Windows.Automation.ControlType]::Edit)
    $all = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)
    foreach ($e in $all) { try { if (-not $e.Current.IsOffscreen) { return $e } } catch {} }
    if ($all.Count -gt 0) { return $all[0] }
    return $null
  }
  function Read-Edit($fgHandle) {
    $e = Find-Edit $fgHandle
    if ($null -eq $e) { return $null }
    $p = $null
    if ($e.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$p)) { return [string]$p.Current.Value }
    return $null
  }
  function Fold-Text($s) {
    $d = ([string]$s).ToLower().Normalize([System.Text.NormalizationForm]::FormD)
    $sb = New-Object System.Text.StringBuilder
    foreach ($ch in $d.ToCharArray()) { if ([System.Globalization.CharUnicodeInfo]::GetUnicodeCategory($ch) -ne [System.Globalization.UnicodeCategory]::NonSpacingMark) { [void]$sb.Append($ch) } }
    return $sb.ToString()
  }
  function Matches-All($first, $wanted) {
    $f = Fold-Text $first
    foreach ($w in ((Fold-Text $wanted) -split '[^a-z0-9]+')) { if ($w -and -not $f.Contains($w)) { return $false } }
    return $true
  }
  function Read-Results($fgHandle) {
    $AE = [System.Windows.Automation.AutomationElement]
    $root = $AE::FromHandle($fgHandle)
    $cond = [System.Windows.Automation.PropertyCondition]::new([System.Windows.Automation.AutomationElement]::ControlTypeProperty, [System.Windows.Automation.ControlType]::ListItem)
    $all = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)
    $out = New-Object System.Collections.ArrayList
    foreach ($e in $all) {
      if ($out.Count -ge 10) { break }
      try { if ($e.Current.IsOffscreen) { continue }; $n = [string]$e.Current.Name } catch { continue }
      $n = ($n -replace '\s+', ' ').Trim()
      if ($n -and -not $out.Contains($n)) { [void]$out.Add($n.Substring(0, [Math]::Min(120, $n.Length))) }
    }
    if ($out.Count -eq 0) {
      # repli (Windows 11 récent) : les éléments qui SUIVENT, dans l'ordre de la page, le titre « Meilleure correspondance » / « Best match »
      $skip = @('tout', 'all', 'applications', 'apps', 'documents', 'web', 'parametres', 'settings', 'dossiers', 'folders', 'photos', 'microsoft bing', 'bing', 'plus', 'more', 'fermer', 'close', 'retour', 'back', 'meilleure correspondance', 'best match')
      $everything = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
      $seen = $false; $k = 0
      foreach ($e in $everything) {
        $k++
        if ($k -gt 500 -or $out.Count -ge 10) { break }
        try { $c = $e.Current; $nm = (([string]$c.Name) -replace '\s+', ' ').Trim(); $ty = [string]$c.ControlType.ProgrammaticName; $off = [bool]$c.IsOffscreen } catch { continue }
        if (-not $seen) { if ((Fold-Text $nm) -match '^(meilleure correspondance|best match|meilleurs resultats|top apps|meilleures applications)$') { $seen = $true }; continue }
        if ($off -or -not $nm) { continue }
        if ($ty -notmatch 'ListItem|Button|Hyperlink|DataItem') { continue }
        if ($skip -contains (Fold-Text $nm)) { continue }
        if (-not $out.Contains($nm)) { [void]$out.Add($nm.Substring(0, [Math]::Min(120, $nm.Length))) }
      }
    }
    return @($out)
  }
  function Read-Dump($fgHandle) {
    $AE = [System.Windows.Automation.AutomationElement]
    $root = $AE::FromHandle($fgHandle)
    $all = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
    $out = New-Object System.Collections.ArrayList
    $k = 0
    foreach ($e in $all) {
      $k++
      if ($out.Count -ge 120 -or $k -gt 600) { break }
      try {
        $c = $e.Current
        $ty = ([string]$c.ControlType.ProgrammaticName) -replace 'ControlType\.', ''
        if (-not ([string]$c.Name) -and -not ([string]$c.AutomationId)) { continue }
        [void]$out.Add(($ty + ' | ' + ([string]$c.Name) + ' | ' + ([string]$c.AutomationId) + ' | ' + ([string]$c.ClassName) + $(if ($c.IsOffscreen) { ' | hors écran' } else { '' })))
      } catch {}
    }
    return @($out)
  }

  if ($mode -eq 'close') {
    $fg = Get-Fg
    if (-not $fg.inSearch) { Out-Json @{ ok = $true; closed = $false; note = 'La recherche Windows n''était pas au premier plan : je n''ai appuyé sur aucune touche.'; fg = (Fg-Text $fg) }; exit 0 }
    Press @(0x1B)
    $after = Wait-Search $false 1500
    Out-Json @{ ok = $true; closed = (-not $after.inSearch); after_process = $after.process; after_title = $after.title }
    exit 0
  }

  if ($mode -eq 'probe') {
    # diagnostic : ouvre la recherche (Windows + S), ne tape RIEN, décrit le premier plan et ce que UI Automation y voit
    $fg = Get-Fg
    if (-not $fg.inSearch) { Press @(0x5B, 0x53); Start-Sleep -Milliseconds 1500; $fg = Get-Fg }
    $procs = @(Get-Process | Where-Object { $_.ProcessName -match 'Search|StartMenu|ShellExperience' } | ForEach-Object { [string]$_.ProcessName } | Sort-Object -Unique)
    $d = @()
    try { $d = @(Read-Dump $fg.handle) } catch {}
    Out-Json @{ ok = $true; fg = (Fg-Text $fg); in_search = [bool]$fg.inSearch; procs = $procs; dump = $d }
    exit 0
  }
  if ($mode -ne 'type' -and $mode -ne 'open') { Out-Json @{ ok = $false; error = ('mode inconnu : ' + $mode) }; exit 0 }
  if ($mode -eq 'type' -and -not $text) { Out-Json @{ ok = $false; error = 'Aucun texte à taper.' }; exit 0 }

  # 1) ouvrir la recherche (Windows + S) sauf si elle est déjà au premier plan (un second Windows + S la refermerait)
  $fg = Get-Fg
  $opened = $false
  if (-not $fg.inSearch) {
    Press @(0x5B, 0x53)
    $fg = Wait-Search $true 3000
    $opened = $true
  }
  if (-not $fg.inSearch) {
    Out-Json @{ ok = $false; error = ('La recherche Windows ne s''est pas ouverte après Windows + S : je n''ai RIEN tapé. (' + (Fg-Text $fg) + ')') }
    exit 0
  }
  Start-Sleep -Milliseconds 600
  $fg = Get-Fg
  if (-not $fg.inSearch) {
    Out-Json @{ ok = $false; error = ('La recherche Windows s''est refermée avant que je tape : je n''ai RIEN tapé. (' + (Fg-Text $fg) + ')') }
    exit 0
  }
  if ($mode -eq 'open') { Out-Json @{ ok = $true; opened = $opened; fg = (Fg-Text $fg) }; exit 0 }

  # 2) taper (remplace ce qui s'y trouvait : Ctrl + A puis le texte), caractère par caractère, en vérifiant que la recherche reste au premier plan
  Press @(0x11, 0x41)
  Start-Sleep -Milliseconds 120
  $n = 0
  foreach ($ch in $text.ToCharArray()) {
    if (($n % 8) -eq 0) {
      $chk = Get-Fg
      if (-not $chk.inSearch) {
        Out-Json @{ ok = $false; error = ('La recherche Windows a perdu le premier plan pendant la frappe : j''ai arrêté (' + $n + ' caractère(s) tapé(s)). (' + (Fg-Text $chk) + ')') }
        exit 0
      }
    }
    if ([JvKeys]::Unicode($ch) -eq 0) { throw 'Windows a refusé l''envoi d''un caractère.' }
    $n++
    Start-Sleep -Milliseconds 15
  }
  Start-Sleep -Milliseconds 300
  $value = $null; $results = @(); $uiaError = ''
  $deadline = (Get-Date).AddMilliseconds(4000)
  do {
    $fg = Get-Fg
    if (-not $fg.inSearch) {
      Out-Json @{ ok = $false; error = ('Le texte a été tapé mais la recherche s''est refermée aussitôt : je ne peux rien vérifier. (' + (Fg-Text $fg) + ')') }
      exit 0
    }
    try { $value = Read-Edit $fg.handle; $results = @(Read-Results $fg.handle) } catch { $uiaError = $_.Exception.Message }
    # Windows met un instant à rafraîchir la liste : on relit toutes les 250 ms (4 s au plus : 2 s était trop court sur un vrai PC) et on s'arrête dès que le premier résultat correspond au texte tapé
    if ($results.Count -gt 0 -and (Matches-All ([string]$results[0]) $text)) { break }
    Start-Sleep -Milliseconds 250
  } while ((Get-Date) -lt $deadline)
  $res = @{ ok = $true; opened = $opened; typed = $n; value = $value; results = $results; uia_error = $uiaError }
  if ($dump) { try { $res['dump'] = @(Read-Dump $fg.handle) } catch {} }

  # 3) Entrée (seulement sur demande confirmée) : le premier résultat doit toujours être celui que l'utilisateur a vu
  if ($enter) {
    $first = ''
    if ($results.Count -gt 0) { $first = [string]$results[0] }
    $same = $false
    if ($expect -and $first) { $a = $expect.ToLower(); $b = $first.ToLower(); $same = ($a -eq $b) -or $b.Contains($a) -or $a.Contains($b) }
    if (-not $same) {
      $res['entered'] = $false
      $res['first_now'] = $first
      Out-Json $res
      exit 0
    }
    Press @(0x0D)
    $after = Wait-Search $false 2500
    $res['entered'] = $true
    $res['still_open'] = [bool]$after.inSearch
    $res['after_process'] = $after.process
    $res['after_title'] = $after.title
  }
  Out-Json $res
} catch {
  Out-Json @{ ok = $false; error = ($_.Exception.Message + ' @ ligne ' + $_.InvocationInfo.ScriptLineNumber) }
}'''


def _ws_script_path():
    tmp = Path(tempfile.gettempdir()) / "jarvis_ws.ps1"
    text = "﻿" + WS_SCRIPT
    try:
        if not tmp.exists() or tmp.read_text(encoding="utf-8") != text:
            tmp.write_text(text, encoding="utf-8")
    except OSError:
        tmp.write_text(text, encoding="utf-8")
    return tmp


def _run_ws(mode, text="", expect="", enter=False, dump=False, timeout=None):
    """Lance le script fixe de la recherche Windows ; renvoie le dictionnaire lu. Lève UiaError avec le texte COMPLET de l'échec."""
    if _WS_HOOK[0] is not None:
        return _WS_HOOK[0](mode, text, expect, enter, dump)
    if os.name != "nt":
        raise UiaError("La recherche Windows ne se pilote que sous Windows.")
    if not _LOCK.acquire(timeout=1):
        raise UiaError("Une lecture de l'écran est déjà en cours : réessaie dans un instant.")
    try:
        _STOPPED[0] = False
        env = dict(os.environ, JARVIS_WS_MODE=mode, JARVIS_WS_TEXT=str(text or ""), JARVIS_WS_EXPECT=str(expect or ""),
                   JARVIS_WS_ENTER="1" if enter else "0", JARVIS_WS_DUMP="1" if dump else "0")
        cmd = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(_ws_script_path())]
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            _PROC[0] = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, creationflags=flags)
            out_b, err_b = _PROC[0].communicate(timeout=timeout or WS_TIMEOUT)
            code = _PROC[0].returncode
        except subprocess.TimeoutExpired:
            _kill()
            raise UiaError("La recherche Windows n'a pas répondu en %d secondes : le geste a été arrêté. Regarde l'écran (la recherche est peut-être restée ouverte : dis « ferme la recherche Windows »)." % (timeout or WS_TIMEOUT))
        except OSError as exc:
            raise UiaError("PowerShell est introuvable ou ne démarre pas : %s" % exc)
        finally:
            _PROC[0] = None
        if _STOPPED[0]:
            raise UiaError("Geste arrêté (arrêt d'urgence).")
        out = out_b.decode("utf-8", errors="replace")
        err = err_b.decode("utf-8", errors="replace").strip()
        line = next((l for l in reversed(out.splitlines()) if l.strip().startswith("{")), "")
        if not line:
            raise UiaError("PowerShell n'a rien renvoyé d'exploitable. Code %s. Sortie : %s | Erreurs : %s" % (code, out.strip()[:600], err[:600]))
        try:
            data = json.loads(line)
        except ValueError:
            raise UiaError("Réponse illisible de PowerShell : " + line[:300])
        if not data.get("ok"):
            raise UiaError(str(data.get("error") or "échec inconnu"))
        return data
    finally:
        _LOCK.release()


_WS_ZONE = (r"(?:(?:la|le|l['’]|ta|cette)\s*)?(?:(?:barre|zone|champ|bo[iî]te|case)\s+(?:de\s+)?)?recherche\s+(?:de\s+|du\s+|d['’]\s*)?(?:la\s+)?"
            r"(?:windows|barre\s+des\s+t[aâ]ches|menu\s+d[eé]marrer)")
_WS_PRE = r"^(?:jarvis[\s,]+)?(?:(?:peux|pourrais|pouvez)[\s-]+(?:tu|vous)\s+)?"
_WS_VERB = r"(?:tape[rz]?|tapes|[eé]cris|[eé]crire|[eé]crivez|saisis|saisir|saisissez|entre|entrer|mets|mettre|cherche[rz]?|recherche[rz]?)"
_WS_POLITE = r"(?:\s*,?\s*s['’]?\s*il\s+(?:te|vous)\s+pla[iî]t)?"
_WS_TXT = r"[\"«“']?(?P<t>.+?)[\"»”']?"
_RE_WS_A = re.compile(_WS_PRE + _WS_VERB + r"\s+" + _WS_TXT + r"\s+(?:dans|sur)\s+" + _WS_ZONE + _WS_POLITE + r"\s*[.!?]*\s*$", re.I)
_RE_WS_B = re.compile(_WS_PRE + _WS_VERB + r"\s+(?:dans|sur)\s+" + _WS_ZONE + r"\s*(?:[:.,;\-–—]|\s+(?:le texte|le mot|les mots|la phrase|ceci)\s*:?)?\s*" + _WS_TXT + r"\s*[.!?]*\s*$", re.I)
_RE_WS_C = re.compile(r"^dans\s+" + _WS_ZONE + r"\s*[,;:]?\s*" + _WS_VERB + r"\s+" + _WS_TXT + r"\s*[.!?]*\s*$", re.I)
_RE_WS_EMPTY = re.compile(_WS_PRE + _WS_VERB + r"\s+(?:dans|sur)\s+" + _WS_ZONE + _WS_POLITE + r"\s*[.!?:]*\s*$", re.I)
_RE_WS_OPEN = re.compile(_WS_PRE + r"(?:ouvre|ouvrir|lance|lancer|affiche|afficher|active|activer)\s+" + _WS_ZONE +
                         r"(?:\s*(?:,|et|puis|et puis)\s*" + _WS_VERB + r"\s+" + _WS_TXT + r")?" + _WS_POLITE + r"\s*[.!?]*\s*$", re.I)
_RE_WS_CLOSE = re.compile(_WS_PRE + r"(?:ferme|fermer|quitte|quitter|referme|refermer)\s+" + _WS_ZONE + _WS_POLITE + r"\s*[.!?]*\s*$", re.I)
_RE_WS_DIAG = re.compile(r"diagnostic\s+(?:de\s+|d['’]\s*)?(?:la\s+)?recherche\s+(?:de\s+)?windows", re.I)
_RE_WS_GO_FOLDED = re.compile(r"^(?:(?:ouvre|ouvrir|lance|lancer|valide|valider) (?:le |la |ce |cet )?(?:premier |1er |meilleur )?(?:resultat|premier|meilleur resultat|celui la)|(?:appuie|appuyer) sur (?:la touche )?entree|entree|valide|valider)$")


def parse_ws(message):
    """Renvoie None (pas pour la recherche Windows) ou un dict : op = 'type' | 'open' | 'close' | 'ask' | 'diag' | 'go' ; text pour 'type'."""
    raw = re.split(r"[\n]", str(message or "").strip(), maxsplit=1)[0].strip()
    if not raw or len(raw) > 300:
        return None
    if _RE_WS_DIAG.search(raw):
        return {"op": "diag"}
    m = _RE_WS_CLOSE.match(raw)
    if m:
        return {"op": "close"}
    m = _RE_WS_OPEN.match(raw)
    if m:
        t = _ws_clean(m.group("t")) if m.groupdict().get("t") else ""
        return {"op": "type", "text": t} if t else {"op": "open"}
    for rx in (_RE_WS_A, _RE_WS_B, _RE_WS_C):
        m = rx.match(raw)
        if m:
            t = _ws_clean(m.group("t"))
            if t and not re.fullmatch(r"(?:dans|sur)", t, re.I):
                return {"op": "type", "text": t}
    if _RE_WS_EMPTY.match(raw):
        return {"op": "ask"}
    if _RE_WS_GO_FOLDED.match(_fold(raw)):
        return {"op": "go"}
    return None


def _ws_clean(t):
    t = re.sub(r"\s+", " ", str(t or "")).strip().strip("\"«»“”'").strip()
    t = re.sub(r"[\s.!?,;:]+$", "", t).strip()
    return t


def _ws_results_text(results, limit=5):
    out = []
    for i, r in enumerate(results[:limit], 1):
        out.append("%d) %s" % (i, _short(r, 70)))
    more = len(results) - limit
    return " ; ".join(out) + (" (+%d autres)" % more if more > 0 else "")


def _ws_log(ctx, kind, level, detail):
    try:
        ctx.garde_log("écran:" + kind, "Recherche Windows", level, detail)
    except Exception:
        pass


def _ws_type(ctx, cid, text):
    if len(text) > WS_TEXT_MAX or re.search(r"[\x00-\x1f]", text):
        return "Je n'ai rien tapé : le texte est trop long ou contient des caractères de commande (limite : %d caractères)." % WS_TEXT_MAX
    try:
        if ctx is not None and getattr(ctx, "garde_stopped", None) and ctx.garde_stopped():
            return "Arrêt demandé : je n'ai rien fait."
    except Exception:
        pass
    try:
        data = _run_ws("type", text)
    except UiaError as exc:
        _ws_log(ctx, "recherche", 1, "échec : %s" % str(exc)[:90])
        return "Je n'ai pas pu taper dans la recherche Windows : %s" % exc
    value = data.get("value")
    results = [str(x) for x in _as_list(data.get("results")) if str(x).strip()]
    if value is None:
        head = "J'ai ouvert la recherche Windows et tapé « %s », mais je ne peux pas relire le champ (UI Automation ne le montre pas) : regarde l'écran, je ne peux pas le garantir." % _short(text, 80)
        _ws_log(ctx, "recherche", 1, "texte de %d caractères tapé, NON vérifié" % len(text))
    elif _fold(value) == _fold(text):
        head = "C'est fait et vérifié : la recherche Windows est ouverte et son champ contient bien « %s »." % _short(value, 80)
        _ws_log(ctx, "recherche", 1, "texte de %d caractères tapé, relu : vérifié" % len(text))
    else:
        head = "J'ai tapé dans la recherche Windows, mais en relisant le champ je ne retrouve pas exactement le texte (il contient : « %s »). Regarde l'écran." % _short(value, 80)
        _ws_log(ctx, "recherche", 1, "texte tapé, NON vérifié (contenu différent)")
    lines = [head]
    first = results[0] if results else ""
    if results:
        lines.append("Résultats que je lis à l'écran : " + _ws_results_text(results) + ".")
    else:
        lines.append("Je ne lis pas encore de liste de résultats (Windows les affiche parfois avec un léger retard).")
    lines.append("Je n'ai PAS validé : rien n'est lancé.")
    _WS_LAST[cid] = {"t": time.time(), "text": text, "first": first}
    if first and value is not None and _fold(value) == _fold(text):
        a = _ws_enter_action(text, first)
        _PENDING[cid] = {"t": time.time(), "no": _MSGNO.get(cid, 0), "a": a}
        lines.append("Ouvrir le premier résultat « %s » ? Réponds « oui » (j'appuierai sur Entrée) ou « non » / « ferme la recherche Windows »." % _short(first, 60))
    else:
        lines.append("Dis « ferme la recherche Windows » pour la refermer.")
    return "\n".join(lines)


def _ws_enter_action(text, first):
    return {"op": "ws_enter", "window": "Recherche Windows", "name": first, "type": "ListItem", "nth": 0, "text": text, "risky": bool(_RISKY.search(_fold(first))), "t": time.time()}


def _ws_enter(a, ctx):
    try:
        if ctx is not None and getattr(ctx, "garde_stopped", None) and ctx.garde_stopped():
            return "Arrêt demandé : je n'ai rien fait."
    except Exception:
        pass
    try:
        data = _run_ws("type", a["text"], expect=a["name"], enter=True)
    except UiaError as exc:
        _ws_log(ctx, "ws_enter", 2, "échec : %s" % str(exc)[:90])
        return "Je n'ai PAS pu le faire : %s" % exc
    if not data.get("entered"):
        now = str(data.get("first_now") or "")
        _ws_log(ctx, "ws_enter", 2, "Entrée NON envoyée (le premier résultat a changé)")
        return ("Je n'ai pas appuyé sur Entrée : le premier résultat n'est plus « %s » (maintenant : %s). Rien n'a été lancé ; la recherche reste ouverte, regarde l'écran."
                % (_short(a["name"], 50), ("« %s »" % _short(now, 50)) if now else "aucun résultat lisible"))
    title = str(data.get("after_title") or "").strip()
    proc = str(data.get("after_process") or "").strip()
    if data.get("still_open"):
        _ws_log(ctx, "ws_enter", 2, "Entrée envoyée sur « %s », recherche restée ouverte : NON vérifié" % _short(a["name"], 40))
        return "J'ai appuyé sur Entrée sur « %s », mais la recherche est restée ouverte : je ne peux pas confirmer que quelque chose s'est ouvert. Regarde l'écran." % _short(a["name"], 50)
    _ws_log(ctx, "ws_enter", 2, "Entrée envoyée sur « %s », recherche refermée : vérifié" % _short(a["name"], 40))
    where = (" Fenêtre au premier plan maintenant : « %s »%s." % (_short(title, 60), (" (%s)" % proc) if proc else "")) if (title or proc) else ""
    return "C'est fait : j'ai appuyé sur Entrée sur « %s » et la recherche Windows s'est refermée.%s Si l'application met du temps à s'ouvrir, laisse-lui quelques secondes ; dis « que vois-tu » pour que je relise l'écran." % (_short(a["name"], 50), where)


def _ws_close(ctx):
    try:
        data = _run_ws("close")
    except UiaError as exc:
        return "Je n'ai pas pu fermer la recherche Windows : %s" % exc
    if data.get("note"):
        return str(data["note"])
    _ws_log(ctx, "recherche", 1, "fermée par Échap : %s" % ("vérifié" if data.get("closed") else "NON vérifié"))
    return "J'ai appuyé sur Échap : la recherche Windows est fermée." if data.get("closed") else "J'ai appuyé sur Échap, mais la recherche Windows semble encore ouverte. Regarde l'écran."


def _ws_open(ctx):
    try:
        data = _run_ws("open")
    except UiaError as exc:
        return "Je n'ai pas pu ouvrir la recherche Windows : %s" % exc
    _ws_log(ctx, "recherche", 1, "ouverte, vérifiée (premier plan)")
    return "La recherche Windows est ouverte (je l'ai vérifié : elle est au premier plan). Dis-moi quoi taper, par exemple « tape Documents dans la recherche Windows »." if data.get("opened") else "La recherche Windows était déjà ouverte. Dis-moi quoi taper."


def _ws_diag(ctx):
    try:
        data = _run_ws("probe", dump=True)
    except UiaError as exc:
        return "Diagnostic de la recherche Windows : échec — %s" % exc
    lines = ["Diagnostic de la recherche Windows (j'ai appuyé sur Windows + S, rien tapé) :", "• " + str(data.get("fg") or "premier plan inconnu"),
             "• Reconnue comme recherche : %s" % ("oui" if data.get("in_search") else "NON"), "• Processus de recherche en cours : %s" % (", ".join(str(x) for x in _as_list(data.get("procs"))) or "aucun")]
    try:
        d2 = _run_ws("type", "calculatrice", dump=True)
        res = [str(x) for x in _as_list(d2.get("results")) if str(x).strip()]
        lines.append("• Test : « calculatrice » tapé, champ relu : « %s » ; résultats lus : %s" % (_short(str(d2.get("value")), 40), (" ; ".join(_short(r, 50) for r in res[:6]) or "AUCUN")))
        dump = [str(x) for x in _as_list(d2.get("dump"))] or [str(x) for x in _as_list(data.get("dump"))]
        if dump:
            lines.append("• Éléments lus (%d) — type | nom | identifiant | classe :" % len(dump))
            lines += ["   - " + _short(x, 120) for x in dump[:70]]
    except UiaError as exc:
        lines.append("• Test avec « calculatrice » : échec — %s" % exc)
        dump = [str(x) for x in _as_list(data.get("dump"))]
        if dump:
            lines.append("• Éléments lus (%d premiers) :" % len(dump))
            lines += ["   - " + _short(x, 120) for x in dump[:40]]
    try:
        _run_ws("close")
    except UiaError:
        pass
    lines.append("Envoie-moi ce texte : je règle la reconnaissance des résultats. La recherche a été refermée.")
    return "\n".join(lines)


def _ws_chat(ctx, cid, message):
    """Messages de la recherche Windows. None si le message n'est pas pour ça."""
    p = parse_ws(message)
    if p is None:
        return None
    op = p["op"]
    if op == "go":
        last = _WS_LAST.get(cid)
        if not last or not last.get("first") or time.time() - last["t"] > WS_LAST_TTL:
            return None
        a = _ws_enter_action(last["text"], last["first"])
        _PENDING[cid] = {"t": time.time(), "no": _MSGNO.get(cid, 0), "a": a}
        return describe_action(a)
    if op == "ask":
        return "Que dois-je taper dans la recherche Windows ? Dis par exemple « tape Documents dans la recherche Windows »."
    if op == "type":
        return _ws_type(ctx, cid, p["text"])
    if op == "open":
        return _ws_open(ctx)
    if op == "close":
        return _ws_close(ctx)
    if op == "diag":
        return _ws_diag(ctx)
    return None



# ---------------------------------------------------------------- V0.5.0 : ENCHAÎNEMENTS — « Ouvre la Calculatrice, calcule 12 fois 7 » = UN plan, UN « oui », chaque étape VÉRIFIÉE
# Règles : (1) le plan est montré en entier AVANT toute action ; (2) une seule confirmation pour tout le plan ; (3) chaque étape est vérifiée avant la suivante, la première
# difficulté arrête tout et le dit ; (4) « arrête tout » interrompt à tout moment ; (5) JAMAIS de clic sur un bouton sensible (supprimer, envoyer, payer…) dans un enchaînement ;
# (6) une phrase dont une partie n'est pas comprise n'est PAS un enchaînement (elle reste au circuit habituel du cœur).
CHAIN_MAX_STEPS = 12
CHAIN_PAUSE = 0.25                # secondes entre deux étapes qui touchent l'écran (0.9.1 : 0,6 -> 0,25 ; pas de pause après une simple lecture ou une attente)
CHAIN_POLL = 0.3                  # 0.9.1 : la fenêtre attendue est cherchée toutes les 0,3 s (avant : 1 s) ; lecture seule
CHAIN_SETTLE = 0.4                # 0.9.1 : instant laissé à une fenêtre qui vient d'apparaître (avant : 0,8 s)
_PAUSE_AFTER = ("open", "click", "type", "calc", "wsearch", "wenter", "wm", "set")
CHAIN_OPEN_WAIT = 20
CALC_TITLE = "calculatrice"
_CHAIN_STOP = threading.Event()
_CHAIN_RUN = {}                   # conversation -> {"t": début, "n": nombre d'étapes} pendant qu'un enchaînement tourne
_CHAIN_SYNC = [False]             # tests : tout dans le même fil, sans pause ; le récit complet est renvoyé

_CH_SPLIT = re.compile(r"\s*(?:;|(?<!\d),|,(?!\d)|\.\s+(?=\S)|\s+(?:puis|ensuite|et ensuite|et puis|apr[eè]s [cç]a)\s+|\s+et\s+(?=(?:ouvre|lance|attends|clique|appuie|tape|[eé]cris|lis|relis|calcule|r[eé]duis|agrandis|restaure|passe|mets|mettez|m[eê]lez|m[eê]l[eé]{1,2}s?|m[eê]lait|met|place|placez|monte|baisse|coupe|active|d[eé]sactive|r[eé]gle|montre|dis|fais)\b))\s*", re.I)
_CH_FILLER = re.compile(r"^(?:s il te plait|s il vous plait|stp|svp|merci|please|jarvis|ok|alors|donc|et|puis|ensuite|apres ca|voila)$")
_CH_PRONOUN = {"elle", "il", "ca", "celle ci", "celui ci"}
_WM_STEP_LABEL = {"left": "Placer sur la moitié gauche de l'écran", "right": "Placer sur la moitié droite de l'écran", "maximize": "Agrandir", "minimize": "Réduire", "restore": "Restaurer à sa taille normale", "focus": "Mettre au premier plan"}
_WM_STEP_SHORT = {"left": "Mettre à gauche", "right": "Mettre à droite", "maximize": "Agrandir", "minimize": "Réduire", "restore": "Restaurer", "focus": "Passer à"}
_CH_NOT_APP = re.compile(r"\b(?:dossier|fichier|fichiers|site|page|lien|mail|mails|boite|message|recherche|document|image|photo|video|musique|projet|conversation|onglet|menu|liste|rapport)\b")
_R_CH_OPEN = re.compile(r"^(?:ouvre|ouvrir|lance|lancer|demarre|demarrer)\s+(?:(?:la|le|l|les|mon|ma|mes|un|une)\s+)?(?:application\s+|appli\s+|logiciel\s+|programme\s+)?(?:(?:de|du|d)\s+)?(.+)$")
_R_CH_READ = re.compile(r"^(?:lis|lit|lire|relis|relit|donne|dis|affiche|montre|annonce)(?:\s+moi|\s+me)?\s+(?:(?:le|la|l|ce)\s+)?(?:que\s+)?(?P<w>resultat|reponse|total|affichage|valeur|ecran|fenetre)\b")
_R_CH_SEE = re.compile(r"^(?:que|qu) (?:vois|voit) ?tu\b|^decris\b|^regarde\b")
_CALC_VERBS = r"(?:calcule|calculer|calcul|fais|fait|combien (?:font|fait|vaut|valent)|donne moi le resultat de|resultat de|tape|saisis)"
_CALC_WORDS = [("multiplie par", "*"), ("multiplie", "*"), ("multiplier par", "*"), ("divise par", "/"), ("divise", "/"), ("diviser par", "/"), ("fois", "*"), ("plus", "+"), ("moins", "-")]
_CALC_IDS = {"+": "plusButton", "-": "minusButton", "*": "multiplyButton", "/": "divideButton", "=": "equalButton", ",": "decimalSeparatorButton"}
_CALC_SYMBOL = {"+": "+", "-": "−", "*": "×", "/": "÷"}

# repli par identifiant : « clique sur 7 » trouve num7Button même si le bouton s'appelle « Sept » (autre langue, autre version)
_ALIAS_ID = {"zero": "num0Button", "un": "num1Button", "deux": "num2Button", "trois": "num3Button", "quatre": "num4Button", "cinq": "num5Button", "six": "num6Button", "sept": "num7Button",
             "huit": "num8Button", "neuf": "num9Button", "plus": "plusButton", "moins": "minusButton", "fois": "multiplyButton", "multiplier": "multiplyButton", "multiplier par": "multiplyButton",
             "diviser": "divideButton", "diviser par": "divideButton", "divise par": "divideButton", "egal": "equalButton", "egale": "equalButton", "egal a": "equalButton", "virgule": "decimalSeparatorButton",
             "point": "decimalSeparatorButton"}
for _d in range(10):
    _ALIAS_ID[str(_d)] = "num%dButton" % _d


def _alias_candidates(items, name):
    ident = _ALIAS_ID.get(_fold(name))
    if not ident:
        return []
    return [i for i in items if i.get("id") == ident and i.get("type") in CLICK_TYPES and not i.get("offscreen")]


def _calc_expr(text):
    """« 12 fois 7 », « calcule 3,5 plus 4 », « 100 divisé par 4 » -> [nombre, opérateur, nombre…] (chaînes ; opérateur parmi + - * /), ou None si ce n'est pas un calcul simple en chiffres."""
    s = str(text or "").lower().replace("×", " * ").replace("÷", " / ").replace("−", " - ").replace("–", " - ")
    s = "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))
    s = re.sub(r"\b(?:calcule|calculer|calcul|fais|fait|tape|saisis|donne moi|le resultat de|le resultat|combien|font|vaut|valent|dans|avec|sur|la calculatrice|calculatrice|de|le|la|s il te plait)\b", " ", s)
    for word, sym in sorted(_CALC_WORDS, key=lambda x: -len(x[0])):
        s = re.sub(r"(?<![a-z])" + re.escape(word) + r"(?![a-z])", " " + sym + " ", s)
    s = re.sub(r"(?<=\d)\s*x\s*(?=\d)", " * ", s)
    s = re.sub(r"(?<=\d),(?=\d)", ".", s)
    s = re.sub(r"(?<=\d)[ \u00a0\u202f](?=\d{3}(?!\d))", "", s)
    toks = re.findall(r"\d+(?:\.\d+)?|[*/+\-]", s)
    leftover = re.sub(r"\d+(?:\.\d+)?|[*/+\-]", " ", s).strip(" ?!.=\t")
    if leftover or len(toks) < 3 or len(toks) % 2 == 0 or len(toks) > 17:
        return None
    for i, t in enumerate(toks):
        if (i % 2 == 0) != bool(re.fullmatch(r"\d+(?:\.\d+)?", t)):
            return None
        if i % 2 == 0 and len(t.replace(".", "")) > 15:
            return None
    return toks


def _calc_value(toks):
    """Résultat attendu : la Calculatrice standard applique chaque opération tout de suite, de gauche à droite (« 2 plus 3 fois 4 » = 20). None si division par zéro."""
    from decimal import Decimal, getcontext
    getcontext().prec = 30
    acc = Decimal(toks[0])
    for i in range(1, len(toks), 2):
        n = Decimal(toks[i + 1])
        op = toks[i]
        if op == "+":
            acc += n
        elif op == "-":
            acc -= n
        elif op == "*":
            acc *= n
        else:
            if n == 0:
                return None
            acc /= n
    return acc


def _fmt_num(d):
    from decimal import Decimal
    d = Decimal(d)
    txt = format(d.normalize(), "f") if d == d.to_integral() else format(d.quantize(Decimal(1).scaleb(-10)).normalize(), "f")
    return txt.replace(".", ",")


def _calc_clicks(toks):
    """Noms de boutons à presser (clés de _CALC_IDS / chiffres), précédés de C (effacer) et suivis de = ."""
    out = ["clear"]
    for t in toks:
        if re.fullmatch(r"\d+(?:\.\d+)?", t):
            for ch in t:
                out.append("," if ch == "." else ch)
        else:
            out.append(t)
    out.append("=")
    return out


def _ch_app(raw_app):
    app = _fold(raw_app)
    app = re.sub(r"^(?:(?:la|le|l|les|mon|ma|mes|un|une|de|du|d)\s+)+", "", app).strip()
    app = re.sub(r"\s+(?:s il te plait|s il vous plait|stp|svp|merci)$", "", app).strip()
    return app


# V0.8.1 : « …et mets-les au premier plan » (pluriel) et « …côte à côte au premier plan » : seulement quand l'utilisateur le DIT (le défaut reste de ne pas
# changer l'ordre des fenêtres). Chaque fenêtre citée ou ouverte dans la phrase passe au premier plan, état relu (même geste « passer à » que d'habitude).
_RE_FRONT_ALL = re.compile(r"^(?:(?:mets|met|mettre|mettez|ramene|ramener|amene|amener|affiche|afficher|passe|passer|passez) )?(?:les |tout |les deux |tous les deux )?(?:au premier plan|devant|a l avant|au dessus)$"
                           r"|^(?:mets|met|mettre|mettez|ramene|ramener|amene|amener|affiche|afficher) (?:les|les deux|tous les deux|tout) (?:au premier plan|devant|a l avant|au dessus)$")
_RE_FRONT_TAIL = re.compile(r"(?: et)?(?: (?:mets|met|mettre|ramene|ramener|amene|amener) (?:les|les deux))? (?:au premier plan|devant|a l avant)$")


def _front_apps(state):
    apps = [a for a in (state.get("pair_done") or ()) if a]
    if not apps:
        apps = [a for a in list(state.get("opened") or [])[-2:] if a]
    if not apps and state.get("app"):
        apps = [state["app"]]
    out = []
    for a in apps:
        if a not in out:
            out.append(a)
    return out


def _ch_clause(c, state):
    """Une proposition -> liste d'étapes (peut être vide pour un mot de politesse) ou None si elle n'est pas comprise. (Enveloppe : « au premier plan » pluriel.)"""
    f0 = _fold(re.sub(r"^(?:puis|ensuite|et ensuite|et puis|et|apr[eè]s [cç]a)\s+", "", str(c).strip().strip(".!?;: "), flags=re.I))
    if _RE_FRONT_ALL.match(f0):
        apps = _front_apps(state)
        if not apps:
            return None
        state["wm_seen"] = True
        return [{"kind": "wm", "act": "focus", "app": a} for a in apps]
    got = _ch_clause_core(c, state)
    if got is not None:
        return got
    m = _RE_FRONT_TAIL.search(f0)
    if m and f0[:m.start()].strip():
        base = _ch_clause_core(f0[:m.start()], state)
        if base and all(x["kind"] == "wm" for x in base):
            apps = []
            for x in base:
                if x.get("app") and x["app"] not in apps:
                    apps.append(x["app"])
            if not apps:
                apps = _front_apps(state)
            return base + [{"kind": "wm", "act": "focus", "app": a} for a in apps]
    return None


def _ch_clause_core(c, state):
    """Une proposition -> liste d'étapes (peut être vide pour un mot de politesse) ou None si elle n'est pas comprise."""
    c = re.sub(r"^(?:puis|ensuite|et ensuite|et puis|et|apr[eè]s [cç]a)\s+", "", c.strip().strip(".!?;: "), flags=re.I)
    f = _fold(c)
    if not f or _CH_FILLER.match(f):
        return []
    # recherche Windows : « tape Documents dans la recherche Windows », « ouvre le premier résultat »
    p = parse_ws(c)
    if p and p["op"] == "type":
        return [{"kind": "wsearch", "text": p["text"]}]
    if p and p["op"] == "go":
        return [{"kind": "wenter"}]
    if re.search(_TB_WORDS, f):
        return None                      # la barre des tâches se pilote seule (avec son propre « oui »), pas dans un enchaînement
    # réglages : « baisse le volume », « passe en mode sombre »
    ps = parse_set(c)
    if ps:
        return [dict(ps, kind="set")]
    # fenêtres : « mets-la à gauche », « côte à côte », « agrandis-la », « passe à la Calculatrice »
    pw = parse_wm(c, chain=True, state=state)
    if pw:
        if pw[0]["act"] == "two":
            return None
        if len(pw) == 2 and pw[0]["act"] == "left" and pw[1]["act"] == "right" and state.get("pair_done") == (pw[0]["app"], pw[1]["app"]):
            return []                                   # « mets-les de côté. Mets-les côte à côte, pardon » : une seule mise côte à côte
        if len(pw) == 2 and pw[0]["act"] == "left" and pw[1]["act"] == "right":
            state["pair_done"] = (pw[0]["app"], pw[1]["app"])
        named = [x["app"] for x in pw if x.get("app")]
        if named:
            state["app"] = named[-1]
        state["wm_seen"] = True
        return pw
    # attendre
    if re.match(r"^(?:attends?|attendez|patiente\w*)\b", f):
        m = re.match(r"^(?:attends?|attendez|patiente\w*)\s+(?:(?:jusqu a ce que|jusqu a ce qu|que|qu)\s+)?(?:(?:l|la|le)\s+)?(elle|il|ca|celle ci|celui ci)\b", f)
        if m and state.get("app"):
            return [{"kind": "wait", "app": state["app"]}]
        got = parse_wait(c)
        if got and got[1] == "open":
            state["app"] = got[0]
            return [{"kind": "wait", "app": got[0], "secs": got[2]}]
        return None
    # calcul
    if re.match(r"^" + _CALC_VERBS + r"\b", f) or re.match(r"^\d", f):
        toks = _calc_expr(c)
        tapes = bool(re.match(r"^(?:tape|saisis)\b", f))
        if toks and (not tapes or state.get("app") == CALC_TITLE or "calculatrice" in f):
            val = _calc_value(toks)
            if val is None:
                return None
            state["app"] = CALC_TITLE
            return [{"kind": "calc", "toks": toks, "expected": str(val)}]
    # lire
    m = _R_CH_READ.match(f)
    if m:
        return [{"kind": "read", "what": "result" if m.group("w") in ("resultat", "reponse", "total", "affichage", "valeur") else "window", "win": state.get("app") or ""}]
    if _R_CH_SEE.match(f):
        return [{"kind": "read", "what": "window", "win": _decide_target(c) or state.get("app") or ""}]
    # écrire dans un champ
    mf = _R_FIELD_FIRST.match(c)
    mt = _R_TYPE.match(c) if re.match(r"^(?:tape|[eé]cris|saisis|remplis|entre)\b(?!s? sur\b)", c, re.I) else None
    if mf or mt:
        if mf:
            name, win = _split_window(_fold(mf.group(1))); text = mf.group(2).strip()
        else:
            text = mt.group(1).strip(); name, win = _split_window(_fold(mt.group(2)))
        if not name:
            return None
        if win:
            state["app"] = win
        return [{"kind": "type", "name": name, "text": text, "win": win or state.get("app") or ""}]
    # cliquer (liste possible : « clique sur 1 » puis « 2 », « fois »…)
    mc = _R_CLICK.match(f)
    if mc:
        name, win = _split_window(mc.group(1))
        if not name:
            return None
        state["last_click"] = True
        if win:
            state["app"] = win
        parts = [x for x in re.split(r"\s+et\s+", name) if x]
        if len(parts) > 1 and all(x in _ALIAS_ID for x in parts):          # « clique sur 7 et 8 » (touches de calculatrice)
            return [{"kind": "click", "name": x, "win": win or state.get("app") or ""} for x in parts]
        return [{"kind": "click", "name": name, "win": win or state.get("app") or ""}]
    # ouvrir une application
    mo = _R_CH_OPEN.match(f)
    if mo and not _CH_NOT_APP.search(f):
        parts = [_ch_app(x) for x in re.split(r"\s+et\s+", mo.group(1))]
        if len(parts) > 1 and 1 < len(parts) <= 3 and all(p and 2 <= len(p) and len(p.split()) <= 3 and p not in _CH_PRONOUN and not _CH_NOT_APP.search(p) and not re.match(r"^(?:mets|met|mettez|melez|mele|place|placez|ouvre|lance|ferme|agrandis|reduis)\b|\bcote\b", p) for p in parts):
            state["app"] = parts[-1]
            state.setdefault("opened", []).extend(parts)
            return [{"kind": "open", "app": p} for p in parts]
        app = _ch_app(mo.group(1))
        if app and len(app) >= 2 and len(app.split()) <= 4 and app not in _CH_PRONOUN:
            state["app"] = app
            state.setdefault("opened", []).append(app)
            return [{"kind": "open", "app": app}]
    # élément seul après un « clique sur » : « 2 », « fois », « égal »
    if state.get("last_click") and len(f.split()) <= 3:
        return [{"kind": "click", "name": f, "win": state.get("app") or ""}]
    return None


def parse_chain(message, allow_wm_only=False):
    """Liste d'étapes si la phrase est un enchaînement ENTIÈREMENT compris (au moins un geste sur l'écran), sinon None. Rien n'est lu ni fait ici."""
    raw = str(message or "").strip()
    if not raw or len(raw) > 400 or "\n" in raw:
        return None
    raw = re.sub(r"^(?:jarvis[\s,]+)?(?:(?:peux|pourrais|pouvez)[\s-]+(?:tu|vous)\s+)?", "", raw, flags=re.I)
    if not re.match(r"^(?:ouvre|ouvrir|lance|lancer|demarre|d[eé]marre|attends?|calcule|calculer|fais|combien|tape|[eé]cris|clique|dans|que vois|donne|lis|mets|met|m[eê]l[eé]{1,2}s?|m[eê]lait|place|colle|agrandis|r[eé]duis|restaure|passe|bascule|active|ram[eè]ne|monte|baisse|augmente|diminue|coupe|r[eé]gle|remets|d[eé]sactive|plus fort|moins fort|quel est|quelle est)\b", raw, re.I):
        return None
    state = {"app": "", "last_click": False}
    steps = []
    raw = re.sub(r"^(dans\s+[^,;:]+?)\s*,\s*(?=(?:tape|[eé]cris|saisis|entre|remplis)\b)", r"\1 ", raw, flags=re.I)         # « Dans le champ Nom, écris Jean » reste UNE proposition
    for clause in _CH_SPLIT.split(raw):
        if not clause or not clause.strip():
            continue
        got = _ch_clause(clause, state)
        if got is None:
            return None
        if got and got[0]["kind"] != "click":
            state["last_click"] = False
        steps += got
    if not steps or len(steps) > CHAIN_MAX_STEPS:
        return None
    # « ouvre X » puis « attends que X s'ouvre » seulement : le circuit habituel du cœur sait le faire (avec ses autorisations d'applications)
    if not any(s["kind"] in ("click", "type", "read", "calc", "wsearch", "wenter", "wm", "set") for s in steps):
        return None
    # que des gestes de fenêtres (« mets X à gauche et Y à droite ») : geste direct, relu, sans plan à confirmer (voir _wm_chat)
    if all(s["kind"] in ("wm", "set") for s in steps):
        # que des gestes directs : seuls, agrandir / réduire / restaurer / passer à restent au cœur (circuit déjà vérifié) ; gauche / droite, côte à côte et réglages sont faits ici
        if not allow_wm_only or not any(s["kind"] == "set" or s["act"] in ("left", "right") for s in steps):
            return None
    if len(steps) < 2 and steps[0]["kind"] not in ("calc", "wm", "set"):
        return None
    # un calcul seul = ouvrir la Calculatrice si elle ne l'est pas déjà, puis calculer
    if steps[0]["kind"] == "calc":
        steps.insert(0, {"kind": "open", "app": CALC_TITLE})
    steps = _ch_dedupe(steps)
    return steps


def _ch_dedupe(steps):
    out = []
    for s in steps:
        if out and s["kind"] == "wait" and out[-1]["kind"] == "open":
            continue                                  # « ouvre X, attends qu'elle s'ouvre » : l'ouverture attend déjà la fenêtre
        out.append(s)
    return out


def _step_label(s):
    k = s["kind"]
    if k == "open":
        known = _direct_app(s["app"])
        if known:
            return "Ouvrir %s directement (lancement direct, vérifié par l'apparition de la fenêtre)" % known[1]
        return "Ouvrir « %s » par la recherche Windows (vérifié par l'apparition de la fenêtre)" % _short(_nice(s["app"]), 40)
    if k == "wait":
        return "Attendre que la fenêtre « %s » soit ouverte (jusqu'à %d s)" % (_short(s["app"], 40), int(s.get("secs") or WAIT_DEFAULT))
    if k == "click":
        return "Cliquer sur « %s »%s" % (_short(s["name"], 40), (" dans « %s »" % _short(s["win"], 30)) if s.get("win") else "")
    if k == "type":
        return "Écrire « %s » dans le champ « %s »%s (relu ensuite)" % (_short(s["text"], 50), _short(s["name"], 30), (" de « %s »" % _short(s["win"], 30)) if s.get("win") else "")
    if k == "read":
        return "Lire le résultat affiché" if s.get("what") == "result" else "Lire ce qui est affiché dans la fenêtre"
    if k == "calc":
        t = s["toks"]
        expr = " ".join(_CALC_SYMBOL.get(x, x.replace(".", ",")) for x in t)
        return "Calculer %s avec les boutons de la Calculatrice, puis relire l'affichage (attendu : %s)" % (expr, _fmt_num(s["expected"]))
    if k == "wsearch":
        return "Taper « %s » dans la recherche Windows (sans valider)" % _short(s["text"], 40)
    if k == "wenter":
        return "Appuyer sur Entrée sur le premier résultat de la recherche Windows (seulement s'il est resté le même)"
    if k == "set":
        return "%s (valeur relue ensuite)" % _set_describe(s)
    if k == "wm":
        return "%s %s (état ou position relus ensuite)" % (_WM_STEP_LABEL.get(s["act"], s["act"]), ("« %s »" % _short(_nice(s["app"]), 30)) if s.get("app") else "la fenêtre en cours")
    return k


def _nice(app):
    app = str(app or "")
    return app[:1].upper() + app[1:]


def _step_short(s):
    k = s["kind"]
    if k == "open":
        return "Ouvrir « %s »" % _short(_nice(s["app"]), 30)
    if k == "wait":
        return "Attendre « %s »" % _short(_nice(s["app"]), 30)
    if k == "click":
        return "Cliquer sur « %s »" % _short(s["name"], 30)
    if k == "type":
        return "Écrire dans « %s »" % _short(s["name"], 30)
    if k == "read":
        return "Lire le résultat" if s.get("what") == "result" else "Lire la fenêtre"
    if k == "calc":
        return "Calculer " + " ".join(_CALC_SYMBOL.get(x, x.replace(".", ",")) for x in s["toks"])
    if k == "wsearch":
        return "Taper dans la recherche Windows"
    if k == "wenter":
        return "Ouvrir le premier résultat"
    if k == "set":
        return _set_describe(s)
    if k == "wm":
        return "%s %s" % (_WM_STEP_SHORT.get(s["act"], s["act"]), ("« %s »" % _short(_nice(s["app"]), 24)) if s.get("app") else "la fenêtre")
    return _step_label(s)


def _chain_plan_text(steps):
    lines = ["Plan en %d étapes (RIEN n'est encore fait) :" % len(steps)]
    lines += ["%d) %s" % (i, _step_label(s)) for i, s in enumerate(steps, 1)]
    lines.append("Je vérifie chaque étape avant la suivante et je m'arrête à la première difficulté. Je ne clique jamais sur un bouton sensible (supprimer, envoyer, payer, fermer sans enregistrer…) dans un enchaînement.")
    lines.append("Tu confirmes tout le plan ? (oui / non) Dis « arrête tout » pour m'interrompre à n'importe quel moment.")
    return "\n".join(lines)


def _chain_log(ctx, i, n, kind, ok, detail=""):
    try:
        ctx.garde_log("écran:enchainement", "étape %d/%d %s" % (i, n, kind), 2, ("vérifié" if ok else "ÉCHEC") + ((" — " + detail[:70]) if detail else ""))
    except Exception:
        pass


def _calc_find(items, key):
    ident = _CALC_IDS.get(key) or ("num%sButton" % key if str(key).isdigit() else ("clearButton" if key == "clear" else ""))
    for i in items:
        if i.get("id") == ident and i.get("type") in CLICK_TYPES and not i.get("offscreen"):
            return i
    return None


_RE_DISPLAY = re.compile(r"(?:l.?affichage est|display is)\s*(.+)$", re.I)


def _read_display(items):
    """Texte de l'affichage de la Calculatrice (CalculatorResults), ou '' ; lecture seule."""
    for i in items:
        if i.get("id") == "CalculatorResults" or (i.get("type") == "Text" and _RE_DISPLAY.search(str(i.get("name") or ""))):
            name = str(i.get("name") or "")
            m = _RE_DISPLAY.search(name)
            return (m.group(1) if m else name).strip()
    return ""


def _parse_number(text):
    from decimal import Decimal, InvalidOperation
    t = str(text or "").replace(" ", "").replace(" ", "").replace(" ", "").replace("−", "-").replace(",", ".")
    m = re.match(r"^-?\d+(?:\.\d+)?", t)
    if not m:
        return None
    try:
        return Decimal(m.group(0))
    except InvalidOperation:
        return None


def _same_number(a, b):
    from decimal import Decimal
    a, b = Decimal(a), Decimal(b)
    return abs(a - b) <= max(abs(b), Decimal(1)) * Decimal("1e-12")


def _exec_ui(a, ctx):
    """Exécute UNE action UI Automation déjà préparée et renvoie (ok, texte, données). Même chemin que execute_action, sans confirmation."""
    extra = {"name": a["name"], "type": a["type"], "nth": a["nth"], "op": a["op"], "text": a.get("text", "")}
    try:
        data = _run_uia("act", a["window"], False, MAX_ITEMS, extra, timeout=10)
    except UiaError as exc:
        _log(ctx, a, "échec : %s" % exc)
        return False, str(exc), {}
    if a["op"] == "type":
        got = str(data.get("value", ""))
        ok = got.strip() == a["text"].strip()
        _log(ctx, a, "texte écrit, vérifié" if ok else "texte écrit, NON vérifié")
        return ok, ("le champ « %s » contient bien « %s »" % (_short(a["name"], 30), _short(got, 60))) if ok else ("le champ contient « %s » et non le texte demandé" % _short(got, 60)), data
    _log(ctx, a, "action %s" % data.get("how", "?"))
    return True, "clic sur « %s » (%s)" % (_short(a["name"], 30), data.get("how", "action")), data


# V0.8.0 : les applications que Jarvis connaît déjà s'ouvrent par LANCEMENT DIRECT (comme « ouvre le Bloc-notes » seul), pas par la recherche Windows (lente et peu fiable à lire).
# La recherche Windows ne sert que pour une application inconnue. Commandes FIXES, sans shell, sans argument.
_DIRECT_APPS = (
    (("bloc notes", "blocnotes", "notepad"), "notepad.exe", "le Bloc-notes"),
    (("calculatrice", "calculatrices", "calculette"), "calc.exe", "la Calculatrice"),
    (("explorateur", "explorateur de fichiers", "explorateur windows"), "explorer.exe", "l'Explorateur de fichiers"),
    (("panneau de configuration", "panneau de config", "panneau de controle", "panneau configuration"), "control.exe", "le Panneau de configuration"),     # V0.9.0
)
_DIRECT_HOOK = [None]            # tests : fn(commande) -> None (remplace le lancement réel)


def _direct_app(app):
    """(commande fixe, nom lisible) si l'application demandée fait partie des applications connues, sinon None."""
    f = _fold(app)
    for names, cmd, nice in _DIRECT_APPS:
        if f in names:
            return cmd, nice
    return None


# V0.9.1 : les dossiers personnels s'ouvrent DIRECTEMENT (le cœur de Jarvis connaît leur vrai emplacement, OneDrive compris) : jamais par la recherche Windows (qui tape le texte,
# se referme et n'ouvre rien), et sans « oui » : ouvrir un dossier est sans conséquence.
_USER_PLACES = ("documents", "document", "mes documents", "images", "image", "mes images", "photos", "mes photos", "bureau", "le bureau", "telechargements", "telechargement", "mes telechargements",
                "videos", "video", "mes videos", "musique", "ma musique", "mes musiques")


def _user_place(app):
    return _fold(app) in _USER_PLACES


def _direct_launch(cmd):
    if _DIRECT_HOOK[0] is not None:
        return _DIRECT_HOOK[0](cmd)
    if os.name != "nt":
        raise UiaError("le lancement direct n'existe que sous Windows")
    subprocess.Popen([cmd], shell=False, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _step_open(s, ctx, state):
    app = s["app"]
    try:
        wins = [x for x in list_windows() if not x["offscreen"] and not re.search(SKIP_RE, x["title"], re.I) and not _JARVIS_WIN.search(x["title"])]
    except UiaError as exc:
        return False, str(exc)
    title = _title_in(wins, app)
    if title:
        state["title"], state["app"] = title, app
        return True, "« %s » est déjà ouverte : je m'en sers" % _short(title, 40)
    known = _direct_app(app)
    if known:                                                      # V0.8.0 : application connue = lancement direct, jamais la recherche Windows
        try:
            _direct_launch(known[0])
        except Exception as exc:
            return False, "je n'ai pas pu lancer %s : %s" % (known[1], exc)
        try:
            state_w, title, took = wait_for_window(app, "open", CHAIN_OPEN_WAIT, step=CHAIN_POLL, sleep=(lambda x: None) if _CHAIN_SYNC[0] else time.sleep)
        except UiaError as exc:
            return False, "je n'arrive pas à surveiller les fenêtres : %s" % exc
        if state_w == "stop":
            return False, "arrêt demandé pendant l'attente"
        if state_w != "ok":
            return False, "après %d s, la fenêtre de %s n'est pas apparue (je l'ai pourtant lancée directement)" % (round(took), known[1])
        state["title"], state["app"] = title, app
        time.sleep(0 if _CHAIN_SYNC[0] else CHAIN_SETTLE)
        return True, "%s lancé directement, fenêtre « %s » vue (après %.0f s)" % (known[1][:1].upper() + known[1][1:], _short(title, 40), took)
    opener = getattr(ctx, "open_place", None)
    if callable(opener) and _user_place(app):                      # V0.9.1 : dossier personnel = ouverture directe, jamais la recherche Windows
        try:
            info = opener(app)
        except Exception as exc:
            return False, "je n'ai pas pu ouvrir le dossier « %s » : %s" % (_short(app, 30), exc)
        if info:
            try:
                state_w, title, took = wait_for_window(app, "open", CHAIN_OPEN_WAIT, step=CHAIN_POLL, sleep=(lambda x: None) if _CHAIN_SYNC[0] else time.sleep)
            except UiaError as exc:
                return False, "je n'arrive pas à surveiller les fenêtres : %s" % exc
            if state_w == "stop":
                return False, "arrêt demandé pendant l'attente"
            if state_w != "ok":
                return False, "après %d s, la fenêtre du dossier « %s » n'est pas apparue (je l'ai pourtant ouvert directement)" % (round(took), _short(app, 30))
            state["title"], state["app"] = title, app
            time.sleep(0 if _CHAIN_SYNC[0] else CHAIN_SETTLE)
            return True, "dossier ouvert directement, fenêtre « %s » vue (après %.0f s)" % (_short(title, 40), took)
    try:
        d1 = _run_ws("type", app)
    except UiaError as exc:
        return False, "je n'ai pas pu utiliser la recherche Windows : %s" % exc
    results = [str(x) for x in _as_list(d1.get("results")) if str(x).strip()]
    first = results[0] if results else ""
    words = _fold(app).split()
    if not first or not all(w in _fold(first) for w in words):
        try:
            _run_ws("close")
        except UiaError:
            pass
        if not results:
            return False, "je ne lis aucun résultat dans la recherche Windows, donc je n'ouvre rien à l'aveugle. Dis « Diagnostic de la recherche Windows » : je vois alors ce que Windows me montre et je règle la lecture"
        shown = " ; ".join(_short(r, 40) for r in results[:3])
        return False, "je n'ouvre rien : le premier résultat de la recherche n'est pas « %s » (j'ai lu : %s). Dis « ouvre le Bloc-notes » seul, ou tape le nom exact" % (_short(app, 30), shown)
    try:
        d2 = _run_ws("type", app, expect=first, enter=True)
    except UiaError as exc:
        return False, "je n'ai pas pu valider la recherche : %s" % exc
    if not d2.get("entered"):
        return False, "je n'ai pas appuyé sur Entrée : le premier résultat a changé (« %s »)" % _short(str(d2.get("first_now") or "?"), 40)
    try:
        state_w, title, took = wait_for_window(app, "open", CHAIN_OPEN_WAIT, step=CHAIN_POLL, sleep=(lambda x: None) if _CHAIN_SYNC[0] else time.sleep)
    except UiaError as exc:
        return False, "je n'arrive pas à surveiller les fenêtres : %s" % exc
    if state_w == "stop":
        return False, "arrêt demandé pendant l'attente"
    if state_w != "ok":
        return False, "après %d s, la fenêtre « %s » n'est pas apparue (Entrée a été envoyée sur « %s »)" % (round(took), _short(app, 30), _short(first, 40))
    state["title"], state["app"] = title, app
    time.sleep(0 if _CHAIN_SYNC[0] else CHAIN_SETTLE)
    return True, "fenêtre « %s » ouverte et vue (après %.0f s)" % (_short(title, 40), took)


def _step_wait(s, ctx, state):
    app = s.get("app") or state.get("app") or ""
    secs = int(s.get("secs") or WAIT_DEFAULT)
    try:
        state_w, title, took = wait_for_window(app, "open", secs, step=CHAIN_POLL, sleep=(lambda x: None) if _CHAIN_SYNC[0] else time.sleep)
    except UiaError as exc:
        return False, str(exc)
    if state_w == "ok":
        state["title"], state["app"] = title, app
        return True, "fenêtre « %s » présente" % _short(title, 40)
    return False, ("arrêt demandé" if state_w == "stop" else "après %d s, la fenêtre « %s » n'est toujours pas ouverte" % (round(took), _short(app, 30)))


def _step_click(s, ctx, state):
    win = s.get("win") or state.get("title") or ""
    try:
        view = see_window(win, False)
        a = _build_from_view("click", s["name"], "", view)
    except UiaError as exc:
        return False, str(exc)
    if a.get("risky"):
        return False, "« %s » ressemble à une action sensible : je ne la fais jamais dans un enchaînement (demande-la seule : « clique sur … », avec « oui je confirme »)" % _short(a["name"], 40)
    ok, txt, _d = _exec_ui(a, ctx)
    return ok, txt


def _step_type(s, ctx, state):
    win = s.get("win") or state.get("title") or ""
    try:
        a = _build_from_view("type", s["name"], s["text"], see_window(win, False))
    except UiaError as exc:
        return False, str(exc)
    ok, txt, _d = _exec_ui(a, ctx)
    return ok, txt


def _step_read(s, ctx, state):
    win = s.get("win") or state.get("title") or ""
    try:
        view = see_window(win, False)
    except UiaError as exc:
        return False, str(exc)
    disp = _read_display(view["items"])
    if s.get("what") == "result":
        if disp:
            return True, "affichage lu : « %s »" % _short(disp, 60)
        texts = [i for i in view["items"] if i.get("type") == "Text" and i.get("name") and not i.get("offscreen")]
        if texts:
            return True, "textes affichés : " + " | ".join(_short(t["name"], 45) for t in texts[:4])
        return False, "je ne repère aucun résultat lisible dans « %s »" % _short((view.get("window") or {}).get("title", "?"), 40)
    return True, re.sub(r"\s+", " ", describe(view))[:300]


def _step_calc(s, ctx, state):
    win = state.get("title") or CALC_TITLE
    try:
        view = see_window(win, False)
    except UiaError as exc:
        return False, str(exc)
    items = view["items"]
    clicks = _calc_clicks(s["toks"])
    plan = []
    for key in clicks:
        it = _calc_find(items, key)
        if it is None:
            return False, "je ne trouve pas le bouton « %s » de la Calculatrice (mode ou version différents) : rien n'a été pressé" % (_CALC_SYMBOL.get(key, key.replace(",", "virgule")))
        if not it.get("enabled", True):
            return False, "le bouton « %s » est grisé : rien n'a été pressé" % _short(it.get("name"), 30)
        nth = sum(1 for i in items if i.get("type") == it["type"] and i.get("name") == it["name"] and items.index(i) < items.index(it))
        plan.append({"op": "click", "window": (view.get("window") or {}).get("title", win), "name": it["name"], "type": it["type"], "nth": nth, "text": "", "risky": False, "t": time.time()})
    for n, a in enumerate(plan):
        if _CHAIN_STOP.is_set() or _stopped(ctx):
            return False, "arrêt demandé après %d bouton(s) pressé(s) : la Calculatrice est restée à mi-calcul" % n
        ok, txt, _d = _exec_ui(a, ctx)
        if not ok:
            return False, "le bouton « %s » n'a pas pu être pressé : %s" % (_short(a["name"], 20), txt)
    time.sleep(0 if _CHAIN_SYNC[0] else 0.3)
    try:
        after = see_window(state.get("title") or win, False)
    except UiaError as exc:
        return False, "boutons pressés, mais je n'ai pas pu relire l'affichage : %s" % exc
    disp = _read_display(after["items"])
    num = _parse_number(disp)
    if num is None:
        return False, "boutons pressés, mais je ne lis pas de nombre dans l'affichage (« %s »)" % _short(disp or "vide", 40)
    if _same_number(num, s["expected"]):
        return True, "affichage relu : %s = résultat attendu (%s) ✔" % (_short(disp, 30), _fmt_num(s["expected"]))
    return False, "l'affichage montre %s mais j'attendais %s (calcul fait de gauche à droite, mode Standard) : vérifie le mode de la Calculatrice" % (_short(disp, 30), _fmt_num(s["expected"]))


def _step_wsearch(s, ctx, state):
    try:
        d = _run_ws("type", s["text"])
    except UiaError as exc:
        return False, str(exc)
    results = [str(x) for x in _as_list(d.get("results")) if str(x).strip()]
    state["ws_text"], state["ws_first"] = s["text"], (results[0] if results else "")
    if d.get("value") is None or _fold(d.get("value")) != _fold(s["text"]):
        return False, "je n'ai pas pu relire le texte tapé (champ : « %s »)" % _short(str(d.get("value")), 40)
    return True, "« %s » tapé et relu ; premier résultat : %s" % (_short(s["text"], 40), ("« %s »" % _short(state["ws_first"], 50)) if state["ws_first"] else "aucun lisible")


def _step_wenter(s, ctx, state):
    first, text = state.get("ws_first"), state.get("ws_text")
    if not first or not text:
        return False, "il n'y a pas de premier résultat lu à ouvrir"
    if _RISKY.search(_fold(first)):
        return False, "le premier résultat « %s » ressemble à une action sensible : je ne le lance jamais dans un enchaînement" % _short(first, 40)
    try:
        d = _run_ws("type", text, expect=first, enter=True)
    except UiaError as exc:
        return False, str(exc)
    if not d.get("entered"):
        return False, "je n'ai pas appuyé sur Entrée : le premier résultat n'est plus « %s » (maintenant : %s)" % (_short(first, 40), _short(str(d.get("first_now") or "aucun"), 40))
    if d.get("still_open"):
        return False, "Entrée envoyée sur « %s » mais la recherche est restée ouverte : non confirmé" % _short(first, 40)
    title = str(d.get("after_title") or "").strip()
    state["title"] = title or state.get("title", "")
    return True, "Entrée sur « %s », recherche refermée%s" % (_short(first, 40), (" ; fenêtre au premier plan : « %s »" % _short(title, 40)) if title else "")


_STEP_FN = {"open": _step_open, "wait": _step_wait, "click": _step_click, "type": _step_type, "read": _step_read, "calc": _step_calc, "wsearch": _step_wsearch, "wenter": _step_wenter}


def _stopped(ctx):
    try:
        return bool(ctx is not None and getattr(ctx, "garde_stopped", None) and ctx.garde_stopped())
    except Exception:
        return False


def _chain_worker(ctx, cid, steps, say):
    """Exécute le plan confirmé. say(texte) publie la progression. Renvoie le résumé final."""
    n = len(steps)
    state = {"title": "", "app": "", "cid": cid}
    done = 0
    for i, s in enumerate(steps, 1):
        if _CHAIN_STOP.is_set() or _stopped(ctx):
            rest = steps[i - 1:]
            say("⛔ Arrêt demandé avant l'étape %d/%d. Non exécutées : %s." % (i, n, " ; ".join("%d) %s" % (j, _step_short(x)) for j, x in enumerate(rest, i))))
            return "arrêté"
        try:
            ok, txt = _STEP_FN[s["kind"]](s, ctx, state)
        except Exception as exc:                                  # un défaut dans une étape ne doit jamais laisser croire qu'elle a réussi
            ok, txt = False, "erreur technique (%s : %s)" % (exc.__class__.__name__, str(exc)[:100])
        _chain_log(ctx, i, n, s["kind"], ok, txt if not ok else "")
        if ok:
            done += 1
            say("✔ Étape %d/%d — %s : %s." % (i, n, _step_short(s), txt))
        else:
            rest = steps[i:]
            say("✘ Étape %d/%d — %s : %s.\nJe m'arrête ici. %s" % (i, n, _step_short(s), txt,
                                                                   ("Non exécutées : " + " ; ".join("%d) %s" % (j, _step_short(x)) for j, x in enumerate(rest, i + 1)) + ".") if rest else "Rien d'autre à faire."))
            return "échec"
        if i < n and not _CHAIN_SYNC[0] and s["kind"] in _PAUSE_AFTER:
            time.sleep(CHAIN_PAUSE)
    say("Terminé : les %d étapes ont toutes été vérifiées." % n)
    return "ok"


def _chain_start(ctx, cid, a):
    steps = a["steps"]
    if cid in _CHAIN_RUN:
        return "Un enchaînement est déjà en cours : dis « arrête tout » pour l'interrompre."
    _CHAIN_STOP.clear()
    log = []
    post = getattr(ctx, "post_message", None) if ctx is not None else None

    def say(text):
        log.append(text)
        if not _CHAIN_SYNC[0] and callable(post):
            try:
                post(cid, text)
            except Exception:
                pass

    if _CHAIN_SYNC[0]:
        _CHAIN_RUN[cid] = {"t": time.time(), "n": len(steps)}
        try:
            _chain_worker(ctx, cid, steps, say)
        finally:
            _CHAIN_RUN.pop(cid, None)
        return "C'est parti : %d étapes.\n" % len(steps) + "\n".join(log)

    def run():
        try:
            _chain_worker(ctx, cid, steps, say)
        finally:
            _CHAIN_RUN.pop(cid, None)

    _CHAIN_RUN[cid] = {"t": time.time(), "n": len(steps)}
    threading.Thread(target=run, daemon=True, name="jarvis-ecran-chaine").start()
    return "C'est parti : %d étapes. Je te raconte chacune au fur et à mesure ; « arrête tout » m'interrompt." % len(steps)


def chain_chat(ctx, cid, message):
    """Point d'entrée pour le cœur (avant la découpe en étapes) : un enchaînement entièrement compris devient UN plan à confirmer. None sinon."""
    r = _chain_chat(ctx, cid, message)
    if r is None and len(_fold(message)) <= 200:
        r = _wm_chat(ctx, cid, message)
    if r is None and len(_fold(message)) <= 120:
        r = _set_chat(ctx, cid, message)
    if r is None and len(_fold(message)) <= 200:
        r = _tb_chat(ctx, cid, message)
    return r


# V0.8.0 : un calcul simple (« calcule 12 fois 7 », « ouvre la Calculatrice et calcule 12 fois 7 ») est RÉPONDU DIRECTEMENT dans le chat. La vraie Calculatrice de Windows
# (boutons pressés, affichage relu) ne sert que si l'utilisateur le demande à la voix : « en passant par Windows », « avec la calculatrice de Windows », « sur la vraie calculatrice ».
_WIN_WORDING = re.compile(r"[\s,;]*(?:en passant par (?:la |le )?windows"
                          r"|(?:avec|sur|dans|via|par)\s+(?:la |le |l['’]|l )?(?:vraie |v[ée]ritable )?(?:calculatrice|calculette|application|appli|logiciel|programme)(?:\s+calculatrice)?\s+(?:de|du)\s+windows"
                          r"|(?:avec|sur|dans|via|par)\s+windows"
                          r"|(?:avec|sur|dans|via)\s+la\s+(?:vraie|v[ée]ritable)\s+calculatrice|la\s+(?:vraie|v[ée]ritable)\s+calculatrice)(?=[\s,;.!?]|$)", re.I)


def _split_windows_wording(message):
    """(phrase sans la formule « en passant par Windows », demandé: bool)."""
    cleaned, n = _WIN_WORDING.subn(" ", str(message or ""))
    return (re.sub(r"\s+", " ", cleaned).strip(" ,;"), True) if n else (str(message or ""), False)


def _calc_math(toks):
    """Résultat mathématique habituel (× et ÷ avant + et −), pour la réponse directe dans le chat. None si division par zéro."""
    from decimal import Decimal, getcontext
    getcontext().prec = 30
    vals, adds = [Decimal(toks[0])], []
    for i in range(1, len(toks), 2):
        op, n = toks[i], Decimal(toks[i + 1])
        if op in "*/":
            if op == "/" and n == 0:
                return None
            vals[-1] = vals[-1] * n if op == "*" else vals[-1] / n
        else:
            adds.append(op); vals.append(n)
    acc = vals[0]
    for op, n in zip(adds, vals[1:]):
        acc = acc + n if op == "+" else acc - n
    return acc


def _calc_direct_reply(ctx, step, message):
    toks = step["toks"]
    val = _calc_math(toks)
    if val is None:
        return None
    expr = " ".join(_CALC_SYMBOL.get(x, x.replace(".", ",")) for x in toks)
    try:
        ctx.garde_log("écran:calcul", "calcul direct dans le chat", 0, "fait")
    except Exception:
        pass
    reply = "%s = %s" % (expr, _fmt_num(val))
    if re.search(r"\b(?:calculatrice|calculette)\b", _fold(message)):
        reply += "\n(Je n'ai pas ouvert la Calculatrice : le calcul est fait ici, tout de suite. Pour me voir le faire sur la vraie Calculatrice de Windows, dis « … en passant par Windows ».)"
    return reply


_HARMLESS_KINDS = ("wm", "wait", "read")


def _chain_harmless(steps, ctx=None):
    """True si toutes les étapes sont sans gravité (voir _chain_chat). Une étape devinée (mot mal entendu) ou un nom d'application inconnu ne l'est jamais."""
    for s in steps:
        if s.get("guess"):
            return False
        k = s["kind"]
        if k in _HARMLESS_KINDS:
            continue
        if k == "open" and _direct_app(s.get("app", "")):
            continue
        if k == "open" and callable(getattr(ctx, "open_place", None)) and _user_place(s.get("app", "")):
            continue
        if k == "set" and not _set_needs_ok(s):
            continue
        return False
    return True


def _chain_chat(ctx, cid, message):
    message, windows = _split_windows_wording(message)
    steps = parse_chain(message, allow_wm_only=True)
    if not steps:
        return None
    if not windows and len(steps) == 2 and steps[0]["kind"] == "open" and steps[0]["app"] == CALC_TITLE and steps[1]["kind"] == "calc":
        direct = _calc_direct_reply(ctx, steps[1], message)
        if direct is not None:
            return direct
    if all(s["kind"] in ("wm", "set") for s in steps) and not any(s.get("guess") for s in steps):
        return _direct_run(ctx, cid, steps)        # que des gestes de fenêtres : directs et relus, sans plan à confirmer
    if _CHAIN_RUN.get(cid):
        return "Un enchaînement est déjà en cours : dis « arrête tout » pour l'interrompre."
    a = {"op": "chain", "steps": steps, "window": "Enchaînement", "name": "enchaînement", "type": "", "nth": 0, "text": "", "risky": False, "t": time.time()}
    if _chain_harmless(steps, ctx):
        # V0.9.0 : ouvrir (applications connues), placer, mettre au premier plan, réduire / agrandir, volume modéré, lire : sans gravité et tout se défait -> pas de « oui ».
        # Le « oui » reste pour écrire, cliquer, calculer, la recherche Windows, un nom d'application deviné, et toute phrase DEVINÉE (mot mal entendu).
        head = "Compris en %d étapes : %s." % (len(steps), " ; ".join(_step_short(x) for x in steps))
        return head + "\n" + _chain_start(ctx, cid, a)
    _PENDING[cid] = {"t": time.time(), "no": _MSGNO.get(cid, 0), "a": a}
    return _chain_plan_text(steps)


# ---------------------------------------------------------------------
# Fenêtres : à gauche / à droite / côte à côte (et, dans un enchaînement, agrandir / réduire / restaurer / passer à), avec relecture de la position
# ---------------------------------------------------------------------
WM_TIMEOUT = 20
WM_SKIP = "Jarvis|Program Manager|Barre des tâches|Taskbar"      # jamais déplacées : l'interface de Jarvis et le bureau
_WM_HOOK = [None]                # tests : remplace l'appel à PowerShell (action, titre)
_WM_LAST = {}                    # conversation -> dernière fenêtre citée (pour « mets-la à droite »)

WM_SCRIPT = r'''$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
function Out-Json($o) { $o | ConvertTo-Json -Compress -Depth 6 }
try {
  $action = [string]$env:JARVIS_WM_ACTION
  $want = [string]$env:JARVIS_WM_TITLE
  $skip = ([string]$env:JARVIS_WM_SKIP -split '\|') | Where-Object { $_ }
  Add-Type -TypeDefinition @"
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;
public static class JvWm {
  public delegate bool EnumProc(IntPtr h, IntPtr l);
  [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left; public int Top; public int Right; public int Bottom; }
  [StructLayout(LayoutKind.Sequential)] public struct MONITORINFO { public int cbSize; public RECT rcMonitor; public RECT rcWork; public uint dwFlags; }
  [DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc p, IntPtr l);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
  [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr h);
  [DllImport("user32.dll")] public static extern bool IsZoomed(IntPtr h);
  [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetWindowText(IntPtr h, StringBuilder sb, int n);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int cmd);
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] public static extern IntPtr GetAncestor(IntPtr h, uint flags);
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
  [DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr h, IntPtr after, int x, int y, int w, int hh, uint flags);
  [DllImport("user32.dll")] public static extern IntPtr MonitorFromWindow(IntPtr h, uint flags);
  [DllImport("user32.dll")] public static extern bool GetMonitorInfo(IntPtr mon, ref MONITORINFO mi);
  [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
  [DllImport("user32.dll")] public static extern void keybd_event(byte vk, byte scan, uint flags, UIntPtr extra);
  [DllImport("dwmapi.dll")] public static extern int DwmGetWindowAttribute(IntPtr h, int attr, out int val, int size);
  public static string[][] Top() {
    List<string[]> r = new List<string[]>();
    EnumProc cb = delegate(IntPtr h, IntPtr l) {
      if (IsWindowVisible(h)) {
        StringBuilder sb = new StringBuilder(256);
        GetWindowText(h, sb, 256);
        if (sb.Length > 0) {
          int cloaked = 0;
          try { DwmGetWindowAttribute(h, 14, out cloaked, 4); } catch (Exception) { }
          if (cloaked == 0) { r.Add(new string[] { h.ToInt64().ToString(), sb.ToString() }); }
        }
      }
      return true;
    };
    EnumWindows(cb, IntPtr.Zero);
    return r.ToArray();
  }
  public static string Rect(IntPtr h) {
    RECT r; GetWindowRect(h, out r);
    return r.Left + "," + r.Top + "," + (r.Right - r.Left) + "," + (r.Bottom - r.Top);
  }
  public static string Work(IntPtr h) {
    IntPtr m = MonitorFromWindow(h, 2);
    MONITORINFO mi = new MONITORINFO(); mi.cbSize = Marshal.SizeOf(typeof(MONITORINFO));
    GetMonitorInfo(m, ref mi);
    return mi.rcWork.Left + "," + mi.rcWork.Top + "," + (mi.rcWork.Right - mi.rcWork.Left) + "," + (mi.rcWork.Bottom - mi.rcWork.Top);
  }
  public static void Alt() { keybd_event(0x12, 0, 0, UIntPtr.Zero); keybd_event(0x12, 0, 2, UIntPtr.Zero); }
}
"@
  try { [void][JvWm]::SetProcessDPIAware() } catch {}
  function Find-Win($title) {
    foreach ($row in [JvWm]::Top()) { if ([string]$row[1] -ceq $title) { return [IntPtr][int64]$row[0] } }
    foreach ($row in [JvWm]::Top()) { if (([string]$row[1]).Contains($title)) { return [IntPtr][int64]$row[0] } }
    return [IntPtr]::Zero
  }
  function State-Of($h) {
    if ([JvWm]::IsIconic($h)) { return 'reduite' }
    if ([JvWm]::IsZoomed($h)) { return 'agrandie' }
    return 'normale'
  }
  function Is-Front($h) {
    $f = [JvWm]::GetForegroundWindow()
    if ($f -eq $h) { return $true }
    return ([JvWm]::GetAncestor($f, 3) -eq $h)
  }
  if (-not $want) { Out-Json @{ ok = $false; error = 'Aucune fenêtre demandée.' }; exit 0 }
  foreach ($s in $skip) { if ($want -like "*$s*") { Out-Json @{ ok = $false; error = ('Je ne touche jamais à la fenêtre « ' + $want + ' » (' + $s + ').') }; exit 0 } }
  $h = Find-Win $want
  if ($h -eq [IntPtr]::Zero) { Out-Json @{ ok = $false; error = ('Aucune fenêtre visible ne s''appelle « ' + $want + ' ».') }; exit 0 }
  $before = State-Of $h
  if ($action -eq 'state') { Out-Json @{ ok = $true; state = $before; rect = [JvWm]::Rect($h); front = (Is-Front $h) }; exit 0 }
  if ($action -eq 'minimize') { [void][JvWm]::ShowWindow($h, 6); Start-Sleep -Milliseconds 400; $st = State-Of $h; Out-Json @{ ok = $true; action = $action; before = $before; state = $st; verified = ($st -eq 'reduite') }; exit 0 }
  if ($action -eq 'maximize') { [void][JvWm]::ShowWindow($h, 3); Start-Sleep -Milliseconds 400; $st = State-Of $h; Out-Json @{ ok = $true; action = $action; before = $before; state = $st; verified = ($st -eq 'agrandie') }; exit 0 }
  if ($action -eq 'restore') { [void][JvWm]::ShowWindow($h, 9); Start-Sleep -Milliseconds 400; $st = State-Of $h; Out-Json @{ ok = $true; action = $action; before = $before; state = $st; verified = ($st -eq 'normale') }; exit 0 }
  if ($action -eq 'focus') {
    if ($before -eq 'reduite') { [void][JvWm]::ShowWindow($h, 9); Start-Sleep -Milliseconds 300 }
    [JvWm]::Alt()
    [void][JvWm]::SetForegroundWindow($h)
    Start-Sleep -Milliseconds 400
    $st = State-Of $h
    Out-Json @{ ok = $true; action = $action; before = $before; state = $st; verified = [bool](Is-Front $h) }
    exit 0
  }
  if ($action -eq 'left' -or $action -eq 'right') {
    if ($before -ne 'normale') { [void][JvWm]::ShowWindow($h, 9); Start-Sleep -Milliseconds 300 }
    $work = ([JvWm]::Work($h) -split ',') | ForEach-Object { [int]$_ }
    $half = [int]($work[2] / 2)
    $x = $work[0]; if ($action -eq 'right') { $x = $work[0] + $half }
    [void][JvWm]::SetWindowPos($h, [IntPtr]::Zero, $x, $work[1], $half, $work[3], 0x0044)
    Start-Sleep -Milliseconds 400
    $rc = ([JvWm]::Rect($h) -split ',') | ForEach-Object { [int]$_ }
    $tol = 24
    $okPos = ([Math]::Abs($rc[0] - $x) -le $tol) -and ([Math]::Abs($rc[1] - $work[1]) -le $tol) -and ([Math]::Abs($rc[2] - $half) -le $tol) -and ([Math]::Abs($rc[3] - $work[3]) -le $tol)
    Out-Json @{ ok = $true; action = $action; before = $before; state = (State-Of $h); verified = $okPos; rect = ($rc -join ','); work = ($work -join ',') }
    exit 0
  }
  Out-Json @{ ok = $false; error = ('Action inconnue : ' + $action) }
} catch {
  Out-Json @{ ok = $false; error = ($_.Exception.Message + ' @ ligne ' + $_.InvocationInfo.ScriptLineNumber) }
}
'''


def _wm_script_path():
    tmp = Path(tempfile.gettempdir()) / "jarvis_wm.ps1"
    text = "﻿" + WM_SCRIPT
    try:
        if not tmp.exists() or tmp.read_text(encoding="utf-8") != text:
            tmp.write_text(text, encoding="utf-8")
    except OSError:
        tmp.write_text(text, encoding="utf-8")
    return tmp


def _run_wm(action, title, timeout=None):
    """Lance le script fixe des fenêtres (relit l'état ou la position après le geste). Lève UiaError avec le texte de l'échec."""
    if _WM_HOOK[0] is not None:
        return _WM_HOOK[0](action, title)
    if os.name != "nt":
        raise UiaError("La gestion des fenêtres ne se pilote que sous Windows.")
    if not _LOCK.acquire(timeout=3):
        raise UiaError("Une lecture de l'écran est déjà en cours : réessaie dans un instant.")
    try:
        _STOPPED[0] = False
        env = dict(os.environ, JARVIS_WM_ACTION=str(action), JARVIS_WM_TITLE=str(title or ""), JARVIS_WM_SKIP=WM_SKIP)
        cmd = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(_wm_script_path())]
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            _PROC[0] = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, creationflags=flags)
            out_b, err_b = _PROC[0].communicate(timeout=timeout or WM_TIMEOUT)
            code = _PROC[0].returncode
        except subprocess.TimeoutExpired:
            _kill()
            raise UiaError("La fenêtre n'a pas répondu en %d secondes : le geste a été arrêté. Regarde l'écran." % (timeout or WM_TIMEOUT))
        except OSError as exc:
            raise UiaError("PowerShell est introuvable ou ne démarre pas : %s" % exc)
        finally:
            _PROC[0] = None
        if _STOPPED[0]:
            raise UiaError("Geste arrêté (arrêt d'urgence).")
        out = out_b.decode("utf-8", errors="replace")
        err = err_b.decode("utf-8", errors="replace").strip()
        line = next((l for l in reversed(out.splitlines()) if l.strip().startswith("{")), "")
        if not line:
            raise UiaError("PowerShell n'a rien renvoyé d'exploitable. Code %s. Sortie : %s | Erreurs : %s" % (code, out.strip()[:400], err[:400]))
        try:
            data = json.loads(line)
        except ValueError:
            raise UiaError("Réponse illisible de PowerShell : " + line[:300])
        if not data.get("ok"):
            raise UiaError(str(data.get("error") or "échec inconnu"))
        return data
    finally:
        _LOCK.release()


_WM_PRE = r"^(?:jarvis )?(?:(?:peux|pourrais|pouvez) (?:tu|vous) )?"
_WM_PUT = r"(?:mets|met|mettre|mettez|mettes|metz|melez|mele|meles|place|places|placer|placez|colle|colles|coller|positionne|positionnes|positionner|pousse|pousses|affiche|afficher|installe)"
_WM_DET = r"(?:(?:le|la|l|les|mon|ma|ce|cette) )?"
_WM_WIN = r"(?:fenetre (?:de |du |d )?)?"
_WM_TAIL = r"(?: s il te plait| s il vous plait| stp| svp| pardon| enfin| voila| merci| je veux dire| s il te plait merci)*$"


def _wm_side(name):
    return r"(?:a|sur|vers) (?:la )?(?:moitie |partie |cote )?(?:de (?:l )?ecran )?(?:a )?(?P<%s>gauche|droite)(?: de (?:l )?ecran)?" % name


_RE_WM_PAIR_SIDES = re.compile(_WM_PRE + _WM_PUT + r" " + _WM_DET + _WM_WIN + r"(?P<a>.+?) " + _wm_side("s1") + r"(?: et| puis)? " + _WM_DET + _WM_WIN + r"(?P<b>.+?) " + _wm_side("s2") + _WM_TAIL)
_RE_WM_SNAP = re.compile(_WM_PRE + _WM_PUT + r" (?P<o>.*?)\s?" + _wm_side("s") + _WM_TAIL)
_RE_WM_BYSIDE = re.compile(_WM_PRE + r"(?:" + _WM_PUT + r" )?(?:cote a cote )?" + _WM_DET + _WM_WIN + r"(?P<a>.+?) et " + _WM_DET + _WM_WIN + r"(?P<b>.+?)(?: cote a cote| l un a cote de l autre| l une a cote de l autre)" + _WM_TAIL)
_RE_WM_BYSIDE_PRE = re.compile(_WM_PRE + r"(?:" + _WM_PUT + r" )?(?:les )?(?:deux )?(?:fenetres )?cote a cote(?: de)? " + _WM_DET + _WM_WIN + r"(?P<a>.+?) et " + _WM_DET + _WM_WIN + r"(?P<b>.+?)" + _WM_TAIL)
_RE_WM_TWO_WORDS = re.compile(_WM_PRE + r"(?:" + _WM_PUT + r" )?(?:les )?(?:deux |2 )?(?:fenetres? |applications? |applis? )?(?:cote a cote|l un a cote de l autre)" + _WM_TAIL)
# dans un enchaînement seulement : le cœur de Jarvis sait déjà faire ces gestes sur une phrase seule (circuit vérifié V8.14 / V8.15)
_RE_WM_MAX = re.compile(_WM_PRE + r"(?:agrandis|agrandir|maximise|maximiser)(?:s)? " + _WM_DET + _WM_WIN + r"(?P<o>.*?)(?: en plein ecran)?" + _WM_TAIL)
_RE_WM_MIN = re.compile(_WM_PRE + r"(?:reduis|reduire|minimise|minimiser|reduits)(?:s)? " + _WM_DET + _WM_WIN + r"(?P<o>.*?)" + _WM_TAIL)
_RE_WM_RESTORE = re.compile(_WM_PRE + r"(?:restaure|restaurer|restaures|reaffiche|reafficher|remets|remettre) " + _WM_DET + _WM_WIN + r"(?P<o>.*?)(?: a sa taille normale| a sa taille d avant| comme avant)?" + _WM_TAIL)
_RE_WM_FOCUS = re.compile(_WM_PRE + r"(?:(?:passe|passer|passes|bascule|basculer|bascules|va|aller|retourne|retourner) (?:a|sur|vers) " + _WM_DET + _WM_WIN + r"(?P<o>.+?)|(?:active|activer|activez) " + _WM_DET + _WM_WIN + r"(?P<o2>.+?)|(?:mets|met|mettre|ramene|ramener|amene|amener|affiche|afficher) (?P<o3>(?:.+? )?)(?:au premier plan|devant|a l avant|au dessus))" + _WM_TAIL)
_RE_WM_BARE = re.compile(r"^" + _WM_DET + _WM_WIN + r"(?P<o>.+?) " + _wm_side("s") + _WM_TAIL)
_WM_PRONOUN = {"", "la", "le", "l", "elle", "il", "ca", "celle ci", "celui ci", "la fenetre", "cette fenetre", "fenetre"}
_WM_PLURAL = {"les", "les deux", "elles", "ils", "les deux fenetres", "les fenetres"}
_WM_BAD_OBJ = re.compile(r"\b(?:dossier|fichier|fichiers|site|page|lien|mail|mails|boite|message|recherche|document|image|photo|video|musique|projet|conversation|onglet|menu|liste|rapport|volume|son|luminosite|texte|curseur|souris|resultat|resultats|ecran|parametre|parametres|mode|theme|sombre|clair|sourdine|reglage|reglages)\b")


def _wm_obj(o, state=None):
    """Nom d'une fenêtre (sans accents) ; '' = pronom (la dernière fenêtre citée) ; None = pas une fenêtre."""
    o = re.sub(r"^(?:(?:le|la|l|les|mon|ma|ce|cette) )+", "", str(o or "").strip())
    o = re.sub(r"^fenetre (?:de |du |d )?", "", o).strip()
    if o in _WM_PRONOUN:
        return ""
    if len(o.split()) > 4 or _WM_BAD_OBJ.search(o) or re.search(r"\d{2,}|\b(?:com|org|net|fr)\b", o):
        return None
    if re.search(r"\b(?:ouvre|ouvrir|lance|lancer|mets|met|mettre|mettez|melez|place|placez|ferme|fermer|et|puis|ensuite|cote)\b", o):
        return None                      # « ouvre le bloc notes » n'est pas le nom d'une fenêtre : c'est une autre phrase
    return o


# V0.9.0 : « mets-les » est souvent entendu « mêlée / mêlait » par la dictée. Seulement quand ce qui suit est un geste de fenêtre (le contexte tranche) ; le geste est alors
# marqué « deviné » (guess) : il demande ton « oui » au lieu d'être fait tout de suite.
_RE_WM_GUESS = re.compile(r"^(?:jarvis )?(?:(?:peux|pourrais|pouvez) (?:tu|vous) )?(?:melee|melees|melait|melaient|melle|melles) (?=(?:les |la |le |l )?(?:(?:deux )?(?:fenetres? |applications? |applis? )?cote a cote|de cote a cote|a gauche|a droite|au premier plan|devant|a l avant)\b)")


def parse_wm(message, chain=False, state=None):
    f0 = _fold(message)
    m = _RE_WM_GUESS.match(f0)
    if m:
        got = _parse_wm_plain("mets les " + f0[m.end():], chain, state)
        for step in got or []:
            step["guess"] = True
        return got
    return _parse_wm_plain(message, chain, state)


def _parse_wm_plain(message, chain=False, state=None):
    """Liste d'étapes {"kind":"wm","act":left|right|maximize|minimize|restore|focus,"app":nom ('' = la dernière fenêtre citée)}, ou None si ce n'est pas une phrase de fenêtres.
    Hors enchaînement : seulement gauche / droite / côte à côte (le reste est déjà fait par le cœur, avec ses propres vérifications)."""
    f = _fold(message)
    if not f or len(f) > 200:
        return None
    f = re.sub(r"\bde cote a cote\b", "cote a cote", f)             # dictée : « côte à côte » est souvent entendu « de côte à côte »
    side = {"gauche": "left", "droite": "right"}
    if chain and state and re.match(_WM_PRE + _WM_PUT + r" (?:les )?de cote" + _WM_TAIL, f):
        f = "mets les cote a cote"                                  # « mets-les de côté » après deux ouvertures : le plan montrera « gauche / droite », et il faut ton « oui »
    m = _RE_WM_PAIR_SIDES.match(f)
    if m and m.group("s1") != m.group("s2"):
        a, b = _wm_obj(m.group("a")), _wm_obj(m.group("b"))
        if a and b:
            return [{"kind": "wm", "act": side[m.group("s1")], "app": a}, {"kind": "wm", "act": side[m.group("s2")], "app": b}]
        return None
    m = _RE_WM_BYSIDE.match(f) or _RE_WM_BYSIDE_PRE.match(f)
    if m:
        a, b = _wm_obj(m.group("a")), _wm_obj(m.group("b"))
        if chain and state and (m.group("a") in _WM_PLURAL or m.group("a") in _WM_PRONOUN):
            return None
        if a and b:
            return [{"kind": "wm", "act": "left", "app": a}, {"kind": "wm", "act": "right", "app": b}]
        return None
    if _RE_WM_TWO_WORDS.match(f):
        if chain and state and len(state.get("opened") or []) >= 2:
            a, b = state["opened"][-2:]
            return [{"kind": "wm", "act": "left", "app": a}, {"kind": "wm", "act": "right", "app": b}]
        return [{"kind": "wm", "act": "two", "app": ""}]
    m = _RE_WM_SNAP.match(f)
    if m:
        o = re.sub(r"^(?:(?:le|la|l|les|mon|ma|ce|cette) )+", "", m.group("o").strip())
        if o in _WM_PLURAL:
            return None
        app = _wm_obj(m.group("o"))
        if app is None:
            return None
        return [{"kind": "wm", "act": side[m.group("s")], "app": app}]
    if not chain:
        return None
    m = _RE_WM_BARE.match(f) if (state or {}).get("wm_seen") else None
    if m:
        app = _wm_obj(m.group("o"))
        if app:
            return [{"kind": "wm", "act": side[m.group("s")], "app": app}]
    for rx, act in ((_RE_WM_MAX, "maximize"), (_RE_WM_MIN, "minimize"), (_RE_WM_RESTORE, "restore"), (_RE_WM_FOCUS, "focus")):
        m = rx.match(f)
        if m:
            o = next((m.group(k) for k in ("o", "o2", "o3") if k in rx.groupindex and m.group(k) is not None), "")
            if o.strip() in _WM_PLURAL:
                opened = (state or {}).get("opened") or []
                if len(opened) >= 2:                                # V0.9.0 : « mets-les au premier plan » = les deux dernières fenêtres ouvertes dans la phrase
                    return [{"kind": "wm", "act": act, "app": x} for x in opened[-2:]]
                return None
            app = _wm_obj(o)
            if app is None:
                return None
            return [{"kind": "wm", "act": act, "app": app}]           # V0.9.0 : « le / la » sans nom = la dernière fenêtre ouverte ou citée (relue au moment du geste)
    return None


_WM_WORDS = {"left": "la moitié gauche", "right": "la moitié droite"}


_JARVIS_WIN = re.compile(r"jarvis", re.I)


def _wm_title(name):
    """Titre exact de la fenêtre ouverte qui correspond au nom (celles qui sont à l'écran d'abord, puis les réduites). Jamais la fenêtre de Jarvis. Lève UiaError sinon."""
    allw = [x for x in list_windows() if not re.search(SKIP_RE, x["title"], re.I)]
    wins = [x for x in allw if not _JARVIS_WIN.search(x["title"])]
    t = _title_in([x for x in wins if not x["offscreen"]], name) or _title_in(wins, name)
    if t:
        return t
    if _title_in(allw, name):
        raise UiaError("la seule fenêtre qui correspond à « %s » est celle de Jarvis : je ne la déplace jamais" % _short(name, 30))
    shown = [x for x in wins if not x["offscreen"]]
    raise UiaError("aucune fenêtre ouverte ne ressemble à « %s ». Fenêtres visibles : %s" % (_short(name, 30), " ; ".join(_short(x["title"], 40) for x in shown[:8]) or "aucune"))


def _wm_do(ctx, act, name):
    """Un geste sur UNE fenêtre. Renvoie (ok, texte, titre). ok = le geste est fait ET relu."""
    try:
        title = _wm_title(name)
    except UiaError as exc:
        return False, str(exc), ""
    try:
        d = _run_wm(act, title)
    except UiaError as exc:
        return False, str(exc), title
    ok = bool(d.get("verified"))
    try:
        ctx.garde_log("écran:fenêtre", act, 1, "vérifié" if ok else "NON vérifié")
    except Exception:
        pass
    t = _short(title, 40)
    if act in _WM_WORDS:
        pos = "%s sur %s" % (d.get("rect", "?"), d.get("work", "?"))
        if ok:
            return True, "« %s » occupe %s de l'écran (position relue : x,y,largeur,hauteur = %s)" % (t, _WM_WORDS[act], d.get("rect", "?")), title
        return False, "« %s » n'est pas à la bonne place : position relue %s (la fenêtre a peut-être une taille minimale que je ne peux pas réduire)" % (t, pos), title
    words = {"maximize": ("agrandie", "agrandir"), "minimize": ("réduite", "réduire"), "restore": ("restaurée à sa taille normale", "restaurer"), "focus": ("au premier plan", "mettre au premier plan")}[act]
    if ok:
        return True, "« %s » est %s (vérifié)" % (t, words[0]), title
    return False, "« %s » n'est pas %s : état relu « %s »" % (t, words[0], d.get("state", "?")), title


def _step_wm(s, ctx, state):
    name = s.get("app") or state.get("app") or ""
    if not name:
        return False, "je ne sais pas de quelle fenêtre il s'agit"
    ok, text, title = _wm_do(ctx, s["act"], name)
    if ok:
        state["app"] = name
    return ok, text


def _direct_run(ctx, cid, steps):
    """Exécute des gestes directs déjà compris (fenêtres, réglages), un par un, chacun relu ; s'arrête au premier qui n'est pas vérifié."""
    loud = [s for s in steps if s["kind"] == "set" and _set_needs_ok(s)]
    if loud:
        if len(steps) > 1:
            return "Je ne règle pas le volume à %s %% dans une suite de gestes sans ta confirmation : dis-le seul (« mets le volume à %s ») et je te demanderai « oui »." % (loud[0]["value"], loud[0]["value"])
        a = {"op": "set", "spec": dict(loud[0]), "window": "Réglages", "name": "volume", "type": "", "nth": 0, "text": "", "risky": False, "t": time.time(), "cid": cid}
        _PENDING[cid] = {"t": time.time(), "no": _MSGNO.get(cid, 0), "a": a}
        return describe_action(a)
    lines, state = [], {"app": _WM_LAST.get(cid, "")}
    for s in steps:
        if s["kind"] == "set":
            ok, text = _set_do(ctx, s, cid)
        else:
            if not s.get("app") and not state["app"]:
                return "Je ne sais pas de quelle fenêtre il s'agit : dis par exemple « mets le Bloc-notes à gauche »."
            ok, text = _step_wm(s, ctx, state)
            if ok:
                _WM_LAST[cid] = state["app"]
        lines.append(("✔ " if ok else "✘ ") + text[:1].upper() + text[1:] + ".")
        if not ok:
            lines.append("Je m'arrête là : rien d'autre n'a été modifié.")
            return "\n".join(lines)
    if len(steps) == 2 and all(s["kind"] == "wm" for s in steps) and {steps[0]["act"], steps[1]["act"]} == {"left", "right"}:
        lines.append("Les deux fenêtres sont côte à côte, position relue pour chacune.")
    return "\n".join(lines)


def _wm_chat(ctx, cid, message):
    """Une phrase seule « mets le Bloc-notes à gauche » / « mets X et Y côte à côte » : geste immédiat (rien n'est détruit, tout se défait), puis relecture de la position."""
    steps = parse_wm(message)
    if not steps:
        return None
    if steps[0]["act"] == "two":
        return "Dis-moi lesquelles : par exemple « mets le Bloc-notes et la Calculatrice côte à côte »."
    if any(s.get("guess") for s in steps):
        a = {"op": "chain", "steps": steps, "window": "Enchaînement", "name": "enchaînement", "type": "", "nth": 0, "text": "", "risky": False, "t": time.time()}
        _PENDING[cid] = {"t": time.time(), "no": _MSGNO.get(cid, 0), "a": a}
        return "J'ai entendu un mot incertain (« mêlée ») : je crois que tu as dit « mets-les ».\n" + _chain_plan_text(steps)
    return _direct_run(ctx, cid, steps)


_STEP_FN["wm"] = _step_wm


# ---------------------------------------------------------------------
# Réglages simples de Windows : volume, sourdine, mode sombre / clair, luminosité — chacun RELU après le geste
# ---------------------------------------------------------------------
SET_TIMEOUT = 25
_SET_HOOK = [None]               # tests : remplace l'appel à PowerShell (réglage, action, valeur)
SET_LOUD = 90                    # un volume réglé d'un coup à ce niveau ou plus demande d'abord un « oui »

SET_SCRIPT = r'''$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
function Out-Json($o) { $o | ConvertTo-Json -Compress -Depth 5 }
try {
  $what = [string]$env:JARVIS_SET_WHAT
  $act = [string]$env:JARVIS_SET_ACT
  $val = [string]$env:JARVIS_SET_VALUE
  if ($what -eq 'volume' -or $what -eq 'mute') {
    Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
[Guid("5CDF2C82-841E-4546-9722-0CF74078229A"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAudioEndpointVolume {
  int RegisterControlChangeNotify(IntPtr p);
  int UnregisterControlChangeNotify(IntPtr p);
  int GetChannelCount(out uint c);
  int SetMasterVolumeLevel(float l, ref Guid g);
  int SetMasterVolumeLevelScalar(float l, ref Guid g);
  int GetMasterVolumeLevel(out float l);
  int GetMasterVolumeLevelScalar(out float l);
  int SetChannelVolumeLevel(uint ch, float l, ref Guid g);
  int SetChannelVolumeLevelScalar(uint ch, float l, ref Guid g);
  int GetChannelVolumeLevel(uint ch, out float l);
  int GetChannelVolumeLevelScalar(uint ch, out float l);
  int SetMute([MarshalAs(UnmanagedType.Bool)] bool m, ref Guid g);
  int GetMute([MarshalAs(UnmanagedType.Bool)] out bool m);
}
[Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IMMDevice { int Activate(ref Guid id, int ctx, IntPtr p, out IAudioEndpointVolume v); }
[Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IMMDeviceEnumerator {
  int EnumAudioEndpoints(int f, int m, out IntPtr d);
  int GetDefaultAudioEndpoint(int f, int r, out IMMDevice d);
}
[ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")] class MMDeviceEnumeratorCom { }
public static class JvAudio {
  static IAudioEndpointVolume Ep() {
    IMMDeviceEnumerator e = (IMMDeviceEnumerator)(new MMDeviceEnumeratorCom());
    IMMDevice d;
    Marshal.ThrowExceptionForHR(e.GetDefaultAudioEndpoint(0, 1, out d));
    IAudioEndpointVolume v;
    Guid id = typeof(IAudioEndpointVolume).GUID;
    Marshal.ThrowExceptionForHR(d.Activate(ref id, 23, IntPtr.Zero, out v));
    return v;
  }
  public static int Get() { float l; Marshal.ThrowExceptionForHR(Ep().GetMasterVolumeLevelScalar(out l)); return (int)Math.Round(l * 100); }
  public static void Set(int p) { Guid g = Guid.Empty; Marshal.ThrowExceptionForHR(Ep().SetMasterVolumeLevelScalar(p / 100f, ref g)); }
  public static bool GetMute() { bool m; Marshal.ThrowExceptionForHR(Ep().GetMute(out m)); return m; }
  public static void SetMute(bool m) { Guid g = Guid.Empty; Marshal.ThrowExceptionForHR(Ep().SetMute(m, ref g)); }
}
"@
    $before = [JvAudio]::Get()
    $beforeMute = [JvAudio]::GetMute()
    if ($what -eq 'volume' -and $act -ne 'get') {
      $want = [int]$val
      if ($act -eq 'delta') { $want = $before + [int]$val }
      if ($want -lt 0) { $want = 0 }
      if ($want -gt 100) { $want = 100 }
      [JvAudio]::Set($want)
      Start-Sleep -Milliseconds 250
      $now = [JvAudio]::Get()
      Out-Json @{ ok = $true; what = 'volume'; before = $before; want = $want; value = $now; mute = [bool][JvAudio]::GetMute(); verified = ([Math]::Abs($now - $want) -le 2) }
      exit 0
    }
    if ($what -eq 'mute' -and $act -ne 'get') {
      $wantMute = ($val -eq '1')
      [JvAudio]::SetMute($wantMute)
      Start-Sleep -Milliseconds 250
      $nowMute = [bool][JvAudio]::GetMute()
      Out-Json @{ ok = $true; what = 'mute'; before = $before; value = $before; mute = $nowMute; was_mute = [bool]$beforeMute; verified = ($nowMute -eq $wantMute) }
      exit 0
    }
    Out-Json @{ ok = $true; what = $what; value = $before; mute = [bool]$beforeMute; verified = $true }
    exit 0
  }
  if ($what -eq 'theme') {
    $key = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Themes\Personalize'
    function Read-Theme {
      $a = (Get-ItemProperty -Path $key -Name AppsUseLightTheme -ErrorAction SilentlyContinue).AppsUseLightTheme
      $s = (Get-ItemProperty -Path $key -Name SystemUsesLightTheme -ErrorAction SilentlyContinue).SystemUsesLightTheme
      if ($a -eq 0 -and $s -eq 0) { return 'dark' }
      if ($a -eq 1 -and $s -eq 1) { return 'light' }
      if ($a -eq 0) { return 'apps_dark' }
      if ($a -eq 1) { return 'apps_light' }
      return 'unknown'
    }
    function Read-Shown {
      # couleur que Windows montre RÉELLEMENT aux applications (UISettings, lue par un objet neuf) : 'dark' / 'light' / '' si illisible
      try {
        [void][Windows.UI.ViewManagement.UISettings,Windows.UI.ViewManagement,ContentType=WindowsRuntime]
        $ui = New-Object Windows.UI.ViewManagement.UISettings
        $c = $ui.GetColorValue([Windows.UI.ViewManagement.UIColorType]::Background)
        if (([int]$c.R + [int]$c.G + [int]$c.B) -lt 384) { return 'dark' }
        return 'light'
      } catch { return '' }
    }
    function Wait-Shown($want) {
      $sh = ''
      for ($i = 0; $i -lt 8; $i++) {
        Start-Sleep -Milliseconds 250
        $sh = Read-Shown
        if ($sh -eq '' -or $sh -eq $want) { break }
      }
      return $sh
    }
    $before = Read-Theme
    $shown = ''
    $nudged = $false
    if ($act -eq 'set') {
      $v = 1
      if ($val -eq 'dark') { $v = 0 }
      if (-not (Test-Path $key)) { New-Item -Path $key -Force | Out-Null }
      Set-ItemProperty -Path $key -Name AppsUseLightTheme -Value $v -Type DWord
      Set-ItemProperty -Path $key -Name SystemUsesLightTheme -Value $v -Type DWord
      Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
public static class JvBroadcast {
  [DllImport("user32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
  public static extern IntPtr SendMessageTimeout(IntPtr h, uint m, UIntPtr w, string l, uint f, uint t, out UIntPtr r);
}
"@
      $res = [UIntPtr]::Zero
      try { [void][JvBroadcast]::SendMessageTimeout([IntPtr]0xFFFF, 0x1A, [UIntPtr]::Zero, 'ImmersiveColorSet', 2, 3000, [ref]$res) } catch {}
      $shown = Wait-Shown $val
      if ($shown -ne '' -and $shown -ne $val) {
        # Windows n'a pas encore pris le changement : on le lui signale une seconde fois (couleurs, puis éléments de thème), puis on attend encore
        $nudged = $true
        try { [void][JvBroadcast]::SendMessageTimeout([IntPtr]0xFFFF, 0x1A, [UIntPtr]::Zero, 'ImmersiveColorSet', 2, 3000, [ref]$res) } catch {}
        try { [void][JvBroadcast]::SendMessageTimeout([IntPtr]0xFFFF, 0x1A, [UIntPtr]::Zero, 'WindowsThemeElement', 2, 3000, [ref]$res) } catch {}
        $shown = Wait-Shown $val
      }
    }
    $now = Read-Theme
    $okv = $true
    if ($act -eq 'set') { $okv = ($now -eq $val) -and ($shown -eq '' -or $shown -eq $val) }
    $apps = (Get-ItemProperty -Path $key -Name AppsUseLightTheme -ErrorAction SilentlyContinue).AppsUseLightTheme
    $sys = (Get-ItemProperty -Path $key -Name SystemUsesLightTheme -ErrorAction SilentlyContinue).SystemUsesLightTheme
    Out-Json @{ ok = $true; what = 'theme'; before = $before; value = $now; shown = $shown; nudged = $nudged; reg_apps = $apps; reg_system = $sys; verified = $okv }
    exit 0
  }
  if ($what -eq 'brightness') {
    $m = Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $m) { Out-Json @{ ok = $false; error = 'Windows ne propose pas de réglage de luminosité pour cet écran (écran externe ou ordinateur de bureau) : utilise les boutons de l''écran.' }; exit 0 }
    $before = [int]$m.CurrentBrightness
    if ($act -eq 'get') { Out-Json @{ ok = $true; what = 'brightness'; value = $before; verified = $true }; exit 0 }
    $want = [int]$val
    if ($act -eq 'delta') { $want = $before + [int]$val }
    if ($want -lt 0) { $want = 0 }
    if ($want -gt 100) { $want = 100 }
    $meth = Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods | Select-Object -First 1
    [void](Invoke-CimMethod -InputObject $meth -MethodName WmiSetBrightness -Arguments @{ Timeout = [uint32]1; Brightness = [byte]$want })
    Start-Sleep -Milliseconds 800
    $m2 = Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness | Select-Object -First 1
    $now = [int]$m2.CurrentBrightness
    Out-Json @{ ok = $true; what = 'brightness'; before = $before; want = $want; value = $now; verified = ([Math]::Abs($now - $want) -le 6) }
    exit 0
  }
  Out-Json @{ ok = $false; error = ('Réglage inconnu : ' + $what) }
} catch {
  Out-Json @{ ok = $false; error = ($_.Exception.Message + ' @ ligne ' + $_.InvocationInfo.ScriptLineNumber) }
}
'''


# V0.8.0 : volume d'une SORTIE précise (casque, haut-parleurs) et volume PAR APPLICATION (mélangeur de Windows). Script SÉPARÉ du volume général : si cette partie ne
# fonctionnait pas sur un PC, « baisse le volume » ne serait pas touché. Rien n'est jamais annoncé sans relecture réelle.
SETX_SCRIPT = r'''$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
function Out-Json($o) { $o | ConvertTo-Json -Compress -Depth 6 }
try {
  $what = [string]$env:JARVIS_SET_WHAT
  $act = [string]$env:JARVIS_SET_ACT
  $val = [string]$env:JARVIS_SET_VALUE
  Add-Type -TypeDefinition @"
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Runtime.InteropServices;
[Guid("5CDF2C82-841E-4546-9722-0CF74078229A"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IJvEndpointVolume {
  int RegisterControlChangeNotify(IntPtr p);
  int UnregisterControlChangeNotify(IntPtr p);
  int GetChannelCount(out uint c);
  int SetMasterVolumeLevel(float l, ref Guid g);
  int SetMasterVolumeLevelScalar(float l, ref Guid g);
  int GetMasterVolumeLevel(out float l);
  int GetMasterVolumeLevelScalar(out float l);
  int SetChannelVolumeLevel(uint ch, float l, ref Guid g);
  int SetChannelVolumeLevelScalar(uint ch, float l, ref Guid g);
  int GetChannelVolumeLevel(uint ch, out float l);
  int GetChannelVolumeLevelScalar(uint ch, out float l);
  int SetMute([MarshalAs(UnmanagedType.Bool)] bool m, ref Guid g);
  int GetMute([MarshalAs(UnmanagedType.Bool)] out bool m);
}
[Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IJvDevice {
  int Activate(ref Guid id, int ctx, IntPtr p, [MarshalAs(UnmanagedType.IUnknown)] out object o);
  int OpenPropertyStore(int access, out IntPtr store);
  int GetId([MarshalAs(UnmanagedType.LPWStr)] out string id);
}
[Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IJvEnumerator {
  int EnumAudioEndpoints(int f, int m, out IntPtr d);
  int GetDefaultAudioEndpoint(int f, int r, out IJvDevice d);
  int GetDevice([MarshalAs(UnmanagedType.LPWStr)] string id, out IJvDevice d);
}
[ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")] class JvEnumeratorCom { }
[Guid("77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IJvSessionManager2 {
  int GetAudioSessionControl(IntPtr a, int b, out IntPtr c);
  int GetSimpleAudioVolume(IntPtr a, int b, out IntPtr c);
  int GetSessionEnumerator(out IJvSessionEnumerator e);
}
[Guid("E2F5BB11-0570-40CA-ACDD-3AA01277DEE8"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IJvSessionEnumerator {
  int GetCount(out int n);
  int GetSession(int i, out IJvSessionControl2 s);
}
[Guid("BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IJvSessionControl2 {
  int GetState(out int s);
  int GetDisplayName([MarshalAs(UnmanagedType.LPWStr)] out string n);
  int SetDisplayName([MarshalAs(UnmanagedType.LPWStr)] string n, ref Guid g);
  int GetIconPath([MarshalAs(UnmanagedType.LPWStr)] out string p);
  int SetIconPath([MarshalAs(UnmanagedType.LPWStr)] string p, ref Guid g);
  int GetGroupingParam(out Guid g);
  int SetGroupingParam(ref Guid g, ref Guid ctx);
  int RegisterAudioSessionNotification(IntPtr n);
  int UnregisterAudioSessionNotification(IntPtr n);
  int GetSessionIdentifier([MarshalAs(UnmanagedType.LPWStr)] out string id);
  int GetSessionInstanceIdentifier([MarshalAs(UnmanagedType.LPWStr)] out string id);
  int GetProcessId(out uint pid);
  [PreserveSig] int IsSystemSoundsSession();
  int SetDuckingPreference([MarshalAs(UnmanagedType.Bool)] bool opt);
}
[Guid("87CE5498-68D6-44E5-9215-6DA47EF883D8"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IJvSimpleVolume {
  int SetMasterVolume(float l, ref Guid g);
  int GetMasterVolume(out float l);
  int SetMute([MarshalAs(UnmanagedType.Bool)] bool m, ref Guid g);
  int GetMute([MarshalAs(UnmanagedType.Bool)] out bool m);
}
public class JvSess {
  public uint Pid; public string Name; public string Display; public int Volume; public bool Mute; public bool System;
}
public static class JvMix {
  static IJvDevice Dev(string id) {
    IJvEnumerator e = (IJvEnumerator)(new JvEnumeratorCom());
    IJvDevice d;
    if (String.IsNullOrEmpty(id)) { e.GetDefaultAudioEndpoint(0, 1, out d); }
    else { e.GetDevice(id, out d); }
    return d;
  }
  static T Act<T>(IJvDevice d, Guid iid) {
    object o;
    d.Activate(ref iid, 23, IntPtr.Zero, out o);
    return (T)o;
  }
  static IJvEndpointVolume Ep(string id) { return Act<IJvEndpointVolume>(Dev(id), typeof(IJvEndpointVolume).GUID); }
  public static string DefaultId() { string id; Dev("").GetId(out id); return id; }
  public static int GetVol(string id) { float l; Ep(id).GetMasterVolumeLevelScalar(out l); return (int)Math.Round(l * 100); }
  public static void SetVol(string id, int p) { Guid g = Guid.Empty; Ep(id).SetMasterVolumeLevelScalar(p / 100f, ref g); }
  public static bool GetMute(string id) { bool m; Ep(id).GetMute(out m); return m; }
  public static void SetMute(string id, bool m) { Guid g = Guid.Empty; Ep(id).SetMute(m, ref g); }
  static IJvSessionEnumerator SessEnum() {
    IJvSessionManager2 m = Act<IJvSessionManager2>(Dev(""), typeof(IJvSessionManager2).GUID);
    IJvSessionEnumerator se;
    m.GetSessionEnumerator(out se);
    return se;
  }
  public static JvSess[] Sessions() {
    IJvSessionEnumerator se = SessEnum();
    int n; se.GetCount(out n);
    List<JvSess> list = new List<JvSess>();
    for (int i = 0; i < n; i++) {
      IJvSessionControl2 c; se.GetSession(i, out c);
      JvSess s = new JvSess();
      uint pid; c.GetProcessId(out pid);
      s.Pid = pid;
      s.System = (c.IsSystemSoundsSession() == 0);
      s.Name = ""; s.Display = "";
      try { s.Name = Process.GetProcessById((int)pid).ProcessName; } catch (Exception) { }
      try { string dn; c.GetDisplayName(out dn); if (dn != null) { s.Display = dn; } } catch (Exception) { }
      IJvSimpleVolume sv = (IJvSimpleVolume)c;
      float l; sv.GetMasterVolume(out l); s.Volume = (int)Math.Round(l * 100);
      bool mu; sv.GetMute(out mu); s.Mute = mu;
      list.Add(s);
    }
    return list.ToArray();
  }
  public static void SetSession(uint pid, int vol, int mute) {
    IJvSessionEnumerator se = SessEnum();
    int n; se.GetCount(out n);
    for (int i = 0; i < n; i++) {
      IJvSessionControl2 c; se.GetSession(i, out c);
      uint p; c.GetProcessId(out p);
      if (p != pid) { continue; }
      IJvSimpleVolume sv = (IJvSimpleVolume)c;
      Guid g = Guid.Empty;
      if (vol >= 0) { sv.SetMasterVolume(vol / 100f, ref g); }
      if (mute >= 0) { sv.SetMute(mute == 1, ref g); }
    }
  }
}
"@
  function Read-Devices {
    $base = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Render'
    $def = [JvMix]::DefaultId()
    $out = @()
    foreach ($k in @(Get-ChildItem -Path $base -ErrorAction SilentlyContinue)) {
      $st = (Get-ItemProperty -Path $k.PSPath -Name DeviceState -ErrorAction SilentlyContinue).DeviceState
      if ($st -ne 1) { continue }
      $id = '{0.0.0.00000000}.' + $k.PSChildName
      $props = Get-ItemProperty -Path (Join-Path $k.PSPath 'Properties') -ErrorAction SilentlyContinue
      $desc = [string]$props.'{a45c254e-df1c-4efd-8020-67d146a850e0},2'
      $adapter = [string]$props.'{b3f8fa53-0004-438e-9003-51a46e139bfc},6'
      $name = $desc
      if ($adapter -ne '') { $name = $desc + ' (' + $adapter + ')' }
      try { $vol = [JvMix]::GetVol($id); $mu = [bool][JvMix]::GetMute($id) } catch { continue }
      $out += @{ id = $id; name = $name; is_default = ($id -ieq $def); volume = $vol; mute = $mu }
    }
    return $out
  }
  function Read-Sessions {
    $out = @()
    foreach ($s in [JvMix]::Sessions()) {
      $out += @{ pid = [int]$s.Pid; name = [string]$s.Name; display = [string]$s.Display; volume = [int]$s.Volume; mute = [bool]$s.Mute; system = [bool]$s.System }
    }
    return $out
  }
  if ($what -eq 'devices') { Out-Json @{ ok = $true; devices = @(Read-Devices) }; exit 0 }
  if ($what -eq 'apps') { Out-Json @{ ok = $true; sessions = @(Read-Sessions) }; exit 0 }
  if ($what -eq 'device') {
    $parts = $val -split '\|', 2
    $id = [string]$parts[0]
    if ($id -notmatch '^\{0\.0\.0\.00000000\}\.\{[0-9A-Fa-f-]{36}\}$') { Out-Json @{ ok = $false; error = 'Identifiant de sortie audio invalide.' }; exit 0 }
    $n = 0
    if ($parts.Count -gt 1 -and $parts[1] -ne '') { $n = [int]$parts[1] }
    $before = [JvMix]::GetVol($id)
    $beforeMute = [bool][JvMix]::GetMute($id)
    if ($act -eq 'set' -or $act -eq 'delta') {
      $want = $n
      if ($act -eq 'delta') { $want = $before + $n }
      if ($want -lt 0) { $want = 0 }
      if ($want -gt 100) { $want = 100 }
      [JvMix]::SetVol($id, $want)
      Start-Sleep -Milliseconds 250
      $now = [JvMix]::GetVol($id)
      Out-Json @{ ok = $true; before = $before; want = $want; value = $now; mute = [bool][JvMix]::GetMute($id); verified = ([Math]::Abs($now - $want) -le 2) }
      exit 0
    }
    if ($act -eq 'mute' -or $act -eq 'unmute') {
      $wantMute = ($act -eq 'mute')
      [JvMix]::SetMute($id, $wantMute)
      Start-Sleep -Milliseconds 250
      $nowMute = [bool][JvMix]::GetMute($id)
      Out-Json @{ ok = $true; before = $before; value = $before; mute = $nowMute; was_mute = $beforeMute; verified = ($nowMute -eq $wantMute) }
      exit 0
    }
    Out-Json @{ ok = $true; value = $before; mute = $beforeMute; verified = $true }
    exit 0
  }
  if ($what -eq 'app') {
    $parts = $val -split '\|', 2
    $pids = @()
    foreach ($p in ([string]$parts[0] -split ',')) { if ($p -match '^\d{1,9}$') { $pids += [uint32]$p } }
    if ($pids.Count -eq 0) { Out-Json @{ ok = $false; error = 'Aucune application désignée.' }; exit 0 }
    $n = 0
    if ($parts.Count -gt 1 -and $parts[1] -ne '') { $n = [int]$parts[1] }
    $beforeAll = @{}
    foreach ($s in [JvMix]::Sessions()) { $beforeAll[[int]$s.Pid] = $s }
    $res = @()
    $allOk = $true
    foreach ($p in $pids) {
      $b = $beforeAll[[int]$p]
      if ($null -eq $b) { continue }
      $want = [int]$b.Volume
      $wm = -1
      $vol = -1
      if ($act -eq 'set' -or $act -eq 'delta') {
        $want = $n
        if ($act -eq 'delta') { $want = [int]$b.Volume + $n }
        if ($want -lt 0) { $want = 0 }
        if ($want -gt 100) { $want = 100 }
        $vol = $want
      }
      if ($act -eq 'mute') { $wm = 1 }
      if ($act -eq 'unmute') { $wm = 0 }
      if ($vol -ge 0 -or $wm -ge 0) { [JvMix]::SetSession([uint32]$p, $vol, $wm) }
      $res += @{ pid = [int]$p; want = $want; want_mute = $wm; before = [int]$b.Volume; was_mute = [bool]$b.Mute }
    }
    Start-Sleep -Milliseconds 250
    $afterAll = @{}
    foreach ($s in [JvMix]::Sessions()) { $afterAll[[int]$s.Pid] = $s }
    foreach ($r in $res) {
      $a = $afterAll[[int]$r.pid]
      if ($null -eq $a) { $r.value = -1; $r.mute = $false; $r.verified = $false; $allOk = $false; continue }
      $r.value = [int]$a.Volume
      $r.mute = [bool]$a.Mute
      $ok = $true
      if ($act -eq 'set' -or $act -eq 'delta') { $ok = ([Math]::Abs($r.value - $r.want) -le 2) }
      if ($act -eq 'mute') { $ok = ($r.mute -eq $true) }
      if ($act -eq 'unmute') { $ok = ($r.mute -eq $false) }
      $r.verified = $ok
      if (-not $ok) { $allOk = $false }
    }
    Out-Json @{ ok = $true; results = @($res); verified = ($allOk -and $res.Count -gt 0) }
    exit 0
  }
  Out-Json @{ ok = $false; error = ('Réglage inconnu : ' + $what) }
} catch {
  Out-Json @{ ok = $false; error = ($_.Exception.Message + ' @ ligne ' + $_.InvocationInfo.ScriptLineNumber) }
}
'''
_SETX_WHAT = ("devices", "device", "apps", "app")


def _set_script_path(what="volume"):
    extended = what in _SETX_WHAT
    tmp = Path(tempfile.gettempdir()) / ("jarvis_setx.ps1" if extended else "jarvis_set.ps1")
    text = "﻿" + (SETX_SCRIPT if extended else SET_SCRIPT)
    try:
        if not tmp.exists() or tmp.read_text(encoding="utf-8") != text:
            tmp.write_text(text, encoding="utf-8")
    except OSError:
        tmp.write_text(text, encoding="utf-8")
    return tmp


def _run_set(what, act, value="", timeout=None):
    """Lance le script fixe des réglages ; renvoie le dictionnaire lu (déjà relu côté Windows). Lève UiaError avec le texte de l'échec."""
    if _SET_HOOK[0] is not None:
        return _SET_HOOK[0](what, act, str(value))
    if os.name != "nt":
        raise UiaError("Les réglages de Windows ne se pilotent que sous Windows.")
    if not _LOCK.acquire(timeout=3):
        raise UiaError("Une lecture de l'écran est déjà en cours : réessaie dans un instant.")
    try:
        _STOPPED[0] = False
        env = dict(os.environ, JARVIS_SET_WHAT=str(what), JARVIS_SET_ACT=str(act), JARVIS_SET_VALUE=str(value))
        cmd = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(_set_script_path(what))]
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            _PROC[0] = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, creationflags=flags)
            out_b, err_b = _PROC[0].communicate(timeout=timeout or SET_TIMEOUT)
            code = _PROC[0].returncode
        except subprocess.TimeoutExpired:
            _kill()
            raise UiaError("Windows n'a pas répondu en %d secondes : le réglage a été arrêté. Regarde l'écran." % (timeout or SET_TIMEOUT))
        except OSError as exc:
            raise UiaError("PowerShell est introuvable ou ne démarre pas : %s" % exc)
        finally:
            _PROC[0] = None
        if _STOPPED[0]:
            raise UiaError("Geste arrêté (arrêt d'urgence).")
        out = out_b.decode("utf-8", errors="replace")
        err = err_b.decode("utf-8", errors="replace").strip()
        line = next((l for l in reversed(out.splitlines()) if l.strip().startswith("{")), "")
        if not line:
            raise UiaError("PowerShell n'a rien renvoyé d'exploitable. Code %s. Sortie : %s | Erreurs : %s" % (code, out.strip()[:400], err[:400]))
        try:
            data = json.loads(line)
        except ValueError:
            raise UiaError("Réponse illisible de PowerShell : " + line[:300])
        if not data.get("ok"):
            raise UiaError(str(data.get("error") or "échec inconnu"))
        return data
    finally:
        _LOCK.release()


_SET_PRE = r"^(?:jarvis )?(?:(?:peux|pourrais|pouvez) (?:tu|vous) )?"
_SET_WHAT = r"(?P<w>volume|son|luminosite|lumiere|brillance)"
_SET_PCT = r"(?: ?(?:pour cent|pourcent|pourcents|percent))?"
_SET_TAIL = r"(?: s il te plait| s il vous plait| stp| svp)?$"
_SET_VERB_ABS = (r"(?:mets|met|mettre|mettez|regle|regles|regler|reglez|passe|passes|passer|passez|fixe|fixer|monte|montes|montez|baisse|baisses|baissez|basse|basses|bassez|"
                 r"remonte|remontes|descends|augmente|augmentes|augmenter|augmentez|diminue|diminues|diminuer|reduis|reduire|hausse|mets le a|ajuste|ajuster)")
_RE_SET_ABS = re.compile(_SET_PRE + r"(?:" + _SET_VERB_ABS + r" )?(?:le |la |l )?" + _SET_WHAT + r" (?:a|sur|au niveau|autour de)? ?(?P<v>\d{1,3})" + _SET_PCT + _SET_TAIL)
_RE_SET_WORD = re.compile(_SET_PRE + _SET_VERB_ABS + r" (?:le |la |l )?" + _SET_WHAT + r" (?:a|au|en|sur) (?P<m>la moitie|moitie|maximum|le maximum|max|fond|minimum|le minimum|min)" + _SET_TAIL)
_RE_SET_REL = re.compile(_SET_PRE + r"(?P<d>monte|monter|augmente|augmenter|remonte|remonter|hausse|baisse|baisser|basse|diminue|diminuer|reduis|reduire|descends|descendre)(?:s|z)? (?:(?P<m1>un peu|beaucoup|legerement|un petit peu|encore un peu|encore) )?(?:le |la |l )?" + _SET_WHAT + r"(?: (?P<m2>un peu|beaucoup|legerement|un petit peu|encore un peu|encore))?(?: de (?P<n>\d{1,2})" + _SET_PCT + r")?" + _SET_TAIL)
_RE_SET_LOUDER = re.compile(_SET_PRE + r"(?:(?:parle|mets le son|mets le volume) )?(?P<m>un peu |beaucoup )?(?P<d>plus fort|moins fort|plus doucement)" + _SET_TAIL)
_RE_SET_MUTE = re.compile(_SET_PRE + r"(?:(?:coupe|coupes|couper) (?:le )?(?:son|volume)|(?:mets|met|mettre|passe|passer) (?:le son |l ordinateur |windows |le pc |le volume )?en (?:sourdine|silence|muet)|(?:active|activer|mets|met) (?:la |le )?(?:sourdine|mode muet|muet)|mute|sourdine|silence)" + _SET_TAIL)
_RE_SET_UNMUTE = re.compile(_SET_PRE + r"(?:(?:remets|remettre|rends|rendre|retablis|retablir|reactive|reactiver|rallume|rallumer|restaure|restaurer|reviens a) (?:le )?(?:son|volume)|(?:desactive|desactiver|enleve|enlever|retire|retirer|arrete|arreter) (?:la |le )?(?:sourdine|mode muet|muet)|(?:sors|sortir) (?:le son |l ordinateur |windows )?de (?:la )?sourdine|unmute)" + _SET_TAIL)
_RE_SET_GET = re.compile(_SET_PRE + r"(?:quel est|quelle est|c est quoi|a combien (?:est|est regle|est regle e)|combien (?:fait|vaut)|donne moi|dis moi|lis moi|affiche moi|montre moi)(?: moi)? (?:le |la |l )?(?:niveau (?:du |de la |de l |sonore )?)?" + _SET_WHAT + r"(?: actuel(?:le)?)?(?: de windows| de l ordinateur| du pc)?" + _SET_TAIL)
# V0.7.5 : « claire », « passes », « remets », « repasse », « pose » (dictée), « windows en clair »… (le modèle de langage n'a plus à deviner)
_TH_LIGHT = r"clair(?:e|s|es)?|blanc(?:he|s|hes)?|lumineu(?:x|se|ses)|light"
_TH_DARK = r"sombres?|noir(?:e|s|es)?|dark|fonce(?:e|s|es)?"
_TH_ADJ = r"(?:" + _TH_DARK + "|" + _TH_LIGHT + ")"
_TH_VERB = (r"(?:active|actives|activer|activez|mets|met|mettre|mettez|metz|pose|poses|passe|passes|passer|passez|repasse|repasses|repasser|repassez|"
            r"remets|remet|remettre|remettez|bascule|bascules|basculer|basculez|rebascule|change|changes|changer|changez|selectionne|selectionner|"
            r"applique|appliquer|choisis|choisir|reviens|revenir|retourne|retourner)")
_TH_OBJ = r"(?:windows(?: 11| 10| onze| dix)? |le pc |l ordinateur |l ecran |l affichage |tout )?"
_TH_ON = r"(?: (?:de |sur |dans |pour )?(?:windows(?: 11| 10)?|le pc|l ordinateur))?"
_RE_SET_THEME = re.compile(_SET_PRE + r"(?:" + _TH_VERB + " " + _TH_OBJ + r"(?:en |le |au |sur le |sur |a |vers le |vers )?(?:mode|theme) (?P<t>" + _TH_ADJ + r")" + _TH_ON +
                           r"|" + _TH_VERB + r" (?:windows(?: 11| 10)?|le pc|l ordinateur) (?:en|au) (?:mode |theme )?(?P<t3>" + _TH_ADJ + r")"
                           r"|(?:desactive|desactives|desactiver|desactivez|enleve|enleves|enlever|retire|retires|retirer|arrete|arretes|arreter|quitte|quittes|quitter|sors|sortir) (?:le |du |de )?(?:mode|theme) (?P<u>" + _TH_ADJ + r")" + _TH_ON +
                           r"|(?:(?:windows|le pc|l ordinateur) (?:en |au )?)?(?:mode|theme) (?P<t2>" + _TH_ADJ + r")" + _TH_ON + r")" + _SET_TAIL)
_SET_NAMES = {"volume": "volume", "son": "volume", "luminosite": "brightness", "lumiere": "brightness", "brillance": "brightness"}


# V0.8.0 : « le volume DE WINDOWS / DE MON CASQUE / DE SPOTIFY à 30 % ». Windows = le volume général (comme avant) ; casque, haut-parleurs = une SORTIE audio précise ;
# tout autre nom = une APPLICATION du mélangeur de volume. La précision est retirée de la phrase puis le cœur habituel (parse_set_core) comprend le reste.
_TGT_VALUE_WORDS = r"(?:fond|maximum|le maximum|max|minimum|le minimum|min|la moitie|moitie)"
_RE_TGT = re.compile(r"\b(?P<w>volume|son)(?P<t> (?:de|du|des|d|pour|dans|sur|a) (?:(?:mon|ma|mes|le|la|les|l|un|une) )?(?!" + _TGT_VALUE_WORDS + r"\b)(?P<n>[a-z][a-z0-9 ]{1,35}?))"
                     r"(?=(?: (?:a|au|sur|en|de|autour de|d environ))? \d{1,3}(?: |$)| (?:a|au|en|sur) " + _TGT_VALUE_WORDS + r"\b| un peu\b| beaucoup\b| legerement\b| encore\b| s il\b| stp\b| svp\b|$)")
_RE_TGT_TAIL = re.compile(r" (?:de |sur |dans |pour )?(?:windows(?: 1[01]| onze| dix)?|le pc|l ordinateur|mon ordinateur|mon pc)(?= s il| stp| svp|$)")
_TGT_WINDOWS = re.compile(r"^(?:windows(?: 1[01]| onze| dix)?|(?:le |mon |l )?(?:pc|ordinateur|ordi)|(?:le )?systeme|general|principal|master|global)$")
_TGT_DEVICE = re.compile(r"^(?:casque|micro casque|headset|headphones?|ecouteurs?|oreillettes?|haut parleurs?|enceintes?|speakers?|barre de son|sortie(?: audio)?|carte son|peripherique(?: audio| de sortie)?)\b")
_TGT_KNOWN_APPS = re.compile(r"^(?:google chrome|chrome|firefox|edge|microsoft edge|brave|opera|spotify|vlc|discord|teams|zoom|obs|steam|youtube|netflix|twitch|skype|whatsapp|telegram|deezer|itunes|media player)$")


# V0.9.x : « À quel volume est réglé mon casque ? », « Mon casque est réglé à combien ? » = une QUESTION sur le volume : on interroge Windows (jamais une réponse de mémoire)
_RE_VOL_ASK = re.compile(r"^(?:jarvis )?(?:dis moi )?(?:"
                         r"(?:a quel (?:volume|niveau(?: sonore)?)|a combien) (?:est|etait|se trouve) (?:regle(?:e)? )?(?:(?:le )?(?:volume|son) (?:de |du |des |d )?)?(?P<na>[a-z][a-z0-9 ]{0,35}?)"
                         r"|(?P<nb>(?:mon |ma |mes |le |la |les |l )?[a-z][a-z0-9 ]{1,35}?) est (?:regle(?:e)? )?a (?:quel (?:volume|niveau)|combien)"
                         r")(?: actuellement| en ce moment| maintenant)?(?: s il te plait| stp| svp)?$")


def parse_set(message):
    """{"what": volume|brightness|theme, "mode": abs|delta|mute|unmute|get|dark|light, "value": entier, "target": {"kind": "device"|"app", "name": …} (facultatif)} ou None."""
    f = _fold(message)
    if not f or len(f) > 120:
        return None
    ask = _RE_VOL_ASK.match(f)
    if ask:
        n = (ask.group("na") or ask.group("nb") or "").strip()
        bare = re.sub(r"^(?:mon |ma |le |la |l )", "", n)
        f = "quel est le volume" if (not n or re.fullmatch(r"(?:le |la |l )?(?:volume|son)", n) or _TGT_WINDOWS.match(bare)) else "quel est le volume de " + n
    target = None
    m = _RE_TGT.search(f)
    if m:
        name = m.group("n").strip()
        rest = (f[:m.start("t")] + f[m.end("t"):]).strip()
        if _TGT_WINDOWS.match(name):
            f = rest
        elif _TGT_DEVICE.match(name):
            f, target = rest, {"kind": "device", "name": name}
        else:
            f, target = rest, {"kind": "app", "name": name}
    else:
        f = _RE_TGT_TAIL.sub("", f, count=1).strip()
    got = parse_set_core(f)
    if got is None or target is None:
        return got
    if got["what"] != "volume" or (got["mode"] == "get" and target["kind"] == "app" and not _TGT_KNOWN_APPS.match(target["name"])):
        return None                                 # « quel est le volume de ventes » n'est pas une question sur une application
    return dict(got, target=target)


def parse_set_core(message):
    f = _fold(message)
    if not f or len(f) > 120:
        return None
    m = _RE_SET_THEME.match(f)
    if m:
        t = m.group("t") or m.group("t2") or m.group("t3") or m.group("u")
        dark = re.match(r"(?:sombre|noir|dark|fonce)", t) is not None
        if m.group("u"):
            dark = not dark                                  # « désactive le mode sombre » = clair ; « quitte le mode clair » = sombre
        return {"what": "theme", "mode": "dark" if dark else "light", "value": 0}
    m = _RE_SET_MUTE.match(f)
    if m:
        return {"what": "volume", "mode": "mute", "value": 0}
    m = _RE_SET_UNMUTE.match(f)
    if m:
        return {"what": "volume", "mode": "unmute", "value": 0}
    m = _RE_SET_GET.match(f)
    if m:
        return {"what": _SET_NAMES[m.group("w")], "mode": "get", "value": 0}
    m = _RE_SET_ABS.match(f)
    if m:
        v = int(m.group("v"))
        if v > 100:
            return None
        return {"what": _SET_NAMES[m.group("w")], "mode": "abs", "value": v}
    m = _RE_SET_WORD.match(f)
    if m:
        word = m.group("m")
        v = 50 if "moitie" in word else 100 if word in ("maximum", "le maximum", "max", "fond") else 0
        return {"what": _SET_NAMES[m.group("w")], "mode": "abs", "value": v}
    m = _RE_SET_REL.match(f)
    if m:
        up = m.group("d")[:3] in ("mon", "aug", "rem", "hau")
        mod = m.group("m1") or m.group("m2") or ""
        step = int(m.group("n")) if m.group("n") else 25 if "beaucoup" in mod else 5 if mod else 10
        if step < 1:
            return None
        return {"what": _SET_NAMES[m.group("w")], "mode": "delta", "value": step if up else -step}
    m = _RE_SET_LOUDER.match(f)
    if m:
        step = 25 if (m.group("m") or "").strip() == "beaucoup" else 5 if m.group("m") else 10
        return {"what": "volume", "mode": "delta", "value": step if m.group("d") == "plus fort" else -step}
    return None


_SET_LABEL = {"volume": "le volume", "brightness": "la luminosité", "theme": "le mode d'affichage"}


def _set_label_of(s):
    """« le volume », ou « le volume du casque » / « le volume de Spotify » quand une cible est désignée."""
    t = s.get("target")
    if not t:
        return _SET_LABEL.get(s.get("what"), "le réglage")
    if t["kind"] == "app":
        return "le volume de %s" % _nice(t["name"])
    f = t["name"]
    if re.match(r"^casque\b", f):
        return "le volume du casque"
    if re.match(r"^micro casque\b", f):
        return "le volume du micro-casque"
    if re.match(r"^(?:ecouteurs?|oreillettes?)\b", f):
        return "le volume des " + f
    if re.match(r"^haut parleurs?\b|^enceintes?\b", f):
        return "le volume des " + f.replace("haut parleur", "haut-parleur")
    return "le volume de la sortie « %s »" % f


_THEME_WORD = {"dark": "sombre", "light": "clair", "apps_dark": "sombre pour les applications seulement", "apps_light": "clair pour les applications seulement", "unknown": "inconnu"}


_DEV_KEYS = ((r"casque|micro casque|headset|headphones?|ecouteurs?|oreillettes?", r"casque|headset|headphone|ecouteur|oreillette|airpods|buds"),
             (r"haut parleurs?|enceintes?|speakers?|barre de son", r"haut parleur|speaker|enceinte|soundbar|barre de son"))
_APP_ALIASES = {"chrome": r"chrome", "google chrome": r"chrome", "edge": r"msedge|edge", "microsoft edge": r"msedge|edge", "firefox": r"firefox", "brave": r"brave", "opera": r"opera",
                "youtube": r"chrome|msedge|firefox|brave|opera", "netflix": r"chrome|msedge|firefox|brave|opera", "twitch": r"chrome|msedge|firefox|brave|opera",
                "teams": r"teams|ms teams", "zoom": r"zoom", "obs": r"obs", "discord": r"discord", "spotify": r"spotify", "vlc": r"vlc", "steam": r"steam",
                "media player": r"wmplayer|mediaplayer|microsoft media player|video ui"}


def _dev_pick(devs, name):
    """Sorties audio actives qui correspondent au nom dit (« casque », « haut-parleurs », ou un nom de matériel)."""
    f = _fold(name)
    for kw_in, kw_dev in _DEV_KEYS:
        if re.match(r"(?:%s)\b" % kw_in, f):
            return [d for d in devs if re.search(kw_dev, _fold(d.get("name")))]
    if re.match(r"^(?:sortie|carte son|peripherique)", f):
        return [d for d in devs if d.get("is_default")]
    return [d for d in devs if f and f in _fold(d.get("name"))]


def _app_pick(sessions, name):
    """Flux audio du mélangeur qui correspondent au nom dit : par nom de programme (« chrome », « spotify ») ou par nom affiché ; plusieurs flux du même programme sont tous réglés."""
    f = _fold(name)
    rx = _APP_ALIASES.get(f)
    out = []
    for x in sessions:
        proc, disp = _fold(x.get("name")), _fold(x.get("display"))
        if x.get("system"):
            continue
        if (rx and re.search(rx, proc)) or (f and (f in proc or (disp and f in disp) or (len(proc) >= 3 and proc in f.split()))):
            out.append(x)
    return out


def _seen_apps(sessions):
    seen = []
    for x in sessions:
        n = str(x.get("name") or "").strip()
        if n and not x.get("system") and n.lower() not in [y.lower() for y in seen]:
            seen.append(n)
    return seen


def _set_target_do(ctx, s, cid=None):
    """Volume d'une sortie précise (casque…) ou d'une application : on LISTE ce que Windows montre, on choisit, on règle, on RELIT. Jamais de confirmation sans relecture."""
    t, mode, v = s["target"], s["mode"], int(s.get("value") or 0)
    act = {"abs": "set", "delta": "delta", "get": "get", "mute": "mute", "unmute": "unmute"}[mode]
    label = _set_label_of(s)
    try:
        if t["kind"] == "device":
            devs = [d for d in _as_list(_run_set("devices", "list").get("devices")) if isinstance(d, dict)]
            hit = _dev_pick(devs, t["name"])
            if not hit:
                names = " ; ".join(_short(str(d.get("name")), 45) for d in devs) or "aucune"
                return False, "je ne vois aucune sortie audio qui ressemble à « %s » (sorties actives : %s). Rien n'a été modifié" % (t["name"], names)
            dev = next((d for d in hit if d.get("is_default")), hit[0])
            also = "" if len(hit) == 1 else " (autres sorties du même genre : %s)" % " ; ".join(_short(str(d.get("name")), 40) for d in hit if d is not dev)
            where = "« %s »%s%s" % (_short(str(dev.get("name")), 50), "" if dev.get("is_default") else " — ce n'est PAS la sortie utilisée par Windows en ce moment", also)
            d = _run_set("device", act, "%s|%d" % (dev["id"], v))
            ok = bool(d.get("verified"))
            _set_log(ctx, "volume sortie", ok)
            if mode == "get":
                return True, "%s est à %s %%%s — %s" % (label, d.get("value"), " (sourdine active)" if d.get("mute") else "", where)
            if mode in ("mute", "unmute"):
                if ok:
                    return True, "%s : %s (relu) — %s" % (label, "sourdine active" if mode == "mute" else "sourdine désactivée", where)
                return False, "la sourdine de cette sortie n'a pas changé comme demandé — %s" % where
            if ok:
                try:
                    if d.get("before") is not None and int(d.get("before")) != int(d.get("value")):
                        before = int(d.get("before"))
                        _set_note(ctx, cid, "réglage de %s (%s %% → %s %%)" % (label, before, d.get("value")),
                                  lambda: _set_undo_target(ctx, {"what": "volume", "mode": "abs", "value": before, "target": t}))
                except (TypeError, ValueError):
                    pass
                if mode == "abs" or d.get("before") is None:
                    return True, "%s réglé à %s %% (relu : %s %%) — %s" % (label, v, d.get("value"), where)
                return True, "%s : %s %% → %s %% (relu) — %s" % (label, d.get("before"), d.get("value"), where)
            return False, "j'ai demandé %s %% mais Windows indique %s %% pour cette sortie : regarde l'écran — %s" % (d.get("want", v), d.get("value"), where)
        sessions = [x for x in _as_list(_run_set("apps", "list").get("sessions")) if isinstance(x, dict)]
        hit = _app_pick(sessions, t["name"])
        if not hit:
            seen = _seen_apps(sessions)
            if t["kind"] == "app":                                           # un nom de matériel dit sans « casque » (« hyperx ») : on regarde aussi les sorties
                devs = [d for d in _as_list(_run_set("devices", "list").get("devices")) if isinstance(d, dict)]
                if _dev_pick(devs, t["name"]):
                    return _set_target_do(ctx, dict(s, target={"kind": "device", "name": t["name"]}), cid)
            return False, ("je ne trouve aucune application « %s » dans le mélangeur de volume de Windows (applications qui ont du son en ce moment : %s). "
                           "Dis par exemple « baisse le volume de %s ». Rien n'a été modifié") % (_nice(t["name"]), ", ".join(seen) if seen else "aucune", seen[0] if seen else "Spotify")
        pids = ",".join(str(int(x["pid"])) for x in hit)
        names = ", ".join(sorted({str(x.get("name")) for x in hit}))
        if mode == "get":
            return True, "%s est à %s %% (%s%s)" % (label, hit[0].get("volume"), names, ", sourdine active" if hit[0].get("mute") else "")
        d = _run_set("app", act, "%s|%d" % (pids, v))
        res = [r for r in _as_list(d.get("results")) if isinstance(r, dict)]
        ok = bool(d.get("verified")) and bool(res)
        _set_log(ctx, "volume application", ok)
        flux = "" if len(res) <= 1 else " (%d flux audio de %s)" % (len(res), names)
        if mode in ("mute", "unmute"):
            if ok:
                return True, "le son de %s : %s (relu)%s" % (names, "coupé" if mode == "mute" else "rétabli", flux)
            return False, "la sourdine de %s n'a pas changé comme demandé (Windows indique : %s)" % (names, ", ".join("active" if r.get("mute") else "désactivée" for r in res) or "rien lu")
        if ok:
            try:
                before = int(res[0].get("before"))
                if before != int(res[0].get("value")):
                    _set_note(ctx, cid, "réglage de %s (%s %% → %s %%)" % (label, before, res[0].get("value")),
                              lambda: _set_undo_target(ctx, {"what": "volume", "mode": "abs", "value": before, "target": t}))
            except (TypeError, ValueError):
                pass
            if mode == "abs":
                return True, "%s réglé à %s %% (relu : %s %%)%s" % (label, v, res[0].get("value"), flux)
            return True, "%s : %s %% → %s %% (relu)%s" % (label, res[0].get("before"), res[0].get("value"), flux)
        return False, "j'ai demandé %s %% mais Windows indique %s %% pour %s : regarde l'écran" % (res[0].get("want", v) if res else v, res[0].get("value") if res else "?", names)
    except UiaError as exc:
        return False, str(exc)


def _set_undo_target(ctx, spec):
    ok, text = _set_do(ctx, spec, None)
    return ok, text[:1].upper() + text[1:] + "."


def _set_log(ctx, what, ok):
    try:
        ctx.garde_log("écran:réglage", what, 1, "vérifié" if ok else "NON vérifié")
    except Exception:
        pass


def _set_note(ctx, cid, label, undo):
    """Dépose le réglage dans la pile d'annulations de la conversation (cœur 8.64) : « annule le dernier réglage » le défait. Sans effet si le cœur est plus ancien."""
    fn = getattr(ctx, "note_undo", None)
    if cid is None or not callable(fn):
        return
    try:
        fn(cid, label, undo, "reglage")
    except Exception:
        pass


def _set_undo_fn(ctx, what, before):
    """Ce qu'il faut faire pour remettre le réglage comme avant ; renvoie (ok, texte) — relu comme le réglage lui-même."""
    def undo():
        if what == "theme":
            ok, text = _set_do(ctx, {"what": "theme", "mode": "dark" if before == "dark" else "light", "value": 0}, None)
        elif what == "mute":
            ok, text = _set_do(ctx, {"what": "volume", "mode": "mute" if before else "unmute", "value": 0}, None)
        else:
            ok, text = _set_do(ctx, {"what": what, "mode": "abs", "value": int(before)}, None)
        return ok, text[:1].upper() + text[1:] + "."
    return undo


def _set_do(ctx, s, cid=None):
    """Applique UN réglage, relit la valeur réelle. Renvoie (ok, texte). ok = le réglage est fait ET relu. cid : la conversation (pour « annule le dernier réglage »)."""
    what, mode, v = s["what"], s["mode"], int(s.get("value") or 0)
    if s.get("target"):
        return _set_target_do(ctx, s, cid)
    try:
        if what == "theme":
            d = _run_set("theme", "set", "dark" if mode == "dark" else "light")
            ok = bool(d.get("verified"))
            _set_log(ctx, "mode", ok)
            got = _THEME_WORD.get(str(d.get("value")), str(d.get("value")))
            want = "sombre" if mode == "dark" else "clair"
            shown = str(d.get("shown") or "")
            shown_w = _THEME_WORD.get(shown, shown)
            if ok:
                if str(d.get("before")) in ("dark", "light") and str(d.get("before")) != str(d.get("value")):
                    _set_note(ctx, cid, "passage de Windows en mode %s" % want, _set_undo_fn(ctx, "theme", str(d.get("before"))))
                if shown:
                    return True, "mode %s activé (relu dans les réglages de Windows : %s ; couleur réellement affichée par Windows : %s). Les applications déjà ouvertes changent parfois seulement après un instant, ou après leur relance" % (want, got, shown_w)
                return True, "mode %s activé (relu dans les réglages de Windows : %s ; je n'ai pas pu lire la couleur réellement affichée : regarde l'écran). Les applications déjà ouvertes changent parfois seulement après un instant, ou après leur relance" % (want, got)
            if shown and str(d.get("value")) == ("dark" if mode == "dark" else "light"):
                return False, "NON appliqué : j'ai écrit le mode %s dans les réglages de Windows (relu : %s) mais Windows continue d'afficher « %s »%s. Un thème ou un autre programme impose peut-être ce mode : regarde Paramètres > Personnalisation > Couleurs (valeurs lues : applications=%s, système=%s)" % (want, got, shown_w, " (même après un second signal)" if d.get("nudged") else "", d.get("reg_apps", "?"), d.get("reg_system", "?"))
            return False, "j'ai demandé le mode %s mais Windows indique « %s » : regarde l'écran (valeurs lues : applications=%s, système=%s)" % (want, got, d.get("reg_apps", "?"), d.get("reg_system", "?"))
        if what == "volume" and mode in ("mute", "unmute"):
            d = _run_set("mute", "set", "1" if mode == "mute" else "0")
            ok = bool(d.get("verified"))
            _set_log(ctx, "sourdine", ok)
            if ok and d.get("was_mute") is not None and bool(d.get("was_mute")) != (mode == "mute"):
                _set_note(ctx, cid, "sourdine " + ("activée" if mode == "mute" else "désactivée"), _set_undo_fn(ctx, "mute", bool(d.get("was_mute"))))
            if ok and mode == "mute":
                return True, "son coupé (relu : sourdine active ; volume gardé à %s %%)" % d.get("value", "?")
            if ok:
                return True, "son rétabli (relu : sourdine désactivée ; volume à %s %%)" % d.get("value", "?")
            return False, "la sourdine n'a pas changé comme demandé (Windows indique : %s)" % ("active" if d.get("mute") else "désactivée")
        if mode == "get":
            d = _run_set(what if what != "volume" else "volume", "get")
            val = d.get("value")
            extra = " (sourdine active)" if (what == "volume" and d.get("mute")) else ""
            return True, "%s est à %s %%%s" % (_SET_LABEL[what], val, extra)
        if mode == "abs":
            d = _run_set(what, "set", v)
        else:
            d = _run_set(what, "delta", v)
        ok = bool(d.get("verified"))
        _set_log(ctx, "volume" if what == "volume" else "luminosité", ok)
        label = _SET_LABEL[what]
        if ok:
            try:
                if d.get("before") is not None and int(d.get("before")) != int(d.get("value")):
                    _set_note(ctx, cid, "réglage de %s (%s %% → %s %%)" % (label, d.get("before"), d.get("value")), _set_undo_fn(ctx, what, int(d.get("before"))))
            except (TypeError, ValueError):
                pass
            if mode == "abs" or d.get("before") is None:
                return True, "%s réglé à %s %% (relu : %s %%)" % (label, v, d.get("value")) if what == "volume" else "%s réglée à %s %% (relu : %s %%)" % (label, v, d.get("value"))
            note = ""
            if int(d.get("want", d.get("value"))) != int(d.get("before", 0)) + v:
                note = " (limite atteinte)"
            return True, "%s : %s %% → %s %% (relu)%s" % (label, d.get("before"), d.get("value"), note)
        return False, "j'ai demandé %s %% mais Windows indique %s %% pour %s : regarde l'écran" % (d.get("want", v), d.get("value"), label)
    except UiaError as exc:
        return False, str(exc)


def _set_needs_ok(s):
    return s.get("what") == "volume" and s.get("mode") == "abs" and int(s.get("value") or 0) >= SET_LOUD


def _step_set(s, ctx, state):
    if _set_needs_ok(s):
        return False, "je ne règle pas le volume à %s %% dans un enchaînement sans ta confirmation : dis-le seul (« mets le volume à %s ») et je te demanderai « oui »" % (s["value"], s["value"])
    return _set_do(ctx, s, state.get("cid"))


def _set_describe(s):
    what, mode, v = s["what"], s["mode"], int(s.get("value") or 0)
    if what == "theme":
        return "Passer Windows en mode %s" % ("sombre" if mode == "dark" else "clair")
    if mode == "mute":
        return "Couper le son (sourdine)" if not s.get("target") else "Couper le son : %s" % _set_label_of(s).replace("le volume", "").strip()
    if mode == "unmute":
        return "Rétablir le son (fin de la sourdine)" if not s.get("target") else "Rétablir le son : %s" % _set_label_of(s).replace("le volume", "").strip()
    label = _set_label_of(s)
    if mode == "get":
        return "Lire %s" % label
    if mode == "abs":
        return "Régler %s à %d %%" % (label, v)
    return "%s %s de %d %%" % ("Monter" if v > 0 else "Baisser", label, abs(v))


# V0.8.1 : phrase de volume MAL DICTÉE (« Malvolume à 80 % », « Mais le volume est à 80 % » pour « Mets le volume à 80 % ») : le verbe n'est pas compris mais
# « volume » + une valeur le sont. Jamais de geste direct : Jarvis dit ce qu'il a compris et attend un « oui » (au lieu de passer par le modèle de langue, 7 à 8 s,
# qui ne peut rien régler). Phrases longues, questions et valeurs hors 0-100 : non touchées.
_RE_SET_FUZZY = re.compile(r"^(?:jarvis )?(?:[a-z]+ ){0,3}?(?:le |la |l )?[a-z]{0,8}volume (?:est )?(?:a|sur|au niveau|autour de|au) ?(?P<v>\d{1,3})" + _SET_PCT + _SET_TAIL)
_FUZZY_NOT = re.compile(r"\b(?:quel|quelle|combien|pourquoi|comment|est ce que|deja|etait|ai|as|a mis|avait)\b")


def parse_set_fuzzy(message):
    """{"what": "volume", "mode": "abs", "value": n, "fuzzy": texte} si la phrase ressemble à un réglage de volume mal dicté, sinon None."""
    f = _fold(message)
    if not f or len(f) > 60 or parse_set(message) is not None or _FUZZY_NOT.search(f):
        return None
    m = _RE_SET_FUZZY.match(f)
    if not m:
        return None
    v = int(m.group("v"))
    if v > 100:
        return None
    return {"what": "volume", "mode": "abs", "value": v, "fuzzy": str(message).strip()[:80]}


def _set_chat(ctx, cid, message):
    """Une phrase seule « baisse le volume », « mets Windows en mode sombre » : geste immédiat (tout se défait), valeur relue. Seul un volume réglé d'un coup très haut demande « oui »."""
    s = parse_set(message)
    if not s:
        fz = parse_set_fuzzy(message)
        if fz is None:
            return None
        if os.name != "nt" and _SET_HOOK[0] is None:
            return "Les réglages de Windows nécessitent Windows."
        a = {"op": "set", "spec": fz, "window": "Réglages", "name": "volume", "type": "", "nth": 0, "text": "", "risky": False, "t": time.time(), "cid": cid}
        _PENDING[cid] = {"t": time.time(), "no": _MSGNO.get(cid, 0), "a": a}
        return describe_action(a)
    if os.name != "nt" and _SET_HOOK[0] is None:
        return "Les réglages de Windows nécessitent Windows."
    return _direct_run(ctx, cid, [dict(s, kind="set")])



_STEP_FN["set"] = _step_set


# ---------------------------------------------------------------------
# Barre des tâches : lire les icônes (applications, zone de notification) et en actionner une avec « oui » (sans souris : commande « Invoquer »)
# ---------------------------------------------------------------------
TB_TIMEOUT = 30
_TB_HOOK = [None]                # tests : remplace l'appel à PowerShell (mode, nom)

TB_SCRIPT = r'''$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
function Out-Json($o) { $o | ConvertTo-Json -Compress -Depth 6 }
try {
  $mode = [string]$env:JARVIS_TB_MODE
  $want = [string]$env:JARVIS_TB_NAME
  Add-Type -AssemblyName UIAutomationClient
  Add-Type -AssemblyName UIAutomationTypes
  Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
using System.Text;
public static class JvTb {
  [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern IntPtr FindWindow(string c, string t);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetWindowText(IntPtr h, StringBuilder sb, int n);
  public static string Fg() { StringBuilder sb = new StringBuilder(256); GetWindowText(GetForegroundWindow(), sb, 256); return sb.ToString(); }
}
"@
  $AE = [System.Windows.Automation.AutomationElement]
  $walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
  $roots = @()
  $h = [JvTb]::FindWindow('Shell_TrayWnd', $null)
  if ($h -eq [IntPtr]::Zero) { Out-Json @{ ok = $false; error = 'La barre des tâches est introuvable.' }; exit 0 }
  $roots += ,@($h, 'tb')
  foreach ($cls in @('NotifyIconOverflowWindow', 'TopLevelWindowForOverflowXamlIsland')) {
    $o = [JvTb]::FindWindow($cls, $null)
    if ($o -ne [IntPtr]::Zero -and [JvTb]::IsWindowVisible($o)) { $roots += ,@($o, 'overflow') }
  }
  $rows = New-Object System.Collections.ArrayList
  foreach ($r in $roots) {
    $root = $AE::FromHandle([IntPtr]$r[0])
    $all = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
    $n = 0
    foreach ($el in $all) {
      $n++
      if ($n -gt 400 -or $rows.Count -ge 150) { break }
      try {
        $c = $el.Current
        $type = [string]$c.ControlType.ProgrammaticName
        if ($type -notmatch 'Button|ListItem|MenuItem|TabItem|CheckBox') { continue }
        if (-not $c.Name) { continue }
        $chain = @()
        $p = $el
        for ($i = 0; $i -lt 4; $i++) {
          try { $p = $walker.GetParent($p) } catch { break }
          if ($p -eq $null) { break }
          $pc = $p.Current
          $chain += ([string]$pc.ClassName + '|' + [string]$pc.AutomationId + '|' + [string]$pc.Name)
        }
        $own = [string]$c.ClassName + '|' + [string]$c.AutomationId
        $hint = ($own + ' ' + ($chain -join ' ')).ToLower()
        $group = 'systeme'
        if ($r[1] -eq 'overflow') { $group = 'cachees' }
        elseif ($hint -match 'systemtray|trayicon|notifyicon|trainnotify|traynotify|syspager|notification|notifications|zone de notification') { $group = 'zone' }
        elseif ($hint -match 'tasklist|taskbar\.tasklist|mstasklist|appid:') { $group = 'apps' }
        $rc = $c.BoundingRectangle
        [void]$rows.Add(@{ name = [string]$c.Name; id = [string]$c.AutomationId; cls = [string]$c.ClassName; type = $type.Replace('ControlType.', ''); group = $group; x = [int]$rc.X; y = [int]$rc.Y; w = [int]$rc.Width; h = [int]$rc.Height; off = [bool]$c.IsOffscreen; enabled = [bool]$c.IsEnabled; chain = ($chain -join ' > ') })
      } catch { }
    }
  }
  if ($mode -eq 'list') { Out-Json @{ ok = $true; items = @($rows); fg = [JvTb]::Fg() }; exit 0 }
  if ($mode -eq 'act') {
    $hit = $null
    foreach ($row in $rows) { if ($row.name -ceq $want) { $hit = $row; break } }
    if ($hit -eq $null) { Out-Json @{ ok = $false; error = ('Je ne retrouve plus « ' + $want + ' » dans la barre des tâches.') }; exit 0 }
    $target = $null
    foreach ($r in $roots) {
      $root = $AE::FromHandle([IntPtr]$r[0])
      $all = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
      foreach ($el in $all) { try { if ($el.Current.Name -ceq $want -and [string]$el.Current.AutomationId -ceq $hit.id -and [string]$el.Current.ClassName -ceq $hit.cls) { $target = $el; break } } catch { } }
      if ($target -ne $null) { break }
    }
    if ($target -eq $null) { Out-Json @{ ok = $false; error = ('Je ne retrouve plus « ' + $want + ' » dans la barre des tâches.') }; exit 0 }
    $fgBefore = [JvTb]::Fg()
    $pat = $null
    if (-not $target.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$pat)) {
      Out-Json @{ ok = $false; error = ('« ' + $want + ' » ne se laisse pas actionner sans la souris (pas de commande « Invoquer ») : je n''y touche pas.') }; exit 0
    }
    $pat.Invoke()
    Start-Sleep -Milliseconds 1300
    $fgAfter = [JvTb]::Fg()
    Out-Json @{ ok = $true; how = 'invoke'; fg_before = $fgBefore; fg_after = $fgAfter; changed = ($fgBefore -cne $fgAfter) }
    exit 0
  }
  Out-Json @{ ok = $false; error = ('Mode inconnu : ' + $mode) }
} catch {
  Out-Json @{ ok = $false; error = ($_.Exception.Message + ' @ ligne ' + $_.InvocationInfo.ScriptLineNumber) }
}
'''


def _tb_script_path():
    tmp = Path(tempfile.gettempdir()) / "jarvis_tb.ps1"
    text = "﻿" + TB_SCRIPT
    try:
        if not tmp.exists() or tmp.read_text(encoding="utf-8") != text:
            tmp.write_text(text, encoding="utf-8")
    except OSError:
        tmp.write_text(text, encoding="utf-8")
    return tmp


def _run_tb(mode, name="", timeout=None):
    """Lance le script fixe de la barre des tâches (UI Automation sur la fenêtre Shell_TrayWnd uniquement). Lève UiaError avec le texte de l'échec."""
    if _TB_HOOK[0] is not None:
        return _TB_HOOK[0](mode, name)
    if os.name != "nt":
        raise UiaError("La barre des tâches ne se pilote que sous Windows.")
    if not _LOCK.acquire(timeout=3):
        raise UiaError("Une lecture de l'écran est déjà en cours : réessaie dans un instant.")
    try:
        _STOPPED[0] = False
        env = dict(os.environ, JARVIS_TB_MODE=str(mode), JARVIS_TB_NAME=str(name or ""))
        cmd = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(_tb_script_path())]
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            _PROC[0] = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, creationflags=flags)
            out_b, err_b = _PROC[0].communicate(timeout=timeout or TB_TIMEOUT)
            code = _PROC[0].returncode
        except subprocess.TimeoutExpired:
            _kill()
            raise UiaError("La barre des tâches n'a pas répondu en %d secondes : la lecture a été arrêtée." % (timeout or TB_TIMEOUT))
        except OSError as exc:
            raise UiaError("PowerShell est introuvable ou ne démarre pas : %s" % exc)
        finally:
            _PROC[0] = None
        if _STOPPED[0]:
            raise UiaError("Geste arrêté (arrêt d'urgence).")
        out = out_b.decode("utf-8", errors="replace")
        err = err_b.decode("utf-8", errors="replace").strip()
        line = next((l for l in reversed(out.splitlines()) if l.strip().startswith("{")), "")
        if not line:
            raise UiaError("PowerShell n'a rien renvoyé d'exploitable. Code %s. Sortie : %s | Erreurs : %s" % (code, out.strip()[:400], err[:400]))
        try:
            data = json.loads(line)
        except ValueError:
            raise UiaError("Réponse illisible de PowerShell : " + line[:300])
        if not data.get("ok"):
            raise UiaError(str(data.get("error") or "échec inconnu"))
        return data
    finally:
        _LOCK.release()


_TB_WORDS = r"(?:barre des taches|zone de notification|zone de notifications|icones? cachees?|icones? de notification|systray|zone systeme)"
_RE_TB_DIAG = re.compile(r"\bdiagnosti(?:c|ques?) (?:de |d )?(?:la |l )?(?:barre des taches|zone de notification|zone systeme)\b")
_RE_TB_CLICK = re.compile(_WM_PRE + r"(?:clique|cliquer|clic|appuie|appuyer|ouvre|ouvrir|lance|lancer|active|activer|selectionne|selectionner|va|passe)\s+(?:sur\s+)?(?:(?:l|le|la|les)\s+)?(?:icone |bouton |appli |application |logiciel |programme )?(?:(?:de|du|d|des)\s+)?(?P<n>.+?)\s+(?:dans|sur|depuis|de|via|par)\s+(?:la |le |les |l )?(?P<z>barre des taches|zone de notification|zone de notifications|icones? cachees?|icones? de notification|systray|zone systeme)" + _WM_TAIL)
_RE_TB_LIST = re.compile(r"\b(?:quel|quels|quelle|quelles|que|qu|liste|lis|lit|montre|affiche|decris|donne|dis|vois|voit)\b")
_TB_NOT = re.compile(r"\b(?:clique|cliquer|clic|appuie|appuyer|ouvre|ouvrir|lance|lancer|active|activer|ferme|fermer|epingle|epingler|desepingle|supprime|masque|cache|cacher)\b")
_TB_RISKY = re.compile(_RISKY.pattern + r"|eteind|arret|redemarr|veille|hibern|deconnect|verrouill|shut ?down|restart|sign ?out|log ?off|power|alimentation|session", re.I)
_TB_GROUP_NAMES = {"apps": "Applications de la barre des tâches", "systeme": "Boutons système", "zone": "Zone de notification", "cachees": "Icônes cachées"}


def parse_tb(message):
    """{"op": list|click|diag, "zone": apps|zone|cachees|"", "name": nom} ou None."""
    f = _fold(message)
    if not f or len(f) > 200 or not re.search(_TB_WORDS, f):
        return None
    if _RE_TB_DIAG.search(f):
        return {"op": "diag", "zone": "", "name": ""}
    m = _RE_TB_CLICK.match(f)
    if m:
        name = _ch_app(m.group("n"))
        if not name or len(name) < 2 or len(name.split()) > 5 or re.search(r"\b(?:et|puis|ensuite)\b", name):
            return None
        z = m.group("z")
        return {"op": "click", "zone": "zone" if ("notification" in z or "systray" in z or "systeme" in z) else "cachees" if "cachee" in z else "", "name": name}
    if _TB_NOT.search(f):
        return None
    if _RE_TB_LIST.search(f):
        z = "cachees" if re.search(r"icones? cachees?", f) else "zone" if re.search(r"notification|systray|zone systeme", f) else "apps"
        return {"op": "list", "zone": z, "name": ""}
    return None


def _tb_items(zone_filter=""):
    d = _run_tb("list")
    items = [i for i in _as_list(d.get("items")) if isinstance(i, dict) and str(i.get("name") or "").strip()]
    vis = [i for i in items if not i.get("off")]
    if zone_filter:
        vis = [i for i in vis if i.get("group") == zone_filter]
    return vis, items, str(d.get("fg") or "")


def _tb_list(ctx, zone):
    try:
        items, allitems, fg = _tb_items()
    except UiaError as exc:
        return "Je n'ai pas pu lire la barre des tâches : %s\n(Dis « diagnostic de la barre des tâches » pour un test complet.)" % exc
    groups = {}
    for i in items:
        groups.setdefault(i.get("group") or "systeme", []).append(i["name"])
    order = {"apps": ["apps", "systeme"], "zone": ["zone"], "cachees": ["cachees"]}.get(zone, ["apps", "systeme", "zone", "cachees"])
    lines = []
    for g in order:
        names = []
        for n in groups.get(g, []):
            if n not in names:
                names.append(n)
        if names:
            lines.append("%s (%d) : %s" % (_TB_GROUP_NAMES[g], len(names), " ; ".join(_short(n, 40) for n in names[:30])))
    try:
        ctx.garde_log("voir", "barre des tâches", 0, "%d éléments" % len(items))
    except Exception:
        pass
    if not lines:
        if zone == "cachees":
            return "Je ne vois pas d'icônes cachées : la liste n'est pas ouverte. Dis « clique sur Afficher les icônes cachées dans la barre des tâches », puis redemande."
        return "Je ne lis aucune icône dans cette partie de la barre des tâches. Dis « diagnostic de la barre des tâches » : je te montre tout ce que je lis."
    return "\n".join(lines) + "\nJe n'ai rien cliqué. Pour en actionner une : « clique sur Chrome dans la barre des tâches » (je te demande « oui » d'abord)."


def _tb_diag(ctx):
    try:
        items, allitems, fg = _tb_items()
    except UiaError as exc:
        return "Diagnostic de la barre des tâches : ÉCHEC — %s" % exc
    lines = ["Diagnostic de la barre des tâches (%d éléments lus) :" % len(allitems)]
    for i in allitems[:60]:
        lines.append("- [%s] « %s » — type %s, id « %s », classe « %s », x=%s w=%s%s" % (i.get("group"), _short(str(i.get("name")), 40), i.get("type"), _short(str(i.get("id")), 40), _short(str(i.get("cls")), 40), i.get("x"), i.get("w"), " (hors écran)" if i.get("off") else ""))
    lines.append("Rien n'a été cliqué. Envoie-moi ce texte si le rangement par zones est faux.")
    return "\n".join(lines)


def _tb_prepare(ctx, cid, zone_hint, name):
    try:
        items, allitems, fg = _tb_items()
    except UiaError as exc:
        return "Je n'ai rien fait : %s" % exc
    pool = [i for i in items if (not zone_hint or i.get("group") == zone_hint)]
    cands = _candidates([dict(i, type="Button") for i in pool], name, ("Button",))
    names = []
    for c in cands:
        if c["name"] not in [x["name"] for x in names]:
            names.append(c)
    if not names:
        avail = []
        for i in pool:
            if i["name"] not in avail:
                avail.append(i["name"])
        return "Je ne trouve pas « %s » dans %s. %s" % (_short(name, 40), "la barre des tâches" if not zone_hint else _TB_GROUP_NAMES.get(zone_hint, "cette zone").lower(),
                                                           ("Je lis : " + " ; ".join(_short(n, 30) for n in avail[:12]) + ".") if avail else "Je n'y lis aucune icône (dis « diagnostic de la barre des tâches »).")
    if len(names) > 1:
        return "Plusieurs boutons correspondent à « %s » : %s. Dis-moi lequel, avec son nom complet." % (_short(name, 40), " ; ".join(_short(c["name"], 40) for c in names[:8]))
    c = names[0]
    if not c.get("enabled", True):
        return "« %s » est grisé : je n'y touche pas." % _short(c["name"], 40)
    a = {"op": "tb_click", "window": "Barre des tâches", "name": c["name"], "type": "Button", "nth": 0, "text": "", "risky": bool(_TB_RISKY.search(_fold(c["name"]))), "t": time.time(), "zone": c.get("group", "")}
    _PENDING[cid] = {"t": time.time(), "no": _MSGNO.get(cid, 0), "a": a}
    return describe_action(a)


def _tb_click(a, ctx):
    try:
        d = _run_tb("act", a["name"])
    except UiaError as exc:
        return "Je n'ai PAS pu le faire : %s" % exc
    ok = bool(d.get("changed"))
    try:
        ctx.garde_log("écran:barre des tâches", "clic", 2, "vérifié" if ok else "NON vérifié")
    except Exception:
        pass
    before, after = str(d.get("fg_before") or "aucune"), str(d.get("fg_after") or "aucune")
    if ok:
        return "✔ J'ai actionné « %s » (commande « Invoquer », sans souris). Vérifié : la fenêtre au premier plan est passée de « %s » à « %s »." % (_short(a["name"], 40), _short(before, 40), _short(after, 40))
    return "✘ J'ai actionné « %s » (commande « Invoquer »), mais la fenêtre au premier plan n'a pas changé (« %s ») : l'application était peut-être déjà devant, ou le clic n'a rien déclenché. Non confirmé : regarde l'écran." % (_short(a["name"], 40), _short(after, 40))


def _tb_chat(ctx, cid, message):
    p = parse_tb(message)
    if not p:
        return None
    if p["op"] == "diag":
        return _tb_diag(ctx)
    if p["op"] == "list":
        return _tb_list(ctx, p["zone"])
    return _tb_prepare(ctx, cid, p["zone"], p["name"])


_R_VALUES = re.compile(r"\bavec (?:les )?(?:valeurs|contenus?|textes?)\b")


def chat(ctx, conversation_id, message):
    reply = _confirm(ctx, conversation_id, message)
    if reply is not None:
        return reply
    f = _fold(message)
    waited = _wait_chat(ctx, message) if len(f) <= 160 else None
    if waited is not None:
        return waited
    ch = _chain_chat(ctx, conversation_id, message) if len(f) <= 400 else None
    if ch is not None:
        return ch
    ws = _ws_chat(ctx, conversation_id, message) if len(f) <= 300 else None
    if ws is not None:
        return ws
    wm = _wm_chat(ctx, conversation_id, message) if len(f) <= 200 else None
    if wm is not None:
        return wm
    st = _set_chat(ctx, conversation_id, message) if len(f) <= 120 else None
    if st is not None:
        return st
    tb = _tb_chat(ctx, conversation_id, message) if len(f) <= 200 else None
    if tb is not None:
        return tb
    act = parse_action(message) if len(f) <= 450 else None
    if act and act[0] == "type" and re.match(r"^recherche\b.*\bwindows\b|^windows\b.*\brecherche\b", act[1]) and not act[3]:
        return _WIN_SEARCH_MSG
    if act:
        try:
            a = build_action(*[act[0], act[1], act[2], act[3]])
        except UiaError as exc:
            return "Je n'ai rien fait : %s" % exc
        _PENDING[conversation_id] = {"t": time.time(), "no": _MSGNO.get(conversation_id, 0), "a": a}
        return describe_action(a)
    if len(f) > 160 or not re.search(_R_VOIR, f):
        return None
    if re.search(r"\bdiagnosti(?:c|ques?) (?:de |d )?(?:l.?)?ecran\b", f):
        return _diagnostic(ctx)
    values = bool(_R_VALUES.search(f))
    target = _decide_target(message)
    try:
        view = see_window(target, values)
    except UiaError as exc:
        return "Je n'ai pas pu lire l'écran : %s\n(Dis « diagnostic de l'écran » pour un test complet.)" % exc
    text = describe(view, values)
    try:
        ctx.garde_log("voir", view.get("window", {}).get("title", ""), 0, "%d éléments" % len(view.get("items") or []))
    except Exception:
        pass
    return text + "\nJe n'ai rien cliqué ni modifié ; rien n'est enregistré. Dis « avec les valeurs » pour lire aussi le contenu des champs (jamais les mots de passe)."


def _diagnostic(ctx):
    lines = ["Diagnostic de la lecture d'écran :"]
    if os.name != "nt":
        return lines[0] + "\n• Ce module ne fonctionne que sous Windows."
    t0 = time.time()
    try:
        wins = list_windows()
        lines.append("• Lecture des fenêtres : OK, %d fenêtres nommées en %.1f s." % (len(wins), time.time() - t0))
        shown = [w for w in wins if not w["offscreen"]][:8]
        lines.append("• Fenêtres visibles : " + " ; ".join("%s (%s)" % (_short(w["title"], 40), w["process"] or "?") for w in shown))
    except UiaError as exc:
        return lines[0] + "\n• ÉCHEC de la lecture des fenêtres : %s" % exc
    t1 = time.time()
    try:
        view = see_window("")
        lines.append("• Lecture d'une fenêtre : OK, %d éléments en %.1f s (fenêtre « %s »)." % (len(view["items"]), time.time() - t1, _short(view["window"].get("title", "?"), 50)))
    except UiaError as exc:
        lines.append("• ÉCHEC de la lecture détaillée : %s" % exc)
    return "\n".join(lines)


def init(ctx):
    _CTX[0] = ctx


def busy():
    return _PROC[0] is not None or bool(_CHAIN_RUN)


def handle(method, sub, query, body, ctx):
    _CTX[0] = ctx
    try:
        if method == "GET" and sub == "/status":
            return 200, {"windows": os.name == "nt", "version": MODULE["version"]}, None
        if method == "GET" and sub == "/windows":
            return 200, {"windows": list_windows()}, None
        if method == "POST" and sub == "/voir":
            data = json.loads(body.decode("utf-8") or "{}") if body else {}
            values = bool(data.get("values"))
            view = see_window(str(data.get("title") or "")[:120], values)
            try:
                ctx.garde_log("voir", view.get("window", {}).get("title", ""), 0, "%d éléments" % len(view.get("items") or []))
            except Exception:
                pass
            return 200, {"text": describe(view, values), "window": view["window"], "count": len(view["items"]), "truncated": view["truncated"]}, None
        return 404, {"error": "Route inconnue."}, None
    except UiaError as exc:
        return 500, {"error": str(exc)}, None
    except (ValueError, UnicodeDecodeError):
        return 400, {"error": "Requête invalide."}, None


def body_html():
    return r"""
<div style="display:grid;gap:10px">
  <div class="muted" style="font-size:13px">Jarvis lit la structure réelle des fenêtres (boutons, champs, onglets…) : lecture seule, rien n'est cliqué, rien n'est enregistré.
  Les mots de passe ne sont jamais lus ; le contenu des champs seulement si tu coches la case.</div>
  <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
    <input id="ecTitle" placeholder="Nom de la fenêtre (vide = la fenêtre active, hors Jarvis)" style="flex:1;min-width:220px">
    <label style="font-size:13px"><input id="ecVals" type="checkbox"> avec le contenu des champs</label>
  </div>
  <div style="display:flex;gap:8px;flex-wrap:wrap">
    <button id="ecSee" class="btn" type="button">Regarder dans 5 s</button>
    <button id="ecNow" class="btn" type="button">Regarder tout de suite</button>
    <button id="ecList" class="btn" type="button">Lister les fenêtres</button>
  </div>
  <pre id="ecOut" style="white-space:pre-wrap;margin:0;padding:10px;border:1px solid var(--line);border-radius:10px;min-height:120px;font-size:13px">Passe sur la fenêtre à regarder pendant le compte à rebours, ou écris son nom ci-dessus.</pre>
</div>
"""


def script_js():
    return r"""
(function(){
const BASE='/api/mod/ecran';
const $=id=>document.getElementById(id);
function say(t){$('ecOut').textContent=t}
async function api(path,opt){const r=await fetch(BASE+path,opt);let d={};try{d=await r.json()}catch(e){}if(!r.ok)throw new Error(d.error||('Erreur '+r.status));return d}
async function see(){say('Lecture en cours…');try{const d=await api('/voir',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({title:$('ecTitle').value.trim(),values:$('ecVals').checked})});say(d.text)}catch(e){say('Échec : '+e.message)}}
async function listWin(){say('Lecture…');try{const d=await api('/windows');say(d.windows.map(w=>(w.offscreen?'· ':'● ')+w.title+' ('+(w.process||'?')+')').join('\n')||'Aucune fenêtre.')}catch(e){say('Échec : '+e.message)}}
let timer=0;
function later(){let n=5;clearInterval(timer);say('Regarde dans '+n+' s… passe sur la fenêtre à lire.');timer=setInterval(()=>{n--;if(n<=0){clearInterval(timer);see()}else say('Regarde dans '+n+' s…')},1000)}
window.JarvisModules=window.JarvisModules||{};
window.JarvisModules.ecran={onOpen:function(){if(!$('ecSee').dataset.ok){$('ecSee').dataset.ok='1';$('ecSee').onclick=later;$('ecNow').onclick=see;$('ecList').onclick=listWin}}};
})();
"""


def self_test():
    """Sans Windows : la logique de description doit être saine."""
    view = {"window": {"title": "Sans titre - Bloc-notes", "process": "notepad"}, "truncated": False, "items": [
        {"type": "Button", "name": "Enregistrer", "enabled": True}, {"type": "Button", "name": "Fermer", "enabled": False},
        {"type": "Edit", "name": "Zone de texte", "enabled": True, "value": "secret"}, {"type": "Edit", "name": "Mot de passe", "enabled": True, "password": True, "value": "abc"},
        {"type": "CheckBox", "name": "Retour automatique", "enabled": True, "toggle": "On"}, {"type": "TabItem", "name": "Accueil", "enabled": True, "selected": True}]}
    t = describe(view)
    assert "2 boutons" in t and "Fermer (grisé)" in t and "coché" in t and "actif" in t and "secret" not in t and "abc" not in t, t
    t2 = describe(view, values=True)
    assert "« secret »" in t2 and "abc" not in t2 and "mot de passe, contenu jamais lu" in t2, t2
    assert "aucun élément lisible" in describe({"window": {"title": "Jeu"}, "items": []})
    assert _decide_target("décris la fenêtre Bloc-notes") == "bloc notes" and _decide_target("que vois-tu à l'écran ?") == "" and _decide_target("que vois-tu dans Fusion 360 avec les valeurs") == "fusion 360"
    assert chat(None, 1, "Bonjour comment vas-tu") is None
    assert parse_ws("Tape dans la barre de recherche Windows. Documents.") == {"op": "type", "text": "Documents"} and parse_ws("tape bonjour dans le bloc-notes") is None
    assert parse_ws("Ferme la recherche Windows") == {"op": "close"} and parse_ws("Écris bonjour") is None
    assert parse_chain("Ouvre la Calculatrice et calcule 12 fois 7")[-1]["expected"] == "84" and parse_chain("Bonjour") is None
    assert parse_wm("Mets le Bloc-notes à gauche")[0]["act"] == "left" and parse_wm("Mets le dossier démo à gauche") is None and parse_wm("Agrandis le Bloc-notes") is None
    assert parse_set("Baisse le volume") == {"what": "volume", "mode": "delta", "value": -10} and parse_set("Quel est le volume de ventes") is None and parse_set("Mets le volume à 150") is None
    assert parse_set("Baisse le volume de Windows à 30 %") == {"what": "volume", "mode": "abs", "value": 30} and parse_set("basse le volume à 20 %")["value"] == 20
    assert parse_set("Mets le volume de mon casque à 50")["target"] == {"kind": "device", "name": "casque"} and parse_set("Coupe le son de Spotify")["target"]["kind"] == "app"
    assert parse_tb("Clique sur Chrome dans la barre des tâches")["op"] == "click" and parse_tb("Bonjour") is None
    assert _set_needs_ok({"what": "volume", "mode": "abs", "value": 95}) and not _set_needs_ok({"what": "volume", "mode": "abs", "value": 50})
    assert parse_set_fuzzy("Malvolume à 80%")["value"] == 80 and parse_set_fuzzy("Mais le volume est à 80%")["value"] == 80 and parse_set_fuzzy("Mets le volume à 40%") is None
    assert parse_set_fuzzy("Quel est le volume à 80") is None and parse_set_fuzzy("Mal volume à 150%") is None
    _fr = parse_chain("Ouvre le Bloc-notes et la calculatrice, mets-les côte à côte et mets-les au premier plan")
    assert [x.get("act") for x in _fr if x["kind"] == "wm"] == ["left", "right", "focus", "focus"], _fr
    assert parse_chain("Mets le Bloc-notes au premier plan") is None
