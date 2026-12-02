"""Carte de l'ordinateur de Jarvis — module autonome (V0.3.0) : Jarvis connaît l'arborescence de TES disques fixes et retrouve un dossier tout de suite.

« Ouvre mon dossier images », « où est mon dossier Ender 3 ? », « combien de place prend-il ? », « cherche les doublons dans ce dossier » : sans carte, Jarvis devrait fouiller le
disque à chaque phrase. Avec la carte, la réponse est instantanée et il choisit le bon dossier au lieu de te lister dix « images » enfouis dans des archives de modèles 3D.
Principes (tout reste sur ton ordinateur, aucun réseau) :
  1. LECTURE SEULE. La cartographie ne lit JAMAIS le contenu d'un fichier : seulement les noms de dossiers, leurs dates, et pour chaque dossier le NOMBRE de fichiers par type
     (images, vidéos, audio, documents…) et leur taille totale. Aucun nom de fichier n'est gardé. Rien n'est modifié, déplacé ni supprimé.
  2. TOUS LES DISQUES FIXES par défaut (pas les clés USB ni les lecteurs réseau). « Liste-moi mes disques » montre la liste ; on peut en exclure (« ne cartographie pas le D »),
     et exclure des dossiers. La carte se lance sur demande (« cartographie mes disques »), tourne en arrière-plan, se suit (« où en est la carte ? ») et s'arrête (Échap, « arrête »).
  3. MISE À JOUR incrémentale (« remets ma carte à jour ») : un dossier dont la date n'a pas changé n'est pas relu. « Oublie ma carte » efface tout (carte et choix retenus).
  4. COMPRENDRE « mon dossier images » : les dossiers de ce nom sont classés (nom et synonymes, contenu réel, faible profondeur, pas enfouis dans des archives ou des caches).
     Jarvis propose les 3 meilleurs avec leur contenu, tu dis « le premier » ou « ouvre-le », et il RETIENT ton choix : la fois suivante, c'est instantané.
  5. DOUBLONS (sur demande, un dossier à la fois) : rapport en lecture seule (taille, puis empreinte partielle, puis empreinte complète). « Ouvre le groupe 1 » ouvre les deux copies
     côte à côte. Supprimer UNE copie (« supprime la copie 2 ») OU TOUS les doublons identiques d'un coup (« supprime tous les doublons ») : toujours seulement des copies du rapport,
     après un plan chiffré et UN « oui », chaque copie re-vérifiée octet par octet contre celle qui est gardée (la plus ancienne ; à date égale, le chemin le plus court), vers la
     CORBEILLE de Windows (restaurable) ; jamais la dernière copie d'un groupe ; arrêt possible ; rapport de ce qui a été fait. La liste du dernier rapport se retrouve à tout moment
     (rechargée depuis le fichier CSV, sans relancer la recherche).
  6. JAMAIS DE RÉPONSE INVENTÉE : tout ce qui concerne la cartographie ou les doublons (durée, avancement, fin, contenu de la carte) est répondu par ce module avec les vrais chiffres,
     et la fin d'une cartographie est annoncée dans la conversation.
Contrat avec Jarvis : voir le commentaire « MODULES » de jarvis_chat.py.
"""
from pathlib import Path
import csv
import datetime
import hashlib
import json
import math
import os
import re
import sqlite3
import stat as _stat
import subprocess
import threading
import time
import unicodedata

MODULE = {"id": "carte", "name": "Carte", "icon": "🗺️", "version": "0.3.2", "title": "Carte de l'ordinateur — retrouver un dossier, doublons",
          "chat_first": r"\b(?:cartograph\w*|ma carte|la carte|mes disques|tous les disques|doublons?|en double|dossiers? (?:images?|photos?)|(?:ou est|ou sont|ou se trouve) (?:mon|ma|mes|le|la|les) dossier)\b"}
# V8.80 — règle fondamentale 11 (licence commerciale) : ce que ce module utilise et ce que la licence en autorise. Cette déclaration est lue par le cœur de Jarvis (jarvis_chat.py, « RÈGLE FONDAMENTALE 11 ») : badge à côté du titre, case, chat, /api/licences.
MODULE["licence"] = {"composants": [], "note": "Aucun modèle d'IA : ce module lit les disques (lecture seule) et compare des fichiers."}

PENDING_TTL = 600
PENDING_MSGS = 3
SEARCH_LIMIT_SHOW = 3
DUP_MIN_BYTES = 1024
DUP_PARTIAL = 65536
DUP_MAX_FILES = 400000
LIVE_SECONDS = 8.0

_BASE = [None]                  # tests : dossier de données
_DRIVES = [None]                # tests : fonction() -> [{"letter","label","root","total","free"}]
_PENDING = {}                   # conversation -> {"t","no","kind",...}
_MSGNO = {}                     # conversation -> numéro du dernier message de l'utilisateur
_LAST = {}                      # conversation -> {"path","t","no"} (« ouvre-le », « combien de place prend-il ? »)
_STOP = threading.Event()       # arrêt de la cartographie
_STOP_DUP = threading.Event()   # arrêt de la recherche de doublons
_LOCK = threading.RLock()
_CTX = [None]
_SCAN = {"state": "idle", "drive": "", "folders": 0, "files": 0, "denied": 0, "started": 0.0, "ended": 0.0, "done": [], "todo": [], "note": "", "current": ""}
_DUP = {"state": "idle", "path": "", "stage": "", "files": 0, "groups": 0, "started": 0.0, "ended": 0.0, "report": "", "text": "", "note": ""}
_THREADS = {"scan": None, "dup": None, "bulk": None, "prep": None}
_SYSDRIVE = [None]              # tests : lettre du disque système (Windows, Program Files… sont lus sur un seul niveau SUR CE DISQUE seulement)
_RECYCLE_HOOK = [None]          # tests : remplace la vraie Corbeille de Windows : fonction(chemin) -> (code, interrompu)
_SELECT_HOOK = [None]           # tests : remplace « Explorateur avec le fichier sélectionné »
_TILE_HOOK = [None]             # tests : remplace le placement des deux fenêtres côte à côte
_GROUPS = {"root": "", "groups": [], "t": 0.0, "cid": None, "file": "", "nodisk": False}   # le dernier rapport de doublons (groupes numérotés comme dans la réponse)
_STOP_BULK = threading.Event()  # arrêt de la suppression en bloc
_BULK = {"state": "idle", "done": 0, "total": 0, "bytes": 0, "failed": 0, "started": 0.0, "ended": 0.0, "report": "", "text": "", "note": "", "prep": 0, "prep_total": 0}
_BIN_HOOK = [None]              # tests : remplace la lecture de la Corbeille : fonction(lettre) -> (éléments, octets) ou None
_LISTPOS = {}                   # conversation -> {"next", "no"} : où reprendre « la suite » de la liste des groupes
_AUTOPLAN = {}                  # conversation -> True : « cherche les doublons ET supprime-les » : le plan est présenté à la fin de la recherche
_TILE_SEEN = [[]]               # dernières fenêtres de l'Explorateur vues (trace quand le côte à côte échoue)
LIST_FIRST = 5                  # groupes montrés d'emblée ; le reste suit, repliable dans le chat
LIST_PAGE = 50
LIST_SHOWN = 45                 # puis « la suite » : LIST_PAGE par page
_FOCUS = {}                     # conversation -> {"gi", "t", "lr"} : le groupe dont les copies viennent d'être ouvertes
_JOB = {}                       # conversation -> {"kind", "t", "no"} : la dernière tâche (cartographie / doublons) lancée ou suivie ici
_CHAT_CID = [None]
RECYCLE_MAX_BYTES = 4 * 1024 ** 3   # au-delà, Windows peut supprimer DÉFINITIVEMENT (Corbeille trop petite) : je refuse

TYPES = [
    ("img", "images", "jpg jpeg png gif bmp webp heic heif tif tiff svg raw cr2 cr3 nef arw dng ico psd"),
    ("vid", "vidéos", "mp4 mkv avi mov wmv flv webm m4v mpg mpeg ts"),
    ("aud", "fichiers audio", "mp3 wav flac aac ogg m4a wma opus mid midi"),
    ("doc", "documents", "pdf doc docx odt rtf txt md ppt pptx odp xls xlsx ods csv epub"),
    ("arc", "archives", "zip rar 7z tar gz bz2 xz iso"),
    ("exe", "installateurs", "exe msi msix appx"),
    ("d3", "fichiers 3D", "stl obj step stp f3d f3z 3mf dwg dxf fbx blend gcode igs iges"),
    ("cod", "fichiers de code", "py js html css json xml yml yaml sql ipynb bat ps1 sh"),
]
TYPE_KEYS = [k for k, _l, _e in TYPES] + ["oth"]
TYPE_LABEL = {k: l for k, l, _e in TYPES}
TYPE_LABEL["oth"] = "autres fichiers"
_EXT_TYPE = {}
for _k, _l, _exts in TYPES:
    for _e in _exts.split():
        _EXT_TYPE.setdefault(_e, _k)

# Dossiers jamais enregistrés ni parcourus (système, corbeille, dépôts et dépendances), et dossiers « peu profonds » (enregistrés, un seul niveau).
SKIP_ALL = {"system volume information", "$recycle.bin", "recovery", "config.msi", "windows.old", "perflogs", ".git", "node_modules", "__pycache__", ".svn", ".hg",
            "site-packages", ".venv", ".tox", ".cache", ".gradle", ".npm", ".nuget", "$winreagent", "found.000", "msocache"}
SHALLOW = {"windows", "program files", "program files (x86)", "programdata", "appdata"}
NOISE = {"assets", "asset", "models", "model", "cache", "caches", "temp", "tmp", "build", "dist", "resources", "textures", "sprites", "thumbnails", "thumbs", "vendor",
         "packages", "package", "libs", "lib", "include", "plugins", "plugin", "samples", "examples", "demo", "demos", "test", "tests", "docs", "doc", "unity", "unreal", "stl", "gcode"}
GROUPS = [
    ("img", {"image", "images", "photo", "photos", "picture", "pictures", "pic", "pics", "imagerie"}),
    ("vid", {"video", "videos", "film", "films", "movie", "movies", "clip", "clips"}),
    ("aud", {"musique", "musiques", "music", "audio", "audios", "son", "sons", "chanson", "chansons", "morceaux", "songs"}),
    ("doc", {"document", "documents", "doc", "docs", "papiers", "paperasse"}),
    ("dl", {"telechargement", "telechargements", "download", "downloads"}),
    ("desk", {"bureau", "desktop"}),
]
_GROUP_OF = {}
for _gk, _gw in GROUPS:
    for _w in _gw:
        _GROUP_OF[_w] = _gk
KNOWN_NAMES = {"pictures", "images", "image", "documents", "downloads", "telechargements", "desktop", "bureau", "music", "musique", "videos", "video"}


# ---------------------------------------------------------------- petits outils
def _fold(text):
    t = unicodedata.normalize("NFKD", str(text or "").lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", t)).strip()


def _squash(text):
    return _fold(text).replace(" ", "")


def _core(fold):
    """Nom replié sans « mes / mon / ma / le / la / les / l » au début (« Mes images » → « images »)."""
    return re.sub(r"^(?:mes|mon|ma|les|le|la|l|un|une)\s+", "", str(fold or "")).strip()


def _variants(sq):
    out = {sq}
    if sq.endswith("s") and len(sq) > 3:
        out.add(sq[:-1])
    elif len(sq) > 2:
        out.add(sq + "s")
    return out


def _base(create=True):
    p = Path(_BASE[0]) if _BASE[0] else Path(__file__).resolve().parent.parent / "carte"
    if create:
        p.mkdir(parents=True, exist_ok=True)
    return p


def _has_db():
    """La base existe-t-elle déjà ? (une simple question ne doit rien écrire dans le dossier du programme)."""
    return (_base(False) / "jarvis_carte.sqlite3").exists()


def _n(value):
    return "{:,}".format(int(value or 0)).replace(",", "\u202f")


def _size(value):
    v = float(value or 0)
    for unit in ("o", "Ko", "Mo", "Go", "To"):
        if v < 1024 or unit == "To":
            if unit == "o":
                return "%d o" % int(v)
            return ("%.1f" % v).replace(".", ",").replace(",0", "") + " " + unit if v < 100 else ("%d" % round(v)) + " " + unit
        v /= 1024.0
    return "%d o" % int(v)


def _when(ts):
    try:
        return datetime.datetime.fromtimestamp(float(ts)).strftime("%d/%m/%Y %H:%M")
    except (TypeError, ValueError, OSError, OverflowError):
        return "?"


def _system_letter():
    v = _SYSDRIVE[0] or os.environ.get("SystemDrive") or "C:"
    return (str(v).strip()[:1] or "C").upper()


def _dur(seconds):
    n = int(round(max(0.0, float(seconds or 0))))
    if float(seconds or 0) < 1:
        return "moins d'une seconde"
    if n < 60:
        return "%d seconde%s" % (n, "s" if n > 1 else "")
    m, r = divmod(n, 60)
    if m < 60:
        return "%d min %02d s" % (m, r)
    h, m = divmod(m, 60)
    return "%d h %02d min" % (h, m)


def _clock(ts):
    return datetime.datetime.fromtimestamp(ts).strftime("%H:%M:%S") if ts else "?"


def _sep_next(prefix):
    """Borne haute d'une plage de chemins qui commencent par prefix (prefix finit par le séparateur)."""
    return prefix[:-1] + chr(ord(prefix[-1]) + 1)


def _prefix(path):
    return str(path).rstrip("\\/") + os.sep


def _ctx_stopped(ctx):
    try:
        return bool(ctx is not None and ctx.garde_stopped())
    except Exception:
        return False


def _log(ctx, event, path, detail=""):
    try:
        fn = getattr(ctx, "file_log", None)
        if callable(fn):
            fn(event, path, detail)
    except Exception:
        pass


# ---------------------------------------------------------------- disques fixes
def fixed_drives():
    """Disques FIXES présents : [{"letter","label","root","total","free"}]. Windows : GetDriveTypeW == DRIVE_FIXED (les clés USB et lecteurs réseau sont ignorés)."""
    hook = _DRIVES[0]
    if hook is not None:
        return [dict(d) for d in hook()]
    out = []
    if os.name != "nt":
        return out
    try:
        import ctypes
        k32 = ctypes.windll.kernel32
        for code in range(ord("A"), ord("Z") + 1):
            root = chr(code) + ":\\"
            if k32.GetDriveTypeW(ctypes.c_wchar_p(root)) != 3:
                continue
            label = ctypes.create_unicode_buffer(261)
            try:
                k32.GetVolumeInformationW(ctypes.c_wchar_p(root), label, 260, None, None, None, None, 0)
            except Exception:
                pass
            free, total, avail = ctypes.c_ulonglong(0), ctypes.c_ulonglong(0), ctypes.c_ulonglong(0)
            try:
                k32.GetDiskFreeSpaceExW(ctypes.c_wchar_p(root), ctypes.byref(avail), ctypes.byref(total), ctypes.byref(free))
            except Exception:
                pass
            out.append({"letter": chr(code), "label": label.value or "", "root": root, "total": int(total.value), "free": int(avail.value)})
    except Exception:
        return []
    return out


def _real_path(p):
    """Tests : « H:\\Dossier » → dossier réel du faux disque H. En production : le chemin tel quel."""
    s = str(p)
    if _DRIVES[0] is not None:
        m = re.match(r"^([A-Za-z]):[\\/]*(.*)$", s)
        if m:
            for d in fixed_drives():
                if d["letter"].upper() == m.group(1).upper():
                    rest = m.group(2).replace("\\", "/")
                    return str(Path(str(d["root"])) / rest) if rest else str(d["root"])
    return s


# ---------------------------------------------------------------- base locale
_SCHEMA = """
CREATE TABLE IF NOT EXISTS drives (letter TEXT PRIMARY KEY, label TEXT, enabled INTEGER DEFAULT 1, last_scan REAL DEFAULT 0, state TEXT DEFAULT '', folders INTEGER DEFAULT 0,
  files INTEGER DEFAULT 0, bytes INTEGER DEFAULT 0, denied INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS folders (path TEXT PRIMARY KEY, drive TEXT, name TEXT, name_fold TEXT, name_squash TEXT, parent TEXT, depth INTEGER, mtime_ns INTEGER, scan_id INTEGER,
  scanned INTEGER DEFAULT 1, n_files INTEGER DEFAULT 0, n_bytes INTEGER DEFAULT 0, n_img INTEGER DEFAULT 0, n_vid INTEGER DEFAULT 0, n_aud INTEGER DEFAULT 0, n_doc INTEGER DEFAULT 0,
  n_arc INTEGER DEFAULT 0, n_exe INTEGER DEFAULT 0, n_d3 INTEGER DEFAULT 0, n_cod INTEGER DEFAULT 0, n_oth INTEGER DEFAULT 0, denied INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS ix_folders_squash ON folders(name_squash);
CREATE INDEX IF NOT EXISTS ix_folders_parent ON folders(parent);
CREATE INDEX IF NOT EXISTS ix_folders_drive ON folders(drive);
CREATE TABLE IF NOT EXISTS aliases (key TEXT PRIMARY KEY, label TEXT, path TEXT, t REAL);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""


def _db():
    conn = sqlite3.connect(str(_base() / "jarvis_carte.sqlite3"), timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
    except sqlite3.DatabaseError:
        pass
    conn.executescript(_SCHEMA)
    return conn


def _meta_get(conn, key, default=None):
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    if row is None:
        return default
    try:
        return json.loads(row[0])
    except ValueError:
        return default


def _meta_set(conn, key, value):
    conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)", (key, json.dumps(value, ensure_ascii=False)))
    conn.commit()


def exclusions(conn=None):
    own = conn is None
    conn = conn or _db()
    try:
        return [str(p) for p in _meta_get(conn, "exclusions", [])]
    finally:
        if own:
            conn.close()


def sync_drives(conn):
    """Enregistre les disques fixes présents (activés par défaut) ; renvoie la liste complète avec l'état de chacun."""
    present = {d["letter"].upper(): d for d in fixed_drives()}
    for letter, d in present.items():
        conn.execute("INSERT OR IGNORE INTO drives(letter,label,enabled) VALUES(?,?,1)", (letter, d.get("label", "")))
        conn.execute("UPDATE drives SET label=? WHERE letter=?", (d.get("label", ""), letter))
    conn.commit()
    out = []
    for row in conn.execute("SELECT * FROM drives ORDER BY letter"):
        d = present.get(row["letter"])
        out.append({"letter": row["letter"], "label": row["label"] or "", "enabled": bool(row["enabled"]), "present": d is not None,
                    "total": int(d["total"]) if d else 0, "free": int(d["free"]) if d else 0, "root": str(d["root"]) if d else "",
                    "last_scan": row["last_scan"] or 0, "state": row["state"] or "", "folders": row["folders"], "files": row["files"], "bytes": row["bytes"], "denied": row["denied"]})
    return out


def drives_state():
    conn = _db()
    try:
        return sync_drives(conn)
    finally:
        conn.close()


def set_drive_enabled(letter, flag):
    letter = str(letter or "").strip().upper()[:1]
    conn = _db()
    try:
        sync_drives(conn)
        row = conn.execute("SELECT letter FROM drives WHERE letter=?", (letter,)).fetchone()
        if row is None:
            return False
        conn.execute("UPDATE drives SET enabled=? WHERE letter=?", (1 if flag else 0, letter))
        if not flag:
            conn.execute("DELETE FROM folders WHERE drive=?", (letter,))
            conn.execute("UPDATE drives SET state='', folders=0, files=0, bytes=0, denied=0, last_scan=0 WHERE letter=?", (letter,))
        conn.commit()
        return True
    finally:
        conn.close()


def add_exclusion(path, remove=False):
    """Ajoute (ou retire) un dossier à ne pas cartographier ; ce qui est déjà dans la carte sous ce dossier est effacé."""
    p = str(path or "").strip().strip('"')
    if not p:
        return exclusions()
    norm = os.path.normpath(_real_path(p))
    conn = _db()
    try:
        cur = [x for x in _meta_get(conn, "exclusions", []) if os.path.normcase(os.path.normpath(x)) != os.path.normcase(norm)]
        if remove:
            conn.execute("UPDATE folders SET mtime_ns=0 WHERE path=?", (os.path.dirname(norm),))      # le dossier parent sera relu : l'ancien dossier exclu y reparaît
        else:
            cur.append(norm)
            pre = _prefix(norm)
            conn.execute("DELETE FROM folders WHERE path=? OR (path>? AND path<?)", (norm, pre, _sep_next(pre)))
        _meta_set(conn, "exclusions", cur)
        return cur
    finally:
        conn.close()


def erase_all():
    """« Oublie ma carte » : la carte et les choix retenus (alias). Les réglages de disques restent."""
    conn = _db()
    try:
        conn.execute("DELETE FROM folders")
        conn.execute("DELETE FROM aliases")
        conn.execute("UPDATE drives SET state='', folders=0, files=0, bytes=0, denied=0, last_scan=0")
        conn.commit()
    finally:
        conn.close()
    _LAST.clear()
    _PENDING.clear()


# ---------------------------------------------------------------- la cartographie (lecture seule)
def _is_reparse(entry):
    """Lien symbolique ou jonction : jamais suivi (boucles, doublons de dossiers)."""
    try:
        if entry.is_symlink():
            return True
        attrs = getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0)
        return bool(attrs & 0x400)
    except OSError:
        return False


def _read_dir(path):
    """Un seul dossier, lecture seule : (nombre de fichiers par type, nombre, octets, sous-dossiers [(nom, chemin)], inaccessible). Aucun contenu de fichier n'est lu."""
    counts = dict.fromkeys(TYPE_KEYS, 0)
    total_bytes, nfiles, subdirs, denied = 0, 0, [], False
    try:
        with os.scandir(path) as it:
            for e in it:
                try:
                    is_dir = e.is_dir(follow_symlinks=False)
                except OSError:
                    continue
                if is_dir:
                    nm = e.name
                    low = nm.lower()
                    if nm.startswith("$") or low in SKIP_ALL or _is_reparse(e):
                        continue
                    subdirs.append((nm, e.path))
                    continue
                nfiles += 1
                nm = e.name
                dot = nm.rfind(".")
                counts[_EXT_TYPE.get(nm[dot + 1:].lower(), "oth") if dot > 0 else "oth"] += 1
                try:
                    total_bytes += e.stat(follow_symlinks=False).st_size
                except OSError:
                    pass
    except OSError:
        denied = True
    return counts, nfiles, total_bytes, subdirs, denied


def _row_values(path, drive, depth, mtime_ns, scan_id, scanned, counts, nfiles, nbytes, denied, parent, name=None):
    nm = name if name is not None else (os.path.basename(str(path).rstrip("\\/")) or str(path))
    fold = _fold(nm)
    return (path, drive, nm, fold, fold.replace(" ", ""), parent, depth, mtime_ns, scan_id, 1 if scanned else 0, nfiles, nbytes,
            counts["img"], counts["vid"], counts["aud"], counts["doc"], counts["arc"], counts["exe"], counts["d3"], counts["cod"], counts["oth"], 1 if denied else 0)


_UPSERT = ("INSERT OR REPLACE INTO folders(path,drive,name,name_fold,name_squash,parent,depth,mtime_ns,scan_id,scanned,n_files,n_bytes,n_img,n_vid,n_aud,n_doc,n_arc,n_exe,n_d3,n_cod,n_oth,denied) "
           "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)")


def _excluded(path, excl):
    n = os.path.normcase(os.path.normpath(path))
    for x in excl:
        if n == x or n.startswith(x + os.sep):
            return True
    return False


def _scan_drive(conn, drive, scan_id, force=False):
    """Parcourt UN disque. Un dossier dont la date n'a pas changé n'est pas relu (ses sous-dossiers viennent de la carte). Renvoie True si terminé, False si arrêté."""
    letter, root = drive["letter"], str(drive["root"])
    excl = [os.path.normcase(os.path.normpath(_real_path(x))) for x in exclusions(conn)]
    stack = [(root, 0, "")]
    pending_rows, steps = [], 0
    while stack:
        if _STOP.is_set():
            break
        path, depth, parent = stack.pop()
        if depth > 0 and _excluded(path, excl):
            continue
        try:
            st = os.stat(path)
        except OSError:
            with _LOCK:
                _SCAN["denied"] += 1
            continue
        base = os.path.basename(path.rstrip("\\/"))
        shallow = base.lower() in SHALLOW and depth > 0 and letter == _system_letter()      # « Program Files » d'un disque de jeux (D:) est lu en entier
        stored = conn.execute("SELECT mtime_ns, scanned FROM folders WHERE path=?", (path,)).fetchone()
        name = (letter + ":") if depth == 0 else None
        with _LOCK:
            _SCAN["current"] = path
        if stored is not None and not force and stored["scanned"] and stored["mtime_ns"] == st.st_mtime_ns:
            conn.execute("UPDATE folders SET scan_id=? WHERE path=?", (scan_id, path))
            kids = [r[0] for r in conn.execute("SELECT path FROM folders WHERE parent=?", (path,))]
            if shallow:
                conn.execute("UPDATE folders SET scan_id=? WHERE parent=?", (scan_id, path))
            else:
                for k in kids:
                    stack.append((k, depth + 1, path))
            with _LOCK:
                _SCAN["folders"] += 1
        else:
            counts, nfiles, nbytes, subdirs, denied = _read_dir(path)
            pending_rows.append(_row_values(path, letter, depth, st.st_mtime_ns, scan_id, True, counts, nfiles, nbytes, denied, parent, name))
            for nm, sub in subdirs:
                if _excluded(sub, excl):
                    continue
                if shallow:
                    pending_rows.append(_row_values(sub, letter, depth + 1, 0, scan_id, False, dict.fromkeys(TYPE_KEYS, 0), 0, 0, False, path))
                else:
                    stack.append((sub, depth + 1, path))
            with _LOCK:
                _SCAN["folders"] += 1
                _SCAN["files"] += nfiles
                if denied:
                    _SCAN["denied"] += 1
        steps += 1
        if len(pending_rows) >= 400:
            conn.executemany(_UPSERT, pending_rows)
            conn.commit()
            pending_rows = []
        if steps % 300 == 0:
            time.sleep(0.002)                              # laisse respirer le disque et l'ordinateur
    if pending_rows:
        conn.executemany(_UPSERT, pending_rows)
    conn.commit()
    if _STOP.is_set():
        return False
    conn.execute("DELETE FROM folders WHERE drive=? AND scan_id<>?", (letter, scan_id))
    row = conn.execute("SELECT COUNT(*), COALESCE(SUM(n_files),0), COALESCE(SUM(n_bytes),0), COALESCE(SUM(denied),0) FROM folders WHERE drive=?", (letter,)).fetchone()
    conn.execute("UPDATE drives SET last_scan=?, state='ok', folders=?, files=?, bytes=?, denied=? WHERE letter=?", (time.time(), row[0], row[1], row[2], row[3], letter))
    conn.commit()
    return True


def _scan_done_text():
    s = scan_status()
    secs = (s["ended"] - s["started"]) if (s["ended"] and s["started"]) else 0
    ds, folders, files, nbytes, last = map_summary()
    if s["state"] == "stopped":
        return "Cartographie interrompue après %s : %s dossiers lus pour l'instant. Ce qui est lu est gardé ; « remets ma carte à jour » la termine vite." % (_dur(secs), _n(folders))
    if s["state"] == "error":
        return "La cartographie a échoué (%s). Rien n'a été modifié sur tes disques." % (s["note"] or "erreur")
    extra = (" %s dossiers n'étaient pas accessibles (ignorés)." % _n(s["denied"])) if s["denied"] else ""
    return ("✓ Cartographie terminée en %s : %s dossiers, %s fichiers comptés, %s sur %s.%s Tu peux dire « ouvre mon dossier images », « où est mon dossier … ? », « combien de place prend … ? »."
            % (_dur(secs), _n(folders), _n(files), _size(nbytes), _letters_text([x["letter"] for x in ds]), extra))


def _last_scan_seconds():
    if not _has_db():
        return None
    conn = _db()
    try:
        return _meta_get(conn, "last_scan_seconds")
    finally:
        conn.close()


def _scan_main(letters, force, cid=None, ctx=None):
    t0 = time.time()
    conn = _db()
    try:
        drives = [d for d in sync_drives(conn) if d["present"] and d["enabled"] and (not letters or d["letter"] in letters)]
        with _LOCK:
            _SCAN.update({"state": "scan", "started": time.time(), "ended": 0.0, "folders": 0, "files": 0, "denied": 0, "done": [], "todo": [d["letter"] for d in drives], "note": "", "drive": ""})
        scan_id = (conn.execute("SELECT COALESCE(MAX(scan_id),0) FROM folders").fetchone()[0] or 0) + 1
        stopped = False
        for d in drives:
            with _LOCK:
                _SCAN["drive"] = d["letter"]
            try:
                ok = _scan_drive(conn, d, scan_id, force)
            except Exception as exc:
                conn.execute("UPDATE drives SET state=? WHERE letter=?", ("erreur", d["letter"]))
                conn.commit()
                with _LOCK:
                    _SCAN["note"] = "Erreur sur %s: (%s)." % (d["letter"], exc.__class__.__name__)
                continue
            if not ok:
                row = conn.execute("SELECT COUNT(*), COALESCE(SUM(n_files),0), COALESCE(SUM(n_bytes),0), COALESCE(SUM(denied),0) FROM folders WHERE drive=?", (d["letter"],)).fetchone()
                conn.execute("UPDATE drives SET state='interrompu', folders=?, files=?, bytes=?, denied=? WHERE letter=?", (row[0], row[1], row[2], row[3], d["letter"]))
                conn.commit()
                stopped = True
                break
            with _LOCK:
                _SCAN["done"].append(d["letter"])
        with _LOCK:
            _SCAN.update({"state": "stopped" if stopped else "done", "ended": time.time(), "current": ""})
        if not stopped:
            _meta_set(conn, "last_scan_seconds", round(time.time() - t0, 2))
    except Exception as exc:
        with _LOCK:
            _SCAN.update({"state": "error", "ended": time.time(), "note": "La cartographie a échoué : %s" % exc.__class__.__name__})
    finally:
        conn.close()
    poster = getattr(ctx, "post_message", None)
    if callable(poster) and cid is not None:
        try:
            poster(cid, _scan_done_text())                           # la fin est ANNONCÉE ici : personne n'a à la deviner (le modèle local inventait des durées)
        except Exception:
            pass


def scan_running():
    t = _THREADS["scan"]
    return bool(t is not None and t.is_alive())


def start_scan(letters=None, force=False, wait=False, cid=None, ctx=None):
    """Lance la cartographie en arrière-plan (tous les disques fixes activés, ou ceux demandés). (démarrée, message)."""
    with _LOCK:
        if scan_running():
            return False, "La cartographie est déjà en cours."
        _STOP.clear()
        wanted = [str(x).upper()[:1] for x in (letters or [])]
        t = threading.Thread(target=_scan_main, args=(wanted, force, cid, ctx), daemon=True, name="jarvis-carte-scan")
        _THREADS["scan"] = t
        _SCAN["state"] = "scan"
        t.start()
    if wait:
        t.join()
    return True, ""


def stop_scan():
    if scan_running():
        _STOP.set()
        return True
    return False


def scan_status():
    with _LOCK:
        s = dict(_SCAN)
    s["running"] = scan_running()
    return s


def bulk_running():
    t = _THREADS["bulk"]
    return bool(t is not None and t.is_alive())


def prep_running():
    t = _THREADS["prep"]
    return bool(t is not None and t.is_alive())


def emergency_stop():
    out = []
    if scan_running():
        out.append("cartographie de l'ordinateur")
        _STOP.set()
    if dup_running():
        out.append("recherche de doublons")
        _STOP_DUP.set()
    if bulk_running():
        out.append("suppression des doublons")
        _STOP_BULK.set()
    if prep_running():
        _STOP_BULK.set()
    _PENDING.clear()
    return out


def busy():
    return scan_running() or dup_running() or bulk_running() or prep_running()


def jobs():
    """Ce que Carte fait en arrière-plan, pour le bandeau « Tâches en cours » de Jarvis : [{"id","titre","detail","stop","stop_body"}]."""
    out = []
    try:
        s, d = scan_status(), dup_status()
        if s["running"]:
            out.append({"id": "scan", "titre": "🗺 Cartographie des disques", "detail": "disque %s: — %s dossiers lus, %s fichiers" % (s["drive"] or "?", _n(s["folders"]), _n(s["files"])),
                        "stop": "/api/mod/carte/stop", "stop_body": {"what": "scan"}})
        if d["running"]:
            out.append({"id": "dups", "titre": "🔎 Recherche de doublons", "detail": "%s — étape « %s », %s fichiers vus, %s groupes possibles" % (str(d["path"])[-40:], d["stage"] or "…", _n(d["files"]), _n(d["groups"])),
                        "stop": "/api/mod/carte/stop", "stop_body": {"what": "dup"}})
        if prep_running():
            with _LOCK:
                b = dict(_BULK)
            out.append({"id": "plan", "titre": "📋 Plan de suppression des doublons", "detail": "groupe %s sur %s vérifié — rien n'est supprimé" % (_n(b["prep"]), _n(b["prep_total"])),
                        "stop": "/api/mod/carte/stop", "stop_body": {"what": "bulk"}})
        if bulk_running():
            with _LOCK:
                b = dict(_BULK)
            out.append({"id": "bulk", "titre": "🗑 Suppression des doublons", "detail": "%s copies sur %s à la Corbeille (%s)" % (_n(b["done"]), _n(b["total"]), _size(b["bytes"])),
                        "stop": "/api/mod/carte/stop", "stop_body": {"what": "bulk"}})
    except Exception:
        return out
    return out


def map_summary():
    """(disques cartographiés, dossiers, fichiers, octets, dernière mise à jour) pour les disques activés."""
    if not _has_db():
        return [], 0, 0, 0, 0
    conn = _db()
    try:
        ds = [d for d in sync_drives(conn) if d["enabled"] and d["folders"]]
    finally:
        conn.close()
    return ds, sum(d["folders"] for d in ds), sum(d["files"] for d in ds), sum(d["bytes"] for d in ds), max([d["last_scan"] for d in ds] or [0])


# ---------------------------------------------------------------- statistiques d'un dossier
def _subtree(conn, path):
    """Total du dossier ET de tout ce qu'il contient, d'après la carte : sous-dossiers, fichiers, octets, fichiers par type."""
    pre = _prefix(path)
    row = conn.execute("SELECT COUNT(*) c, COALESCE(SUM(n_files),0) f, COALESCE(SUM(n_bytes),0) b, COALESCE(SUM(n_img),0) img, COALESCE(SUM(n_vid),0) vid, COALESCE(SUM(n_aud),0) aud,"
                       " COALESCE(SUM(n_doc),0) doc, COALESCE(SUM(n_arc),0) arc, COALESCE(SUM(n_exe),0) exe, COALESCE(SUM(n_d3),0) d3, COALESCE(SUM(n_cod),0) cod, COALESCE(SUM(n_oth),0) oth"
                       " FROM folders WHERE path=? OR (path>? AND path<?)", (path, pre, _sep_next(pre))).fetchone()
    st = {k: int(row[k]) for k in ("f", "b", "img", "vid", "aud", "doc", "arc", "exe", "d3", "cod", "oth")}
    st["folders"] = max(0, int(row["c"]) - 1)
    return st


def _direct_stats(r):
    return {"f": r["n_files"], "b": r["n_bytes"], "img": r["n_img"], "vid": r["n_vid"], "aud": r["n_aud"], "doc": r["n_doc"], "arc": r["n_arc"], "exe": r["n_exe"], "d3": r["n_d3"],
            "cod": r["n_cod"], "oth": r["n_oth"], "folders": 0}


def describe_stats(st, bold=False):
    """« 4 200 images, 3 vidéos, 12,4 Go (12 sous-dossiers) » ; bold : la taille en gras (l'information demandée saute aux yeux)."""
    if not st or (not st.get("f") and not st.get("folders")):
        return "dossier vide"
    kinds = sorted(((st.get(k, 0), k) for k in TYPE_KEYS), reverse=True)
    parts = ["%s %s" % (_n(n), TYPE_LABEL[k] if n > 1 or k in ("oth",) else TYPE_LABEL[k].rstrip("s") if k in ("img", "vid", "doc", "arc", "exe") else TYPE_LABEL[k]) for n, k in kinds[:2] if n > 0]
    out = ", ".join(parts) if parts else "aucun fichier"
    if st.get("b"):
        out += ", " + (("**%s**" % _size(st["b"])) if bold else _size(st["b"]))
    if st.get("folders"):
        out += " (%s sous-dossier%s)" % (_n(st["folders"]), "s" if st["folders"] > 1 else "")
    return out


# ---------------------------------------------------------------- recherche d'un dossier : classement
_SYSTEM_PARTS = {"appdata", "program files", "program files (x86)", "programdata", "windows", "$recycle.bin"}
_PROFILE_RX = re.compile(r"^(?:[A-Za-z]:)?[\\/]+users[\\/]+[^\\/]+[\\/]+(?:onedrive[^\\/]*[\\/]+)?[^\\/]+$", re.I)


def _query_info(name):
    f = _fold(name)
    core = _core(f)
    toks = core.split()
    sq, csq = f.replace(" ", ""), core.replace(" ", "")
    group = _GROUP_OF.get(core) if len(toks) == 1 else None
    return {"fold": f, "core": core, "toks": toks, "sq": sq, "csq": csq, "group": group}


def alias_key(name):
    q = _query_info(name)
    return re.sub(r"s$", "", q["csq"]) if len(q["csq"]) > 3 else q["csq"]


def _classify(row, q):
    nf = row["name_fold"]
    nsq = row["name_squash"]
    ncore = _core(nf)
    ncsq = ncore.replace(" ", "")
    if not nsq:
        return None, 0
    if nsq in _variants(q["sq"]):
        return "exact", 100                                   # le nom tapé, tel quel (pluriel / espaces près)
    if (ncsq and ncsq in _variants(q["csq"])) or nsq in _variants(q["csq"]):
        return "core", 95                                     # « images » ↔ « Mes images » : même nom à l'article près
    if q["group"]:
        words = {w for w, g in _GROUP_OF.items() if g == q["group"]}
        if ncsq in {w.replace(" ", "") for w in words}:
            return "syn", 85
        if words & set(nf.split()):
            return "token", 58
    toks = set(nf.split())
    if q["toks"] and all((t in toks) or (t + "s" in toks) or (t.endswith("s") and t[:-1] in toks) for t in q["toks"]):
        return "token", 62
    if len(q["csq"]) >= 4 and q["csq"] in nsq:
        return "part", 40
    return None, 0


def _noise_penalty(path, q):
    parts = [p for p in re.split(r"[\\/]+", str(path)) if p][:-1]
    pen, system = 0, False
    qtoks = set(q["toks"])
    for part in parts:
        low = part.lower()
        if low in _SYSTEM_PARTS:
            system = True
            continue
        toks = set(_fold(part).split())
        if (toks & NOISE) - qtoks or re.search(r"\d{5,}", part) or low.endswith(("_files", " files", "_fichiers")):
            pen += 12
    return -min(pen, 48) - (40 if system else 0)


def _profile_bonus(path, depth, q):
    if q["group"] and depth <= 4 and _PROFILE_RX.match(str(path)):
        return 20
    return 0


def _fit(st, group):
    key = {"img": "img", "vid": "vid", "aud": "aud", "doc": "doc"}.get(group)
    if not key:
        return min(8.0, math.log10(1 + (st or {}).get("f", 0)))
    tgt = (st or {}).get(key, 0)
    files = (st or {}).get("f", 0)
    if tgt <= 0:
        return -25.0
    return 25.0 * min(1.0, math.log10(1 + tgt) / 3.0) + 12.0 * (tgt / max(1, files))


def _depth_score(depth):
    if depth <= 1:
        return 12.0
    if depth == 2:
        return 6.0
    return -min(40.0, 5.0 * (depth - 2))


def rank(rows, q, stats_fn):
    """Classe des dossiers déjà trouvés (dicts de la carte ou d'une recherche directe) pour la requête q. stats_fn(row) → statistiques du dossier."""
    pre = []
    for r in rows:
        cls, base = _classify(r, q)
        if cls is None:
            continue
        s = base + _depth_score(r["depth"]) + _noise_penalty(r["path"], q) + _profile_bonus(r["path"], r["depth"], q)
        pre.append((s, cls, r))
    pre.sort(key=lambda x: (-x[0], len(x[2]["path"]), x[2]["path"].lower()))
    out = []
    now = time.time()
    for s, cls, r in pre[:30]:
        st = stats_fn(r)
        s += _fit(st, q["group"])
        try:
            if r.get("mtime_ns") and now - r["mtime_ns"] / 1e9 < 90 * 86400:
                s += 4
        except (TypeError, ValueError):
            pass
        out.append({"path": r["path"], "name": r["name"], "drive": r["drive"], "depth": r["depth"], "score": round(s, 1), "cls": cls, "stats": st})
    out.sort(key=lambda c: (-c["score"], len(c["path"]), c["path"].lower()))
    return out


def _fuzzy_rows(conn, q, letters):
    import difflib
    if len(q["csq"]) < 4:
        return []
    names = [r[0] for r in conn.execute("SELECT DISTINCT name_squash FROM folders WHERE depth>0 AND length(name_squash) BETWEEN ? AND ?", (len(q["csq"]) - 3, len(q["csq"]) + 3))]
    if not names:
        return []
    close = difflib.get_close_matches(q["csq"], names, n=6, cutoff=0.82)
    rows = []
    for nm in close:
        for r in conn.execute("SELECT * FROM folders WHERE name_squash=? LIMIT 20", (nm,)):
            d = {k: r[k] for k in r.keys()}
            if not letters or d["drive"] in letters:
                d["_fuzzy"] = difflib.SequenceMatcher(None, q["csq"], nm).ratio()
                rows.append(d)
    return rows


def search(name, letters=None, conn=None, live_rows=None):
    """Dossiers de la carte (ou de `live_rows`) qui peuvent être « name », du plus probable au moins probable."""
    q = _query_info(name)
    if not q["toks"]:
        return []
    own = conn is None
    if live_rows is not None:
        rows = [r for r in live_rows if not letters or r["drive"] in letters]
        res = rank(rows, q, _direct_stats)
        return res
    conn = conn or _db()
    try:
        cond, args = [], []
        if q["group"]:
            for w, g in _GROUP_OF.items():
                if g == q["group"]:
                    cond.append("name_fold LIKE ?")
                    args.append("%" + w + "%")
        else:
            big = max(q["toks"], key=len)
            cond.append("name_fold LIKE ?")
            args.append("%" + (big[:-1] if big.endswith("s") and len(big) > 3 else big) + "%")
        sql = "SELECT * FROM folders WHERE depth>0 AND (" + " OR ".join(cond) + ")"
        if letters:
            sql += " AND drive IN (" + ",".join("?" * len(letters)) + ")"
            args += list(letters)
        rows = [{k: r[k] for k in r.keys()} for r in conn.execute(sql + " ORDER BY depth LIMIT 6000", args)]      # les dossiers peu profonds d'abord si beaucoup portent ce nom
        res = rank(rows, q, lambda r: _subtree(conn, r["path"]))
        if not res or res[0]["score"] < 50:
            fz = _fuzzy_rows(conn, q, letters)
            if fz:
                extra = rank([dict(r, name_squash=q["csq"], name_fold=q["core"]) for r in fz], q, lambda r: _subtree(conn, r["path"]))
                seen = {c["path"] for c in res}
                for c, r in zip(extra, fz):
                    if c["path"] not in seen:
                        c["cls"] = "fuzzy"
                        res.append(c)
                res.sort(key=lambda c: (-c["score"], len(c["path"]), c["path"].lower()))
        return res[:12]
    finally:
        if own:
            conn.close()


def decide(cands):
    """("direct", candidat) | ("ask", [3 meilleurs]) | ("none", []). Direct seulement s'il n'y a pas de doute : un seul dossier porte ce nom, ou un seul candidat."""
    if not cands:
        return "none", []
    if len(cands) == 1:
        return "direct", cands[0]
    for tier in ("exact", "core"):
        same = [c for c in cands if c["cls"] == tier]
        if same:
            if len(same) == 1 and cands[0] is same[0] and cands[0]["score"] - cands[1]["score"] >= 25:
                return "direct", cands[0]
            break                                             # plusieurs dossiers de ce nom (ou un concurrent proche) : on demande
    return "ask", cands[:SEARCH_LIMIT_SHOW]


def live_rows(roots, seconds=LIVE_SECONDS, depth_max=4):
    """Sans carte : un parcours rapide et borné (niveaux et durée) des disques demandés, au même format que la carte. [(lignes, nombre de dossiers regardés)]."""
    rows, scanned = [], 0
    deadline = time.monotonic() + seconds
    level = [(str(d["root"]), d["letter"]) for d in roots]
    for depth in range(depth_max):
        nxt = []
        for path, letter in level:
            if time.monotonic() > deadline:
                return rows, scanned
            counts, nfiles, nbytes, subdirs, denied = _read_dir(path)
            if depth > 0:
                nm = os.path.basename(path.rstrip("\\/"))
                v = _row_values(path, letter, depth, 0, 0, True, counts, nfiles, nbytes, denied, "", nm)
                rows.append(dict(zip(("path", "drive", "name", "name_fold", "name_squash", "parent", "depth", "mtime_ns", "scan_id", "scanned", "n_files", "n_bytes", "n_img", "n_vid", "n_aud",
                                      "n_doc", "n_arc", "n_exe", "n_d3", "n_cod", "n_oth", "denied"), v)))
            scanned += 1
            for nm, sub in subdirs:
                if nm.lower() in SHALLOW and letter == _system_letter():
                    continue
                nxt.append((sub, letter))
        level = nxt
    return rows, scanned


# ---------------------------------------------------------------- choix retenus (« mon dossier images » = ce dossier-là)
def alias_get(name):
    if not _has_db():
        return None
    conn = _db()
    try:
        row = conn.execute("SELECT path FROM aliases WHERE key=?", (alias_key(name),)).fetchone()
        if row is None:
            return None
        if os.path.isdir(row[0]):
            return row[0]
        conn.execute("DELETE FROM aliases WHERE key=?", (alias_key(name),))
        conn.commit()
        return None
    finally:
        conn.close()


def alias_set(name, path):
    conn = _db()
    try:
        conn.execute("INSERT OR REPLACE INTO aliases(key,label,path,t) VALUES(?,?,?,?)", (alias_key(name), _query_info(name)["core"] or str(name), str(path), time.time()))
        conn.commit()
    finally:
        conn.close()


def alias_forget(name):
    conn = _db()
    try:
        cur = conn.execute("DELETE FROM aliases WHERE key=?", (alias_key(name),))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def aliases_all():
    conn = _db()
    try:
        return [{"key": r["key"], "label": r["label"], "path": r["path"]} for r in conn.execute("SELECT * FROM aliases ORDER BY label")]
    finally:
        conn.close()


# ---------------------------------------------------------------- doublons (lecture seule)
def dup_running():
    t = _THREADS["dup"]
    return bool(t is not None and t.is_alive())


def dup_status():
    with _LOCK:
        s = dict(_DUP)
    s["running"] = dup_running()
    return s


def stop_dups():
    if dup_running():
        _STOP_DUP.set()
        return True
    return False


def _dup_walk(root):
    """Fichiers (chemin, taille) d'un dossier et de ses sous-dossiers, sans suivre les liens ni entrer dans les dossiers système, dépôts ou dépendances. Lecture seule."""
    stack, out, truncated = [str(root)], [], False
    while stack and not _STOP_DUP.is_set():
        folder = stack.pop()
        try:
            with os.scandir(folder) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            low = e.name.lower()
                            if e.name.startswith("$") or low in SKIP_ALL or low in SHALLOW or _is_reparse(e):
                                continue
                            stack.append(e.path)
                        elif e.is_file(follow_symlinks=False):
                            size = e.stat(follow_symlinks=False).st_size
                            if size >= DUP_MIN_BYTES:
                                out.append((e.path, size))
                                if len(out) >= DUP_MAX_FILES:
                                    return out, True
                    except OSError:
                        continue
        except OSError:
            continue
        with _LOCK:
            _DUP["files"] = len(out)
    return out, truncated


def _hash_partial(path, size):
    h = hashlib.blake2b(digest_size=16)
    h.update(str(size).encode())
    with open(path, "rb") as fh:
        h.update(fh.read(DUP_PARTIAL))
        if size > 2 * DUP_PARTIAL:
            fh.seek(size - DUP_PARTIAL)
            h.update(fh.read(DUP_PARTIAL))
    return h.digest()


def _hash_full(path):
    h = hashlib.blake2b(digest_size=20)
    with open(path, "rb") as fh:
        while True:
            if _STOP_DUP.is_set():
                return None
            chunk = fh.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
    return h.digest()


def _same_inode_dedupe(paths):
    seen, out = set(), []
    for p in paths:
        try:
            st = os.stat(p)
            key = (st.st_dev, st.st_ino) if st.st_ino else None
        except OSError:
            continue
        if key is not None:
            if key in seen:
                continue
            seen.add(key)
        out.append(p)
    return out


def find_duplicates(root):
    """Groupes de fichiers IDENTIQUES dans un dossier : taille, puis empreinte partielle, puis empreinte complète. Renvoie (groupes, fichiers vus, tronqué, interrompu).
    Un groupe : {"size", "paths"}. Rien n'est modifié."""
    with _LOCK:
        _DUP.update({"stage": "taille", "files": 0, "groups": 0})
    files, truncated = _dup_walk(root)
    by_size = {}
    for p, s in files:
        by_size.setdefault(s, []).append(p)
    cands = {s: ps for s, ps in by_size.items() if len(ps) > 1}
    with _LOCK:
        _DUP["stage"] = "empreinte partielle"
        _DUP["groups"] = sum(1 for _ in cands)
    by_part = {}
    for s, ps in cands.items():
        for p in _same_inode_dedupe(ps):
            if _STOP_DUP.is_set():
                return [], len(files), truncated, True
            try:
                by_part.setdefault((s, _hash_partial(p, s)), []).append(p)
            except OSError:
                continue
    cands2 = {k: ps for k, ps in by_part.items() if len(ps) > 1}
    with _LOCK:
        _DUP["stage"] = "empreinte complète"
        _DUP["groups"] = len(cands2)
    groups = []
    for (s, _h), ps in cands2.items():
        by_full = {}
        for p in ps:
            try:
                d = _hash_full(p)
            except OSError:
                continue
            if d is None:
                return [], len(files), truncated, True
            by_full.setdefault(d, []).append(p)
        for same in by_full.values():
            if len(same) > 1:
                groups.append({"size": s, "paths": sorted(same, key=lambda x: (len(x), x.lower()))})
        with _LOCK:
            _DUP["groups"] = len(groups)
    groups.sort(key=lambda g: -g["size"] * (len(g["paths"]) - 1))
    return groups, len(files), truncated, _STOP_DUP.is_set()


def write_dup_report(root, groups):
    """Rapport CSV (séparateur « ; », lisible dans Excel) dans le dossier de données de la carte. Renvoie le chemin."""
    folder = _base() / "rapports"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / ("doublons_%s.csv" % datetime.datetime.now().strftime("%Y%m%d_%H%M%S"))
    lines = ["groupe;copies;taille_octets;espace_en_trop_octets;chemin"]
    for i, g in enumerate(groups, 1):
        extra = g["size"] * (len(g["paths"]) - 1)
        for p in g["paths"]:
            lines.append('%d;%d;%d;%d;"%s"' % (i, len(g["paths"]), g["size"], extra, p.replace('"', '""')))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8-sig")
    return path


def _group_line(i, g):
    shown = " | ".join(g["paths"][:3]) + (" | …" if len(g["paths"]) > 3 else "")
    return "%d. %d copies de %s : %s" % (i, len(g["paths"]), _size(g["size"]), shown)


def _hint_lines():
    return ["Pour comparer : « ouvre le groupe 1 » (les deux copies s'ouvrent côte à côte). Pour en supprimer une : « supprime la copie 2 » (plan, puis ton « oui », puis Corbeille de Windows).",
            "Pour supprimer TOUS les doublons identiques d'un coup : « supprime tous les doublons » (plan chiffré, un seul « oui », une copie gardée par groupe). La liste revient à tout moment : « montre-moi la liste »."]


def dup_text(root, groups, seen, truncated, stopped, report, secs=None):
    if stopped:
        return "Recherche de doublons interrompue dans %s (%s fichiers regardés). Rien n'a été modifié." % (root, _n(seen))
    extra = sum(g["size"] * (len(g["paths"]) - 1) for g in groups)
    nfiles = sum(len(g["paths"]) for g in groups)
    head = "Doublons dans %s : %s fichiers regardés" % (root, _n(seen)) + ((" en %s" % _dur(secs)) if secs else "") + (" (limite atteinte : le dossier est très gros, le reste n'a pas été regardé)" if truncated else "") + "."
    if not groups:
        return head + " Aucun doublon : pas deux fichiers identiques (de 1 Ko ou plus). Rien n'a été modifié."
    lines = [head, "%s groupe%s de fichiers identiques, %s fichiers au total : %s en trop (récupérables si tu gardes une copie par groupe)." % (_n(len(groups)), "s" if len(groups) > 1 else "", _n(nfiles), _size(extra)),
             "Les plus lourds :"]
    for i, g in enumerate(groups[:LIST_FIRST], 1):
        lines.append(_group_line(i, g))
    lines.append("Rapport complet (tous les groupes) : %s" % report)
    lines += _hint_lines()
    lines.append("C'est un rapport : je n'ai rien supprimé ni déplacé, et je ne le ferai jamais sans plan ni ton « oui ».")
    rest = groups[LIST_FIRST:LIST_SHOWN]
    if rest:
        lines.append("Suite de la liste (groupes %d à %d sur %s) — « la suite » pour continuer :" % (LIST_FIRST + 1, LIST_FIRST + len(rest), _n(len(groups))))
        lines += [_group_line(i, g) for i, g in enumerate(rest, LIST_FIRST + 1)]
    return "\n".join(lines)


# ---------------------------------------------------------------- la liste du dernier rapport : retrouvée à tout moment (mémoire, sinon le fichier CSV)
def _report_files():
    folder = _base(False) / "rapports"
    try:
        return sorted(folder.glob("doublons_*.csv"))
    except OSError:
        return []


def _load_report(path):
    """Les groupes d'un rapport CSV, dans l'ordre (et la numérotation) du fichier. [] si illisible."""
    groups, index = [], {}
    try:
        with open(path, "r", encoding="utf-8-sig", newline="") as fh:
            rows = csv.reader(fh, delimiter=";")
            next(rows, None)
            for row in rows:
                if len(row) < 5:
                    continue
                try:
                    key, size = int(row[0]), int(row[2])
                except ValueError:
                    continue
                if key not in index:
                    index[key] = {"size": size, "paths": []}
                    groups.append(index[key])
                index[key]["paths"].append(row[4])
    except (OSError, csv.Error, UnicodeDecodeError):
        return []
    return [g for g in groups if len(g["paths"]) > 1]


def _common_root(groups):
    heads = [os.path.dirname(p) for g in groups[:50] for p in g["paths"]]
    if not heads:
        return ""
    try:
        return os.path.commonpath(heads) if os.name == "nt" or all(h.startswith("/") for h in heads) else os.path.commonprefix(heads).rstrip("\\/")
    except ValueError:
        return ""


def _dup_context(cid):
    """Vrai si cette conversation vient de parler de doublons (groupe ouvert, recherche, liste, plan) : alors « supprime la copie 2 » ou « ouvre-les » nous concerne."""
    fo = _FOCUS.get(cid)
    if fo and time.time() - fo["t"] <= 1200:
        return True
    j = _JOB.get(cid)
    if j and j["kind"] in ("dup", "bulk") and time.time() - j["t"] <= 3600 and _MSGNO.get(cid, 0) - j["no"] <= 15:
        return True
    lp = _LISTPOS.get(cid)
    return bool(lp and _MSGNO.get(cid, 0) - lp["no"] <= 10)


def _groups_live():
    """Le dernier rapport de doublons, SANS date limite : en mémoire, sinon relu depuis le dernier fichier CSV (même après un redémarrage de Jarvis)."""
    g = _GROUPS
    if g["groups"]:
        return g
    if g.get("nodisk"):
        return None
    files = _report_files()
    if not files:
        return None
    path = files[-1]                                                  # seul le plus récent compte : un rapport vide (tout supprimé) ne fait pas ressortir un vieux
    groups = _load_report(path)
    if not groups:
        return None
    try:
        when = os.path.getmtime(path)
    except OSError:
        when = time.time()
    with _LOCK:
        g.update({"root": _common_root(groups), "groups": groups, "t": when, "cid": None, "file": str(path), "nodisk": False})
    return g


def _report_head(g):
    groups = g["groups"]
    extra = sum(x["size"] * (len(x["paths"]) - 1) for x in groups)
    nfiles = sum(len(x["paths"]) for x in groups)
    when = datetime.datetime.fromtimestamp(g["t"]).strftime("%d/%m/%Y à %H:%M") if g["t"] else "date inconnue"
    where = (" dans %s" % g["root"]) if g.get("root") else ""
    return "Dernier rapport de doublons (%s)%s : %s groupe%s, %s fichiers au total, %s en trop." % (when, where, _n(len(groups)), "s" if len(groups) > 1 else "", _n(nfiles), _size(extra))


def _list_text(cid, start=0):
    """Les 5 premiers groupes (les plus lourds) en clair, puis le reste à la suite (le chat le replie : « Voir la suite »)."""
    g = _groups_live()
    if not g:
        return "Je n'ai aucun rapport de doublons en mémoire ni sur le disque. Dis « cherche les doublons dans mon dossier … »."
    groups = g["groups"]
    n = len(groups)
    if start >= n:
        _LISTPOS.pop(cid, None)
        return "C'est la fin de la liste : %s groupes en tout." % _n(n)
    lines = []
    if start == 0:
        lines += [_report_head(g), "Les plus lourds :"]
        lines += [_group_line(i, x) for i, x in enumerate(groups[:LIST_FIRST], 1)]
        lines.append("Pour comparer : « ouvre le groupe 1 ». Une copie : « supprime la copie 2 ». Tout d'un coup : « supprime tous les doublons » (plan chiffré, un seul « oui »).")
        stop = min(n, LIST_SHOWN)
        first = LIST_FIRST
    else:
        stop = min(n, start + LIST_PAGE)
        first = start
        lines.append("Groupes %d à %d sur %s :" % (start + 1, stop, _n(n)))
    if stop > first:
        if start == 0:
            lines.append("Suite de la liste (groupes %d à %d sur %s) :" % (first + 1, stop, _n(n)))
        lines += [_group_line(i, x) for i, x in enumerate(groups[first:stop], first + 1)]
    if stop < n:
        _LISTPOS[cid] = {"next": stop, "no": _MSGNO.get(cid, 0)}
        lines.append("« la suite » pour les groupes suivants (%s restants)." % _n(n - stop))
    else:
        _LISTPOS.pop(cid, None)
        lines.append("C'est la fin de la liste.")
    return "\n".join(lines)


def _dup_main(root, cid, ctx):
    try:
        groups, seen, truncated, stopped = find_duplicates(root)
        report = write_dup_report(root, groups) if (groups and not stopped) else ""
        text = dup_text(root, groups, seen, truncated, stopped, report, time.time() - _DUP["started"] if _DUP["started"] else None)
        with _LOCK:
            _DUP.update({"state": "stopped" if stopped else "done", "ended": time.time(), "report": str(report), "text": text, "groups": len(groups), "files": seen, "stage": ""})
        _log(ctx, "doublons", root, "%d groupes" % len(groups))
        if not stopped:
            with _LOCK:
                _GROUPS.update({"root": str(root), "groups": groups, "t": time.time(), "cid": cid, "file": str(report), "nodisk": not groups})       # pour « ouvre le groupe 1 », « supprime la copie 2 », « supprime tous les doublons »
        poster = getattr(ctx, "post_message", None)
        stamp = _AUTOPLAN.pop(cid, 0)
        auto = bool(stamp) and time.time() - stamp < 86400 and not stopped and bool(groups)
        if callable(poster) and cid is not None:
            poster(cid, text)
        if auto and cid is not None:
            _bulk_prep_thread(ctx, cid)
    except Exception as exc:
        with _LOCK:
            _DUP.update({"state": "error", "ended": time.time(), "note": "La recherche de doublons a échoué : " + exc.__class__.__name__, "stage": ""})
        poster = getattr(ctx, "post_message", None)
        if callable(poster) and cid is not None:
            poster(cid, "La recherche de doublons a échoué (%s). Rien n'a été modifié." % exc.__class__.__name__)


def dup_refusal(path):
    """Raison de refuser un dossier pour les doublons (None si permis) : inexistant, ou dossier système."""
    p = _real_path(path)
    if not os.path.isdir(p):
        return "Ce dossier n'existe pas : %s." % path
    parts = [x.lower() for x in re.split(r"[\\/]+", os.path.normpath(p)) if x]
    if any(x in ("windows", "program files", "program files (x86)", "programdata", "appdata", "$recycle.bin", "system volume information") for x in parts):
        return "Je ne cherche pas de doublons dans un dossier système ou d'applications (%s) : ce serait long et sans intérêt." % path
    return None


def start_dups(path, cid=None, ctx=None, wait=False):
    """Lance la recherche de doublons en arrière-plan. (démarrée, message)."""
    why = dup_refusal(path)
    if why:
        return False, why
    with _LOCK:
        if dup_running():
            return False, "Une recherche de doublons est déjà en cours."
        _STOP_DUP.clear()
        _DUP.update({"state": "scan", "path": str(path), "stage": "taille", "files": 0, "groups": 0, "started": time.time(), "ended": 0.0, "report": "", "text": "", "note": ""})
        t = threading.Thread(target=_dup_main, args=(_real_path(path), cid, ctx), daemon=True, name="jarvis-carte-doublons")
        _THREADS["dup"] = t
        t.start()
    if wait:
        t.join()
    return True, ""


# ---------------------------------------------------------------- phrases : outils de lecture
_R_OPEN = re.compile(r"\b(?:ouvre|ouvres|ouvrir|ouvrez|lance|lances|lancer|affiche|afficher|montre|montrer|(?:va|vas|aller) (?:y|dans|sur|au|aux|a|vers|voir)|emmene|amene|navigue)\b")
_R_WHERE = re.compile(r"\b(?:ou (?:est|sont|se trouve|se trouvent|se cache|se planque|se range|ai je mis|j ai mis)|c est ou|cherche|chercher|recherche|rechercher|trouve|trouver|localise|localiser|retrouve|retrouver|repere|reperer)\b")
_R_SIZE = re.compile(r"\bvolume (?:de|du|d) (?:mon |ma |mes |le |la |les |ce |l )?(?:dossiers?|repertoires?)\b|\b(?:combien (?:de place|d espace|de go|de mo|de to|de gigas?|ca pese|il pese|pese|prend)|(?:place|espace) (?:prend|occupe|prise|utilise|pris)|pese|poids|taille)\b")
_R_DUPS = re.compile(r"\b(?:doublons?|en double|identiques?|dupliques?|duplicatas?)\b")
_R_DELETE = re.compile(r"\b(?:supprim\w*|efface\w*|enleve\w*|vire\w*|nettoie\w*|elimine\w*|detruis\w*|jette\w*)\b")
_R_DESTRUCT = re.compile(r"\b(?:supprim\w*|efface\w*|deplace\w*|renomm\w*|formate\w*|copie\w*|copier|range\w*|trie\w*|vide\w*|nettoie\w*|detruis\w*|elimine\w*)\b")
_R_ERASE = re.compile(r"\b(?:oublie|oubliez|oublier|efface|effacer|effacez|supprime|supprimer|vide|vider|reinitialise|reinitialiser|remets a zero)\b.{0,30}\bcarte\b")
_R_OTHER_CARD = re.compile(r"\bcartes? (?:graphique|bancaire|sd|memoire|mere|son|reseau|d identite|grise|vitale|video|de credit|cadeau|postale|wifi)\b")
_R_SCAN = re.compile(r"\b(?:cartograph\w*|mappe\w*|mapper|indexe\w*|indexer|scanne\w*|scanner|rescanne\w*)\b")
_R_SCAN_TARGET = re.compile(r"\b(?:disques?|lecteurs?|ordinateur|pc|machine|tout|tous|toutes|partitions?|volumes?|carte|dossiers|mon systeme)\b")
_R_MAKE = re.compile(r"\b(?:cree|creer|fais|faire|construis|construire|genere|generer|lance|lancer|etablis|etablir|dresse|dresser|prepare|preparer|demarre|demarrer)\b.{0,25}\bcarte\b")
_R_REFRESH = re.compile(r"\b(?:a jour|actualis\w*|rafraichi\w*|refais|refaire|relance\w*|rescanne\w*|met a jour|mettre a jour|mise a jour)\b")
_R_STOP = re.compile(r"\b(?:arrete\w*|stoppe\w*|stop|interromps|interrompre|interromp\w*|annule\w*|abandonne\w*)\b.{0,40}\b(?:cartographie|carte|scan|doublons?|recherche|suppression|corbeille|plan)\b")
_R_STATUS = re.compile(r"\b(?:ou en est|ou en sont|avancement|progression|etat|c est fini|est ce fini|est ce termine|est elle (?:prete|finie|terminee)|termine)\b.{0,40}\b(?:carte|cartographie|scan|doublons?|recherche)\b|\bma carte\b.{0,20}\b(?:contient|couvre|connait)\b")
_R_DISKLIST = re.compile(r"\b(?:liste|listes|lister|affiche|afficher|montre|montrer|donne|donnes|dis moi|quels? sont|quel est|c est quoi)\b.{0,30}\b(?:disques?|lecteurs?|volumes?|partitions?)\b|\b(?:disques?|lecteurs?) (?:fixes?|de l ordinateur|de mon (?:pc|ordinateur))\b")
_R_DISK_EXCL = re.compile(r"\b(?:ne|n)\b.{0,30}\bpas\b|\b(?:exclus\w*|exclu|retire\w*|enleve\w*|desactive\w*|ignore\w*|sauf|oublie\w*)\b")
_R_DISK_INCL = re.compile(r"\b(?:inclus\w*|ajoute\w*|reactive\w*|active\w*|remets|rajoute\w*|reinclus\w*)\b")
_R_GATE = re.compile(r"carte|cartograph|disque|lecteur|volume|partition|dossier|doublon|en double|mappe|indexe|scanne|combien|\b[a-z]:")
_R_PATH = re.compile(r"[A-Za-z]:[\\/][^\"«»<>|?*\r\n]*|[A-Za-z]:(?![A-Za-z0-9])")
_NAME_RX = re.compile(r"\b(?:dossiers?|repertoires?)\s+(?:(?:nomme|appele|intitule|qui s appelle|s appelant)\s+)?(?P<name>.+?)"
                      r"(?=\s+(?:sur|dans|vers|depuis|au|aux|qui|que|pour|ou)\b|\s+(?:du|de|de la|de l)\s+(?:disque|lecteur|volume|partition)\b"
                      r"|\s+(?:s il te plait|s il vous plait|stp|svp|merci)\b|\s+(?:et|puis|ensuite)\s+\w+|$)")
_ANAPHOR = re.compile(r"\b(?:ce dossier|ce repertoire|le meme dossier|dedans|celui la|celui ci|il|elle|y)\b")
_ORD = {"premier": 1, "premiere": 1, "1er": 1, "1ere": 1, "deuxieme": 2, "second": 2, "seconde": 2, "2eme": 2, "troisieme": 3, "3eme": 3, "quatrieme": 4, "4eme": 4,
        "cinquieme": 5, "5eme": 5, "sixieme": 6, "6eme": 6, "septieme": 7, "huitieme": 8, "neuvieme": 9, "dixieme": 10}
_NUMW = {"un": 1, "une": 1, "deux": 2, "trois": 3, "quatre": 4, "cinq": 5, "six": 6, "sept": 7, "huit": 8, "neuf": 9, "dix": 10}
_R_DEFAULT = re.compile(r"^(?:(?:oui|ouais|ok|okay|d accord|dac|parfait) )*(?:oui|ouais|ok|okay|d accord|dac|vas y|allez|go|parfait|ca marche|c est (?:ca|bon|celui la|lui)|celui la|celui ci|celle la"
                        r"|(?:ouvre|montre|affiche|lance) (?:le|la|moi le|le moi|moi ca|ca|celui la))(?: moi| s il te plait| stp| svp| merci)*$")
_R_NONE = re.compile(r"^(?:non|aucun|aucune|annule|annuler|laisse tomber|stop|pas celui la|ni l un ni l autre|rien|finalement non)\b")
_R_YES = re.compile(r"^(?:oui|ouais|ok|okay|d accord|dac|vas y|allez|go|confirme|je confirme|oui je confirme|yes)\b")


def _letters_in(raw, valid):
    """Lettres de disques citées dans la phrase (« disque D », « les disques C et H », « H: », « sur H »)."""
    out = []
    for m in re.finditer(r"(?i:\b(?:disques?|lecteurs?|volumes?|partitions?))\s+(?:(?:dur|local|fixe)s?\s+)*([A-Za-z](?::|(?![A-Za-z0-9]))(?:\s*(?:,|et|ou|puis|\+)\s*[A-Za-z](?::|(?![A-Za-z0-9])))*)", raw):
        out += [x.upper() for x in re.findall(r"[A-Za-z]", m.group(1))]
    out += [m.group(1).upper() for m in re.finditer(r"(?<![A-Za-z0-9])([A-Za-z]):", raw)]
    for m in re.finditer(r"(?i:\b(?:sur|le|pas|sauf|seulement|uniquement|et|vers|dans|avec|ni|du)\s+(?:le\s+)?)([A-Z])(?![A-Za-z0-9'’])", raw):
        if m.group(1).upper() in valid:
            out.append(m.group(1).upper())
    seen, res = set(), []
    for x in out:
        if x not in seen:
            seen.add(x)
            res.append(x)
    return res


def _picks(f, n):
    """Choix dans une liste de n éléments : {"idx": [numéros], "all", "none", "default", "unless"}. f = phrase repliée."""
    out = {"idx": [], "all": False, "none": False, "default": False, "unless": False}
    if _R_NONE.search(f) and not re.search(r"\b\d\b|premier|deuxieme|second|troisieme|dernier", f):
        out["none"] = True
        return out
    if _R_DEFAULT.search(f):
        out["default"] = True
    out["unless"] = bool(re.search(r"\b(?:sauf|excepte|a part|pas le|pas les|pas la)\b", f))
    idx = []
    for m in re.finditer(r"\b(\d{1,2})\s*(?:a|au|jusqu au|jusqu a|jusqu)\s*(?:le |la |numero )?(\d{1,2})\b", f):
        lo, hi = int(m.group(1)), int(m.group(2))
        if lo <= hi <= 99:
            idx += list(range(lo, hi + 1))
    g = re.search(r"\bles (deux|trois|quatre|cinq|\d) (?:premiers|premieres)\b", f)
    if g:
        k = _NUMW.get(g.group(1)) or (int(g.group(1)) if g.group(1).isdigit() else 0)
        idx += list(range(1, k + 1))
    for m in re.finditer(r"\b(\d{1,2})(?:er|ere|e|eme|ieme)?\b", f):
        idx.append(int(m.group(1)))
    for w, v in _ORD.items():
        if re.search(r"\b" + w + r"\b", f):
            idx.append(v)
    for m in re.finditer(r"\b(?:numero|le|la|les|et|ou|du|au|aux|pas) (un|une|deux|trois|quatre|cinq|six|sept|huit|neuf|dix)\b", f):
        idx.append(_NUMW[m.group(1)])
    if re.search(r"\b(?:dernier|derniere)\b", f):
        idx.append(n)
    if re.search(r"\b(?:tous|toutes|tout|l ensemble)\b", f) and not idx:
        out["all"] = True
    seen = set()
    out["idx"] = [i for i in idx if not (i in seen or seen.add(i))]
    return out


def _live_pending(cid):
    p = _PENDING.get(cid)
    if not p:
        return None
    if time.time() - p["t"] > PENDING_TTL or _MSGNO.get(cid, 0) - p["no"] > PENDING_MSGS:
        _PENDING.pop(cid, None)
        return None
    return p


def _set_pending(cid, kind, **fields):
    _PENDING[cid] = dict(fields, kind=kind, t=time.time(), no=_MSGNO.get(cid, 0))


def _live_last(cid):
    d = _LAST.get(cid)
    if d and time.time() - d["t"] <= 1200 and _MSGNO.get(cid, 0) - d["no"] <= 8 and os.path.isdir(d["path"]):
        return d["path"]
    return None


def _remember_last(cid, path):
    _LAST[cid] = {"path": str(path), "t": time.time(), "no": _MSGNO.get(cid, 0)}


def on_message(conversation_id):
    _MSGNO[conversation_id] = _MSGNO.get(conversation_id, 0) + 1


def init(ctx):
    _CTX[0] = ctx


def _lead(path):
    return os.path.basename(str(path).rstrip("\\/")) or str(path)


def _open_folder(ctx, cid, path, why=""):
    """Ouvre le dossier dans l'Explorateur et dit ce qui a été VU (jamais « ouvert » sans preuve)."""
    opener = getattr(ctx, "open_folder", None)
    if not callable(opener):
        return "Je ne peux pas ouvrir de fenêtre ici. Le dossier est : %s." % path
    try:
        launched, titles = opener(path)
    except Exception as exc:
        return "Ouverture impossible : %s. Rien n'a été ouvert." % (str(exc)[:120] or exc.__class__.__name__)
    _log(ctx, "open_requested", path, "carte")
    _remember_last(cid, path)
    if launched and titles:
        return "✓ %sDossier « %s » ouvert (%s) : sa fenêtre « %s » est bien à l'écran (vue par Windows)." % (why, _lead(path), path, str(titles[0])[:50])
    return "NON vérifié : %sj'ai demandé à Windows d'ouvrir « %s » (%s), mais je ne vois pas encore sa fenêtre. Regarde l'écran : si elle n'est pas là, redis la phrase." % (why, _lead(path), path)


def _cand_line(i, c):
    return "%d. %s — %s" % (i, c["path"], describe_stats(c["stats"]))


def _stats_for_path(path):
    """Statistiques du dossier : d'après la carte si le dossier y est, sinon un parcours direct borné. (stats, 'carte du … ' | 'parcours direct', complet)."""
    conn = _db()
    try:
        row = conn.execute("SELECT path, drive FROM folders WHERE path=?", (path,)).fetchone()
        if row is not None:
            st = _subtree(conn, path)
            last = conn.execute("SELECT last_scan FROM drives WHERE letter=?", (row["drive"],)).fetchone()
            return st, "d'après la carte du %s" % _when(last[0] if last else 0), True
    finally:
        conn.close()
    st = {k: 0 for k in ("f", "b", "img", "vid", "aud", "doc", "arc", "exe", "d3", "cod", "oth", "folders")}
    stack, deadline, complete = [str(path)], time.monotonic() + 12.0, True
    first = True
    while stack:
        if time.monotonic() > deadline:
            complete = False
            break
        folder = stack.pop()
        counts, nfiles, nbytes, subdirs, _denied = _read_dir(folder)
        st["f"] += nfiles
        st["b"] += nbytes
        for k in TYPE_KEYS:
            st[k] += counts[k]
        if not first:
            st["folders"] += 1
        first = False
        stack.extend(p for _n_, p in subdirs)
    return st, "relevé direct à l'instant" + ("" if complete else " (partiel : le dossier est très gros)"), complete


# ---------------------------------------------------------------- phrases : trouver, ouvrir, mesurer
def _drive_of(path):
    return os.path.splitdrive(str(path))[0][:1].upper()


def _gather(name, letters):
    """Candidats pour « name » : la carte pour les disques cartographiés, un parcours direct borné pour les autres. Renvoie (candidats triés, info) ;
    info = {"live", "scanned", "mapped", "scanning", "unmapped"}."""
    info = {"live": False, "scanned": 0, "mapped": [], "scanning": scan_running(), "unmapped": []}
    conn = _db()
    try:
        states = sync_drives(conn)
        mapped = [d["letter"] for d in states if d["enabled"] and d["present"] and d["folders"]]
        enabled = [d for d in states if d["enabled"] and d["present"]]
        info["mapped"] = mapped
        want = list(letters or [])
        in_map = [l for l in want if l in mapped] if want else list(mapped)
        cands = []
        if in_map:
            cands += search(name, in_map, conn)
            info["scanned"] += sum(d["folders"] for d in states if d["letter"] in in_map)
        live_roots = []
        if want:
            for l in want:
                if l not in mapped:
                    d = next((x for x in states if x["letter"] == l and x["present"]), None)
                    root = d["root"] if d else _real_path(l + ":\\")
                    if os.path.isdir(root):
                        live_roots.append({"letter": l, "root": root})
        elif not mapped:
            live_roots = [{"letter": d["letter"], "root": d["root"]} for d in enabled]
        else:
            info["unmapped"] = [d["letter"] for d in enabled if d["letter"] not in mapped]
        if live_roots:
            rows, seen = live_rows(live_roots)
            info["live"] = True
            info["scanned"] += seen
            cands += search(name, [r["letter"] for r in live_roots], live_rows=rows)
            cands.sort(key=lambda c: (-c["score"], len(c["path"]), c["path"].lower()))
        return cands, info
    finally:
        conn.close()


def _resolve_name(name, letters):
    """Choix retenu d'abord, puis la carte. Renvoie ((kind, payload), info) : kind = alias | direct | ask | none."""
    al = alias_get(name)
    if al and (not letters or _drive_of(al) in letters or not _drive_of(al)):
        return ("alias", al), {"live": False, "scanned": 0, "mapped": [], "scanning": scan_running(), "unmapped": []}
    cands, info = _gather(name, letters)
    return decide(cands), info


def _notes(info):
    out = []
    if info.get("live"):
        out.append("Je n'ai pas encore la carte de ce disque : j'ai cherché vite sur les premiers niveaux. Dis « cartographie mes disques » pour une recherche complète et instantanée.")
    if info.get("scanning"):
        out.append("La carte est en cours de construction : le résultat peut être incomplet.")
    elif info.get("unmapped") and info.get("mapped"):
        out.append("Pas encore cartographié : %s." % ", ".join(l + ":" for l in info["unmapped"]))
    return " ".join(out)


def _ask_text(name, cands, info, intent):
    core = _query_info(name)["core"] or name
    n = len(cands)
    lines = ["Plusieurs dossiers peuvent être « %s ». %s :" % (core, "Les %d plus probables" % n if n > 1 else "Le plus probable")]
    lines += [_cand_line(i, c) for i, c in enumerate(cands, 1)]
    if intent in ("open", "where"):
        lines.append("Lequel est le bon ? Dis « le premier », « le 2 »… (ou « ouvre-le » pour le premier). Rien n'est ouvert pour l'instant. Je retiendrai ton choix : la prochaine fois, « mon dossier %s » ira tout seul." % core)
    else:
        lines.append("Lequel ? Dis « le premier », « le 2 »… ou « non » pour laisser tomber.")
    note = _notes(info)
    if note:
        lines.append("(" + note + ")")
    return "\n".join(lines)


def _none_text(name, info, letters):
    core = name
    where = (" sur le disque %s:" % letters[0]) if letters and len(letters) == 1 else (" sur les disques " + ", ".join(l + ":" for l in letters)) if letters else ""
    if info.get("live"):
        text = "Je n'ai trouvé aucun dossier « %s »%s (parcours rapide : %s dossiers regardés, premiers niveaux seulement)." % (core, where, _n(info["scanned"]))
        text += " Dis « cartographie mes disques » : la recherche sera complète."
    else:
        text = "Aucun dossier « %s »%s dans ma carte (%s dossiers connus)." % (core, where, _n(info["scanned"]))
        text += " Si ce dossier est récent, dis « remets ma carte à jour »."
    return text + " Rien n'a été ouvert."


def _stats_text(path):
    st, source, complete = _stats_for_path(path)
    return "« %s » (%s) : %s — %s." % (_lead(path), path, describe_stats(st, bold=True) if (st["f"] or st["folders"]) else "dossier vide", source)


def _dups_reply(ctx, cid, path, confirmed=False):
    real = _real_path(path)
    why = dup_refusal(path)
    if why:
        return why
    here = os.path.normcase(os.path.normpath(real))
    is_root = re.fullmatch(r"[A-Za-z]:[\\/]?", str(path)) is not None or any(here == os.path.normcase(os.path.normpath(str(d["root"]))) for d in fixed_drives())
    if is_root and not confirmed:
        _set_pending(cid, "dupconfirm", path=str(path))
        return "Chercher les doublons sur tout le disque %s va lire le contenu de très nombreux fichiers : c'est long, mais en arrière-plan, avec arrêt possible (Échap) et en lecture seule. On y va ? (oui / non)" % path
    ok, msg = start_dups(path, cid, ctx)
    if not ok:
        return msg
    _note_job(cid, "dup")
    _remember_last(cid, path)
    auto = (" Dès que c'est fini, je te présente le plan de suppression : tu diras « oui » une seule fois." if _AUTOPLAN.get(cid) else "")
    return ("Je cherche les doublons dans %s, en arrière-plan : je compare les tailles, puis des morceaux, puis les fichiers entiers (je lis donc leur contenu, uniquement pour les comparer ; rien n'est modifié). "
            "Je te l'écris ici dès que c'est fini. « Où en est la recherche de doublons ? » pour suivre, « arrête » pour stopper.%s" % (path, auto))


def _apply(ctx, cid, intent, path, why="", name=""):
    if not os.path.isdir(_real_path(path)):
        return "Le dossier %s n'existe plus. Dis « remets ma carte à jour »." % path
    if intent == "open":
        return _open_folder(ctx, cid, path, why)
    if intent == "size":
        _remember_last(cid, path)
        return why + _stats_text(path)
    if intent == "dups":
        return why + _dups_reply(ctx, cid, path)
    _remember_last(cid, path)                                                    # where
    st, source, _c = _stats_for_path(path)
    return "%s« %s » est ici : %s (%s). Dis « ouvre-le » pour l'afficher." % (why, _lead(path), path, describe_stats(st))


def _folder_flow(ctx, cid, intent, name, letters):
    dec, info = _resolve_name(name, letters)
    kind, payload = dec
    if kind == "none":
        return _none_text(name, info, letters)
    if kind == "ask":
        _set_pending(cid, "pick", cands=payload, intent=intent, name=name)
        return _ask_text(name, payload, info, intent)
    if kind == "alias":
        return _apply(ctx, cid, intent, payload, "(ton dossier retenu) ", name)
    why = ""
    if payload["cls"] in ("fuzzy", "part", "token") and _squash(payload["name"]) not in _variants(_query_info(name)["sq"]):
        why = "J'ai compris « %s » (le plus proche : « %s »). " % (name, payload["name"])
    return _apply(ctx, cid, intent, payload["path"], why, name)


def _choose(ctx, cid, pend, idx, how):
    cand = pend["cands"][idx - 1]
    intent, name = pend["intent"], pend["name"]
    out = _apply(ctx, cid, "open" if intent == "where" else intent, cand["path"], "", name)      # choisir dans la liste proposée, c'est demander de l'ouvrir
    if intent in ("open", "where") and not out.startswith(("Le dossier", "Ouverture impossible")):
        alias_set(name, cand["path"])
        out += "\nRetenu : pour « %s », c'est « %s » (%s). Si ce n'est pas le bon, dis « non, le 2 » (ou un autre numéro)." % (_query_info(name)["core"] or name, _lead(cand["path"]), cand["path"])
        _PENDING[cid] = dict(pend, kind="repick", t=time.time(), no=_MSGNO.get(cid, 0))
    else:
        _PENDING.pop(cid, None)
    return out


def _by_hint(cands, raw, valid):
    """« celui de H:\\… », « celui sur D » : le candidat visé par le disque ou le chemin cité (None si ce n'est pas un seul)."""
    path = _extract_path(raw)
    if path:
        hit = [i for i, c in enumerate(cands, 1) if os.path.normcase(os.path.normpath(c["path"])) == os.path.normcase(os.path.normpath(_real_path(path)))]
        if len(hit) == 1:
            return hit[0]
    letters = _letters_in(raw, valid)
    if len(letters) == 1:
        hit = [i for i, c in enumerate(cands, 1) if c["drive"] == letters[0]]
        if len(hit) == 1:
            return hit[0]
    return None


def _extract_path(raw):
    """Chemin cité dans la phrase (« H:\\Mes images ») : le plus long début qui existe vraiment ; sinon le chemin brut."""
    m = None
    for m in _R_PATH.finditer(raw):
        break
    if m is None:
        return None
    cand = m.group(0).strip().strip('"«» ').rstrip(".,;!?")
    words = cand.split(" ")
    while words:
        trial = " ".join(words).rstrip(".,;!? ")
        if os.path.isdir(_real_path(trial)):
            return trial
        words.pop()
    return cand if re.match(r"^[A-Za-z]:[\\/]", cand) else None


# ---------------------------------------------------------------- phrases : disques et carte
def _disk_states():
    return [d for d in drives_state() if d["present"]]


def _disk_list_reply(cid):
    states = _disk_states()
    if not states:
        return "Je ne vois aucun disque fixe sur cet ordinateur (je ne compte pas les clés USB ni les lecteurs réseau)."
    lines = ["Tes disques fixes (%d) :" % len(states)]
    for i, d in enumerate(states, 1):
        label = (" « %s »" % d["label"]) if d["label"] else ""
        cap = (" — %s (%s libres)" % (_size(d["total"]), _size(d["free"]))) if d["total"] else ""
        if not d["enabled"]:
            st = "exclu de la carte"
        elif d["folders"]:
            st = ("carte du %s : %s dossiers" % (_when(d["last_scan"]), _n(d["folders"]))) if d["state"] == "ok" else "carte incomplète (%s dossiers, interrompue)" % _n(d["folders"])
        else:
            st = "pas encore cartographié"
        lines.append("%d. %s:%s%s — %s" % (i, d["letter"], label, cap, st))
    lines.append("Dis « cartographie tous mes disques », « cartographie le 1 et le 2 » ou « ne cartographie pas le %s »." % states[-1]["letter"])
    _set_pending(cid, "disks", letters=[d["letter"] for d in states])
    return "\n".join(lines)


def _letters_text(letters):
    ls = [l + ":" for l in letters]
    return ls[0] if len(ls) == 1 else ", ".join(ls[:-1]) + " et " + ls[-1]


def _scan_reply(targets, first):
    ok, msg = start_scan(targets, cid=_CHAT_CID[0], ctx=_CTX[0])
    if not ok:
        return msg + " « Où en est la carte ? » pour suivre."
    _note_job(_CHAT_CID[0], "scan")
    return ("✓ Je cartographie %s en arrière-plan%s. Lecture seule : je ne lis aucun fichier, seulement les noms de dossiers, leurs dates et le nombre de fichiers par type. "
            "Je te l'écris ici dès que c'est fini. Tu peux continuer à me parler ; « où en est la carte ? » pour suivre, « arrête » (ou Échap) pour interrompre." % (_letters_text(targets), " pour la première fois" if first else " (mise à jour : seuls les dossiers modifiés sont relus)"))


def _disk_command(ctx, cid, raw, f, pend):
    """Cartographier / mettre à jour / exclure / inclure des disques. None si la phrase n'en est pas une."""
    valid = {d["letter"] for d in fixed_drives()}                   # sans toucher à la base : une phrase sans rapport n'écrit rien
    has_carto = bool(_R_SCAN.search(f)) or bool(re.search(r"\bcarte\b", f))
    disk_noun = bool(re.search(r"\b(?:disques?|lecteurs?|volumes?|partitions?)\b", f))
    explicit = bool(_R_SCAN.search(f) or _R_DISK_EXCL.search(f) or _R_DISK_INCL.search(f))
    letters = _letters_in(raw, set("ABCDEFGHIJKLMNOPQRSTUVWXYZ") if explicit else valid)      # un disque nommé mais absent doit être dit absent, pas ignoré
    order = pend["letters"] if pend and pend["kind"] == "disks" else []
    pk = _picks(f, len(order)) if order else {"idx": [], "all": False, "none": False, "default": False, "unless": False}
    nums = [order[i - 1] for i in pk["idx"] if 1 <= i <= len(order)]
    sel = list(dict.fromkeys(letters + nums))
    allflag = bool(re.search(r"\b(?:tous|toutes|tout)\b", f)) or pk["all"]
    unless = bool(re.search(r"\b(?:sauf|excepte|a part)\b", f)) or pk["unless"]
    neg = bool(re.search(r"\b(?:ne|n)\s+(?:\w+\s+){0,3}pas\b", f))
    excl_verb = bool(re.search(r"\b(?:exclus\w*|exclu|retire\w*|enleve\w*|desactive\w*|ignore\w*)\b", f))
    scan = bool((_R_SCAN.search(f) and (_R_SCAN_TARGET.search(f) or letters)) or (_R_MAKE.search(f) and not _R_OTHER_CARD.search(f)))
    refresh = bool(_R_REFRESH.search(f) and re.search(r"\bcarte\b|cartograph", f))
    include = bool(_R_DISK_INCL.search(f) and (letters or nums or disk_noun) and has_carto)
    exclude = bool((neg and _R_SCAN.search(f)) or (excl_verb and (disk_noun or letters or nums) and (has_carto or order)))
    bare = bool(order and not (scan or refresh or include or exclude) and (nums or pk["all"]) and len(f.split()) <= 8
                and not re.search(r"\b(?:dossier|doublon|ouvre|cherche|recherche|trouve)\b", f))
    if not (scan or refresh or include or exclude or bare):
        return None
    if _R_DESTRUCT.search(f) and not exclude:
        return None
    states = _disk_states()
    for l in letters:
        if l not in valid:
            return "Je ne vois pas de disque %s: parmi tes disques fixes (%s)." % (l, ", ".join(x + ":" for x in sorted(valid)) or "aucun")
    if scan_running() and ((exclude and not unless) or (unless and sel and (scan or allflag or exclude))):
        return "La cartographie est en cours : dis « arrête » d'abord (ce qui est déjà lu est gardé), puis redis ta phrase."
    if not states:
        return "Je ne vois aucun disque fixe sur cet ordinateur : rien à cartographier."
    if exclude and not unless:
        if not sel:
            return "Quel disque ? Dis par exemple « ne cartographie pas le D », ou « liste-moi mes disques » pour voir la liste."
        for l in sel:
            set_drive_enabled(l, False)
        _PENDING.pop(cid, None)
        left = [d["letter"] for d in _disk_states() if d["enabled"]]
        return "✓ %s exclu%s de la carte (ce qui en était dans la carte est effacé ; « cartographie le %s » le remettra). Disques cartographiés : %s." % (
            _letters_text(sel), "s" if len(sel) > 1 else "", sel[0], _letters_text(left) if left else "aucun")
    if unless and sel and (scan or allflag or exclude):
        for l in sel:
            set_drive_enabled(l, False)
        targets = [d["letter"] for d in _disk_states() if d["enabled"]]
        _PENDING.pop(cid, None)
        if not targets:
            return "✓ %s exclu%s ; il ne reste aucun disque à cartographier." % (_letters_text(sel), "s" if len(sel) > 1 else "")
        return "✓ %s exclu%s de la carte. " % (_letters_text(sel), "s" if len(sel) > 1 else "") + _scan_reply(targets, False)
    if include and not scan:
        if not sel:
            return "Quel disque ? Dis par exemple « ajoute le disque D à la carte »."
        for l in sel:
            set_drive_enabled(l, True)
        _PENDING.pop(cid, None)
        return "✓ %s ajouté%s à la carte. " % (_letters_text(sel), "s" if len(sel) > 1 else "") + _scan_reply(sel, True)
    # cartographier / mettre à jour
    if sel and not allflag:
        for l in sel:
            set_drive_enabled(l, True)
        targets = sel
    else:
        targets = [d["letter"] for d in states if d["enabled"]]
    _PENDING.pop(cid, None)
    if not targets:
        return "Tous tes disques sont exclus de la carte. Dis « ajoute le disque C à la carte » pour en remettre un."
    first = not any(d["folders"] for d in states if d["letter"] in targets)
    return _scan_reply(targets, first)


def _status_text(f="", target=None):
    s, d = scan_status(), dup_status()
    want_dup = "doublon" in f or target == "dup"
    if want_dup and not d["running"] and d["state"] in ("done", "stopped", "error"):
        return d["text"] or d.get("note") or "La dernière recherche de doublons s'est arrêtée sans résultat."
    if want_dup and not d["running"]:
        return "Aucune recherche de doublons n'est en cours. Dis « cherche les doublons dans mon dossier … »."
    parts = []
    if s["running"]:
        done = (" (%s terminé)" % _letters_text(s["done"])) if s["done"] else ""
        todo = [l for l in s["todo"] if l not in s["done"] and l != s["drive"]]
        parts.append("Cartographie en cours : disque %s: — %s dossiers lus, %s fichiers comptés%s%s. Dossier en cours : %s." % (
            s["drive"], _n(s["folders"]), _n(s["files"]), done, (" ; ensuite " + _letters_text(todo)) if todo else "", str(s["current"])[:80]))
    if d["running"]:
        parts.append("Recherche de doublons dans %s : étape « %s » — %s fichiers vus, %s groupes possibles." % (d["path"], d["stage"], _n(d["files"]), _n(d["groups"])))
    if parts:
        return " ".join(parts)
    ds, folders, files, nbytes, last = map_summary()
    if folders:
        extra = ""
        if s["state"] == "stopped":
            extra = " La dernière cartographie a été interrompue : « remets ma carte à jour » la termine vite (les dossiers déjà lus ne sont pas relus)."
        elif s["denied"]:
            extra = " %s dossiers n'étaient pas accessibles (ignorés)." % _n(s["denied"])
        last_secs = _last_scan_seconds()
        if last_secs is not None:
            extra += " La dernière cartographie complète a pris %s." % _dur(last_secs)
        return "Ma carte couvre %s : %s dossiers, %s fichiers comptés, %s — dernière mise à jour le %s.%s Dis « remets ma carte à jour » pour la rafraîchir." % (
            _letters_text([x["letter"] for x in ds]), _n(folders), _n(files), _size(nbytes), _when(last), extra)
    return "Je n'ai pas encore de carte : dis « cartographie mes disques » (lecture seule, en arrière-plan)."


# ---------------------------------------------------------------- tâches en cours : questions, groupes de doublons, suppression d'UNE copie
def _note_job(cid, kind):
    if cid is not None:
        _JOB[cid] = {"kind": kind, "t": time.time(), "no": _MSGNO.get(cid, 0)}


def _job_live(cid):
    if scan_running() or dup_running() or bulk_running() or prep_running():
        return True
    j = _JOB.get(cid)
    return bool(j and time.time() - j["t"] <= 900 and _MSGNO.get(cid, 0) - j["no"] <= 12)


_R_J_DURATION = re.compile(r"\b(?:combien de temps|quelle duree|quel temps|ca (?:va )?(?:prendre|durer|dure)|ca prend (?:combien|longtemps)|en avoir pour|en as tu pour|tu en as pour|dans combien de temps"
                           r"|encore longtemps|encore long|ca va etre long|c est (?:encore )?long|temps (?:restant|qu il reste)|quand (?:est ce que )?(?:ca|tu) (?:finit|fini|termine|seras? (?:fini|termine)|auras? (?:fini|termine)))\b")
_R_J_STATE = re.compile(r"\b(?:ou (?:en )?(?:on|ca|tu|elle|il) (?:en )?(?:est|sont|es)|ou en (?:est|sont|es)|ou ca en est|ou est ce (?:qu on|que l on|que ca) en est|on en est ou|ca avance|ca y est|avancement|progression"
                        r"|c est (?:fini|termine|fait|bon|pret)|est ce (?:fini|termine|que c est (?:fini|termine))|(?:tu as|t as|as tu) (?:fini|termine)|elle est (?:finie|terminee|prete))\b")
_R_J_WHERECARTE = re.compile(r"\bou (?:est|se trouve) (?:la|ma|cette|ta) (?:carte|cartographie)\b")
_R_J_NOTIFY = re.compile(r"\b(?:informe|informes|previens|previenne|avertis|avertir|signale|signales|tiens moi au courant|tenez moi au courant|dis moi|dites moi|ecris moi|notifie)\b.{0,40}\b(?:quand|des que|lorsque|une fois)\b"
                         r"|\bquand (?:tu as|t as|ce sera|ca sera|c est|ca aura|tu auras) (?:fini|termine|pret|fait)\b")
_R_J_SHOWMAP = re.compile(r"\b(?:montre|montres|montrer|affiche|afficher|donne|donnes|liste|lister|dis moi|resume|resumer|fais moi voir)\b.{0,25}"
                          r"\b(?:la carte|ma carte|les dossiers|mes dossiers|le resultat|les resultats|ce que tu as (?:trouve|lu|compris)|le contenu de la carte)\b")


_R_LIST_WORDS = re.compile(r"\b(?:(?:la|ma|ta|cette|une|notre) liste(?: des doublons| de doublons| des groupes)?|(?:le|ce|mon|ton|notre) rapport(?: des doublons| de doublons)?|les groupes(?: de doublons)?|(?:les )?doublons trouves)\b")
_R_LIST_VERB = re.compile(r"\b(?:montre\w*|affiche\w*|donne\w*|fais|fait|refais|redonne\w*|rappelle\w*|redis|ressors|ressort\w*|lis|liste|voir|resume\w*|retrouve\w*|recharge\w*|reaffiche\w*|ou est|c est quoi|ou sont|revenir a|retour a|reviens a)\b")
# V8.73 : « la liste D'APPLICATIONS installées », « ma liste DE MES fichiers récents »… : un complément qui nomme autre chose que les doublons = une autre liste
# (avant : tout « la liste » + « donne-moi » ressortait le dernier rapport de doublons, même pour une liste d'applications).
_R_LIST_COMPLEMENT = re.compile(r"\b(?:liste|listes|rapport|rapports)\s+(?:des?|du|d)\s+(?!doublons?\b|groupes?\b|ce rapport\b|resultats? (?:de|des) doublons|copies\b)\w+")
_R_LIST_MORE = re.compile(r"^(?:oui |et |ok )*(?:(?:montre|affiche|donne|envoie)(?: moi)? )?(?:la suite|le reste|les suivants?|les groupes suivants?|la suite de la liste|la suite du rapport|encore)(?: s il te plait| stp| svp)?$")


def _report_chat(ctx, cid, raw, f):
    """« Montre-moi la liste », « fais-moi le rapport », « la suite » : le dernier rapport de doublons, retrouvé à tout moment (mémoire, sinon le fichier CSV)."""
    lp = _LISTPOS.get(cid)
    if lp and _R_LIST_MORE.search(f) and _MSGNO.get(cid, 0) - lp["no"] <= 6:
        return _list_text(cid, lp["next"])
    dupword = "doublon" in f or "en double" in f
    if not dupword and _R_OTHER_SUBJECT.search(f):
        return None
    if not dupword and _R_LIST_COMPLEMENT.search(f):
        return None
    if not (_R_LIST_WORDS.search(f) and _R_LIST_VERB.search(f)):
        return None
    if re.search(r"\bou (?:est|se trouve|sont)\b", f) and not dupword and not _groups_live():
        return None
    if not dupword and not _groups_live() and not _dup_context(cid):
        return None
    if re.search(r"\bou (?:est|se trouve) (?:le|mon|ce|la|ma) (?:rapport|liste)\b", f):
        g = _groups_live()
        if g and g.get("file"):
            return "Le dernier rapport de doublons est ici : %s (%s groupes). Dis « montre-moi la liste » pour le voir ici." % (g["file"], _n(len(g["groups"])))
    _note_job(cid, "dup")
    return _list_text(cid, 0)


def _job_target(cid, f):
    """'scan' / 'dup' / 'both' / None : de quelle tâche parle la phrase (mots cités, sinon la tâche en cours ou la dernière lancée ici)."""
    dup_w = "doublon" in f or "en double" in f
    scan_w = bool(re.search(r"\b(?:carte|cartographie|cartographier|scan|scanner)\b", f))
    if dup_w and scan_w:
        return "both"
    if dup_w:
        return "dup"
    if scan_w:
        return "scan"
    sr, dr = scan_running(), dup_running()
    if sr and dr:
        return "both"
    if sr:
        return "scan"
    if dr:
        return "dup"
    j = _JOB.get(cid)
    if j and time.time() - j["t"] <= 900 and _MSGNO.get(cid, 0) - j["no"] <= 12:
        return j["kind"]
    return None


def _duration_reply(target):
    out = []
    if target in ("scan", "both"):
        s = scan_status()
        last = _last_scan_seconds()
        if s["running"]:
            done = (" (%s terminé)" % _letters_text(s["done"])) if s["done"] else ""
            out.append("Je ne peux pas te donner une durée sûre à l'avance : elle dépend de tes disques. %sPour l'instant : disque %s: — %s dossiers lus, %s fichiers comptés%s." % (
                ("La dernière cartographie complète a pris %s. " % _dur(last)) if last is not None else "", s["drive"], _n(s["folders"]), _n(s["files"]), done))
        elif s["state"] == "done" and s["ended"]:
            out.append("La cartographie est terminée : elle a duré %s (de %s à %s)." % (_dur(s["ended"] - s["started"]), _clock(s["started"]), _clock(s["ended"])))
        elif s["state"] == "stopped" and s["ended"]:
            out.append("La cartographie a été interrompue après %s ; « remets ma carte à jour » la termine." % _dur(s["ended"] - s["started"]))
        else:
            out.append("Aucune cartographie n'est en cours." + ((" La dernière a pris %s." % _dur(last)) if last is not None else ""))
    if target in ("dup", "both"):
        d = dup_status()
        if d["running"]:
            out.append("Je ne peux pas prévoir la durée d'une recherche de doublons : elle dépend du nombre et de la taille des fichiers (je lis leur contenu pour les comparer). "
                       "Pour l'instant : étape « %s » — %s fichiers vus, %s groupes possibles dans %s. Je te l'écris ici dès que c'est fini." % (d["stage"], _n(d["files"]), _n(d["groups"]), d["path"]))
        elif d["state"] == "done" and d["ended"]:
            out.append("La recherche de doublons est terminée : elle a duré %s." % _dur(d["ended"] - d["started"]))
        elif d["state"] == "stopped" and d["ended"]:
            out.append("La recherche de doublons a été interrompue après %s." % _dur(d["ended"] - d["started"]))
        else:
            out.append("Aucune recherche de doublons n'est en cours.")
    return " ".join(out)


def _notify_reply(target):
    out = []
    if target in ("scan", "both"):
        s = scan_status()
        if s["running"]:
            out.append("C'est noté : je l'écris ici dès que la cartographie est terminée (disque %s: en cours)." % s["drive"])
        elif s["state"] in ("done", "stopped", "error") and s["ended"] and time.time() - s["ended"] < 900:
            out.append("C'est déjà fini. " + _scan_done_text())
        else:
            out.append("Aucune cartographie n'est en cours : dis « cartographie mes disques » pour en lancer une.")
    if target in ("dup", "both"):
        d = dup_status()
        if d["running"]:
            out.append("C'est noté : je l'écris ici dès que la recherche de doublons est terminée (étape « %s »)." % d["stage"])
        elif d["state"] in ("done", "stopped", "error") and d["ended"] and time.time() - d["ended"] < 900:
            out.append("C'est déjà fini. " + (d["text"] or d["note"]))
        else:
            out.append("Aucune recherche de doublons n'est en cours.")
    return " ".join(out)


def _map_overview():
    ds, folders, files, nbytes, last = map_summary()
    if not folders:
        return "Je n'ai pas encore de carte : dis « cartographie mes disques » (lecture seule, en arrière-plan)."
    lines = ["Ma carte : %s dossiers, %s fichiers comptés, %s sur %s (mise à jour le %s)." % (_n(folders), _n(files), _size(nbytes), _letters_text([x["letter"] for x in ds]), _when(last))]
    conn = _db()
    try:
        for d in ds:
            sized = []
            for r in conn.execute("SELECT path, name FROM folders WHERE drive=? AND depth=1", (d["letter"],)).fetchall():
                st = _subtree(conn, r["path"])
                sized.append((st["b"], r["name"]))
            sized.sort(reverse=True)
            big = ", ".join("%s (%s)" % (nm, _size(b)) for b, nm in sized[:4] if b > 0)
            label = (" « %s »" % d["label"]) if d["label"] else ""
            lines.append("• %s:%s — %s dossiers, %s fichiers, %s%s" % (d["letter"], label, _n(d["folders"]), _n(d["files"]), _size(d["bytes"]), (". Plus gros : " + big + ".") if big else "."))
    finally:
        conn.close()
    lines.append("Pour aller plus loin : « où est mon dossier … ? », « ouvre mon dossier … », « combien de place prend … ? ».")
    return "\n".join(lines)


def _where_carte_reply():
    base = _base(False) / "jarvis_carte.sqlite3"
    text = _status_text("", "scan")
    if base.exists():
        try:
            text += " Elle est enregistrée dans « %s » (%s)." % (base, _size(base.stat().st_size))
        except OSError:
            pass
    return text


_R_OTHER_SUBJECT = re.compile(r"\b(?:images?|photos?|dessins?|generat\w*|genere\w*|videos?|musiques?|audio|voix|mails?|courriels?|messages?|projets?|codes?|scripts?|studio|retouch\w*|sites?|pages?|onglets?|navigat\w*|fenetres?|volume|son|luminosite|casque)\b")
_R_JOB_WORD = re.compile(r"\b(?:doublons?|en double|carte|cartographie|cartographier|scan|scanner|recherche|rapport)\b")


def _job_chat(ctx, cid, raw, f):
    """Questions sur la cartographie / les doublons : durée, avancement, « préviens-moi », montre-moi la carte. Réponses TOUJOURS tirées de l'état réel (jamais inventées).
    0.3.0 : sans mot de la tâche dans la phrase (« affiche-moi le résultat quand c'est terminé »), on ne répond que si la phrase suit tout de suite NOTRE dernier message
    et ne parle pas d'autre chose (image, voix, mail…) : une génération d'image en cours n'est pas une recherche de doublons."""
    target = _job_target(cid, f)
    old_status = bool(_R_STATUS.search(f))
    explicit = bool(_R_JOB_WORD.search(f)) or bool(re.search(r"\b(?:suppression|corbeille)\b", f))
    if not explicit and _R_OTHER_SUBJECT.search(f):
        return None
    if (bulk_running() or prep_running()) and (_R_J_STATE.search(f) or _R_J_DURATION.search(f) or _R_J_NOTIFY.search(f)) and (re.search(r"\b(?:suppression|supprim\w*|corbeille)\b", f) or not (scan_running() or dup_running())):
        return _bulk_status_text()
    j = _JOB.get(cid)
    fresh = bool(j and _MSGNO.get(cid, 0) - j["no"] <= 1)
    ambiguous = bool(re.search(r"\b(?:resultats?|affiche\w*|montre\w*|voir)\b", f))        # « affiche-moi le résultat quand c'est terminé » : de quelle tâche ? (une image peut aussi être en cours)
    r = None
    if _R_J_NOTIFY.search(f) and target and (explicit or fresh or not ambiguous):
        r = _notify_reply(target)
    elif _R_J_DURATION.search(f) and target:
        r = _duration_reply(target)
    elif _R_J_WHERECARTE.search(f):
        return _where_carte_reply()
    elif _R_J_STATE.search(f) and target and not old_status and (explicit or fresh or not ambiguous):
        r = _status_text(f, target)
    elif _R_J_SHOWMAP.search(f) and not _NAME_RX.search(f) and not _R_PATH.search(raw) and (re.search(r"\bcarte\b", f) or (target and (explicit or fresh))):
        r = _status_text("doublon", "dup") if (target == "dup" and not re.search(r"\bcarte\b", f)) else _map_overview()
    if r is not None and target in ("scan", "dup", "both"):
        _note_job(cid, "dup" if target == "both" else target)                                 # la conversation reste « sur cette tâche » : les questions suivantes s'enchaînent
    return r


# --- groupes de doublons : ouvrir les copies côte à côte, supprimer UNE copie (plan, « oui », octet par octet, Corbeille)
_R_G_OPEN = re.compile(r"\b(?:ouvre|ouvres|ouvrir|ouvrez|montre|montres|montrer|affiche|afficher|compare|comparer|mets|mettre|place|placer|lance)\b")
_R_G_WORDS = re.compile(r"\b(?:groupes?|copies?|les deux (?:dossiers|chemins|fichiers|copies|emplacements)|deux chemins|cote a cote|l un a cote de l autre|l une a cote de l autre)\b")
_R_G_DEL = re.compile(r"\b(?:supprim\w*|efface\w*|enleve\w*|vire\w*|elimine\w*|jette\w*|detruis\w*|(?:mets?|met|envoie|envoyer) \w+(?: \w+){0,6} a la corbeille|a la corbeille)\b")
_R_G_KEEP = re.compile(r"\b(?:gard\w*|conserv\w*)\b")
_R_G_COPYREF = re.compile(r"\b(?:la copie|les copies|une copie|l autre|les autres|celle|celui|la premiere|la deuxieme|la seconde|la derniere|le doublon|les doublons|le premier|le deuxieme|le second|(?:la|le) \d{1,2})\b")
_R_G_OTHERS = re.compile(r"\b(?:l autre|les autres|l autre copie|les autres copies|le reste|le doublon|les doublons|toutes les autres|tout le reste)\b")
_R_G_BULK_STRICT = re.compile(r"\b(?:tous les doublons|tous les groupes|tout le rapport|tous les fichiers en double|tous les fichiers identiques|tous les doublons identiques)\b")
_R_G_BULK = re.compile(r"\b(?:tous les doublons|tous les groupes|tout le rapport|tous les fichiers en double|tous les fichiers identiques|en bloc|automatiquement|d un coup|tout d un coup)\b")
_R_G_ALLCOPIES = re.compile(r"\b(?:toutes les copies|tous les fichiers|toutes les copies identiques)\b")


def _group_number(f):
    m = re.search(r"\bgroupes?\s+(?:numero\s+|n\s*|no\s+)?(\d{1,5})\b", f)
    if m:
        return int(m.group(1))
    m = re.search(r"\b(\w+)\s+groupe\b", f)
    if m and m.group(1) in _ORD:
        return _ORD[m.group(1)]
    m = re.search(r"\bgroupes?\s+(\w+)\b", f)
    if m and m.group(1) in _NUMW:
        return _NUMW[m.group(1)]
    return None


def _norm_path_fold(p):
    return _fold(p)


def _copy_refs(seg, paths, lr):
    """Numéros (0, 1, …) des copies désignées dans un bout de phrase repliée : chemin entier, gauche / droite, numéro ou ordinal, nom de dossier qui les distingue."""
    idx = []
    for i, p in enumerate(paths):
        fp = _norm_path_fold(p)
        if fp and fp in seg:
            idx.append(i)
    if idx:
        folds = {i: _norm_path_fold(paths[i]) for i in idx}
        return [i for i in idx if not any(j != i and folds[i] != folds[j] and folds[i] in folds[j] for j in idx)]      # « …\x.bin » est contenu dans « …\x.bin.2 » : on garde le plus long
    if lr:
        if re.search(r"\bgauche\b", seg):
            idx.append(lr["gauche"])
        if re.search(r"\bdroite\b", seg):
            idx.append(lr["droite"])
        if idx:
            return idx
    seg2 = re.sub(r"\bgroupes?\s+(?:numero\s+|n\s*|no\s+)?\d+\b|\b\w+\s+groupe\b|\bgroupes?\s+\w+\b", " ", seg)          # le numéro du GROUPE n'est pas celui de la copie
    for m in re.finditer(r"\b(?:copie|celle|celui|fichier|numero|n)\s*(?:numero\s+|n\s*|no\s+)?(\d{1,2})\b|\b(?:la|le|les|et|ou)\s+(\d{1,2})\b", seg2):
        idx.append(int(m.group(1) or m.group(2)) - 1)
    for w, v in _ORD.items():
        if re.search(r"\b" + w + r"\b", seg2):
            idx.append(v - 1)
    if re.search(r"\b(?:derniere|dernier)\b", seg2):
        idx.append(len(paths) - 1)
    for m in re.finditer(r"\b(?:numero|la|le|celle|copie) (un|une|deux|trois|quatre|cinq)\b", seg2):
        idx.append(_NUMW[m.group(1)] - 1)
    idx = [i for i in dict.fromkeys(idx) if 0 <= i < len(paths)]
    if idx:
        return idx
    names = []
    for p in paths:
        names.append({_fold(x) for x in re.split(r"[\\/]+", os.path.dirname(p)) if len(_fold(x)) >= 3})
    common = set.intersection(*names) if names else set()
    hits = [i for i, ns in enumerate(names) if any(re.search(r"\b" + re.escape(n) + r"\b", seg) for n in (ns - common))]
    return hits


def _group_of_mentioned_path(f, groups):
    for gi, grp in enumerate(groups):
        for p in grp["paths"]:
            fp = _norm_path_fold(p)
            if fp and fp in f:
                return gi
    return None


def _shfo_delete(paths):
    """UN appel Windows (SHFileOperation) : vers la CORBEILLE (FOF_ALLOWUNDO), sans fenêtre. Renvoie (code, interrompu). Même appel que l'Assistant Windows."""
    import ctypes
    from ctypes import wintypes as wt

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", wt.HWND), ("wFunc", wt.UINT), ("pFrom", wt.LPCWSTR), ("pTo", wt.LPCWSTR), ("fFlags", ctypes.c_ushort),
                    ("fAnyOperationsAborted", wt.BOOL), ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wt.LPCWSTR)]
    FO_DELETE, FOF_SILENT, FOF_NOCONFIRMATION, FOF_ALLOWUNDO, FOF_NOERRORUI = 3, 0x4, 0x10, 0x40, 0x400
    op = SHFILEOPSTRUCTW()
    op.hwnd, op.wFunc = None, FO_DELETE
    op.pFrom = "\0".join(paths) + "\0"
    op.pTo = None
    op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI
    code = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    return code, bool(op.fAnyOperationsAborted)


def _recycle(path):
    """Envoie UN fichier à la Corbeille de Windows (restaurable). (réussi, détail). Jamais de suppression définitive."""
    hook = _RECYCLE_HOOK[0]
    if hook is None and os.name != "nt":
        return False, "la Corbeille de Windows n'est pas disponible ici"
    try:
        code, aborted = hook(path) if hook else _shfo_delete([path])
    except Exception as exc:
        return False, "erreur (%s)" % exc.__class__.__name__
    if code != 0 or aborted or os.path.exists(path):
        return False, "Windows a refusé (code %s)" % code
    return True, "Corbeille de Windows"


def _same_content(a, b):
    """Comparaison octet par octet (la certitude avant de supprimer)."""
    try:
        if os.path.getsize(a) != os.path.getsize(b):
            return False
        with open(a, "rb") as fa, open(b, "rb") as fb:
            while True:
                x, y = fa.read(1 << 20), fb.read(1 << 20)
                if x != y:
                    return False
                if not x:
                    return True
    except OSError:
        return False


def _protected_path(path):
    parts = [x.lower() for x in re.split(r"[\\/]+", os.path.normpath(path)) if x]
    return any(x in ("windows", "program files", "program files (x86)", "programdata", "appdata", "$recycle.bin", "system volume information") for x in parts)


def _delete_refusal(path, keep, size):
    """Raison de refuser de supprimer `path` en gardant `keep` (None si permis)."""
    if not os.path.isfile(path):
        return "ce fichier n'existe plus"
    if not os.path.isfile(keep):
        return "la copie à garder n'existe plus"
    if os.path.normcase(os.path.normpath(path)) == os.path.normcase(os.path.normpath(keep)):
        return "c'est la copie à garder"
    if _protected_path(path):
        return "dossier système ou d'applications : je n'y touche pas"
    if not _under_fixed_drive(path):
        return "ce n'est pas sur un disque fixe"
    try:
        if os.path.samefile(path, keep):
            return "c'est le même fichier physique (lien dur) : le supprimer ne libérerait rien"
        if os.path.getsize(path) != os.path.getsize(keep) or (size and os.path.getsize(path) != size):
            return "sa taille a changé depuis le rapport"
        if os.path.getsize(path) > RECYCLE_MAX_BYTES:
            return "trop gros pour que je garantisse la Corbeille (Windows pourrait le supprimer définitivement) : supprime-le toi-même depuis l'Explorateur"
    except OSError:
        return "illisible"
    return None


def _select_in_explorer(path):
    if _SELECT_HOOK[0]:
        return bool(_SELECT_HOOK[0](path))
    if os.name != "nt":
        return False
    try:
        subprocess.Popen(["explorer.exe", "/select,", path])
        return True
    except OSError:
        return False


_RE_TITLE_TAIL = re.compile(r"(?: et \d+ autres? onglets?)?(?: (?:explorateur de fichiers|file explorer|explorateur windows|windows explorer))?$")      # après _fold : le tiret du titre a disparu


def _norm_title(name):
    """« Mes images - Explorateur de fichiers » (titre réel de la fenêtre sous Windows 11) -> « mes images »."""
    n = _fold(name) if name else ""
    return _RE_TITLE_TAIL.sub("", n).strip()


def _title_hit(names, wanted, used):
    """La fenêtre dont le titre est ce dossier : égalité d'abord, puis « commence par » ; jamais une fenêtre déjà prise."""
    want = _norm_title(wanted)
    for h, name in names:
        if h not in used and name == want:
            return h
    for h, name in names:
        if h not in used and want and (name.startswith(want) or want.startswith(name) and len(name) >= 4):
            return h
    return None


def _tile_real(titles):
    import ctypes
    from ctypes import wintypes as wt
    u = ctypes.windll.user32
    proc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    u.EnumWindows.argtypes = [proc, wt.LPARAM]
    u.IsWindowVisible.argtypes = [wt.HWND]
    u.GetWindowTextLengthW.argtypes = [wt.HWND]
    u.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    u.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    u.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
    u.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.UINT]
    wins = []

    def cb(h, _l):
        if u.IsWindowVisible(h):
            n = u.GetWindowTextLengthW(h)
            if n > 0:
                buf = ctypes.create_unicode_buffer(n + 1)
                u.GetWindowTextW(h, buf, n + 1)
                cls = ctypes.create_unicode_buffer(64)
                u.GetClassNameW(h, cls, 64)
                if cls.value == "CabinetWClass":
                    wins.append((h, _norm_title(buf.value.strip())))
        return True
    deadline = time.monotonic() + 6.0
    chosen = []
    while time.monotonic() < deadline:
        wins.clear()
        u.EnumWindows(proc(cb), 0)
        chosen, used = [], set()
        for t in titles:
            hit = _title_hit(wins, t, used)
            chosen.append(hit)
            if hit:
                used.add(hit)
        _TILE_SEEN[0] = [name for _h, name in wins]
        if all(chosen):
            break
        time.sleep(0.25)
    if not all(chosen):
        return False
    rect = wt.RECT()
    u.SystemParametersInfoW(0x30, 0, ctypes.byref(rect), 0)                   # SPI_GETWORKAREA : zone utile de l'écran principal
    width, height = (rect.right - rect.left) // 2, rect.bottom - rect.top
    for k, h in enumerate(chosen):
        u.ShowWindow(h, 9)                                                    # SW_RESTORE
        u.SetWindowPos(h, None, rect.left + k * width, rect.top, width, height, 0x0004 | 0x0040)      # SWP_NOZORDER | SWP_SHOWWINDOW
    return True


def _tile_side_by_side(titles):
    if _TILE_HOOK[0]:
        return bool(_TILE_HOOK[0](list(titles)))
    if os.name != "nt":
        return False
    try:
        return bool(_tile_real(titles))
    except Exception:
        return False


def _group_lines(grp):
    return ["%d. %s%s" % (i + 1, p, "" if os.path.isfile(p) else " (n'existe plus)") for i, p in enumerate(grp["paths"])]


def _open_group(ctx, cid, gi):
    grp = _GROUPS["groups"][gi]
    alive = [i for i, p in enumerate(grp["paths"]) if os.path.isfile(p)]
    if len(alive) < 2:
        return "Dans le groupe %d, il ne reste qu'une copie : %s. Plus de doublon à comparer." % (gi + 1, grp["paths"][alive[0]] if alive else "aucune")
    a, b = alive[0], alive[1]
    pa, pb = grp["paths"][a], grp["paths"][b]
    same_folder = os.path.normcase(os.path.dirname(pa)) == os.path.normcase(os.path.dirname(pb))
    opener = getattr(ctx, "open_folder", None)
    shown = []
    for p in ([pa] if same_folder else [pa, pb]):
        if _select_in_explorer(p):
            shown.append(p)
        elif callable(opener):
            try:
                opener(os.path.dirname(p))
                shown.append(p)
            except Exception:
                pass
    if not shown:
        return "Je n'ai pas pu ouvrir l'Explorateur. Les deux copies sont : %s" % " | ".join(grp["paths"][:3])
    placed, lr = False, None
    if not same_folder and len(shown) == 2:
        titles = [os.path.basename(os.path.dirname(pa)) or os.path.dirname(pa), os.path.basename(os.path.dirname(pb)) or os.path.dirname(pb)]
        placed = _tile_side_by_side(titles)
        if not placed:
            _log(ctx, "cote_a_cote_echec", pa, "dossiers cherchés : %s | fenêtres vues : %s" % (" / ".join(titles), " | ".join(_TILE_SEEN[0][:12]) or "aucune"))
        if placed and titles[0].lower() != titles[1].lower():
            lr = {"gauche": a, "droite": b}
    _FOCUS[cid] = {"gi": gi, "t": time.time(), "lr": lr}
    lines = ["✓ Groupe %d : %d copies identiques de %s." % (gi + 1, len(grp["paths"]), _size(grp["size"]))] + _group_lines(grp)
    if same_folder:
        lines.append("Les deux premières copies sont dans le même dossier : je l'ai ouvert avec la copie %d sélectionnée." % (a + 1))
    elif placed:
        lines.append("J'ai ouvert les copies %d et %d et je les ai placées côte à côte%s." % (a + 1, b + 1, " (la %d à gauche, la %d à droite)" % (a + 1, b + 1) if lr else ""))
    else:
        lines.append("J'ai ouvert les copies %d et %d dans l'Explorateur, mais je n'ai pas pu les placer côte à côte (Win + flèches gauche / droite le fait)." % (a + 1, b + 1))
    lines.append("Pour en supprimer une : « supprime la copie 2 » ou « garde la première et supprime l'autre » (plan, puis ton « oui », puis Corbeille de Windows ; jamais la dernière copie).")
    return "\n".join(lines)


def _make_plan(ctx, cid, gi, keep, dels):
    grp = _GROUPS["groups"][gi]
    paths = grp["paths"]
    if keep in dels or not (0 <= keep < len(paths)):
        return "Je ne vois pas quelle copie garder : dis par exemple « garde la première et supprime la deuxième »."
    kp = paths[keep]
    ok, why = [], []
    for i in dels:
        p = paths[i]
        r = _delete_refusal(p, kp, grp["size"])
        if r:
            why.append("%s : %s" % (p, r))
        else:
            ok.append(p)
    if not ok:
        return "Je ne supprime rien. " + " ".join(why)
    _set_pending(cid, "delconfirm", gi=gi, keep=kp, dels=ok)
    lines = ["Voici le plan — RIEN n'est encore supprimé :"]
    lines += ["• à la CORBEILLE de Windows (restaurable) : %s — %s" % (p, _size(grp["size"])) for p in ok]
    lines.append("• je GARDE : %s" % kp)
    if why:
        lines.append("(Écarté : %s)" % " ; ".join(why))
    lines.append("Juste avant, je compare les fichiers octet par octet ; si l'un a changé, je ne touche à rien. Tu confirmes ? (oui / non)")
    return "\n".join(lines)


def _do_delete(ctx, cid, pend):
    grp = _GROUPS["groups"][pend["gi"]] if pend["gi"] < len(_GROUPS["groups"]) else None
    kp = pend["keep"]
    done, fails = [], []
    for p in pend["dels"]:
        r = _delete_refusal(p, kp, grp["size"] if grp else 0)
        if not r and not _same_content(p, kp):
            r = "son contenu n'est plus identique à la copie gardée"
        if r:
            fails.append("%s : %s" % (p, r))
            continue
        ok, how = _recycle(p)
        if ok:
            done.append(p)
            _log(ctx, "corbeille", p, "doublon de " + kp)
        else:
            fails.append("%s : %s" % (p, how))
    if grp:
        grp["paths"] = [p for p in grp["paths"] if p not in done]
    lines = []
    if done:
        lines.append("✓ Mis à la Corbeille de Windows (restaurable depuis la Corbeille) : %s." % " ; ".join(done))
        lines.append("Copie gardée : %s." % kp)
        if grp:
            left = len(grp["paths"])
            lines.append("Plus de doublon dans ce groupe." if left <= 1 else "Il reste %d copies identiques dans ce groupe : %s" % (left, " | ".join(grp["paths"])))
        lines.append("(Le rapport CSV déjà écrit n'est pas mis à jour.)")
    if fails:
        lines.append("Non supprimé : %s. Rien d'autre n'a été touché." % " ; ".join(fails))
    return "\n".join(lines) or "Rien n'a été supprimé."


def _ask_which(cid, gi, why=""):
    grp = _GROUPS["groups"][gi]
    _set_pending(cid, "delwhich", gi=gi)
    return (why + "Laquelle des copies du groupe %d veux-tu supprimer ?\n" % (gi + 1)) + "\n".join(_group_lines(grp)) + "\nDis « la première », « la 2 », « garde la 1 » ou « non ». (Pour tout le rapport d'un coup : « supprime tous les doublons ».)"


def _group_chat(ctx, cid, raw, f):
    """Après un rapport de doublons : « ouvre le groupe 1 » (les deux copies côte à côte), « supprime la copie 2 » / « garde la première et supprime l'autre » (plan + oui + Corbeille)."""
    has_del, has_keep, has_open = bool(_R_G_DEL.search(f)), bool(_R_G_KEEP.search(f)), bool(_R_G_OPEN.search(f))
    words, gnum = bool(_R_G_WORDS.search(f)), _group_number(f)
    g = _groups_live()
    mentioned = _group_of_mentioned_path(f, g["groups"]) if g else None
    wants_open = has_open and (words or gnum is not None) and not has_del
    wants_del = (has_del or has_keep) and (words or gnum is not None or bool(_R_G_COPYREF.search(f)) or mentioned is not None)
    dupword = "doublon" in f or "en double" in f or "identique" in f
    if has_del and gnum is None and mentioned is None and dupword and (_NAME_RX.search(f) or _extract_path(raw) or re.search(r"\b(?:sur|dans) (?:le |mon |ma )?(?:disque|lecteur)\b", f)):
        return None                                                   # « supprime les doublons dans mon dossier X » : on cherche d'abord dans X (circuit des dossiers), puis plan
    if has_del and gnum is None and mentioned is None and (_R_G_BULK_STRICT.search(f) or (_R_G_BULK.search(f) and (dupword or _dup_context(cid)))):
        return _bulk_request(ctx, cid)                                # tous les doublons identiques d'un coup : plan chiffré puis UN « oui »
    if has_del and gnum is None and mentioned is None and _R_G_ALLCOPIES.search(f) and (dupword or _dup_context(cid)):
        return "Je ne supprime jamais toutes les copies d'un groupe : il en faut au moins une à garder. « supprime tous les doublons » garde une copie par groupe (plan chiffré, un seul « oui »)."
    if not (wants_open or wants_del):
        return None
    if gnum is None and mentioned is None and not dupword and not re.search(r"\bgroupes?\b", f) and not _dup_context(cid):
        return None                                                   # « supprime la copie de sauvegarde » sans rapport récent dans la conversation : pas pour nous
    if not g:
        if "groupe" in f or "cote a cote" in f:
            return "Je n'ai aucun rapport de doublons en mémoire ni sur le disque. Dis d'abord « cherche les doublons dans mon dossier … »."
        return None
    groups = g["groups"]
    n = len(groups)
    if gnum is not None and not (1 <= gnum <= n):
        return "Le rapport n'a que %d groupe%s : dis un numéro de 1 à %d." % (n, "s" if n > 1 else "", n)
    focus = _FOCUS.get(cid)
    focus_gi = focus["gi"] if focus and time.time() - focus["t"] <= 1200 and focus["gi"] < n else None
    gi = (gnum - 1) if gnum is not None else (mentioned if mentioned is not None else (focus_gi if focus_gi is not None else (0 if n == 1 else None)))
    if wants_open:
        if gi is None:
            return "Quel groupe ? Dis « ouvre le groupe 1 » (le rapport en compte %d ; les plus lourds sont en tête)." % n
        return _open_group(ctx, cid, gi)
    # supprimer / garder
    if gi is None:
        if _R_G_BULK.search(f) or re.search(r"\bles doublons\b", f):
            return _bulk_request(ctx, cid)
        return "Dans quel groupe ? Dis par exemple « ouvre le groupe 1 » d'abord, ou cite le chemin de la copie à supprimer."
    grp = groups[gi]
    paths = grp["paths"]
    lr = focus["lr"] if focus and focus_gi == gi else None
    kv, dv = _R_G_KEEP.search(f), _R_G_DEL.search(f)
    marks = sorted([(m.start(), "keep") for m in _R_G_KEEP.finditer(f)] + [(m.start(), "del") for m in _R_G_DEL.finditer(f)])
    segs = {"keep": "", "del": ""}
    for k, (pos, kind) in enumerate(marks):
        end = marks[k + 1][0] if k + 1 < len(marks) else len(f)
        segs[kind] += " " + f[pos:end]
    keep_idx = _copy_refs(segs["keep"], paths, lr) if kv else []
    del_idx = _copy_refs(segs["del"], paths, lr) if dv else []
    others = bool(_R_G_OTHERS.search(segs["del"] if dv else f))
    if (not keep_idx and not del_idx and not others) or (dv and not kv and not del_idx):
        if _R_G_BULK.search(f) and not (others or del_idx):
            return _bulk_request(ctx, cid)
        return _ask_which(cid, gi)
    n_copies = len(paths)
    if keep_idx:
        dels = [i for i in range(n_copies) if i not in keep_idx] if (others or not del_idx) else del_idx
        keep = keep_idx[0]
        if not dels:
            return "Tu gardes toutes les copies : je ne supprime rien."
    else:
        dels = del_idx
        rest = [i for i in range(n_copies) if i not in dels]
        if not rest:
            return "Je ne supprime jamais toutes les copies d'un groupe : il en faut au moins une à garder."
        keep = next((i for i in rest if os.path.isfile(paths[i])), rest[0])
    return _make_plan(ctx, cid, gi, keep, [i for i in dels if i != keep])


# ---------------------------------------------------------------- suppression de TOUS les doublons identiques : plan chiffré, UN « oui », octet par octet, Corbeille
_SYNC_BULK = [False]            # tests : préparation et suppression dans le fil de la conversation (sans tâche de fond)
_R_YES_BULK = re.compile(r"^(?:(?:oui|ouais|ok|okay|d accord|dac|vas y|allez y|go|confirme|je confirme|yes)\b[a-z ]{0,24})$")
_R_COMMAND_WORDS = re.compile(r"\b(?:ouvre\w*|lance\w*|genere\w*|cherche\w*|recherche\w*|montre\w*|affiche\w*|va|vas|mets|joue\w*|ecris|envoie\w*|cree\w*|fais|donne\w*|combien|quel\w*|comment|pourquoi)\b")


def _looks_like_answer(f, maxw, strict=False):
    """Une réponse courte à notre question (pas une autre commande) : alors on redemande au lieu de laisser le modèle de langage inventer.
    strict : face à un plan de suppression, une AUTRE suppression (« supprime le dossier Docs ») n'est jamais prise pour une réponse."""
    return len(f.split()) <= maxw and not _R_COMMAND_WORDS.search(f) and not (strict and _R_DESTRUCT.search(f))


_R_NO_WORDS = re.compile(r"\b(?:non|pas|attends?|attendez|stop|annule\w*|jamais|arrete\w*)\b")


def _drive_letter(path):
    m = re.match(r"^([A-Za-z]):", str(path))
    return m.group(1).upper() if m else ""


def _bin_info(letter):
    """(éléments, octets) de la Corbeille de ce disque, ou None si Windows ne répond pas."""
    hook = _BIN_HOOK[0]
    if hook is not None:
        try:
            return hook(letter)
        except Exception:
            return None
    if os.name != "nt" or not letter:
        return None
    try:
        import ctypes
        from ctypes import wintypes as wt

        class SHQUERYRBINFO(ctypes.Structure):
            _fields_ = [("cbSize", wt.DWORD), ("i64Size", ctypes.c_int64), ("i64NumItems", ctypes.c_int64)]
        info = SHQUERYRBINFO()
        info.cbSize = ctypes.sizeof(info)
        fn = ctypes.windll.shell32.SHQueryRecycleBinW
        fn.argtypes = [wt.LPCWSTR, ctypes.POINTER(SHQUERYRBINFO)]
        fn.restype = ctypes.c_long
        if fn(letter + ":\\", ctypes.byref(info)) != 0:
            return None
        return int(info.i64NumItems), int(info.i64Size)
    except Exception:
        return None


def _bulk_keep_order(paths, size):
    """Les copies encore là (même taille), de la plus ancienne à la plus récente (plus ancienne des dates de création et de modification, à 2 s près) ; à date égale, le chemin le plus court."""
    rows = []
    for p in paths:
        try:
            st = os.stat(p)
        except OSError:
            continue
        if not _stat.S_ISREG(st.st_mode) or (size and st.st_size != size):
            continue
        rows.append((int(min(st.st_ctime, st.st_mtime) // 2), len(p), p.lower(), p))
    rows.sort()
    return [r[3] for r in rows]


def _bulk_build(groups):
    """(items, ignorés, copies, octets) : pour chaque groupe, la copie gardée et les copies à mettre à la Corbeille ; None si arrêté."""
    items, skipped, nbytes, ncopies = [], {}, 0, 0
    with _LOCK:
        _BULK["prep_total"] = len(groups)
    for gi, grp in enumerate(groups):
        if _STOP_BULK.is_set():
            return None
        with _LOCK:
            _BULK["prep"] = gi + 1
        alive = _bulk_keep_order(grp["paths"], grp["size"])
        if len(alive) < 2:
            skipped["plus de doublon (fichier disparu ou modifié depuis le rapport)"] = skipped.get("plus de doublon (fichier disparu ou modifié depuis le rapport)", 0) + 1
            continue
        keep, dels = alive[0], []
        for p in alive[1:]:
            why = _delete_refusal(p, keep, grp["size"])
            if why:
                skipped[why] = skipped.get(why, 0) + 1
                continue
            dels.append(p)
        if dels:
            items.append({"gi": gi, "keep": keep, "dels": dels, "size": grp["size"]})
            ncopies += len(dels)
            nbytes += grp["size"] * len(dels)
    return items, skipped, ncopies, nbytes


def _bulk_plan_text(cid, items, skipped, ncopies, nbytes, ngroups):
    letters = sorted({_drive_letter(p) for it in items for p in it["dels"]} - {""})
    lines = ["Voici le plan — RIEN n'est encore supprimé :",
             "• %s groupes de fichiers strictement identiques → %s copies à la CORBEILLE de Windows (%s libérés, restaurable depuis la Corbeille)." % (_n(len(items)), _n(ncopies), _size(nbytes)),
             "• Dans chaque groupe je GARDE UNE copie : la plus ancienne (à date égale, le chemin le plus court). Je ne supprime jamais la dernière copie."]
    if skipped:
        lines.append("• Ignorés, je n'y touche pas : " + " ; ".join("%s × %s" % (_n(v), k) for k, v in sorted(skipped.items(), key=lambda kv: -kv[1])) + ".")
    for l in letters:
        info = _bin_info(l)
        lines.append("• Corbeille de %s: %s." % (l, ("%s éléments, %s actuellement" % (_n(info[0]), _size(info[1]))) if info else "état illisible d'ici"))
    if letters:
        lines.append("• Si une Corbeille est trop petite, Windows efface d'anciens éléments pour faire de la place : je vérifie après chaque fichier qu'elle l'a bien gardé, et je m'arrête sinon.")
    lines.append("Exemples (les groupes les plus lourds) :")
    for it in items[:LIST_FIRST]:
        lines.append("%d. je garde %s — Corbeille : %s" % (it["gi"] + 1, it["keep"], " | ".join(it["dels"][:3]) + (" | …" if len(it["dels"]) > 3 else "")))
    lines.append("Avant CHAQUE suppression, je compare le fichier octet par octet avec la copie gardée ; s'il a changé ou disparu, je l'ignore. Un rapport de ce qui a été fait sera écrit. « arrête » interrompt à tout moment.")
    lines.append("Tu confirmes la suppression de ces %s copies ? (oui / non)" % _n(ncopies))
    rest = items[LIST_FIRST:LIST_SHOWN]
    if rest:
        lines.append("Suite des exemples (groupes suivants) :")
        for it in rest:
            lines.append("%d. je garde %s — Corbeille : %s" % (it["gi"] + 1, it["keep"], " | ".join(it["dels"][:3]) + (" | …" if len(it["dels"]) > 3 else "")))
    return "\n".join(lines)


def _bulk_prep_text(cid):
    """Construit le plan (vérifie que des milliers de fichiers existent encore) et ARME la confirmation. Renvoie le texte à écrire."""
    g = _groups_live()
    if not g:
        return "Je n'ai aucun rapport de doublons en mémoire ni sur le disque. Dis d'abord « cherche les doublons dans mon dossier … »."
    groups = list(g["groups"])
    _STOP_BULK.clear()
    built = _bulk_build(groups)
    if built is None:
        return "J'ai interrompu la préparation du plan. Rien n'a été supprimé."
    items, skipped, ncopies, nbytes = built
    if not items:
        why = (" (" + " ; ".join("%s × %s" % (_n(v), k) for k, v in skipped.items()) + ")") if skipped else ""
        return "Rien à supprimer : plus aucun doublon à traiter dans le rapport%s. Rien n'a été modifié." % why
    _set_pending(cid, "bulkconfirm", items=items, ncopies=ncopies, nbytes=nbytes)
    return _bulk_plan_text(cid, items, skipped, ncopies, nbytes, len(groups))


def _bulk_prep_thread(ctx, cid):
    try:
        text = _bulk_prep_text(cid)
    except Exception as exc:
        text = "La préparation du plan a échoué (%s). Rien n'a été supprimé." % exc.__class__.__name__
    poster = getattr(ctx, "post_message", None)
    if callable(poster) and cid is not None:
        poster(cid, text)


def _bulk_request(ctx, cid):
    """« Supprime tous les doublons (identiques) » : prépare le plan chiffré ; rien n'est supprimé avant le « oui »."""
    g = _groups_live()
    if not g:
        return "Je n'ai aucun rapport de doublons en mémoire ni sur le disque. Dis d'abord « cherche les doublons dans mon dossier … » : à la fin, « supprime tous les doublons » te donnera un plan chiffré."
    if dup_running() or scan_running():
        return "Une recherche de doublons ou une cartographie est en cours : attends sa fin (ou « arrête »), puis redis « supprime tous les doublons »."
    if bulk_running():
        return _bulk_status_text()
    if prep_running():
        return _bulk_status_text()
    if _SYNC_BULK[0]:
        return _bulk_prep_text(cid)
    t = threading.Thread(target=_bulk_prep_thread, args=(ctx, cid), name="carte-plan-suppression", daemon=True)
    _THREADS["prep"] = t
    t.start()
    return ("Je prépare le plan pour les %s groupes du dernier rapport : je vérifie que chaque fichier existe encore et a le même poids. Je te l'écris dans un instant ; "
            "RIEN n'est supprimé avant ton « oui »." % _n(len(g["groups"])))


def _bulk_status_text():
    with _LOCK:
        b = dict(_BULK)
    if prep_running():
        return "Préparation du plan : groupe %s sur %s vérifié. Rien n'est supprimé." % (_n(b["prep"]), _n(b["prep_total"]))
    if bulk_running():
        return "Suppression des doublons en cours : %s copies sur %s traitées (%s mises à la Corbeille)%s." % (_n(b["done"]), _n(b["total"]), _size(b["bytes"]), (", %s ignorées ou en échec" % _n(b["failed"])) if b["failed"] else "")
    return b.get("text") or "Aucune suppression en cours."


def _bulk_main(ctx, cid, items):
    """Le travail : copie par copie, vérification octet par octet, Corbeille, relecture de l'état de la Corbeille. Renvoie le texte final."""
    started = time.time()
    rows, done_paths, nbytes, skipped, failed, stop_why, bin_miss = [], [], 0, 0, 0, "", 0
    total = sum(len(it["dels"]) for it in items)
    with _LOCK:
        _BULK.update({"state": "running", "done": 0, "total": total, "bytes": 0, "failed": 0, "started": started, "ended": 0.0, "report": "", "text": "", "note": ""})
    count = 0
    try:
        for it in items:
            keep = it["keep"]
            for p in it["dels"]:
                if _STOP_BULK.is_set():
                    stop_why = "interrompue sur ta demande"
                    break
                count += 1
                why = _delete_refusal(p, keep, it["size"])
                if not why and not _same_content(p, keep):
                    why = "son contenu n'est plus identique à la copie gardée"
                if why:
                    rows.append(("ignoré", it["size"], p, keep, why))
                    skipped += 1
                    with _LOCK:
                        _BULK["failed"] = skipped + failed
                        _BULK["done"] = len(done_paths)
                    continue
                letter = _drive_letter(p)
                before = _bin_info(letter)
                ok, how = _recycle(p)
                if not ok:
                    rows.append(("échec", it["size"], p, keep, how))
                    failed += 1
                    with _LOCK:
                        _BULK["failed"] = skipped + failed
                    if failed >= 5:
                        stop_why = "5 échecs de la Corbeille : j'arrête par prudence"
                        break
                    continue
                done_paths.append(p)
                nbytes += it["size"]
                rows.append(("corbeille", it["size"], p, keep, "Corbeille de Windows"))
                _log(ctx, "corbeille", p, "doublon de " + keep)
                with _LOCK:
                    _BULK["done"] = len(done_paths)
                    _BULK["bytes"] = nbytes
                after = _bin_info(letter)
                if before is not None and after is not None and after[0] <= before[0]:
                    bin_miss += 1
                    if bin_miss >= 2:
                        stop_why = "la Corbeille de %s: ne garde plus les fichiers (trop petite ?) : j'arrête avant d'en perdre l'annulation" % (letter or "?")
                        break
                else:
                    bin_miss = 0
            if stop_why:
                break
    except Exception as exc:
        stop_why = "erreur inattendue (%s)" % exc.__class__.__name__
    secs = time.time() - started
    report = ""
    try:
        folder = _base() / "rapports"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / ("suppression_%s.csv" % datetime.datetime.now().strftime("%Y%m%d_%H%M%S"))
        lines = ["statut;taille_octets;chemin;copie_gardee;detail"]
        for st, size, p, keep, why in rows:
            lines.append('%s;%d;"%s";"%s";"%s"' % (st, size, p.replace('"', '""'), keep.replace('"', '""'), str(why).replace('"', '""')))
        path.write_text("\n".join(lines) + "\n", encoding="utf-8-sig")
        report = str(path)
    except OSError:
        report = ""
    with _LOCK:
        gone = set(done_paths)
        remaining = []
        for grp in _GROUPS["groups"]:
            paths = [x for x in grp["paths"] if x not in gone]
            if len(paths) > 1:
                remaining.append({"size": grp["size"], "paths": paths})
        _GROUPS["groups"] = remaining
        _GROUPS["nodisk"] = not remaining
    try:
        if done_paths:
            write_dup_report(_GROUPS.get("root") or "", remaining)                  # le rapport CSV le plus récent reflète l'état réel (la liste revient telle quelle après un redémarrage)
    except OSError:
        pass
    _log(ctx, "corbeille_bloc", str(_GROUPS.get("root") or ""), "%d copies, %s" % (len(done_paths), _size(nbytes)))
    lines = []
    if stop_why:
        lines.append("Suppression arrêtée (%s) après %s : %s copies (%s) sont à la Corbeille de Windows." % (stop_why, _dur(secs), _n(len(done_paths)), _size(nbytes)))
    else:
        lines.append("✓ Terminé en %s : %s copies identiques (%s) sont à la Corbeille de Windows, restaurables depuis la Corbeille." % (_dur(secs), _n(len(done_paths)), _size(nbytes)))
    if skipped or failed:
        lines.append("Non supprimées : %s ignorées (fichier changé ou disparu) et %s en échec — elles n'ont pas été touchées." % (_n(skipped), _n(failed)))
    lines.append("Il reste %s groupe%s de doublons dans la liste." % (_n(len(remaining)), "s" if len(remaining) > 1 else ""))
    if report:
        lines.append("Rapport détaillé, copie par copie : %s" % report)
    text = "\n".join(lines)
    with _LOCK:
        _BULK.update({"state": "stopped" if stop_why else "done", "ended": time.time(), "report": report, "text": text, "done": len(done_paths), "bytes": nbytes})
    return text


def _bulk_main_thread(ctx, cid, items):
    try:
        text = _bulk_main(ctx, cid, items)
    except Exception as exc:
        text = "La suppression a échoué (%s). Ce qui était déjà à la Corbeille y est resté." % exc.__class__.__name__
        with _LOCK:
            _BULK.update({"state": "error", "ended": time.time(), "text": text})
    poster = getattr(ctx, "post_message", None)
    if callable(poster) and cid is not None:
        poster(cid, text)


def _bulk_start(ctx, cid, pend):
    if busy():
        return "Une tâche est déjà en cours : attends sa fin ou dis « arrête ». Rien n'a été supprimé."
    items = pend["items"]
    _STOP_BULK.clear()
    if _SYNC_BULK[0]:
        return _bulk_main(ctx, cid, items)
    t = threading.Thread(target=_bulk_main_thread, args=(ctx, cid, items), name="carte-suppression-bloc", daemon=True)
    _THREADS["bulk"] = t
    with _LOCK:
        _BULK.update({"state": "running", "done": 0, "total": pend["ncopies"], "bytes": 0, "failed": 0, "started": time.time(), "text": ""})
    t.start()
    _note_job(cid, "bulk")
    return ("✓ C'est parti : %s copies (%s) vont à la Corbeille de Windows, une par une, chacune vérifiée octet par octet. Tu peux continuer à me parler : « où en est la suppression ? », « arrête » pour interrompre. "
            "Je t'écris ici dès que c'est fini." % (_n(pend["ncopies"]), _size(pend["nbytes"])))


def stop_bulk():
    if bulk_running() or prep_running():
        _STOP_BULK.set()
        return True
    return False


# ---------------------------------------------------------------- phrases : le chat
_PERSONAL = {"documents", "document", "bureau", "desktop", "telechargements", "telechargement", "downloads", "images", "image", "photos", "photo", "musique", "videos", "video", "pictures", "music"}
_LOOSE = re.compile(r"\b(?:mon|ma|mes|le|la|les|ces|ce)\s+(?P<n>[a-z0-9]+(?: [a-z0-9]+)?)(?=\s+(?:sur|dans|vers|depuis|au|aux|qui|que|ou|stp|svp|s il)\b|\s*$)")


def _clean_name(name):
    n = re.sub(r"^(?:de la |de l |des |du |de |d )", "", str(name or "").strip())
    n = re.sub(r"\s+(?:stp|svp|merci|s il te plait|s il vous plait)$", "", n).strip()
    if not n or len(n.split()) > 6:
        return ""
    return n


def _parse_folder(raw, f, last):
    """{"intent","name","path","letters","anaphor"} ou None si la phrase ne demande pas de trouver, ouvrir, mesurer un dossier ou chercher des doublons."""
    if _R_DUPS.search(f):
        intent = "dups"
    elif _R_SIZE.search(f):
        intent = "size"
    elif _R_OPEN.search(f):
        intent = "open"
    elif _R_WHERE.search(f):
        intent = "where"
    else:
        return None
    path = _extract_path(raw)
    if path and re.fullmatch(r"[A-Za-z]:", path.strip()):
        path = None                                                   # « H: » seul : un disque, pas un dossier
    name, anaphor = "", False
    m = _NAME_RX.search(f)
    if m:
        name = _clean_name(m.group("name"))
        if name in ("il", "elle", "le", "la", "lui", "ce", "celui la", "celui ci", "dedans", "y"):
            name, anaphor = "", True
        elif len(name) <= 1:
            name = ""                                                 # « ce dossier H » : une lettre, c'est un disque, pas un nom de dossier
    if not name and not path:
        loose = _LOOSE.search(f)
        if loose:
            cand = loose.group("n")
            for trial in (cand, cand.split(" ")[0]):
                if alias_get(trial) is not None or (intent != "open" and _core(trial) in _GROUP_OF):
                    name = trial
                    break
    if not name and not path and not anaphor and _ANAPHOR.search(f) and last:
        anaphor = True
    return {"intent": intent, "name": name, "path": path, "anaphor": anaphor}


def _display_name(raw, name):
    """Le nom tel que tapé (majuscules, accents), retrouvé dans la phrase d'origine ; le nom replié si on ne le retrouve pas."""
    toks = [t.strip("«»\"'“”.,;:!?()") for t in raw.split()]
    want = _fold(name)
    for i in range(len(toks)):
        for j in range(i + 1, min(len(toks), i + 7) + 1):
            if _fold(" ".join(toks[i:j])) == want:
                return " ".join(toks[i:j])
    return name


def _folder_chat(ctx, cid, raw, f):
    last = _live_last(cid)
    req = _parse_folder(raw, f, last)
    if req is None:
        return None
    intent, name, path = req["intent"], req["name"], req["path"]
    if name:
        name = _display_name(raw, name)
    states = fixed_drives()
    valid = {d["letter"] for d in states}
    letters = _letters_in(raw, valid)
    if path and not name:
        letters = [l for l in letters if l != _drive_of(path)] if _drive_of(path) else letters
    for l in letters:
        if l not in valid and not os.path.isdir(_real_path(l + ":\\")):
            return "Je ne vois pas de disque %s: sur cet ordinateur (disques fixes : %s). Rien n'a été fait." % (l, ", ".join(x + ":" for x in sorted(valid)) or "aucun")
    if _R_DESTRUCT.search(f) and not (intent == "dups" and _R_DELETE.search(f)):
        return None
    if intent == "dups" and _R_DELETE.search(f):
        searching = bool(re.search(r"\b(?:cherche\w*|recherche\w*|trouve\w*|detecte\w*|analyse\w*|scanne\w*|repere\w*)\b", f))
        if not (path or name or letters or req["anaphor"]):
            return _bulk_request(ctx, cid)                            # « supprime tous les doublons » : le plan chiffré du dernier rapport (ou « fais d'abord la recherche »)
        _AUTOPLAN[cid] = time.time()                                  # « cherche les doublons dans … et supprime-les » : à la fin de la recherche, je présente le plan (un seul « oui »)
    elif intent == "dups":
        _AUTOPLAN.pop(cid, None)
    if path:
        real = _real_path(path)
        if not os.path.isdir(real):
            return "Je ne trouve pas le dossier %s. Rien n'a été fait." % path
        return _apply(ctx, cid, intent, real, "", name)
    if req["anaphor"]:
        if not last:
            if intent == "dups":
                return "Dans quel dossier ? Dis par exemple « cherche les doublons dans mon dossier images » ou donne le chemin."
            return None
        return _apply(ctx, cid, intent, last, "", name)
    if not name:
        if intent == "dups":
            if len(letters) == 1:
                d = next((x for x in states if x["letter"] == letters[0]), None)
                return _dups_reply(ctx, cid, d["root"] if d else letters[0] + ":\\")
            return "Dans quel dossier ? Dis par exemple « cherche les doublons dans mon dossier images » ou donne le chemin."
        return None                                                   # « ouvre le disque H » : le circuit des disques s'en charge
    core = _core(_fold(name))
    if intent == "open" and core in _PERSONAL and not letters and alias_get(name) is None and not map_summary()[1]:
        return None                                                   # sans carte : « ouvre mon dossier images » reste le dossier Images de Windows
    return _folder_flow(ctx, cid, intent, name, letters)


def _pending_reply(ctx, cid, pend, raw, f):
    kind = pend["kind"]
    if kind == "bulkconfirm":
        _PENDING.pop(cid, None)
        if _MSGNO.get(cid, 0) - pend["no"] > 1:
            return None                                               # un « oui » tardif ne supprime rien
        if _R_YES_BULK.search(f) and not _R_NO_WORDS.search(f):
            return _bulk_start(ctx, cid, pend)
        if _R_NONE.search(f) or _R_NO_WORDS.search(f):
            return "D'accord, je ne supprime rien."
        if _looks_like_answer(f, 5, strict=True):
            pend["no"] = _MSGNO.get(cid, 0)
            _PENDING[cid] = pend                                      # le plan reste en attente : on ne laisse pas le modèle de langage répondre à la place
            return "Je n'ai pas compris, et RIEN n'est supprimé. Dis « oui » pour confirmer le plan (%s copies), ou « non » pour annuler." % _n(pend["ncopies"])
        return None
    if kind == "delconfirm":
        _PENDING.pop(cid, None)
        if _MSGNO.get(cid, 0) - pend["no"] > 1:
            return None                                               # un « oui » tardif ne supprime rien
        if _R_YES.search(f):
            return _do_delete(ctx, cid, pend)
        if _R_NONE.search(f):
            return "D'accord, je ne supprime rien."
        if _looks_like_answer(f, 4, strict=True):
            pend["no"] = _MSGNO.get(cid, 0)
            _PENDING[cid] = pend
            return "Je n'ai pas compris, et RIEN n'est supprimé. Dis « oui » pour confirmer le plan, ou « non » pour annuler."
        return None
    if kind == "delwhich":
        _PENDING.pop(cid, None)
        if _MSGNO.get(cid, 0) - pend["no"] > 1:
            return None
        gi = pend["gi"]
        if gi >= len(_GROUPS["groups"]):
            return None
        if _R_G_BULK_STRICT.search(f):
            return _bulk_request(ctx, cid)
        if _R_NONE.search(f) and not re.search(r"\b\d\b|premier|premiere|deuxieme|second|seconde|troisieme|dernier|derniere", f):
            return "D'accord, je ne supprime rien."
        paths = _GROUPS["groups"][gi]["paths"]
        if re.search(r"\b(?:les deux|les trois|toutes?|tous)\b|\b(?:un|1|la 1|la premiere) (?:et|plus|puis) (?:la )?(?:deux|2|deuxieme|trois|3)\b", f):
            return _ask_which(cid, gi, "Je ne supprime jamais toutes les copies d'un groupe : il en faut au moins une à garder. ")
        idx = _copy_refs(f, paths, (_FOCUS.get(cid) or {}).get("lr"))
        if not idx:
            if _looks_like_answer(f, 7):
                return _ask_which(cid, gi, "Je n'ai pas compris. ")      # on redemande : le modèle de langage n'a pas à inventer une suppression
            return None
        if _R_G_KEEP.search(f):
            dels = [i for i in range(len(paths)) if i not in idx]
            return _make_plan(ctx, cid, gi, idx[0], dels) if dels else "Tu gardes toutes les copies : je ne supprime rien."
        rest = [i for i in range(len(paths)) if i not in idx]
        if not rest:
            return "Je ne supprime jamais toutes les copies d'un groupe : il en faut au moins une à garder."
        return _make_plan(ctx, cid, gi, next((i for i in rest if os.path.isfile(paths[i])), rest[0]), idx)
    if kind in ("erase", "dupconfirm"):
        _PENDING.pop(cid, None)
        if _MSGNO.get(cid, 0) - pend["no"] > 1:
            return None
        if _R_YES.search(f):
            if kind == "erase":
                if busy():
                    return "Une cartographie ou une recherche de doublons est en cours : arrête-la d'abord (« arrête »), puis redis « oublie ma carte »."
                erase_all()
                return "✓ J'ai oublié ma carte et les dossiers que tu m'avais fait retenir. Rien n'a été touché sur tes disques. « Cartographie mes disques » la reconstruit."
            return _dups_reply(ctx, cid, pend["path"], confirmed=True)
        if _R_NONE.search(f):
            return "D'accord, je ne touche à rien." if kind == "erase" else "D'accord, pas de recherche de doublons."
        return None
    if kind in ("pick", "repick"):
        cands = pend["cands"]
        n = len(cands)
        if _NAME_RX.search(f) or _extract_path(raw) and not _by_hint(cands, raw, {c["drive"] for c in cands}):
            _PENDING.pop(cid, None)                                  # une nouvelle demande de dossier remplace la proposition
            return None
        pk = _picks(f, n)
        if pk["none"] and not pk["idx"]:
            _PENDING.pop(cid, None)
            return "D'accord, je n'ai rien ouvert." if kind == "pick" else "D'accord, je garde ce choix."
        if pk["idx"]:
            i = pk["idx"][0]
            if 1 <= i <= n:
                return _choose(ctx, cid, pend, i, "numéro")
            return "Il n'y a que %d proposition%s : dis un numéro de 1 à %d, ou « non »." % (n, "s" if n > 1 else "", n)
        hint = _by_hint(cands, raw, {c["drive"] for c in cands})
        if hint:
            return _choose(ctx, cid, pend, hint, "indice")
        if pk["default"] and kind == "pick":
            return _choose(ctx, cid, pend, 1, "défaut")
    return None


def chat(ctx, conversation_id, message):
    """Commandes de la carte par le chat. None si la phrase ne la concerne pas (le circuit habituel de Jarvis continue)."""
    _CTX[0] = ctx
    raw = str(message or "").strip()
    if not raw or len(raw) > 260 or "\n" in raw:
        return None
    f = _fold(raw)
    cid = conversation_id
    _CHAT_CID[0] = cid
    if _R_OTHER_CARD.search(f):
        return None                                                   # carte graphique, carte SD… : pas la carte de l'ordinateur
    if re.search(r"\bvolume\b", f) and not re.search(r"\b(?:disques?|lecteurs?|partitions?|dossiers?|doublons?|cartes?)\b|\b[a-z]:", f):
        return None                                                   # « Quel est le volume ? » = le son (module Écran), pas un volume de disque
    try:
        pend = _live_pending(cid)
        if pend and pend["kind"] in ("erase", "dupconfirm", "pick", "repick", "delconfirm", "delwhich", "bulkconfirm"):
            r = _pending_reply(ctx, cid, pend, raw, f)
            if r is not None:
                return r
            pend = _live_pending(cid)
        last = _live_last(cid)
        gated = bool(_R_GATE.search(f) or pend or last or re.search(r"[A-Za-z]:", raw))
        if not gated:
            if _job_live(cid) or _groups_live() or (re.search(r"\bgroupes?\b", f) and _R_G_OPEN.search(f)):       # juste après une tâche : seules ses questions et ses groupes nous concernent
                return _group_chat(ctx, cid, raw, f) or _report_chat(ctx, cid, raw, f) or _job_chat(ctx, cid, raw, f)
            return None
        r = _group_chat(ctx, cid, raw, f)
        if r is not None:
            return r
        r = _report_chat(ctx, cid, raw, f)
        if r is not None:
            return r
        if _R_ERASE.search(f) and not _R_OTHER_CARD.search(f):
            if busy():
                return "Une cartographie ou une recherche de doublons est en cours : arrête-la d'abord (« arrête »), puis redis « oublie ma carte »."
            _set_pending(cid, "erase")
            ds, folders, _f, _b, _l = map_summary()
            return "J'efface ma carte (%s dossiers connus) et les dossiers que tu m'avais fait retenir. Rien n'est touché sur tes disques, et je peux la refaire. Tu confirmes ? (oui / non)" % _n(folders)
        m = re.search(r"\b(?:oublie|oubliez|reinitialise)\b.{0,15}\b(?:mon|ma|le|la)\s+dossier\s+(?P<n>.+)$", f)
        if m and not re.search(r"\bcarte\b", f):
            name = _clean_name(m.group("n"))
            if name:
                return ("✓ J'ai oublié ton choix pour « %s » : je te reproposerai les dossiers possibles." % name) if alias_forget(name) else "Je n'avais rien retenu pour « %s »." % name
        if _R_STOP.search(f) and (scan_running() or dup_running() or bulk_running() or prep_running()):
            a, b, c = stop_scan(), stop_dups(), stop_bulk()
            what = " et ".join(x for x, y in (("la cartographie", a), ("la recherche de doublons", b), ("la suppression des doublons", c)) if y)
            return "J'arrête %s (%s)." % (what, "ce qui est déjà à la Corbeille y reste, rien d'autre n'est touché ; le rapport dira ce qui a été fait" if c else "ce qui est déjà lu est gardé ; rien n'a été modifié sur tes fichiers")
        r = _job_chat(ctx, cid, raw, f)
        if r is not None:
            return r
        if _R_STATUS.search(f):
            return _status_text(f)
        if _R_DISKLIST.search(f) and not re.search(r"\b(?:contenu|fichiers|dossiers?|ouvre|ouvrir)\b", f):
            return _disk_list_reply(cid)
        r = _disk_command(ctx, cid, raw, f, pend)
        if r is not None:
            return r
        if last and re.fullmatch(r"(?:(?:oui|ok) )?(?:ouvre|montre|affiche|lance) (?:le|la|moi le|le moi|moi ca|ca|ce dossier)(?: moi| s il te plait| stp| svp)?", f):
            return _open_folder(ctx, cid, last)
        return _folder_chat(ctx, cid, raw, f)
    except sqlite3.Error as exc:
        return "La carte est momentanément illisible (%s). Rien n'a été modifié ; redis la phrase dans un instant." % exc.__class__.__name__


# ---------------------------------------------------------------- le panneau : routes
def _status_payload():
    states = drives_state()
    ds, folders, files, nbytes, last = map_summary()
    return {"version": MODULE["version"], "scan": scan_status(), "dup": dup_status(), "drives": states, "exclusions": exclusions(), "aliases": aliases_all(),
            "summary": {"drives": [d["letter"] for d in ds], "folders": folders, "files": files, "bytes": nbytes, "last": last}}


def _under_fixed_drive(path):
    real = os.path.normcase(os.path.normpath(_real_path(path)))
    for d in fixed_drives():
        root = os.path.normcase(os.path.normpath(str(d["root"])))
        if real == root or real.startswith(root.rstrip("\\/") + os.sep):
            return True
    return False


def handle(method, sub, query, body, ctx):
    _CTX[0] = ctx
    try:
        data = json.loads(body.decode("utf-8") or "{}") if body else {}
    except (ValueError, UnicodeDecodeError):
        return 400, {"error": "Requête invalide."}, None
    if not isinstance(data, dict):
        return 400, {"error": "Requête invalide."}, None
    try:
        if method == "GET" and sub == "/status":
            return 200, _status_payload(), None
        if method == "POST" and sub == "/scan":
            letters = [str(x) for x in data.get("letters", []) if isinstance(x, str)][:26]
            ok, msg = start_scan(letters, bool(data.get("force")))
            return (200 if ok else 409), ({"ok": True} if ok else {"error": msg}), None
        if method == "POST" and sub == "/stop":
            what = str(data.get("what") or "")
            out = {}
            if what in ("", "scan"):
                out["scan"] = stop_scan()
            if what in ("", "dup"):
                out["dup"] = stop_dups()
            if what in ("", "bulk"):
                out["bulk"] = stop_bulk()
            return 200, out, None
        if method == "POST" and sub == "/drive":
            if scan_running():
                return 409, {"error": "Une cartographie est en cours : arrête-la d'abord."}, None
            ok = set_drive_enabled(str(data.get("letter") or ""), bool(data.get("enabled")))
            return (200 if ok else 404), ({"ok": True} if ok else {"error": "Disque inconnu."}), None
        if method == "POST" and sub == "/exclude":
            if scan_running():
                return 409, {"error": "Une cartographie est en cours : arrête-la d'abord."}, None
            path = str(data.get("path") or "").strip()
            if not path or len(path) > 400:
                return 400, {"error": "Donne le chemin du dossier à exclure."}, None
            return 200, {"exclusions": add_exclusion(path, bool(data.get("remove")))}, None
        if method == "POST" and sub == "/erase":
            if data.get("confirm") is not True:
                return 400, {"error": "Confirmation manquante."}, None
            if busy():
                return 409, {"error": "Un travail est en cours : arrête-le d'abord."}, None
            erase_all()
            return 200, {"ok": True}, None
        if method == "POST" and sub == "/search":
            name = str(data.get("query") or "").strip()
            if not name or len(name) > 80:
                return 400, {"error": "Écris le nom du dossier à retrouver."}, None
            letters = [str(x).upper()[:1] for x in data.get("letters", []) if isinstance(x, str)][:26]
            cands, info = _gather(name, letters)
            al = alias_get(name)
            return 200, {"retenu": al, "candidats": [{"path": c["path"], "name": c["name"], "drive": c["drive"], "score": c["score"], "resume": describe_stats(c["stats"])} for c in cands[:8]],
                         "info": {k: info[k] for k in ("live", "scanned", "scanning", "unmapped")}}, None
        if method == "POST" and sub == "/open":
            path = str(data.get("path") or "")
            if not path or not os.path.isdir(_real_path(path)) or not _under_fixed_drive(path):
                return 404, {"error": "Ce dossier n'existe pas ou n'est pas sur un disque fixe."}, None
            if data.get("retain"):
                alias_set(str(data.get("retain"))[:80], path)
            opener = getattr(ctx, "open_folder", None)
            if not callable(opener):
                return 501, {"error": "Ouverture indisponible ici."}, None
            launched, titles = opener(path)
            _log(ctx, "open_requested", path, "carte, panneau")
            return 200, {"launched": bool(launched), "titles": [str(t)[:60] for t in (titles or [])][:2]}, None
        if method == "POST" and sub == "/forget":
            return 200, {"ok": alias_forget(str(data.get("key") or ""))}, None
        if method == "POST" and sub == "/dups":
            path = str(data.get("path") or "").strip().strip('"')
            ok, msg = start_dups(path, None, ctx)
            return (200 if ok else 409), ({"ok": True} if ok else {"error": msg}), None
        if method == "GET" and sub == "/dups":
            return 200, dup_status(), None
        return 404, {"error": "Route inconnue."}, None
    except ValueError as exc:
        return 400, {"error": str(exc)}, None


def body_html():
    return r"""
<div style="display:grid;gap:12px">
  <div class="muted" style="font-size:13px">Jarvis connaît l'arborescence de tes disques fixes pour retrouver un dossier tout de suite. Lecture seule : il ne lit jamais le contenu de tes fichiers (seulement les noms de dossiers, leurs dates, le nombre de fichiers par type et leur taille). Tout reste sur ton ordinateur.</div>
  <div><b>Disques</b><div id="caDisks" style="display:grid;gap:4px;margin-top:6px"></div></div>
  <div style="display:flex;gap:8px;flex-wrap:wrap">
    <button id="caScan" class="btn" type="button">Cartographier</button>
    <button id="caStop" class="btn" type="button">Arrêter</button>
    <button id="caErase" class="btn" type="button">Effacer ma carte</button>
  </div>
  <div id="caProg" class="muted" style="font-size:13px;min-height:18px"></div>
  <div><b>Retrouver un dossier</b>
    <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:6px"><input id="caQ" placeholder="ex. images, Ender 3…" style="flex:1;min-width:220px"><button id="caGo" class="btn" type="button">Chercher</button></div>
    <div id="caRes" style="display:grid;gap:4px;margin-top:6px"></div>
  </div>
  <div><b>Doublons</b> <span class="muted" style="font-size:12px">(rapport en lecture seule : rien n'est supprimé)</span>
    <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:6px"><input id="caDupPath" placeholder="Chemin du dossier, ex. H:\Photos" style="flex:1;min-width:220px"><button id="caDup" class="btn" type="button">Chercher les doublons</button></div>
    <pre id="caDupOut" style="white-space:pre-wrap;margin:6px 0 0;padding:8px;border:1px solid var(--line);border-radius:10px;font-size:12px;min-height:36px"></pre>
  </div>
  <div><b>Dossiers à ne pas cartographier</b>
    <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:6px"><input id="caExc" placeholder="Chemin du dossier à exclure" style="flex:1;min-width:220px"><button id="caExcAdd" class="btn" type="button">Exclure</button></div>
    <div id="caExcList" style="display:grid;gap:4px;margin-top:6px"></div>
  </div>
  <div><b>Dossiers retenus</b> <span class="muted" style="font-size:12px">(« mon dossier images » = …)</span><div id="caAli" style="display:grid;gap:4px;margin-top:6px"></div></div>
</div>
"""


def script_js():
    return r"""
(function(){
const BASE='/api/mod/carte';let timer=null,eraseArm=0;
const $=id=>document.getElementById(id);
async function api(path,opt){const r=await fetch(BASE+path,opt);let d={};try{d=await r.json()}catch(e){}if(!r.ok)throw new Error(d.error||('Erreur '+r.status));return d}
const post=(p,b)=>api(p,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b||{})});
function el(tag,text,attrs){const e=document.createElement(tag);if(text!==undefined)e.textContent=text;if(attrs)for(const k in attrs)e.setAttribute(k,attrs[k]);return e}
function sz(b){b=Number(b)||0;const u=['o','Ko','Mo','Go','To'];let i=0;while(b>=1024&&i<4){b/=1024;i++}return (i?b.toFixed(b<100?1:0):b)+' '+u[i]}
function nb(n){return Number(n||0).toLocaleString('fr-FR')}
function when(t){if(!t)return 'jamais';return new Date(t*1000).toLocaleString('fr-FR')}
function btn(text,fn){const b=el('button',text,{class:'btn',type:'button'});b.onclick=fn;return b}
function renderDisks(list){const box=$('caDisks');box.textContent='';list.filter(d=>d.present).forEach(d=>{const row=el('label',undefined,{style:'display:flex;gap:8px;align-items:center;flex-wrap:wrap'});const cb=el('input',undefined,{type:'checkbox'});cb.checked=d.enabled;cb.onchange=async()=>{try{await post('/drive',{letter:d.letter,enabled:cb.checked})}catch(e){cb.checked=!cb.checked;$('caProg').textContent=e.message}refresh()};
 const st=!d.enabled?'exclu de la carte':(d.folders?('carte du '+when(d.last_scan)+' : '+nb(d.folders)+' dossiers'+(d.state==='ok'?'':' (incomplète)')):'pas encore cartographié');
 row.appendChild(cb);row.appendChild(el('span',d.letter+': '+(d.label?'« '+d.label+' » ':'')+(d.total?('— '+sz(d.total)+' ('+sz(d.free)+' libres) '):'')+'— '+st));box.appendChild(row)})}
function renderList(id,items,mk){const box=$(id);box.textContent='';items.forEach(it=>box.appendChild(mk(it)))}
async function refresh(){try{const d=await api('/status');renderDisks(d.drives);const s=d.scan;
 $('caProg').textContent=s.running?('Cartographie en cours : disque '+s.drive+': — '+nb(s.folders)+' dossiers lus, '+nb(s.files)+' fichiers comptés'+(s.done.length?' ('+s.done.join(', ')+' terminé)':'')):(d.summary.folders?('Carte : '+nb(d.summary.folders)+' dossiers, '+nb(d.summary.files)+' fichiers, '+sz(d.summary.bytes)+' — mise à jour le '+when(d.summary.last)):'Pas encore de carte : clique sur « Cartographier ».');
 $('caScan').textContent=d.summary.folders?'Mettre à jour':'Cartographier';
 const u=d.dup;$('caDupOut').textContent=u.running?('Recherche en cours : étape « '+u.stage+' » — '+nb(u.files)+' fichiers vus, '+nb(u.groups)+' groupes possibles'):(u.text||'');
 renderList('caExcList',d.exclusions,p=>{const r=el('div');r.appendChild(el('span',p+' '));r.appendChild(btn('Retirer',async()=>{try{await post('/exclude',{path:p,remove:true})}catch(e){$('caProg').textContent=e.message}refresh()}));return r});
 renderList('caAli',d.aliases,a=>{const r=el('div');r.appendChild(el('span','« '+a.label+' » = '+a.path+' '));r.appendChild(btn('Oublier',async()=>{await post('/forget',{key:a.key});refresh()}));return r})}catch(e){$('caProg').textContent=e.message}}
async function search(){const q=$('caQ').value.trim();if(!q)return;const box=$('caRes');box.textContent='Recherche…';try{const d=await post('/search',{query:q});box.textContent='';
 if(d.retenu){const r=el('div');r.appendChild(el('span','Retenu : '+d.retenu+' '));r.appendChild(btn('Ouvrir',()=>openPath(d.retenu)));box.appendChild(r)}
 if(!d.candidats.length&&!d.retenu)box.textContent='Aucun dossier « '+q+' » trouvé.';
 d.candidats.forEach((c,i)=>{const r=el('div');r.appendChild(el('span',(i+1)+'. '+c.path+' — '+c.resume+' '));r.appendChild(btn('Ouvrir et retenir',()=>openPath(c.path,q)));box.appendChild(r)});
 if(d.info.live)box.appendChild(el('div','Pas encore de carte pour ce disque : recherche rapide sur les premiers niveaux. Clique sur « Cartographier ».',{class:'muted'}))}catch(e){box.textContent=e.message}}
async function openPath(p,retain){try{const d=await post('/open',{path:p,retain:retain||''});$('caProg').textContent=d.titles&&d.titles.length?('✓ Dossier ouvert : fenêtre « '+d.titles[0]+' » vue par Windows.'):'Ouverture demandée : regarde l\'écran.';refresh()}catch(e){$('caProg').textContent=e.message}}
async function scan(){try{await post('/scan',{});$('caProg').textContent='Cartographie lancée…';refresh()}catch(e){$('caProg').textContent=e.message}}
async function stop(){try{await post('/stop');refresh()}catch(e){$('caProg').textContent=e.message}}
async function erase(){const now=Date.now();if(now-eraseArm>6000){eraseArm=now;$('caErase').textContent='Confirmer l\'effacement';setTimeout(()=>{if(Date.now()-eraseArm>=6000)$('caErase').textContent='Effacer ma carte'},6100);return}eraseArm=0;$('caErase').textContent='Effacer ma carte';try{await post('/erase',{confirm:true});$('caProg').textContent='Carte effacée.';refresh()}catch(e){$('caProg').textContent=e.message}}
async function dups(){const p=$('caDupPath').value.trim();if(!p)return;$('caDupOut').textContent='Démarrage…';try{await post('/dups',{path:p});refresh()}catch(e){$('caDupOut').textContent=e.message}}
async function excl(){const p=$('caExc').value.trim();if(!p)return;try{await post('/exclude',{path:p});$('caExc').value='';refresh()}catch(e){$('caProg').textContent=e.message}}
function tick(){if(!$('caDisks')||!$('caDisks').offsetParent){clearInterval(timer);timer=null;return}refresh()}
window.JarvisModules=window.JarvisModules||{};
window.JarvisModules.carte={onOpen:function(){if(!$('caScan').dataset.ok){$('caScan').dataset.ok='1';$('caScan').onclick=scan;$('caStop').onclick=stop;$('caErase').onclick=erase;$('caGo').onclick=search;$('caDup').onclick=dups;$('caExcAdd').onclick=excl;$('caQ').onkeydown=e=>{if(e.key==='Enter')search()}}
 refresh();if(!timer)timer=setInterval(tick,1500)}};
})();
"""


# ---------------------------------------------------------------- auto-test
def self_test():
    """Sans toucher à tes fichiers : de faux disques dans un dossier temporaire ; carte, mise à jour, classement, choix retenu, doublons, phrases."""
    import tempfile
    tmp = Path(tempfile.mkdtemp(prefix="jarvis_carte_"))
    saved = (_BASE[0], _DRIVES[0], dict(_PENDING), dict(_LAST))
    try:
        _BASE[0] = str(tmp / "data")
        root = tmp / "H"
        (root / "Mes images" / "vacances").mkdir(parents=True)
        for i in range(5):
            (root / "Mes images" / ("p%d.jpg" % i)).write_bytes(b"i" * (2000 + i))
        (root / "Mes images" / "vacances" / "x.png").write_bytes(b"i" * 2000)
        deep = root / "Ender 3" / "Models" / "pack_5175086" / "images"
        deep.mkdir(parents=True)
        (deep / "t.png").write_bytes(b"t" * 3000)
        (root / "Docs").mkdir()
        (root / "Docs" / "a.pdf").write_bytes(b"d" * 4000)
        (root / "Docs" / "b.pdf").write_bytes(b"d" * 4000)
        _DRIVES[0] = lambda: [{"letter": "H", "label": "Test", "root": str(root), "total": 10 ** 9, "free": 5 * 10 ** 8}]
        ok, _m = start_scan(wait=True)
        assert ok and scan_status()["state"] == "done", scan_status()
        ds, folders, files, nbytes, _last = map_summary()
        assert folders == 8 and files == 9, (folders, files)
        cands = search("images")
        assert cands and cands[0]["path"].endswith("Mes images"), [c["path"] for c in cands]
        assert decide(cands)[0] == "ask"
        assert describe_stats(cands[0]["stats"]).startswith("6 images"), describe_stats(cands[0]["stats"])
        ok, _m = start_scan(wait=True)                                    # mise à jour sans changement : rien n'est relu, rien ne se perd
        assert ok and map_summary()[1] == 8
        alias_set("images", str(root / "Mes images"))
        assert alias_get("mes images") == str(root / "Mes images")
        groups, seen, _t, stopped = find_duplicates(str(root / "Docs"))
        assert len(groups) == 1 and len(groups[0]["paths"]) == 2 and not stopped, groups
        _STOP_DUP.clear()
        assert _picks("le deuxieme", 3)["idx"] == [2] and _picks("1 et 3", 3)["idx"] == [1, 3] and _picks("du 2 au 4", 5)["idx"] == [2, 3, 4]
        assert _letters_in("Lance l'explorateur sur H.", {"H"}) == ["H"]
        erase_all()
        assert map_summary()[1] == 0
    finally:
        _STOP.clear()
        _STOP_DUP.clear()
        _BASE[0], _DRIVES[0] = saved[0], saved[1]
        _PENDING.clear(); _PENDING.update(saved[2])
        _LAST.clear(); _LAST.update(saved[3])
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)
