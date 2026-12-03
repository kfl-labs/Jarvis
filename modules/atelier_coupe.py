"""Atelier de coupe de Jarvis — module autonome (V1.2.0) : couper un son ou une vidéo (tous formats), en local.

Tu choisis un fichier (envoi jusqu'à 150 Mo, ou choix direct sur le disque pour les gros fichiers), tu règles le début et la fin sur
la forme d'onde (poignées jaunes, zoom, écoute), puis tu exportes : soit l'extrait sélectionné, soit le fichier SANS la sélection.
Fondu à l'entrée / à la sortie possibles. Pour une vidéo : coupe rapide (sans ré-encodage, aucune perte, coupe à l'image-clé la plus
proche) ou coupe précise (ré-encodage, à l'image près). Tout est fait par ffmpeg sur ce PC ; Jarvis ne lance jamais de shell.
Le fichier d'origine n'est jamais modifié ni déplacé. Les résultats sont rangés dans <dossier de données>\\SauvegardeMultimedia\\coupes
et ne sont jamais effacés automatiquement. Contrat avec Jarvis : voir le commentaire « MODULES » de jarvis_chat.py.

V1.2.0 — chaque outil peut ne traiter que la SÉLECTION (au lieu de tout le fichier) ; normalisation avec LISSAGE des écarts de volume (aucun / doux / fort).
V1.1.0 — OUTILS : extraire l'audio d'une vidéo / convertir (mp4 vers mp3…), couper les silences (détection, aperçu chiffré, coupe), normaliser le volume
(EBU R128, deux passes). Chaque résultat est RELU : durée du fichier produit, volume mesuré avant et après. Le fichier d'origine n'est jamais touché.
"""
from datetime import datetime
from email import policy
from email.parser import BytesParser
from pathlib import Path
import array
import json
import os
import re
import shutil
import string
import subprocess
import sys
import tempfile
import threading
import unicodedata
import time
import uuid

MODULE = {"id": "atelier_coupe", "name": "Atelier de coupe", "icon": "✂", "version": "1.3.0",
          "title": "Atelier de coupe — couper un son ou une vidéo", "max_body": 150 * 1024 * 1024 + 65536}
# V8.80 — règle fondamentale 11 (licence commerciale) : ce que ce module utilise et ce que la licence en autorise. Cette déclaration est lue par le cœur de Jarvis (jarvis_chat.py, « RÈGLE FONDAMENTALE 11 ») : badge à côté du titre, case, chat, /api/licences.
MODULE["licence"] = {"composants": [],
                    "note": "Aucun modèle d'IA : la coupe et la conversion sont faites par ffmpeg. Les droits des fichiers que tu traites restent à respecter."}

MAX_UPLOAD_BYTES = 150 * 1024 * 1024
MAX_LISTEN_BYTES = 100 * 1024 * 1024          # au-delà, le résultat s'ouvre dans le lecteur de Windows plutôt que dans la page

try:                                    # réglages personnels (jarvis_config.py, à la racine du projet)
    import jarvis_config as _CFG
except Exception:                       # module chargé hors du projet : valeurs par défaut sûres
    _CFG = None


def _data_dir(name):
    return _CFG.data_dir(name) if _CFG else Path(__file__).resolve().parent.parent / "data" / name


COUPE_ROOT = _data_dir("SauvegardeMultimedia")
COUPE_OUT = COUPE_ROOT / "coupes"            # permanent : jamais effacé par Jarvis
COUPE_TEMP = COUPE_ROOT / "temp"             # fichier envoyé, forme d'onde, aperçu : effacé à la fermeture de Jarvis

AUDIO_EXT = {".mp3", ".wav", ".flac", ".ogg", ".oga", ".m4a", ".aac", ".wma", ".opus", ".aiff", ".aif", ".amr", ".mka", ".ac3"}
VIDEO_EXT = {".mp4", ".mkv", ".avi", ".mov", ".wmv", ".webm", ".flv", ".m4v", ".mpg", ".mpeg", ".ts", ".mts", ".m2ts", ".3gp", ".ogv", ".vob"}
MEDIA_EXT = AUDIO_EXT | VIDEO_EXT
WAVE_RATE = 2000                              # forme d'onde : mono 2 kHz, 16 bits (assez pour voir le volume, léger pour zoomer)
MIN_SELECTION = 0.05
JOIN_CROSSFADE = 0.02                         # 20 ms de fondu enchaîné à la jointure (coupe « sans la sélection », son seul) : évite le claquement
EXPORT_TIMEOUT = 4 * 3600
_CTX = [None]
_LOCK = threading.RLock()
_SESSION = [None]
_JOBS = {}
_PROCS = []
_ENCODERS = {}

# format -> (extension, options ffmpeg)
AUDIO_FORMATS = {
    "mp3": (".mp3", ["-c:a", "libmp3lame", "-b:a", "192k"]),
    "wav": (".wav", ["-c:a", "pcm_s16le"]),
    "flac": (".flac", ["-c:a", "flac"]),
    "ogg": (".ogg", ["-c:a", "libvorbis", "-q:a", "5"]),
    "m4a": (".m4a", ["-c:a", "aac", "-b:a", "192k"]),
}
_ORIG_FORMAT = {".mp3": "mp3", ".wav": "wav", ".flac": "flac", ".ogg": "ogg", ".oga": "ogg", ".m4a": "m4a"}
MIME = {".mp3": "audio/mpeg", ".wav": "audio/wav", ".flac": "audio/flac", ".ogg": "audio/ogg", ".oga": "audio/ogg", ".m4a": "audio/mp4"}


def _journal(title, kind, text, detail=""):
    ctx = _CTX[0]
    if ctx is not None:
        try:
            ctx.journal(title, kind, text, detail)
        except Exception:
            pass


def _flags():
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


# --------------------------------------------------------------------------------------------- ffmpeg
def find_ffmpeg():
    """Chemin de ffmpeg, ou None. Ordre : JARVIS_FFMPEG, PATH, dossier de données, winget, paquet imageio-ffmpeg."""
    cands = []
    env = os.environ.get("JARVIS_FFMPEG", "").strip()
    if env:
        cands.append(env)
    found = shutil.which("ffmpeg")
    if found:
        cands.append(found)
    for sub in ("ffmpeg.exe", "bin/ffmpeg.exe"):
        cands.append(str(_data_dir("ffmpeg") / sub))
    local = os.environ.get("LOCALAPPDATA", "")
    if local:
        cands.append(str(Path(local) / "Microsoft" / "WinGet" / "Links" / "ffmpeg.exe"))
        try:
            cands.extend(str(p) for p in sorted((Path(local) / "Microsoft" / "WinGet" / "Packages").glob("Gyan.FFmpeg*/ffmpeg-*/bin/ffmpeg.exe")))
        except OSError:
            pass
    for cand in cands:
        try:
            if Path(cand).is_file():
                return str(cand)
        except OSError:
            continue
    try:
        import imageio_ffmpeg
        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and Path(exe).is_file():
            return str(exe)
    except Exception:
        pass
    return None


FFMPEG_HELP = ("ffmpeg n'est pas installé sur ce PC. Double-clique sur « Installer_ffmpeg.bat » (dans le dossier de Jarvis), "
               "ou tape dans une fenêtre PowerShell : winget install -e --id Gyan.FFmpeg — puis rouvre cette fenêtre.")


def _has_encoder(ffmpeg, name):
    key = (ffmpeg, name)
    if key not in _ENCODERS:
        try:
            done = subprocess.run([ffmpeg, "-hide_banner", "-encoders"], capture_output=True, text=True, timeout=20,
                                  stdin=subprocess.DEVNULL, creationflags=_flags(), encoding="utf-8", errors="replace")
            _ENCODERS[key] = bool(re.search(r"\b" + re.escape(name) + r"\b", done.stdout or ""))
        except Exception:
            _ENCODERS[key] = False
    return _ENCODERS[key]


def _run_small(cmd, timeout=60, binary=False):
    """Petite commande (sonde, image, fichier) : (code, sortie, erreur). Jamais de shell."""
    done = subprocess.run(cmd, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL, creationflags=_flags())
    err = (done.stderr or b"").decode("utf-8", errors="replace")
    return done.returncode, done.stdout or b"", err


# --------------------------------------------------------------------------------------------- temps
def parse_time(text):
    """« 1:23.5 », « 00:05.94 », « 83,5 », « 1:02:03 » -> secondes (float). ValueError si illisible."""
    s = str(text).strip().replace(",", ".").replace(" ", "")
    if not s:
        raise ValueError("Temps vide.")
    parts = s.split(":")
    if len(parts) > 3 or not all(re.fullmatch(r"\d+(?:\.\d*)?|\.\d+", p) for p in parts):
        raise ValueError("Temps illisible : " + str(text))
    total = 0.0
    for p in parts:
        total = total * 60 + float(p)
    return round(total, 3)


def fmt_time(seconds, decimals=2):
    seconds = max(0.0, float(seconds))
    total = int(seconds)
    frac = seconds - total
    h, rest = divmod(total, 3600)
    m, s = divmod(rest, 60)
    cs = int(round(frac * (10 ** decimals)))
    if cs >= 10 ** decimals:
        cs = 0
        s += 1
        if s == 60:
            s, m = 0, m + 1
            if m == 60:
                m, h = 0, h + 1
    tail = ("." + str(cs).zfill(decimals)) if decimals else ""
    return (f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}") + tail


def _t(value):
    return f"{float(value):.3f}"


# --------------------------------------------------------------------------------------------- sonde
_RE_DURATION = re.compile(r"Duration:\s*(\d+):(\d\d):(\d\d(?:\.\d+)?)")
_RE_STREAM = re.compile(r"Stream #\d+:\d+[^:]*: (Audio|Video|Subtitle|Data): (.*)")


def parse_probe(stderr):
    """Lit la sortie de « ffmpeg -i fichier » : durée, présence d'image et de son, taille de l'image."""
    info = {"duration": 0.0, "has_audio": False, "has_video": False, "width": 0, "height": 0, "rate": 0, "fps": 0.0}
    m = _RE_DURATION.search(stderr or "")
    if m:
        info["duration"] = round(int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)), 3)
    for kind, rest in _RE_STREAM.findall(stderr or ""):
        if kind == "Audio":
            info["has_audio"] = True
            hz = re.search(r"(\d{4,6}) Hz", rest)
            if hz and not info["rate"]:
                info["rate"] = int(hz.group(1))
        elif kind == "Video" and "attached pic" not in rest:       # la pochette d'un MP3 n'est pas une vidéo
            info["has_video"] = True
            size = re.search(r",\s*(\d{2,5})x(\d{2,5})", rest)
            if size and not info["width"]:
                info["width"], info["height"] = int(size.group(1)), int(size.group(2))
            fr = re.search(r"([\d.]+) fps", rest)
            if fr and not info["fps"]:
                try:
                    info["fps"] = float(fr.group(1))
                except ValueError:
                    pass
    return info


def probe(ffmpeg, path):
    try:
        _code, _out, err = _run_small([ffmpeg, "-hide_banner", "-nostdin", "-i", str(path)], timeout=40)
    except subprocess.TimeoutExpired:
        raise ValueError("Ce fichier met trop de temps à être lu.")
    info = parse_probe(err)
    if not info["has_audio"] and not info["has_video"]:
        raise ValueError("Ce fichier n'est pas reconnu comme un son ou une vidéo.")
    return info


# --------------------------------------------------------------------------------------------- plan de coupe
def plan_segments(duration, start, end, mode):
    """Liste des morceaux (début, fin) à GARDER. mode : « keep » (l'extrait) ou « remove » (tout sauf la sélection)."""
    d = float(duration)
    if d <= 0:
        raise ValueError("Durée du fichier inconnue.")
    a = round(max(0.0, min(float(start), d)), 3)
    b = round(max(0.0, min(float(end), d)), 3)
    if b - a < MIN_SELECTION:
        raise ValueError("La sélection est vide : le début doit être avant la fin.")
    if mode == "keep":
        return [(a, b)]
    segments = []
    if a >= MIN_SELECTION:
        segments.append((0.0, a))
    if d - b >= MIN_SELECTION:
        segments.append((b, round(d, 3)))
    if not segments:
        raise ValueError("Il ne resterait rien : la sélection couvre tout le fichier.")
    return segments


def decide(info, source_ext, options):
    """Choix de la méthode : {kind, copy, ext, fmt, note}. Les fondus obligent à ré-encoder."""
    fades = bool(options.get("fade_in") or options.get("fade_out"))
    ext = source_ext.lower()
    if info["has_video"] and options.get("kind", "video") == "video":
        precise = options.get("precision") == "precise"
        note = ""
        if fades and not precise:
            precise = True
            note = "Les fondus obligent à ré-encoder : la coupe précise est utilisée."
        return {"kind": "video", "copy": not precise, "ext": ext if not precise else ".mp4", "fmt": "", "note": note}
    fmt = str(options.get("format") or "mp3")
    if fmt == "orig":
        if info["has_video"]:
            fmt = "mp3"                                     # son extrait d'une vidéo : pas de « format d'origine » audio
        elif not fades:
            return {"kind": "audio", "copy": True, "ext": ext, "fmt": "orig", "note": ""}
        else:
            fmt = _ORIG_FORMAT.get(ext, "mp3")
            note = "" if ext in _ORIG_FORMAT else "Ce format ne se ré-encode pas ici : MP3 utilisé à la place."
            return {"kind": "audio", "copy": False, "ext": AUDIO_FORMATS[fmt][0], "fmt": fmt, "note": note}
    if fmt not in AUDIO_FORMATS:
        raise ValueError("Format de sortie inconnu.")
    return {"kind": "audio", "copy": False, "ext": AUDIO_FORMATS[fmt][0], "fmt": fmt, "note": ""}


def output_duration(segments, kind, copy):
    total = sum(b - a for a, b in segments)
    if kind == "audio" and not copy and len(segments) == 2:
        total -= JOIN_CROSSFADE
    return max(0.0, total)


_BASE = ["-hide_banner", "-nostdin", "-y", "-loglevel", "error"]


def _fade_chains(out_dur, fade_in, fade_out, fade_s):
    d = round(min(float(fade_s), out_dur / 2), 3)
    audio, video = [], []
    if d <= 0:
        return audio, video
    if fade_in:
        audio.append(f"afade=t=in:st=0:d={d}")
        video.append(f"fade=t=in:st=0:d={d}")
    if fade_out:
        st = round(max(0.0, out_dur - d), 3)
        audio.append(f"afade=t=out:st={st}:d={d}")
        video.append(f"fade=t=out:st={st}:d={d}")
    return audio, video


def build_encode_cmd(ffmpeg, src, out, info, segments, dec, options, nvenc=False):
    """Commande ffmpeg de la coupe avec ré-encodage (précise, fondus, changement de format)."""
    vid = dec["kind"] == "video"
    has_a = info["has_audio"]
    out_dur = output_duration(segments, dec["kind"], False)
    af, vf = _fade_chains(out_dur, options.get("fade_in"), options.get("fade_out"), options.get("fade_s", 1.5))
    cmd = [ffmpeg] + _BASE + ["-progress", "pipe:1", "-nostats"]
    if len(segments) == 1:
        a, b = segments[0]
        cmd += ["-ss", _t(a), "-i", str(src), "-t", _t(b - a)]
        if vid:
            cmd += ["-map", "0:v:0"] + (["-map", "0:a:0"] if has_a else [])
        else:
            cmd += ["-map", "0:a:0", "-vn"]
        if vid and vf:
            cmd += ["-vf", ",".join(vf)]
        if has_a and af:
            cmd += ["-af", ",".join(af)]
    else:
        (a0, b0), (a1, b1) = segments
        parts = []
        if vid:
            parts.append(f"[0:v:0]trim=start={_t(a0)}:end={_t(b0)},setpts=PTS-STARTPTS[v0]")
            parts.append(f"[0:v:0]trim=start={_t(a1)}:end={_t(b1)},setpts=PTS-STARTPTS[v1]")
        if has_a:
            parts.append(f"[0:a:0]atrim=start={_t(a0)}:end={_t(b0)},asetpts=PTS-STARTPTS[a0]")
            parts.append(f"[0:a:0]atrim=start={_t(a1)}:end={_t(b1)},asetpts=PTS-STARTPTS[a1]")
        if vid and has_a:
            parts.append("[v0][a0][v1][a1]concat=n=2:v=1:a=1[vj][aj]")
        elif vid:
            parts.append("[v0][v1]concat=n=2:v=1:a=0[vj]")
        else:
            parts.append(f"[a0][a1]acrossfade=d={JOIN_CROSSFADE}[aj]")
        if vid:
            parts.append("[vj]" + (",".join(vf) if vf else "null") + "[v]")
        if has_a:
            parts.append("[aj]" + (",".join(af) if af else "anull") + "[a]")
        cmd += ["-i", str(src), "-filter_complex", ";".join(parts)]
        if vid:
            cmd += ["-map", "[v]"]
        if has_a:
            cmd += ["-map", "[a]"]
    if vid:
        if nvenc:
            cmd += ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", "19", "-b:v", "0", "-pix_fmt", "yuv420p"]
        else:
            cmd += ["-c:v", "libx264", "-crf", "18", "-preset", "medium", "-pix_fmt", "yuv420p"]
        if has_a:
            cmd += ["-c:a", "aac", "-b:a", "192k"]
        cmd += ["-movflags", "+faststart"]
    else:
        cmd += AUDIO_FORMATS[dec["fmt"]][1]
    return cmd + [str(out)]


def build_copy_cmds(ffmpeg, src, out, info, segments, dec, tmpdir):
    """Coupe sans ré-encodage : (liste de commandes, contenu du fichier de liste ou None, fichiers temporaires)."""
    vid = dec["kind"] == "video"
    ext = dec["ext"]
    maps = (["-map", "0:v:0", "-map", "0:a?"] if vid else ["-map", "0:a:0", "-vn"])
    cmds, temps = [], []

    def one(a, b, target):
        return [ffmpeg] + _BASE + ["-progress", "pipe:1", "-nostats", "-ss", _t(a), "-i", str(src), "-t", _t(b - a)] + maps + \
               ["-c", "copy", "-avoid_negative_ts", "make_zero", str(target)]

    if len(segments) == 1:
        cmds.append(one(*segments[0], out))
        return cmds, None, temps
    lines = []
    for i, (a, b) in enumerate(segments):
        part = Path(tmpdir) / f"part{i}{ext}"
        temps.append(part)
        cmds.append(one(a, b, part))
        lines.append("file '" + str(part).replace("\\", "/").replace("'", "'\\''") + "'")
    listing = Path(tmpdir) / "liste.txt"
    temps.append(listing)
    cmds.append([ffmpeg] + _BASE + ["-progress", "pipe:1", "-nostats", "-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", str(out)])
    return cmds, "\n".join(lines) + "\n", temps


def next_keyframe(ffmpeg, src, t):
    """Instant de la première image-clé à partir de t (secondes), ou None. Sert à la coupe rapide « sans la sélection » :
    reprendre APRÈS la sélection, jamais avant (sinon un bout de la partie supprimée reviendrait)."""
    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-skip_frame", "nokey", "-ss", _t(t), "-t", "120", "-i", str(src),
           "-map", "0:v:0", "-an", "-vf", "showinfo", "-f", "null", "-"]
    try:
        _code, _out, err = _run_small(cmd, timeout=90)
    except Exception:
        return None
    found = []
    for line in err.splitlines():
        m = re.search(r"pts_time:(-?[\d.]+)", line)
        if m and "iskey:1" in line:
            try:
                rel = float(m.group(1))
            except ValueError:
                continue
            if rel >= -0.0005:                     # l'instant affiché est relatif au point de départ (-ss)
                found.append(round(t + max(0.0, rel), 3))
    return min(found) if found else None


def _safe_stem(name):
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", Path(str(name).replace("\\", "/")).stem).strip(" ._")
    return stem[:80] or "media"


def output_name(name, segments_mode, start, end, ext):
    tag = "coupé" if segments_mode == "keep" else "sans"
    def short(v):
        v = int(round(v))
        return f"{v // 60:02d}m{v % 60:02d}s"
    return f"{_safe_stem(name)} - {tag} {short(start)}-{short(end)}{ext}"


def _unique(folder, name):
    target = Path(folder) / name
    n = 2
    while target.exists():
        target = Path(folder) / f"{Path(name).stem}-{n}{Path(name).suffix}"
        n += 1
    return target


# --------------------------------------------------------------------------------------------- session (fichier ouvert)
def _public(session):
    if not session:
        return None
    keys = ("id", "name", "kind", "duration", "has_audio", "has_video", "width", "height", "size", "state", "error", "source", "ext", "preview")
    return {k: session.get(k) for k in keys}


def _wipe(folder):
    try:
        shutil.rmtree(folder, ignore_errors=True)
    except OSError:
        pass


def _busy_reason():
    with _LOCK:
        session = _SESSION[0]
        if session and session.get("state") == "preparing":
            return "Le fichier précédent est encore en cours d'analyse."
        for job in _JOBS.values():
            if job["state"] in ("queued", "running"):
                return "Une découpe est en cours : attends sa fin (ou annule-la)."
    return None


def _close_session():
    with _LOCK:
        session = _SESSION[0]
        _SESSION[0] = None
    if session:
        _wipe(session["dir"])


def _new_session(ffmpeg, source_path, name, origin, size):
    ext = Path(name).suffix.lower()
    info = probe(ffmpeg, source_path)
    sid = datetime.now().strftime("%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:6]
    folder = Path(COUPE_TEMP) / sid
    folder.mkdir(parents=True, exist_ok=True)
    session = {"id": sid, "dir": str(folder), "source_path": str(source_path), "name": Path(name).name, "ext": ext,
               "kind": "video" if info["has_video"] else "audio", "duration": info["duration"], "has_audio": info["has_audio"],
               "has_video": info["has_video"], "width": info["width"], "height": info["height"], "size": size,
               "state": "preparing", "error": "", "source": origin, "preview": False, "ffmpeg": ffmpeg}
    with _LOCK:
        _SESSION[0] = session
    threading.Thread(target=_prepare, args=(session,), daemon=True, name="coupe-prepare").start()
    return session


def _prepare(session):
    """Décode le son une seule fois : forme d'onde (2 kHz) + aperçu léger à écouter (MP3 mono). Les images viennent à la demande."""
    folder = Path(session["dir"])
    pcm, preview = folder / "wave.pcm", folder / "preview.mp3"
    try:
        if session["has_audio"]:
            cmd = [session["ffmpeg"]] + _BASE + ["-i", session["source_path"],
                   "-map", "0:a:0", "-vn", "-ac", "1", "-ar", str(WAVE_RATE), "-f", "s16le", str(pcm),
                   "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "22050", "-b:a", "64k", "-f", "mp3", str(preview)]
            rc, err = _run_logged(cmd, EXPORT_TIMEOUT)
            if rc != 0 or not pcm.is_file():
                raise ValueError("Le son de ce fichier n'a pas pu être lu. " + err[-300:])
            session["preview"] = preview.is_file() and preview.stat().st_size > 0
            if not session["duration"]:
                session["duration"] = round(pcm.stat().st_size / 2 / WAVE_RATE, 3)
        else:
            pcm.write_bytes(b"")
        if not session["duration"]:
            raise ValueError("La durée de ce fichier est inconnue.")
        session["state"] = "ready"
    except Exception as exc:
        session["state"] = "error"
        session["error"] = str(exc) or exc.__class__.__name__
        _journal("Atelier de coupe", "erreur", "Analyse impossible : " + session["error"][:200])


def _run_logged(cmd, timeout, on_line=None, job=None, full=False):
    """Lance ffmpeg (stderr dans un fichier temporaire, jamais de shell). Retourne (code, fin de l'erreur)."""
    err_file = tempfile.TemporaryFile()
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=err_file, creationflags=_flags(),
                            text=True, encoding="utf-8", errors="replace")
    with _LOCK:
        _PROCS.append(proc)
        if job is not None:
            job["proc"] = proc
    timer = threading.Timer(timeout, lambda: proc.poll() is None and proc.kill())
    timer.daemon = True
    timer.start()
    try:
        for line in proc.stdout:
            if on_line:
                on_line(line.strip())
        proc.wait()
    finally:
        timer.cancel()
        with _LOCK:
            if proc in _PROCS:
                _PROCS.remove(proc)
    try:
        err_file.seek(0)
        raw = err_file.read()
        tail = (raw if full else raw[-1500:]).decode("utf-8", errors="replace")
    except Exception:
        tail = ""
    finally:
        err_file.close()
    return proc.returncode, tail


def _current(sid=None):
    with _LOCK:
        session = _SESSION[0]
    if not session or (sid and session["id"] != sid):
        return None
    return session


# --------------------------------------------------------------------------------------------- forme d'onde, images
def peaks(session, start, end, n):
    """n paires [min, max] (entre -1 et 1) pour la fenêtre [start, end] secondes."""
    n = max(10, min(int(n), 4000))
    pcm = Path(session["dir"]) / "wave.pcm"
    total = pcm.stat().st_size // 2 if pcm.is_file() else 0
    if total == 0:
        return [[0.0, 0.0] for _ in range(n)]
    i0 = max(0, min(total - 1, int(float(start) * WAVE_RATE)))
    i1 = max(i0 + 1, min(total, int(float(end) * WAVE_RATE)))
    with pcm.open("rb") as handle:
        handle.seek(i0 * 2)
        data = handle.read((i1 - i0) * 2)
    samples = array.array("h")
    samples.frombytes(data[: len(data) // 2 * 2])
    if sys.byteorder == "big":
        samples.byteswap()
    count = len(samples)
    out = []
    last = [0.0, 0.0]
    for k in range(n):
        a = k * count // n
        b = max(a + 1, (k + 1) * count // n)
        seg = samples[a:b]
        if seg:
            last = [round(min(seg) / 32768.0, 3), round(max(seg) / 32768.0, 3)]
        out.append(last)
    return out


def frame_jpeg(session, t):
    t = max(0.0, min(float(t), max(0.0, session["duration"] - 0.05)))
    cmd = [session["ffmpeg"], "-hide_banner", "-nostdin", "-loglevel", "error", "-ss", _t(t), "-i", session["source_path"],
           "-frames:v", "1", "-vf", "scale=320:-2", "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", "5", "pipe:1"]
    code, out, _err = _run_small(cmd, timeout=40)
    return out if code == 0 and out else None


# --------------------------------------------------------------------------------------------- export
def _parse_options(data):
    try:
        start = float(data.get("start"))
        end = float(data.get("end"))
        fade_s = float(data.get("fade_s", 1.5))
    except (TypeError, ValueError):
        raise ValueError("Début, fin ou durée du fondu illisible.")
    mode = data.get("mode", "keep")
    if mode not in ("keep", "remove"):
        raise ValueError("Mode inconnu.")
    if not (0.05 <= fade_s <= 30):
        raise ValueError("Durée du fondu : entre 0,05 et 30 secondes.")
    kind = data.get("kind", "video")
    precision = data.get("precision", "fast")
    if kind not in ("video", "audio") or precision not in ("fast", "precise"):
        raise ValueError("Option inconnue.")
    return {"start": start, "end": end, "mode": mode, "fade_in": data.get("fade_in") is True, "fade_out": data.get("fade_out") is True,
            "fade_s": fade_s, "format": str(data.get("format") or "mp3"), "kind": kind, "precision": precision}


def start_export(data):
    session = _current(str(data.get("session", "")))
    if session is None:
        raise ValueError("Ouvre d'abord un fichier.")
    if session["state"] != "ready":
        raise ValueError("Le fichier est encore en cours d'analyse.")
    reason = _busy_reason()
    if reason:
        raise ValueError(reason)
    options = _parse_options(data)
    info = {"has_audio": session["has_audio"], "has_video": session["has_video"]}
    segments = plan_segments(session["duration"], options["start"], options["end"], options["mode"])
    dec = decide(info, session["ext"], options)
    if dec["kind"] == "video" and not session["has_video"]:
        raise ValueError("Ce fichier n'a pas d'image.")
    job_id = datetime.now().strftime("%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:6]
    job = {"id": job_id, "state": "queued", "progress": 0.0, "note": dec["note"], "error": "", "name": "", "folder": str(COUPE_OUT),
           "bytes": 0, "kind": dec["kind"], "cancel": False, "started": time.monotonic(), "elapsed_s": 0, "proc": None}
    with _LOCK:
        _JOBS[job_id] = job
        for old in [k for k, j in _JOBS.items() if j["state"] not in ("queued", "running") and k != job_id][:-5]:
            _JOBS.pop(old, None)
    threading.Thread(target=_export, args=(job, session, options, segments, dec, info), daemon=True, name="coupe-export").start()
    return job_id


def _job_public(job):
    elapsed = job["elapsed_s"]
    if job["state"] in ("queued", "running"):
        elapsed = round(time.monotonic() - job["started"], 1)
    return {"id": job["id"], "state": job["state"], "progress": round(job["progress"], 3), "note": job["note"], "error": job["error"],
            "name": job["name"], "folder": job["folder"], "bytes": job["bytes"], "kind": job["kind"], "elapsed_s": elapsed,
            "tool": job.get("tool", ""), "report": list(job.get("report") or []), "silences": job.get("silences")}


def _export(job, session, options, segments, dec, info):
    folder = Path(session["dir"])
    ffmpeg = session["ffmpeg"]
    out_dur = output_duration(segments, dec["kind"], dec["copy"]) or 1.0
    temp_out = folder / f"resultat_{job['id']}{dec['ext']}"
    try:
        job["state"] = "running"
        if dec["copy"]:
            if dec["kind"] == "video" and options["mode"] == "remove":
                tail = [i for i, seg in enumerate(segments) if seg[0] > 0]
                if tail:
                    wanted = segments[tail[0]]
                    kf = next_keyframe(ffmpeg, session["source_path"], wanted[0])
                    if kf is None:
                        job["note"] = (job["note"] + " " if job["note"] else "") + "Image-clé suivante introuvable : la reprise se fait au point choisi (un court passage de la partie supprimée peut rester)."
                    elif kf > wanted[0] + 0.001:
                        job["note"] = (job["note"] + " " if job["note"] else "") + f"Coupe rapide : la vidéo reprend à {fmt_time(kf)} (image-clé suivante)."
                        if wanted[1] - kf >= MIN_SELECTION:
                            segments[tail[0]] = (kf, wanted[1])
                        else:
                            segments.pop(tail[0])
                        if not segments:
                            raise ValueError("Il ne resterait rien : choisis la coupe précise.")
            out_dur = output_duration(segments, dec["kind"], True) or 1.0
            cmds, listing, _temps = build_copy_cmds(ffmpeg, session["source_path"], temp_out, info, segments, dec, folder)
            variants = [cmds]
            if listing is not None:
                (folder / "liste.txt").write_text(listing, encoding="utf-8")
        else:
            use_nvenc = dec["kind"] == "video" and _has_encoder(ffmpeg, "h264_nvenc")
            variants = [[build_encode_cmd(ffmpeg, session["source_path"], temp_out, info, segments, dec, options, nvenc=True)]] if use_nvenc else []
            variants.append([build_encode_cmd(ffmpeg, session["source_path"], temp_out, info, segments, dec, options, nvenc=False)])
        last_err = ""
        ok = False
        for attempt, cmds in enumerate(variants):
            ok = True
            for index, cmd in enumerate(cmds):
                if job["cancel"]:
                    raise InterruptedError()
                seg_len = (segments[index][1] - segments[index][0]) if (dec["copy"] and index < len(segments)) else out_dur
                def on_line(line, index=index, seg_len=seg_len, total=len(cmds)):
                    m = re.match(r"out_time_(?:us|ms)=(\d+)", line)
                    if m:
                        frac = min(1.0, int(m.group(1)) / 1_000_000 / max(seg_len, 0.001))
                        job["progress"] = min(0.99, (index + frac) / total)
                rc, err = _run_logged(cmd, EXPORT_TIMEOUT, on_line, job)
                if job["cancel"]:
                    raise InterruptedError()
                if rc != 0:
                    ok, last_err = False, err
                    break
            if ok:
                break
            temp_out.unlink(missing_ok=True)
        if not ok:
            raise ValueError("La découpe a échoué : " + (last_err.strip().splitlines() or ["erreur inconnue"])[-1][:300])
        if not temp_out.is_file() or temp_out.stat().st_size == 0:
            raise ValueError("La découpe n'a produit aucun fichier.")
        Path(COUPE_OUT).mkdir(parents=True, exist_ok=True)
        target = _unique(COUPE_OUT, output_name(session["name"], options["mode"], options["start"], options["end"], dec["ext"]))
        shutil.move(str(temp_out), str(target))
        job.update(name=target.name, bytes=target.stat().st_size, progress=1.0, state="done")
        _journal("Atelier de coupe", "ok", f"Découpe enregistrée : {target.name}", f"{dec['kind']} · {'sans ré-encodage' if dec['copy'] else 'ré-encodé'}")
    except InterruptedError:
        job["state"] = "cancelled"
        job["error"] = "Découpe annulée."
    except Exception as exc:
        job["state"] = "error"
        job["error"] = str(exc) or exc.__class__.__name__
        _journal("Atelier de coupe", "erreur", job["error"][:200])
    finally:
        job["elapsed_s"] = round(time.monotonic() - job["started"], 1)
        for leftover in (temp_out, folder / "liste.txt", folder / ("part0" + dec["ext"]), folder / ("part1" + dec["ext"])):
            try:
                Path(leftover).unlink(missing_ok=True)
            except OSError:
                pass


def cancel_export():
    with _LOCK:
        jobs = [j for j in _JOBS.values() if j["state"] in ("queued", "running")]
    for job in jobs:
        job["cancel"] = True
        proc = job.get("proc")
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass
    return bool(jobs)


# --------------------------------------------------------------------------------------------- dossier de résultats
def saved_list(limit=60):
    items = []
    try:
        files = [f for f in Path(COUPE_OUT).iterdir() if f.is_file() and f.suffix.lower() in MEDIA_EXT]
        for f in sorted(files, key=lambda f: f.stat().st_mtime, reverse=True)[:limit]:
            items.append({"name": f.name, "bytes": f.stat().st_size, "audio": f.suffix.lower() in AUDIO_EXT,
                          "date": datetime.fromtimestamp(f.stat().st_mtime).strftime("%d/%m/%Y %H:%M")})
    except OSError:
        pass
    return items


def saved_file(name):
    name = str(name)
    if not name or name != Path(name.replace("\\", "/")).name or Path(name).suffix.lower() not in MEDIA_EXT:
        return None
    path = Path(COUPE_OUT) / name
    return path if path.is_file() else None


def _open_with_windows(path):
    if hasattr(os, "startfile"):
        os.startfile(str(path))      # noqa: S606 — dossier ou fichier produit par Jarvis, jamais une saisie libre
        return
    raise OSError("Cette ouverture n'est disponible que sous Windows.")


def browse(path_text):
    """Navigation limitée aux dossiers et aux fichiers son/vidéo (pour les gros fichiers non envoyables)."""
    text = str(path_text or "").strip().strip('"')
    if not text:
        if os.name == "nt":
            drives = [f"{c}:\\" for c in string.ascii_uppercase if os.path.exists(f"{c}:\\")]
            return {"path": "", "parent": None, "dirs": [{"name": d, "path": d} for d in drives], "files": []}
        text = str(Path.home())
    folder = Path(text)
    if not folder.is_dir():
        raise ValueError("Dossier introuvable.")
    dirs, files = [], []
    try:
        entries = sorted(folder.iterdir(), key=lambda p: p.name.lower())
    except OSError as exc:
        raise ValueError("Dossier illisible : " + (exc.strerror or exc.__class__.__name__))
    for entry in entries:
        try:
            if entry.name.startswith((".", "$")):
                continue
            if entry.is_dir():
                dirs.append({"name": entry.name, "path": str(entry)})
            elif entry.is_file() and entry.suffix.lower() in MEDIA_EXT:
                files.append({"name": entry.name, "path": str(entry), "bytes": entry.stat().st_size})
        except OSError:
            continue
    parent = str(folder.parent) if folder.parent != folder else ("" if os.name == "nt" else None)
    return {"path": str(folder), "parent": parent, "dirs": dirs[:400], "files": files[:400]}


def _parse_upload(content_type, body):
    message = BytesParser(policy=policy.default).parsebytes(
        f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("utf-8") + body)
    if not message.is_multipart():
        raise ValueError("Formulaire d'envoi invalide.")
    for part in message.iter_parts():
        if part.get_param("name", header="content-disposition") == "file" and part.get_filename():
            return part.get_filename(), part.get_payload(decode=True) or b""
    raise ValueError("Aucun fichier reçu.")


def open_upload(content_type, body):
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise RuntimeError(FFMPEG_HELP)
    name, payload = _parse_upload(content_type, body)
    ext = Path(name).suffix.lower()
    if ext not in MEDIA_EXT:
        raise ValueError("Format non pris en charge : " + (ext or "sans extension") + ".")
    if not payload:
        raise ValueError("Le fichier est vide.")
    reason = _busy_reason()
    if reason:
        raise ValueError(reason)
    _close_session()
    tmp = Path(COUPE_TEMP) / ("envoi_" + uuid.uuid4().hex[:8])
    tmp.mkdir(parents=True, exist_ok=True)
    source = tmp / ("source" + ext)
    try:
        source.write_bytes(payload)
        session = _new_session(ffmpeg, source, name, "upload", len(payload))
    except Exception:
        _wipe(tmp)
        raise
    session["upload_dir"] = str(tmp)
    return session


def open_path(path_text):
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise RuntimeError(FFMPEG_HELP)
    p = Path(str(path_text or "").strip().strip('"'))
    if not p.is_absolute() or not p.is_file():
        raise ValueError("Fichier introuvable : donne le chemin complet (ex. D:\\Videos\\film.mp4).")
    if p.suffix.lower() not in MEDIA_EXT:
        raise ValueError("Format non pris en charge : " + (p.suffix or "sans extension") + ".")
    reason = _busy_reason()
    if reason:
        raise ValueError(reason)
    _close_session()
    return _new_session(ffmpeg, p, p.name, "disk", p.stat().st_size)


# --------------------------------------------------------------------------------------------- outils (V1.1.0)
# Extraire l'audio / convertir, couper les silences, normaliser le volume. Chaque outil : un fichier d'ENTRÉE (jamais modifié), un fichier de SORTIE dans le dossier
# des découpes, et une RELECTURE du résultat (durée lue sur le fichier produit, volume mesuré avant et après). Jamais de shell, aucune suppression.
TOOL_NAMES = ("convert", "silences", "normalize")
VIDEO_TARGETS = {"mp4": ".mp4", "mkv": ".mkv"}
LUFS_CHOICES = (-23.0, -16.0, -14.0)
# Lissage des écarts de volume AVANT la mesure finale : « dynaudnorm » ajuste le gain petit à petit (voix qui varient, passages forts et faibles) ;
# le gain unique de « loudnorm » ne lisse rien (mesuré : un fichier régulier change peu).
SMOOTH_FILTERS = {"off": "", "soft": "dynaudnorm=f=250:g=11:p=0.95:m=12,", "strong": "dynaudnorm=f=150:g=15:p=0.95:m=20:s=0,"}      # V1.2.1 : « fort » écartait PLUS le volume que « doux » sur le fichier de test (compression s=5 + fenêtre étroite) : fenêtre large, sans compression
SMOOTH_LABELS = {"off": "aucun", "soft": "doux", "strong": "fort"}
MAX_SILENCES_SHOWN = 300
_EXPR_INLINE_MAX = 12000                      # au-delà, l'expression de coupe passe par un fichier (limite des lignes de commande de Windows)
_RE_SIL_START = re.compile(r"silence_start:\s*(-?[\d.]+)")
_RE_SIL_END = re.compile(r"silence_end:\s*(-?[\d.]+)\s*\|\s*silence_duration:\s*([\d.]+)")


class ToolBusy(ValueError):
    """Un autre travail est en cours : à réessayer plus tard (file d'attente de Jarvis)."""


def _num(data, key, default, lo, hi, label):
    raw = data.get(key, default)
    try:
        value = float(str(raw).replace(",", "."))
    except (TypeError, ValueError):
        raise ValueError(label + " : valeur illisible.")
    if not (lo <= value <= hi):
        raise ValueError(f"{label} : entre {lo:g} et {hi:g}.")
    return value


def parse_tool_params(data):
    """Valide les réglages d'un outil. Renvoie un dict propre ; ValueError (message lisible) sinon."""
    tool = str(data.get("tool") or "")
    if tool not in TOOL_NAMES:
        raise ValueError("Outil inconnu.")
    params = {"tool": tool}
    fmt = str(data.get("format") or ("mp3" if tool == "convert" else "orig")).lower()
    if tool == "convert":
        if fmt not in AUDIO_FORMATS and fmt not in VIDEO_TARGETS:
            raise ValueError("Format de sortie inconnu : " + fmt)
        params.update(format=fmt, bitrate=int(_num(data, "bitrate", 192, 64, 320, "Débit (kb/s)")))
    else:
        if fmt != "orig" and fmt not in AUDIO_FORMATS:
            raise ValueError("Format de sortie inconnu : " + fmt)
        params["format"] = fmt
    if tool == "silences":
        params.update(threshold_db=_num(data, "threshold_db", -35, -80, -10, "Seuil de silence (dB)"),
                      min_silence=_num(data, "min_silence", 0.6, 0.1, 10, "Durée minimale d'un silence (s)"),
                      padding=_num(data, "padding", 0.15, 0, 1, "Marge gardée autour de la parole (s)"), detect_only=data.get("detect_only") is True)
    if tool == "normalize":
        smooth = str(data.get("smooth") or "off").lower()
        if smooth not in SMOOTH_FILTERS:
            raise ValueError("Lissage inconnu : " + smooth + " (aucun, doux ou fort).")
        params.update(target=_num(data, "target", -16, -30, -5, "Niveau visé (LUFS)"), peak=_num(data, "peak", -1.5, -9, 0, "Crête maximale (dBTP)"), smooth=smooth)
    # V1.2.0 : « dans la sélection » = on ne traite que l'extrait sélectionné (le résultat est cet extrait traité) ; « all » = tout le fichier
    scope = str(data.get("scope") or "all").lower()
    if scope not in ("all", "selection"):
        raise ValueError("Portée inconnue : " + scope + " (tout le fichier ou la sélection).")
    params["scope"] = scope
    if scope == "selection":
        a = _num(data, "sel_start", 0, 0, 86400 * 3, "Début de la sélection (s)")
        b = _num(data, "sel_end", 0, 0, 86400 * 3, "Fin de la sélection (s)")
        if b - a < 0.3:
            raise ValueError("La sélection est trop courte (au moins 0,3 s) : place le début et la fin sur la forme d'onde.")
        params.update(sel_start=round(a, 3), sel_end=round(b, 3))
    return params


def parse_silences(stderr, duration):
    """Intervalles (début, fin) des silences lus dans la sortie de « silencedetect »."""
    found, current = [], None
    for line in str(stderr or "").splitlines():
        m = _RE_SIL_START.search(line)
        if m:
            current = max(0.0, float(m.group(1)))
            continue
        m = _RE_SIL_END.search(line)
        if m and current is not None:
            end = min(float(m.group(1)), float(duration)) if duration else float(m.group(1))
            if end > current:
                found.append((round(current, 3), round(end, 3)))
            current = None
    if current is not None and duration and float(duration) - current > 0.01:     # le fichier se termine par un silence
        found.append((round(current, 3), round(float(duration), 3)))
    return found


def plan_silence_cuts(duration, silences, padding):
    """(morceaux à GARDER, coupes, total coupé). On garde « padding » secondes de silence de chaque côté de la parole ; début et fin du fichier sont rognés à ras."""
    d = float(duration)
    cuts = []
    for s, e in silences:
        a = s + padding if s > 0.01 else 0.0
        b = e - padding if e < d - 0.01 else d
        if b - a >= 0.05:
            cuts.append((round(a, 3), round(b, 3)))
    keep, pos = [], 0.0
    for a, b in cuts:
        if a - pos >= 0.02:
            keep.append((round(pos, 3), round(a, 3)))
        pos = max(pos, b)
    if d - pos >= 0.02:
        keep.append((round(pos, 3), round(d, 3)))
    return keep, cuts, round(sum(b - a for a, b in cuts), 3)


def parse_loudnorm(stderr):
    """Mesures du filtre loudnorm (bloc JSON de la sortie). ValueError si le fichier est silencieux ou illisible."""
    blocks = re.findall(r"\{[^{}]*\}", str(stderr or ""), flags=re.S)
    raw = None
    for block in reversed(blocks):
        if "input_i" in block:
            raw = block
            break
    if raw is None:
        raise ValueError("Mesure du volume impossible (aucun son lisible dans ce fichier ?).")
    try:
        data = json.loads(raw)
        out = {k: float(data[k]) for k in ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset")}
    except (ValueError, KeyError, TypeError):
        raise ValueError("Ce fichier est silencieux (ou trop faible) : il n'y a rien à normaliser.")
    if any(v != v or v in (float("inf"), float("-inf")) for v in out.values()):
        raise ValueError("Ce fichier est silencieux (ou trop faible) : il n'y a rien à normaliser.")
    return out


def _lufs(x):
    return ("%.1f" % x).replace(".", ",") + " LUFS"


def _out_ext_audio(source_ext, fmt):
    """(format, extension) du fichier audio produit ; « orig » = même format si on sait le ré-encoder, sinon MP3."""
    if fmt == "orig":
        fmt = _ORIG_FORMAT.get(source_ext.lower(), "mp3")
    return fmt, AUDIO_FORMATS[fmt][0]


def _audio_codec_args(fmt, bitrate=None):
    args = list(AUDIO_FORMATS[fmt][1])
    if bitrate and fmt in ("mp3", "m4a") and "-b:a" in args:
        args[args.index("-b:a") + 1] = f"{int(bitrate)}k"
    return args


def _tool_out_name(name, tool, params, ext):
    stem = _safe_stem(name)
    if tool == "convert":
        return f"{stem}{ext}"
    if tool == "silences":
        return f"{stem} - sans silences{ext}"
    return f"{stem} - volume normalisé{ext}"


def _filter_arg_variants(kind, path):
    """Deux écritures possibles pour « filtre lu dans un fichier » (selon la version de ffmpeg)."""
    if kind == "audio":
        return [["-filter_script:a", str(path)], ["-/filter:a", str(path)]]
    return [["-filter_complex_script", str(path)], ["-/filter_complex", str(path)]]


def _step(job, label, frac_from=0.0, frac_to=1.0):
    """Renvoie une fonction on_line qui convertit la progression ffmpeg (out_time) en part de la tâche."""
    def on_line(line):
        m = re.match(r"out_time_(?:us|ms)=(\d+)", line)
        if m:
            seconds = int(m.group(1)) / 1_000_000
            job["progress"] = min(0.99, frac_from + (frac_to - frac_from) * min(1.0, seconds / max(job.get("_span", 1.0), 0.001)))
    return on_line


def measure_loudness(ffmpeg, src, job, target=-16.0, peak=-1.5, span=None, pre=""):
    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-nostats", "-progress", "pipe:1", "-i", str(src), "-map", "0:a:0", "-vn",
           "-af", f"{pre}loudnorm=I={target:g}:TP={peak:g}:LRA=11:print_format=json", "-f", "null", "-"]
    if span:
        job["_span"] = span
    rc, err = _run_logged(cmd, EXPORT_TIMEOUT, None, job, full=True)
    if job.get("cancel"):
        raise InterruptedError()
    if rc != 0:
        raise ValueError("Mesure du volume impossible : " + (err.strip().splitlines() or ["erreur inconnue"])[-1][:200])
    return parse_loudnorm(err)


def detect_silences(ffmpeg, src, duration, thr, dmin, job):
    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-nostats", "-progress", "pipe:1", "-i", str(src), "-map", "0:a:0", "-vn",
           "-af", f"silencedetect=noise={thr:g}dB:d={dmin:g}", "-f", "null", "-"]
    job["_span"] = duration
    rc, err = _run_logged(cmd, EXPORT_TIMEOUT, _step(job, "détection", 0.0, 0.95), job, full=True)
    if job.get("cancel"):
        raise InterruptedError()
    if rc != 0:
        raise ValueError("Détection des silences impossible : " + (err.strip().splitlines() or ["erreur inconnue"])[-1][:200])
    return parse_silences(err, duration)


def _check_output(ffmpeg, path, expected, want_audio=True, want_video=False, tolerance=None):
    """RELECTURE du fichier produit : (ok, durée lue, message)."""
    try:
        info = probe(ffmpeg, path)
    except ValueError as exc:
        return False, 0.0, "fichier produit illisible : " + str(exc)
    tol = tolerance if tolerance is not None else max(0.6, 0.01 * expected)
    problems = []
    if want_audio and not info["has_audio"]:
        problems.append("pas de son dans le fichier produit")
    if want_video and not info["has_video"]:
        problems.append("pas d'image dans le fichier produit")
    if expected and abs(info["duration"] - expected) > tol:
        problems.append(f"durée {fmt_time(info['duration'], 1)} au lieu de {fmt_time(expected, 1)} attendus")
    return (not problems), info["duration"], ("; ".join(problems) if problems else "")


def _run_ffmpeg(job, cmd, span, label, frac_from, frac_to):
    job["_span"] = max(span, 0.001)
    rc, err = _run_logged(cmd, EXPORT_TIMEOUT, _step(job, label, frac_from, frac_to), job)
    if job.get("cancel"):
        raise InterruptedError()
    return rc, err


def _tool_convert(job, params, src, name, info, workdir):
    ffmpeg = job["ffmpeg"]
    fmt = params["format"]
    ext_src = Path(name).suffix.lower()
    if fmt in AUDIO_FORMATS:
        if not info["has_audio"]:
            raise ValueError("Ce fichier n'a pas de son à extraire.")
        out = Path(workdir) / ("resultat" + AUDIO_FORMATS[fmt][0])
        cmd = [ffmpeg] + _BASE + ["-progress", "pipe:1", "-nostats", "-i", str(src), "-map", "0:a:0", "-vn"] + _audio_codec_args(fmt, params.get("bitrate")) + [str(out)]
        rc, err = _run_ffmpeg(job, cmd, info["duration"], "conversion", 0.0, 0.95)
        if rc != 0:
            raise ValueError("La conversion a échoué : " + (err.strip().splitlines() or ["erreur inconnue"])[-1][:300])
        what = "Son extrait" if info["has_video"] else "Son converti"
        ok, got, bad = _check_output(ffmpeg, out, info["duration"], want_audio=True)
        job["report"] += [f"{what} en {fmt.upper()}" + (f" ({params['bitrate']} kb/s)" if fmt in ("mp3", "m4a") else "") + ".",
                          (f"✓ Relu : durée {fmt_time(got, 1)} (source {fmt_time(info['duration'], 1)})." if ok else "⚠ " + bad)]
        return out, ok
    # conteneur vidéo : on essaie de recopier les flux (rapide, sans perte), sinon on ré-encode
    if not info["has_video"]:
        raise ValueError("Ce fichier n'a pas d'image : choisis un format de son.")
    if ext_src == VIDEO_TARGETS[fmt]:
        raise ValueError(f"Ce fichier est déjà en {fmt.upper()} : rien à convertir.")
    out = Path(workdir) / ("resultat" + VIDEO_TARGETS[fmt])
    maps = ["-map", "0:v:0"] + (["-map", "0:a:0"] if info["has_audio"] else [])
    copy_cmd = [ffmpeg] + _BASE + ["-progress", "pipe:1", "-nostats", "-i", str(src)] + maps + ["-c", "copy"] + (["-movflags", "+faststart"] if fmt == "mp4" else []) + [str(out)]
    rc, err = _run_ffmpeg(job, copy_cmd, info["duration"], "conversion", 0.0, 0.5)
    method = "flux recopiés sans perte"
    if rc != 0 or not out.is_file() or out.stat().st_size == 0:
        out.unlink(missing_ok=True)
        enc = [ffmpeg] + _BASE + ["-progress", "pipe:1", "-nostats", "-i", str(src)] + maps + ["-c:v", "libx264", "-crf", "18", "-preset", "medium", "-pix_fmt", "yuv420p"]
        if info["has_audio"]:
            enc += ["-c:a", "aac", "-b:a", "192k"]
        enc += (["-movflags", "+faststart"] if fmt == "mp4" else []) + [str(out)]
        rc, err = _run_ffmpeg(job, enc, info["duration"], "conversion", 0.5, 0.95)
        method = "ré-encodée (H.264 + AAC)"
        if rc != 0:
            raise ValueError("La conversion a échoué : " + (err.strip().splitlines() or ["erreur inconnue"])[-1][:300])
    ok, got, bad = _check_output(ffmpeg, out, info["duration"], want_audio=info["has_audio"], want_video=True)
    job["report"] += [f"Vidéo convertie en {fmt.upper()} ({method}).", (f"✓ Relu : durée {fmt_time(got, 1)} (source {fmt_time(info['duration'], 1)})." if ok else "⚠ " + bad)]
    return out, ok


def _tool_silences(job, params, src, name, info, workdir):
    ffmpeg = job["ffmpeg"]
    if not info["has_audio"]:
        raise ValueError("Ce fichier n'a pas de son : pas de silences à chercher.")
    key = (str(src), params["threshold_db"], params["min_silence"])
    cached = job.get("cache", {}).get(key) if isinstance(job.get("cache"), dict) else None
    silences = cached if cached is not None else detect_silences(ffmpeg, src, info["duration"], params["threshold_db"], params["min_silence"], job)
    if isinstance(job.get("cache"), dict):
        job["cache"][key] = silences
    keep, cuts, cut_total = plan_silence_cuts(info["duration"], silences, params["padding"])
    final = round(info["duration"] - cut_total, 3)
    job["silences"] = {"count": len(cuts), "found": len(silences), "total": round(cut_total, 2), "duration": round(info["duration"], 2), "final": round(final, 2),
                       "cuts": [[a, b] for a, b in cuts[:MAX_SILENCES_SHOWN]], "more": max(0, len(cuts) - MAX_SILENCES_SHOWN)}
    summary = (f"{len(cuts)} silence(s) à retirer (seuil {params['threshold_db']:g} dB, au moins {params['min_silence']:g} s) : "
               f"{fmt_time(cut_total, 1)} sur {fmt_time(info['duration'], 1)} ; durée finale {fmt_time(final, 1)}.") if cuts else \
              f"Aucun silence de {params['min_silence']:g} s ou plus à ce seuil ({params['threshold_db']:g} dB) : rien à couper."
    job["report"].append(summary)
    if params.get("detect_only") or not cuts:
        return None, True
    if not keep:
        raise ValueError("Tout le fichier est du silence à ce seuil : choisis un seuil plus bas (par exemple −45 dB).")
    job["progress"] = max(job["progress"], 0.5)
    if info["has_video"]:
        out = _cut_video_segments(job, src, info, keep, workdir)
        want_video = True
    else:
        fmt, ext = _out_ext_audio(Path(name).suffix, params["format"])
        out = Path(workdir) / ("resultat" + ext)
        expr = "+".join(f"between(t,{a:.3f},{b:.3f})" for a, b in keep)
        graph = f"aselect='{expr}',asetpts=N/SR/TB"
        base = [ffmpeg] + _BASE + ["-progress", "pipe:1", "-nostats", "-i", str(src), "-map", "0:a:0", "-vn"]
        tail = _audio_codec_args(fmt) + [str(out)]
        if len(graph) <= _EXPR_INLINE_MAX:
            variants = [base + ["-af", graph] + tail]
        else:
            script = Path(workdir) / "coupe.txt"
            script.write_text(graph, encoding="utf-8")
            variants = [base + arg + tail for arg in _filter_arg_variants("audio", script)]
        rc, err = 1, ""
        for cmd in variants:
            out.unlink(missing_ok=True)
            rc, err = _run_ffmpeg(job, cmd, final, "coupe", 0.5, 0.95)
            if rc == 0:
                break
        if rc != 0:
            raise ValueError("La coupe des silences a échoué : " + (err.strip().splitlines() or ["erreur inconnue"])[-1][:300])
        want_video = False
    tolerance = max(0.6, 0.03 * len(keep) + 0.01 * final)
    ok, got, bad = _check_output(ffmpeg, out, final, want_audio=True, want_video=want_video, tolerance=tolerance)
    job["report"].append((f"✓ Relu : durée {fmt_time(got, 1)} (attendu {fmt_time(final, 1)}), {len(cuts)} coupure(s)." if ok else "⚠ " + bad))
    return out, ok


def _cut_video_segments(job, src, info, keep, workdir):
    """Vidéo : chaque morceau gardé est ré-encodé séparément (coupe à l'image près, son et image restent synchrones), puis tout est recollé sans nouvelle perte."""
    ffmpeg = job["ffmpeg"]
    parts = []
    use_nvenc = _has_encoder(ffmpeg, "h264_nvenc")
    total = sum(b - a for a, b in keep) or 1.0
    done = 0.0
    for i, (a, b) in enumerate(keep):
        part = Path(workdir) / f"part{i:04d}.mp4"
        maps = ["-map", "0:v:0"] + (["-map", "0:a:0"] if info["has_audio"] else [])
        vcodec = (["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", "19", "-b:v", "0", "-pix_fmt", "yuv420p"] if use_nvenc
                  else ["-c:v", "libx264", "-crf", "18", "-preset", "veryfast", "-pix_fmt", "yuv420p"])
        acodec = ["-c:a", "aac", "-b:a", "192k", "-ar", str(info.get("rate") or 48000)] if info["has_audio"] else []
        cmd = [ffmpeg] + _BASE + ["-progress", "pipe:1", "-nostats", "-ss", _t(a), "-i", str(src), "-t", _t(b - a)] + maps + vcodec + acodec + [str(part)]
        before = done
        job["_span"] = max(b - a, 0.001)
        def on_line(line, _before=before, _len=b - a):
            m = re.match(r"out_time_(?:us|ms)=(\d+)", line)
            if m:
                frac = min(1.0, int(m.group(1)) / 1_000_000 / max(_len, 0.001))
                job["progress"] = min(0.95, 0.5 + 0.45 * (_before + frac * _len) / total)
        rc, err = _run_logged(cmd, EXPORT_TIMEOUT, on_line, job)
        if job.get("cancel"):
            raise InterruptedError()
        if rc != 0 and use_nvenc:                    # carte graphique indisponible : on retombe sur le processeur, pour tous les morceaux
            use_nvenc = False
            vcodec = ["-c:v", "libx264", "-crf", "18", "-preset", "veryfast", "-pix_fmt", "yuv420p"]
            cmd = [ffmpeg] + _BASE + ["-progress", "pipe:1", "-nostats", "-ss", _t(a), "-i", str(src), "-t", _t(b - a)] + maps + vcodec + acodec + [str(part)]
            rc, err = _run_logged(cmd, EXPORT_TIMEOUT, on_line, job)
            if job.get("cancel"):
                raise InterruptedError()
        if rc != 0 or not part.is_file() or part.stat().st_size == 0:
            raise ValueError(f"La coupe du morceau {i + 1} a échoué : " + (err.strip().splitlines() or ["erreur inconnue"])[-1][:300])
        parts.append(part)
        done += b - a
    listing = Path(workdir) / "liste.txt"
    listing.write_text("".join("file '" + p.name + "'\n" for p in parts), encoding="utf-8")
    out = Path(workdir) / "resultat.mp4"
    cmd = [ffmpeg] + _BASE + ["-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", "-movflags", "+faststart", str(out)]
    rc, err = _run_logged(cmd, EXPORT_TIMEOUT, None, job)
    if job.get("cancel"):
        raise InterruptedError()
    if rc != 0 or not out.is_file():
        raise ValueError("Le recollage des morceaux a échoué : " + (err.strip().splitlines() or ["erreur inconnue"])[-1][:300])
    for p in parts:
        p.unlink(missing_ok=True)
    return out


def _tool_normalize(job, params, src, name, info, workdir):
    ffmpeg = job["ffmpeg"]
    if not info["has_audio"]:
        raise ValueError("Ce fichier n'a pas de son à normaliser.")
    target, peak = params["target"], params["peak"]
    smooth = params.get("smooth", "off")
    pre = SMOOTH_FILTERS.get(smooth, "")
    job["report"].append(f"Niveau visé : {_lufs(target)}, crête maximale {peak:g} dBTP" + (f", lissage des écarts de volume : {SMOOTH_LABELS[smooth]}." if pre else "."))
    raw = measure_loudness(ffmpeg, src, job, target, peak, span=info["duration"])             # le son tel quel (« avant »)
    before = measure_loudness(ffmpeg, src, job, target, peak, span=info["duration"], pre=pre) if pre else raw   # après lissage : sert aux réglages de la 2e passe
    job["progress"] = 0.3
    rate = int(info.get("rate") or 44100)
    flt = (pre + f"loudnorm=I={target:g}:TP={peak:g}:LRA=11:measured_I={before['input_i']:g}:measured_LRA={before['input_lra']:g}:"
           f"measured_TP={before['input_tp']:g}:measured_thresh={before['input_thresh']:g}:offset={before['target_offset']:g}:linear=true:print_format=summary,aresample={rate}")
    if info["has_video"]:
        ext = Path(name).suffix.lower() if Path(name).suffix.lower() in (".mp4", ".mkv", ".mov", ".m4v") else ".mkv"
        out = Path(workdir) / ("resultat" + ext)
        cmd = [ffmpeg] + _BASE + ["-progress", "pipe:1", "-nostats", "-i", str(src), "-map", "0:v:0", "-map", "0:a:0", "-c:v", "copy", "-af", flt, "-c:a", "aac", "-b:a", "192k"] + \
              (["-movflags", "+faststart"] if ext in (".mp4", ".mov", ".m4v") else []) + [str(out)]
        note = "image recopiée sans perte, son ré-encodé en AAC"
    else:
        fmt, ext = _out_ext_audio(Path(name).suffix, params["format"])
        out = Path(workdir) / ("resultat" + ext)
        cmd = [ffmpeg] + _BASE + ["-progress", "pipe:1", "-nostats", "-i", str(src), "-map", "0:a:0", "-vn", "-af", flt] + _audio_codec_args(fmt) + [str(out)]
        note = fmt.upper()
    rc, err = _run_ffmpeg(job, cmd, info["duration"], "normalisation", 0.3, 0.8)
    if rc != 0:
        raise ValueError("La normalisation a échoué : " + (err.strip().splitlines() or ["erreur inconnue"])[-1][:300])
    after = measure_loudness(ffmpeg, out, job, target, peak, span=info["duration"])
    gap = abs(after["input_i"] - target)
    ok, got, bad = _check_output(ffmpeg, out, info["duration"], want_audio=True, want_video=info["has_video"])
    lines = [f"Volume mesuré : {_lufs(raw['input_i'])} avant, {_lufs(after['input_i'])} après (visé : {_lufs(target)}) — {note}."]
    if pre:
        lines.append("Écarts de volume (LRA) : %s LU avant, %s LU après (plus ce nombre est petit, plus le volume est régulier)." % (f"{raw['input_lra']:.1f}".replace(".", ","), f"{after['input_lra']:.1f}".replace(".", ",")))
    if gap <= 1.0 and ok:
        lines.append(f"✓ Relu : écart de {gap:.1f} LU avec le niveau visé, durée {fmt_time(got, 1)}.")
    else:
        why = bad or f"le volume obtenu s'écarte de {gap:.1f} LU du niveau visé (le son est peut-être trop dynamique pour monter plus haut sans dépasser {peak:g} dBTP)"
        lines.append("⚠ " + why + ".")
    job["report"] += lines
    return out, (gap <= 1.0 and ok)


_TOOL_FUNCS = {"convert": _tool_convert, "silences": _tool_silences, "normalize": _tool_normalize}


def _extract_selection(job, params, src, info, workdir, audio_only=False):
    """V1.2.0 : isole l'extrait sélectionné dans un fichier temporaire (le fichier d'origine n'est jamais touché), puis l'outil travaille sur cet extrait.
    Son : FLAC (sans perte). Vidéo : coupe à l'image près (même méthode que la coupe des silences). Retourne (fichier, infos relues)."""
    ffmpeg = job["ffmpeg"]
    a = float(params["sel_start"])
    b = min(float(params["sel_end"]), float(info["duration"]))
    if b - a < 0.3:
        raise ValueError("La sélection dépasse la fin du fichier (durée : " + fmt_time(info["duration"], 1) + ") : replace-la sur la forme d'onde.")
    job["step"] = "Extraction de la sélection"
    if info["has_video"] and not audio_only:
        made = _cut_video_segments(job, src, info, [(a, b)], workdir)
        out = Path(workdir) / "selection.mp4"
        made.replace(out)
    else:
        out = Path(workdir) / "selection.flac"
        cmd = [ffmpeg] + _BASE + ["-progress", "pipe:1", "-nostats", "-ss", _t(a), "-i", str(src), "-t", _t(b - a), "-map", "0:a:0", "-vn", "-c:a", "flac", str(out)]
        rc, err = _run_ffmpeg(job, cmd, b - a, "extraction", 0.0, 0.12)
        if rc != 0 or not out.is_file() or out.stat().st_size == 0:
            raise ValueError("L'extraction de la sélection a échoué : " + (err.strip().splitlines() or ["erreur inconnue"])[-1][:300])
    new = dict(info)
    new.update(probe(ffmpeg, out))
    job["step"] = ""
    job["report"].append(f"Traitement limité à la sélection : {fmt_time(a, 1)} → {fmt_time(b, 1)} ({fmt_time(b - a, 1)}).")
    return out, new, a


def _tool_thread(job, params, src, name, info):
    ffmpeg = job["ffmpeg"]
    workdir = Path(COUPE_TEMP) / ("outil_" + job["id"])
    out = None
    try:
        workdir.mkdir(parents=True, exist_ok=True)
        job["state"] = "running"
        label_name = name
        offset = 0.0
        if params.get("scope") == "selection":
            job["cache"] = None                                # l'extrait est temporaire : pas de cache de silences
            src, info, offset = _extract_selection(job, params, src, info, workdir, audio_only=bool(params.get("detect_only")))
            label_name = f"{Path(name).stem} (sélection {int(params['sel_start'])}s-{int(params['sel_end'])}s){Path(name).suffix}"
        out, verified = _TOOL_FUNCS[params["tool"]](job, params, src, name, info, workdir)
        if offset and isinstance(job.get("silences"), dict):
            job["silences"]["offset"] = round(offset, 3)
        if out is None:                                       # détection seule, ou rien à couper : pas de fichier
            job.update(state="done", progress=1.0)
            return
        if not out.is_file() or out.stat().st_size == 0:
            raise ValueError("Aucun fichier n'a été produit.")
        Path(COUPE_OUT).mkdir(parents=True, exist_ok=True)
        target = _unique(COUPE_OUT, _tool_out_name(label_name, params["tool"], params, out.suffix))
        shutil.move(str(out), str(target))
        job.update(name=target.name, bytes=target.stat().st_size, progress=1.0, state="done", kind=("video" if target.suffix.lower() in VIDEO_EXT else "audio"))
        job["verified"] = bool(verified)
        _journal("Atelier de coupe", "ok" if verified else "alerte", f"{ {'convert': 'Conversion', 'silences': 'Silences coupés', 'normalize': 'Volume normalisé'}[params['tool']] } : {target.name}",
                 " · ".join(job["report"])[:300])
        try:
            ctx = _CTX[0]
            if ctx is not None:
                ctx.garde_log("coupe:" + params["tool"], target.name, 1, ("vérifié" if verified else "⚠ non vérifié") + " : " + (job["report"][-1] if job["report"] else ""))
        except Exception:
            pass
    except InterruptedError:
        job["state"] = "cancelled"
        job["error"] = "Traitement annulé."
    except Exception as exc:
        job["state"] = "error"
        job["error"] = str(exc) or exc.__class__.__name__
        _journal("Atelier de coupe", "erreur", job["error"][:200])
    finally:
        job["elapsed_s"] = round(time.monotonic() - job["started"], 1)
        _wipe(workdir)


def start_tool(data, path_text=None):
    """Lance un outil sur le fichier ouvert (session) ou sur un chemin donné (chat, file d'attente). Renvoie l'identifiant de la tâche."""
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise RuntimeError(FFMPEG_HELP)
    params = parse_tool_params(data)
    cache = None
    if path_text:
        p = Path(str(path_text).strip().strip('"'))
        if not p.is_absolute() or not p.is_file():
            raise ValueError("Fichier introuvable : donne le chemin complet.")
        if p.suffix.lower() not in MEDIA_EXT:
            raise ValueError("Format non pris en charge : " + (p.suffix or "sans extension") + ".")
        src, name = p, p.name
        info = probe(ffmpeg, p)
    else:
        session = _current(str(data.get("session", "")))
        if session is None:
            raise ValueError("Ouvre d'abord un fichier.")
        if session["state"] != "ready":
            raise ValueError("Le fichier est encore en cours d'analyse.")
        src, name = session["source_path"], session["name"]
        info = {k: session.get(k) for k in ("duration", "has_audio", "has_video")}
        info.update(probe(ffmpeg, src))
        cache = session.setdefault("silence_cache", {})
    reason = _busy_reason()
    if reason:
        raise ToolBusy(reason.replace("Une découpe est en cours", "Un traitement est en cours"))
    job_id = datetime.now().strftime("%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:6]
    job = {"id": job_id, "state": "queued", "progress": 0.0, "note": "", "error": "", "name": "", "folder": str(COUPE_OUT), "bytes": 0, "kind": "audio",
           "cancel": False, "started": time.monotonic(), "elapsed_s": 0, "proc": None, "tool": params["tool"], "report": [], "silences": None,
           "ffmpeg": ffmpeg, "cache": cache, "verified": False, "source": str(src)}
    with _LOCK:
        _JOBS[job_id] = job
        for old in [k for k, j in _JOBS.items() if j["state"] not in ("queued", "running") and k != job_id][:-5]:
            _JOBS.pop(old, None)
    threading.Thread(target=_tool_thread, args=(job, params, src, name, info), daemon=True, name="coupe-outil").start()
    return job_id


# --------------------------------------------------------------------------------------------- fichiers cités dans le chat
_SEARCH_SKIP = {"windows", "program files", "program files (x86)", "appdata", "node_modules", "venv", "__pycache__", "$recycle.bin", "system volume information"}


def _media_roots():
    roots = [Path(COUPE_OUT)]
    home = Path.home()
    for sub in ("Videos", "Vidéos", "Music", "Musique", "Downloads", "Téléchargements", "Documents", "Desktop", "Bureau"):
        roots.append(home / sub)
    extra = os.environ.get("JARVIS_MEDIA_DIRS", "")
    for item in extra.split(os.pathsep):
        if item.strip():
            roots.append(Path(item.strip()))
    seen, out = set(), []
    for r in roots:
        try:
            key = str(r.resolve()).lower()
        except OSError:
            continue
        if key not in seen and r.is_dir():
            seen.add(key)
            out.append(r)
    return out


def _fold_name(text):
    t = unicodedata.normalize("NFKD", str(text).lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def find_media(text, roots=None, max_depth=3, limit=2000):
    """Fichiers son/vidéo dont le nom correspond à ce que dit l'utilisateur. Chemin complet accepté. Renvoie (liste de Path, message d'aide ou '')."""
    raw = str(text or "").strip().strip(" .,;:!?«»\"'")
    if re.match(r"^[A-Za-z]:[\\/]", raw) or raw.startswith("\\\\"):
        p = Path(raw)
        if p.is_file() and p.suffix.lower() in MEDIA_EXT:
            return [p], ""
        return [], "Je ne trouve pas ce fichier (ou ce n'est pas un son ou une vidéo)."
    words = [w for w in _fold_name(raw).split() if w not in ("le", "la", "les", "de", "du", "des", "d", "l", "un", "une", "fichier", "video", "film", "son", "audio", "musique", "enregistrement", "mon", "ma", "mes")]
    if not words:
        words = _fold_name(raw).split()                  # le nom est fait uniquement de mots courants (« Mon enregistrement ») : on les garde
    if not words:
        return [], "Dis-moi le nom du fichier (ou son chemin complet)."
    hits, scanned = [], 0
    exact = _fold_name(raw)
    for root in (roots if roots is not None else _media_roots()):
        stack = [(Path(root), 0)]
        while stack and scanned < limit * 20:
            folder, depth = stack.pop()
            try:
                with os.scandir(folder) as it:
                    for entry in it:
                        scanned += 1
                        try:
                            if entry.is_dir(follow_symlinks=False):
                                if depth < max_depth and entry.name.lower() not in _SEARCH_SKIP and not entry.name.startswith("."):
                                    stack.append((Path(entry.path), depth + 1))
                            elif entry.is_file() and Path(entry.name).suffix.lower() in MEDIA_EXT:
                                nm = _fold_name(Path(entry.name).stem)
                                full = _fold_name(entry.name)
                                if exact in (nm, full) or all(w in nm.split() or w in nm for w in words):
                                    hits.append(Path(entry.path))
                        except OSError:
                            continue
            except OSError:
                continue
    unique, seen = [], set()
    for h in hits:
        k = str(h).lower()
        if k not in seen:
            seen.add(k)
            unique.append(h)
    perfect = [h for h in unique if _fold_name(h.stem) == exact or _fold_name(h.name) == exact]
    if perfect:
        unique = perfect[:1] if len(perfect) == 1 else perfect
    return unique[:8], ""


# --------------------------------------------------------------------------------------------- contrat Jarvis
def init(ctx):
    _CTX[0] = ctx
    try:
        if Path(COUPE_TEMP).is_dir():
            for folder in Path(COUPE_TEMP).iterdir():
                if folder.is_dir():
                    _wipe(folder)
    except OSError:
        pass


def shutdown(ctx):
    cancel_export()
    for proc in list(_PROCS):
        try:
            proc.kill()
        except OSError:
            pass
    time.sleep(0.2)
    _close_session()
    try:
        if Path(COUPE_TEMP).is_dir():
            for folder in Path(COUPE_TEMP).iterdir():
                if folder.is_dir():
                    _wipe(folder)
    except OSError:
        pass


def busy():
    with _LOCK:
        return any(j["state"] in ("queued", "running") for j in _JOBS.values())


def jobs():
    """V1.2.2 : exports et outils en cours, pour le bandeau « Tâches en cours » de Jarvis (l'arrêt coupe les exports en cours)."""
    out = []
    try:
        with _LOCK:
            rows = [(j["id"], str(j.get("name") or ""), float(j.get("progress") or 0.0), str(j.get("note") or ""), str(j.get("tool") or ""))
                    for j in _JOBS.values() if j["state"] in ("queued", "running")]
        for jid, name, progress, note, tool in rows[:4]:
            detail = "%s — %d %%" % (name[-50:], int(round(max(0.0, min(1.0, progress)) * 100)))
            out.append({"id": str(jid), "titre": "✂ Atelier de coupe : " + ("outil « %s »" % tool if tool else "export"), "detail": detail + (" — " + note[:80] if note else ""),
                        "stop": "/api/mod/atelier_coupe/cancel", "stop_body": {}})
    except Exception:
        return out
    return out


def emergency_stop():
    """Arrêt d'urgence de Jarvis (« arrête tout », ⛔, Échap) : coupe les exports en cours."""
    try:
        return ["Atelier de coupe : export en cours"] if cancel_export() else []
    except Exception:
        return []


def _json(body):
    try:
        data = json.loads(body.decode("utf-8")) if body else {}
    except (ValueError, UnicodeDecodeError):
        raise ValueError("Corps JSON invalide.")
    if not isinstance(data, dict):
        raise ValueError("Corps JSON invalide.")
    return data


def _q(query, key, default=""):
    value = query.get(key) or [default]
    return value[0] if value else default


def handle(method, sub, query, body, ctx):
    _CTX[0] = ctx
    try:
        if method == "GET" and sub == "/status":
            ffmpeg = find_ffmpeg()
            return 200, {"installed": bool(ffmpeg), "help": "" if ffmpeg else FFMPEG_HELP, "folder": str(COUPE_OUT), "busy": busy(),
                         "nvenc": bool(ffmpeg and _has_encoder(ffmpeg, "h264_nvenc")), "session": _public(_current()),
                         "windows": hasattr(os, "startfile")}, None
        if method == "GET" and sub == "/session":
            session = _current()
            return (200, {"session": _public(session)}, None)
        if method == "GET" and sub == "/browse":
            return 200, browse(_q(query, "path")), None
        if method == "POST" and sub == "/open":
            if len(body) > MAX_UPLOAD_BYTES + 65536:
                return 413, {"error": "Le fichier dépasse 150 Mo : utilise « Choisir directement sur le disque »."}, None
            return 200, {"ok": True, "session": _public(open_upload(getattr(ctx, "content_type", ""), body))}, None
        if method == "POST" and sub == "/open_path":
            return 200, {"ok": True, "session": _public(open_path(_json(body).get("path")))}, None
        if method == "POST" and sub == "/close":
            reason = _busy_reason()
            if reason:
                return 409, {"error": reason}, None
            _close_session()
            return 200, {"ok": True}, None
        session = _current(_q(query, "session") or None) if method == "GET" and sub in ("/peaks", "/preview", "/frame") else None
        if method == "GET" and sub in ("/peaks", "/preview", "/frame"):
            if session is None:
                return 404, {"error": "Aucun fichier ouvert."}, None
            if session["state"] != "ready":
                return 409, {"error": "Le fichier est encore en cours d'analyse."}, None
            if sub == "/peaks":
                start = float(_q(query, "start", "0"))
                end = float(_q(query, "end", str(session["duration"])))
                return 200, {"peaks": peaks(session, start, end, int(float(_q(query, "n", "1000")))), "start": start, "end": end}, None
            if sub == "/preview":
                path = Path(session["dir"]) / "preview.mp3"
                if not session.get("preview") or not path.is_file():
                    return 404, {"error": "Pas de son à écouter dans ce fichier."}, None
                return 200, path.read_bytes(), "audio/mpeg"
            if not session["has_video"]:
                return 404, {"error": "Ce fichier n'a pas d'image."}, None
            jpeg = frame_jpeg(session, float(_q(query, "t", "0")))
            return (200, jpeg, "image/jpeg") if jpeg else (500, {"error": "Image illisible."}, None)
        if method == "POST" and sub == "/export":
            return 200, {"ok": True, "job": start_export(_json(body))}, None
        if method == "POST" and sub == "/tool":
            data = _json(body)
            return 200, {"ok": True, "job": start_tool(data, data.get("path") or None)}, None
        if method == "POST" and sub == "/cancel":
            return 200, {"ok": True, "cancelled": cancel_export()}, None
        if method == "GET" and sub == "/job":
            with _LOCK:
                job = _JOBS.get(_q(query, "id"))
            return (200, _job_public(job), None) if job else (404, {"error": "Découpe introuvable."}, None)
        if method == "GET" and sub == "/saved":
            return 200, {"saved": saved_list(), "folder": str(COUPE_OUT)}, None
        if method == "GET" and sub == "/savedfile":
            target = saved_file(_q(query, "name"))
            if target is None:
                return 404, {"error": "Fichier introuvable."}, None
            if target.stat().st_size > MAX_LISTEN_BYTES:
                return 413, {"error": "Fichier trop gros pour la page : ouvre-le depuis le dossier."}, None
            return 200, target.read_bytes(), MIME.get(target.suffix.lower(), "application/octet-stream")
        if method == "POST" and sub in ("/open_folder", "/open_result"):
            if sub == "/open_folder":
                Path(COUPE_OUT).mkdir(parents=True, exist_ok=True)
                _open_with_windows(COUPE_OUT)
            else:
                target = saved_file(_json(body).get("name"))
                if target is None:
                    return 404, {"error": "Fichier introuvable."}, None
                _open_with_windows(target)
            return 200, {"ok": True}, None
    except ToolBusy as exc:
        return 409, {"error": str(exc)}, None
    except ValueError as exc:
        return 400, {"error": str(exc)}, None
    except RuntimeError as exc:
        return 424, {"error": str(exc)}, None
    except OSError as exc:
        return 500, {"error": "Impossible : " + (exc.strerror or str(exc))}, None
    return 404, {"error": "Introuvable."}, None


# --------------------------------------------------------------------------------------------- commandes par le chat (V1.1.0)
_QCUR = [None]
_FMT_WORDS = "mp3|wav|flac|ogg|m4a|aac|mp4|mkv"
_POL = r"(?: s il te plait| stp| svp)?"
_PRE = r"^(?:jarvis )?(?:(?:peux|pourrais|pouvez)[ -](?:tu|vous) )?"
_DET = r"(?:la |le |l |mon |ma |mes |ces |cette |ce |un |une )?(?:video |fichier |film |clip |son |audio |musique |podcast |enregistrement |extrait )?"
_R_EXTRACT = re.compile(_PRE + r"(?:extrais|extraire|extrait|sors|sortir|recupere|recuperer)(?: moi)? (?:uniquement |seulement )?(?:l audio|le son|la piste audio|la bande son|la bande audio|la musique|la voix)(?: seul)? "
                        r"(?:de|d|du|depuis|dans|sur) " + _DET + r"(?P<f>.+?)(?: (?:en|au format|vers) (?:format )?(?P<fmt>mp3|wav|flac|ogg|m4a|aac))?" + _POL + "$")
_R_CONVERT = re.compile(_PRE + r"(?:convertis|convertir|transforme|transformer|exporte|exporter)(?: moi)? " + _DET + r"(?P<f>.+?) (?:en|vers|au format) (?:format )?(?P<fmt>" + _FMT_WORDS + r")" + _POL + "$")
_R_SILENCE = re.compile(_PRE + r"(?:coupe|couper|supprime|supprimer|enleve|enlever|retire|retirer|vire|virer|elimine|eliminer)(?: moi)? (?:tous )?(?:les |des )?(?:silences?|blancs|temps morts)(?P<rest> .*)?" + _POL + "$")
_R_NORM = re.compile(_PRE + r"(?P<v>normalise|normaliser|uniformise|uniformiser|egalise|egaliser|equilibre|equilibrer|harmonise|harmoniser|lisse|lisser|adoucis|adoucir)(?: moi)? (?:le |la |l )?(?:volume|son|niveau sonore|niveau|audio) "
                     r"(?:de |d |du |dans |sur )" + _DET + r"(?P<f>.+?)(?: (?:a|autour de|vers|sur) (?P<lufs>-?\d{1,2}) ?(?:lufs|db)?)?" + _POL + "$")
_CHAT_FIRST = (r"^(?:jarvis )?(?:(?:peux|pourrais|pouvez)[ -](?:tu|vous) )?(?:(?:extrais|extraire|extrait|sors|sortir|recupere|recuperer)(?: moi)? (?:uniquement |seulement )?"
               r"(?:l audio|le son|la piste audio|la bande son|la bande audio|la musique|la voix)\b|(?:convertis|convertir|transforme|transformer|exporte|exporter)\b.*\b(?:" + _FMT_WORDS + r")\b|"
               r"(?:coupe|couper|supprime|supprimer|enleve|enlever|retire|retirer|vire|virer|elimine|eliminer)(?: moi)? (?:tous )?(?:les |des )?(?:silences?|blancs|temps morts)\b|"
               r"(?:normalise|normaliser|uniformise|uniformiser|egalise|egaliser|equilibre|equilibrer|harmonise|harmoniser|lisse|lisser|adoucis|adoucir)(?: moi)? (?:le |la |l )?(?:volume|son|niveau sonore|niveau|audio)\b.*\b(?:de|d|du|dans|sur)\b)")
MODULE["chat_first"] = _CHAT_FIRST


def _fold_chat(text):
    t = unicodedata.normalize("NFKD", str(text or "").lower().replace("’", "'"))
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = re.sub(r"[^a-z0-9.,\-:\\/' ]+", " ", t).replace("'", " ")
    t = re.sub(r"(?<=[a-z])-(?=[a-z])", " ", t)
    return re.sub(r"\s+", " ", t).strip().rstrip(".!?, ")


def _fr(x):
    return ("%g" % x).replace(".", ",")


def _chat_file(original, folded_name):
    """(chemin | None, message). Chemin complet cité dans la phrase, sinon recherche par nom dans les dossiers habituels."""
    if _fold_name(folded_name) in ("video", "fichier", "film", "son", "audio", "musique", "podcast", "enregistrement", "clip", "ce fichier", "cette video", "cet enregistrement", "ce film"):
        session = _current()
        if session and session.get("state") == "ready":
            return Path(session["source_path"]), ""
        return None, "Quel fichier ? Donne son nom (par exemple interview.mp4) ou son chemin complet."
    exts = "|".join(e.lstrip(".") for e in sorted(MEDIA_EXT))
    m = re.search(r'([A-Za-z]:[\\/][^"«»<>|?*\r\n]+?\.(?:' + exts + r'))', str(original), flags=re.I)
    if m:
        found, hint = find_media(m.group(1))
    else:
        found, hint = find_media(folded_name)
    if len(found) == 1:
        return found[0], ""
    if not found:
        return None, (hint or "Je ne trouve pas « " + str(folded_name).strip() + " » dans tes dossiers habituels (Vidéos, Musique, Téléchargements, Documents, Bureau, découpes).") + \
            " Donne-moi le chemin complet (par exemple D:\\Videos\\film.mp4), ou ouvre le fichier dans la fenêtre ✂ Atelier de coupe."
    lines = [f"{i}. {p}" for i, p in enumerate(found[:5], 1)]
    return None, "J'ai trouvé plusieurs fichiers :\n" + "\n".join(lines) + "\nRedis la commande avec le chemin complet de celui que tu veux."


def _chat_task(tool, path, **opts):
    """(réponse, tâche) pour la file d'attente de Jarvis, ou (message d'erreur, None)."""
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        return FFMPEG_HELP, None
    try:
        info = probe(ffmpeg, path)
    except ValueError as exc:
        return "Je ne peux pas lire « " + Path(path).name + " » : " + str(exc), None
    except Exception as exc:
        return "Je ne peux pas lire « " + Path(path).name + " » : " + exc.__class__.__name__, None
    params = {"tool": tool, "path": str(path)}
    params.update(opts)
    try:
        parsed = parse_tool_params(params)
    except ValueError as exc:
        return str(exc), None
    name = Path(path).name
    tail = f"\n• Le fichier d'origine n'est pas touché ; le résultat ira dans {COUPE_OUT} et sera relu (durée" + (", volume mesuré avant et après" if tool == "normalize" else "") + ")."
    champs = {"cpToolPath": str(path), "cpToolSel": tool}
    if tool == "convert":
        fmt = parsed["format"]
        if fmt in AUDIO_FORMATS and not info["has_audio"]:
            return "« " + name + " » n'a pas de son à extraire.", None
        if fmt in VIDEO_TARGETS and not info["has_video"]:
            return "« " + name + " » n'a pas d'image : choisis un format de son (mp3, wav, flac, ogg, m4a).", None
        if fmt in VIDEO_TARGETS and Path(path).suffix.lower() == VIDEO_TARGETS[fmt]:
            return "« " + name + " » est déjà en " + fmt.upper() + " : rien à convertir.", None
        if fmt in AUDIO_FORMATS:
            what = ("extraire la piste audio de" if info["has_video"] else "convertir") + f" « {name} » en {fmt.upper()}" + (f" ({parsed['bitrate']} kb/s)" if fmt in ("mp3", "m4a") else "")
        else:
            what = f"convertir « {name} » en {fmt.upper()} (flux recopiés sans perte si possible, sinon ré-encodés)"
        champs.update(cpTFmt=fmt, cpTBr=str(parsed["bitrate"]))
    elif tool == "silences":
        if not info["has_audio"]:
            return "« " + name + " » n'a pas de son : pas de silences à couper.", None
        what = (f"couper les silences de « {name} » (silences d'au moins {_fr(parsed['min_silence'])} s sous {_fr(parsed['threshold_db'])} dB, "
                f"{_fr(parsed['padding'])} s de marge gardée autour de la parole)")
        if info["has_video"]:
            what += "\n• Vidéo : coupe à l'image près, ré-encodage (plus lent que pour un son seul)."
        champs.update(cpTThr=str(parsed["threshold_db"]), cpTMin=str(parsed["min_silence"]), cpTPad=str(parsed["padding"]))
    else:
        if not info["has_audio"]:
            return "« " + name + " » n'a pas de son à normaliser.", None
        what = f"normaliser le volume de « {name} » à {_fr(parsed['target'])} LUFS (crête maximale {_fr(parsed['peak'])} dBTP)"
        if parsed.get("smooth", "off") != "off":
            what += f", avec lissage {SMOOTH_LABELS[parsed['smooth']]} des écarts de volume"
        if info["has_video"]:
            what += "\n• L'image est recopiée sans perte ; seul le son est ré-encodé (AAC)."
        champs.update(cpTLufs=str(int(parsed["target"])) if float(parsed["target"]).is_integer() else str(parsed["target"]), cpTSmooth=parsed.get("smooth", "off"))
    recap = "J'ai compris : " + what + "." + tail
    return recap, {"titre": ("✂ " + what.split("\n")[0])[:60], "resume": recap, "params": params, "champs": champs}


def chat(ctx, cid, message):
    """Commandes par le chat : extraire l'audio, convertir, couper les silences, normaliser le volume. Reconnaissance déterministe, récap puis OK / Modifier / Annuler."""
    f = _fold_chat(message)
    if not f or len(f) > 220:
        return None
    tail_fmt = re.search(r" (?:en|au format|vers) (?:format )?(mp3|wav|flac|ogg|m4a|aac|mp4|mkv)$", f)
    m = _R_EXTRACT.match(f[:tail_fmt.start()] if tail_fmt else f)
    if m:
        fmt = (tail_fmt.group(1) if tail_fmt else "mp3").replace("aac", "m4a")
        if fmt in VIDEO_TARGETS:
            fmt = "mp3"
        path, why = _chat_file(message, m.group("f"))
        if path is None:
            return {"reply": why}
        reply, task = _chat_task("convert", path, format=fmt)
        return {"reply": reply, "tache": task} if task else {"reply": reply}
    m = _R_CONVERT.match(f)
    if m:
        fmt = m.group("fmt").replace("aac", "m4a")
        if m.group("f").strip() in ("windows", "le pc", "l ordinateur"):
            return None
        path, why = _chat_file(message, m.group("f"))
        if path is None:
            return {"reply": why}
        reply, task = _chat_task("convert", path, format=fmt)
        return {"reply": reply, "tache": task} if task else {"reply": reply}
    m = _R_SILENCE.match(f)
    if m:
        rest = (m.group("rest") or "").strip()
        opts = {}
        t = re.search(r"\bseuil (?:de |a |sous )?(-?\d{1,2})(?:[.,]\d+)? ?(?:db|decibels?)?", rest)
        if t:
            opts["threshold_db"] = -abs(float(t.group(1)))
            rest = rest.replace(t.group(0), " ")
        d = re.search(r"\b(?:de plus de|d au moins|plus longs? que|superieurs? a|plus de|au moins) (\d+(?:[.,]\d+)?) ?(?:s|sec|secondes?)\b", rest)
        if d:
            opts["min_silence"] = float(d.group(1).replace(",", "."))
            rest = rest.replace(d.group(0), " ")
        rest = re.sub(r"\s+(?:avec|et|pour)(?: (?:un|une|le|la|les))?\s*$", " ", " " + rest).strip()
        mf = re.match(r"^(?:de|d|du|dans|sur|a la fin de) " + _DET + r"(?P<f>.+)$", rest) if rest else None
        if mf and mf.group("f").strip():
            path, why = _chat_file(message, mf.group("f"))
            if path is None:
                return {"reply": why}
        else:
            session = _current()
            if session and session.get("state") == "ready":
                path = Path(session["source_path"])
            else:
                return {"reply": "Quel fichier ? Dis par exemple « coupe les silences de interview.mp4 », ou ouvre-le d'abord dans la fenêtre ✂ Atelier de coupe."}
        try:
            reply, task = _chat_task("silences", path, **opts)
        except Exception as exc:
            return {"reply": "Je n'ai pas pu préparer la coupe : " + str(exc)}
        return {"reply": reply, "tache": task} if task else {"reply": reply}
    lufs = re.search(r" (?:a|autour de|vers|sur) (-?\d{1,2})(?: ?lufs| ?db)?$", f)
    m = _R_NORM.match(f[:lufs.start()] if lufs else f)
    if m:
        opts = {}
        if re.match(r"lisse|lisser|adoucis|adoucir", m.group("v")):
            opts["smooth"] = "soft"                               # « lisse le volume de … » : normalisation avec lissage doux
        if lufs:
            opts["target"] = -abs(float(lufs.group(1)))
        if m.group("f").strip() in ("windows", "le pc", "l ordinateur", "ordinateur", "pc", "du pc", "de windows"):
            return None                                           # le volume de Windows : affaire du module Écran
        path, why = _chat_file(message, m.group("f"))
        if path is None:
            return {"reply": why}
        reply, task = _chat_task("normalize", path, **opts)
        return {"reply": reply, "tache": task} if task else {"reply": reply}
    return None


# ---- liste d'attente de Jarvis : une tâche à la fois, dans l'ordre
def queue_check(params):
    try:
        parse_tool_params(params)
    except ValueError as exc:
        return False, str(exc)
    p = Path(str(params.get("path") or ""))
    if not p.is_absolute() or not p.is_file():
        return False, "Fichier introuvable : " + str(p)
    if not find_ffmpeg():
        return False, FFMPEG_HELP
    return True, ""


def queue_run(ctx, params):
    _CTX[0] = ctx
    try:
        _QCUR[0] = start_tool(params, params.get("path"))
        return "ok", "Traitement lancé."
    except ToolBusy as exc:
        return "occupe", str(exc)
    except (ValueError, RuntimeError) as exc:
        return "refuse", str(exc)


def queue_poll(ctx):
    with _LOCK:
        job = _JOBS.get(_QCUR[0])
    if not job:
        return {"etat": "echec", "message": "Tâche introuvable."}
    if job["state"] in ("queued", "running"):
        return {"etat": "en_cours", "message": f"En cours… {round(job['progress'] * 100)} %"}
    if job["state"] == "done":
        lines = " ".join(job.get("report") or [])
        if job.get("name"):
            return {"etat": "termine", "message": f"Terminé : {job['name']} (dans {job['folder']}). {lines}".strip()}
        return {"etat": "termine", "message": ("Terminé, aucun fichier produit. " + lines).strip()}
    if job["state"] == "cancelled":
        return {"etat": "annule", "message": "Traitement annulé."}
    return {"etat": "echec", "message": job.get("error") or "Le traitement a échoué."}


def queue_cancel(ctx):
    return cancel_export()


def installs():
    """V8.81 : ce qui est installé pour ce module."""
    found = find_ffmpeg()
    if found:
        return [("ok", "ffmpeg trouvé : " + str(found))]
    return [("probleme", "ffmpeg introuvable : lance Installer_ffmpeg.bat, puis relance Jarvis.")]


def self_test():
    """Sans ffmpeg ni disque : la logique doit être saine."""
    assert parse_time("00:05.94") == 5.94 and parse_time("1:02:03") == 3723.0 and parse_time("83,5") == 83.5
    for bad in ("", "a:b", "1:2:3:4", "-3"):
        try:
            parse_time(bad)
        except ValueError:
            continue
        raise AssertionError("doit refuser " + repr(bad))
    assert fmt_time(5.94) == "00:05.94" and fmt_time(3723.5) == "1:02:03.50" and fmt_time(59.999) == "01:00.00" and fmt_time(72, 0) == "01:12"
    assert plan_segments(100, 10, 30, "keep") == [(10.0, 30.0)]
    assert plan_segments(100, 10, 30, "remove") == [(0.0, 10.0), (30.0, 100.0)]
    assert plan_segments(100, 0, 30, "remove") == [(30.0, 100.0)] and plan_segments(100, 70, 100, "remove") == [(0.0, 70.0)]
    for bad in ((100, 5, 5, "keep"), (100, 0, 100, "remove"), (0, 1, 2, "keep")):
        try:
            plan_segments(*bad)
        except ValueError:
            continue
        raise AssertionError("doit refuser " + repr(bad))
    info = parse_probe("  Duration: 00:01:12.34, start: 0.0\n  Stream #0:0: Audio: mp3, 44100 Hz\n  Stream #0:1: Video: mjpeg, 600x600 (attached pic)\n")
    assert info["duration"] == 72.34 and info["has_audio"] and not info["has_video"], "la pochette n'est pas une vidéo"
    vid = parse_probe("  Duration: 00:00:10.00\n  Stream #0:0(und): Video: h264 (High), yuv420p, 1920x1080 [SAR 1:1], 25 fps\n  Stream #0:1(und): Audio: aac\n")
    assert vid["has_video"] and (vid["width"], vid["height"]) == (1920, 1080)
    assert decide(vid, ".mp4", {"kind": "video"})["copy"] is True
    assert decide(vid, ".mp4", {"kind": "video", "fade_in": True})["copy"] is False, "les fondus obligent à ré-encoder"
    assert decide(vid, ".mp4", {"kind": "video", "precision": "precise"})["ext"] == ".mp4"
    assert decide(info, ".mp3", {"format": "orig"})["copy"] is True and decide(info, ".mp3", {"format": "wav"})["ext"] == ".wav"
    assert decide(info, ".wma", {"format": "orig", "fade_in": True})["fmt"] == "mp3"
    assert saved_file("../x.mp4") is None and saved_file("a.exe") is None and saved_file("") is None
    assert _safe_stem('a<b>:c?.mp3') == "a_b__c_" or _safe_stem('a<b>:c?.mp3').startswith("a_b")
    assert output_name("Mon film.mkv", "keep", 5, 51, ".mkv") == "Mon film - coupé 00m05s-00m51s.mkv"
    boundary = "xyz"
    sample = ("--xyz\r\nContent-Disposition: form-data; name=\"file\"; filename=\"a.mp3\"\r\nContent-Type: audio/mpeg\r\n\r\nDATA\r\n--xyz--\r\n").encode()
    assert _parse_upload("multipart/form-data; boundary=" + boundary, sample) == ("a.mp3", b"DATA")
    cmd = build_encode_cmd("ffmpeg", "in.mp3", "out.mp3", {"has_audio": True, "has_video": False}, [(0.0, 10.0), (20.0, 60.0)],
                           {"kind": "audio", "fmt": "mp3", "ext": ".mp3"}, {"fade_in": True, "fade_out": True, "fade_s": 2})
    assert "-filter_complex" in cmd and "acrossfade" in cmd[cmd.index("-filter_complex") + 1] and "afade=t=out" in cmd[cmd.index("-filter_complex") + 1]
    assert abs(output_duration([(0.0, 10.0), (20.0, 60.0)], "audio", False) - 49.98) < 1e-6
    # V1.1.0 : outils
    assert parse_silences("[silencedetect @ 0x1] silence_start: 2\n[silencedetect @ 0x1] silence_end: 3.5 | silence_duration: 1.5\n[silencedetect @ 0x1] silence_start: 7.2\n", 9.0) == [(2.0, 3.5), (7.2, 9.0)]
    keep, cuts, total = plan_silence_cuts(10.0, [(2.0, 3.5), (7.2, 10.0)], 0.15)
    assert cuts == [(2.15, 3.35), (7.35, 10.0)] and total == 3.85 and keep == [(0.0, 2.15), (3.35, 7.35)], (keep, cuts, total)
    assert plan_silence_cuts(10.0, [(0.0, 1.0)], 0.2)[1] == [(0.0, 0.8)], "le début du fichier est rogné à ras"
    assert plan_silence_cuts(10.0, [(4.0, 4.2)], 0.15)[1] == [], "un silence trop court pour être coupé après la marge est gardé"
    lm = parse_loudnorm('{\n "input_i" : "-22.40",\n "input_tp" : "-6.0",\n "input_lra" : "0.10",\n "input_thresh" : "-32.5",\n "output_i" : "-16.0",\n "target_offset" : "0.05"\n}')
    assert lm["input_i"] == -22.4 and lm["target_offset"] == 0.05
    for bad in ('{"input_i" : "-inf", "input_tp" : "-inf", "input_lra" : "0", "input_thresh" : "-70", "target_offset" : "0"}', "rien"):
        try:
            parse_loudnorm(bad)
        except ValueError:
            continue
        raise AssertionError("doit refuser une mesure silencieuse ou absente")
    p1 = parse_tool_params({"tool": "convert", "format": "MP3", "bitrate": "256"})
    assert p1["format"] == "mp3" and p1["bitrate"] == 256 and parse_tool_params({"tool": "silences"})["threshold_db"] == -35
    for bad in ({"tool": "rm"}, {"tool": "convert", "format": "exe"}, {"tool": "silences", "threshold_db": -5}, {"tool": "normalize", "target": 0}, {"tool": "silences", "format": "x"}):
        try:
            parse_tool_params(bad)
        except ValueError:
            continue
        raise AssertionError("doit refuser " + repr(bad))
    assert _audio_codec_args("mp3", 320)[-1] == "320k" and _out_ext_audio(".wma", "orig") == ("mp3", ".mp3") and _out_ext_audio(".flac", "orig") == ("flac", ".flac")
    assert _R_SILENCE.match(_fold_chat("Coupe les silences de interview.mp4")) and _R_NORM.match(_fold_chat("Normalise le volume de interview")) and not _R_NORM.match(_fold_chat("Baisse le volume"))
    assert re.search(MODULE["chat_first"], _fold_chat("Peux-tu extraire l'audio de la vidéo")) and not re.search(MODULE["chat_first"], _fold_chat("Coupe le son"))


# --------------------------------------------------------------------------------------------- page
def body_html():
    return r"""
<style>
.cp-wave{position:relative;height:140px;background:#0a0f18;border:1px solid var(--line);border-radius:10px;overflow:hidden;touch-action:none;user-select:none;cursor:pointer}
.cp-wave canvas{position:absolute;left:0;top:0;width:100%;height:100%}
.cp-sel{position:absolute;top:0;bottom:0;background:rgba(90,150,255,.22);pointer-events:none}
.cp-sel.remove{background:rgba(255,100,100,.25)}
.cp-h{position:absolute;top:0;bottom:0;width:14px;margin-left:-7px;cursor:ew-resize;z-index:3;display:flex;align-items:center;justify-content:center;outline:none}
.cp-h::before{content:"";position:absolute;top:0;bottom:0;left:6px;width:2px;background:#f5c542}
.cp-h span{position:relative;width:12px;height:26px;border-radius:4px;background:#f5c542;color:#000;font-size:10px;line-height:26px;text-align:center;font-weight:700}
.cp-h:focus span{box-shadow:0 0 0 2px #fff}
.cp-head{position:absolute;top:0;bottom:0;width:2px;margin-left:-1px;background:#fff;pointer-events:none;z-index:2}
.cp-row{display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin:8px 0}
.cp-row input[type=text]{width:92px;background:#0d1420;color:var(--text);border:1px solid var(--line);border-radius:8px;padding:6px 8px;font:inherit;font-size:13px;text-align:center}
.cp-row input[type=number]{width:64px;background:#0d1420;color:var(--text);border:1px solid var(--line);border-radius:8px;padding:6px 8px;font:inherit;font-size:13px}
.cp-row select{background:#0d1420;color:var(--text);border:1px solid var(--line);border-radius:8px;padding:6px 8px;font:inherit;font-size:13px}
.cp-clock{font-variant-numeric:tabular-nums;color:var(--muted);font-size:13px}
.cp-final{font-weight:600}
.cp-frames{display:flex;gap:10px;flex-wrap:wrap}.cp-frames figure{margin:0;font-size:11px;color:var(--muted)}.cp-frames img{display:block;width:160px;border-radius:8px;background:#0a0f18;min-height:60px}
.cp-list .voice-item{margin-top:6px}
.cp-bar{height:8px;border-radius:5px;background:#0d1420;border:1px solid var(--line);overflow:hidden;margin-top:6px}.cp-bar>div{height:100%;width:0;background:#74b7ff;transition:width .3s}
.cp-browse{max-height:230px;overflow:auto;border:1px solid var(--line);border-radius:10px;margin-top:6px}
.cp-browse div{padding:6px 10px;font-size:13px;cursor:pointer;border-bottom:1px solid #1c2636}.cp-browse div:hover{background:#16233a}
.cp-tool{margin:6px 0}
</style>
<p class="modal-intro">Outil indépendant de la discussion. Choisis un son ou une vidéo, place le début et la fin sur la forme d'onde, puis exporte l'extrait (ou le fichier sans la sélection) ; ou utilise les outils du bas : extraire l'audio / convertir, couper les silences, normaliser le volume. Tout se passe sur ce PC ; ton fichier d'origine n'est jamais modifié.</p>
<section class="panel-card">
 <h3>1 · Choisir le fichier</h3>
 <div id="cpEngine" class="panel-status">Vérification de ffmpeg…</div>
 <div class="field"><label for="cpFile">Son ou vidéo, tous formats (150 Mo maximum par envoi)</label><input id="cpFile" type="file" accept="audio/*,video/*,.mkv,.avi,.wmv,.flv,.ts,.mts,.m2ts,.wma,.opus,.aac,.ac3,.mka,.vob"></div>
 <details id="cpBrowseBox"><summary style="cursor:pointer">Fichier trop gros ? Le choisir directement sur le disque</summary>
  <div class="cp-row"><input id="cpPath" type="text" style="width:min(520px,100%)" placeholder="Chemin complet, ex. D:\Videos\film.mp4"><button id="cpPathGo" class="iconbtn" type="button">Ouvrir ce chemin</button></div>
  <div class="tiny-note">Ou navigue : clique un dossier pour entrer, un fichier pour l'ouvrir.</div>
  <div id="cpBrowse" class="cp-browse"></div>
 </details>
 <div id="cpStatus" class="panel-status"></div>
</section>
<section class="panel-card hidden" id="cpEditor" style="margin-top:10px">
 <h3 id="cpTitle">2 · Régler la coupe</h3>
 <div id="cpWave" class="cp-wave" aria-label="Forme d'onde">
  <canvas id="cpCanvas"></canvas><div id="cpSel" class="cp-sel"></div><div id="cpHead" class="cp-head"></div>
  <div id="cpH0" class="cp-h" role="slider" tabindex="0" aria-label="Début de la coupe"><span>⋮</span></div>
  <div id="cpH1" class="cp-h" role="slider" tabindex="0" aria-label="Fin de la coupe"><span>⋮</span></div>
 </div>
 <div class="cp-row">
  <button id="cpPlay" class="iconbtn" type="button" title="Lire / pause">▶</button>
  <button id="cpPlaySel" class="iconbtn" type="button">▶ Écouter la sélection</button>
  <span id="cpClock" class="cp-clock">00:00 / 00:00</span>
  <span style="flex:1"></span>
  <button id="cpZoomIn" class="iconbtn" type="button" title="Zoom avant">🔍＋</button><button id="cpZoomOut" class="iconbtn" type="button" title="Zoom arrière">🔍－</button>
  <button id="cpZoomSel" class="iconbtn" type="button">Zoom sur la sélection</button><button id="cpZoomAll" class="iconbtn" type="button">Tout voir</button>
 </div>
 <div class="cp-row">
  <label for="cpStart">Coupé de</label><input id="cpStart" type="text" inputmode="decimal" value="00:00.00"><label for="cpEnd">à</label><input id="cpEnd" type="text" inputmode="decimal" value="00:00.00">
  <span id="cpSelLen" class="tiny-note"></span>
 </div>
 <div class="tiny-note">Astuce : clique dans la forme d'onde pour placer le curseur de lecture ; avec une poignée sélectionnée, les flèches ← → décalent de 0,1 s (Maj : 1 s).</div>
 <div id="cpFramesBox" class="cp-frames hidden" style="margin-top:8px"><figure><img id="cpFrame0" alt="Image au début"><figcaption>Image au début</figcaption></figure><figure><img id="cpFrame1" alt="Image à la fin"><figcaption>Image à la fin</figcaption></figure></div>
 <hr class="modal-divider">
 <h3>3 · Exporter</h3>
 <div class="cp-row">
  <label><input type="radio" name="cpMode" value="keep" checked> Extrait sélectionné</label>
  <label><input type="radio" name="cpMode" value="remove"> Supprimer la sélection</label>
 </div>
 <div class="cp-row">
  <label><input id="cpFadeIn" type="checkbox"> Fondu</label><label><input id="cpFadeOut" type="checkbox"> Disparaître</label>
  <label class="tiny-note" for="cpFadeS">durée</label><input id="cpFadeS" type="number" min="0.1" max="30" step="0.1" value="1.5"><span class="tiny-note">s</span>
 </div>
 <div id="cpVideoOpts" class="cp-row hidden">
  <label for="cpKind">Sortie</label><select id="cpKind"><option value="video">🎬 Vidéo</option><option value="audio">🔊 Son seulement</option></select>
  <label for="cpPrec" id="cpPrecL">Coupe</label><select id="cpPrec"><option value="fast">Rapide (sans ré-encoder)</option><option value="precise">Précise (ré-encode, plus lent)</option></select>
 </div>
 <div id="cpFmtRow" class="cp-row"><label for="cpFmt">Format</label><select id="cpFmt"><option value="mp3">MP3</option><option value="wav">WAV</option><option value="flac">FLAC</option><option value="ogg">OGG</option><option value="m4a">M4A (AAC)</option><option value="orig">Même format que l'original</option></select></div>
 <div id="cpNote" class="tiny-note"></div>
 <div class="cp-row"><span id="cpFinal" class="cp-final"></span><span style="flex:1"></span>
  <button id="cpExport" class="primary-small" type="button">✂ Exporter</button><button id="cpCancel" class="iconbtn hidden" type="button">⏹ Annuler</button></div>
 <div class="cp-bar hidden" id="cpBarBox"><div id="cpBar"></div></div>
 <div id="cpExportStatus" class="panel-status"></div>
 <div id="cpResult"></div>
</section>
<section class="panel-card hidden" id="cpTools" style="margin-top:10px">
 <h3>4 · Outils sur ce fichier <span class="tiny-note">(le fichier d'origine n'est jamais modifié)</span></h3>
 <div class="cp-row"><label for="cpToolSel">Outil</label><select id="cpToolSel"><option value="convert">🔁 Extraire l'audio / convertir</option><option value="silences">🤫 Couper les silences</option><option value="normalize">🔊 Normaliser le volume</option></select></div>
 <div class="cp-row"><label><input type="radio" name="cpTScope" value="all" checked> Sur tout le fichier</label><label><input type="radio" name="cpTScope" value="selection"> Dans la sélection <span id="cpTScopeLbl" class="tiny-note"></span></label></div>
 <div class="tiny-note" id="cpTScopeNote"></div>
 <div id="cpT_convert" class="cp-tool">
  <div class="cp-row"><label for="cpTFmt">Vers</label><select id="cpTFmt"></select><label for="cpTBr">Débit</label><select id="cpTBr"><option value="128">128</option><option value="192" selected>192</option><option value="256">256</option><option value="320">320</option></select><span class="tiny-note">kb/s (MP3 et M4A)</span></div>
  <div class="tiny-note">Une vidéo vers un son = on extrait la piste audio. Une vidéo vers MP4 / MKV = les flux sont recopiés sans perte quand c'est possible, sinon ré-encodés.</div>
 </div>
 <div id="cpT_silences" class="cp-tool hidden">
  <div class="cp-row"><label for="cpTThr">Seuil</label><input id="cpTThr" type="number" min="-80" max="-10" step="1" value="-35"><span class="tiny-note">dB (plus bas = ne coupe que les silences très calmes)</span></div>
  <div class="cp-row"><label for="cpTMin">Silence d'au moins</label><input id="cpTMin" type="number" min="0.1" max="10" step="0.1" value="0.6"><span class="tiny-note">s</span><label for="cpTPad">Marge gardée</label><input id="cpTPad" type="number" min="0" max="1" step="0.05" value="0.15"><span class="tiny-note">s autour de la parole</span></div>
  <div class="cp-row"><button id="cpTDetect" class="iconbtn" type="button">🔎 Voir les silences (sans rien couper)</button></div>
  <div id="cpTSilList" class="tiny-note"></div>
  <div class="tiny-note">Une vidéo est coupée à l'image près en ré-encodant : c'est plus lent qu'un son seul.</div>
 </div>
 <div id="cpT_normalize" class="cp-tool hidden">
  <div class="cp-row"><label for="cpTLufs">Niveau visé</label><select id="cpTLufs"><option value="-16" selected>−16 LUFS · voix, podcast, vidéo en ligne</option><option value="-14">−14 LUFS · musique, plateformes de diffusion</option><option value="-23">−23 LUFS · norme télévision (EBU R128)</option></select></div>
  <div class="cp-row"><label for="cpTSmooth">Lisser les écarts de volume</label><select id="cpTSmooth"><option value="off" selected>Non : un seul réglage pour tout le fichier</option><option value="soft">Doux : voix qui varient un peu</option><option value="strong">Fort : passages très forts et très faibles</option></select></div>
  <div class="tiny-note">Mesure le volume, puis l'ajuste en deux passes sans écrêter. Sans lissage, tout le fichier est monté ou baissé du même niveau (un fichier déjà régulier change peu) ; avec lissage, le volume est ajusté petit à petit. Le lissage fort peut relever le souffle dans les pauses. Pour une vidéo, l'image est recopiée sans perte.</div>
 </div>
 <div id="cpTOutRow" class="cp-row"><label for="cpTOut">Format du fichier produit</label><select id="cpTOut"><option value="orig">Même format que l'origine</option><option value="mp3">MP3</option><option value="wav">WAV</option><option value="flac">FLAC</option><option value="ogg">OGG</option><option value="m4a">M4A (AAC)</option></select></div>
 <div class="cp-row"><span style="flex:1"></span><button id="cpTRun" class="primary-small" type="button">🔁 Convertir</button><button id="cpTCancel" class="iconbtn hidden" type="button">⏹ Annuler</button></div>
 <div class="cp-bar hidden" id="cpTBarBox"><div id="cpTBar"></div></div>
 <div id="cpTStatus" class="panel-status"></div>
 <div id="cpTReport"></div>
 <div id="cpTResult"></div>
</section>
<section class="panel-card" style="margin-top:10px"><details id="cpSavedBox"><summary style="cursor:pointer"><strong>Découpes enregistrées</strong> <span id="cpSavedDir" class="tiny-note"></span></summary>
 <div class="cp-row"><button id="cpOpenFolder" class="iconbtn" type="button">📂 Ouvrir le dossier</button></div><div id="cpSaved" class="cp-list"><div class="tiny-note">Chargement…</div></div></details></section>
<p class="tiny-note" style="margin:13px 2px 0">Les découpes sont rangées dans le dossier « Sauvegarde multimédia » (voir ci-dessus) et ne sont jamais effacées par Jarvis. Le fichier envoyé, la forme d'onde et l'aperçu sont temporaires et effacés à la fermeture de Jarvis. Coupe rapide d'une vidéo : aucune perte de qualité, mais le début peut reculer jusqu'à l'image-clé précédente (parfois quelques secondes) ; la coupe précise ré-encode et tombe à l'image près.</p>
"""


def script_js():
    return r"""
(function(){
const BASE='/api/mod/atelier_coupe';
const $=id=>document.getElementById(id);
const el=(tag,cls,text)=>{const e=document.createElement(tag);if(cls)e.className=cls;if(text!==undefined)e.textContent=text;return e};
const S={ses:null,dur:0,vs:0,ve:0,peaks:[],a:0,b:0,audio:null,audioUrl:'',plan:null,raf:0,jobTimer:0,frameTimer:0,frameUrls:[null,null],engine:false,peakSeq:0};
const urls=[];window.addEventListener('beforeunload',()=>urls.forEach(u=>URL.revokeObjectURL(u)));
const playerSet=new Set();
function playGuard(a){playerSet.add(a);a.addEventListener('play',()=>playerSet.forEach(o=>{if(o!==a&&!o.paused)o.pause()}))}
/* Règle de base : partout où il y a une lecture, le bouton devient ⏸ Pause (et ▶ Reprendre), un seul son à la fois. */
function playToggle(btn,player,load,idle){idle=idle||'▶ Écouter';playGuard(player);
  player.addEventListener('play',()=>{btn.textContent='⏸ Pause'});
  player.addEventListener('pause',()=>{btn.textContent=player.ended?idle:'▶ Reprendre'});
  player.addEventListener('ended',()=>{btn.textContent=idle});
  btn.addEventListener('click',async()=>{
    if(player.src&&!player.paused&&!player.ended){player.pause();return}
    if(player.src&&player.paused&&!player.ended&&player.currentTime>0){await player.play().catch(()=>{});return}
    await load()})}
function say(id,msg,err){const e=$(id);if(!e)return;e.textContent=msg;e.classList.toggle('error',!!err)}
async function api(path,opt){const r=await fetch(BASE+path,opt);let d={};const ct=r.headers.get('Content-Type')||'';if(ct.indexOf('json')>=0){try{d=await r.json()}catch(e){}}if(!r.ok)throw new Error(d.error||'Échec ('+r.status+')');return d}
const post=(path,obj)=>api(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(obj||{})});
function fmt(t,dec){t=Math.max(0,t||0);if(dec===undefined)dec=2;let tot=Math.floor(t),fr=t-tot,m=Math.floor(tot/60),s=tot%60,h=Math.floor(m/60);m=m%60;let cs=Math.round(fr*Math.pow(10,dec));if(cs>=Math.pow(10,dec)){cs=0;s++;if(s===60){s=0;m++;if(m===60){m=0;h++}}}
 const p=n=>String(n).padStart(2,'0');return (h?h+':'+p(m):p(m))+':'+p(s)+(dec?'.'+String(cs).padStart(dec,'0'):'')}
function parseT(x){const s=String(x).trim().replace(',','.').replace(/\s/g,'');if(!s)return NaN;const parts=s.split(':');if(parts.length>3)return NaN;let tot=0;for(const p of parts){if(!/^(\d+(\.\d*)?|\.\d+)$/.test(p))return NaN;tot=tot*60+parseFloat(p)}return tot}
window.__cpFmt=fmt;window.__cpParse=parseT;
function mb(n){return n>=1073741824?(n/1073741824).toFixed(2)+' Go':(n/1048576).toFixed(1)+' Mo'}
// ---------------------------------------------------------------- choix du fichier
async function refreshStatus(){try{const d=await api('/status');S.engine=d.installed;$('cpEngine').textContent=d.installed?'ffmpeg prêt · les découpes sont rangées dans : '+d.folder:d.help;$('cpEngine').classList.toggle('error',!d.installed);$('cpSavedDir').textContent=d.folder?'('+d.folder+')':'';S.windows=!!d.windows;$('cpOpenFolder').style.display=d.windows?'':'none';if(d.session&&d.session.state==='ready'&&!S.ses)loadSession(d.session)}catch(e){say('cpEngine','Impossible de joindre Jarvis : '+e.message,true)}}
async function waitReady(ses){for(let i=0;i<7200;i++){const d=await api('/session');const s=d.session;if(!s)throw new Error('Fichier fermé.');if(s.state==='ready')return s;if(s.state==='error')throw new Error(s.error||'Analyse impossible');say('cpStatus','Analyse du son de « '+s.name+' »… ('+i+' s)');await new Promise(r=>setTimeout(r,1000))}throw new Error('Analyse trop longue.')}
async function begin(promise,label){try{say('cpStatus',label);const d=await promise;const ses=await waitReady(d.session);await loadSession(ses)}catch(e){say('cpStatus',e.message,true)}}
$('cpFile').addEventListener('change',()=>{const f=$('cpFile').files&&$('cpFile').files[0];if(!f)return;if(f.size>150*1024*1024){say('cpStatus','Ce fichier fait '+mb(f.size)+' : dépasse 150 Mo. Utilise « Le choisir directement sur le disque ».',true);return}const fd=new FormData();fd.append('file',f);begin(api('/open',{method:'POST',body:fd}),'Envoi de « '+f.name+' »…')});
$('cpPathGo').addEventListener('click',()=>{const p=$('cpPath').value.trim();if(!p){say('cpStatus','Écris le chemin complet du fichier.',true);return}begin(post('/open_path',{path:p}),'Ouverture…')});
async function browse(path){const box=$('cpBrowse');try{const d=await api('/browse?path='+encodeURIComponent(path||''));box.replaceChildren();if(d.path)$('cpPath').placeholder=d.path;
 if(d.parent!==null&&d.path){const up=el('div','','⬆ Dossier parent');up.addEventListener('click',()=>browse(d.parent));box.append(up)}
 d.dirs.forEach(x=>{const r=el('div','','📁 '+x.name);r.addEventListener('click',()=>browse(x.path));box.append(r)});
 d.files.forEach(x=>{const r=el('div','','🎞 '+x.name+' · '+mb(x.bytes));r.addEventListener('click',()=>begin(post('/open_path',{path:x.path}),'Ouverture de « '+x.name+' »…'));box.append(r)});
 if(!d.dirs.length&&!d.files.length)box.append(el('div','tiny-note','Rien à afficher ici.'))}catch(e){box.replaceChildren(el('div','tiny-note',e.message))}}
$('cpBrowseBox').addEventListener('toggle',()=>{if($('cpBrowseBox').open)browse($('cpPath').value.trim().replace(/[\\/][^\\/]*$/,'')||'')});
// ---------------------------------------------------------------- forme d'onde
function clampSel(){const d=S.dur;S.a=Math.max(0,Math.min(S.a,d));S.b=Math.max(0,Math.min(S.b,d));}
function xFrac(t){return (t-S.vs)/(S.ve-S.vs)}
function tAt(clientX){const r=$('cpWave').getBoundingClientRect();return S.vs+Math.max(0,Math.min(1,(clientX-r.left)/r.width))*(S.ve-S.vs)}
function draw(){const c=$('cpCanvas'),w=$('cpWave').clientWidth||600,h=$('cpWave').clientHeight||140,k=Math.min(2,window.devicePixelRatio||1);c.width=Math.round(w*k);c.height=Math.round(h*k);const g=c.getContext('2d');g.scale(k,k);g.clearRect(0,0,w,h);
 const n=S.peaks.length||1,mid=h/2,remove=document.querySelector('input[name=cpMode]:checked').value==='remove';
 g.strokeStyle='#26354d';g.beginPath();g.moveTo(0,mid);g.lineTo(w,mid);g.stroke();
 for(let i=0;i<n;i++){const p=S.peaks[i]||[0,0],t=S.vs+(i+.5)/n*(S.ve-S.vs),inside=t>=S.a&&t<=S.b,x=i*w/n;g.fillStyle=inside?(remove?'#ff9a9a':'#9cc8ff'):'#5878a8';const y0=mid-p[1]*mid*.95,y1=mid-p[0]*mid*.95;g.fillRect(x,y0,Math.max(1,w/n),Math.max(1,y1-y0))}
 (S.sil||[]).forEach(c=>{const x0=(c[0]-S.vs)/(S.ve-S.vs)*w,x1=(c[1]-S.vs)/(S.ve-S.vs)*w;if(x1<0||x0>w)return;g.fillStyle='rgba(255,90,90,.30)';g.fillRect(Math.max(0,x0),0,Math.max(1,Math.min(w,x1)-Math.max(0,x0)),h)});
 place()}
function place(){const f0=xFrac(S.a),f1=xFrac(S.b),sel=$('cpSel');sel.style.left=Math.max(0,f0*100)+'%';sel.style.width=(Math.min(1,f1)-Math.max(0,f0)>0?(Math.min(1,f1)-Math.max(0,f0))*100:0)+'%';sel.classList.toggle('remove',document.querySelector('input[name=cpMode]:checked').value==='remove');
 $('cpH0').style.left=(f0*100)+'%';$('cpH1').style.left=(f1*100)+'%';$('cpH0').style.display=(f0<-0.01||f0>1.01)?'none':'';$('cpH1').style.display=(f1<-0.01||f1>1.01)?'none':'';
 $('cpHead').style.left=(xFrac(S.audio?S.audio.currentTime:0)*100)+'%';updateFields()}
function updateFields(){if(document.activeElement!==$('cpStart'))$('cpStart').value=fmt(S.a);if(document.activeElement!==$('cpEnd'))$('cpEnd').value=fmt(S.b);
 const len=S.b-S.a,remove=document.querySelector('input[name=cpMode]:checked').value==='remove',fin=remove?S.dur-len:len;$('cpSelLen').textContent='(sélection : '+fmt(len)+')';
 $('cpFinal').textContent=(S.ses&&S.ses.has_video&&$('cpKind').value==='video'?'Vidéo finale':'Audio final')+' — '+fmt(fin,0);
 $('cpClock').textContent=fmt(S.audio?S.audio.currentTime:0,0)+' / '+fmt(S.dur,0);updateNote();scheduleFrames()}
function updateNote(){const s=S.ses;if(!s)return;const vid=s.has_video&&$('cpKind').value==='video',fades=$('cpFadeIn').checked||$('cpFadeOut').checked;let n='';
 if(vid){if(fades)n='Les fondus obligent à ré-encoder : la coupe précise sera utilisée.';else if($('cpPrec').value==='fast')n='Coupe rapide : aucune perte de qualité ; le début peut reculer jusqu’à l’image-clé précédente.';else n='Coupe précise : ré-encodage à l’image près (plus lent).'}
 else if($('cpFmt').value==='orig'&&!fades)n='Même format, sans ré-encodage : aucune perte de qualité.';$('cpNote').textContent=n;
 $('cpPrec').disabled=vid&&fades;$('cpFmtRow').style.display=vid?'none':'';$('cpPrec').style.display=vid?'':'none';$('cpPrecL').style.display=vid?'':'none'}
async function loadPeaks(){const seq=++S.peakSeq;try{const d=await api('/peaks?session='+encodeURIComponent(S.ses.id)+'&start='+S.vs+'&end='+S.ve+'&n='+Math.max(200,Math.min(2000,$('cpWave').clientWidth||800)));if(seq!==S.peakSeq)return;S.peaks=d.peaks;draw()}catch(e){say('cpStatus',e.message,true)}}
function setView(a,b){const min=Math.min(1,S.dur);a=Math.max(0,a);b=Math.min(S.dur,b);if(b-a<Math.min(0.5,S.dur)){const c=(a+b)/2;a=Math.max(0,c-.25);b=Math.min(S.dur,c+.25)}S.vs=a;S.ve=b;loadPeaks()}
function setSel(a,b,fromUser){const m=0.05;S.a=a;S.b=b;clampSel();if(S.b-S.a<m){if(fromUser==='a')S.a=Math.max(0,S.b-m);else S.b=Math.min(S.dur,S.a+m)}place();draw();
 if(fromUser&&S.dur&&S.b-S.a<S.dur-0.5){const r=document.querySelector('input[name=cpTScope][value=selection]');if(r&&!S.scopeTouched)r.checked=true}scopeLabel()}
function dragHandle(which){const h=$(which==='a'?'cpH0':'cpH1');
 h.addEventListener('pointerdown',e=>{e.preventDefault();h.setPointerCapture(e.pointerId);h.dataset.drag='1';h.focus()});
 h.addEventListener('pointermove',e=>{if(h.dataset.drag!=='1')return;const t=tAt(e.clientX);if(which==='a')setSel(Math.min(t,S.b-0.05),S.b,'a');else setSel(S.a,Math.max(t,S.a+0.05),'b')});
 h.addEventListener('pointerup',e=>{h.dataset.drag='0';try{h.releasePointerCapture(e.pointerId)}catch(x){}});
 h.addEventListener('keydown',e=>{if(e.key!=='ArrowLeft'&&e.key!=='ArrowRight')return;e.preventDefault();const st=(e.shiftKey?1:0.1)*(e.key==='ArrowLeft'?-1:1);if(which==='a')setSel(Math.min(S.a+st,S.b-0.05),S.b,'a');else setSel(S.a,Math.max(S.b+st,S.a+0.05),'b')})}
dragHandle('a');dragHandle('b');
$('cpWave').addEventListener('pointerdown',e=>{if(e.target.closest('.cp-h'))return;const t=tAt(e.clientX);if(S.audio){S.audio.currentTime=t;place()}});
$('cpStart').addEventListener('change',()=>{const t=parseT($('cpStart').value);if(isNaN(t)){say('cpStatus','Début illisible (ex. 00:05.94).',true);updateFields();return}setSel(Math.min(t,S.b-0.05),S.b,'a')});
$('cpEnd').addEventListener('change',()=>{const t=parseT($('cpEnd').value);if(isNaN(t)){say('cpStatus','Fin illisible (ex. 00:51.02).',true);updateFields();return}setSel(S.a,Math.max(Math.min(t,S.dur),S.a+0.05),'b')});
['cpStart','cpEnd'].forEach(id=>$(id).addEventListener('blur',updateFields));
document.querySelectorAll('input[name=cpMode]').forEach(r=>r.addEventListener('change',()=>{draw();updateFields()}));
['cpFadeIn','cpFadeOut','cpFmt','cpKind','cpPrec'].forEach(id=>$(id).addEventListener('change',()=>{updateFields()}));
$('cpZoomIn').addEventListener('click',()=>{const c=S.audio&&S.audio.currentTime>=S.vs&&S.audio.currentTime<=S.ve?S.audio.currentTime:(S.vs+S.ve)/2,half=(S.ve-S.vs)/4;setView(c-half,c+half)});
$('cpZoomOut').addEventListener('click',()=>{const c=(S.vs+S.ve)/2,half=(S.ve-S.vs);setView(c-half,c+half)});
$('cpZoomSel').addEventListener('click',()=>{const pad=Math.max(0.5,(S.b-S.a)*.15);setView(S.a-pad,S.b+pad)});
$('cpZoomAll').addEventListener('click',()=>setView(0,S.dur));
window.addEventListener('resize',()=>{if(S.ses)draw()});
// ---------------------------------------------------------------- écoute
function stopRaf(){if(S.raf){cancelAnimationFrame(S.raf);S.raf=0}}
function tick(){S.raf=0;const a=S.audio;if(!a)return;if(S.plan){const cur=S.plan[0];if(a.currentTime>=cur[1]-0.02){S.plan.shift();if(S.plan.length){a.currentTime=S.plan[0][0]}else{S.plan=null;a.pause()}}}place();if(!a.paused)S.raf=requestAnimationFrame(tick);else $('cpPlay').textContent='▶'}
function playFrom(t,plan){const a=S.audio;if(!a){say('cpStatus','Ce fichier n’a pas de son à écouter.',true);return}S.plan=plan||null;a.currentTime=t;const p=a.play();if(p&&p.catch)p.catch(()=>say('cpStatus','Lecture bloquée par le navigateur : clique sur ▶.',true));$('cpPlay').textContent='⏸';stopRaf();S.raf=requestAnimationFrame(tick)}
$('cpPlay').addEventListener('click',()=>{const a=S.audio;if(!a)return;if(!a.paused){a.pause();S.plan=null;$('cpPlay').textContent='▶';return}playFrom(a.currentTime>=S.dur-0.1?0:a.currentTime)});
$('cpPlaySel').addEventListener('click',()=>{if(document.querySelector('input[name=cpMode]:checked').value==='remove'){const pre=Math.max(0,S.a-3),post=Math.min(S.dur,S.b+3);playFrom(pre,[[pre,S.a],[S.b,post]])}else playFrom(S.a,[[S.a,S.b]])});
// ---------------------------------------------------------------- images (vidéo)
function scheduleFrames(){if(!S.ses||!S.ses.has_video)return;if(S.fa===S.a&&S.fb===S.b)return;clearTimeout(S.frameTimer);S.frameTimer=setTimeout(()=>{S.fa=S.a;S.fb=S.b;[S.a,S.b].forEach(async(t,i)=>{try{const r=await fetch(BASE+'/frame?session='+encodeURIComponent(S.ses.id)+'&t='+t);if(!r.ok)return;const blob=await r.blob(),u=URL.createObjectURL(blob);if(S.frameUrls[i])URL.revokeObjectURL(S.frameUrls[i]);S.frameUrls[i]=u;$(i?'cpFrame1':'cpFrame0').src=u}catch(e){}})},350)}
// ---------------------------------------------------------------- ouverture d'une session
async function loadSession(ses){S.ses=ses;S.fa=null;S.fb=null;S.dur=ses.duration;S.a=Math.min(S.dur*0.1,S.dur-0.05);S.b=Math.max(S.a+0.05,S.dur*0.9);S.vs=0;S.ve=S.dur;
 stopRaf();if(S.audio){try{S.audio.pause()}catch(e){}S.audio=null}if(S.audioUrl){URL.revokeObjectURL(S.audioUrl);S.audioUrl=''}
 if(ses.has_audio&&ses.preview){try{const r=await fetch(BASE+'/preview?session='+encodeURIComponent(ses.id));if(r.ok){S.audioUrl=URL.createObjectURL(await r.blob());S.audio=new Audio(S.audioUrl);S.audio.addEventListener('ended',()=>{$('cpPlay').textContent='▶';place()});S.audio.addEventListener('seeked',place)}}catch(e){}}
 $('cpEditor').classList.remove('hidden');$('cpTitle').textContent='2 · Régler la coupe — '+ses.name+' ('+(ses.has_video?'vidéo '+ses.width+'×'+ses.height:'son')+', '+fmt(ses.duration,0)+', '+mb(ses.size)+')';
 $('cpVideoOpts').classList.toggle('hidden',!ses.has_video);$('cpFramesBox').classList.toggle('hidden',!ses.has_video);$('cpKind').value=ses.has_video?'video':'audio';$('cpFmt').value=ses.has_video?'mp3':'mp3';
 $('cpResult').replaceChildren();say('cpExportStatus','');say('cpStatus','Fichier prêt : « '+ses.name+' »'+(ses.has_audio?'':' (sans son : pas d’écoute possible)')+'.');
 await loadPeaks();updateFields();toolInit(ses);$('cpEditor').scrollIntoView({block:'nearest'})}
// ---------------------------------------------------------------- export
function options(){const s=S.ses;return{session:s.id,start:S.a,end:S.b,mode:document.querySelector('input[name=cpMode]:checked').value,fade_in:$('cpFadeIn').checked,fade_out:$('cpFadeOut').checked,fade_s:parseFloat($('cpFadeS').value)||1.5,format:$('cpFmt').value,kind:$('cpKind').value,precision:$('cpPrec').value}}
function watchJob(id){clearInterval(S.jobTimer);$('cpBarBox').classList.remove('hidden');$('cpCancel').classList.remove('hidden');$('cpExport').disabled=true;
 const tick=async()=>{try{const j=await api('/job?id='+encodeURIComponent(id));$('cpBar').style.width=Math.round(j.progress*100)+'%';
  if(j.state==='queued'||j.state==='running'){say('cpExportStatus','Découpe en cours… '+Math.round(j.progress*100)+' % · '+Math.round(j.elapsed_s)+' s'+(j.note?' — '+j.note:''));return}
  clearInterval(S.jobTimer);$('cpExport').disabled=false;$('cpCancel').classList.add('hidden');
  if(j.state==='done'){$('cpBar').style.width='100%';say('cpExportStatus','✓ Enregistré : '+j.name+' ('+mb(j.bytes)+', '+Math.round(j.elapsed_s)+' s)'+(j.note?' — '+j.note:''));showResult(j);savedRefresh()}
  else{$('cpBarBox').classList.add('hidden');say('cpExportStatus',j.error||'Découpe interrompue.',j.state==='error')}}catch(e){clearInterval(S.jobTimer);$('cpExport').disabled=false;$('cpCancel').classList.add('hidden');say('cpExportStatus',e.message,true)}};
 S.jobTimer=setInterval(tick,600);tick()}
function showResult(j,boxId){const box=$(boxId||'cpResult');box.replaceChildren();const row=el('div','cp-row');
 if(j.kind==='audio'&&j.bytes<=100*1024*1024){const p=el('audio','modal-audio');p.controls=true;box.append(p);fetch(BASE+'/savedfile?name='+encodeURIComponent(j.name)).then(r=>r.ok?r.blob():null).then(b=>{if(b){const u=URL.createObjectURL(b);urls.push(u);p.src=u}})}
 if(S.windows){const o=el('button','iconbtn','▶ Ouvrir le fichier');o.type='button';o.addEventListener('click',()=>post('/open_result',{name:j.name}).catch(e=>say('cpExportStatus',e.message,true)));const f=el('button','iconbtn','📂 Ouvrir le dossier');f.type='button';f.addEventListener('click',()=>post('/open_folder').catch(e=>say('cpExportStatus',e.message,true)));row.append(o,f)}
 box.append(row)}
$('cpExport').addEventListener('click',async()=>{if(!S.ses)return;if(S.b-S.a<0.05){say('cpExportStatus','La sélection est vide.',true);return}try{$('cpResult').replaceChildren();say('cpExportStatus','Démarrage…');const d=await post('/export',options());watchJob(d.job)}catch(e){say('cpExportStatus',e.message,true)}});
$('cpCancel').addEventListener('click',()=>post('/cancel').catch(e=>say('cpExportStatus',e.message,true)));
// ---------------------------------------------------------------- outils (extraire / convertir, silences, normaliser)
const AUD=[['mp3','MP3'],['wav','WAV'],['flac','FLAC'],['ogg','OGG'],['m4a','M4A (AAC)']];
function toolInit(ses){S.sil=[];S.scopeTouched=false;{const r=document.querySelector('input[name=cpTScope][value=all]');if(r)r.checked=true}$('cpTools').classList.remove('hidden');const sel=$('cpTFmt');sel.replaceChildren();
 AUD.forEach(([v,l])=>{const o=el('option','',(ses.has_video?'🔊 Son seul : ':'')+l);o.value=v;sel.append(o)});
 if(ses.has_video){[['mp4','MP4'],['mkv','MKV']].forEach(([v,l])=>{if(ses.ext!=='.'+v){const o=el('option','','🎬 Vidéo : '+l);o.value=v;sel.append(o)}})}
 sel.value='mp3';toolSwitch();scopeLabel();$('cpTReport').replaceChildren();$('cpTResult').replaceChildren();say('cpTStatus','');$('cpTSilList').textContent='';$('cpTBarBox').classList.add('hidden')}
function toolSwitch(){const t=$('cpToolSel').value;['convert','silences','normalize'].forEach(k=>$('cpT_'+k).classList.toggle('hidden',k!==t));
 $('cpTOutRow').classList.toggle('hidden',t==='convert'||!!(S.ses&&S.ses.has_video));$('cpTDetect').classList.toggle('hidden',t!=='silences');
 $('cpTRun').textContent=t==='silences'?'✂ Couper les silences':(t==='normalize'?'🔊 Normaliser':'🔁 Convertir')}
function scopeSel(){const r=document.querySelector('input[name=cpTScope]:checked');return !!(r&&r.value==='selection')}
function scopeLabel(){const l=$('cpTScopeLbl');if(!l)return;l.textContent=S.ses?'('+fmt(S.a,1)+' → '+fmt(S.b,1)+', '+fmt(S.b-S.a,1)+')':'';
 const n=$('cpTScopeNote');if(n)n.textContent=scopeSel()?'Seul l’extrait sélectionné est traité : le fichier produit est cet extrait traité (plus court, donc plus rapide).':''}
document.querySelectorAll('input[name=cpTScope]').forEach(r=>r.addEventListener('change',()=>{S.scopeTouched=true;scopeLabel()}));
function toolBody(detect){const t=$('cpToolSel').value,b={session:S.ses.id,tool:t};
 if(t==='convert'){b.format=$('cpTFmt').value;b.bitrate=parseInt($('cpTBr').value,10)||192}
 if(t==='silences'){b.threshold_db=parseFloat($('cpTThr').value);b.min_silence=parseFloat($('cpTMin').value);b.padding=parseFloat($('cpTPad').value);b.format=$('cpTOut').value;if(detect)b.detect_only=true}
 if(t==='normalize'){b.target=parseFloat($('cpTLufs').value);b.format=$('cpTOut').value;b.smooth=$('cpTSmooth').value}
 if(scopeSel()){b.scope='selection';b.sel_start=S.a;b.sel_end=S.b}
 return b}
function watchTool(id){clearInterval(S.toolTimer);$('cpTBarBox').classList.remove('hidden');$('cpTCancel').classList.remove('hidden');$('cpTRun').disabled=true;$('cpTDetect').disabled=true;
 const tick=async()=>{try{const j=await api('/job?id='+encodeURIComponent(id));$('cpTBar').style.width=Math.round(j.progress*100)+'%';
  if(j.state==='queued'||j.state==='running'){say('cpTStatus','En cours… '+Math.round(j.progress*100)+' % · '+Math.round(j.elapsed_s)+' s');return}
  clearInterval(S.toolTimer);$('cpTRun').disabled=false;$('cpTDetect').disabled=false;$('cpTCancel').classList.add('hidden');
  const rep=$('cpTReport');rep.replaceChildren();(j.report||[]).forEach(l=>rep.append(el('div','tiny-note',l)));
  if(j.silences){const off=j.silences.offset||0;S.sil=(j.silences.cuts||[]).map(c=>[c[0]+off,c[1]+off]);draw();$('cpTSilList').textContent=j.silences.count?('Zones à retirer (en rouge sur la forme d’onde) : '+j.silences.cuts.slice(0,12).map(c=>fmt(c[0]+(j.silences.offset||0),1)+' → '+fmt(c[1]+(j.silences.offset||0),1)).join(' · ')+(j.silences.count>12?' …':'')):''}
  if(j.state==='done'){$('cpTBar').style.width='100%';if(j.name){say('cpTStatus','✓ Enregistré : '+j.name+' ('+mb(j.bytes)+', '+Math.round(j.elapsed_s)+' s)');showResult(j,'cpTResult');savedRefresh()}else{say('cpTStatus','Terminé : aucun fichier produit.')}}
  else{$('cpTBarBox').classList.add('hidden');say('cpTStatus',j.error||'Traitement interrompu.',j.state==='error')}}catch(e){clearInterval(S.toolTimer);$('cpTRun').disabled=false;$('cpTDetect').disabled=false;$('cpTCancel').classList.add('hidden');say('cpTStatus',e.message,true)}};
 S.toolTimer=setInterval(tick,600);tick()}
async function runTool(detect){if(!S.ses)return;try{$('cpTResult').replaceChildren();$('cpTReport').replaceChildren();say('cpTStatus','Démarrage…');const d=await post('/tool',toolBody(detect));watchTool(d.job)}catch(e){say('cpTStatus',e.message,true)}}
$('cpToolSel').addEventListener('change',toolSwitch);$('cpTRun').addEventListener('click',()=>runTool(false));$('cpTDetect').addEventListener('click',()=>runTool(true));$('cpTCancel').addEventListener('click',()=>post('/cancel').catch(e=>say('cpTStatus',e.message,true)));
// ---------------------------------------------------------------- découpes enregistrées
async function savedRefresh(){const box=$('cpSaved');try{const d=await api('/saved');box.replaceChildren();if(!d.saved.length){box.append(el('div','tiny-note','Aucune découpe pour l’instant.'));return}
 d.saved.forEach(f=>{const row=el('div','voice-item');row.append(el('strong','',f.name));row.append(el('div','voice-meta',f.date+' · '+mb(f.bytes)));const acts=el('div','voice-actions');
  if(f.audio&&f.bytes<=100*1024*1024){const p=el('audio','modal-audio hidden');p.controls=true;const b=el('button','iconbtn','▶ Écouter');b.type='button';playToggle(b,p,async()=>{try{const r=await fetch(BASE+'/savedfile?name='+encodeURIComponent(f.name));if(!r.ok)throw new Error('Fichier introuvable');const u=URL.createObjectURL(await r.blob());urls.push(u);p.src=u;p.classList.remove('hidden');p.play().catch(()=>{})}catch(e){say('cpExportStatus',e.message,true)}});acts.append(b);row.append(acts,p)}
  else if(S.windows){const b=el('button','iconbtn','▶ Ouvrir');b.type='button';b.addEventListener('click',()=>post('/open_result',{name:f.name}).catch(e=>say('cpExportStatus',e.message,true)));acts.append(b);row.append(acts)}
  box.append(row)})}catch(e){box.replaceChildren(el('div','tiny-note',e.message))}}
$('cpSavedBox').addEventListener('toggle',()=>{if($('cpSavedBox').open)savedRefresh()});
$('cpOpenFolder').addEventListener('click',()=>post('/open_folder').catch(e=>say('cpExportStatus',e.message,true)));
window.JarvisModules=window.JarvisModules||{};
window.JarvisModules.atelier_coupe={onOpen:()=>{refreshStatus();savedRefresh()},onAction:async a=>{try{const c=(a&&a.champs)||{};
 if(c.cpToolPath){say('cpStatus','Ouverture de « '+c.cpToolPath+' »…');const d=await post('/open_path',{path:c.cpToolPath});const ses=await waitReady(d.session);await loadSession(ses)}
 if(c.cpToolSel&&S.ses){$('cpToolSel').value=c.cpToolSel;toolSwitch()}
 ['cpTFmt','cpTBr','cpTThr','cpTMin','cpTPad','cpTLufs','cpTOut','cpTSmooth'].forEach(k=>{if(c[k]!==undefined&&$(k))$(k).value=c[k]});
 if(S.ses)$('cpTools').scrollIntoView({block:'nearest'})}catch(e){say('cpStatus',e.message,true)}}};
})();
"""
