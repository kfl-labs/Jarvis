"""Fichiers de Jarvis — module autonome (V0.1.0) : RANGER des fichiers par le chat, avec plan, confirmation, vérification et annulation.

C'est la première action de Jarvis sur tes fichiers (niveau de risque 2 : MODIFIER). Principes :
  1. PLAN d'abord : « Range mon dossier Téléchargements par type » ne déplace RIEN, il montre ce qui serait fait. Il faut dire « oui » (le message qui suit).
  2. Rien n'est supprimé, rien n'est écrasé (un nom déjà pris devient « nom (2) »). Seuls les FICHIERS du dossier nommé sont touchés (pas les sous-dossiers), jamais les
     raccourcis, fichiers cachés/système, téléchargements en cours ou modifiés depuis moins de 30 s, ni le dossier de Jarvis.
  3. VÉRIFICATION : après chaque déplacement Jarvis contrôle que le fichier est bien arrivé (même taille) et n'est plus à l'ancienne place. Le compte rendu ne contient QUE des
     faits vérifiés (jamais « c'est fait » sans preuve).
  4. ANNULATION : « annule le dernier rangement de fichiers » remet tout à sa place (vérifié aussi). Journal des actions : « qu'as-tu fait sur mes fichiers ? ».
  5. Arrêt d'urgence (« stop », Échap, ⛔) : le déplacement en cours finit, aucun autre ne démarre ; ce qui a été fait reste annulable.
Dossiers permis : ton dossier utilisateur (Téléchargements, Bureau, Documents, Images, Vidéos, Musique…) et les dossiers autorisés de l'Assistant Windows, jamais une racine de disque,
ni Windows, Program Files, ProgramData, AppData. Aucun réseau. Contrat avec Jarvis : voir le commentaire « MODULES » de jarvis_chat.py.
"""
from pathlib import Path
import datetime
import json
import os
import re
import shutil
import threading
import time
import unicodedata
import uuid

MODULE = {"id": "fichiers", "name": "Fichiers", "icon": "📁", "version": "0.3.2", "title": "Fichiers — ranger, vérifier, annuler",
          "chat_first": r"^(?:oui|ouais|ok|okay|non|annule|d accord|vas y|confirme|go)\b|\b(?:range|rangez|ranger|trie|triez|classe|classez|organise|organisez)\b.*\b(?:dossier|telechargements?|downloads|bureau|desktop|documents|images|photos|videos|musique)\b|\b(?:renomme|renommez|renommer|numerote|numeroter)\b|\bajoute la date\b|\bmets la date\b|\b(?:mets|mettre|passe|passer|convertis)\b.{0,40}\bminuscules?\b|\b(?:remplace|remplacer|enleve|supprime) les espaces\b|\bcomme d habitude\b|\brangement habituel\b|\bretiens .{0,40}\brangement\b|\bdernier rangement de (?:mes )?(?:fichiers|dossier)|^(?:peux tu |tu peux |pouvez vous )?(?:annule|annuler|defais|defaire|remets|remettre|revenir|reviens)\b.{0,40}\b(?:tri|rangement|renommage|commande|action|comme avant|tout|ca|derniere)\b|\b(?:journal|historique) (?:des|de mes) fichiers|\bqu as tu fait (?:sur|dans) mes fichiers"}
# V8.80 — règle fondamentale 11 (licence commerciale) : ce que ce module utilise et ce que la licence en autorise. Cette déclaration est lue par le cœur de Jarvis (jarvis_chat.py, « RÈGLE FONDAMENTALE 11 ») : badge à côté du titre, case, chat, /api/licences.
MODULE["licence"] = {"composants": [], "note": "Aucun modèle d'IA : ce module range, renomme et vérifie des fichiers avec un plan, une confirmation et une annulation."}

PENDING_TTL = 300
MAX_FILES = 2000
RECENT_SECONDS = 30
UNDO_KEEP = 10
JOURNAL_KEEP = 2000

_BASE = [None]                  # tests : dossier de données
_KNOWN = [None]                 # tests : {"telechargements": Path, ...}
_ROOTS = [None]                 # tests : dossiers autorisés (liste de chemins)
_PENDING = {}                   # conversation -> {"t", "no", "plan", "text"}
_MSGNO = {}                     # conversation -> numéro du dernier message de l'utilisateur
_STOP = threading.Event()
_RUNNING = [False]
_LOCK = threading.Lock()
_CTX = [None]

CATEGORIES = [
    ("Images", "jpg jpeg png gif bmp webp heic heif tif tiff svg raw cr2 cr3 nef arw dng ico psd"),
    ("Vidéos", "mp4 mkv avi mov wmv flv webm m4v mpg mpeg ts"),
    ("Audio", "mp3 wav flac aac ogg m4a wma opus mid midi"),
    ("Documents", "pdf doc docx odt rtf txt md ppt pptx odp xls xlsx ods csv epub"),
    ("Archives", "zip rar 7z tar gz bz2 xz iso"),
    ("Installateurs", "exe msi msix appx"),
    ("3D et CAO", "stl obj step stp f3d f3z 3mf dwg dxf fbx blend gcode igs iges"),
    ("Code et données", "py js html css json xml yml yaml sql ipynb bat ps1 sh"),
]
_EXT_CAT = {}
for _name, _exts in CATEGORIES:
    for _e in _exts.split():
        _EXT_CAT.setdefault(_e, _name)
OTHER = "Autres"
SKIP_NAMES = {"desktop.ini", "thumbs.db", ".ds_store"}
SKIP_EXT = {"lnk", "url", "crdownload", "part", "partial", "tmp", "download", "opdownload"}
MODES = {"type": "par type", "date": "par mois", "mois": "par mois", "annee": "par année", "extension": "par extension", "exif": "par mois de prise de vue",
         "ren_date": "ajout de la date au début du nom", "ren_numero": "numérotation", "ren_minuscules": "noms en minuscules", "ren_tirets": "espaces remplacés par des tirets bas"}


# ---------------------------------------------------------------- utilitaires
def _fold(text):
    t = unicodedata.normalize("NFKD", str(text or "").lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", t)).strip()


def _base():
    p = Path(_BASE[0]) if _BASE[0] else Path(__file__).resolve().parent.parent / "fichiers"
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


def journal(action, **fields):
    """Une ligne par opération : le « journal de preuves » (ce qui a été demandé, fait et vérifié)."""
    row = {"t": datetime.datetime.now().isoformat(timespec="seconds"), "action": action}
    row.update(fields)
    try:
        with open(_base() / "journal.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        pass
    try:
        ctx = _CTX[0]
        if ctx is not None:
            ctx.garde_log("fichiers_" + action, str(fields.get("dossier", "")), 2, "%s déplacés, %s vérifiés" % (fields.get("deplaces", 0), fields.get("verifies", 0)))
    except Exception:
        pass


def read_journal(n=20):
    path = _base() / "journal.jsonl"
    rows = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines()[-JOURNAL_KEEP:]:
            try:
                rows.append(json.loads(line))
            except ValueError:
                pass
    except OSError:
        return []
    return rows[-n:]


def _norm(p):
    return os.path.normcase(os.path.realpath(os.path.abspath(str(p))))


def _inside(path, root):
    try:
        a, b = _norm(path), _norm(root)
        return os.path.commonpath([a, b]) == b
    except (ValueError, OSError):
        return False


def _home():
    return Path(os.path.expanduser("~"))


def known_folders():
    if _KNOWN[0] is not None:
        return dict(_KNOWN[0])
    h = _home()
    def pick(*names):
        for n in names:
            for base in (h, h / "OneDrive"):
                if (base / n).is_dir():
                    return base / n
        return h / names[0]
    return {"telechargements": pick("Downloads", "Téléchargements"), "bureau": pick("Desktop", "Bureau"), "documents": pick("Documents"),
            "images": pick("Pictures", "Images"), "videos": pick("Videos", "Vidéos"), "musique": pick("Music", "Musique"),
            "demo": pick("Desktop", "Bureau") / "Demo rangement"}               # dossier de démonstration (créé par Preparer_Demo_Rangement.bat)


_ALIAS = {"telechargements": "telechargements", "telechargement": "telechargements", "downloads": "telechargements", "download": "telechargements",
          "bureau": "bureau", "desktop": "bureau", "documents": "documents", "images": "images", "photos": "images", "pictures": "images",
          "videos": "videos", "musique": "musique", "music": "musique"}


def _allowed_roots(ctx=None):
    if _ROOTS[0] is not None:
        return list(_ROOTS[0])
    roots = [str(_home())]
    cfg = _read_json(Path(__file__).resolve().parent.parent / "assistant_windows" / "config.json", {})
    for r in cfg.get("dossiers") or []:
        roots.append(str(r))
    return roots


_WIN_ROOT_NAMES = {"windows", "program files", "program files (x86)", "programdata", "$recycle.bin", "system volume information", "recovery", "boot", "efi",
                   "perflogs", "windows.old", "msocache", "config.msi", "$winreagent", "documents and settings", "users", "$windows.~bt", "$windows.~ws", "$sysreset", "intel", "amd"}


def _root_child_name(real):
    """Nom du dossier de premier niveau sous la racine du disque (ex. « Windows » pour C:\\Windows\\System32), ou None."""
    parts = Path(str(real)).parts
    return parts[1] if len(parts) >= 2 else None


def _looks_installed(real):
    """Vrai si le dossier ressemble à un programme installé (DLL, désinstalleur, environnement Python…)."""
    dll = 0
    try:
        for p in Path(real).iterdir():
            n = p.name.lower()
            if n in ("unins000.exe", "uninstall.exe", "uninst.exe", "pyvenv.cfg", "python.exe"):
                return True
            if n.endswith(".dll"):
                dll += 1
                if dll >= 2:
                    return True
    except OSError:
        return False
    return False


def sensitive_reason(folder):
    """Raison de demander une confirmation renforcée (« oui je confirme »), ou None."""
    try:
        real = Path(_norm(folder))
    except (OSError, ValueError):
        return None
    if _looks_installed(real):
        return "ce dossier ressemble à un programme installé ou à un projet (DLL, désinstalleur ou environnement) : ranger ses fichiers par type peut l'empêcher de démarrer"
    parts = real.parts
    try:
        in_home = _inside(real, _home())
    except Exception:
        in_home = False
    if len(parts) == 2 and not in_home:
        return "ce dossier est à la racine d'un disque, hors de ton dossier utilisateur : ce peut être un dossier de logiciel ou de données importantes"
    return None


_SKIP_ENV = [False]             # auto-test seulement : le dossier temporaire de Windows est sous AppData, normalement refusé


def refusal_reason(folder, ctx=None):
    """Raison pour laquelle on ne range PAS ce dossier, ou None."""
    try:
        real = Path(_norm(folder))
    except (OSError, ValueError):
        return "chemin invalide"
    if not real.is_dir():
        return "dossier introuvable"
    if real.parent == real:
        return "racine de disque (trop large)"
    if _norm(real) == _norm(_home()):
        return "dossier utilisateur entier (trop large : cite Téléchargements, Documents…)"
    top = _root_child_name(real)
    if top and top.lower() in _WIN_ROOT_NAMES and not _inside(real, _home()):
        return "dossier lié à Windows ou aux logiciels : je ne le touche jamais"
    if os.name == "nt" and not _SKIP_ENV[0]:
        for var in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "ProgramData", "APPDATA", "LOCALAPPDATA"):
            v = os.environ.get(var)
            if v and (_inside(real, v) or _norm(real) == _norm(v)):
                return "dossier système ou de logiciels"
    root = getattr(ctx, "root", None) if ctx is not None else None
    if root and (_inside(real, root) or _inside(root, real)):
        return "dossier de Jarvis lui-même"
    ok = False
    for r in _allowed_roots(ctx):
        if _norm(real) == _norm(r):
            ok = ok or (Path(_norm(r)).parent != Path(_norm(r)))          # un dossier autorisé lui-même, sauf racine de disque
        elif _inside(real, r):
            ok = True
    if not ok:
        return "hors des dossiers autorisés (ton dossier utilisateur et ceux de l'Assistant Windows)"
    return None


_R_NAMED = re.compile(r"\bdossier ((?!(?:de|du|des|d|mes|mon|ma|le|la|les|l)\b)[a-z0-9]+(?: [a-z0-9]+)?) (?:qui est |qui se trouve |situe |se trouvant )?(?:sur|dans) (?:mon |ma |le |la |l )?(?:bureau|desktop|documents|telechargements|downloads|images|photos|videos|musique)\b")


def _named_subfolder(f):
    """« le dossier Factures qui est sur mon bureau » : cherche CE sous-dossier. (chemin, None) s'il existe, (None, nom) s'il est cité mais introuvable, (None, None) sinon."""
    bases = known_folders()
    best = None
    for key in ("bureau", "documents", "telechargements", "images", "videos", "musique"):
        if key not in bases:
            continue
        try:
            entries = [e for e in os.scandir(bases[key]) if e.is_dir()][:300]
        except OSError:
            continue
        for e in entries:
            name = _fold(e.name)
            squeezed = name.replace(" ", "")
            if len(name) >= 4 and name not in _ALIAS and (re.search(r"\b" + re.escape(name) + r"\b", f) or (" " in name and len(squeezed) >= 7 and squeezed in f.replace(" ", ""))):
                if best is None or len(name) > best[0]:
                    best = (len(name), Path(e.path))
    if best:
        return best[1], None
    m = _R_NAMED.search(f)
    if m and m.group(1) not in _ALIAS and not any(w in _ALIAS for w in m.group(1).split()):
        return None, m.group(1)
    return None, None


def resolve_folder(message):
    """Dossier cité dans la phrase : chemin complet (« D:\\Mes photos ») ou nom usuel (Téléchargements, Bureau…). None si aucun."""
    m = re.search(r'["«“]?([A-Za-z]:\\[^"»”<>|?*\n]+?)["»”]?(?=\s+(?:par|en|selon|pour|svp|stp|s il)\b|[.!?]?\s*$)', str(message))
    if m:
        return Path(m.group(1).strip().rstrip("."))
    f = _fold(message)
    if re.search(r"\bdemo", f) or re.search(r"\bdossier (?:de )?rangement\b", f):
        return known_folders().get("demo")
    sub, _missing = _named_subfolder(f)
    if sub is not None:
        return sub
    words = f.split()
    hits = [(i, _ALIAS[w]) for i, w in enumerate(words) if w in _ALIAS]
    if not hits:
        return None
    # « les photos du dossier Téléchargements » : « les photos » dit CE QU'ON TOUCHE, pas OÙ : on préfère le nom de dossier cité sans article
    plain = [h for h in hits if not (h[0] > 0 and words[h[0] - 1] in ("les", "mes", "des", "ces", "tes"))]
    return known_folders().get((plain or hits)[0][1])


def _category(name):
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    return _EXT_CAT.get(ext, OTHER)


def _exif_time(path):
    """Date de prise de vue d'un JPEG (EXIF DateTimeOriginal, sinon DateTime), lue sans bibliothèque externe. None si absente ou illisible."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(131072)
        if head[:2] != b"\xff\xd8":
            return None
        i = 2
        while i + 4 < len(head) and head[i] == 0xFF:
            marker, size = head[i + 1], int.from_bytes(head[i + 2:i + 4], "big")
            if marker == 0xE1 and head[i + 4:i + 10] == b"Exif\x00\x00":
                tiff = head[i + 10:i + 2 + size]
                big = tiff[:2] == b"MM"
                rd = lambda off, n: int.from_bytes(tiff[off:off + n], "big" if big else "little")
                found = {}
                def read_ifd(off, depth=0):
                    if off + 2 > len(tiff) or depth > 2:
                        return
                    for k in range(rd(off, 2)):
                        e = off + 2 + k * 12
                        tag, typ, cnt, val = rd(e, 2), rd(e + 2, 2), rd(e + 4, 4), rd(e + 8, 4)
                        if tag == 0x8769:
                            read_ifd(val, depth + 1)
                        elif tag in (0x9003, 0x0132) and typ == 2 and cnt >= 19:
                            found[tag] = tiff[val:val + 19].decode("ascii", "ignore")
                read_ifd(rd(4, 4))
                raw = found.get(0x9003) or found.get(0x0132)
                if raw:
                    return time.mktime(datetime.datetime.strptime(raw, "%Y:%m:%d %H:%M:%S").timetuple())
                return None
            i += 2 + size
    except (OSError, ValueError, OverflowError, IndexError):
        return None
    return None


def _dest_dir(name, mtime, mode, path=None):
    if mode == "exif":
        return datetime.datetime.fromtimestamp(_exif_time(path) or mtime if path else mtime).strftime("%Y-%m")
    if mode == "date" or mode == "mois":
        return datetime.datetime.fromtimestamp(mtime).strftime("%Y-%m")
    if mode == "annee":
        return datetime.datetime.fromtimestamp(mtime).strftime("%Y")
    if mode == "extension":
        ext = name.rsplit(".", 1)[-1].upper() if "." in name else ""
        return ext if ext and len(ext) <= 8 else "Sans extension"
    return _category(name)


def _hidden(path):
    try:
        return bool(os.stat(path).st_file_attributes & 0x6)          # caché ou système (Windows)
    except (AttributeError, OSError):
        return False


def build_plan(folder, mode="type", ctx=None, now=None):
    """Plan de rangement (rien n'est déplacé). Lève ValueError avec la raison si le dossier est refusé."""
    why = refusal_reason(folder, ctx)
    if why:
        raise ValueError("Je ne range pas « %s » : %s." % (Path(folder).name or folder, why))
    now = now if now is not None else time.time()
    folder = Path(_norm(folder))
    moves, skipped = [], {}
    def skip(reason):
        skipped[reason] = skipped.get(reason, 0) + 1
    try:
        entries = sorted(folder.iterdir(), key=lambda p: p.name.lower())
    except OSError as exc:
        raise ValueError("Je ne peux pas lire ce dossier : %s" % exc)
    for p in entries:
        try:
            if p.is_symlink():
                skip("liens"); continue
            if p.is_dir():
                continue                                              # les sous-dossiers ne sont jamais touchés (et pas comptés)
            ext = p.name.rsplit(".", 1)[-1].lower() if "." in p.name else ""
            if p.name.lower() in SKIP_NAMES or ext in SKIP_EXT:
                skip("raccourcis, téléchargements en cours ou fichiers techniques"); continue
            if _hidden(p):
                skip("cachés ou système"); continue
            st = p.stat()
            if now - st.st_mtime < RECENT_SECONDS:
                skip("modifiés depuis moins de 30 s (peut-être en cours d'utilisation)"); continue
            dest = _dest_dir(p.name, st.st_mtime, mode, p)
            moves.append({"src": str(p), "dir": dest, "name": p.name, "size": st.st_size})
        except OSError:
            skip("illisibles")
    if len(moves) > MAX_FILES:
        skip("au-delà de %d fichiers (relance le rangement après celui-ci)" % MAX_FILES)
        moves = moves[:MAX_FILES]
    dirs = {}
    for m in moves:
        dirs[m["dir"]] = dirs.get(m["dir"], 0) + 1
    return {"id": uuid.uuid4().hex[:8], "folder": str(folder), "mode": mode, "moves": moves, "skipped": skipped, "dirs": dirs, "t": time.time(),
            "strong": sensitive_reason(folder)}


def _rename_to(p, st, op, index, width):
    """Nouveau nom d'un fichier pour l'opération demandée (op = date | numero | minuscules | tirets)."""
    stem, dot, ext = p.name.rpartition(".")
    if not dot:
        stem, ext = p.name, ""
    suffix = ("." + ext) if ext else ""
    if op == "date":
        when = _exif_time(p) or st.st_mtime
        day = datetime.datetime.fromtimestamp(when).strftime("%Y-%m-%d")
        return p.name if re.match(r"^\d{4}-\d{2}-\d{2}[ _-]", p.name) else "%s_%s" % (day, p.name)
    if op == "numero":
        return "%s %0*d%s" % (p.parent.name or "Fichier", width, index, suffix)
    if op == "minuscules":
        return p.name.lower()
    if op == "tirets":
        return re.sub(r" +", "_", p.name)
    return p.name


_IMG_EXT = {"jpg", "jpeg", "png", "gif", "bmp", "webp", "tif", "tiff", "heic", "heif"}


def build_rename_plan(folder, op="date", ctx=None, now=None, only_images=False):
    """Plan de RENOMMAGE par lot (rien n'est renommé). Même moteur que le rangement : plan, « oui », vérification, annulation ; jamais d'écrasement."""
    why = refusal_reason(folder, ctx)
    if why:
        raise ValueError("Je ne renomme pas « %s » : %s." % (Path(folder).name or folder, why))
    if op not in ("date", "numero", "minuscules", "tirets"):
        raise ValueError("Je ne sais pas faire ce renommage. Je sais : ajouter la date, numéroter, mettre en minuscules, remplacer les espaces.")
    now = now if now is not None else time.time()
    folder = Path(_norm(folder))
    try:
        entries = sorted((e for e in folder.iterdir()), key=lambda e: e.name.lower())
    except OSError as exc:
        raise ValueError("Je ne peux pas lire ce dossier : %s" % exc)
    files, skipped = [], {}
    def skip(reason):
        skipped[reason] = skipped.get(reason, 0) + 1
    for e in entries:
        try:
            if e.is_symlink():
                skip("liens"); continue
            if e.is_dir():
                continue
            ext = e.name.rsplit(".", 1)[-1].lower() if "." in e.name else ""
            if e.name.lower() in SKIP_NAMES or ext in SKIP_EXT:
                skip("raccourcis, téléchargements en cours ou fichiers techniques"); continue
            if only_images and ext not in _IMG_EXT:
                skip("autres que des images"); continue
            if _hidden(e):
                skip("cachés ou système"); continue
            st = e.stat()
            if now - st.st_mtime < RECENT_SECONDS:
                skip("modifiés depuis moins de 30 s"); continue
            files.append((e, st))
        except OSError:
            skip("illisibles")
    width = max(2, len(str(len(files))))
    taken = {e.name.lower() for e, _ in files}
    moves = []
    for i, (e, st) in enumerate(files, 1):
        new = _rename_to(e, st, op, i, width)
        if new == e.name:
            skip("déjà au bon nom"); continue
        tgt = folder / new
        if tgt.exists() and not (tgt.samefile(e)):
            skip("dont le nouveau nom existe déjà (jamais d'écrasement)"); continue
        moves.append({"src": str(e), "dir": "", "name": e.name, "new": new, "size": st.st_size})
    if len(moves) > MAX_FILES:
        skip("au-delà de %d fichiers" % MAX_FILES)
        moves = moves[:MAX_FILES]
    return {"id": uuid.uuid4().hex[:8], "kind": "rename", "folder": str(folder), "mode": "ren_" + op, "moves": moves, "skipped": skipped, "dirs": {}, "t": time.time(),
            "strong": sensitive_reason(folder)}


def describe_plan(plan):
    if plan.get("kind") == "rename":
        name = Path(plan["folder"]).name or plan["folder"]
        n = len(plan["moves"])
        extra = (" (laissés tels quels : " + ", ".join("%d %s" % (v, k) for k, v in plan["skipped"].items()) + ")") if plan["skipped"] else ""
        if not n:
            return "Dans « %s », aucun fichier à renommer%s. Rien à faire." % (name, extra)
        lines = ["Plan de renommage du dossier « %s » (%s). RIEN n'est encore renommé :" % (name, MODES.get(plan["mode"], plan["mode"]))]
        for m in plan["moves"][:6]:
            lines.append("• %s → %s" % (m["name"], m["new"]))
        if n > 6:
            lines.append("• … et %d autres" % (n - 6))
        if extra:
            lines.append("Laissés tels quels : " + extra.strip(" ()").replace("laissés tels quels : ", "") + ".")
        lines.append("Total : %d fichier%s à renommer. Rien n'est supprimé ni écrasé, les contenus ne changent pas, et tu pourras tout annuler (« annule le renommage »)." % (n, "" if n == 1 else "s"))
        if plan.get("strong"):
            lines.insert(1, "⚠ ATTENTION : %s. Dossier exact : %s" % (plan["strong"], plan["folder"]))
            lines.append("Pour confirmer, réponds exactement « oui je confirme » (un simple « oui » ne suffit pas), ou « non ».")
        else:
            lines.append("Tu confirmes ? (oui / non)")
        return "\n".join(lines)
    return _describe_move_plan(plan)


def _describe_move_plan(plan):
    name = Path(plan["folder"]).name or plan["folder"]
    n = len(plan["moves"])
    if not n:
        extra = (" (ignorés : " + ", ".join("%d %s" % (v, k) for k, v in plan["skipped"].items()) + ")") if plan["skipped"] else ""
        return "Dans « %s », je n'ai aucun fichier à ranger%s. Rien à faire." % (name, extra)
    lines = ["Plan de rangement du dossier « %s » (%s). RIEN n'est encore déplacé :" % (name, MODES.get(plan["mode"], plan["mode"]))]
    for d, c in sorted(plan["dirs"].items(), key=lambda kv: (-kv[1], kv[0]))[:12]:
        lines.append("• %d fichier%s → %s\\" % (c, "" if c == 1 else "s", d))
    if len(plan["dirs"]) > 12:
        lines.append("• … et %d autres dossiers" % (len(plan["dirs"]) - 12))
    ex = plan["moves"][:3]
    lines.append("Exemples : " + " ; ".join("%s → %s\\" % (m["name"], m["dir"]) for m in ex) + (" …" if n > 3 else ""))
    if plan["skipped"]:
        lines.append("Laissés en place : " + ", ".join("%d %s" % (v, k) for k, v in plan["skipped"].items()) + ".")
    lines.append("Total : %d fichier%s à déplacer. Rien n'est supprimé ni écrasé, les sous-dossiers ne sont pas touchés, et tu pourras tout annuler." % (n, "" if n == 1 else "s"))
    if plan.get("strong"):
        lines.insert(1, "⚠ ATTENTION : %s. Dossier exact : %s" % (plan["strong"], plan["folder"]))
        lines.append("Pour confirmer, réponds exactement « oui je confirme » (un simple « oui » ne suffit pas), ou « non ».")
    else:
        lines.append("Tu confirmes ? (oui / non)")
    return "\n".join(lines)


def _unique(dest_dir, name):
    cand = Path(dest_dir) / name
    if not cand.exists():
        return cand
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    i = 2
    while True:
        cand = Path(dest_dir) / ("%s (%d)%s" % (stem, i, ("." + ext) if ext else ""))
        if not cand.exists():
            return cand
        i += 1


def execute_plan(plan, ctx=None):
    """Exécute le plan. Chaque déplacement est VÉRIFIÉ (arrivé, même taille, absent de l'ancienne place). Renvoie le bilan et enregistre de quoi annuler."""
    folder = Path(plan["folder"])
    done, failed, created = [], [], []
    stopped = False
    with _LOCK:
        _RUNNING[0] = True
        _STOP.clear()
        try:
            for m in plan["moves"]:
                if _STOP.is_set() or _ctx_stopped(ctx):
                    stopped = True
                    break
                src = Path(m["src"])
                try:
                    if not src.is_file():
                        failed.append((m["name"], "le fichier n'est plus là")); continue
                    if src.stat().st_size != m["size"]:
                        failed.append((m["name"], "le fichier a changé depuis le plan")); continue
                    ddir = folder / m["dir"]
                    if not ddir.exists():
                        ddir.mkdir(parents=True)
                        created.append(str(ddir))
                    new = m.get("new") or m["name"]
                    if new != m["name"] and new.lower() == m["name"].lower():
                        # changement de casse seul (Windows ne distingue pas Photo.JPG de photo.jpg) : passage par un nom provisoire
                        dst = ddir / new
                        if dst.exists() and not dst.samefile(src):
                            failed.append((m["name"], "le nouveau nom existe déjà : rien écrasé")); continue
                        tmp = src.with_name(m["name"] + ".jarvis-tmp")
                        shutil.move(str(src), str(tmp))
                        shutil.move(str(tmp), str(dst))
                        names = set(os.listdir(ddir))
                        if new in names and m["name"] not in names and dst.stat().st_size == m["size"]:
                            done.append({"src": str(src), "dst": str(dst), "size": m["size"]})
                        else:
                            failed.append((m["name"], "renommage non confirmé"))
                        continue
                    dst = _unique(ddir, new)
                    shutil.move(str(src), str(dst))
                    if dst.is_file() and dst.stat().st_size == m["size"] and not src.exists():
                        done.append({"src": str(src), "dst": str(dst), "size": m["size"]})
                    else:
                        failed.append((m["name"], "déplacement non confirmé à l'arrivée"))
                except OSError as exc:
                    failed.append((m["name"], str(exc)[:80]))
        finally:
            _RUNNING[0] = False
    result = {"kind": plan.get("kind", "move"), "id": plan["id"], "folder": str(folder), "mode": plan["mode"], "moves": done, "created": created, "failed": failed, "stopped": stopped,
              "total": len(plan["moves"]), "t": time.time(), "undone": False}
    undo = _read_json(_base() / "undo.json", [])
    if not isinstance(undo, list):
        undo = []
    if done or created:
        undo.append({k: result[k] for k in ("kind", "id", "folder", "mode", "moves", "created", "t", "undone")})
        _write_json(_base() / "undo.json", undo[-UNDO_KEEP:])
    journal("renommage" if plan.get("kind") == "rename" else "rangement", dossier=str(folder), mode=plan["mode"], prevus=len(plan["moves"]), deplaces=len(done), verifies=len(done), echecs=len(failed), stop=stopped, id=plan["id"])
    return result


def describe_result(res):
    name = Path(res["folder"]).name or res["folder"]
    n, f = len(res["moves"]), len(res["failed"])
    if res["stopped"]:
        head = "⛔ Arrêt demandé : %d fichier%s déplacé%s et vérifié%s avant l'arrêt, %d resté%s en place." % (n, "" if n <= 1 else "s", "" if n <= 1 else "s", "" if n <= 1 else "s", res["total"] - n - f, "" if res["total"] - n - f <= 1 else "s")
    elif n and not f:
        head = ("✔ %d fichier%s renommé%s dans « %s », chacun vérifié (nouveau nom présent, ancien nom disparu)." if res.get("kind") == "rename" else
                "✔ %d fichier%s déplacé%s dans « %s », chacun vérifié (arrivé et plus à l'ancienne place).") % (n, "" if n == 1 else "s", "" if n == 1 else "s", name)
    elif n:
        head = "⚠ %d fichier%s déplacé%s et vérifié%s dans « %s », %d en échec." % (n, "" if n == 1 else "s", "" if n == 1 else "s", "" if n == 1 else "s", name, f)
    else:
        head = "✘ Aucun fichier n'a été déplacé (%d en échec)." % f
    lines = [head]
    for nm, why in res["failed"][:5]:
        lines.append("• %s : %s" % (nm, why))
    if f > 5:
        lines.append("• … et %d autres échecs" % (f - 5))
    if n:
        lines.append("Dis « annule le renommage » pour remettre les anciens noms." if res.get("kind") == "rename" else "Dis « annule le dernier rangement de fichiers » pour tout remettre à sa place.")
    return "\n".join(lines)


def _note_undo(ctx, cid, label):
    """Dépose le rangement dans la pile d'annulations de la conversation (cœur 8.64) : « annule le dernier ordre » le remet à sa place."""
    fn = getattr(ctx, "note_undo", None)
    if not callable(fn) or cid is None:
        return
    try:
        fn(cid, label, lambda: (True, undo_last(ctx)), "rangement")
    except Exception:
        pass


def _undoable():
    undo = _read_json(_base() / "undo.json", [])
    return isinstance(undo, list) and any(isinstance(r, dict) and not r.get("undone") for r in undo)


def undo_last(ctx=None):
    """Annule le dernier rangement non encore annulé. Chaque fichier est remis puis vérifié."""
    undo = _read_json(_base() / "undo.json", [])
    rec = next((r for r in reversed(undo) if isinstance(r, dict) and not r.get("undone")), None) if isinstance(undo, list) else None
    if rec is None:
        return "Je n'ai aucun rangement de fichiers à annuler."
    back, lost = 0, []
    with _LOCK:
        _RUNNING[0] = True
        _STOP.clear()
        try:
            for mv in reversed(rec["moves"]):
                src, dst = Path(mv["src"]), Path(mv["dst"])
                try:
                    if not dst.is_file():
                        lost.append((dst.name, "introuvable à l'arrivée (déplacé ou supprimé depuis)")); continue
                    if dst.stat().st_size != mv["size"]:
                        lost.append((dst.name, "modifié depuis le rangement : laissé en place")); continue
                    if src.name != dst.name and src.name.lower() == dst.name.lower() and src.parent == dst.parent:
                        tmp = dst.with_name(dst.name + ".jarvis-tmp")
                        shutil.move(str(dst), str(tmp))
                        shutil.move(str(tmp), str(src))
                        names = set(os.listdir(src.parent))
                        if src.name in names and dst.name not in names:
                            back += 1
                        else:
                            lost.append((dst.name, "retour non confirmé"))
                        continue
                    target = src if not src.exists() else _unique(src.parent, src.name)
                    src.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(dst), str(target))
                    if target.is_file() and not dst.exists():
                        back += 1
                    else:
                        lost.append((dst.name, "retour non confirmé"))
                except OSError as exc:
                    lost.append((dst.name, str(exc)[:80]))
            removed = 0
            for d in rec.get("created", []):
                try:
                    Path(d).rmdir()                               # seulement si vide : jamais de suppression de contenu
                    removed += 1
                except OSError:
                    pass
        finally:
            _RUNNING[0] = False
    if not lost:
        rec["undone"] = True
    else:
        rec["moves"] = [mv for mv in rec["moves"] if Path(mv["dst"]).is_file()]        # ce qui reste à remettre
    for i, r in enumerate(undo):
        if isinstance(r, dict) and r.get("id") == rec["id"]:
            undo[i] = rec
    _write_json(_base() / "undo.json", undo)
    journal("annulation", dossier=rec["folder"], deplaces=back, verifies=back, echecs=len(lost), id=rec["id"])
    name = Path(rec["folder"]).name or rec["folder"]
    out = ["%s %d fichier%s remis à sa place dans « %s », chacun vérifié%s." % ("✔" if not lost else "⚠", back, "" if back == 1 else "s", name, "" if not lost else " ; %d n'ont pas pu l'être" % len(lost))]
    if removed:
        out.append("%d dossier%s vide%s supprimé%s (créé%s par le rangement)." % (removed, "" if removed == 1 else "s", "" if removed == 1 else "s", "" if removed == 1 else "s", "" if removed == 1 else "s"))
    for nm, why in lost[:5]:
        out.append("• %s : %s" % (nm, why))
    return "\n".join(out)


def _ctx_stopped(ctx):
    try:
        return bool(ctx is not None and ctx.garde_stopped())
    except Exception:
        return False


def emergency_stop():
    running = _RUNNING[0]
    _STOP.set()
    _PENDING.clear()
    return ["rangement de fichiers"] if running else []


def busy():
    return _RUNNING[0]


# ---------------------------------------------------------------- chat
_YES = {"oui", "ouais", "ok", "okay", "d accord", "dac", "confirme", "confirmer", "go", "vas y", "yes", "oui vas y", "oui range", "oui confirme", "ok vas y", "allez", "parfait"}
_NO = {"non", "annule", "annuler", "stop", "laisse tomber", "non merci", "finalement non", "nan"}
_STRONG_YES = {"oui je confirme", "oui confirme", "oui je confirme le rangement"}
_R_RANGER = re.compile(r"\b(?:range|rangez|ranger|trie|triez|trier|classe|classez|classer|organise|organisez|organiser)\b")
_R_MAIL = re.compile(r"\b(?:mails?|courriels?|e mails?|boite|boites|gmail|outlook|messagerie|expediteurs?|newsletters?|spams?|pubs?)\b")
_R_UNDO = re.compile(r"\b(?:annule|annuler|defais|defaire|remets|remettre)\b.*\b(?:dernier rangement|rangement)\b.*\b(?:fichiers?|dossier)\b|\bannule le dernier rangement de (?:mes )?(?:fichiers|dossier)")
_R_UNDO2 = re.compile(r"^(?:peux tu |tu peux |pouvez vous |s il te plait )?(?:annule|annuler|defais|defaire|remets|remettre|revenir|reviens)\b.{0,40}\b(?:tri|rangement|renommage)\b")      # 0.3.1 : plus de « commande / action / tout / ça / dernière » : l'annulation générale est celle du cœur (dernier ordre de la conversation)
_R_JOURNAL = re.compile(r"\b(?:journal|historique) (?:des|de mes) fichiers\b|\bqu as tu fait (?:sur|dans) mes fichiers\b")


def on_message(conversation_id):
    _MSGNO[conversation_id] = _MSGNO.get(conversation_id, 0) + 1


def init(ctx):
    _CTX[0] = ctx


_R_RENAME = re.compile(r"\b(?:renomme|renommez|renommer|numerote|numeroter)\b|\b(?:ajoute|mets|mettre|ajouter) la date\b|\b(?:mets|mettre|passe|passer|convertis)\b.{0,40}\bminuscules?\b|\b(?:remplace|remplacer|enleve|supprime) les espaces\b")
_R_HABITUEL = re.compile(r"\bcomme d habitude\b|\b(?:mon )?rangement habituel\b")
_R_RETIENS = re.compile(r"\bretiens\b.{0,50}\brangement\b|\brangement\b.{0,40}\b(?:comme )?(?:mon )?habituel\b.{0,20}\b(?:retiens|enregistre|memorise)\b|\b(?:enregistre|memorise)\b.{0,30}\brangement\b.{0,30}\bhabituel\b")


def _rename_op(f):
    if re.search(r"\bnumero|\bnumerot", f):
        return "numero"
    if re.search(r"\bminuscules?\b", f):
        return "minuscules"
    if re.search(r"\b(?:espaces?|tirets?|underscores?)\b", f):
        return "tirets"
    if re.search(r"\bdate\b", f):
        return "date"
    return ""


def _habituel_path():
    return _base() / "habituel.json"


def _habituel_save(folder, mode):
    data = _read_json(_habituel_path(), {})
    if not isinstance(data, dict):
        data = {}
    data[str(Path(folder)).lower()] = {"folder": str(folder), "mode": mode, "t": time.time()}
    _write_json(_habituel_path(), data)


def _habituel_for(folder):
    data = _read_json(_habituel_path(), {})
    return data.get(str(Path(folder)).lower()) if isinstance(data, dict) else None


def _mode_of(f):
    if re.search(r"\bprise de vue\b|\bexif\b|\bpar date de prise\b", f):
        return "exif"
    if re.search(r"\bpar (?:annee|an)\b", f):
        return "annee"
    if re.search(r"\bpar (?:mois|date)\b", f):
        return "mois"
    if re.search(r"\bpar extension\b|\bpar format\b", f):
        return "extension"
    return "type"


def _propose(cid, plan, ctx):
    text = describe_plan(plan)
    if plan["moves"]:
        _PENDING[cid] = {"t": time.time(), "no": _MSGNO.get(cid, 0), "plan": plan, "text": text}
    else:
        _PENDING.pop(cid, None)
    return text


def _confirm(ctx, cid, message):
    pend = _PENDING.get(cid)
    if not pend:
        return None
    f = _fold(message)
    words = f.split()
    yes_like = bool(re.match(r"^(?:oui|ouais|ok|okay|d accord|vas y|allez|go|confirme|c est bon|parfait|tout a fait|bien sur)\b", f)) and len(words) <= 7 and not re.search(r"\b(?:non|pas|annule|annuler|stop|attends?)\b", f)
    strong_like = yes_like and bool(re.search(r"\bconfirme", f))
    yes, no = (f in _YES or f in _STRONG_YES or yes_like), f in _NO
    expired = time.time() - pend["t"] > PENDING_TTL
    if expired or _MSGNO.get(cid, 0) != pend["no"] + 1:
        if yes:
            if expired:
                _PENDING.pop(cid, None)
                return "Ma proposition de rangement n'est plus valable (trop ancienne) : je n'ai RIEN déplacé. Redis ta demande et je te la reproposerai."
            pend["no"] = _MSGNO.get(cid, 0); pend["t"] = time.time()
            return "Tu as écrit autre chose entre ma proposition et ton « oui » : par sécurité je n'ai RIEN déplacé. Je te remets le plan :\n" + pend["text"]
        if expired:
            _PENDING.pop(cid, None)
        return None
    if yes and pend["plan"].get("strong") and f not in _STRONG_YES and not strong_like:
        pend["no"] = _MSGNO.get(cid, 0)
        return "Ce dossier est sensible (%s). Pour le ranger, réponds exactement « oui je confirme » ; sinon « non »." % pend["plan"]["strong"]
    if yes:
        _PENDING.pop(cid, None)
        # le contenu du dossier a pu changer depuis le plan : execute_plan revérifie chaque fichier (présence et taille)
        res = execute_plan(pend["plan"], ctx)
        if res.get("moves") or res.get("created"):
            _note_undo(ctx, cid, "%s de fichiers dans « %s »" % ("renommage" if res.get("kind") == "rename" else "rangement", Path(res["folder"]).name or res["folder"]))
        return describe_result(res)
    if no:
        _PENDING.pop(cid, None)
        return "C'est noté : je ne déplace rien."
    return None                                               # autre message : le plan reste en attente 5 min ; un « oui » tardif sera expliqué, jamais exécuté


def _journal_text(n=8):
    rows = read_journal(n)
    if not rows:
        return "Je n'ai encore rien fait sur tes fichiers."
    out = ["Mes dernières actions sur tes fichiers (du plus récent au plus ancien) :"]
    for r in reversed(rows):
        name = Path(str(r.get("dossier", ""))).name or r.get("dossier", "")
        if r.get("action") == "annulation":
            out.append("• %s — annulation dans « %s » : %s remis en place (vérifiés), %s échec(s)" % (r["t"].replace("T", " "), name, r.get("verifies", 0), r.get("echecs", 0)))
        else:
            out.append("• %s — rangement « %s » (%s) : %s/%s déplacés et vérifiés, %s échec(s)%s" % (r["t"].replace("T", " "), name, MODES.get(r.get("mode"), r.get("mode")), r.get("verifies", 0), r.get("prevus", 0), r.get("echecs", 0), ", arrêté" if r.get("stop") else ""))
    return "\n".join(out)


def chat(ctx, conversation_id, message):
    _CTX[0] = ctx
    cid = conversation_id
    reply = _confirm(ctx, cid, message)
    if reply is not None:
        return reply
    f = _fold(message)
    if len(f) > 300:
        return None
    if _R_JOURNAL.search(f):
        return _journal_text()
    if _R_UNDO.search(f):
        return undo_last(ctx)
    if _R_UNDO2.search(f) and not _R_MAIL.search(f) and _undoable():
        return undo_last(ctx)
    if _R_RETIENS.search(f) and not _R_MAIL.search(f):
        last = _read_json(_base() / "undo.json", [])
        rec = next((r for r in reversed(last) if isinstance(r, dict) and r.get("kind", "move") == "move"), None) if isinstance(last, list) else None
        named = resolve_folder(message)
        if named is not None:
            folder, mode = named, _mode_of(f)
        elif rec is not None:
            folder, mode = Path(rec["folder"]), rec.get("mode", "type")
        else:
            return "Je n'ai pas encore rangé de dossier : dis-moi lequel (par exemple « retiens mon rangement habituel de Téléchargements par type »)."
        _habituel_save(folder, mode)
        return "C'est noté : ton rangement habituel de « %s » est %s. Dis « range %s comme d'habitude » : je te montrerai le plan, et rien ne bouge sans ton « oui »." % (
            Path(folder).name, MODES.get(mode, mode), Path(folder).name)
    if _R_HABITUEL.search(f) and not _R_MAIL.search(f):
        folder = resolve_folder(message)
        if folder is None:
            data = _read_json(_habituel_path(), {})
            if isinstance(data, dict) and len(data) == 1:
                folder = Path(next(iter(data.values()))["folder"])
            elif isinstance(data, dict) and data:
                return "J'ai plusieurs rangements habituels (%s) : dis lequel, par exemple « range Téléchargements comme d'habitude »." % ", ".join(sorted(Path(v["folder"]).name for v in data.values()))
            else:
                return "Je n'ai pas encore de rangement habituel. Range un dossier une première fois, puis dis « retiens ce rangement comme habituel »."
        habit = _habituel_for(folder)
        if not habit:
            return "Je n'ai pas de rangement habituel pour « %s ». Range-le une première fois, puis dis « retiens ce rangement comme habituel »." % (Path(folder).name or folder)
        try:
            plan = build_plan(folder, habit.get("mode", "type"), ctx)
        except ValueError as exc:
            return str(exc)
        return "(Ton rangement habituel : %s.)\n" % MODES.get(habit.get("mode", "type"), habit.get("mode")) + _propose(cid, plan, ctx)
    if _R_RENAME.search(f) and not _R_MAIL.search(f):
        op = _rename_op(f)
        folder = resolve_folder(message)
        if not op:
            return "Je sais renommer par lot : « ajoute la date au début des noms », « numérote les fichiers », « mets les noms en minuscules » ou « remplace les espaces par des tirets bas ». Dis-moi lequel, et pour quel dossier."
        if folder is None:
            return "Dans quel dossier ? Par exemple « renomme les fichiers du dossier démo avec la date » (ou donne le chemin complet)."
        try:
            plan = build_rename_plan(folder, op, ctx, only_images=bool(re.search(r"\b(?:les|mes) (?:photos|images)\b", f)))
        except ValueError as exc:
            try:
                ctx.garde_log("fichiers_refus", str(folder), 2, str(exc)[:110])
            except Exception:
                pass
            return str(exc)
        return _propose(cid, plan, ctx)
    if _R_MAIL.search(f) or not _R_RANGER.search(f):
        return None
    folder = resolve_folder(message)
    if folder is None:
        return None
    missing = _named_subfolder(f)[1]
    if missing and not re.search(r"\bdemo|\bdossier (?:de )?rangement\b", f):
        return "Je ne trouve pas de dossier « %s » à cet endroit. Je n'ai rien touché : redis-moi son nom exact ou son chemin." % missing
    try:
        plan = build_plan(folder, _mode_of(f), ctx)
    except ValueError as exc:
        try:
            ctx.garde_log("fichiers_refus", str(folder), 2, str(exc)[:110])
        except Exception:
            pass
        return str(exc)
    return _propose(cid, plan, ctx)


# ---------------------------------------------------------------- panneau
def handle(method, sub, query, body, ctx):
    _CTX[0] = ctx
    try:
        data = json.loads(body.decode("utf-8") or "{}") if body else {}
    except (ValueError, UnicodeDecodeError):
        return 400, {"error": "Requête invalide."}, None
    try:
        if method == "GET" and sub == "/status":
            undo = _read_json(_base() / "undo.json", [])
            return 200, {"version": MODULE["version"], "running": _RUNNING[0], "dossiers": {k: str(v) for k, v in known_folders().items()},
                         "annulable": any(isinstance(r, dict) and not r.get("undone") for r in undo)}, None
        if method == "GET" and sub == "/journal":
            return 200, {"journal": read_journal(30)}, None
        if method == "POST" and sub == "/plan":
            folder = str(data.get("dossier") or "")
            key = _ALIAS.get(_fold(folder))
            path = known_folders().get(key) if key else Path(folder)
            plan = build_plan(path, str(data.get("mode") or "type") if str(data.get("mode")) in MODES else "type", ctx)
            _PENDING["panneau"] = {"t": time.time(), "no": 0, "plan": plan, "text": ""}
            return 200, {"plan_id": plan["id"], "text": describe_plan(plan), "count": len(plan["moves"])}, None
        if method == "POST" and sub == "/run":
            pend = _PENDING.get("panneau")
            if not pend or pend["plan"]["id"] != str(data.get("plan_id")) or time.time() - pend["t"] > 900:
                return 409, {"error": "Ce plan n'est plus valable : refais « Voir le plan »."}, None
            _PENDING.pop("panneau", None)
            return 200, {"text": describe_result(execute_plan(pend["plan"], ctx))}, None
        if method == "POST" and sub == "/undo":
            return 200, {"text": undo_last(ctx)}, None
        return 404, {"error": "Route inconnue."}, None
    except ValueError as exc:
        return 400, {"error": str(exc)}, None


def body_html():
    return r"""
<div style="display:grid;gap:10px">
  <div class="muted" style="font-size:13px">Jarvis range les fichiers d'un dossier : d'abord un PLAN (rien n'est déplacé), puis ta confirmation. Rien n'est supprimé ni écrasé, chaque fichier est vérifié, et tout s'annule.</div>
  <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
    <input id="fiDir" placeholder="Téléchargements, Bureau, Documents… ou un chemin complet" style="flex:1;min-width:240px">
    <select id="fiMode"><option value="type">par type</option><option value="mois">par mois</option><option value="annee">par année</option><option value="extension">par extension</option></select>
  </div>
  <div style="display:flex;gap:8px;flex-wrap:wrap">
    <button id="fiPlan" class="btn" type="button">Voir le plan</button>
    <button id="fiRun" class="btn" type="button" disabled>Confirmer et ranger</button>
    <button id="fiUndo" class="btn" type="button">Annuler le dernier rangement</button>
    <button id="fiLog" class="btn" type="button">Journal</button>
  </div>
  <pre id="fiOut" style="white-space:pre-wrap;margin:0;padding:10px;border:1px solid var(--line);border-radius:10px;min-height:120px;font-size:13px">Choisis un dossier puis « Voir le plan ».</pre>
</div>
"""


def script_js():
    return r"""
(function(){
const BASE='/api/mod/fichiers';let planId='';
const $=id=>document.getElementById(id);
function say(t){$('fiOut').textContent=t}
async function api(path,opt){const r=await fetch(BASE+path,opt);let d={};try{d=await r.json()}catch(e){}if(!r.ok)throw new Error(d.error||('Erreur '+r.status));return d}
const post=(p,b)=>api(p,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b||{})});
async function plan(){planId='';$('fiRun').disabled=true;say('Analyse…');try{const d=await post('/plan',{dossier:$('fiDir').value.trim(),mode:$('fiMode').value});say(d.text.replace('Tu confirmes ? (oui / non)','Clique sur « Confirmer et ranger » pour lancer.'));if(d.count>0){planId=d.plan_id;$('fiRun').disabled=false}}catch(e){say('Échec : '+e.message)}}
async function run(){if(!planId)return;$('fiRun').disabled=true;say('Rangement en cours…');try{const d=await post('/run',{plan_id:planId});planId='';say(d.text)}catch(e){say('Échec : '+e.message)}}
async function undo(){say('Annulation…');try{const d=await post('/undo');say(d.text)}catch(e){say('Échec : '+e.message)}}
async function log(){try{const d=await api('/journal');say(d.journal.length?d.journal.slice().reverse().map(r=>r.t.replace('T',' ')+'  '+r.action+'  '+(r.dossier||'')+'  '+(r.verifies||0)+' vérifiés, '+(r.echecs||0)+' échec(s)').join('\n'):'Rien encore.')}catch(e){say('Échec : '+e.message)}}
window.JarvisModules=window.JarvisModules||{};
window.JarvisModules.fichiers={onOpen:function(){if(!$('fiPlan').dataset.ok){$('fiPlan').dataset.ok='1';$('fiPlan').onclick=plan;$('fiRun').onclick=run;$('fiUndo').onclick=undo;$('fiLog').onclick=log}}};
})();
"""


def self_test():
    """Sans toucher à tes fichiers : un dossier temporaire, un plan, un rangement, une annulation, tout vérifié."""
    import tempfile
    tmp = Path(tempfile.mkdtemp(prefix="jarvis_fichiers_"))
    saved = (_BASE[0], _ROOTS[0], _SKIP_ENV[0])
    try:
        _BASE[0] = str(tmp / "data"); _ROOTS[0] = [str(tmp)]; _SKIP_ENV[0] = True
        work = tmp / "Dossier test"; work.mkdir()
        for nm in ("a.jpg", "b.pdf", "c.mp3", "d.xyz"):
            (work / nm).write_bytes(b"x" * 10)
            os.utime(work / nm, (time.time() - 600, time.time() - 600))
        plan = build_plan(work, "type")
        assert len(plan["moves"]) == 4 and set(plan["dirs"]) == {"Images", "Documents", "Audio", OTHER}, plan["dirs"]
        res = execute_plan(plan)
        assert len(res["moves"]) == 4 and not res["failed"] and (work / "Images" / "a.jpg").is_file() and not (work / "a.jpg").exists()
        assert "remis" in undo_last() and (work / "a.jpg").is_file() and not (work / "Images").exists()
    finally:
        _BASE[0], _ROOTS[0], _SKIP_ENV[0] = saved
        shutil.rmtree(tmp, ignore_errors=True)
