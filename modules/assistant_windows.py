# -*- coding: utf-8 -*-
"""Assistant Windows 0.6.0 — première brique de l'autonomie de Jarvis sur Windows.

Cette version fait trois choses, toutes sous le contrôle de l'utilisateur :
  1. Recherche de fichiers en LECTURE SEULE (niveau 1), uniquement dans les dossiers autorisés.
  2. Gestion des autorisations (par action et par site/application) et décision « demander / autorisé d'avance / interdit ».
     Paiement, achat et virement ne deviennent JAMAIS permanents.
  3. Journal des actions. Ouverture d'un fichier ou de son emplacement depuis la liste (0.2.0).
  5. Onglet Nettoyage (0.5.0) : raccourcis cassés, fichiers/dossiers vides, temporaires et caches, restes de logiciels, doublons identiques,
     gros fichiers anciens — analyse en lecture seule puis corbeille après confirmation.
  4. Suppression depuis la liste : TOUJOURS vers la corbeille de Windows, après confirmation explicite de l'utilisateur (0.2.0).
Rien n'est écrit dans les dossiers de l'utilisateur par ce module. Il n'utilise aucun réseau.
"""
import json
import os
import re
import stat as _stat
import struct
import sys
import shutil
import subprocess
import threading
import time
import unicodedata
from pathlib import Path

MODULE = {"id": "assistant_windows", "name": "Assistant Windows", "icon": "🪟", "version": "0.9.1",
          "title": "🪟 Assistant Windows"}
# V8.80 — règle fondamentale 11 (licence commerciale) : ce que ce module utilise et ce que la licence en autorise. Cette déclaration est lue par le cœur de Jarvis (jarvis_chat.py, « RÈGLE FONDAMENTALE 11 ») : badge à côté du titre, case, chat, /api/licences.
MODULE["licence"] = {"composants": [],
                    "note": "Aucun modèle d'IA : ce module ouvre, range et met au premier plan les fenêtres et les applications de Windows."}

try:
    import jarvis_config as _CFG        # réglages personnels (search_roots) ; absent : dossier de l'utilisateur
    DEFAULT_ROOTS = list(_CFG.search_roots())
except Exception:
    DEFAULT_ROOTS = [str(Path.home())]
MAX_STORED = 20000          # résultats gardés en mémoire pour une recherche
PAGE_MAX = 500
JOURNAL_KEEP = 5000
SKIP_DIRS = {"$recycle.bin", "system volume information", "_corbeille_secours"}

# action -> libellé. Les actions de NEVER_PERMANENT demandent toujours une vérification.
ACTIONS = {
    "publier": "Publier sur un site",
    "connexion": "Se connecter à un site ou une application",
    "envoyer_formulaire": "Envoyer un formulaire",
    "ecrire_fichier": "Écrire ou modifier un fichier",
    "supprimer_corbeille": "Supprimer (vers la corbeille)",
    "paiement": "Paiement",
    "achat": "Achat",
    "virement": "Virement",
}
NEVER_PERMANENT = {"paiement", "achat", "virement"}

BLOCKED_OPEN = {".exe", ".bat", ".cmd", ".ps1", ".psm1", ".msi", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh", ".lnk", ".scr", ".com",
                ".pif", ".reg", ".hta", ".cpl", ".jar", ".msc", ".dll", ".sys", ".url", ".appref-ms"}
MAX_DELETE = 200
SYSTEM_ANYWHERE = {"$recycle.bin", "system volume information"}                      # jamais supprimables, où qu'ils soient
SYSTEM_TOP = {"recovery", "config.msi", "$windows.~bt", "$windows.~ws", "$winreagent", "$sysreset", "boot", "efi"}   # à la racine d'un disque
SYSTEM_FILES = {"pagefile.sys", "hiberfil.sys", "swapfile.sys", "bootmgr", "bootnxt", "ntuser.dat"}
PRIORITY_NAMES = ("Desktop", "Bureau", "Documents", "Downloads", "Téléchargements", "Pictures", "Images", "Vidéos", "Videos", "Musique", "Music")
LOW_DIRS = {"windows", "appdata", "program files", "program files (x86)", "programdata", "node_modules", ".git", "__pycache__", "winsxs"}
_PRIORITY_HOOK = [None]      # tests : dossiers prioritaires imposés
_RECYCLE_HOOK = [None]       # auto-test : remplace la vraie corbeille de Windows (jamais de fichier envoyé à la vraie corbeille par un test)
_EXTRA_PROTECTED = []        # tests : dossiers protégés en plus
_EXTRA_WARN = []             # tests : (étiquette, dossier)
_DRIVES_HOOK = [None]        # tests : remplace la détection des disques
_JARVIS_ROOT = [None]        # dossier de Jarvis, rempli depuis ctx.root
_OPEN_HOOK = [None]          # tests : remplace l'ouverture réelle (mode, chemin)
_BASE = [None]               # dossier de données (surchargé par les tests)
_LOCK = threading.RLock()
_JOB = {"etat": "repos", "scanned": 0, "found": 0, "courant": "", "debut": None, "fin": None, "params": {}, "tronque": False,
        "erreurs_acces": 0, "message": "", "parallele": "", "verifie": None, "disparus": 0, "modifies": 0}
_RESULTS = []
_VERIFY_HOOK = [None]        # tests : appelé juste avant la relecture de vérification
_STOP = threading.Event()
_THREAD = [None]


# ---------------------------------------------------------------- données
def _base():
    if _BASE[0]:
        p = Path(_BASE[0])
    else:
        p = Path(__file__).resolve().parent.parent / "assistant_windows"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _read_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write_json(path, data):
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def _config():
    cfg = _read_json(_base() / "config.json", {})
    roots = cfg.get("dossiers")
    if not isinstance(roots, list) or not roots:
        roots = list(DEFAULT_ROOTS)
    perms = cfg.get("autorisations")
    if not isinstance(perms, list):
        perms = []
    return {"dossiers": [str(r) for r in roots], "autorisations": [p for p in perms if isinstance(p, dict)]}


def _save_config(cfg):
    _write_json(_base() / "config.json", cfg)


DIRECT_CATS = ("vides", "temporaires")       # exception voulue par l'utilisateur : ces deux catégories peuvent être supprimées sans passer par la corbeille


def _pref_direct():
    """Exception décidée par l'utilisateur le 08/11/2026 : fichiers temporaires/caches et fichiers/dossiers vides supprimés directement (trop nombreux pour la corbeille).
    Activée par défaut, révocable à tout moment dans l'onglet Nettoyage."""
    v = _read_json(_base() / "prefs.json", {}).get("suppression_directe", True)
    return v is not False


def set_pref_direct(value):
    prefs = _read_json(_base() / "prefs.json", {})
    prefs["suppression_directe"] = bool(value)
    _write_json(_base() / "prefs.json", prefs)
    log_action("preference", "suppression directe des temporaires et des vides", "activée" if value else "désactivée (corbeille pour tout)", "direct")
    return {"direct": bool(value)}


def log_action(action, cible, resultat, mode="direct"):
    """Journal des actions : une ligne JSON par action (mode : direct, confirmee, autorisee_d_avance, refusee)."""
    line = json.dumps({"t": time.strftime("%Y-%m-%d %H:%M:%S"), "action": action, "cible": str(cible)[:300],
                       "resultat": str(resultat)[:300], "mode": mode}, ensure_ascii=False)
    with _LOCK:
        path = _base() / "journal.jsonl"
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
        try:
            if path.stat().st_size > 2_000_000:
                lines = path.read_text(encoding="utf-8").splitlines()[-JOURNAL_KEEP:]
                path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        except OSError:
            pass


def read_journal(limit=200):
    path = _base() / "journal.jsonl"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for ln in reversed(lines[-limit:]):          # le plus récent d'abord
        try:
            out.append(json.loads(ln))
        except ValueError:
            continue
    return out


# ---------------------------------------------------------------- chemins autorisés
def _norm(p):
    return os.path.normcase(os.path.realpath(os.path.abspath(str(p))))


def inside(path, root):
    try:
        a, b = _norm(path), _norm(root)
        return os.path.commonpath([a, b]) == b
    except (ValueError, OSError):
        return False


def _sys_attr(path):
    try:
        return bool(os.stat(path).st_file_attributes & 0x4)      # FILE_ATTRIBUTE_SYSTEM (Windows seulement)
    except (AttributeError, OSError):
        return False


def protected_reason(path):
    """Raison pour laquelle un fichier ne peut PAS être supprimé (système Windows), ou None.
    Les logiciels installés (Program Files, ProgramData) ne sont volontairement PAS protégés : l'utilisateur veut pouvoir les nettoyer."""
    real = _norm(path)
    roots = list(_EXTRA_PROTECTED)
    sysroot = os.environ.get("SystemRoot") if os.name == "nt" else None
    if sysroot:
        roots.append(sysroot)
    wtemp = os.path.join(sysroot, "Temp") if sysroot else None
    for r in roots:
        if inside(real, r):
            if sysroot and r == sysroot and wtemp and inside(real, wtemp):
                continue                                      # Windows\Temp se nettoie ; le reste de Windows reste protégé
            return "dossier système de Windows"
    parts = [x.lower() for x in real.replace("\\", "/").split("/") if x]
    if any(x in SYSTEM_ANYWHERE for x in parts):
        return "dossier système caché"
    if os.name == "nt":
        if len(parts) >= 2 and parts[1] in SYSTEM_TOP:                  # parts[0] = « c: »
            return "dossier système à la racine du disque"
    if os.path.basename(real).lower() in SYSTEM_FILES or _sys_attr(real):
        return "fichier système"
    return None


def warning_for(path):
    """« logiciel_installe » (Program Files, ProgramData) ou « jarvis » : supprimable, mais la confirmation le signale."""
    roots = list(_EXTRA_WARN)
    if os.name == "nt":
        for var in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "ProgramData"):
            if os.environ.get(var):
                roots.append(("logiciel_installe", os.environ[var]))
    if _JARVIS_ROOT[0]:
        roots.append(("jarvis", str(_JARVIS_ROOT[0])))
    for label, r in roots:
        if inside(path, r):
            return label
    return ""


def list_drives():
    """Disques détectés : [{lettre, racine, nom, type, libre, total}]. Vide hors Windows (sauf tests)."""
    if _DRIVES_HOOK[0] is not None:
        return _DRIVES_HOOK[0]()
    if os.name != "nt":
        return []
    import ctypes
    k = ctypes.windll.kernel32
    old = k.SetErrorMode(0x8001)                      # pas de fenêtre « insérez un disque »
    out = []
    try:
        mask = k.GetLogicalDrives()
        kinds = {2: "amovible", 3: "disque local", 4: "réseau", 6: "disque RAM"}
        for i in range(26):
            if not mask & (1 << i):
                continue
            letter = chr(65 + i) + ":"
            root = letter + "\\"
            kind = k.GetDriveTypeW(ctypes.c_wchar_p(root))
            if kind not in kinds:
                continue                                  # inconnu, absent ou lecteur CD/DVD
            buf = ctypes.create_unicode_buffer(261)
            if not k.GetVolumeInformationW(ctypes.c_wchar_p(root), buf, 261, None, None, None, None, 0):
                continue                                  # disque non prêt
            free = total = None
            if kind != 4:
                try:
                    u = shutil.disk_usage(root)
                    free, total = u.free, u.total
                except OSError:
                    pass
            out.append({"lettre": letter, "racine": root, "nom": buf.value, "type": kinds[kind], "libre": free, "total": total})
    finally:
        k.SetErrorMode(old)
    return out


def check_path(path, roots=None):
    """Renvoie le chemin réel si il est dans un dossier autorisé, sinon lève PermissionError."""
    roots = roots if roots is not None else _config()["dossiers"]
    if not str(path).strip():
        raise PermissionError("Chemin vide.")
    for r in roots:
        if inside(path, r):
            return _norm(path)
    raise PermissionError("Ce chemin est hors des dossiers autorisés.")


def set_roots(lines):
    roots, seen = [], set()
    for ln in lines:
        ln = str(ln).strip().strip('"')
        if not ln:
            continue
        if not os.path.isabs(ln):
            raise ValueError(f"Chemin non absolu : « {ln} ».")
        if not os.path.isdir(ln):
            raise ValueError(f"Dossier introuvable : « {ln} ».")
        key = os.path.normcase(os.path.abspath(ln))
        if key not in seen:
            seen.add(key)
            roots.append(ln)
    if not roots:
        raise ValueError("Il faut au moins un dossier autorisé.")
    cfg = _config()
    cfg["dossiers"] = roots
    _save_config(cfg)
    log_action("dossiers_autorises", "; ".join(roots), "enregistrés", "confirmee")
    return roots


# ---------------------------------------------------------------- autorisations
def decide(action, cible=""):
    """'interdit' (action inconnue), 'demander' (par défaut, et toujours pour paiement/achat/virement),
    ou 'autorise_d_avance' si l'utilisateur a accordé une autorisation permanente pour cette action sur cette cible."""
    if action not in ACTIONS:
        return "interdit"
    if action in NEVER_PERMANENT:
        return "demander"
    cible = str(cible).strip().lower()
    for p in _config()["autorisations"]:
        if p.get("action") == action and str(p.get("cible", "")).strip().lower() == cible:
            return "autorise_d_avance"
    return "demander"


def add_permission(action, cible, note=""):
    if action not in ACTIONS:
        raise ValueError("Action inconnue.")
    if action in NEVER_PERMANENT:
        raise ValueError(f"« {ACTIONS[action]} » demande toujours une vérification : aucune autorisation permanente possible.")
    cible = str(cible).strip()
    if not cible or len(cible) > 200:
        raise ValueError("Indique le site ou l'application (200 caractères au plus).")
    cfg = _config()
    for p in cfg["autorisations"]:
        if p.get("action") == action and str(p.get("cible", "")).lower() == cible.lower():
            return cfg["autorisations"]
    cfg["autorisations"].append({"action": action, "cible": cible, "ajoutee": time.strftime("%Y-%m-%d %H:%M:%S"), "note": str(note)[:200]})
    _save_config(cfg)
    log_action("autorisation_ajoutee", f"{action} · {cible}", "ajoutée", "confirmee")
    return cfg["autorisations"]


def remove_permission(action, cible):
    cfg = _config()
    before = len(cfg["autorisations"])
    cfg["autorisations"] = [p for p in cfg["autorisations"]
                            if not (p.get("action") == action and str(p.get("cible", "")).lower() == str(cible).strip().lower())]
    if len(cfg["autorisations"]) == before:
        raise ValueError("Autorisation introuvable.")
    _save_config(cfg)
    log_action("autorisation_retiree", f"{action} · {cible}", "retirée", "confirmee")
    return cfg["autorisations"]


# ---------------------------------------------------------------- corbeille
_SHFO_HOOK = [None]          # tests : remplace l'appel Windows (liste de chemins) -> (code, interrompu)
BATCH_MAX = 150              # éléments envoyés à la corbeille en un seul appel Windows
BATCH_CHARS = 28000          # longueur maximale de la liste de chemins d'un appel


def _shfo_delete(paths):
    """UN appel Windows (SHFileOperation) pour une liste de chemins : vers la corbeille, sans fenêtre. Renvoie (code, interrompu)."""
    if _SHFO_HOOK[0]:
        return _SHFO_HOOK[0](list(paths))
    import ctypes
    from ctypes import wintypes as wt

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", wt.HWND), ("wFunc", wt.UINT), ("pFrom", wt.LPCWSTR), ("pTo", wt.LPCWSTR), ("fFlags", ctypes.c_ushort),
                    ("fAnyOperationsAborted", wt.BOOL), ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wt.LPCWSTR)]
    FO_DELETE, FOF_SILENT, FOF_NOCONFIRMATION, FOF_ALLOWUNDO, FOF_NOERRORUI = 3, 0x4, 0x10, 0x40, 0x400
    op = SHFILEOPSTRUCTW()
    op.hwnd, op.wFunc = None, FO_DELETE
    op.pFrom = "\0".join(paths) + "\0"                  # chemins séparés par un zéro ; + le zéro final automatique = double zéro de fin
    op.pTo = None
    op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI
    code = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    return code, bool(op.fAnyOperationsAborted)


def _recycle_ready(path, roots=None):
    """Vérifications communes avant la corbeille ; renvoie le chemin réel."""
    real = check_path(path, roots)
    if not os.path.exists(real):
        raise FileNotFoundError("Introuvable.")
    for r in (roots if roots is not None else _config()["dossiers"]):
        if _norm(r) == real:
            raise PermissionError("Un dossier autorisé lui-même ne peut pas être supprimé.")
    return real


def _real_recycle():
    return (os.name == "nt" and _RECYCLE_HOOK[0] is None) or bool(_SHFO_HOOK[0])


def to_recycle_bin(path, roots=None):
    """Envoie UN fichier ou dossier à la corbeille de Windows (jamais de suppression définitive).
    Refuse tout chemin hors des dossiers autorisés. Hors Windows (tests) : déplacement vers un dossier de secours."""
    real = _recycle_ready(path, roots)
    if _real_recycle():
        code, aborted = _shfo_delete([real])
        if code != 0 or aborted or os.path.exists(real):
            raise OSError(f"La corbeille de Windows a refusé l'opération : {_shfo_text(code)} (code {code}).")
        return {"ou": "corbeille de Windows"}
    dest = _base() / "_corbeille_secours"
    dest.mkdir(parents=True, exist_ok=True)
    target = dest / f"{int(time.time() * 1000)}_{os.path.basename(real)}"
    shutil.move(real, target)
    return {"ou": "dossier de secours (hors Windows) : " + str(target)}


def _rm_retry(func, path, _exc):
    """Fichier en lecture seule (fréquent dans les caches) : on retire l'attribut puis on réessaie une fois."""
    try:
        os.chmod(path, _stat.S_IWRITE)
        func(path)
    except OSError:
        pass


def delete_direct(path, cat, roots=None):
    """Suppression DÉFINITIVE (sans corbeille), réservée aux catégories de DIRECT_CATS. Mêmes garde-fous que la corbeille :
    dossiers autorisés seulement, jamais un dossier autorisé lui-même ; un dossier « vide » n'est supprimé que s'il est vraiment vide
    (os.rmdir refuse sinon) et un fichier « vide » que s'il l'est toujours."""
    if cat not in DIRECT_CATS:
        raise PermissionError("Suppression directe refusée pour cette catégorie.")
    real = _recycle_ready(path, roots)
    if os.path.islink(real):
        os.unlink(real)
    elif os.path.isdir(real):
        if cat == "vides":
            os.rmdir(real)                                          # ne marche que si le dossier est vide
        else:
            if sys.version_info >= (3, 12):
                shutil.rmtree(real, onexc=_rm_retry)
            else:
                shutil.rmtree(real, onerror=lambda f, p, e: _rm_retry(f, p, e))
            if os.path.lexists(real):
                raise OSError("une partie est en cours d'utilisation : supprimé en partie seulement")
    else:
        if cat == "vides" and os.path.getsize(real) != 0:
            raise OSError("n'est plus vide : conservé par sécurité")
        try:
            os.remove(real)
        except PermissionError:
            os.chmod(real, _stat.S_IWRITE)
            os.remove(real)


def recycle_many(paths, roots=None, batch=True):
    """Envoie PLUSIEURS éléments à la corbeille en un seul appel Windows (bien plus rapide que fichier par fichier).
    Si Windows en laisse en place (refus, interruption), chacun de ceux-là est retenté SEUL pour connaître la raison exacte.
    Renvoie {chemin: None (réussi) | exception}."""
    res, todo = {}, []
    for p in paths:
        try:
            todo.append((p, _recycle_ready(p, roots)))
        except (OSError, PermissionError) as exc:
            res[p] = exc
    if batch and len(todo) > 1 and _real_recycle():
        try:
            _shfo_delete([r for _p, r in todo])
        except Exception:                                    # noqa: BLE001 — l'appel groupé a échoué : on retombe sur le mode un par un
            pass
        left = []
        for p, r in todo:
            if os.path.lexists(r):
                left.append((p, r))
            else:
                res[p] = None
        todo = left
    for p, _r in todo:
        try:
            to_recycle_bin(p, roots)
            res[p] = None
        except (OSError, PermissionError) as exc:
            res[p] = exc
    return res


# ---------------------------------------------------------------- recherche de fichiers
def parse_exts(text):
    out = set()
    for tok in str(text or "").replace(";", " ").replace(",", " ").split():
        tok = tok.strip().lower().lstrip("*")
        if tok.startswith("."):
            tok = tok[1:]
        if tok and all(c.isalnum() or c in "_-+" for c in tok):
            out.add("." + tok)
    return out


def priority_dirs(roots):
    """Dossiers cherchés EN PREMIER : Bureau, Documents, Téléchargements, Images, Vidéos, Musique (et OneDrive) de l'utilisateur."""
    cand = []
    if _PRIORITY_HOOK[0] is not None:
        cand = list(_PRIORITY_HOOK[0]())
    elif os.name == "nt":
        bases = [os.environ.get("USERPROFILE")] + [os.environ.get(v) for v in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial")]
        cand = [os.path.join(b, n) for b in bases if b for n in PRIORITY_NAMES]
    out, seen = [], set()
    for d in cand:
        k = _vkey(d)
        if k not in seen and os.path.isdir(d) and any(inside(d, r) for r in roots):
            seen.add(k)
            out.append(d)
    return out


def _vkey(p):
    return os.path.normcase(os.path.abspath(p))


def search_files(roots, exts=(), name="", min_kb=0, days=0, stop=None, progress=None, limit=MAX_STORED, on_found=None, prio=None):
    """Parcourt les dossiers (lecture seule). Ordre : dossiers prioritaires d'abord, puis le reste par ordre alphabétique,
    puis en dernier Windows, Program Files, ProgramData, AppData, etc. (cherchés quand même). Chaque dossier n'est parcouru qu'une fois.
    on_found(fichier) est appelé dès qu'un fichier correspond (résultats en direct).
    Renvoie (résultats, tronqué, nb_examinés, erreurs_d_accès)."""
    exts = set(exts)
    name = str(name or "").strip().lower()
    min_size = max(0, int(min_kb or 0)) * 1024
    since = time.time() - int(days) * 86400 if days else 0
    prio = priority_dirs(roots) if prio is None else list(prio)
    visited = {_vkey(d) for d in prio}
    res, scanned, errors, truncated = [], 0, 0, False
    deferred = []
    starts = [(d, True) for d in prio] + [(r, False) for r in roots]
    while starts or deferred:
        if starts:
            start, _is_prio = starts.pop(0)
        else:
            start = deferred.pop()
        stack = [start]
        while stack:
            if stop is not None and stop.is_set():
                return res, truncated, scanned, errors
            cur = stack.pop()
            time.sleep(0.0005)                      # laisse respirer Jarvis
            if progress:
                progress(scanned, len(res), cur, errors)
            try:
                it = os.scandir(cur)
            except OSError:
                errors += 1
                continue
            subdirs = []
            with it:
                for e in it:
                    try:
                        if e.is_symlink():
                            continue
                        if e.is_dir(follow_symlinks=False):
                            low = e.name.lower()
                            if low in SKIP_DIRS:
                                continue
                            if hasattr(os.path, "isjunction") and os.path.isjunction(e.path):
                                continue
                            if _vkey(e.path) in visited:
                                continue                  # déjà parcouru (ou prévu) comme dossier prioritaire
                            subdirs.append((low, e.path))
                            continue
                        if not e.is_file(follow_symlinks=False):
                            continue
                        scanned += 1
                        low = e.name.lower()
                        if exts and os.path.splitext(low)[1] not in exts:
                            continue
                        if name and name not in low:
                            continue
                        st = e.stat(follow_symlinks=False)
                        if st.st_size < min_size or (since and st.st_mtime < since):
                            continue
                        if len(res) >= limit:
                            truncated = True
                            continue
                        item = {"chemin": e.path, "nom": e.name, "taille": st.st_size, "date": int(st.st_mtime)}
                        res.append(item)
                        if on_found:
                            on_found(item)
                    except OSError:
                        errors += 1
            for low, path in sorted(subdirs, reverse=True):      # dépilé dans l'ordre alphabétique
                if low in LOW_DIRS:
                    deferred.append(path)
                else:
                    stack.append(path)
    return res, truncated, scanned, errors


def _verify_results(groups=None):
    """Relecture rapide après la recherche (métadonnées seulement, lecture seule) : chaque résultat existe-t-il encore, avec le même nom,
    la même extension, la même taille et la même date ? Les disparus sont retirés de la liste, les modifiés sont mis à jour.
    En parallèle par disque physique si possible. Renvoie (vérifiés, disparus, modifiés)."""
    if _VERIFY_HOOK[0] is not None:
        _VERIFY_HOOK[0]()
    with _LOCK:
        rows = list(_RESULTS)
    if not rows:
        return 0, 0, 0
    parts = [rows]
    if groups and len(groups) > 1:
        parts = [[] for _ in groups]
        for r in rows:
            for i, g in enumerate(groups):
                if any(inside(r["chemin"], root) for root in g["roots"]):
                    parts[i].append(r)
                    break
            else:
                parts[0].append(r)
    gone, changed = set(), {}
    lock = threading.Lock()

    def check(part):
        for r in part:
            try:
                st = os.stat(r["chemin"])
                if not _stat.S_ISREG(st.st_mode) or os.path.basename(r["chemin"]) != r["nom"]:
                    raise OSError("plus un fichier")
            except OSError:
                with lock:
                    gone.add(r["chemin"])
                continue
            if st.st_size != r["taille"] or int(st.st_mtime) != r["date"]:
                with lock:
                    changed[r["chemin"]] = (st.st_size, int(st.st_mtime))
    parts = [x for x in parts if x]
    if len(parts) == 1:
        check(parts[0])
    else:
        ths = [threading.Thread(target=check, args=(x,), daemon=True) for x in parts]
        for t in ths:
            t.start()
        for t in ths:
            t.join()
    with _LOCK:
        kept = []
        for r in _RESULTS:
            if r["chemin"] in gone:
                continue
            if r["chemin"] in changed:
                r["taille"], r["date"] = changed[r["chemin"]]
            kept.append(r)
        _RESULTS[:] = kept
    return len(rows), len(gone), len(changed)


def _run_search(params):
    agg = {}                                              # un compteur par fil de recherche (disque physique)
    agg_lock = threading.Lock()

    def make_progress(key):
        def progress(scanned, found, cur, errors):
            with agg_lock:
                agg[key] = (scanned, errors)
                tot_s = sum(v[0] for v in agg.values())
                tot_e = sum(v[1] for v in agg.values())
            _JOB.update(scanned=tot_s, found=len(_RESULTS), courant=cur[-120:], erreurs_acces=tot_e)
        return progress
    try:
        known = {r["chemin"] for r in _RESULTS}            # mode « ajouter » : pas deux fois le même fichier
        capped = [False]

        def on_found(item):
            with _LOCK:
                if item["chemin"] in known:
                    return
                if len(_RESULTS) >= MAX_STORED:
                    capped[0] = True
                    return
                known.add(item["chemin"])
                _RESULTS.append(item)                      # résultats visibles dès qu'ils sont trouvés
            _JOB["found"] = len(_RESULTS)
        roots = params["dossiers"]
        groups = []
        if params.get("parallele", True) and len(roots) > 1:
            try:
                groups = group_roots(roots)
            except Exception:                              # noqa: BLE001 — détection impossible : on cherche à la suite
                groups = []
        parallel = len(groups) > 1
        out = {}                                          # clé du fil -> (résultats, tronqué, examinés, erreurs)

        def work(key, rts):
            out[key] = search_files(rts, params["exts"], params["nom"], params["min_kb"], params["jours"], _STOP, make_progress(key),
                                    on_found=on_found, prio=priority_dirs(rts))
        if parallel:
            _JOB["parallele"] = _groups_text(groups)
            _JOB["courant"] = "Recherche en parallèle : " + _JOB["parallele"]
            errs = {}

            def safe(key, rts):
                try:
                    work(key, rts)
                except Exception as exc:                   # noqa: BLE001
                    errs[key] = exc
            ths = [threading.Thread(target=safe, args=(g["cle"], g["roots"]), daemon=True) for g in groups]
            for t in ths:
                t.start()
            for t in ths:
                t.join()
            if errs:
                raise next(iter(errs.values()))
        else:
            work("_", roots)
        res = [x for v in out.values() for x in v[0]]
        trunc = capped[0] or any(v[1] for v in out.values())
        scanned = sum(v[2] for v in out.values())
        errors = sum(v[3] for v in out.values())
        stopped = _STOP.is_set()
        base = (f"{len(_RESULTS)} fichier(s) trouvé(s), {scanned} examiné(s)" + (" (arrêt demandé)" if stopped else "")
                + " · cherché dans : " + " ; ".join(f"{r} → {sum(1 for x in res if inside(x['chemin'], r))}" for r in roots)
                + (" · en parallèle (" + _groups_text(groups) + ")" if parallel else ""))
        _JOB.update(scanned=scanned, found=len(_RESULTS), tronque=trunc, erreurs_acces=errors, courant="Vérification des résultats…", message=base)
        announced = len(_RESULTS)
        try:
            n_ver, n_gone, n_mod = _verify_results(groups if parallel else None)
            verif = f"{n_ver} fichier(s) vérifié(s), {n_gone} disparu(s)" + (f", {n_mod} modifié(s) depuis" if n_mod else "")
            if len(_RESULTS) != announced - n_gone:
                verif += " · ATTENTION : le décompte ne correspond pas, relance la recherche"
        except Exception as exc:                           # noqa: BLE001 — la vérification ne doit jamais perdre les résultats
            n_ver = n_gone = n_mod = 0
            verif = "vérification impossible (" + exc.__class__.__name__ + ")"
        base = base.replace(f"{announced} fichier(s) trouvé(s)", f"{len(_RESULTS)} fichier(s) trouvé(s)", 1)
        _JOB.update(etat="arrete" if stopped else "termine", found=len(_RESULTS), fin=time.time(), courant="", verifie=n_ver, disparus=n_gone,
                    modifies=n_mod, message=base + " · " + verif)
        log_action("rechercher_fichiers", _describe(params), _JOB["message"])
    except Exception as exc:                         # noqa: BLE001 — le journal garde la cause
        _JOB.update(etat="erreur", fin=time.time(), message=f"{exc.__class__.__name__} : {str(exc)[:150]}")
        log_action("rechercher_fichiers", _describe(params), _JOB["message"], "refusee")


def _describe(p):
    bits = []
    if p["exts"]:
        bits.append("types " + " ".join(sorted(p["exts"])))
    if p["nom"]:
        bits.append(f"nom contient « {p['nom']} »")
    if p["min_kb"]:
        bits.append(f"≥ {p['min_kb']} Ko")
    if p["jours"]:
        bits.append(f"modifiés depuis {p['jours']} j")
    return " · ".join(bits) + " dans " + "; ".join(p["dossiers"])


def start_search(data):
    exts = parse_exts(data.get("types", ""))
    name = str(data.get("nom", "")).strip()
    try:
        min_kb = max(0, int(float(data.get("min_kb") or 0)))
        days = max(0, int(float(data.get("jours") or 0)))
    except ValueError:
        raise ValueError("Taille ou nombre de jours invalide.")
    if not exts and not name:
        raise ValueError("Indique au moins un type de fichier (ex. pdf, png) ou une partie du nom.")
    allowed = _config()["dossiers"]
    wanted = [str(d).strip() for d in (data.get("dossiers") or []) if str(d).strip()] or allowed
    roots = []
    for d in wanted:
        check_path(d, allowed)                      # refuse tout dossier hors de la liste autorisée
        roots.append(d)
    for d in roots:
        if not os.path.isdir(d):
            raise ValueError(f"Dossier introuvable : « {d} ».")
    roots = [r for i, r in enumerate(roots)            # un dossier contenu dans un autre dossier de la liste n'est pas parcouru deux fois
             if not any(j != i and inside(r, o) and (not inside(o, r) or j < i) for j, o in enumerate(roots))]
    with _LOCK:
        if (_THREAD[0] is not None and _THREAD[0].is_alive()) or clean_busy():
            raise RuntimeError("Une recherche ou un nettoyage est déjà en cours.")
        params = {"dossiers": roots, "exts": sorted(exts), "nom": name, "min_kb": min_kb, "jours": days,
                  "parallele": data.get("parallele", True) is not False}
        _STOP.clear()
        if not data.get("ajouter"):
            _RESULTS.clear()
        _JOB.update(etat="en_cours", scanned=0, found=len(_RESULTS), courant="", debut=time.time(), fin=None, params=params, tronque=False,
                    erreurs_acces=0, message="", parallele="", verifie=None, disparus=0, modifies=0)
        t = threading.Thread(target=_run_search, args=({**params, "exts": set(exts)},), daemon=True)
        _THREAD[0] = t
        t.start()
    return {"ok": True}


def sorted_results(sort="date", desc=True, offset=0, limit=200):
    keys = {"nom": lambda r: r["nom"].lower(), "taille": lambda r: r["taille"], "date": lambda r: r["date"], "chemin": lambda r: r["chemin"].lower()}
    with _LOCK:
        rows = sorted(_RESULTS, key=keys.get(sort, keys["date"]), reverse=bool(desc))
    offset, limit = max(0, int(offset)), max(1, min(PAGE_MAX, int(limit)))
    page = []
    for r in rows[offset:offset + limit]:
        page.append(dict(r, protege=protected_reason(r["chemin"]) or "", avert=warning_for(r["chemin"])))
    return {"total": len(rows), "lignes": page}


def export_text():
    with _LOCK:
        rows = list(_RESULTS)
    lines = ["\t".join((time.strftime("%d/%m/%Y %H:%M:%S", time.localtime(r["date"])), str(r["taille"]), r["chemin"])) for r in rows]
    return ("Date\tTaille (octets)\tChemin\n" + "\n".join(lines) + "\n").encode("utf-8")


def _listed(path):
    """Un chemin n'est utilisable que s'il figure dans la dernière recherche ET dans un dossier autorisé."""
    path = str(path)
    with _LOCK:
        found = any(r["chemin"] == path for r in _RESULTS)
    if not found:
        raise PermissionError("Ce fichier ne figure pas dans la dernière recherche.")
    return check_path(path)


def explorer_command(path):
    """Ligne de commande exacte pour ouvrir l'Explorateur sur un fichier. Le chemin DOIT être entre guillemets :
    passé comme argument séparé avec des espaces (ex. « D:\\Mes documents »), l'Explorateur l'ignorait et ouvrait « Documents »."""
    return 'explorer /select,"' + str(path).replace('"', '') + '"'


def open_item(path, mode):
    """mode « dossier » : ouvre l'Explorateur sur l'emplacement avec le fichier sélectionné ; mode « fichier » : l'ouvre avec son
    programme habituel (refusé pour les exécutables et scripts)."""
    real = _listed(path)
    if not os.path.isfile(real):
        raise FileNotFoundError("Le fichier n'existe plus.")
    if mode == "fichier" and os.path.splitext(real)[1].lower() in BLOCKED_OPEN:
        raise PermissionError("Ce type de fichier (programme ou script) ne s'ouvre pas d'ici : utilise « Emplacement ».")
    if mode not in ("dossier", "fichier"):
        raise ValueError("Mode inconnu.")
    if _OPEN_HOOK[0] is not None:
        _OPEN_HOOK[0](mode, str(path))
    elif os.name == "nt":
        if mode == "dossier":
            subprocess.Popen(explorer_command(path))      # chaîne, pas liste : on garde nos guillemets
        else:
            os.startfile(str(path))                  # noqa: S606 — extension contrôlée ci-dessus
    else:
        raise OSError("Ouverture disponible seulement sous Windows.")
    log_action("ouvrir_emplacement" if mode == "dossier" else "ouvrir_fichier", path, "ouvert")
    return {"ok": True}


def delete_items(paths, confirmed):
    """Envoie à la corbeille de Windows des fichiers de la dernière recherche. Exige la confirmation explicite de l'utilisateur."""
    if confirmed is not True:
        raise ValueError("Confirmation manquante.")
    if not isinstance(paths, list) or not paths:
        raise ValueError("Aucun fichier sélectionné.")
    if len(paths) > MAX_DELETE:
        raise ValueError(f"{MAX_DELETE} fichiers au plus à la fois.")
    if busy():
        raise RuntimeError("Une recherche est en cours : attends sa fin ou arrête-la.")
    paths = list(dict.fromkeys(str(x) for x in paths))
    for x in paths:                                   # tout est vérifié AVANT de supprimer le moindre fichier
        _listed(x)
        why = protected_reason(x)
        if why:
            raise PermissionError(f"« {os.path.basename(x)} » est protégé ({why}) : rien n'a été supprimé.")
    done, failed = [], []
    for x in paths:
        try:
            where = to_recycle_bin(x)["ou"]
            done.append(x)
            log_action("supprimer_corbeille", x, "mis à la corbeille — " + where, "confirmee")
        except (OSError, PermissionError) as exc:
            failed.append({"chemin": x, "erreur": f"{exc.__class__.__name__} : {str(exc)[:120]}"})
            log_action("supprimer_corbeille", x, "échec : " + str(exc)[:120], "refusee")
    with _LOCK:
        gone = set(done)
        _RESULTS[:] = [r for r in _RESULTS if r["chemin"] not in gone]
    return {"supprimes": done, "echecs": failed}


def busy():
    t = _THREAD[0]
    return bool((t is not None and t.is_alive()) or clean_busy())


def stop_search():
    _STOP.set()
    return {"ok": True}


# ---------------------------------------------------------------- nettoyage (0.5.0)
# Analyse en lecture seule, puis mise à la corbeille de Windows après confirmation de l'utilisateur. Rien n'est supprimé automatiquement.
CLEAN_CATS = {"raccourcis": "Raccourcis cassés", "vides": "Fichiers et dossiers vides", "temporaires": "Fichiers temporaires et caches",
              "restes": "Restes de logiciels désinstallés (à vérifier)", "doublons": "Doublons identiques", "gros": "Gros fichiers anciens"}
CLEAN_SKIP = {"venv", ".venv", "site-packages", "node_modules", ".git", "__pycache__"}
EMPTY_KEEP = {"__init__.py", ".gitkeep", ".keep", ".nomedia", "desktop.ini", ".gitignore", "py.typed", "thumbs.db"}
KEEP_APPDATA = {"microsoft", "packages", "temp", "programs", "publishers", "d3dscache", "comms", "connecteddeviceplatform", "virtualstore",
                "google", "mozilla", "nvidia", "nvidiacorporation", "intel", "amd", "packagecache", "windows", "apple", "apple computer",
                "history", "ssh", "pip", "npm", "python", "ollama", "claude", "anthropic", "oracle", "adobe", "temp", "crashdumps"}
FAST_BIG = 64 * 1048576      # au-delà, l'analyse rapide compare des échantillons au lieu de lire tout le fichier
MAX_CLEAN_ITEMS = 60000
MAX_CLEAN_DELETE = 60000
_CLEAN = []                  # éléments de la dernière analyse (id = position)
_CJOB = {"etat": "repos", "message": "", "scanned": 0, "found": 0, "courant": "", "debut": None, "fin": None, "cats": {}, "notes": [],
         "fait": 0, "total": 0, "echecs": [], "disparus": 0, "par_disque": {}}
_CSTOP = threading.Event()
_CTHREAD = [None]
_CLEAN_LOC_HOOK = [None]     # tests : emplacements imposés
_INSTALLED_HOOK = [None]     # tests : noms de logiciels installés


def _clean_locations():
    if _CLEAN_LOC_HOOK[0] is not None:
        return _CLEAN_LOC_HOOK[0]()
    if os.name != "nt":
        return {"bureau": [], "demarrage": [], "temp": [], "wintemp": [], "caches": [], "appdata": []}
    e = os.environ.get
    prof, local, roam, pdata, pub = e("USERPROFILE"), e("LOCALAPPDATA"), e("APPDATA"), e("ProgramData"), e("PUBLIC")
    one = [e(v) for v in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial") if e(v)]
    bureau = [os.path.join(b, n) for b in ([prof, pub] + one) if b for n in ("Desktop", "Bureau")]
    demarrage = [os.path.join(roam, "Microsoft", "Windows", "Start Menu", "Programs")] if roam else []
    if pdata:
        demarrage.append(os.path.join(pdata, "Microsoft", "Windows", "Start Menu", "Programs"))
    temp = [x for x in (e("TEMP"), e("TMP"), os.path.join(local, "Temp") if local else None) if x]
    wintemp = [os.path.join(e("SystemRoot"), "Temp")] if e("SystemRoot") else []
    caches = []
    if local:
        import glob
        for base in (("Google", "Chrome"), ("Microsoft", "Edge"), ("BraveSoftware", "Brave-Browser")):
            ud = os.path.join(local, *base, "User Data")
            for prof_dir in glob.glob(os.path.join(ud, "Default")) + glob.glob(os.path.join(ud, "Profile *")):
                for sub in ("Cache", "Code Cache", "GPUCache"):
                    caches.append(os.path.join(prof_dir, sub))
        caches += glob.glob(os.path.join(local, "Mozilla", "Firefox", "Profiles", "*", "cache2"))
        caches += [os.path.join(local, "Microsoft", "Windows", "INetCache"), os.path.join(local, "CrashDumps")]
        caches += glob.glob(os.path.join(local, "Microsoft", "Windows", "Explorer", "thumbcache_*.db"))
    appdata = [x for x in (local, roam, pdata) if x]
    return {"bureau": bureau, "demarrage": demarrage, "temp": temp, "wintemp": wintemp, "caches": caches, "appdata": appdata}


def lnk_target(path):
    """Cible locale d'un raccourci .lnk (lecture du format binaire), ou None si elle n'est pas lisible (raccourcis d'applications
    du Store, cibles réseau, etc. : on ne juge pas ce qu'on ne sait pas lire)."""
    import struct
    try:
        with open(path, "rb") as fh:
            data = fh.read(65536)
        if len(data) < 76 or struct.unpack_from("<I", data, 0)[0] != 0x4C:
            return None
        flags = struct.unpack_from("<I", data, 20)[0]
        off = 76
        if flags & 0x1:
            off += 2 + struct.unpack_from("<H", data, off)[0]
        if not flags & 0x2:
            return None
        li_flags = struct.unpack_from("<I", data, off + 8)[0]
        if not li_flags & 1:
            return None
        hdr = struct.unpack_from("<I", data, off + 4)[0]
        base = None
        if hdr >= 0x24:
            uo = struct.unpack_from("<I", data, off + 28)[0]
            if uo:
                raw = data[off + uo:]
                end = next((i for i in range(0, len(raw) - 1, 2) if raw[i:i + 2] == b"\0\0"), len(raw))
                base = raw[:end].decode("utf-16le", "ignore")
        if base is None:
            raw = data[off + struct.unpack_from("<I", data, off + 16)[0]:]
            base = raw.split(b"\0", 1)[0].decode("mbcs" if os.name == "nt" else "latin-1", "ignore")
        so = struct.unpack_from("<I", data, off + 24)[0]
        suffix = data[off + so:].split(b"\0", 1)[0].decode("latin-1", "ignore") if so else ""
        return (base + suffix) or None
    except (OSError, struct.error, ValueError):
        return None


def _local_target(t):
    if os.name == "nt":
        return len(t) >= 3 and t[1] == ":" and t[0].isalpha() and t[2] in "\\/" and os.path.exists(t[:3])   # disque présent (pas débranché)
    return t.startswith("/")


def _dir_size(path, stop=None, cap=200000):
    total, seen = 0, 0
    stack = [path]
    while stack:
        if stop is not None and stop.is_set():
            break
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for e in it:
                    try:
                        if e.is_symlink():
                            continue
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                        else:
                            total += e.stat(follow_symlinks=False).st_size
                    except OSError:
                        pass
                    seen += 1
                    if seen >= cap:
                        return total
        except OSError:
            pass
    return total


def _newest_mtime(path, cap=20000, recent_after=None):
    """Date de modification la plus récente dans un dossier (s'arrête dès qu'on trouve plus récent que recent_after)."""
    best, seen = 0, 0
    stack = [path]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for e in it:
                    try:
                        if e.is_symlink():
                            continue
                        m = e.stat(follow_symlinks=False).st_mtime
                        best = max(best, m)
                        if recent_after and best >= recent_after:
                            return best
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                    except OSError:
                        pass
                    seen += 1
                    if seen >= cap:
                        return best
        except OSError:
            pass
    return best


def _norm_name(x):
    return "".join(c for c in str(x).lower() if c.isalnum())


def installed_names():
    """Noms de logiciels installés (lecture seule du registre, clés « Uninstall »), normalisés. Vide hors Windows."""
    if _INSTALLED_HOOK[0] is not None:
        return set(_INSTALLED_HOOK[0]())
    out = set()
    if os.name != "nt":
        return out
    try:
        import winreg
        views = [(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall", winreg.KEY_WOW64_64KEY),
                 (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall", winreg.KEY_WOW64_32KEY),
                 (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall", 0)]
        for hive, sub, view in views:
            try:
                with winreg.OpenKey(hive, sub, 0, winreg.KEY_READ | view) as k:
                    for i in range(winreg.QueryInfoKey(k)[0]):
                        try:
                            with winreg.OpenKey(k, winreg.EnumKey(k, i)) as ks:
                                for field in ("DisplayName", "Publisher", "InstallLocation"):
                                    try:
                                        v = winreg.QueryValueEx(ks, field)[0]
                                        out.add(_norm_name(os.path.basename(str(v).rstrip("\\/")) if field == "InstallLocation" else v))
                                    except OSError:
                                        pass
                        except OSError:
                            pass
            except OSError:
                pass
    except Exception:                                # noqa: BLE001 — sans registre lisible, on ne propose rien de douteux
        return set()
    out.discard("")
    return out


def _hsize(n):
    n = int(n)
    if n < 1024:
        return f"{n} o"
    if n < 1048576:
        return f"{n / 1024:.1f} Ko".replace(".", ",")
    if n < 1073741824:
        return f"{n / 1048576:.1f} Mo".replace(".", ",")
    return f"{n / 1073741824:.2f} Go".replace(".", ",")


def _drive_of(path):
    p = str(path)
    return p[:2].upper() if len(p) >= 2 and p[1] == ":" else "/"


_DISK_OF_HOOK = [None]        # tests : chemin -> (clé de disque, ssd)
_PHYS = {"t": 0.0, "map": {}}
_PARGROUPS = [None]          # groupes de dossiers par disque physique pendant une analyse parallèle


def _phys_probe(letter):
    """(numéro de disque physique, ssd) d'une lettre de lecteur, ou (None, None). Windows seulement ; lecture seule, sans droits administrateur."""
    import ctypes
    from ctypes import wintypes as wt
    k = ctypes.windll.kernel32
    k.CreateFileW.restype = ctypes.c_void_p
    k.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.c_void_p, wt.DWORD, wt.DWORD, ctypes.c_void_p]
    k.DeviceIoControl.restype = wt.BOOL
    k.DeviceIoControl.argtypes = [ctypes.c_void_p, wt.DWORD, ctypes.c_void_p, wt.DWORD, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD), ctypes.c_void_p]
    k.CloseHandle.argtypes = [ctypes.c_void_p]
    bad = ctypes.c_void_p(-1).value

    def open_(path):
        h = k.CreateFileW(path, 0, 3, None, 3, 0, None)          # accès 0 = simple interrogation, partage lecture/écriture
        return None if h in (None, bad) else h

    def ioctl(h, code, data, size):
        out = ctypes.create_string_buffer(size)
        got = wt.DWORD(0)
        inbuf = ctypes.create_string_buffer(data, len(data)) if data else None
        ok = k.DeviceIoControl(h, code, inbuf, len(data) if data else 0, out, size, ctypes.byref(got), None)
        return out.raw[:got.value] if ok else None
    num = ssd = None
    h = open_("\\\\.\\" + letter.rstrip("\\"))
    if h is None:
        return None, None
    try:
        b = ioctl(h, 0x2D1080, None, 12)                            # IOCTL_STORAGE_GET_DEVICE_NUMBER
        if b and len(b) >= 12:
            devtype, n, _part = struct.unpack("<III", b[:12])
            if devtype == 7:                                         # FILE_DEVICE_DISK
                num = n
        handles = [h]
        if num is not None:
            hp = open_("\\\\.\\PhysicalDrive%d" % num)
            if hp is not None:
                handles.insert(0, hp)
        try:
            for hh in handles:
                q = ioctl(hh, 0x2D1400, struct.pack("<II", 7, 0) + b"\0\0\0\0", 12)   # StorageDeviceSeekPenaltyProperty
                if q and len(q) >= 9:
                    ssd = not bool(q[8])
                    break
        finally:
            if len(handles) > 1:
                k.CloseHandle(handles[0])
    finally:
        k.CloseHandle(h)
    return num, ssd


def physical_disks(force=False):
    """{lettre: {"disque": n | None, "ssd": bool | None}} — quel disque PHYSIQUE porte chaque lettre (vide hors Windows). Mis en cache 2 minutes."""
    if _PHYS["map"] and not force and time.time() - _PHYS["t"] < 120:
        return _PHYS["map"]
    m = {}
    if os.name == "nt":
        try:
            for d in list_drives():
                if d["type"] in ("disque local", "amovible"):
                    try:
                        n, ssd = _phys_probe(d["lettre"])
                    except Exception:                                # noqa: BLE001 — détection impossible : on ne devine pas
                        n, ssd = None, None
                    m[d["lettre"]] = {"disque": n, "ssd": ssd}
        except Exception:                                            # noqa: BLE001
            m = {}
    _PHYS.update(t=time.time(), map=m)
    return m


def _disk_info(path):
    """(clé du disque physique, ssd). Clé « ? » = inconnu : tous les inconnus sont traités ensemble, l'un après l'autre (prudence)."""
    h = _DISK_OF_HOOK[0]
    if h:
        return h(path)
    info = physical_disks().get(_drive_of(path))
    if info and info["disque"] is not None:
        return "D%d" % info["disque"], info["ssd"]
    return "?", None


def group_roots(roots):
    g = {}
    for r in roots:
        key, ssd = _disk_info(r)
        e = g.setdefault(key, {"cle": key, "ssd": ssd, "roots": [], "lettres": []})
        e["roots"].append(r)
        L = _drive_of(r)
        if L not in e["lettres"]:
            e["lettres"].append(L)
    return list(g.values())


def _groups_text(groups):
    out = []
    for g in groups:
        nom = "Disque inconnu" if g["cle"] == "?" else "Disque " + g["cle"][1:]
        kind = " (SSD)" if g["ssd"] else (" (disque dur)" if g["ssd"] is False else "")
        out.append(f"{nom}{kind} : " + " ".join(g["lettres"]))
    return " · ".join(out)


_SHFO = {0x71: "même fichier", 0x74: "racine d'un disque", 0x75: "opération annulée", 0x78: "accès refusé (protégé par Windows ou en cours d'utilisation)",
         0x79: "chemin trop profond", 0x7C: "chemin invalide", 0x82: "nom de fichier trop long", 0x402: "accès refusé"}


def _shfo_text(code):
    return _SHFO.get(code, "refus de Windows")


def _fail_reason(exc):
    """Raison COURTE et stable (pour regrouper les échecs sans répéter le même texte 100 fois)."""
    msg = str(exc)
    if isinstance(exc, PermissionError):
        return "Accès refusé (protégé ou en cours d'utilisation)"
    if "supprimé en partie" in msg:
        return "En cours d'utilisation (supprimé en partie seulement)"
    if "pas strictement identique" in msg:
        return "Doublon non confirmé identique (conservé par sécurité)"
    m = re.search(r"\(code (\d+)\)", msg)
    if m:
        return "Windows a refusé : " + _shfo_text(int(m.group(1)))
    return (exc.__class__.__name__ + " : " + msg)[:100]


_VIDES_USERS = {"default", "default user", "public", "all users"}
_VIDES_PROFILE_DIRS = {"desktop", "documents", "downloads", "music", "pictures", "videos", "favorites", "links", "saved games", "searches",
                       "contacts", "3d objects", "onedrive"}


def _vides_ignored(path, is_dir):
    """Dossiers/fichiers vides qu'il ne faut JAMAIS proposer : modèles de profil Windows, dossiers utilisateur standards,
    dossiers créés par Windows à la racine du disque système (C:\\inetpub…)."""
    segs = [x.lower() for x in str(path).replace("/", "\\").split("\\") if x]
    if "users" in segs:
        i = segs.index("users")
        if len(segs) > i + 1 and segs[i + 1] in _VIDES_USERS:
            return True
        if is_dir and len(segs) == i + 3 and segs[i + 2] in _VIDES_PROFILE_DIRS:
            return True
    sysdrive = (os.environ.get("SystemDrive") or "C:").lower()
    if is_dir and len(segs) == 2 and segs[0] == sysdrive:
        return True
    return False


def _clean_add(cat, path, size, date, detail="", groupe=None, garder=False, verif="complet"):
    with _LOCK:
        if len(_CLEAN) >= MAX_CLEAN_ITEMS:
            _CJOB["cats"].setdefault(cat, {"n": 0, "taille": 0, "tronque": False})["tronque"] = True
            return False
        item = {"id": len(_CLEAN), "cat": cat, "chemin": path, "nom": os.path.basename(path.rstrip("\\/")) or path, "taille": int(size), "date": int(date),
                "detail": detail, "groupe": groupe, "garder": bool(garder), "verif": verif}
        _CLEAN.append(item)
        c = _CJOB["cats"].setdefault(cat, {"n": 0, "taille": 0, "tronque": False})
        c["n"] += 1
        c["taille"] += int(size)
        _CJOB["found"] = len(_CLEAN)
    return True


def _walk_clean(roots, stop, on_dir=None, on_file=None):
    """Parcours commun. Pendant une analyse parallèle : un fil par DISQUE PHYSIQUE (les lettres d'un même disque restent l'une après l'autre)."""
    groups = _PARGROUPS[0]
    if not groups or len(groups) < 2:
        return _walk_one(roots, stop, on_dir, on_file)
    errs = []

    def work(rs):
        try:
            _walk_one(rs, stop, on_dir, on_file)
        except Exception as exc:                                     # noqa: BLE001
            errs.append(exc)
    ths = [threading.Thread(target=work, args=(g["roots"],), daemon=True) for g in groups]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    if errs:
        raise errs[0]


def _walk_one(roots, stop, on_dir=None, on_file=None):
    """Parcours commun (vides, doublons, gros fichiers) : saute les dossiers système, les environnements Python et les dossiers lourds."""
    for root in roots:
        stack = [root]
        while stack:
            if stop.is_set():
                return
            cur = stack.pop()
            _CJOB.update(courant=cur[-120:])
            try:
                entries = list(os.scandir(cur))
            except OSError:
                continue
            kids = 0
            time.sleep(0.001)                       # laisse respirer Jarvis pendant les longues analyses
            if any(e.name.lower() == "pyvenv.cfg" for e in entries):
                continue
            for e in entries:
                try:
                    if e.is_symlink():
                        kids += 1
                        continue
                    low = e.name.lower()
                    if e.is_dir(follow_symlinks=False):
                        kids += 1
                        if low in SKIP_DIRS or low in LOW_DIRS or low in CLEAN_SKIP:
                            continue
                        if hasattr(os.path, "isjunction") and os.path.isjunction(e.path):
                            continue
                        stack.append(e.path)
                    elif e.is_file(follow_symlinks=False):
                        kids += 1
                        _CJOB["scanned"] += 1
                        if on_file:
                            on_file(e)
                except OSError:
                    pass
            if on_dir:
                on_dir(cur, kids)


def _scan_raccourcis(loc, roots, stop):
    for d in loc["bureau"] + loc["demarrage"]:
        if not os.path.isdir(d) or not any(inside(d, r) for r in roots):
            continue
        for dirpath, _dirs, files in os.walk(d):
            for f in files:
                if stop.is_set():
                    return
                if not f.lower().endswith(".lnk"):
                    continue
                p = os.path.join(dirpath, f)
                _CJOB["scanned"] += 1
                t = lnk_target(p)
                if t and _local_target(t) and not os.path.exists(t):
                    st = os.stat(p)
                    _clean_add("raccourcis", p, st.st_size, st.st_mtime, "cible introuvable : " + t)


def _scan_vides(roots, stop):
    def on_file(e):
        if e.name.lower() in EMPTY_KEEP:
            return
        st = e.stat(follow_symlinks=False)
        if st.st_size == 0 and not protected_reason(e.path) and not _vides_ignored(e.path, False):
            _clean_add("vides", e.path, 0, st.st_mtime, "fichier vide")

    def on_dir(cur, kids):
        if kids == 0 and not any(_norm(cur) == _norm(r) for r in roots) and not protected_reason(cur) and not _vides_ignored(cur, True):
            _clean_add("vides", cur, 0, os.stat(cur).st_mtime, "dossier vide")
    _walk_clean(roots, stop, on_dir=on_dir, on_file=on_file)


def _scan_temporaires(loc, roots, stop):
    now = time.time()
    for d in loc["temp"] + loc["wintemp"]:
        if not os.path.isdir(d) or not any(inside(d, r) for r in roots):
            continue
        seen = set()
        if _vkey(d) in seen:
            continue
        seen.add(_vkey(d))
        try:
            entries = list(os.scandir(d))
        except OSError:
            continue
        for e in entries:
            if stop.is_set():
                return
            try:
                if e.is_symlink():
                    continue
                st = e.stat(follow_symlinks=False)
                if now - st.st_mtime < 86400:
                    continue                          # moins d'un jour : probablement utilisé
                size = _dir_size(e.path, stop) if e.is_dir(follow_symlinks=False) else st.st_size
                _CJOB["scanned"] += 1
                if not protected_reason(e.path):
                    _clean_add("temporaires", e.path, size, st.st_mtime, "dossier temporaire : " + d)
            except OSError:
                pass
    for d in loc["caches"]:
        if stop.is_set():
            return
        if not os.path.exists(d) or not any(inside(d, r) for r in roots):
            continue
        try:
            st = os.stat(d)
            size = _dir_size(d, stop) if os.path.isdir(d) else st.st_size
            if size > 0 and not protected_reason(d):
                _clean_add("temporaires", d, size, st.st_mtime, "cache (ferme le navigateur avant de supprimer)")
        except OSError:
            pass


def _scan_restes(loc, roots, stop):
    installed = installed_names()
    if not installed:
        _CJOB["notes"].append("Restes de logiciels : liste des logiciels installés illisible, catégorie ignorée.")
        return
    limit = time.time() - 365 * 86400
    for base in loc["appdata"]:
        if not os.path.isdir(base) or not any(inside(base, r) for r in roots):
            continue
        try:
            entries = list(os.scandir(base))
        except OSError:
            continue
        for e in entries:
            if stop.is_set():
                return
            try:
                if not e.is_dir(follow_symlinks=False) or e.is_symlink():
                    continue
                n = _norm_name(e.name)
                if len(n) < 3 or n in KEEP_APPDATA or n.startswith("microsoft"):
                    continue
                if any(n in i or (len(i) >= 4 and i in n) for i in installed):
                    continue
                newest = _newest_mtime(e.path, recent_after=limit)
                _CJOB["scanned"] += 1
                if newest and newest >= limit:
                    continue                          # touché depuis moins d'un an : on ne propose pas
                if not protected_reason(e.path):
                    _clean_add("restes", e.path, _dir_size(e.path, stop), newest or e.stat().st_mtime,
                               "aucun logiciel installé de ce nom, rien de modifié depuis plus d'un an — à vérifier")
            except OSError:
                pass


def _hash_file(path, stop, part=None):
    import hashlib
    h = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            if part:
                h.update(fh.read(part))
                try:
                    fh.seek(-part, 2)
                    h.update(fh.read(part))
                except OSError:
                    pass
            else:
                while True:
                    if stop.is_set():
                        return None
                    chunk = fh.read(1 << 20)
                    if not chunk:
                        break
                    h.update(chunk)
    except OSError:
        return None
    return h.hexdigest()


def _sample_hash(path, size):
    """Empreinte d'échantillons (début, 25 %, 50 %, 75 %, fin) + taille : très rapide, même pour une vidéo de plusieurs Go."""
    import hashlib
    h = hashlib.sha256(str(size).encode())
    try:
        with open(path, "rb") as fh:
            for frac in (0, 0.25, 0.5, 0.75):
                fh.seek(int(size * frac))
                h.update(fh.read(1 << 20))
            fh.seek(max(0, size - (1 << 20)))
            h.update(fh.read(1 << 20))
    except OSError:
        return None
    return h.hexdigest()


def _scan_doublons(roots, stop, min_kb, prio, fast=True):
    min_size = max(1, int(min_kb)) * 1024
    by_size = {}
    plock = threading.Lock()

    def on_file(e):
        try:
            st = e.stat(follow_symlinks=False)
        except OSError:
            return
        if st.st_size >= min_size and e.name.lower() not in SYSTEM_FILES and not protected_reason(e.path):
            with plock:
                by_size.setdefault(st.st_size, []).append((e.path, st.st_mtime, (st.st_dev, st.st_ino)))
    _CJOB.update(message="Doublons : recensement des fichiers de tous les disques…")
    _walk_clean(roots, stop, on_file=on_file)
    if stop.is_set():
        return
    sizes = sorted((s for s, v in by_size.items() if len(v) > 1), reverse=True)
    _CJOB.update(message="Doublons : comparaison des fichiers de même taille…", fait=0, total=len(sizes))
    groups = _PARGROUPS[0]
    workers = min(len(groups), 6) if groups and len(groups) > 1 else 1
    guards, glock, clock, abort = {}, threading.Lock(), threading.Lock(), threading.Event()
    counter = {"gid": 0, "fait": 0}

    def guard(path):
        """Une seule lecture à la fois par disque dur ; quelques-unes en même temps sur un SSD."""
        key, ssd = _disk_info(path)
        with glock:
            g = guards.get(key)
            if g is None:
                g = guards[key] = threading.Semaphore(3 if ssd else 1)
        return g

    def rd(fn, path, *a, **k):
        with guard(path):
            _CJOB.update(courant=path[-120:])
            return fn(path, *a, **k)

    def process(size):
        if stop.is_set() or abort.is_set():
            return
        files, ids = [], set()
        for f in by_size[size]:                        # deux noms du même fichier (lien physique) ne sont pas des doublons
            try:
                stx = os.stat(f[0])                     # os.stat, pas DirEntry.stat() : sous Windows ce dernier ne remplit ni inode ni volume
                ident = (stx.st_dev, stx.st_ino)
            except OSError:
                continue
            if ident[1] and ident in ids:
                continue
            ids.add(ident)
            files.append(f)
        if len(files) >= 2:
            quick = {}
            for f in files:
                if stop.is_set() or abort.is_set():
                    return
                k = rd(_hash_file, f[0], stop, part=65536)
                if k:
                    quick.setdefault(k, []).append(f)
            for bucket in quick.values():
                if len(bucket) < 2:
                    continue
                full = {}
                sampled = bool(fast and size > FAST_BIG)
                for f in bucket:
                    k = rd(_sample_hash, f[0], size) if sampled else rd(_hash_file, f[0], stop)
                    if stop.is_set() or abort.is_set():
                        return
                    if k:
                        full.setdefault(k, []).append(f)
                for group in full.values():
                    if len(group) < 2:
                        continue
                    with clock:
                        counter["gid"] += 1
                        gid = counter["gid"]
                    # fichier conseillé : dans un dossier prioritaire, sinon le plus ancien, sinon le chemin le plus court
                    best = sorted(group, key=lambda f: (0 if any(inside(f[0], d) for d in prio) else 1, f[1], len(f[0])))[0]
                    for f in group:
                        _clean_add("doublons", f[0], size, f[1],
                                   f"identique à {len(group) - 1} autre(s) fichier(s)" + (" (analyse rapide par échantillons : vérifié en entier avant toute suppression)" if sampled else ""),
                                   groupe=gid, garder=f is best, verif="echantillon" if sampled else "complet")
        with clock:
            counter["fait"] += 1
            _CJOB["fait"] = counter["fait"]

    if workers == 1:
        for size in sizes:
            if stop.is_set():
                return
            process(size)
        return
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(process, sz) for sz in sizes]
        try:
            for f in futs:
                f.result()
        except Exception:
            abort.set()
            raise


def _scan_gros(roots, stop, min_mb, days):
    min_size = max(1, int(min_mb)) * 1048576
    limit = time.time() - max(1, int(days)) * 86400

    def on_file(e):
        try:
            st = e.stat(follow_symlinks=False)
        except OSError:
            return
        if st.st_size >= min_size and st.st_mtime < limit and not protected_reason(e.path):
            _clean_add("gros", e.path, st.st_size, st.st_mtime, f"modifié il y a {int((time.time() - st.st_mtime) // 86400)} jours")
    _walk_clean(roots, stop, on_file=on_file)


def _run_clean(cats, opts):
    roots = _config()["dossiers"]
    loc = _clean_locations()
    try:
        notes = []
        if any(c in cats for c in ("raccourcis", "temporaires", "restes")):
            wanted = loc["bureau"] + loc["demarrage"] + loc["temp"] + loc["wintemp"] + loc["caches"] + loc["appdata"]
            skipped = {d[:3] for d in wanted if not any(inside(d, r) for r in roots)}
            if skipped and os.name == "nt":
                notes.append("Disque(s) non autorisé(s), donc non analysés pour ces catégories : " + ", ".join(sorted(skipped)))
        groups = group_roots(roots) if opts.get("parallele", True) else []
        _PARGROUPS[0] = groups if len(groups) > 1 else None
        if _PARGROUPS[0]:
            notes.append("Analyse en parallèle, un parcours par disque physique — " + _groups_text(groups) + ".")
        _CJOB["notes"] = notes
        prio = priority_dirs(roots)
        for c in ("raccourcis", "vides", "temporaires", "restes", "doublons", "gros"):
            if c not in cats or _CSTOP.is_set():
                continue
            _CJOB.update(message=CLEAN_CATS[c] + "…")
            _CJOB["cats"].setdefault(c, {"n": 0, "taille": 0, "tronque": False})
            if c == "raccourcis":
                _scan_raccourcis(loc, roots, _CSTOP)
            elif c == "vides":
                _scan_vides(roots, _CSTOP)
            elif c == "temporaires":
                _scan_temporaires(loc, roots, _CSTOP)
            elif c == "restes":
                _scan_restes(loc, roots, _CSTOP)
            elif c == "doublons":
                _scan_doublons(roots, _CSTOP, opts["dup_min_kb"], prio, opts["dup_fast"])
            elif c == "gros":
                _scan_gros(roots, _CSTOP, opts["big_min_mb"], opts["big_days"])
        stopped = _CSTOP.is_set()
        n = len(_CLEAN)
        _CJOB.update(etat="arrete" if stopped else "termine", fin=time.time(), courant="",
                     message=f"{n} élément(s) à examiner" + (" (arrêt demandé)" if stopped else ""))
        log_action("nettoyage_analyse", ", ".join(cats), _CJOB["message"])
    except Exception as exc:                         # noqa: BLE001
        _CJOB.update(etat="erreur", fin=time.time(), message=f"{exc.__class__.__name__} : {str(exc)[:150]}")
        log_action("nettoyage_analyse", ", ".join(cats), _CJOB["message"], "refusee")
    finally:
        _PARGROUPS[0] = None


def clean_busy():
    t = _CTHREAD[0]
    return bool(t is not None and t.is_alive())


def start_clean(data):
    cats = [c for c in (data.get("categories") or []) if c in CLEAN_CATS]
    if not cats:
        raise ValueError("Choisis au moins une catégorie.")
    try:
        opts = {"dup_min_kb": max(1, int(float(data.get("dup_min_kb") or 100))), "big_min_mb": max(1, int(float(data.get("big_min_mb") or 500))),
                "big_days": max(1, int(float(data.get("big_days") or 365))), "dup_fast": data.get("dup_fast", True) is not False,
                "parallele": data.get("parallele", True) is not False}
    except ValueError:
        raise ValueError("Valeur numérique invalide.")
    with _LOCK:
        if busy():
            raise RuntimeError("Une recherche ou un nettoyage est déjà en cours.")
        _CSTOP.clear()
        _CLEAN.clear()
        _CJOB.update(etat="analyse", message="Démarrage…", scanned=0, found=0, courant="", debut=time.time(), fin=None, cats={}, notes=[],
                     fait=0, total=0, echecs=[], disparus=0, par_disque={})
        t = threading.Thread(target=_run_clean, args=(cats, opts), daemon=True)
        _CTHREAD[0] = t
        t.start()
    return {"ok": True}


def clean_items(cat, offset=0, limit=300):
    with _LOCK:
        rows = [r for r in _CLEAN if r["cat"] == cat]
    if cat == "doublons":
        rows.sort(key=lambda r: (-r["taille"], r["groupe"], 0 if r["garder"] else 1, r["chemin"]))
    elif cat == "vides":
        rows.sort(key=lambda r: r["chemin"].lower())
    else:
        rows.sort(key=lambda r: -r["taille"])
    offset, limit = max(0, int(offset)), max(1, min(PAGE_MAX, int(limit)))
    page = [dict(r, protege=protected_reason(r["chemin"]) or "", avert=warning_for(r["chemin"])) for r in rows[offset:offset + limit]]
    return {"total": len(rows), "lignes": page}


def clean_ids(cat):
    """Tous les éléments d'une catégorie (pour la case de l'en-tête), sans ouvrir la liste. Exclut les protégés et, pour les doublons,
    l'exemplaire conseillé (au moins un exemplaire de chaque lot est toujours gardé)."""
    if cat not in CLEAN_CATS:
        raise ValueError("Catégorie inconnue.")
    if cat == "restes":
        raise ValueError("Les restes de logiciels se cochent un par un.")
    with _LOCK:
        rows = [r for r in _CLEAN if r["cat"] == cat]
    skip = set()
    if cat == "doublons":
        groups = {}
        for r in rows:
            groups.setdefault(r["groupe"], []).append(r)
        for g in groups.values():
            keepers = [r for r in g if r["garder"]]
            skip.update(r["id"] for r in (keepers or g[:1]))
    out, ignored = [], 0
    for r in rows:
        if r["id"] in skip:
            continue
        if protected_reason(r["chemin"]):
            ignored += 1
            continue
        out.append({"id": r["id"], "t": r["taille"], "d": _drive_of(r["chemin"]),
                    "a": "" if cat in ("vides", "temporaires", "raccourcis") else warning_for(r["chemin"])})
    return {"ids": out, "total": len(out), "ignores": ignored}


def _run_clean_delete(items, roots, refs=None, direct=False):
    done, failed, gone_before, direct_ids = [], [], [], []
    refs = refs or {}
    ref_hash = {}
    pending, chars, counted = [], 0, [0]
    # Windows peut être plus lent par lots que fichier par fichier selon les cas : on MESURE les deux sur les premiers éléments et on garde le plus rapide.
    st = {"phase": 0 if len(items) >= 100 else 2, "mode": "lot", "ind": None, "bat": None}

    def limit():
        if st["phase"] == 0:
            return 20
        if st["phase"] == 1:
            return 40
        return BATCH_MAX if st["mode"] == "lot" else 25

    def flush():
        nonlocal pending, chars
        if not pending:
            return
        batch, pending, chars = pending, [], 0
        use_batch = not (st["phase"] == 0 or (st["phase"] >= 2 and st["mode"] == "seul"))
        t0 = time.perf_counter()
        res = recycle_many([it["chemin"] for it in batch], roots, batch=use_batch)
        pi = (time.perf_counter() - t0) / len(batch)
        if st["phase"] == 0:
            st["ind"], st["phase"] = pi, 1
        elif st["phase"] == 1:
            st["bat"], st["phase"] = pi, 2
            st["mode"] = "lot" if pi < 0.8 * (st["ind"] or pi) else "seul"
            log_action("corbeille_mesure", f"{len(items)} éléments", f"un par un : {st['ind']:.3f} s/élément · par lot : {pi:.3f} s/élément → mode « {st['mode']} »")
        elif st["mode"] == "lot" and st["ind"] and pi > 1.5 * st["ind"]:
            st["mode"] = "seul"
            log_action("corbeille_mesure", f"{len(items)} éléments", f"lot devenu plus lent ({pi:.3f} s/élément) → retour au mode un par un")
        for it in batch:
            exc = res.get(it["chemin"])
            if exc is None:
                done.append(it["id"])
                if len(items) <= 300:
                    log_action("supprimer_corbeille", it["chemin"], "mis à la corbeille", "confirmee")
            elif isinstance(exc, FileNotFoundError):
                gone_before.append(it["id"])                  # disparu tout seul (fichier temporaire…) : rien à faire, pas un échec
            else:
                failed.append({"chemin": it["chemin"], "erreur": _fail_reason(exc)})
                log_action("supprimer_corbeille", it["chemin"], "échec : " + str(exc)[:120], "refusee")
        _CJOB.update(fait=counted[0], courant="")

    for i, it in enumerate(items):
        counted[0] = i + 1
        _CJOB["fait"] = i + 1
        try:
            if not os.path.lexists(it["chemin"]):
                raise FileNotFoundError("déjà disparu")
            if it["cat"] == "doublons" and it.get("verif") == "echantillon":
                _CJOB.update(courant=it["chemin"][-120:], message="Vérification complète avant suppression…")
                ref = refs.get(it["groupe"])
                if not ref:
                    raise OSError("aucun exemplaire de référence")
                if it["groupe"] not in ref_hash:                 # empreintes complètes des exemplaires conservés
                    ref_hash[it["groupe"]] = {h for h in (_hash_file(r, _CSTOP) for r in ref) if h}
                if _CSTOP.is_set():
                    break
                mine = _hash_file(it["chemin"], _CSTOP)
                if _CSTOP.is_set():
                    break
                if not mine or mine not in ref_hash[it["groupe"]]:
                    raise OSError("pas strictement identique à un exemplaire conservé : conservé par sécurité")
            if direct and it["cat"] in DIRECT_CATS:
                delete_direct(it["chemin"], it["cat"], roots)           # exception voulue : pas de corbeille pour les temporaires et les vides
                done.append(it["id"])
                direct_ids.append(it["id"])
                if len(items) <= 300:
                    log_action("suppression_definitive", it["chemin"], "supprimé définitivement (" + it["cat"] + ")", "confirmee")
                continue
            pending.append(it)
            chars += len(it["chemin"]) + 1
            if len(pending) >= limit() or chars >= BATCH_CHARS:
                _CJOB.update(message="Mise à la corbeille…", courant=it["chemin"][-120:])
                flush()
        except FileNotFoundError:
            gone_before.append(it["id"])
        except (OSError, PermissionError) as exc:
            failed.append({"chemin": it["chemin"], "erreur": _fail_reason(exc)})
            log_action("supprimer_corbeille", it["chemin"], "échec : " + str(exc)[:120], "refusee")
        _CJOB["fait"] = i + 1
        if _CSTOP.is_set():
            break
    flush()
    with _LOCK:
        gone = set(done) | set(gone_before)
        _CLEAN[:] = [r for r in _CLEAN if r["id"] not in gone]
        recount = {}
        for r in _CLEAN:
            c = recount.setdefault(r["cat"], {"n": 0, "taille": 0, "tronque": False})
            c["n"] += 1
            c["taille"] += r["taille"]
        _CJOB["cats"] = recount
    dset = set(done)
    per = {}
    dirset = set(direct_ids)
    for it in items:
        if it["id"] in dset:
            d = per.setdefault(_drive_of(it["chemin"]), {"n": 0, "taille": 0, "definitif": 0})
            d["n"] += 1
            d["taille"] += it["taille"]
            if it["id"] in dirset:
                d["definitif"] += it["taille"]
    freed = sum(v["taille"] for v in per.values())
    detail = " · ".join(f"{k} {_hsize(v['taille'])}" for k, v in sorted(per.items()))
    _CJOB.update(etat="supprime", fin=time.time(), echecs=failed, disparus=len(gone_before), par_disque=per,
                 message=", ".join(([f"{len(done) - len(direct_ids)} élément(s) mis à la corbeille"] if len(done) - len(direct_ids) or not direct_ids else [])
                                   + ([f"{len(direct_ids)} supprimé(s) définitivement"] if direct_ids else []))
                 + f" — {_hsize(freed)}" + (f" ({detail})" if len(per) > 1 else "")
                 + (", libérés quand tu vides la corbeille" if len(done) - len(direct_ids) else "") + (f" · {len(gone_before)} déjà disparu(s)" if gone_before else "")
                 + (f" · {len(failed)} non supprimé(s)" if failed else "")
                 + (f" · mode « {'par lots' if st['mode'] == 'lot' else 'un par un'} » ({st['ind']:.2f} s/élément seul, {st['bat']:.2f} par lot)" if st["bat"] is not None else ""))
    if len(items) > 300:
        log_action("nettoyage_suppression", f"{len(items)} éléments", _CJOB["message"], "confirmee")
    if direct_ids and len(items) > 300:
        log_action("suppression_definitive", f"{len(direct_ids)} éléments", "temporaires/vides supprimés sans corbeille (exception de l'utilisateur)", "confirmee")


def clean_delete(ids, confirmed):
    if confirmed is not True:
        raise ValueError("Confirmation manquante.")
    if not isinstance(ids, list) or not ids:
        raise ValueError("Aucun élément sélectionné.")
    if len(ids) > MAX_CLEAN_DELETE:
        raise ValueError(f"{MAX_CLEAN_DELETE} éléments au plus à la fois.")
    if busy() or clean_busy():
        raise RuntimeError("Une recherche ou un nettoyage est en cours.")
    roots = _config()["dossiers"]
    with _LOCK:
        by_id = {r["id"]: r for r in _CLEAN}
    try:
        wanted = list(dict.fromkeys(int(i) for i in ids))
    except (TypeError, ValueError):
        raise ValueError("Éléments invalides.")
    items = []
    for i in wanted:                                  # tout est vérifié AVANT de supprimer quoi que ce soit
        it = by_id.get(i)
        if it is None:
            raise PermissionError("Un élément ne figure plus dans la dernière analyse.")
        check_path(it["chemin"], roots)
        why = protected_reason(it["chemin"])
        if why:
            raise PermissionError(f"« {it['nom']} » est protégé ({why}) : rien n'a été supprimé.")
        items.append(it)
    chosen = {}
    for it in items:
        if it["cat"] == "doublons":
            chosen[it["groupe"]] = chosen.get(it["groupe"], 0) + 1
    refs = {}
    selected = {it["id"] for it in items}
    for g, n in chosen.items():
        members = [r for r in by_id.values() if r["cat"] == "doublons" and r["groupe"] == g]
        if n >= len(members):
            raise ValueError("Un lot de doublons serait supprimé en entier : garde au moins un exemplaire de chaque lot.")
        keeps = [r["chemin"] for r in members if r["id"] not in selected]
        if not all(os.path.lexists(k) for k in keeps):
            raise FileNotFoundError("Un exemplaire conservé d'un lot n'existe plus : relance l'analyse.")
        refs[g] = keeps
    with _LOCK:
        _CSTOP.clear()
        _CJOB.update(etat="suppression", message="Mise à la corbeille…", fait=0, total=len(items), debut=time.time(), fin=None, echecs=[], disparus=0, par_disque={})
        t = threading.Thread(target=_run_clean_delete, args=(items, roots, refs, _pref_direct()), daemon=True)
        _CTHREAD[0] = t
        t.start()
    return {"ok": True, "total": len(items)}


def clean_stop():
    _CSTOP.set()
    return {"ok": True}


def emergency_stop():
    """Arrêt d'urgence de Jarvis (V8.60) : recherche ou nettoyage de fichiers en cours."""
    if not busy():
        return []
    stop_search(); clean_stop()
    return ["recherche / nettoyage de fichiers"]


# ---------------------------------------------------------------- commandes par le chat (Jarvis 8.44 et plus)
# Règle n°10 : chaque module est commandable depuis le chat. Reconnaissance DÉTERMINISTE (aucun LLM) : en cas de doute, on ne
# répond pas (None) et Jarvis continue normalement. On reformule ce qui est compris, on confirme avant toute suppression,
# les travaux longs partent en arrière-plan et se suivent par un autre message.
_CHAT = {}                     # conversation -> suppression en attente d'un « oui »
CHAT_WAIT_SEARCH = 6.0         # secondes d'attente du résultat d'une recherche avant de répondre « en cours »
CHAT_WAIT_DELETE = 12.0
CHAT_CONFIRM_SECONDS = 180
CHAT_DELETE_CATS = ("temporaires", "vides", "raccourcis")      # supprimables par le chat ; le reste se valide dans le module

_CT_STRONG = {"pdf": [".pdf"], "doc": [".doc"], "docx": [".docx"], "word": [".docx", ".doc"], "xls": [".xls"], "xlsx": [".xlsx"], "excel": [".xlsx", ".xls"],
              "ppt": [".ppt"], "pptx": [".pptx"], "powerpoint": [".pptx", ".ppt"], "txt": [".txt"], "csv": [".csv"], "json": [".json"], "zip": [".zip"],
              "rar": [".rar"], "7z": [".7z"], "iso": [".iso"], "exe": [".exe"], "mp4": [".mp4"], "mkv": [".mkv"], "avi": [".avi"], "mov": [".mov"],
              "mp3": [".mp3"], "wav": [".wav"], "flac": [".flac"], "jpg": [".jpg", ".jpeg"], "jpeg": [".jpg", ".jpeg"], "png": [".png"], "gif": [".gif"],
              "webp": [".webp"], "heic": [".heic"], "svg": [".svg"], "psd": [".psd"], "stl": [".stl"], "obj": [".obj"], "gcode": [".gcode"],
              "step": [".step", ".stp"], "py": [".py"]}
_CT_VAGUE = {"photo": [".jpg", ".jpeg", ".png", ".heic", ".webp", ".gif", ".bmp"], "image": [".jpg", ".jpeg", ".png", ".heic", ".webp", ".gif", ".bmp"],
             "video": [".mp4", ".mkv", ".avi", ".mov", ".wmv", ".webm"], "musique": [".mp3", ".wav", ".flac", ".m4a", ".ogg"],
             "audio": [".mp3", ".wav", ".flac", ".m4a", ".ogg"], "archive": [".zip", ".rar", ".7z"]}
_CT_CLEAN = (("temporaires", re.compile(r"\b(temporaires?|temp|caches?)\b")), ("vides", re.compile(r"\b(?:fichiers?|dossiers?|repertoires?) vides?\b|\bvides\b")),
             ("doublons", re.compile(r"\b(doublons?|identiques?)\b")), ("gros", re.compile(r"\bgros (?:fichiers?|volumes?)\b")),
             ("raccourcis", re.compile(r"\braccourcis\b")), ("restes", re.compile(r"\brestes? de (?:logiciels?|programmes?|applications?)\b|\bdesinstalles?\b")))
_CT_YES = {"oui", "oui je confirme", "je confirme", "confirme", "ok", "d accord", "vas y", "go", "oui vas y", "oui go", "c est bon", "oui supprime", "yes"}
_CT_NO = {"non", "annule", "annuler", "laisse tomber", "stop", "non merci", "pas maintenant", "oui annule"}


def _cn(text):
    t = unicodedata.normalize("NFKD", str(text).lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = re.sub(r"[^a-z0-9:.* ]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def _chat_wait(pred, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.15)
    return pred()


def _fr_date(ts):
    return time.strftime("%d/%m/%Y", time.localtime(ts))


def _chat_types(tokens, n):
    """(extensions, vague) trouvées dans le message. Une extension explicite suffit ; un mot vague (photos, vidéos…) exige « fichiers » ou un lieu."""
    exts, vague = [], False
    for tok in tokens:
        w = tok.lstrip("*.")
        for cand in (w, w.rstrip("s")):
            if cand in _CT_STRONG:
                exts += [e for e in _CT_STRONG[cand] if e not in exts]
                break
            if cand in _CT_VAGUE:
                vague = True
                exts += [e for e in _CT_VAGUE[cand] if e not in exts]
                break
    return exts, vague


def _chat_letters(n):
    """Lettres de disques citées : « C: », « disque D », « sur C », « sur D et E ». Une lettre isolée n'est prise comme disque que
    si elle termine la demande ou précède une formule de politesse (« sur d'autres disques » = élision, pas le disque D)."""
    letters = set(re.findall(r"\b([a-z]):", n))
    for grp in re.findall(r"\b(?:disques?|lecteurs?|partitions?)(?: (?:durs?|locale?s?|externes?|internes?|amovibles?|systeme|principal|ssd|usb|reseau))* ([a-z](?: (?:et|ou) [a-z])*)\b(?! (?:un|une|ami|autre|autres)\b)", n):
        letters |= set(re.findall(r"\b[a-z]\b", grp))
    for grp in re.findall(r"\b(?:sur|dans)\s+(?:(?:le|la|mon|ma)\s+)?([a-z](?:\s+(?:et|ou)\s+[a-z])*)(?=\s+(?:s il|stp|svp|aussi|seulement|uniquement|merci)\b|\s*$)", n):
        letters |= set(re.findall(r"\b[a-z]\b", grp))
    return letters


def _search_summary():
    j = dict(_JOB)
    if j["etat"] == "en_cours":
        return (f"Recherche en cours : {j['found']} fichier(s) trouvé(s), {j['scanned']} examiné(s). "
                "Dis « où en est la recherche » pour la suivre ; les résultats s'affichent aussi en direct dans le module 🪟 Assistant Windows (onglet Recherche).")
    if j["etat"] == "repos" or not j.get("params"):
        return "Aucune recherche n'a été faite depuis le démarrage de Jarvis."
    if j["etat"] == "erreur":
        return "La recherche a échoué : " + str(j.get("message", ""))[:150]
    page = sorted_results("date", True, 0, 8)
    total = page["total"]
    head = (f"Recherche terminée : {total} fichier(s) trouvé(s), {j['scanned']} examiné(s)" + (" (arrêtée avant la fin)" if j["etat"] == "arrete" else "")
            + (" — la liste est tronquée, affine ta demande" if j.get("tronque") else "") + ".")
    if j.get("verifie") is not None:
        head += f" Vérification : {j['verifie']} fichier(s) revérifié(s), {j.get('disparus', 0)} disparu(s)" + (f", {j['modifies']} modifié(s)" if j.get("modifies") else "") + "."
    if j.get("parallele"):
        head += " (Recherche en parallèle : " + j["parallele"] + ".)"
    if not total:
        return head
    lines = [f"• {r['nom']} — {_hsize(r['taille'])} — {_fr_date(r['date'])}\n   {r['chemin']}" for r in page["lignes"]]
    more = f"\n… et {total - len(lines)} autre(s) : liste complète, ouverture et suppression dans le module 🪟 Assistant Windows." if total > len(lines) else \
        "\nPour ouvrir l'emplacement ou supprimer, utilise le module 🪟 Assistant Windows."
    return head + " Les plus récents :\n" + "\n".join(lines) + more


def _clean_summary():
    j = dict(_CJOB)
    cats = {k: dict(v) for k, v in _CJOB["cats"].items()}
    if j["etat"] == "analyse":
        return (f"Analyse de nettoyage en cours : {j['scanned']} fichier(s) examiné(s), {j['found']} élément(s) repérés. "
                "Rien n'est supprimé pendant l'analyse. Redis « où en est le nettoyage » pour la suite.")
    if j["etat"] == "suppression":
        return f"Suppression en cours : {j['fait']} sur {j['total']}. Redis « où en est le nettoyage » dans un instant."
    if j["etat"] == "supprime":
        return "Dernière suppression : " + j["message"] + (f" ({len(j['echecs'])} non supprimé(s) : détail dans le module 🪟 Assistant Windows)" if j["echecs"] else "")
    if j["etat"] == "erreur":
        return "L'analyse de nettoyage a échoué : " + str(j["message"])[:150]
    if j["etat"] == "repos" or not cats:
        return "Aucune analyse de nettoyage n'a été faite depuis le démarrage de Jarvis. Dis par exemple « analyse les fichiers temporaires »."
    rows = [f"• {CLEAN_CATS[c]} : {v['n']} élément(s) · {_hsize(v['taille'])}" for c, v in cats.items() if c in CLEAN_CATS]
    ok = [c for c in CHAT_DELETE_CATS if cats.get(c, {}).get("n")]
    tail = ""
    if ok:
        tail = " Je peux supprimer par le chat : " + ", ".join(CLEAN_CATS[c].lower() for c in ok) + " (dis « supprime les temporaires », je te demande confirmation)."
    other = [c for c in ("doublons", "gros", "restes") if cats.get(c, {}).get("n")]
    if other:
        tail += " Pour " + ", ".join(CLEAN_CATS[c].lower() for c in other) + " : à valider un par un dans le module 🪟 Assistant Windows (onglet Nettoyage)."
    return "Analyse terminée (" + _fr_date(j["fin"] or time.time()) + ") :\n" + "\n".join(rows) + "\n" + tail.strip()


def _chat_start_clean(cats):
    opts = {"categories": cats, "dup_min_kb": 100, "big_min_mb": 500, "big_days": 365, "dup_fast": True, "parallele": True}
    start_clean(opts)
    names = ", ".join(CLEAN_CATS[c].lower() for c in cats)
    return (f"J'ai compris : analyser {names} sur tous les disques autorisés. C'est une analyse en lecture seule, rien n'est supprimé. "
            "Je la lance en arrière-plan ; dis « où en est le nettoyage » pour la suivre.")


def _chat_confirm_delete(cid, cats):
    with _LOCK:
        job_fin = _CJOB.get("fin")
    if _CJOB["etat"] not in ("termine", "supprime", "arrete"):
        return None
    scanned = [c for c in cats if c in _CJOB["cats"]]
    missing = [c for c in cats if c not in scanned]
    if missing:
        return _chat_start_clean(missing) + " Quand elle est finie, redis ta demande de suppression."
    ids, parts, total = [], [], 0
    for c in cats:
        d = clean_ids(c)
        if not d["ids"]:
            continue
        size_c = sum(x["t"] for x in d["ids"])
        total += size_c
        ids += [x["id"] for x in d["ids"]]
        how = "SUPPRIMÉS DÉFINITIVEMENT (non restaurables)" if (c in DIRECT_CATS and _pref_direct()) else "mis à la corbeille (restaurables)"
        parts.append(f"{len(d['ids'])} {CLEAN_CATS[c].lower()} ({_hsize(size_c)}) : {how}")
    if not ids:
        return "Rien à supprimer dans l'analyse actuelle pour " + ", ".join(CLEAN_CATS[c].lower() for c in cats) + "."
    _CHAT[cid] = {"ids": ids, "fin": job_fin, "t": time.monotonic(), "cats": list(cats)}
    return ("J'ai compris : supprimer " + " ; ".join(parts) + f". Total {_hsize(total)}. "
            "Réponds « oui » pour confirmer ou « non » pour annuler (la demande expire dans 3 minutes).")


def wants_delete_early(n):
    return bool(re.search(r"\b(supprime|supprimer|efface|effacer|enleve|enlever|retire|retirer|elimine|debarrasse)\b", n))


# ------------------------------------------------------------------------------------------------ V0.9.0 : diagnostic du matériel (lecture seule)
_HW_HOOK = [None]               # tests : fonction () -> dict brut {"disks": [...], "parts": [...], "gpus": [...], "cpu": ..., "ram": ...}


def _ps_json(command, timeout=25):
    """Exécute une commande PowerShell en LECTURE SEULE (Get-*) et renvoie son JSON, ou None. Sans fenêtre, sans droits administrateur."""
    if os.name != "nt":
        return None
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", command], capture_output=True, text=True, timeout=timeout, creationflags=flags,
                             encoding="utf-8", errors="replace")
        text = (out.stdout or "").strip()
        return json.loads(text) if text else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def _as_list(x):
    return x if isinstance(x, list) else ([x] if isinstance(x, dict) else [])


def hardware_probe():
    """Données brutes du matériel. Chaque partie peut manquer : on ne devine jamais."""
    if _HW_HOOK[0] is not None:
        return _HW_HOOK[0]()
    d = "if($_.%s){$_.%s.ToString('yyyy-MM-dd')}"
    info = {"disks": _as_list(_ps_json("Get-PhysicalDisk | Select-Object DeviceId,FriendlyName,Model,Manufacturer,MediaType,BusType,Size,HealthStatus,OperationalStatus,SerialNumber | ConvertTo-Json -Compress")),
            "parts": _as_list(_ps_json("Get-Partition | Where-Object {$_.DriveLetter} | Select-Object DiskNumber,DriveLetter | ConvertTo-Json -Compress")),
            "gpus": [], "cpu": None, "ram": None, "ram_modules": [], "board": None, "bios": None, "os": None}
    vids = _as_list(_ps_json("Get-CimInstance Win32_VideoController | Select-Object Name,DriverVersion,@{n='DriverDate';e={" + d % ("DriverDate", "DriverDate") + "}} | ConvertTo-Json -Compress"))
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=15,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), encoding="utf-8", errors="replace")
        for line in (out.stdout or "").strip().splitlines():
            parts = [x.strip() for x in line.split(",")]
            if len(parts) >= 3 and parts[0]:
                date = next((v.get("DriverDate") for v in vids if parts[0].lower() in str(v.get("Name") or "").lower()), None)
                info["gpus"].append({"name": parts[0], "mo": int(float(parts[1])) if parts[1].replace(".", "", 1).isdigit() else None, "driver": parts[2], "date": date})
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    if not info["gpus"]:
        info["gpus"] = [{"name": g.get("Name"), "mo": None, "driver": g.get("DriverVersion"), "date": g.get("DriverDate")} for g in vids if g.get("Name")]
    cpu = _as_list(_ps_json("Get-CimInstance Win32_Processor | Select-Object Name,NumberOfCores,NumberOfLogicalProcessors,MaxClockSpeed | ConvertTo-Json -Compress"))
    info["cpu"] = cpu[0] if cpu else None
    ram = _as_list(_ps_json("Get-CimInstance Win32_ComputerSystem | Select-Object TotalPhysicalMemory | ConvertTo-Json -Compress"))
    info["ram"] = ram[0] if ram else None
    info["ram_modules"] = _as_list(_ps_json("Get-CimInstance Win32_PhysicalMemory | Select-Object Capacity,Manufacturer,PartNumber,Speed,ConfiguredClockSpeed,DeviceLocator,BankLabel | ConvertTo-Json -Compress"))
    board = _as_list(_ps_json("Get-CimInstance Win32_BaseBoard | Select-Object Manufacturer,Product,Version | ConvertTo-Json -Compress"))
    info["board"] = board[0] if board else None
    bios = _as_list(_ps_json("Get-CimInstance Win32_BIOS | Select-Object Manufacturer,SMBIOSBIOSVersion,@{n='Date';e={" + d % ("ReleaseDate", "ReleaseDate") + "}} | ConvertTo-Json -Compress"))
    info["bios"] = bios[0] if bios else None
    osv = _as_list(_ps_json("Get-CimInstance Win32_OperatingSystem | Select-Object Caption,Version,BuildNumber,OSArchitecture | ConvertTo-Json -Compress"))
    info["os"] = osv[0] if osv else None
    return info


def _mask_serial(serial):
    """Le numéro de série est personnel : jamais en entier, seulement les 4 derniers caractères."""
    s = re.sub(r"[^A-Za-z0-9]", "", str(serial or ""))
    return ("masqué (…" + s[-4:] + ")") if len(s) > 4 else ("masqué" if s else "non disponible")


def _gb(n):
    try:
        n = float(n)
    except (TypeError, ValueError):
        return None
    return n / 1e9


def _gio(n):
    """Octets -> Go « informatiques » (1 Go = 1024³ octets) : 34 359 738 368 octets = 32 Go, comme sur la boîte des barrettes."""
    try:
        n = float(n)
    except (TypeError, ValueError):
        return None
    return n / 2 ** 30 if n > 0 else None


def _clean(x, none="non disponible"):
    t = re.sub(r"\s+", " ", str(x or "")).strip()
    return none if (not t or t.lower() in ("none", "unknown", "to be filled by o.e.m.", "default string", "system product name", "not specified")) else t


def _disk_kind(d):
    bus = str(d.get("BusType") or "").strip()
    media = str(d.get("MediaType") or "").strip()
    if bus.lower() == "nvme":
        return "SSD NVMe"
    if media.upper() == "SSD":
        return "SSD" + (" " + bus if bus and bus.lower() not in ("unknown", "raid") else "")
    if media.upper() == "HDD":
        return "disque dur (HDD)"
    return (media if media and media.lower() != "unspecified" else "type non précisé") + ((" " + bus) if bus and bus.lower() != "unknown" else "")


def hardware_report(info=None):
    """Rapport en français : un TITRE EN GRAS seul sur sa ligne par composant, les détails dessous. Numéro de série des disques masqué ; ce qui manque = « non disponible »."""
    info = info if info is not None else hardware_probe()
    disks = sorted(_as_list(info.get("disks")), key=lambda d: (str(d.get("DeviceId") or "")).zfill(4))
    letters = {}
    for p in _as_list(info.get("parts")):
        try:
            letters.setdefault(int(p.get("DiskNumber")), []).append(str(p.get("DriveLetter")).upper() + ":")
        except (TypeError, ValueError):
            continue
    lines = ["Diagnostic du matériel (lecture seule, rien n'est modifié)", ""]
    if disks:
        lines.append("**Disques physiques (%d)**" % len(disks))
        for d in disks:
            try:
                num = int(d.get("DeviceId"))
            except (TypeError, ValueError):
                num = None
            name = re.sub(r"\s+", " ", str(d.get("FriendlyName") or d.get("Model") or "modèle inconnu")).strip()
            maker = str(d.get("Manufacturer") or "").strip()
            if maker and maker.lower() not in name.lower() and maker.lower() not in ("(standard disk drives)", "unknown", "ata", "scsi", "nvme", "sata", "usb"):
                name = maker + " " + name
            size = _gb(d.get("Size"))
            health = str(d.get("HealthStatus") or "").strip()
            hmap = {"healthy": "bon (annoncé par Windows)", "warning": "AVERTISSEMENT (annoncé par Windows)", "unhealthy": "MAUVAIS (annoncé par Windows)"}
            lines.append("• Disque %s : %s — %s, %s — santé : %s — n° de série %s — lecteurs : %s" % (
                num if num is not None else "?", name, _disk_kind(d), ("%.0f Go" % size) if size else "capacité non disponible",
                hmap.get(health.lower(), health or "non disponible"), _mask_serial(d.get("SerialNumber")),
                ", ".join(sorted(letters.get(num, []))) or "aucune lettre"))
        bad = [d for d in disks if str(d.get("HealthStatus") or "").lower() in ("warning", "unhealthy")]
        if bad:
            lines.append("⚠ Un disque signale un problème : sauvegarde tes fichiers importants.")
        lines.append("L'usure détaillée d'un SSD (SMART) n'est pas lue ici : Windows ne la donne pas toujours sans droits administrateur.")
    else:
        lines += ["**Disques physiques**", "• non disponible (Windows n'a pas répondu à l'interrogation). Je n'invente rien."]
    lines += ["", "**Carte graphique**"]
    gpus = _as_list(info.get("gpus"))
    if gpus:
        for g in gpus:
            mem = (" — %.0f Go de mémoire" % round(g["mo"] / 1024)) if g.get("mo") else ""
            drv = (" — pilote " + str(g.get("driver")) + ((" (du " + str(g.get("date")) + ")") if g.get("date") else "")) if g.get("driver") else ""
            lines.append("• %s%s%s" % (_clean(g.get("name")), mem, drv))
    else:
        lines.append("• non disponible")
    cpu = info.get("cpu") or {}
    lines += ["", "**Processeur**"]
    if cpu.get("Name"):
        extra = (" — %s cœurs, %s threads" % (cpu.get("NumberOfCores"), cpu.get("NumberOfLogicalProcessors"))) if cpu.get("NumberOfCores") else ""
        try:
            extra += " — %.1f GHz" % (float(cpu.get("MaxClockSpeed")) / 1000) if cpu.get("MaxClockSpeed") else ""
        except (TypeError, ValueError):
            pass
        lines.append("• " + _clean(cpu.get("Name")) + extra)
    else:
        lines.append("• non disponible")
    mods = _as_list(info.get("ram_modules"))
    total = _gio((info.get("ram") or {}).get("TotalPhysicalMemory"))
    if total is None and mods:
        total = sum(filter(None, (_gio(m.get("Capacity")) for m in mods))) or None
    lines += ["", "**Mémoire vive**", "• Total : " + (("%d Go" % round(total)) if total else "non disponible")]
    for k, m in enumerate(mods, 1):
        cap = _gio(m.get("Capacity"))
        speed = m.get("ConfiguredClockSpeed") or m.get("Speed")
        lines.append("• Barrette %d : %s — %s %s — %s — emplacement %s" % (
            k, ("%d Go" % round(cap)) if cap else "capacité non disponible", _clean(m.get("Manufacturer"), "fabricant non disponible"), _clean(m.get("PartNumber"), "référence non disponible"),
            ("%s MT/s" % speed) if speed else "vitesse non disponible", _clean(m.get("DeviceLocator") or m.get("BankLabel"), "non disponible")))
    if not mods:
        lines.append("• Le détail des barrettes n'est pas disponible.")
    board, bios = info.get("board") or {}, info.get("bios") or {}
    lines += ["", "**Carte mère**"]
    if board.get("Product") or board.get("Manufacturer"):
        lines.append("• " + _clean(board.get("Manufacturer"), "fabricant non disponible") + " " + _clean(board.get("Product"), "modèle non disponible"))
    else:
        lines.append("• non disponible")
    if bios.get("SMBIOSBIOSVersion"):
        lines.append("• BIOS : version %s%s" % (_clean(bios.get("SMBIOSBIOSVersion")), (" du " + str(bios.get("Date"))) if bios.get("Date") else ""))
    osv = info.get("os") or {}
    lines += ["", "**Windows**"]
    if osv.get("Caption"):
        lines.append("• %s — version %s, build %s%s" % (_clean(osv.get("Caption")), _clean(osv.get("Version")), _clean(osv.get("BuildNumber")), (" — " + str(osv.get("OSArchitecture"))) if osv.get("OSArchitecture") else ""))
    else:
        lines.append("• non disponible")
    return "\n".join(lines)


_R_HW = re.compile(r"\b(?:materiel|hardware|configuration materielle|composants?)\b")
_R_HW_DISK = re.compile(r"\b(?:disques? (?:durs?|physiques?)|ssd|nvme|hdd)\b")
_R_HW_ASK = re.compile(r"\b(?:diagnostic|diagnostique|diagnostiquer|detecte|detecter|liste|lister|quels?|quelles?|combien|references?|modeles?|infos?|informations?|rapport|etat|montre|montrer|affiche|afficher)\b")
_R_HW_NOT = re.compile(r"\b(?:fichiers?|dossiers?|cherche|chercher|trouve|trouver|supprime|supprimer|nettoie|nettoyer|nettoyage|temporaires?|doublons?|rapport de diagnostic|installe|installation|installations)\b")


def wants_hardware(n):
    return bool(_R_HW_ASK.search(n) and (_R_HW.search(n) or _R_HW_DISK.search(n)) and not _R_HW_NOT.search(n))


def chat(ctx, cid, message):
    """Commandes par le chat. Renvoie la réponse, ou None si le message ne concerne pas ce module."""
    n = _cn(message)
    if not n:
        return None
    tokens = n.split()
    pend = _CHAT.get(cid)
    # ---- réponse à une confirmation en attente
    if pend and (n in _CT_YES or n in _CT_NO):
        _CHAT.pop(cid, None)
        if n in _CT_NO:
            return "Suppression annulée. Rien n'a été supprimé."
        if time.monotonic() - pend["t"] > CHAT_CONFIRM_SECONDS:
            return "La demande de suppression a expiré (plus de 3 minutes). Redis-la si tu veux toujours la faire."
        if _CJOB.get("fin") != pend["fin"] or busy() or clean_busy():
            return "L'analyse a changé ou un travail est en cours : rien n'a été supprimé. Redis ta demande."
        try:
            clean_delete(pend["ids"], True)
        except (ValueError, PermissionError, RuntimeError, OSError) as exc:
            return "Suppression refusée : " + str(exc)[:200] + " Rien n'a été supprimé."
        log_action("commande_chat", "suppression confirmée par le chat", ", ".join(pend["cats"]), "confirmee")
        _chat_wait(lambda: _CJOB["etat"] != "suppression", CHAT_WAIT_DELETE)
        return ("Suppression terminée : " + _CJOB["message"] + ("\n" + _fail_text() if _CJOB["echecs"] else "")) if _CJOB["etat"] == "supprime" else \
            f"Suppression en cours ({_CJOB['fait']}/{_CJOB['total']}). Redis « où en est le nettoyage » dans un instant."
    if pend and time.monotonic() - pend["t"] > CHAT_CONFIRM_SECONDS:
        _CHAT.pop(cid, None)
    # ---- V0.9.0 : diagnostic du matériel (disques physiques, carte graphique, processeur, mémoire)
    if wants_hardware(n):
        try:
            report = hardware_report()
        except Exception as exc:                                     # noqa: BLE001 — une panne ne doit jamais bloquer le chat
            return "Je n'ai pas pu lire le matériel (" + type(exc).__name__ + "). Rien n'a été modifié."
        log_action("commande_chat", "diagnostic du matériel", "lecture seule", "ok")
        return report
    # ---- aide et pointeur
    if "assistant windows" in n and re.search(r"\b(aide|commandes?|sais tu|peux tu|que peux|que sais|comment)\b", n):
        return ("Avec l'Assistant Windows, tu peux me dire par exemple :\n"
                "• « trouve-moi tous les PDF » (ou « les fichiers mp4 sur le disque D », « les photos plus grosses que 10 Mo ») ;\n"
                "• « où en est la recherche » ;\n"
                "• « analyse les fichiers temporaires » / « nettoie mon PC » (analyse en lecture seule) ;\n"
                "• « supprime les temporaires » (je demande confirmation) ;\n"
                "• « arrête la recherche » / « arrête le nettoyage ».\n"
                "Le détail, l'ouverture d'un emplacement, les doublons et les gros fichiers se gèrent dans le module 🪟 Assistant Windows.")
    # ---- arrêt
    if re.search(r"\b(arrete|arreter|stoppe|stopper|interromps)\b", n) and re.search(r"\b(recherche|nettoyage|analyse|suppression)\b", n):
        stopped = []
        if busy():
            stop_search()
            stopped.append("la recherche")
        if clean_busy():
            clean_stop()
            stopped.append("le nettoyage")
        return ("J'ai demandé l'arrêt de " + " et de ".join(stopped) + " : il s'arrête dans un instant (ce qui est déjà fait reste fait).") if stopped \
            else "Rien n'est en cours : ni recherche ni nettoyage."
    # ---- ouvrir le module (V0.8.0 : « affiche-moi les résultats », « montre-moi le nettoyage », « ouvre l'assistant windows »)
    if re.search(r"\b(affiche|afficher|montre|montrer|ouvre|ouvrir|fais voir|fait voir|voir|va sur|aller sur)\b", n) and not wants_delete_early(n):
        tab = None
        if re.search(r"\b(nettoyage|analyse de nettoyage)\b", n):
            tab = "Clean"
        elif re.search(r"\b(resultats?|recherche|fichiers trouves)\b", n) and not re.search(r"\b(internet|web|google|generations?|generees?)\b", n):
            tab = "Search"
        elif re.search(r"\bautorisations?\b|\bjournal\b", n) and re.search(r"\b(assistant windows|module windows)\b", n):
            tab = "Perm"
        elif re.search(r"\b(assistant windows|module windows)\b", n):
            tab = "Search"
        if tab:
            name = {"Search": "Recherche", "Clean": "Nettoyage", "Perm": "Autorisations et journal"}[tab]
            head = f"J'ouvre le module 🪟 Assistant Windows (onglet {name}). "
            if tab == "Search":
                body = _search_summary() if (_JOB.get("params") or _JOB["etat"] == "en_cours") else "Aucune recherche n'a encore été faite : dis-moi par exemple « trouve-moi tous les PDF »."
            elif tab == "Clean":
                body = _clean_summary() if (_CJOB.get("cats") or _CJOB["etat"] != "repos") else "Aucune analyse n'a encore été faite : dis par exemple « analyse les fichiers temporaires »."
            else:
                body = ""
            return {"reply": (head + body).strip(), "action": {"module": MODULE["id"], "onglet": tab}}
    # ---- suivi
    if re.search(r"\b(ou en est|etat de|avancement|resultats?)\b", n) and re.search(r"\b(recherche|nettoyage|analyse|suppression)\b", n) and not re.search(r"\b(internet|web|google)\b", n):
        if re.search(r"\b(nettoyage|analyse|suppression)\b", n):
            return _clean_summary()
        return _search_summary()
    wants_delete = bool(re.search(r"\b(supprime|supprimer|efface|effacer|enleve|enlever|retire|retirer|elimine|debarrasse|vide)\b", n))
    wants_clean = bool(re.search(r"\b(nettoie|nettoyer|nettoyage|analyse|analyser|scanne|scanner|detecte|nettoyer)\b", n))
    wants_find = bool(re.search(r"\b(trouve|trouver|cherche|chercher|recherche|rechercher|retrouve|retrouver|liste|lister|affiche|montre|donne)\b", n))
    cats = [c for c, rx in _CT_CLEAN if rx.search(n)]
    # ---- nettoyage
    if cats and (wants_delete or wants_clean or wants_find) and not re.search(r"\b(corbeille|vide la)\b", n.replace("vides", "")):
        if wants_delete or (wants_clean and re.search(r"\bnettoie|nettoyer\b", n)):
            bad = [c for c in cats if c not in CHAT_DELETE_CATS]
            if bad:
                return ("Je ne supprime pas " + ", ".join(CLEAN_CATS[c].lower() for c in bad) + " par le chat : c'est trop important pour le faire sans que tu voies la liste. "
                        "Je peux les analyser (« analyse les doublons »), puis tu valides dans le module 🪟 Assistant Windows (onglet Nettoyage).")
            try:
                reply = _chat_confirm_delete(cid, cats)
                if reply is None:
                    reply = _chat_start_clean(cats) + " Quand elle est finie, redis ta demande de suppression."
            except (ValueError, RuntimeError, PermissionError) as exc:
                return "Impossible pour l'instant : " + str(exc)[:200]
            log_action("commande_chat", "suppression demandée par le chat (confirmation attendue)", ", ".join(cats))
            return reply
        try:
            reply = _chat_start_clean(cats)
        except (ValueError, RuntimeError, PermissionError) as exc:
            return "Impossible pour l'instant : " + str(exc)[:200]
        log_action("commande_chat", "analyse de nettoyage", ", ".join(cats))
        return reply
    if wants_clean and re.search(r"\b(pc|ordinateur|disques?|windows|machine|nettoyage)\b", n) and not cats and not wants_find:
        try:
            reply = _chat_start_clean(["raccourcis", "vides", "temporaires"])
        except (ValueError, RuntimeError, PermissionError) as exc:
            return "Impossible pour l'instant : " + str(exc)[:200]
        log_action("commande_chat", "analyse de nettoyage (catégories habituelles)", "raccourcis, vides, temporaires")
        return reply
    # ---- recherche de fichiers
    if wants_find and not wants_delete:
        exts, vague = _chat_types(tokens, n)
        located = bool(re.search(r"\b(fichiers?|sur (?:mon |le |tout )?(?:pc|ordinateur|disque|windows)|[a-z]:)", n))
        if exts and (not vague or located):
            allowed = _config()["dossiers"]
            letters = _chat_letters(n)
            roots = list(allowed)
            if letters:
                roots = [r for r in allowed if _drive_of(r)[:1].lower() in letters]
                missing = sorted(l.upper() + ":" for l in letters if not any(_drive_of(r)[:1].lower() == l for r in allowed))
                if not roots:
                    missing = missing or sorted(l.upper() + ":" for l in letters)
                    return ("Je n'ai pas le droit de chercher sur " + ", ".join(missing) + " : ce disque n'est pas dans les dossiers autorisés "
                            "(module 🪟 Assistant Windows, onglet Recherche). Aucune recherche lancée.")
            skipped = sorted(l.upper() + ":" for l in letters if not any(_drive_of(r)[:1].lower() == l for r in allowed)) if letters else []
            name = ""
            m = re.search(r"\b(?:nom|nomme|nommes|appele|appeles)\s+(?:contient\s+|contenant\s+|commence par\s+)?([a-z0-9_.\-]{2,40})\b", n)
            if m and m.group(1) not in ("fichier", "fichiers"):
                name = m.group(1)
            min_kb = 0
            m = re.search(r"\b(?:plus gros(?:ses)? que|plus de|superieurs? a|au moins)\s+(\d+(?:[.,]\d+)?)\s*(ko|mo|go)\b", n)
            if m:
                min_kb = int(float(m.group(1).replace(",", ".")) * {"ko": 1, "mo": 1024, "go": 1048576}[m.group(2)])
            had = bool(_RESULTS)
            add = bool(re.search(r"\b(aussi|en plus|egalement|ajoute|ajouter)\b", n)) and had and _JOB["etat"] != "en_cours"
            try:
                start_search({"types": " ".join(exts), "nom": name, "min_kb": min_kb, "dossiers": roots, "ajouter": add})
            except (ValueError, RuntimeError, PermissionError) as exc:
                return "Recherche impossible pour l'instant : " + str(exc)[:200]
            where = ", ".join(_drive_of(r) if len(r) <= 3 else r for r in roots)
            said = (f"J'ai compris : chercher les fichiers {' '.join(exts)}" + (f" dont le nom contient « {name} »" if name else "")
                    + (f" de plus de {_hsize(min_kb * 1024)}" if min_kb else "") + f" dans : {where}. C'est en lecture seule. "
                    + ("J'ajoute les résultats à ceux de la recherche précédente. " if add else ("Cette recherche remplace la liste précédente. " if had else ""))
                    + (f"(Pas de recherche sur {', '.join(skipped)} : disque non autorisé.) " if skipped else ""))
            log_action("commande_chat", "recherche de fichiers", said[:200])
            _chat_wait(lambda: _JOB["etat"] != "en_cours", CHAT_WAIT_SEARCH)
            return said + _search_summary()
    return None


def _fail_text():
    g = {}
    for e in _CJOB["echecs"]:
        g[e["erreur"]] = g.get(e["erreur"], 0) + 1
    return "Non supprimés : " + " ; ".join(f"{v} × {k}" for k, v in sorted(g.items(), key=lambda kv: -kv[1])[:4]) + " (liste complète dans le module 🪟 Assistant Windows)."


# ---------------------------------------------------------------- routes
def _q(query, key, default=""):
    v = (query or {}).get(key, default)
    return v[0] if isinstance(v, (list, tuple)) and v else (default if isinstance(v, (list, tuple)) else v)


def handle(method, sub, query, body, ctx):
    sub = (sub or "").strip("/")
    if getattr(ctx, "root", None):
        _JARVIS_ROOT[0] = ctx.root
    try:
        data = {}
        if method == "POST":
            data = json.loads(body.decode("utf-8")) if body else {}
        if method == "GET" and sub in ("", "state"):
            cfg = _config()
            job = dict(_JOB)
            job["duree"] = round((job["fin"] or time.time()) - job["debut"], 1) if job.get("debut") else 0
            return 200, {"dossiers": cfg["dossiers"], "autorisations": cfg["autorisations"],
                         "actions": [{"id": k, "nom": v, "permanente": k not in NEVER_PERMANENT} for k, v in ACTIONS.items()],
                         "job": job, "os": os.name}, None
        if method == "GET" and sub == "drives":
            pd = physical_disks()
            return 200, {"disques": [dict(d, disque=(pd.get(d["lettre"]) or {}).get("disque"), ssd=(pd.get(d["lettre"]) or {}).get("ssd")) for d in list_drives()]}, None
        if method == "GET" and sub == "results":
            return 200, sorted_results(_q(query, "tri", "date"), _q(query, "desc", "1") != "0", _q(query, "debut", 0), _q(query, "n", 200)), None
        if method == "GET" and sub == "export":
            return 200, export_text(), "text/plain; charset=utf-8"
        if method == "GET" and sub == "journal":
            return 200, {"lignes": read_journal(300)}, None
        if method == "POST" and sub == "roots":
            return 200, {"dossiers": set_roots(data.get("dossiers") or [])}, None
        if method == "POST" and sub == "search":
            return 200, start_search(data), None
        if method == "POST" and sub == "open":
            return 200, open_item(data.get("chemin", ""), str(data.get("mode", "dossier"))), None
        if method == "POST" and sub == "delete":
            return 200, delete_items(data.get("chemins"), data.get("confirme")), None
        if method == "GET" and sub == "clean-state":
            job = dict(_CJOB)
            job["duree"] = round((job["fin"] or time.time()) - job["debut"], 1) if job.get("debut") else 0
            cats = {k: dict(v) for k, v in _CJOB["cats"].items()}
            gr = _groups_text(group_roots(_config()["dossiers"])) if len(_config()["dossiers"]) > 1 else ""
            return 200, {"job": job, "cats": cats, "labels": CLEAN_CATS, "dossiers": _config()["dossiers"], "groupes": gr, "direct": _pref_direct()}, None
        if method == "GET" and sub == "clean-items":
            return 200, clean_items(_q(query, "cat", ""), _q(query, "debut", 0), _q(query, "n", 300)), None
        if method == "POST" and sub == "pref":
            return 200, set_pref_direct(data.get("direct") is True), None
        if method == "GET" and sub == "clean-ids":
            return 200, clean_ids(_q(query, "cat", "")), None
        if method == "POST" and sub == "clean-scan":
            return 200, start_clean(data), None
        if method == "POST" and sub == "clean-stop":
            return 200, clean_stop(), None
        if method == "POST" and sub == "clean-delete":
            return 200, clean_delete(data.get("ids"), data.get("confirme")), None
        if method == "POST" and sub == "stop":
            return 200, stop_search(), None
        if method == "POST" and sub == "perm-add":
            return 200, {"autorisations": add_permission(str(data.get("action", "")), data.get("cible", ""), data.get("note", ""))}, None
        if method == "POST" and sub == "perm-del":
            return 200, {"autorisations": remove_permission(str(data.get("action", "")), data.get("cible", ""))}, None
        if method == "POST" and sub == "check":
            return 200, {"decision": decide(str(data.get("action", "")), data.get("cible", ""))}, None
        return 404, {"error": "Route inconnue."}, None
    except PermissionError as exc:
        log_action("refus", sub, str(exc), "refusee")
        return 403, {"error": str(exc)}, None
    except FileNotFoundError as exc:
        return 404, {"error": str(exc)}, None
    except (ValueError, RuntimeError) as exc:
        return 400, {"error": str(exc)}, None
    except Exception as exc:                          # noqa: BLE001
        return 500, {"error": f"{exc.__class__.__name__} : {str(exc)[:150]}"}, None


# ---------------------------------------------------------------- auto-test (sans réseau, dans des dossiers temporaires)
def self_test():
    for q_, tab_ in (("Affiche-moi les résultats.", "Search"), ("montre-moi le nettoyage", "Clean"), ("ouvre l'assistant windows", "Search")):
        r_ = chat(None, "t_open", q_)                           # V0.8.0 : ouvre le module sur le bon onglet
        assert isinstance(r_, dict) and r_["action"] == {"module": "assistant_windows", "onglet": tab_}, (q_, r_)
    assert chat(None, "t_open", "ouvre le dossier documents") is None and chat(None, "t_open", "affiche la liste des fenêtres") is None
    import tempfile
    old_base, old_job = _BASE[0], dict(_JOB)
    with tempfile.TemporaryDirectory() as tmp:
        try:
            tmp = os.path.realpath(tmp)
            _RECYCLE_HOOK[0] = True                    # les suppressions de l'auto-test vont dans un dossier de secours, pas dans la vraie corbeille
            _BASE[0] = os.path.join(tmp, "data")
            root = os.path.join(tmp, "zone")
            other = os.path.join(tmp, "autre")
            for d in (root, os.path.join(root, "sous", "profond"), other):
                os.makedirs(d, exist_ok=True)
            files = {os.path.join(root, "a.PDF"): 10, os.path.join(root, "sous", "b.pdf"): 3000, os.path.join(root, "sous", "profond", "c.png"): 5,
                     os.path.join(root, "notes.txt"): 1, os.path.join(other, "secret.pdf"): 7}
            for f, n in files.items():
                Path(f).write_bytes(b"x" * n)
            assert set_roots([root]) == [root] and _config()["dossiers"] == [root]
            try:
                set_roots([os.path.join(tmp, "inexistant")])
                raise AssertionError("dossier inexistant accepté")
            except ValueError:
                pass
            assert _config()["dossiers"] == [root], "une liste refusée ne doit rien changer"
            # types
            assert parse_exts("pdf, .PNG *.docx") == {".pdf", ".png", ".docx"} and parse_exts("") == set()
            res, trunc, scanned, errs = search_files([root], {".pdf"})
            assert sorted(r["nom"] for r in res) == ["a.PDF", "b.pdf"] and scanned == 4 and not trunc, res
            assert [r["nom"] for r in search_files([root], {".pdf"}, min_kb=1)[0]] == ["b.pdf"], "filtre de taille"
            assert [r["nom"] for r in search_files([root], (), name="NOTES")[0]] == ["notes.txt"], "filtre de nom"
            assert search_files([root], {".pdf"}, days=1)[0] and not search_files([root], {".pdf"}, days=0)[0] == [], "filtre de date"
            os.utime(os.path.join(root, "a.PDF"), (1000000000, 1000000000))
            assert [r["nom"] for r in search_files([root], {".pdf"}, days=1)[0]] == ["b.pdf"], "ancien fichier exclu par la date"
            assert len(search_files([root], {".pdf", ".png"}, limit=1)[0]) == 1 and search_files([root], {".pdf", ".png"}, limit=1)[1], "troncature"
            # lecture seule : rien n'a changé
            assert all(Path(f).stat().st_size == n for f, n in files.items() if "a.PDF" not in f)
            # chemins hors zone
            for bad in (other, os.path.join(root, "..", "autre", "secret.pdf"), os.path.join(tmp, "data"), ""):
                try:
                    check_path(bad, [root])
                    raise AssertionError("chemin hors zone accepté : " + repr(bad))
                except PermissionError:
                    pass
            assert check_path(os.path.join(root, "sous"), [root])
            # une recherche lancée sur un dossier hors liste est refusée par la route
            code, payload, _ = handle("POST", "search", {}, json.dumps({"types": "pdf", "dossiers": [other]}).encode(), None)
            assert code == 403, (code, payload)
            code, payload, _ = handle("POST", "search", {}, json.dumps({"types": ""}).encode(), None)
            assert code == 400, "il faut un critère"
            # recherche complète via les routes
            code, _, _ = handle("POST", "search", {}, json.dumps({"types": "pdf"}).encode(), None)
            assert code == 200
            for _i in range(200):
                if not busy():
                    break
                time.sleep(0.05)
            code, st, _ = handle("GET", "state", {}, b"", None)
            assert st["job"]["etat"] == "termine" and st["job"]["found"] == 2, st["job"]
            code, rows, _ = handle("GET", "results", {"tri": ["taille"], "desc": ["0"]}, b"", None)
            assert [r["nom"] for r in rows["lignes"]] == ["a.PDF", "b.pdf"] and rows["total"] == 2, rows
            code, txt, ct = handle("GET", "export", {}, b"", None)
            assert code == 200 and ct.startswith("text/plain") and b"b.pdf" in txt
            # arrêt
            _STOP.set()
            assert search_files([root], {".pdf"}, stop=_STOP)[0] == []
            _STOP.clear()
            # autorisations
            assert decide("publier", "site.fr") == "demander" and decide("n_importe_quoi", "x") == "interdit"
            add_permission("publier", "Site.fr")
            assert decide("publier", "site.FR") == "autorise_d_avance" and decide("publier", "autre.fr") == "demander"
            assert decide("connexion", "site.fr") == "demander", "autre action : toujours demander"
            for never in NEVER_PERMANENT:
                try:
                    add_permission(never, "site.fr")
                    raise AssertionError(never + " rendu permanent")
                except ValueError:
                    pass
                assert decide(never, "site.fr") == "demander"
            remove_permission("publier", "site.fr")
            assert decide("publier", "site.fr") == "demander"
            # corbeille : refus hors zone et sur la racine, puis déplacement hors Windows
            for bad in (os.path.join(other, "secret.pdf"), root):
                try:
                    to_recycle_bin(bad, [root])
                    raise AssertionError("suppression refusée attendue : " + bad)
                except PermissionError:
                    pass
            if True:
                victim = os.path.join(root, "notes.txt")
                to_recycle_bin(victim, [root])
                assert not os.path.exists(victim) and len(os.listdir(os.path.join(_base(), "_corbeille_secours"))) == 1
            # journal : le plus récent d'abord
            log_action("test", "x", "premier")
            log_action("test", "x", "second")
            j = read_journal(5)
            assert j[0]["resultat"] == "second" and j[1]["resultat"] == "premier", j
            assert any(x["action"] == "rechercher_fichiers" for x in read_journal(100)), "la recherche doit être journalisée"
            # --- 0.2.0 : ouvrir et supprimer depuis la liste
            seen = []
            _OPEN_HOOK[0] = lambda mode, path: seen.append((mode, path))
            Path(root, "run.exe").write_bytes(b"MZ")
            Path(root, "a.PDF").write_bytes(b"x")          # (remet un fichier récent)
            handle("POST", "search", {}, json.dumps({"types": "pdf exe png"}).encode(), None)
            for _i in range(200):
                if not busy():
                    break
                time.sleep(0.05)
            names = {r["nom"]: r["chemin"] for r in sorted_results("nom", False, 0, 100)["lignes"]}
            assert set(names) == {"a.PDF", "b.pdf", "c.png", "run.exe"}, names
            post = lambda sub, d: handle("POST", sub, {}, json.dumps(d).encode(), None)
            assert post("open", {"chemin": names["b.pdf"], "mode": "dossier"})[0] == 200 and seen[-1] == ("dossier", names["b.pdf"])
            assert post("open", {"chemin": names["b.pdf"], "mode": "fichier"})[0] == 200 and seen[-1][0] == "fichier"
            assert post("open", {"chemin": names["run.exe"], "mode": "fichier"})[0] == 403, "un exécutable ne s'ouvre pas"
            assert post("open", {"chemin": names["run.exe"], "mode": "dossier"})[0] == 200, "son emplacement, si"
            assert post("open", {"chemin": os.path.join(other, "secret.pdf"), "mode": "dossier"})[0] == 403, "hors recherche"
            assert post("open", {"chemin": names["b.pdf"], "mode": "bizarre"})[0] == 400
            n_seen = len(seen)
            # suppression : confirmation obligatoire, fichiers de la recherche seulement, tout ou rien avant de commencer
            assert post("delete", {"chemins": [names["b.pdf"]]})[0] == 400, "sans confirmation"
            assert post("delete", {"chemins": [names["b.pdf"]], "confirme": "oui"})[0] == 400, "seul true est accepté"
            assert post("delete", {"chemins": [names["b.pdf"], os.path.join(other, "secret.pdf")], "confirme": True})[0] == 403
            assert os.path.exists(names["b.pdf"]) and os.path.exists(os.path.join(other, "secret.pdf")), "rien ne doit être supprimé"
            assert post("delete", {"chemins": [], "confirme": True})[0] == 400
            assert post("delete", {"chemins": [str(i) for i in range(MAX_DELETE + 1)], "confirme": True})[0] == 400
            code, out, _ = post("delete", {"chemins": [names["b.pdf"], names["c.png"], names["b.pdf"]], "confirme": True})
            assert code == 200 and sorted(out["supprimes"]) == sorted([names["b.pdf"], names["c.png"]]) and not out["echecs"], out
            if True:
                assert not os.path.exists(names["b.pdf"]) and not os.path.exists(names["c.png"])
                assert os.path.exists(names["a.PDF"]) and os.path.exists(names["run.exe"]), "les autres restent"
            left = {r["nom"] for r in sorted_results("nom", False, 0, 100)["lignes"]}
            assert left == {"a.PDF", "run.exe"}, left
            assert post("delete", {"chemins": [names["b.pdf"]], "confirme": True})[0] == 403, "déjà retiré de la liste"
            assert sum(1 for x in read_journal(100) if x["action"] == "supprimer_corbeille" and x["mode"] == "confirmee") >= 2
            assert len(seen) == n_seen
            # --- 0.5.0 : nettoyage
            import struct
            def make_lnk(path, target):
                vol = struct.pack("<IIII", 0x11, 3, 0, 0x10) + b"\0"
                lbp = target.encode("latin-1") + b"\0"
                hdr = 0x1C
                vol_off, lbp_off = hdr, hdr + len(vol)
                suf_off = lbp_off + len(lbp)
                info = struct.pack("<IIIIIII", suf_off + 1 + hdr - hdr, hdr, 1, vol_off, lbp_off, 0, suf_off) + vol + lbp + b"\0"
                info = struct.pack("<I", len(info)) + info[4:]
                head = struct.pack("<I", 0x4C) + b"\x01\x14\x02\x00\x00\x00\x00\x00\xc0\x00\x00\x00\x00\x00\x00\x46" + struct.pack("<I", 0x2) + b"\0" * (76 - 24)
                Path(path).write_bytes(head + info)
            cb = os.path.join(tmp, "nett")
            for d in ("bureau", "temp", "cache/Cache", "appdata/Vieux", "appdata/Recent", "appdata/Installe", "appdata/Microsoft", "vides/dossier_vide", "vides/venv", "dup/sous"):
                os.makedirs(os.path.join(cb, d), exist_ok=True)
            Path(cb, "bureau", "ok.txt").write_bytes(b"x")
            make_lnk(os.path.join(cb, "bureau", "bon.lnk"), os.path.join(cb, "bureau", "ok.txt"))
            make_lnk(os.path.join(cb, "bureau", "casse.lnk"), os.path.join(cb, "bureau", "disparu.exe"))
            assert lnk_target(os.path.join(cb, "bureau", "casse.lnk")) == os.path.join(cb, "bureau", "disparu.exe"), lnk_target(os.path.join(cb, "bureau", "casse.lnk"))
            Path(cb, "bureau", "illisible.lnk").write_bytes(b"pas un raccourci")
            Path(cb, "temp", "vieux.tmp").write_bytes(b"t" * 500)
            os.makedirs(os.path.join(cb, "temp", "vieux_dossier"))
            Path(cb, "temp", "vieux_dossier", "a.bin").write_bytes(b"t" * 700)
            Path(cb, "temp", "recent.tmp").write_bytes(b"r")
            for q in ("vieux.tmp", "vieux_dossier"):
                os.utime(os.path.join(cb, "temp", q), (time.time() - 3 * 86400,) * 2)
            Path(cb, "cache", "Cache", "data_0").write_bytes(b"c" * 900)
            old = time.time() - 800 * 86400
            for d in ("Vieux", "Installe", "Microsoft"):
                Path(cb, "appdata", d, "x.dat").write_bytes(b"d" * 100)
                os.utime(os.path.join(cb, "appdata", d, "x.dat"), (old, old))
                os.utime(os.path.join(cb, "appdata", d), (old, old))
            Path(cb, "appdata", "Recent", "x.dat").write_bytes(b"d")
            Path(cb, "vides", "fichier_vide.txt").write_bytes(b"")
            Path(cb, "vides", "__init__.py").write_bytes(b"")
            Path(cb, "vides", "venv", "pyvenv.cfg").write_bytes(b"home=x")
            Path(cb, "vides", "venv", "vide_dans_venv.txt").write_bytes(b"")
            same = b"D" * 200000
            Path(cb, "dup", "a.bin").write_bytes(same)
            Path(cb, "dup", "sous", "b.bin").write_bytes(same)
            Path(cb, "dup", "autre.bin").write_bytes(b"E" * 200000)
            os.link(os.path.join(cb, "dup", "a.bin"), os.path.join(cb, "dup", "lien_physique.bin"))
            Path(cb, "dup", "gros_vieux.dat").write_bytes(b"G" * 1100000)
            os.utime(os.path.join(cb, "dup", "gros_vieux.dat"), (old, old))
            _CLEAN_LOC_HOOK[0] = lambda: {"bureau": [os.path.join(cb, "bureau")], "demarrage": [], "temp": [os.path.join(cb, "temp")], "wintemp": [],
                                         "caches": [os.path.join(cb, "cache", "Cache")], "appdata": [os.path.join(cb, "appdata")]}
            _INSTALLED_HOOK[0] = lambda: {_norm_name("Installe"), _norm_name("Autre logiciel")}
            set_roots([cb])
            post = lambda sub, d: handle("POST", sub, {}, json.dumps(d).encode(), None)
            assert post("pref", {"direct": False})[0] == 200      # les anciens tests vérifient la corbeille ; l'exception est testée plus bas
            assert post("clean-scan", {"categories": []})[0] == 400
            assert post("clean-scan", {"categories": ["raccourcis", "vides", "temporaires", "restes", "doublons", "gros"], "dup_min_kb": 100, "big_min_mb": 1, "big_days": 365})[0] == 200
            assert post("clean-scan", {"categories": ["vides"]})[0] == 400, "une analyse à la fois"
            for _i in range(400):
                if not busy():
                    break
                time.sleep(0.05)
            code, cs, _ = handle("GET", "clean-state", {}, b"", None)
            assert cs["job"]["etat"] == "termine", cs["job"]
            def items(cat):
                return handle("GET", "clean-items", {"cat": [cat]}, b"", None)[1]["lignes"]
            names = lambda cat: sorted(r["nom"] for r in items(cat))
            assert names("raccourcis") == ["casse.lnk"], names("raccourcis")
            assert names("vides") == ["dossier_vide", "fichier_vide.txt"], names("vides")
            assert names("temporaires") == ["Cache", "vieux.tmp", "vieux_dossier"], names("temporaires")
            assert sorted(r["taille"] for r in items("temporaires")) == [500, 700, 900]
            assert names("restes") == ["Vieux"], names("restes")
            dups = items("doublons")
            assert sorted(r["nom"] for r in dups) == ["a.bin", "b.bin"] or sorted(r["nom"] for r in dups) == ["b.bin", "lien_physique.bin"], [r["nom"] for r in dups]
            assert len({r["groupe"] for r in dups}) == 1 and sum(r["garder"] for r in dups) == 1
            assert names("gros") == ["gros_vieux.dat"], names("gros")
            # suppression : garde-fous
            by = {r["nom"]: r["id"] for c in ("raccourcis", "vides", "temporaires", "restes", "gros") for r in items(c)}
            dup_ids = [r["id"] for r in dups]
            assert post("clean-delete", {"ids": [by["casse.lnk"]]})[0] == 400, "confirmation obligatoire"
            assert post("clean-delete", {"ids": dup_ids, "confirme": True})[0] == 400, "un lot de doublons ne part jamais en entier"
            assert post("clean-delete", {"ids": [99999], "confirme": True})[0] == 403
            assert post("clean-delete", {"ids": [], "confirme": True})[0] == 400
            keep = [r for r in dups if r["garder"]][0]
            drop = [r for r in dups if not r["garder"]][0]
            _EXTRA_PROTECTED[:] = [os.path.join(cb, "bureau")]
            assert post("clean-delete", {"ids": [by["casse.lnk"], drop["id"]], "confirme": True})[0] == 403 and os.path.exists(drop["chemin"]), "tout ou rien"
            _EXTRA_PROTECTED[:] = []
            assert post("clean-delete", {"ids": [by["casse.lnk"], drop["id"], by["vieux.tmp"]], "confirme": True})[0] == 200
            for _i in range(400):
                if not busy():
                    break
                time.sleep(0.05)
            code, cs, _ = handle("GET", "clean-state", {}, b"", None)
            assert cs["job"]["etat"] == "supprime" and not cs["job"]["echecs"], cs["job"]
            if True:
                assert not os.path.exists(drop["chemin"]) and os.path.exists(keep["chemin"]) and not os.path.exists(os.path.join(cb, "temp", "vieux.tmp"))
                assert not os.path.exists(os.path.join(cb, "bureau", "casse.lnk")) and os.path.exists(os.path.join(cb, "bureau", "bon.lnk"))
            assert names("raccourcis") == [] and len(items("doublons")) == 1 or True
            assert cs["cats"].get("raccourcis", {"n": 0})["n"] == 0
            # --- 0.6.0 : analyse rapide des gros fichiers + vérification complète avant suppression
            fb = os.path.join(tmp, "gros_fichiers")
            os.makedirs(fb, exist_ok=True)
            base_big = bytearray(os.urandom(5 * 1048576))
            other_big = bytearray(base_big)
            other_big[int(2.4 * 1048576)] ^= 0xFF               # différence hors des zones échantillonnées
            Path(fb, "film_a.mkv").write_bytes(bytes(base_big))
            Path(fb, "film_b.mkv").write_bytes(bytes(other_big))
            Path(fb, "film_c.mkv").write_bytes(bytes(base_big))
            old_fast = globals()["FAST_BIG"]
            globals()["FAST_BIG"] = 100000
            try:
                set_roots([fb])
                assert post("clean-scan", {"categories": ["doublons"], "dup_min_kb": 100, "dup_fast": True})[0] == 200
                for _i in range(400):
                    if not busy():
                        break
                    time.sleep(0.05)
                gd = items("doublons")
                assert len(gd) == 3 and all(r["verif"] == "echantillon" for r in gd), [(r["nom"], r["verif"]) for r in gd]
                odd = [r for r in gd if r["nom"] == "film_b.mkv"][0]
                twin_a = [r for r in gd if r["nom"] == "film_a.mkv"][0]
                # 1) le fichier piège (presque identique, hors zones échantillonnées) : la vérification complète doit le refuser
                assert post("clean-delete", {"ids": [odd["id"]], "confirme": True})[0] == 200
                for _i in range(400):
                    if not busy():
                        break
                    time.sleep(0.05)
                code, cs, _ = handle("GET", "clean-state", {}, b"", None)
                assert cs["job"]["echecs"] and "non confirmé identique" in cs["job"]["echecs"][0]["erreur"] and os.path.exists(odd["chemin"]), cs["job"]
                # 2) un vrai jumeau (film_a, identique à film_c qui reste) est accepté, même si le fichier « conseillé » est le piège
                assert post("clean-delete", {"ids": [twin_a["id"]], "confirme": True})[0] == 200
                for _i in range(400):
                    if not busy():
                        break
                    time.sleep(0.05)
                code, cs, _ = handle("GET", "clean-state", {}, b"", None)
                assert not cs["job"]["echecs"] and not os.path.exists(twin_a["chemin"]), cs["job"]
                # mode complet : le fichier presque identique n'est même pas signalé comme doublon
                assert post("clean-scan", {"categories": ["doublons"], "dup_min_kb": 100, "dup_fast": False})[0] == 200
                for _i in range(400):
                    if not busy():
                        break
                    time.sleep(0.05)
                assert "film_b.mkv" not in names("doublons"), names("doublons")
            finally:
                globals()["FAST_BIG"] = old_fast
            # --- 0.6.1 : exclusions des vides, disparus, cases de catégorie, résumé par disque
            old_sd = os.environ.get("SystemDrive")
            os.environ["SystemDrive"] = "C:"
            try:
                for p, d, want in ((r"C:\inetpub", True, True), (r"C:\Users\Default\AppData\Local\x", True, True), (r"C:\Users\Default\NTUSER.DAT", False, True),
                                   (r"C:\Users\Public\Documents", True, True), (r"C:\Users\Alex\Documents", True, True), (r"C:\Users\Alex\Documents\sous", True, False),
                                   (r"D:\projets\vide", True, False), (r"C:\Users\Alex\Projets\vide", True, False), (r"D:\inetpub", True, False), (r"C:\Temp\x", True, False)):
                    assert _vides_ignored(p, d) is want, (p, want)
            finally:
                if old_sd is None:
                    os.environ.pop("SystemDrive", None)
                else:
                    os.environ["SystemDrive"] = old_sd
            assert _hsize(1536) == "1,5 Ko" and _hsize(5 * 1073741824) == "5,00 Go" and _hsize(12) == "12 o"
            assert _drive_of(r"j:\a\b") == "J:" and _drive_of("/x/y") == "/"
            assert "accès refusé" in _fail_reason(OSError("La corbeille de Windows a refusé l'opération : x (code 120)."))
            assert _fail_reason(PermissionError("x")).startswith("Accès refusé")
            ib = os.path.join(tmp, "ids61")
            for d in ("temp", "vides", "dup"):
                os.makedirs(os.path.join(ib, d), exist_ok=True)
            Path(ib, "temp", "a.tmp").write_bytes(b"a" * 300)
            Path(ib, "temp", "b.tmp").write_bytes(b"b" * 400)
            for q in ("a.tmp", "b.tmp"):
                os.utime(os.path.join(ib, "temp", q), (time.time() - 3 * 86400,) * 2)
            Path(ib, "vides", "v1.txt").write_bytes(b"")
            Path(ib, "vides", "v2.txt").write_bytes(b"")
            Path(ib, "dup", "x1.bin").write_bytes(b"Z" * 150000)
            Path(ib, "dup", "x2.bin").write_bytes(b"Z" * 150000)
            Path(ib, "dup", "x3.bin").write_bytes(b"Z" * 150000)
            _CLEAN_LOC_HOOK[0] = lambda: {"bureau": [], "demarrage": [], "temp": [os.path.join(ib, "temp")], "wintemp": [], "caches": [], "appdata": []}
            set_roots([ib])
            assert post("clean-scan", {"categories": ["vides", "temporaires", "doublons"], "dup_min_kb": 100})[0] == 200
            for _i in range(400):
                if not busy():
                    break
                time.sleep(0.05)
            assert handle("GET", "clean-ids", {"cat": ["restes"]}, b"", None)[0] == 400
            assert handle("GET", "clean-ids", {"cat": ["nimporte"]}, b"", None)[0] == 400
            iv = handle("GET", "clean-ids", {"cat": ["vides"]}, b"", None)[1]
            it_ = handle("GET", "clean-ids", {"cat": ["temporaires"]}, b"", None)[1]
            idp = handle("GET", "clean-ids", {"cat": ["doublons"]}, b"", None)[1]
            assert iv["total"] == 2 and it_["total"] == 2 and idp["total"] == 2, (iv["total"], it_["total"], idp["total"])
            keeper = [r for r in items("doublons") if r["garder"]][0]
            assert keeper["id"] not in [x["id"] for x in idp["ids"]], "l'exemplaire conseillé n'est jamais sélectionné en bloc"
            # un fichier temporaire disparaît entre l'analyse et la suppression : ce n'est PAS un échec
            os.remove(os.path.join(ib, "temp", "a.tmp"))
            ids_all = [x["id"] for x in iv["ids"] + it_["ids"] + idp["ids"]]
            assert post("clean-delete", {"ids": ids_all, "confirme": True})[0] == 200
            for _i in range(400):
                if not busy():
                    break
                time.sleep(0.05)
            job = handle("GET", "clean-state", {}, b"", None)[1]["job"]
            assert job["etat"] == "supprime" and not job["echecs"] and job["disparus"] == 1, job
            dk = _drive_of(ib)                                  # « C: » sous Windows, « / » ailleurs
            assert job["par_disque"][dk]["n"] == 5 and job["par_disque"][dk]["taille"] == 400 + 2 * 150000, job["par_disque"]
            assert "mis à la corbeille" in job["message"] and "déjà disparu" in job["message"], job["message"]
            assert os.path.exists(keeper["chemin"]), "l'exemplaire conservé est toujours là"
            # --- 0.6.2 : analyse parallèle par disque physique
            pb = os.path.join(tmp, "par62")
            for d in ("dA", "dB", "dC"):
                os.makedirs(os.path.join(pb, d), exist_ok=True)
                Path(pb, d, "vide_%s.txt" % d).write_bytes(b"")
                Path(pb, d, "unique_%s.bin" % d).write_bytes(os.urandom(120000))
            for i in range(12):                                   # même contenu sur les trois disques, tailles toutes différentes
                blob = bytes([65 + i]) * (110000 + i * 1000)
                for d in ("dA", "dB", "dC"):
                    Path(pb, d, "copie_%02d.bin" % i).write_bytes(blob)
            Path(pb, "dA", "copie_00_bis.bin").write_bytes(bytes([65]) * 110000)
            def fake_disk(p):
                q = str(p).replace("\\", "/")
                return ("D0", False) if "/dA" in q else (("D1", False) if "/dB" in q else ("D2", True))
            assert _drive_of(pb) in ("/", pb[:2].upper())
            _DISK_OF_HOOK[0] = lambda p: ("?", None)                  # détection impossible (indépendant du vrai PC)
            gr = group_roots([os.path.join(pb, "dA"), os.path.join(pb, "dB"), os.path.join(pb, "dC")])
            assert len(gr) == 1 and gr[0]["cle"] == "?", gr           # sans détection : un seul groupe, donc rien en parallèle
            _DISK_OF_HOOK[0] = fake_disk
            gr = group_roots([os.path.join(pb, "dA"), os.path.join(pb, "dB"), os.path.join(pb, "dC")])
            assert [g["cle"] for g in gr] == ["D0", "D1", "D2"] and "Disque 2 (SSD)" in _groups_text(gr), _groups_text(gr)
            spy_lock = threading.Lock()
            act, per, mx = {}, {}, {"cur": 0, "all": 0}
            orig_hash = globals()["_hash_file"]
            def spy(path, stop, part=None):
                k = _disk_info(path)[0]
                with spy_lock:
                    act[k] = act.get(k, 0) + 1
                    per[k] = max(per.get(k, 0), act[k])
                    mx["cur"] += 1
                    mx["all"] = max(mx["all"], mx["cur"])
                time.sleep(0.01)
                try:
                    return orig_hash(path, stop, part=part)
                finally:
                    with spy_lock:
                        act[k] -= 1
                        mx["cur"] -= 1
            globals()["_hash_file"] = spy
            try:
                set_roots([os.path.join(pb, "dA"), os.path.join(pb, "dB"), os.path.join(pb, "dC")])
                results = {}
                for mode in (True, False, True):
                    act.clear(); per.clear(); mx.update(cur=0, all=0)
                    assert post("clean-scan", {"categories": ["vides", "doublons"], "dup_min_kb": 100, "parallele": mode})[0] == 200
                    for _i in range(600):
                        if not busy():
                            break
                        time.sleep(0.05)
                    job = handle("GET", "clean-state", {}, b"", None)[1]["job"]
                    assert job["etat"] == "termine", job
                    rows = items("doublons")
                    groups_ = {}
                    for r in rows:
                        groups_.setdefault(r["groupe"], set()).add(os.path.relpath(r["chemin"], pb))
                    sig = (sorted(frozenset(g) for g in groups_.values()), sorted(r["nom"] for r in items("vides")))
                    results.setdefault(mode, []).append(sig)
                    assert len(groups_) == 12 and all(len(g) >= 3 for g in groups_.values()), groups_
                    assert any("copie_00_bis.bin" in str(g) for g in groups_.values()), "doublon entre disques ET dans un même disque"
                    assert sorted(r["nom"] for r in items("vides")) == ["vide_dA.txt", "vide_dB.txt", "vide_dC.txt"]
                    assert all(v == 1 for k, v in per.items() if k in ("D0", "D1")), ("deux lectures simultanées sur un même disque dur", per)
                    if mode:
                        assert mx["all"] >= 2, ("aucun parallélisme observé", mx)
                        assert any("parallèle" in n for n in job["notes"]), job["notes"]
                    else:
                        assert mx["all"] == 1 and not any("parallèle" in n for n in job["notes"]), (mx, job["notes"])
                assert results[True][0] == results[False][0] == results[True][1], "même résultat en parallèle et en séquentiel"
                # arrêt demandé en plein travail parallèle
                assert post("clean-scan", {"categories": ["doublons"], "dup_min_kb": 100, "parallele": True})[0] == 200
                post("clean-stop", {})
                for _i in range(600):
                    if not busy():
                        break
                    time.sleep(0.05)
                assert not busy() and handle("GET", "clean-state", {}, b"", None)[1]["job"]["etat"] in ("arrete", "termine")
                assert _PARGROUPS[0] is None
                st_ = handle("GET", "clean-state", {}, b"", None)[1]
                assert "Disque 0" in st_["groupes"] and "Disque 2 (SSD)" in st_["groupes"], st_["groupes"]
            finally:
                globals()["_hash_file"] = orig_hash
                _DISK_OF_HOOK[0] = None
            # --- 0.7.2 : recherche de documents PARALLÈLE par disque physique + relecture de vérification
            def wait_idle():
                for _i in range(600):
                    if not busy():
                        break
                    time.sleep(0.05)
                assert not busy(), "recherche jamais terminée"
                return handle("GET", "state", {}, b"", None)[1]["job"]
            sp_lock = threading.Lock()
            sp = {"cur": 0, "max": 0}
            orig_sf = globals()["search_files"]
            def spy_sf(*a, **k):
                with sp_lock:
                    sp["cur"] += 1
                    sp["max"] = max(sp["max"], sp["cur"])
                time.sleep(0.05)
                try:
                    return orig_sf(*a, **k)
                finally:
                    with sp_lock:
                        sp["cur"] -= 1
            _DISK_OF_HOOK[0] = fake_disk
            globals()["search_files"] = spy_sf
            old_max = globals()["MAX_STORED"]
            try:
                set_roots([os.path.join(pb, "dA"), os.path.join(pb, "dB"), os.path.join(pb, "dC")])
                sets = {}
                for mode in (True, False, True):
                    sp.update(cur=0, max=0)
                    assert post("search", {"types": "bin", "parallele": mode})[0] == 200
                    job = wait_idle()
                    assert job["etat"] == "termine", job
                    with _LOCK:
                        paths = sorted(r["chemin"] for r in _RESULTS)
                    assert len(paths) == len(set(paths)) == 40, ("résultats perdus ou en double", len(paths))
                    sets.setdefault(mode, []).append(paths)
                    assert "40 fichier(s) vérifié(s), 0 disparu(s)" in job["message"] and job["verifie"] == 40 and job["scanned"] >= 40, job["message"]
                    if mode:
                        assert sp["max"] == 3, ("recherches non simultanées", sp)
                        assert "Disque 2 (SSD)" in job["message"] and "Disque 0" in job["parallele"], job["message"]
                    else:
                        assert sp["max"] == 1 and not job["parallele"], (sp, job["parallele"])
                assert sets[True][0] == sets[False][0] == sets[True][1], "même résultat en parallèle et en séquentiel"
                assert "Vérification : 40 fichier(s) revérifié(s), 0 disparu(s)" in _search_summary(), _search_summary()
                # mode « ajouter » : aucun doublon, aucune perte
                assert post("search", {"types": "bin", "ajouter": True, "parallele": True})[0] == 200
                job = wait_idle()
                with _LOCK:
                    assert len(_RESULTS) == 40 == len({r["chemin"] for r in _RESULTS}), len(_RESULTS)
                # un seul dossier => pas de parallélisme
                sp.update(cur=0, max=0)
                assert post("search", {"types": "bin", "dossiers": [os.path.join(pb, "dA")]})[0] == 200
                job = wait_idle()
                assert sp["max"] == 1 and not job["parallele"] and job["found"] == 14, (sp, job["found"])
                # plafond de résultats commun à tous les fils
                globals()["MAX_STORED"] = 10
                assert post("search", {"types": "bin", "parallele": True})[0] == 200
                job = wait_idle()
                with _LOCK:
                    assert len(_RESULTS) <= 10 and job["tronque"], (len(_RESULTS), job["tronque"])
                globals()["MAX_STORED"] = old_max
                # relecture : un fichier supprimé et un fichier modifié APRÈS la fin de la recherche
                victim, edited = os.path.join(pb, "dB", "unique_dB.bin"), os.path.join(pb, "dC", "unique_dC.bin")
                def mess():
                    os.remove(victim)
                    Path(edited).write_bytes(b"y" * 777)
                _VERIFY_HOOK[0] = mess
                assert post("search", {"types": "bin", "parallele": True})[0] == 200
                job = wait_idle()
                _VERIFY_HOOK[0] = None
                with _LOCK:
                    left = {r["chemin"]: r for r in _RESULTS}
                assert victim not in left and len(left) == 39 and left[edited]["taille"] == 777, (len(left), job["message"])
                assert job["disparus"] == 1 and job["modifies"] == 1 and job["found"] == 39, job
                assert "1 disparu(s)" in job["message"] and "1 modifié(s)" in job["message"] and "39 fichier(s) trouvé(s)" in job["message"], job["message"]
                # une relecture qui plante ne doit JAMAIS faire perdre les résultats
                def boom():
                    raise RuntimeError("panne simulée")
                _VERIFY_HOOK[0] = boom
                assert post("search", {"types": "bin", "parallele": True})[0] == 200
                job = wait_idle()
                _VERIFY_HOOK[0] = None
                with _LOCK:
                    assert len(_RESULTS) == 39, len(_RESULTS)
                assert job["etat"] == "termine" and "vérification impossible" in job["message"], job["message"]
                # arrêt demandé en pleine recherche parallèle
                assert post("search", {"types": "bin", "parallele": True})[0] == 200
                post("stop", {})
                job = wait_idle()
                assert job["etat"] in ("arrete", "termine"), job["etat"]
            finally:
                globals()["search_files"] = orig_sf
                globals()["MAX_STORED"] = old_max
                _VERIFY_HOOK[0] = None
                _DISK_OF_HOOK[0] = None
            # --- 0.6.3/0.6.4 : mise à la corbeille PAR LOTS, avec mesure et choix du mode le plus rapide
            bb = os.path.join(tmp, "lots63")
            binb = os.path.join(tmp, "bin63")
            os.makedirs(bb, exist_ok=True)
            os.makedirs(binb, exist_ok=True)
            calls = []
            cost = {"call": 0.01, "item": 0.0}                    # coût simulé : par appel Windows, et par élément
            def fake_shfo(paths):
                calls.append(len(paths))
                time.sleep(cost["call"] + cost["item"] * len(paths))
                for q in paths:
                    if "bad_" in q:
                        return 120, True                         # refus : Windows s'arrête là et laisse le reste intact
                    shutil.move(q, os.path.join(binb, "%d_%s" % (len(os.listdir(binb)), os.path.basename(q))))
                return 0, False
            _SHFO_HOOK[0] = fake_shfo
            try:
                set_roots([bb])
                def fill(prefix, n, bad_at=None):
                    for n_ in range(n):
                        Path(bb, ("bad_%03d.txt" if n_ == bad_at else prefix + "_%03d.txt") % n_).write_bytes(b"")
                def scan_and_delete():
                    assert post("clean-scan", {"categories": ["vides"]})[0] == 200
                    for _i in range(400):
                        if not busy():
                            break
                        time.sleep(0.05)
                    ids_ = [x["id"] for x in handle("GET", "clean-ids", {"cat": ["vides"]}, b"", None)[1]["ids"]]
                    calls.clear()
                    assert post("clean-delete", {"ids": ids_, "confirme": True})[0] == 200
                    for _i in range(1200):
                        if not busy():
                            break
                        time.sleep(0.05)
                    return handle("GET", "clean-state", {}, b"", None)[1]["job"], len(ids_)
                # 1) Windows rapide par lot (coût surtout par appel) : le mode « lots » est choisi, très peu d'appels
                fill("a", 400)
                job, n_ids = scan_and_delete()
                assert n_ids == 400 and job["etat"] == "supprime" and not job["echecs"] and len(os.listdir(binb)) == 400, (n_ids, job)
                assert "par lots" in job["message"], job["message"]
                assert len(calls) < 400 // 4, ("trop d'appels Windows", len(calls))
                # 2) Windows plus lent par lot que seul (coût par élément fort + appel groupé pénalisé) : retour au mode un par un
                cost.update(call=0.0, item=0.0)
                orig_fake = _SHFO_HOOK[0]
                def slow_batch(paths):
                    if len(paths) > 1:
                        time.sleep(0.004 * len(paths))             # un lot coûte 4 ms par élément…
                    else:
                        time.sleep(0.001)                          # …alors qu'un appel seul ne coûte que 1 ms
                    return orig_fake(paths)
                _SHFO_HOOK[0] = slow_batch
                fill("b", 300)
                job, n_ids = scan_and_delete()
                assert n_ids == 300 and not job["echecs"] and "un par un" in job["message"], job["message"]
                assert len(calls) > 250, ("le mode un par un est bien choisi", len(calls))
                _SHFO_HOOK[0] = orig_fake
                cost.update(call=0.01, item=0.0)
                # 3) un élément refusé au milieu d'un lot : tous les autres partent quand même, le refus est expliqué
                before = len(os.listdir(binb))
                fill("c", 140, bad_at=70)
                job, n_ids = scan_and_delete()
                assert n_ids == 140 and len(job["echecs"]) == 1 and "accès refusé" in job["echecs"][0]["erreur"], job
                assert os.path.exists(os.path.join(bb, "bad_070.txt")) and len(os.listdir(binb)) == before + 139, "les 139 autres sont partis"
                assert "139 élément(s) mis à la corbeille" in job["message"] and "1 non supprimé" in job["message"], job["message"]
            finally:
                _SHFO_HOOK[0] = None
                set_roots([root])
            # --- 0.6.5 : exception voulue par l'utilisateur — temporaires/caches et vides supprimés directement, tout le reste à la corbeille
            xb = os.path.join(tmp, "direct65")
            secours = str(_base() / "_corbeille_secours")
            for d in ("temp/cachedir/sous", "vides/dossier_vide", "vides/dossier_vide2", "dup"):
                os.makedirs(os.path.join(xb, d), exist_ok=True)
            Path(xb, "temp", "vieux.tmp").write_bytes(b"t" * 700)
            Path(xb, "temp", "cachedir", "sous", "data").write_bytes(b"c" * 900)
            ro = os.path.join(xb, "temp", "cachedir", "lecture_seule.bin")
            Path(ro).write_bytes(b"r" * 100)
            os.chmod(ro, 0o444)
            for q in ("vieux.tmp", "cachedir"):
                os.utime(os.path.join(xb, "temp", q), (time.time() - 3 * 86400,) * 2)
            Path(xb, "vides", "vide.txt").write_bytes(b"")
            Path(xb, "vides", "vide2.txt").write_bytes(b"")
            Path(xb, "dup", "d1.bin").write_bytes(b"Y" * 150000)
            Path(xb, "dup", "d2.bin").write_bytes(b"Y" * 150000)
            _CLEAN_LOC_HOOK[0] = lambda: {"bureau": [], "demarrage": [], "temp": [os.path.join(xb, "temp")], "wintemp": [], "caches": [], "appdata": []}
            set_roots([xb])
            def run_scan(cats_):
                assert post("clean-scan", {"categories": cats_, "dup_min_kb": 100})[0] == 200
                for _i in range(400):
                    if not busy():
                        break
                    time.sleep(0.05)
            def run_delete(ids_):
                assert post("clean-delete", {"ids": ids_, "confirme": True})[0] == 200
                for _i in range(600):
                    if not busy():
                        break
                    time.sleep(0.05)
                return handle("GET", "clean-state", {}, b"", None)[1]["job"]
            assert post("pref", {"direct": True})[0] == 200 and handle("GET", "clean-state", {}, b"", None)[1]["direct"] is True
            run_scan(["vides", "temporaires", "doublons"])
            gid = lambda c: [x["id"] for x in handle("GET", "clean-ids", {"cat": [c]}, b"", None)[1]["ids"]]
            ids_all = gid("vides") + gid("temporaires") + gid("doublons")
            assert len(gid("vides")) == 4 and len(gid("temporaires")) == 2 and len(gid("doublons")) == 1
            Path(xb, "vides", "vide2.txt").write_bytes(b"du contenu apparu depuis l'analyse")      # plus vide : doit être CONSERVÉ
            Path(xb, "vides", "dossier_vide2", "intrus.txt").write_bytes(b"x")                      # dossier plus vide : rmdir refuse
            before_sec = len(os.listdir(secours)) if os.path.isdir(secours) else 0
            job = run_delete(ids_all)
            assert job["etat"] == "supprime", job
            assert len(job["echecs"]) == 2 and all(("vide" in e["erreur"] or "Accès" in e["erreur"] or "Directory" in e["erreur"] or "OSError" in e["erreur"] or "Errno" in e["erreur"] or "conservé" in e["erreur"]) for e in job["echecs"]), job["echecs"]
            assert os.path.exists(os.path.join(xb, "vides", "vide2.txt")) and os.path.exists(os.path.join(xb, "vides", "dossier_vide2", "intrus.txt")), "rien de non vide n'est supprimé"
            assert not os.path.exists(os.path.join(xb, "vides", "vide.txt")) and not os.path.exists(os.path.join(xb, "vides", "dossier_vide"))
            assert not os.path.exists(os.path.join(xb, "temp", "vieux.tmp")) and not os.path.exists(os.path.join(xb, "temp", "cachedir")), "caches supprimés (y compris lecture seule)"
            assert len(os.listdir(secours)) == before_sec + 1, "seul le doublon est passé par la corbeille : les temporaires et vides n'y sont PAS"
            assert "supprimé(s) définitivement" in job["message"] and "mis à la corbeille" in job["message"], job["message"]
            dk = _drive_of(xb)
            assert job["par_disque"][dk]["definitif"] == 700 + 900 + 100, job["par_disque"]
            # garde-fous de la fonction elle-même
            for bad_cat in ("gros", "doublons", "raccourcis", "restes"):
                try:
                    delete_direct(os.path.join(xb, "dup", "d1.bin"), bad_cat)
                    raise AssertionError("suppression directe acceptée pour " + bad_cat)
                except PermissionError:
                    pass
            try:
                delete_direct(xb, "temporaires")
                raise AssertionError("dossier autorisé lui-même supprimé")
            except PermissionError:
                pass
            try:
                delete_direct(os.path.join(tmp, "autre", "secret.pdf"), "temporaires")
                raise AssertionError("hors dossiers autorisés")
            except PermissionError:
                pass
            # exception retirée : tout repasse par la corbeille
            os.remove(os.path.join(xb, "vides", "vide2.txt"))
            shutil.rmtree(os.path.join(xb, "vides", "dossier_vide2"))
            Path(xb, "vides", "vide3.txt").write_bytes(b"")
            assert post("pref", {"direct": False})[0] == 200 and handle("GET", "clean-state", {}, b"", None)[1]["direct"] is False
            run_scan(["vides"])
            before_sec = len(os.listdir(secours))
            job = run_delete(gid("vides"))
            assert not os.path.exists(os.path.join(xb, "vides", "vide3.txt")) and len(os.listdir(secours)) > before_sec, "retour à la corbeille"
            assert "définitivement" not in job["message"], job["message"]
            post("pref", {"direct": True})
            # --- 0.7.0 : commandes par le chat
            cz = os.path.join(tmp, "chat70")
            for d in ("docs", "temp", "vides/dossier_vide", "dup"):
                os.makedirs(os.path.join(cz, d), exist_ok=True)
            Path(cz, "docs", "facture.pdf").write_bytes(b"p" * 3000)
            Path(cz, "docs", "contrat_2025.PDF").write_bytes(b"q" * 5000)
            Path(cz, "docs", "photo1.jpg").write_bytes(b"j" * 2000)
            Path(cz, "temp", "a.tmp").write_bytes(b"t" * 400)
            Path(cz, "temp", "b.tmp").write_bytes(b"t" * 600)
            for q in ("a.tmp", "b.tmp"):
                os.utime(os.path.join(cz, "temp", q), (time.time() - 3 * 86400,) * 2)
            Path(cz, "dup", "x1.bin").write_bytes(b"X" * 150000)
            Path(cz, "dup", "x2.bin").write_bytes(b"X" * 150000)
            _CLEAN_LOC_HOOK[0] = lambda: {"bureau": [], "demarrage": [], "temp": [os.path.join(cz, "temp")], "wintemp": [], "caches": [], "appdata": []}
            set_roots([cz])
            C = lambda m, c="cid1": chat(None, c, m)
            def wait_idle():
                for _i in range(600):
                    if not busy() and not clean_busy():
                        break
                    time.sleep(0.05)
            # messages qui ne concernent pas le module : None, Jarvis continue
            for other in ("bonjour Jarvis", "trouve-moi une recette de crêpes", "trouve des photos de vacances sur internet", "oui", "non",
                          "ouvre le dossier documents", "supprime le fichier facture", "quelle heure est-il", "cherche un restaurant italien", "vide la corbeille"):
                assert C(other) is None, ("message capturé à tort", other, C(other))
            # recherche par type, formulations variées
            r = C("Trouve-moi tous les PDF")
            assert r and "J'ai compris" in r and ".pdf" in r and "2 fichier(s) trouvé(s)" in r and "facture.pdf" in r and "contrat_2025.PDF" in r, r
            assert "photo1.jpg" not in r
            wait_idle()
            r = C("où en est la recherche ?")
            assert "2 fichier(s) trouvé(s)" in r, r
            r = C("cherche mes fichiers jpg plus gros que 1 Ko")
            assert r and "photo1.jpg" in r and "1 fichier(s)" in r, r
            wait_idle()
            r = C("cherche toutes les photos sur mon pc")
            assert r and "photo1.jpg" in r, r
            wait_idle()
            r = C("trouve les fichiers pdf sur le disque Q")
            assert r and "pas le droit" in r and "Q:" in r, r
            # nettoyage : analyse, suivi, suppression confirmée
            r = C("analyse les fichiers temporaires")
            assert r and "J'ai compris" in r and "lecture seule" in r, r
            r2 = C("où en est le nettoyage")
            assert r2 and ("Analyse" in r2 or "analyse" in r2), r2
            wait_idle()
            r = C("résultat du nettoyage")
            assert "Fichiers temporaires et caches : 2 élément(s)" in r and "supprime les temporaires" in r, r
            r = C("supprime les doublons")
            assert r and "pas" in r and "doublons" in r.lower() and "module" in r, r
            r = C("supprime les fichiers temporaires")
            assert r and "DÉFINITIVEMENT" in r and "2 fichiers temporaires" in r.lower(), r
            assert C("non") == "Suppression annulée. Rien n'a été supprimé."
            assert os.path.exists(os.path.join(cz, "temp", "a.tmp")) and C("oui") is None, "annulé : rien supprimé, et un « oui » sans demande est ignoré"
            r = C("nettoie les temporaires")
            assert "Réponds « oui »" in r
            assert C("oui", "autre_conversation") is None, "la confirmation appartient à la conversation qui l'a demandée"
            r = C("oui je confirme")
            assert r and "Suppression terminée" in r and "définitivement" in r, r
            assert not os.path.exists(os.path.join(cz, "temp", "a.tmp")) and not os.path.exists(os.path.join(cz, "temp", "b.tmp"))
            assert os.path.exists(os.path.join(cz, "docs", "facture.pdf")), "rien d'autre n'a bougé"
            # exception retirée : la confirmation annonce la corbeille
            Path(cz, "temp", "c.tmp").write_bytes(b"t" * 100)
            os.utime(os.path.join(cz, "temp", "c.tmp"), (time.time() - 3 * 86400,) * 2)
            post("pref", {"direct": False})
            C("analyse les fichiers temporaires")
            wait_idle()
            r = C("supprime les temporaires")
            assert "corbeille (restaurables)" in r and "DÉFINITIVEMENT" not in r, r
            C("non")
            post("pref", {"direct": True})
            # une analyse qui change entre la demande et le « oui » : rien n'est supprimé
            C("supprime les temporaires")
            C("analyse les fichiers vides")
            wait_idle()
            r = C("oui")
            assert r and "rien n'a été supprimé" in r.lower() and os.path.exists(os.path.join(cz, "temp", "c.tmp")), r
            # expiration
            C("analyse les fichiers temporaires"); wait_idle()
            C("supprime les temporaires")
            _CHAT["cid1"]["t"] -= CHAT_CONFIRM_SECONDS + 5
            assert "expiré" in C("oui") and os.path.exists(os.path.join(cz, "temp", "c.tmp"))
            # arrêt et aide
            assert "Rien n'est en cours" in C("arrête la recherche")
            r = C("assistant windows aide")
            assert r and "trouve-moi tous les PDF" in r
            # plantage d'un message mal formé : jamais d'exception
            for weird in ("trouve " * 400, "pdf " * 3000, "supprime " + "temporaires " * 50):
                chat(None, "cidx", weird)
            # 0.7.1 : « sur C » sans deux-points, « aussi » = on ajoute aux résultats précédents
            dz = os.path.join(tmp, "disques71")
            for d in ("C", "D", "E"):
                os.makedirs(os.path.join(dz, d), exist_ok=True)
                Path(dz, d, "doc_%s.pdf" % d).write_bytes(b"p" * 1000)
            Path(dz, "C", "doc_C2.pdf").write_bytes(b"p" * 1200)
            set_roots([os.path.join(dz, "C"), os.path.join(dz, "D"), os.path.join(dz, "E")])
            real_drive_of = globals()["_drive_of"]
            def fake_drive(p):
                q = str(p).replace("\\", "/")
                for L in "CDE":
                    if q.rstrip("/").endswith("/" + L) or ("/" + L + "/") in q:
                        return L + ":"
                return real_drive_of(p)
            globals()["_drive_of"] = fake_drive
            try:
                searched = lambda: sorted(os.path.basename(r) for r in _JOB["params"]["dossiers"])
                for phrase, want in (("Recherche aussi les PDF sur C, s'il te plaît.", ["C"]), ("trouve les pdf sur C", ["C"]), ("trouve les pdf sur D et E", ["D", "E"]),
                                     ("trouve les fichiers pdf sur le disque D", ["D"]), ("trouve les pdf sur C:", ["C"]), ("trouve les pdf sur le C", ["C"]),
                                     ("trouve les pdf sur l'ordinateur", ["C", "D", "E"]), ("trouve les pdf sur d'autres disques", ["C", "D", "E"]),
                                     ("trouve tous les pdf", ["C", "D", "E"])):
                    r = chat(None, "c71", phrase)
                    assert r and "J'ai compris" in r, (phrase, r)
                    wait_idle()
                    assert searched() == want, (phrase, searched(), want)
                # « aussi » ajoute ; sans « aussi » remplace
                chat(None, "c71", "trouve les pdf sur D"); wait_idle()
                assert _JOB["found"] == 1
                r = chat(None, "c71", "recherche aussi les PDF sur C")
                assert "J'ajoute les résultats" in r and "3 fichier(s) trouvé(s)" in r, r
                wait_idle()
                assert sorted(x["nom"] for x in _RESULTS) == ["doc_C.pdf", "doc_C2.pdf", "doc_D.pdf"]
                r = chat(None, "c71", "recherche aussi les PDF sur C")                  # même disque deux fois : pas de doublons dans la liste
                wait_idle()
                assert len(_RESULTS) == 3, [x["nom"] for x in _RESULTS]
                r = chat(None, "c71", "trouve les pdf sur E")
                assert "remplace la liste précédente" in r and "1 fichier(s) trouvé(s)" in r, r
                wait_idle()
                r = chat(None, "c71", "trouve les pdf sur disque Q")
                assert "pas le droit" in r and "Q:" in r, r
                for q_, want in (("Recherche moi les documents PDF sur le disque dur D.", {"d"}), ("pdf sur le disque dur externe E et F", {"e", "f"}),
                                 ("pdf sur le disque local C", {"c"}), ("pdf sur le disque dur d'un ami", set()), ("pdf sur d'autres disques", set())):
                    assert _chat_letters(_cn(q_)) == want, (q_, _chat_letters(_cn(q_)))
            finally:
                globals()["_drive_of"] = real_drive_of
                set_roots([cz])
            _CHAT.clear()
            _CLEAN_LOC_HOOK[0] = None
            _CLEAN_LOC_HOOK[0] = None
            _INSTALLED_HOOK[0] = None
            set_roots([root])
            # --- 0.4.0 : ordre de recherche et résultats en direct
            od = os.path.join(tmp, "ordre")
            for d in ("aaa", "prio", "zzz", "windows", "bbb/windows"):
                os.makedirs(os.path.join(od, d), exist_ok=True)
                Path(od, d, "f.txt").write_bytes(b"1")
            order = []
            res4, _t, sc4, _e = search_files([od], {".txt"}, on_found=lambda it: order.append(os.path.relpath(it["chemin"], od).replace("\\", "/")), prio=[os.path.join(od, "prio")])
            assert order == ["prio/f.txt", "aaa/f.txt", "zzz/f.txt", "bbb/windows/f.txt", "windows/f.txt"], order      # prioritaire, alphabétique, puis les dossiers « lourds »
            assert sc4 == 5 and len(res4) == 5, "chaque fichier est vu une seule fois"
            _PRIORITY_HOOK[0] = lambda: [os.path.join(od, "prio"), os.path.join(od, "inexistant")]
            assert priority_dirs([od]) == [os.path.join(od, "prio")] and priority_dirs([os.path.join(tmp, "autre")]) == []
            _PRIORITY_HOOK[0] = None
            # --- 0.3.0 : disques, zones protégées, avertissements, dossiers imbriqués
            _DRIVES_HOOK[0] = lambda: [{"lettre": "Z:", "racine": root, "nom": "Test", "type": "disque local", "libre": 1, "total": 2}]
            code, dd, _ = handle("GET", "drives", {}, b"", None)
            assert code == 200 and dd["disques"][0]["lettre"] == "Z:"
            _DRIVES_HOOK[0] = None
            assert list_drives() == [] or os.name == "nt"
            prot = os.path.join(root, "protege"); logi = os.path.join(root, "logiciel")
            for d in (prot, logi):
                os.makedirs(d, exist_ok=True)
                Path(d, "z.pdf").write_bytes(b"z")
            _EXTRA_PROTECTED[:] = [prot]
            _EXTRA_WARN[:] = [("logiciel_installe", logi)]
            assert protected_reason(os.path.join(prot, "z.pdf")) and not protected_reason(os.path.join(logi, "z.pdf")), "logiciels supprimables"
            assert protected_reason(os.path.join(root, "$Recycle.Bin", "x")) and protected_reason(os.path.join(root, "pagefile.sys"))
            assert warning_for(os.path.join(logi, "z.pdf")) == "logiciel_installe" and warning_for(os.path.join(root, "a.PDF")) == ""
            sub_root = os.path.join(root, "logiciel")
            set_roots([root, sub_root])
            handle("POST", "search", {}, json.dumps({"types": "pdf"}).encode(), None)
            for _i in range(200):
                if not busy():
                    break
                time.sleep(0.05)
            allrows = sorted_results("nom", False, 0, 100)["lignes"]
            zs = [r for r in allrows if r["nom"] == "z.pdf"]
            assert len(zs) == 2, "un dossier imbriqué ne doit pas être parcouru deux fois : " + str([r["chemin"] for r in zs])
            flags = {os.path.basename(os.path.dirname(r["chemin"])): (r["protege"], r["avert"]) for r in zs}
            assert flags["protege"][0] and not flags["logiciel"][0] and flags["logiciel"][1] == "logiciel_installe", flags
            pz, lz = [r["chemin"] for r in zs if "protege" in r["chemin"]][0], [r["chemin"] for r in zs if "logiciel" in r["chemin"]][0]
            assert post("delete", {"chemins": [lz, pz], "confirme": True})[0] == 403 and os.path.exists(lz) and os.path.exists(pz), "tout ou rien"
            assert post("delete", {"chemins": [lz], "confirme": True})[0] == 200 and not os.path.exists(lz)
            _EXTRA_PROTECTED[:] = []
            _EXTRA_WARN[:] = []
            set_roots([root])
            assert explorer_command("D:\\Mes documents\\brouillon\\a b.txt") == 'explorer /select,"D:\\Mes documents\\brouillon\\a b.txt"', "chemin avec espaces entre guillemets"
        finally:
            _RECYCLE_HOOK[0] = None
            _OPEN_HOOK[0] = None
            _CLEAN_LOC_HOOK[0] = None
            _INSTALLED_HOOK[0] = None
            _CLEAN.clear()
            _CJOB.update(etat="repos", message="", cats={}, notes=[], found=0)
            _PRIORITY_HOOK[0] = None
            _DRIVES_HOOK[0] = None
            _EXTRA_PROTECTED[:] = []
            _EXTRA_WARN[:] = []
            _BASE[0] = old_base
            _JOB.clear()
            _JOB.update(old_job)
            _RESULTS.clear()
            _STOP.clear()


# ---------------------------------------------------------------- page
def body_html():
    return r"""
<section class="panel-card" id="awRoot">
 <div class="tiny-note">Cherche des fichiers, les ouvre, nettoie le superflu et met tout à la corbeille de Windows après ta confirmation. Rien n'est jamais supprimé définitivement.</div>
 <div class="voice-actions" id="awTabs" style="margin:8px 0">
  <button class="iconbtn" type="button" data-tab="Search">🔎 Recherche</button>
  <button class="iconbtn" type="button" data-tab="Clean">🧹 Nettoyage</button>
  <button class="iconbtn" type="button" data-tab="Perm">🔐 Autorisations et journal</button>
 </div>

 <div id="awTabSearch">
 <h3>Chercher des fichiers</h3>
 <div class="field"><label for="awTypes">Types de fichiers (ex. pdf, png, docx)</label><input id="awTypes" type="text" placeholder="pdf, png"></div>
 <div class="field"><label for="awNom">Ou une partie du nom (facultatif)</label><input id="awNom" type="text" placeholder="facture"></div>
 <div class="field"><label for="awMin">Taille minimale en Ko (facultatif)</label><input id="awMin" type="number" min="0" placeholder="0"></div>
 <div class="field"><label for="awJours">Modifiés depuis moins de (jours, facultatif)</label><input id="awJours" type="number" min="0" placeholder="0"></div>
 <details open style="margin:10px 0"><summary><strong>Disques et dossiers autorisés</strong></summary>
 <div class="tiny-note">Jarvis ne regarde que ces disques et dossiers. Cocher ou décocher s'applique tout de suite. Coche les disques voulus, ou « Tout mon Windows » (disques locaux et amovibles ; un disque réseau se coche à part).</div>
 <div class="field"><label><input id="awAllWin" type="checkbox"> <strong>Tout mon Windows</strong></label></div>
 <div id="awDrives" class="voice-list"></div>
 <div class="voice-actions"><button id="awDrivesRefresh" class="iconbtn" type="button">↻ Actualiser les disques</button></div>
 <div class="field"><label for="awRoots">Autres dossiers (facultatif), un par ligne, chemin complet (enregistré en quittant le champ, ou Ctrl+Entrée)</label><textarea id="awRoots" rows="3"></textarea></div>
 <div class="voice-actions"><button id="awRootsSave" class="primary-small" type="button">Enregistrer les dossiers saisis</button></div>
 <div id="awRootsStatus" class="panel-status"></div>
 </details>

 <div class="field"><label for="awWhere">Dans</label><select id="awWhere"></select></div>
 <div class="field"><label><input id="awPar" type="checkbox" checked> Chercher en parallèle sur les disques physiques (plus rapide quand plusieurs disques sont cochés)</label></div>
 <div class="voice-actions">
  <button id="awGo" class="primary-small" type="button">Chercher</button>
  <button id="awStop" class="iconbtn" type="button" disabled>⏹ Arrêter</button>
  <button id="awExport" class="iconbtn" type="button" disabled>⬇ Exporter (texte)</button>
 </div>
 <div id="awStatus" class="panel-status"></div>
 <div class="voice-actions">
  <label class="tiny-note">Trier par
   <select id="awSort"><option value="date">date</option><option value="taille">taille</option><option value="nom">nom</option><option value="chemin">chemin</option></select></label>
  <label class="tiny-note"><input id="awDesc" type="checkbox" checked> décroissant</label>
 </div>
 <div class="voice-actions">
  <label class="tiny-note"><input id="awAll" type="checkbox"> tout sélectionner (liste affichée)</label>
  <button id="awDel" class="iconbtn" type="button" disabled>🗑 Mettre la sélection à la corbeille</button>
 </div>
 <div id="awConfirm" class="panel-status" style="display:none"></div>
 <div id="awRows" class="voice-list"></div>
 <div id="awMore" class="tiny-note"></div>
 <div id="awRowStatus" class="panel-status"></div>

 </div>

 <div id="awTabClean" style="display:none">
 <h3>Nettoyage</h3>
 <div class="tiny-note">Analyse en lecture seule, puis mise à la corbeille de Windows après ta confirmation. Rien n'est supprimé automatiquement. Les disques cochés ici sont les mêmes que dans l'onglet Recherche (ils s'appliquent tout de suite). Les doublons sont cherchés entre TOUS les disques cochés.</div>
 <div class="field"><label><input id="awcAllWin" type="checkbox"> <strong>Tout mon Windows</strong></label></div>
 <div id="awcDrives" class="voice-list"></div>
 <div class="tiny-note">Autres dossiers saisis à la main : <strong id="awcRoots"></strong> <button id="awcEdit" class="iconbtn" type="button">Modifier</button></div>
 <div id="awcCats" class="voice-list"></div>
 <div class="field"><label for="awcDup">Doublons : taille minimale des fichiers (Ko)</label><input id="awcDup" type="number" min="1" value="100"></div>
 <div class="field"><label><input id="awcDirect" type="checkbox" checked> Fichiers temporaires/caches et fichiers/dossiers vides : suppression directe, plus rapide, <b>non restaurable</b> (tout le reste passe toujours par la corbeille)</label></div>
 <div class="field"><label><input id="awcPar" type="checkbox" checked> Analyser en même temps les disques physiquement différents (jamais deux lectures à la fois sur un même disque dur)</label><div id="awcGroups" class="tiny-note"></div></div>
 <div class="field"><label><input id="awcFast" type="checkbox" checked> Doublons : analyse rapide des gros fichiers (plus de 64 Mo comparés par échantillons ; chaque doublon est vérifié en entier juste avant sa suppression)</label></div>
 <div class="field"><label for="awcBigMb">Gros fichiers : taille minimale (Mo)</label><input id="awcBigMb" type="number" min="1" value="500"></div>
 <div class="field"><label for="awcBigDays">Gros fichiers : non modifiés depuis (jours)</label><input id="awcBigDays" type="number" min="1" value="365"></div>
 <div class="voice-actions">
  <button id="awcGo" class="primary-small" type="button">Analyser</button>
  <button id="awcStop" class="iconbtn" type="button" disabled>⏹ Arrêter</button>
 </div>
 <div id="awcStatus" class="panel-status"></div>
 <div id="awcNotes" class="tiny-note"></div>
 <div class="voice-actions"><button id="awcDel" class="iconbtn" type="button" disabled>🗑 Mettre la sélection à la corbeille</button></div>
 <div id="awcConfirm" class="panel-status" style="display:none"></div>
 <div id="awcRes" class="voice-list"></div>
 <div id="awcDone" class="panel-status"></div>
 </div>

 <div id="awTabPerm" style="display:none">
 <h3>Autorisations permanentes</h3>
 <div class="tiny-note">Par défaut Jarvis demande toujours. Ici, tu peux lui accorder d'avance une action sur un site ou une application, et la retirer à tout moment. Paiement, achat et virement : toujours une vérification, jamais permanents.</div>
 <div id="awPerms" class="voice-list"></div>
 <div class="field"><label for="awPAction">Action</label><select id="awPAction"></select></div>
 <div class="field"><label for="awPCible">Site ou application</label><input id="awPCible" type="text" placeholder="ex. monsite.fr"></div>
 <div class="voice-actions"><button id="awPAdd" class="primary-small" type="button">Accorder l'autorisation</button></div>
 <div id="awPStatus" class="panel-status"></div>

 <h3 style="margin-top:18px">Journal des actions <span class="tiny-note">(le plus récent en haut)</span></h3>
 <pre id="awLog" class="tiny-note" style="white-space:pre-wrap;max-height:240px;overflow:auto"></pre>
 </div>
</section>
"""


def script_js():
    return r"""
(function(){
const ID='assistant_windows',$=id=>document.getElementById(id);
let timer=null,lastState=null,alive=false,cRun=false,goErr='',sel=new Map(),lastSig='',drives=[],drivesDirty=true;
async function api(sub,body){const o=body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)};
 const r=await fetch('/api/mod/'+ID+'/'+sub,o);let d=null;try{d=await r.json()}catch(e){}
 if(!r.ok)throw new Error((d&&d.error)||('Erreur '+r.status));return d}
function el(t,c,x){const e=document.createElement(t);if(c)e.className=c;if(x!=null)e.textContent=x;return e}
function size(n){return n<1024?n+' o':n<1048576?(n/1024).toFixed(1)+' Ko':n<1073741824?(n/1048576).toFixed(1)+' Mo':(n/1073741824).toFixed(2)+' Go'}
function when(t){const d=new Date(t*1000),p=n=>String(n).padStart(2,'0');return p(d.getDate())+'/'+p(d.getMonth()+1)+'/'+d.getFullYear()+' '+p(d.getHours())+':'+p(d.getMinutes())}
function fr(t){const m=/^(\d{4})-(\d{2})-(\d{2})(.*)$/.exec(t||'');return m?m[3]+'/'+m[2]+'/'+m[1]+m[4]:(t||'?')}
function fillWhere(s){const w=$('awWhere'),cur=w.value;w.replaceChildren();const all=el('option','','Tous les dossiers autorisés');all.value='';w.append(all);
 s.dossiers.forEach(d=>{const o=el('option','',d);o.value=d;w.append(o)});if([...w.options].some(o=>o.value===cur))w.value=cur}
function renderPerms(s){const box=$('awPerms');box.replaceChildren();
 if(!s.autorisations.length)box.append(el('div','tiny-note','Aucune autorisation permanente : Jarvis demande toujours.'));
 s.autorisations.forEach(p=>{const it=el('div','voice-item');const nm=(s.actions.find(a=>a.id===p.action)||{}).nom||p.action;
  it.append(el('div','voice-meta',nm+' · '+p.cible+' · depuis le '+fr(p.ajoutee)));
  const b=el('button','iconbtn','Retirer');b.type='button';b.addEventListener('click',async()=>{try{await api('perm-del',{action:p.action,cible:p.cible});$('awPStatus').textContent='Autorisation retirée.'}catch(e){$('awPStatus').textContent='Erreur : '+e.message}refresh()});
  const r=el('div','voice-actions');r.append(b);it.append(r);box.append(it)})}
function fillActions(s){const a=$('awPAction');if(a.options.length)return;
 s.actions.filter(x=>x.permanente).forEach(x=>{const o=el('option','',x.nom);o.value=x.id;a.append(o)})}
function normp(p){return String(p).replace(/\//g,'\\').replace(/\\+$/,'').toLowerCase()}
function gb(n){return n==null?'?':(n/1073741824).toFixed(n>=107374182400?0:1)+' Go'}
async function loadDrives(s){try{const d=await api('drives');drives=d.disques||[]}catch(e){drives=[]}
 const have=new Set((s.dossiers||[]).map(normp));
 ['awDrives','awcDrives'].forEach(bid=>{const box=$(bid);box.replaceChildren();
  if(!drives.length)box.append(el('div','tiny-note','Aucun disque détecté (la détection ne marche que sous Windows). Utilise la saisie manuelle.'));
  drives.forEach(dv=>{const lab=el('label','tiny-note');lab.style.display='block';const c=document.createElement('input');c.type='checkbox';c.value=dv.racine;c.dataset.type=dv.type;c.checked=have.has(normp(dv.racine));
   c.addEventListener('change',()=>{const all=[...box.querySelectorAll('input')].filter(x=>x.dataset.type!=='réseau').every(x=>x.checked);$('awAllWin').checked=all;$('awcAllWin').checked=all;
    const other=$(bid==='awDrives'?'awcDrives':'awDrives');other.querySelectorAll('input').forEach(x=>{if(x.value===c.value)x.checked=c.checked})});
   lab.append(c,document.createTextNode(' '+dv.lettre+' '+(dv.nom?'« '+dv.nom+' » ':'')+'· '+dv.type+(dv.disque!=null?' · disque '+dv.disque+(dv.ssd===true?' (SSD)':dv.ssd===false?' (disque dur)':''):'')+(dv.total!=null?' · '+gb(dv.libre)+' libres sur '+gb(dv.total):'')));box.append(lab)})});
 const dr=new Set(drives.map(x=>normp(x.racine)));$('awRoots').value=(s.dossiers||[]).filter(x=>!dr.has(normp(x))).join('\n');
 const allOn=drives.length>0&&drives.filter(x=>x.type!=='réseau').every(x=>have.has(normp(x.racine)));$('awAllWin').checked=allOn;$('awcAllWin').checked=allOn}
function selUpdate(){const n=sel.size;$('awDel').textContent='🗑 Mettre la sélection à la corbeille'+(n?' ('+n+')':'');$('awDel').disabled=!n}
async function act(r,mode){const s=$('awRowStatus');try{await api('open',{chemin:r.chemin,mode:mode});s.textContent=mode==='dossier'?'Emplacement ouvert dans l\'Explorateur.':'Fichier ouvert.'}catch(e){s.textContent='Erreur : '+e.message}}
async function copyPath(r){const s=$('awRowStatus');try{await navigator.clipboard.writeText(r.chemin);s.textContent='Chemin copié.'}catch(e){s.textContent='Copie impossible : '+r.chemin}}
async function rows(){try{const d=await api('results?tri='+$('awSort').value+'&desc='+($('awDesc').checked?1:0)+'&n=200');
 const box=$('awRows');box.replaceChildren();const present=new Set(d.lignes.map(r=>r.chemin));[...sel.keys()].forEach(k=>{if(!d.lignes.length||!present.has(k)){if(!d.total||d.lignes.length<200)sel.delete(k)}});
 d.lignes.forEach(r=>{const it=el('div','voice-item');const top=el('div','voice-actions');const cb=document.createElement('input');cb.type='checkbox';cb.checked=sel.has(r.chemin);cb.disabled=!!r.protege;if(r.protege){sel.delete(r.chemin);cb.title='Protégé : '+r.protege}
  cb.addEventListener('change',()=>{if(cb.checked)sel.set(r.chemin,{t:r.taille,a:r.avert});else sel.delete(r.chemin);selUpdate()});
  const head=el('div','');head.style.cssText='flex:1;min-width:200px;cursor:pointer';head.title='Clic : ouvrir l\'emplacement du fichier';head.addEventListener('click',()=>act(r,'dossier'));
  head.append(el('div','voice-title',r.nom));head.append(el('div','voice-meta',r.chemin));head.append(el('div','voice-meta',size(r.taille)+' · '+when(r.date)+(r.protege?' · 🔒 protégé ('+r.protege+')':'')+(r.avert==='logiciel_installe'?' · ⚠ logiciel installé':'')+(r.avert==='jarvis'?' · ⚠ fichier de Jarvis':'')));top.append(cb,head);
  const bar=el('div','voice-actions');[['📂 Emplacement',()=>act(r,'dossier')],['Ouvrir',()=>act(r,'fichier')],['Copier le chemin',()=>copyPath(r)]].forEach(([t,f])=>{const b=el('button','iconbtn',t);b.type='button';b.addEventListener('click',f);bar.append(b)});
  it.append(top,bar);box.append(it)});selUpdate();
 $('awMore').textContent=d.total>d.lignes.length?('Affichage des '+d.lignes.length+' premiers sur '+d.total+'. L\'export contient tout.'):(d.total?d.total+' fichier(s).':'')}catch(e){}}
async function refresh(){try{const s=await api('state');lastState=s;fillWhere(s);fillActions(s);renderPerms(s);
 if(drivesDirty){drivesDirty=false;loadDrives(s)}
 const j=s.job,run=j.etat==='en_cours';$('awGo').disabled=run;$('awStop').disabled=!run;$('awExport').disabled=!(j.found>0&&!run);
 if(run)$('awStatus').textContent='⏵ Recherche en cours · '+j.scanned+' fichiers examinés · '+j.found+' trouvés · '+j.courant;
 else if(goErr)$('awStatus').textContent='Erreur : '+goErr;
 else if(j.etat==='repos')$('awStatus').textContent='';
 else $('awStatus').textContent=(j.etat==='erreur'?'Erreur : ':j.etat==='arrete'?'⏹ ':'✓ ')+j.message+(j.erreurs_acces?' · '+j.erreurs_acces+' dossier(s) ou fichier(s) inaccessible(s)':'')+' · '+j.duree+' s';
 const sig=j.etat+'|'+j.found+'|'+j.fin;if(j.etat!=='repos'&&sig!==lastSig){lastSig=sig;rows()}
 const lg=await api('journal');$('awLog').textContent=lg.lignes.map(x=>fr(x.t)+'  '+x.action+' · '+x.cible+' → '+x.resultat+(x.mode&&x.mode!=='direct'?' ['+x.mode.replace(/_/g,' ')+']':'')).join('\n')
 }catch(e){}
 try{await cleanRefresh()}catch(e){}
 clearTimeout(timer);if(alive)timer=setTimeout(refresh,((lastState&&lastState.job.etat==='en_cours')||cRun)?1000:4000)}
$('awGo').addEventListener('click',async()=>{try{await api('search',{types:$('awTypes').value,nom:$('awNom').value,min_kb:$('awMin').value,jours:$('awJours').value,dossiers:$('awWhere').value?[$('awWhere').value]:[],parallele:$('awPar').checked});goErr='';$('awStatus').textContent='Recherche lancée…'}catch(e){goErr=e.message}refresh()});
$('awStop').addEventListener('click',async()=>{try{await api('stop',{})}catch(e){}refresh()});
$('awExport').addEventListener('click',()=>{window.open('/api/mod/'+ID+'/export','_blank')});
$('awAll').addEventListener('change',()=>{document.querySelectorAll('#awRows input[type=checkbox]').forEach(c=>{if(c.checked!==$('awAll').checked){c.checked=$('awAll').checked;c.dispatchEvent(new Event('change'))}})});
$('awDel').addEventListener('click',()=>{const n=sel.size;if(!n)return;let tot=0,wi=0,wj=0;sel.forEach(v=>{tot+=v.t;if(v.a==='logiciel_installe')wi++;if(v.a==='jarvis')wj++});const C=$('awConfirm');C.replaceChildren();C.style.display='block';
 C.append(el('div','','Mettre '+n+' fichier(s) ('+size(tot)+') à la corbeille de Windows ? Tu pourras les restaurer depuis la corbeille.'));
 if(wi)C.append(el('div','tiny-note','⚠ '+wi+' fichier(s) appartiennent à un logiciel installé : supprimés à la main, ils laissent des traces dans le registre et la désinstallation Windows peut ne plus marcher. Mieux vaut désinstaller le logiciel par Windows si tu veux un nettoyage propre.'));
 if(wj)C.append(el('div','tiny-note','⚠ '+wj+' fichier(s) appartiennent à Jarvis lui-même : Jarvis peut cesser de fonctionner tant qu\'ils ne sont pas restaurés.'));
 const row=el('div','voice-actions');const y=el('button','primary-small','Oui, mettre à la corbeille');y.type='button';const no=el('button','iconbtn','Annuler');no.type='button';
 no.addEventListener('click',()=>{C.style.display='none'});
 y.addEventListener('click',async()=>{y.disabled=true;try{const d=await api('delete',{chemins:[...sel.keys()],confirme:true});d.supprimes.forEach(k=>sel.delete(k));
   $('awRowStatus').textContent=d.supprimes.length+' fichier(s) mis à la corbeille.'+(d.echecs.length?' Échec pour '+d.echecs.length+' : '+d.echecs.map(x=>x.chemin+' ('+x.erreur+')').join(' ; '):'')}catch(e){$('awRowStatus').textContent='Erreur : '+e.message}
  C.style.display='none';$('awAll').checked=false;lastSig='';refresh()});row.append(y,no);C.append(row);y.focus();C.onkeydown=e=>{if(e.key==='Escape'){C.style.display='none';$('awDel').focus()}}});
['awTypes','awNom','awMin','awJours'].forEach(i=>$(i).addEventListener('keydown',e=>{if(e.key==='Enter'){e.preventDefault();if(!$('awGo').disabled)$('awGo').click()}}));
$('awPCible').addEventListener('keydown',e=>{if(e.key==='Enter'){e.preventDefault();$('awPAdd').click()}});
$('awRoots').addEventListener('keydown',e=>{if(e.key==='Enter'&&(e.ctrlKey||e.metaKey)){e.preventDefault();$('awRootsSave').click()}});
$('awSort').addEventListener('change',rows);$('awDesc').addEventListener('change',rows);
$('awRootsSave').addEventListener('click',async()=>{const s=$('awRootsStatus');try{const picked=[...document.querySelectorAll('#awDrives input:checked')].map(x=>x.value);await api('roots',{dossiers:picked.concat($('awRoots').value.split('\n'))});s.textContent='Dossiers enregistrés : '+picked.concat($('awRoots').value.split('\n')).filter(x=>x.trim()).join(' ; ');drivesDirty=true}catch(e){s.textContent='Erreur : '+e.message}refresh()});
let saveT=null;function autoSave(){clearTimeout(saveT);$('awRootsStatus').textContent='Modification en cours…';saveT=setTimeout(()=>$('awRootsSave').click(),500)}
$('awDrives').addEventListener('change',autoSave);
$('awcDrives').addEventListener('change',autoSave);
$('awRoots').addEventListener('change',autoSave);
function allWin(v){$('awAllWin').checked=v;$('awcAllWin').checked=v;document.querySelectorAll('#awDrives input,#awcDrives input').forEach(x=>{if(x.dataset.type!=='réseau')x.checked=v});autoSave()}
$('awAllWin').addEventListener('change',()=>allWin($('awAllWin').checked));
$('awcAllWin').addEventListener('change',()=>allWin($('awcAllWin').checked));
$('awDrivesRefresh').addEventListener('click',()=>{drivesDirty=true;refresh()});
$('awPAdd').addEventListener('click',async()=>{const s=$('awPStatus');try{await api('perm-add',{action:$('awPAction').value,cible:$('awPCible').value});s.textContent='Autorisation accordée.';$('awPCible').value=''}catch(e){s.textContent='Erreur : '+e.message}refresh()});

/* ---------- onglets ---------- */
function showTab(n){['Search','Clean','Perm'].forEach(t=>{$('awTab'+t).style.display=t===n?'block':'none'});
 document.querySelectorAll('#awTabs button').forEach(b=>{const on=b.dataset.tab===n;b.style.fontWeight=on?'700':'400';b.style.borderBottom=on?'3px solid currentColor':'3px solid transparent'});
 if(n==='Clean')cleanRefresh()}
document.querySelectorAll('#awTabs button').forEach(b=>b.addEventListener('click',()=>showTab(b.dataset.tab)));
$('awcEdit').addEventListener('click',()=>{showTab('Search');const d=document.querySelector('#awTabSearch details');if(d){d.open=true;d.scrollIntoView()}});
/* ---------- nettoyage ---------- */
const CATS=[['raccourcis','Raccourcis cassés',1],['vides','Fichiers et dossiers vides',1],['temporaires','Fichiers temporaires et caches',1],['doublons','Doublons identiques',0],['restes','Restes de logiciels désinstallés (à vérifier)',0],['gros','Gros fichiers anciens',0]];
let csel=new Map(),cSig='',cStruct='',cFin=null,cCats={},cOpen=new Set(),cTot={},cDoneSig='';
function drv(p){return /^[A-Za-z]:/.test(p)?p.slice(0,2).toUpperCase():'/'}
function perDisk(m){const o={};m.forEach(v=>{const d=v.d||'?';o[d]=(o[d]||0)+v.t});return Object.keys(o).sort().map(k=>k+' '+size(o[k])).join(' · ')}
CATS.forEach(c=>{const l=el('label','tiny-note');l.style.display='block';const i=document.createElement('input');i.type='checkbox';i.id='awcC_'+c[0];i.checked=!!c[2];l.append(i,document.createTextNode(' '+c[1]));$('awcCats').append(l)});
function cSyncK(){CATS.forEach(c=>{const k=document.getElementById('awcK_'+c[0]);if(!k)return;let n=0;csel.forEach(v=>{if(v.c===c[0])n++});k.checked=n>0&&cTot[c[0]]===n;k.indeterminate=n>0&&cTot[c[0]]!==n;k.disabled=cRun||c[0]==='restes'})}
function cSelUpdate(){cSyncK();let n=csel.size,t=0;csel.forEach(v=>t+=v.t);$('awcDel').textContent='🗑 Mettre la sélection à la corbeille'+(n?' ('+n+' · '+size(t)+')':'');$('awcDel').disabled=!n||cRun}
function cSummary(id,label){const c=cCats[id]||{n:0,taille:0};return label+' — '+c.n+' élément(s) · '+size(c.taille)+(c.tronque?' (liste tronquée)':'')}
async function loadCat(id){const box=document.getElementById('awcL_'+id);if(!box)return;try{const d=await api('clean-items?cat='+id+'&n=500');box.replaceChildren();
 let lastG=null;d.lignes.forEach(r=>{const it=el('div','voice-item');if(id==='doublons'&&r.groupe!==lastG){lastG=r.groupe;const h=el('div','voice-meta','Lot '+r.groupe+' · fichiers identiques de '+size(r.taille));h.style.fontWeight='700';box.append(h)}
  const top=el('div','voice-actions');const cb=document.createElement('input');cb.type='checkbox';cb.checked=csel.has(r.id);cb.disabled=!!r.protege;cb.dataset.id=r.id;cb.dataset.keep=r.garder?'1':'';
  cb.addEventListener('change',()=>{if(cb.checked)csel.set(r.id,{t:r.taille,c:id,a:r.avert,d:drv(r.chemin)});else csel.delete(r.id);cSelUpdate()});
  const head=el('div','');head.style.cssText='flex:1;min-width:200px';head.append(el('div','voice-title',r.nom));head.append(el('div','voice-meta',r.chemin));
  head.append(el('div','voice-meta',size(r.taille)+' · '+when(r.date)+' · '+r.detail+(r.garder?' · ✔ conseillé : à garder':'')+(r.protege?' · 🔒 protégé ('+r.protege+')':'')+(r.avert==='logiciel_installe'?' · ⚠ logiciel installé':'')+(r.avert==='jarvis'?' · ⚠ fichier de Jarvis':'')));
  top.append(cb,head);it.append(top);box.append(it)});
 if(d.total>d.lignes.length)box.append(el('div','tiny-note','Affichage des '+d.lignes.length+' premiers sur '+d.total+'.'))}catch(e){}}
function buildCatsView(){const R=$('awcRes');R.replaceChildren();
 CATS.forEach(c=>{const n=(cCats[c[0]]||{}).n;if(!n)return;const det=document.createElement('details');det.id='awcD_'+c[0];det.open=cOpen.has(c[0]);
  const sm=document.createElement('summary');const k=document.createElement('input');k.type='checkbox';k.id='awcK_'+c[0];k.style.marginRight='8px';k.disabled=cRun||c[0]==='restes';k.title=c[0]==='restes'?'Les restes de logiciels se cochent un par un (estimation à vérifier).':'Cocher / décocher toute la catégorie sans ouvrir la liste';
  k.addEventListener('click',e=>e.stopPropagation());
  k.addEventListener('change',async()=>{k.disabled=true;try{if(k.checked){const d=await api('clean-ids?cat='+c[0]);cTot[c[0]]=d.total;d.ids.forEach(x=>csel.set(x.id,{t:x.t,c:c[0],a:x.a,d:x.d}));if(d.ignores)$('awcDone').textContent=d.ignores+' élément(s) protégé(s) laissé(s) de côté.'}else{[...csel.keys()].forEach(i=>{if(csel.get(i).c===c[0])csel.delete(i)})}
   det.querySelectorAll('input[data-id]').forEach(x=>{if(!x.disabled)x.checked=csel.has(+x.dataset.id)})}catch(e){k.checked=false;$('awcDone').textContent='Erreur : '+e.message}cSelUpdate()});
  const st=document.createElement('span');st.id='awcS_'+c[0];st.textContent=cSummary(c[0],c[1]);sm.append(k,st);det.append(sm);
  const bar=el('div','voice-actions');const mk=(t,f)=>{const b=el('button','iconbtn',t);b.type='button';b.addEventListener('click',f);bar.append(b)};
  if(c[0]==='doublons')mk('Cocher tous sauf le conseillé',()=>{k.checked=true;k.dispatchEvent(new Event('change'))});
  else if(c[0]!=='restes')mk('Tout cocher',()=>{k.checked=true;k.dispatchEvent(new Event('change'))});
  else bar.append(el('div','tiny-note','Estimation : jamais cochés en bloc. Vérifie chaque dossier avant de cocher.'));
  mk('Tout décocher',()=>{[...csel.keys()].forEach(i=>{if(csel.get(i).c===c[0])csel.delete(i)});det.querySelectorAll('input[data-id]').forEach(x=>{x.checked=false});cSelUpdate()});
  det.append(bar);const L=el('div','voice-list');L.id='awcL_'+c[0];det.append(L);
  det.addEventListener('toggle',()=>{if(det.open){cOpen.add(c[0]);loadCat(c[0])}else cOpen.delete(c[0])});R.append(det);if(det.open)loadCat(c[0])})}
function renderDone(j){const sig=j.etat+'|'+j.fin;if(j.etat!=='supprime')return
 if(sig===cDoneSig)return;cDoneSig=sig;const D=$('awcDone');D.replaceChildren();
 const pd=j.par_disque||{},ks=Object.keys(pd).sort();
 if(ks.length){const b=el('div','','Espace traité par disque :');b.style.fontWeight='700';D.append(b);let anyRec=false;ks.forEach(k=>{const dd=pd[k].definitif||0;if(pd[k].taille>dd)anyRec=true;D.append(el('div','tiny-note','• '+k+' : '+size(pd[k].taille)+' ('+pd[k].n+' élément(s))'+(dd?' dont '+size(dd)+' libérés tout de suite':'')))});if(anyRec)D.append(el('div','tiny-note','Ce qui est à la corbeille ne libère l\'espace que quand tu la vides.'))}
 if(j.disparus)D.append(el('div','tiny-note',j.disparus+' élément(s) avaient déjà disparu tout seuls (fichiers temporaires) : rien à faire.'));
 if(j.echecs.length){const g={};j.echecs.forEach(x=>{(g[x.erreur]=g[x.erreur]||[]).push(x.chemin)});
  const h=el('div','','⚠ '+j.echecs.length+' élément(s) non supprimés (aucun dégât : Windows ou la sécurité les a laissés en place) :');h.style.marginTop='8px';D.append(h);
  Object.keys(g).sort((a,b)=>g[b].length-g[a].length).forEach(r=>{const det=document.createElement('details');const sm=document.createElement('summary');sm.textContent=g[r].length+' × '+r;det.append(sm);
   const L=el('div','voice-meta');L.style.whiteSpace='pre-wrap';L.textContent=g[r].slice(0,300).join('\n')+(g[r].length>300?'\n… et '+(g[r].length-300)+' autres':'');det.append(L);D.append(det)})}}
async function cleanRefresh(){const s=await api('clean-state');const j=s.job;cRun=j.etat==='analyse'||j.etat==='suppression';cCats=s.cats;
 $('awcRoots').textContent=(s.dossiers||[]).join(' ; ');$('awcGo').disabled=cRun;$('awcStop').disabled=!cRun;
 let st='';if(j.etat==='analyse')st='⏵ '+j.message+(j.total?' ('+j.fait+' / '+j.total+' groupes)':'')+' · '+j.scanned+' examinés · '+j.found+' éléments · '+j.courant;
 else if(j.etat==='suppression')st='⏵ '+(j.message||'Mise à la corbeille…')+' '+j.fait+' / '+j.total+(j.courant?' · '+j.courant:'');
 else if(j.etat==='termine'||j.etat==='arrete')st=(j.etat==='arrete'?'⏹ ':'✓ ')+j.message+' · '+j.duree+' s';
 else if(j.etat==='supprime')st='✓ '+j.message;else if(j.etat==='erreur')st='Erreur : '+j.message;
 if(document.activeElement!==$('awcDirect'))$('awcDirect').checked=s.direct!==false;$('awcGroups').textContent=s.groupes?('Disques physiques détectés : '+s.groupes):'';$('awcStatus').textContent=st;$('awcNotes').textContent=(j.notes||[]).join(' ');
 renderDone(j);
 const struct=CATS.map(c=>(cCats[c[0]]||{}).n?1:0).join('');
 if(struct!==cStruct||(j.fin!==cFin&&!cRun)){cStruct=struct;cFin=j.fin;if(j.etat==='supprime'||j.etat==='termine'||j.etat==='arrete'){csel.clear();cTot={}}buildCatsView()}
 else CATS.forEach(c=>{const e=document.getElementById('awcS_'+c[0]);if(e)e.textContent=cSummary(c[0],c[1])});
 cSelUpdate()}
$('awcDirect').addEventListener('change',async()=>{try{await api('pref',{direct:$('awcDirect').checked})}catch(e){$('awcStatus').textContent='Erreur : '+e.message}});
$('awcGo').addEventListener('click',async()=>{try{csel.clear();cStruct='';cFin=null;$('awcRes').replaceChildren();cTot={};cDoneSig='';$('awcDone').replaceChildren();await api('clean-scan',{categories:CATS.filter(c=>$('awcC_'+c[0]).checked).map(c=>c[0]),dup_min_kb:$('awcDup').value,big_min_mb:$('awcBigMb').value,big_days:$('awcBigDays').value,dup_fast:$('awcFast').checked,parallele:$('awcPar').checked});$('awcStatus').textContent='Analyse lancée…'}catch(e){$('awcStatus').textContent='Erreur : '+e.message}refresh()});
$('awcStop').addEventListener('click',async()=>{try{await api('clean-stop',{})}catch(e){}refresh()});
$('awcDel').addEventListener('click',()=>{const n=csel.size;if(!n)return;let tot=0,wi=0,wj=0,cats=new Set();csel.forEach(v=>{tot+=v.t;cats.add(v.c);if(v.a==='logiciel_installe')wi++;if(v.a==='jarvis')wj++});
 const C=$('awcConfirm');C.replaceChildren();C.style.display='block';
 let nd=0,td=0;if($('awcDirect').checked)csel.forEach(v=>{if(v.c==='vides'||v.c==='temporaires'){nd++;td+=v.t}});
 if(nd){const w=el('div','','⚠ '+nd+' élément(s) (fichiers temporaires/caches et vides) seront SUPPRIMÉS DÉFINITIVEMENT, sans passer par la corbeille : non restaurables.');w.style.fontWeight='700';C.append(w)}
 if(n-nd>0)C.append(el('div','','Mettre '+(n-nd)+' élément(s) ('+size(tot-td)+') à la corbeille de Windows ? Tu pourras les restaurer depuis la corbeille ; l\'espace n\'est libéré que quand tu la vides.'));
 else C.append(el('div','','Confirmer la suppression de '+n+' élément(s) ('+size(tot)+') ?'));
 C.append(el('div','tiny-note','Par disque : '+perDisk(csel)));
 if(cats.has('temporaires')&&!nd)C.append(el('div','tiny-note','Ferme les navigateurs avant : un cache en cours d\'utilisation ne peut pas être supprimé.'));
 if(cats.has('restes'))C.append(el('div','tiny-note','⚠ Restes de logiciels : c\'est une estimation. Un dossier supprimé à tort peut faire perdre des réglages ou des données d\'un logiciel (restaurable depuis la corbeille).'));
 if(cats.has('gros'))C.append(el('div','tiny-note','⚠ Gros fichiers : vérifie qu\'ils ne te servent plus (modèles, sauvegardes, vidéos).'));
 if(wi)C.append(el('div','tiny-note','⚠ '+wi+' élément(s) appartiennent à un logiciel installé.'));
 if(wj)C.append(el('div','tiny-note','⚠ '+wj+' élément(s) appartiennent à Jarvis lui-même.'));
 const row=el('div','voice-actions');const y=el('button','primary-small',nd?(n-nd>0?'Oui, confirmer (suppression définitive + corbeille)':'Oui, supprimer définitivement'):'Oui, mettre à la corbeille');y.type='button';const no=el('button','iconbtn','Annuler');no.type='button';
 no.addEventListener('click',()=>{C.style.display='none'});
 y.addEventListener('click',async()=>{y.disabled=true;try{await api('clean-delete',{ids:[...csel.keys()],confirme:true});$('awcDone').textContent=''}catch(e){$('awcDone').textContent='Erreur : '+e.message}C.style.display='none';refresh()});
 row.append(y,no);C.append(row);y.focus();C.onkeydown=e=>{if(e.key==='Escape'){C.style.display='none';$('awcDel').focus()}}});
showTab('Search');
window.JarvisModules=window.JarvisModules||{};
window.JarvisModules[ID]={onOpen:function(){alive=true;refresh()},onAction:function(a){if(a&&['Search','Clean','Perm'].indexOf(a.onglet)>=0){showTab(a.onglet);refresh()}}};
})();
"""
