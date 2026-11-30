"""Studio vocal XTTS de Jarvis — module autonome (V1.6.1) : profils de voix, clonage et narration, en local.

Code déplacé tel quel depuis jarvis_chat.py (V8.x jusqu'à V8.28) : mêmes profils (<dossier de données>\\VoiceTTS\\profils_voix), même service
XTTS-v2 (jarvis_tts_service.py, lancé à la première génération, carte graphique libérée après 3 minutes d'inactivité),
même page, même comportement. Le chat n'utilise pas ces voix : ce studio est indépendant de la discussion.
Contrat avec Jarvis : voir le commentaire « MODULES » de jarvis_chat.py.
"""
from datetime import datetime, timezone
from email import policy
from email.parser import BytesParser
from pathlib import Path
import json
import os
import re
import shutil
import subprocess
import threading
import time
import unicodedata
import urllib.error
import urllib.request
import uuid

MODULE = {"id": "studio_vocal", "name": "Studio vocal XTTS", "icon": "🎙", "version": "1.7.1",
          "title": "Studio vocal XTTS — clonage sur demande", "max_body": 150 * 1024 * 1024 + 65536}


try:                                    # réglages personnels (jarvis_config.py, à la racine du projet) : où ranger les données, quels modèles lire
    import jarvis_config as _CFG
except Exception:                       # module chargé hors du projet : valeurs par défaut sûres
    _CFG = None


def _data_dir(name):
    return _CFG.data_dir(name) if _CFG else Path(__file__).resolve().parent.parent / "data" / name

TTS_ROOT = _data_dir("VoiceTTS")
TTS_PYTHON = TTS_ROOT / "venv" / "Scripts" / "python.exe"                # moteur processeur (secours)
TTS_PYTHON_GPU = TTS_ROOT / "venv_gpu" / "Scripts" / "python.exe"        # moteur carte graphique (PyTorch CUDA)
_TTS_GPU_BROKEN = False   # passe à True si le moteur carte n'a pas pu démarrer : on reste alors sur le processeur
_ENGINE_SCRIPT = Path(__file__).resolve().parent.parent / "engines" / "voice_tts" / "jarvis_tts_service.py"
TTS_SERVICE_SCRIPT = _ENGINE_SCRIPT if _ENGINE_SCRIPT.is_file() else TTS_ROOT / "jarvis_tts_service.py"   # le service livré avec le projet ; sinon une copie dans le dossier de données
TTS_SERVICE_URL = "http://127.0.0.1:8767"
TTS_LOG_PATH = TTS_ROOT / "jarvis_tts_service.log"
VOICE_PROFILES_ROOT = TTS_ROOT / "profils_voix"
TTS_TEMP = TTS_ROOT / "temp"                 # générations temporaires : 3 gardées, effacées à la fermeture de Jarvis
TTS_SAVED = TTS_ROOT / "sauvegardes"         # permanent : uniquement ce que l'utilisateur sauvegarde
TTS_SORTIES = TTS_ROOT / "sorties"           # copie que le service XTTS écrit lui-même (ancien comportement)
PURGE_SERVICE_COPY = True                    # efface UNIQUEMENT la copie créée par la génération en cours (jamais les anciennes)
KEEP_JOBS = 3
_JOB_ID = re.compile(r"^\d{8}_\d{6}_[0-9a-f]{6}$")
AUDIO_EXTENSIONS = {".wav", ".mp3", ".flac", ".ogg", ".m4a"}
MAX_UPLOAD_BYTES = 150 * 1024 * 1024
MAX_AUDIO_FILE_BYTES = 50 * 1024 * 1024
TTS_PROCESS = None
TTS_START_LOCK = threading.Lock()
_CTX = [None]
_SPEAKING = [0]
_SPEAK_T0 = [0.0]                       # début de la génération en cours (pour n'afficher dans « Tâches en cours » que les générations un peu longues)
SPEAK_SHOW_AFTER = 6.0
_SPEAK_LOCK = threading.Lock()
_CANCEL_EPOCH = [0]            # augmente à chaque « Stop » : une génération lancée avant sait qu'elle a été arrêtée
_TL = threading.local()


class _Cancelled(Exception):
    """La génération a été arrêtée par l'utilisateur (bouton Stop)."""


def _check_cancel():
    epoch = getattr(_TL, "epoch", None)
    if epoch is not None and epoch != _CANCEL_EPOCH[0]:
        raise _Cancelled()


def _journal(title, kind, text, detail=""):
    ctx = _CTX[0]
    if ctx is not None:
        try:
            ctx.journal(title, kind, text, detail)
        except Exception:
            pass


def slugify(text):
    value = re.sub(r"[^a-z0-9]+", "-", text.lower().strip())
    return value.strip("-")[:40] or "voix"


def fr_error(exc):
    """Message d'erreur lisible en français (copie du comportement du fichier principal)."""
    text = str(exc).strip()
    if isinstance(exc, PermissionError):
        return "Accès refusé par Windows (droits insuffisants)."
    if isinstance(exc, FileNotFoundError):
        return "Fichier ou dossier introuvable."
    if isinstance(exc, TimeoutError):
        return "Délai dépassé : l'opération a pris trop de temps."
    if isinstance(exc, ConnectionError):
        return "Connexion impossible : le service ne répond pas."
    if isinstance(exc, urllib.error.URLError):
        return "Connexion réseau impossible ou service injoignable."
    if isinstance(exc, json.JSONDecodeError):
        return "Réponse illisible reçue (format inattendu)."
    if isinstance(exc, OSError):
        return "Erreur système Windows : " + (text or type(exc).__name__)
    if isinstance(exc, (RuntimeError, ValueError)) and text:
        return text
    return "Erreur technique (" + type(exc).__name__ + ")" + (" : " + text if text else ".")


def tts_service_status():
    try:
        req = urllib.request.Request(f"{TTS_SERVICE_URL}/api/status", method="GET")
        with urllib.request.urlopen(req, timeout=2) as response:
            return json.loads(response.read().decode("utf-8"))
    except Exception:
        return {"state": "stopped", "ready": False, "error": ""}


TTS_SPEED_MIN, TTS_SPEED_MAX = 0.5, 2.0


def _tts_parse_speed(value):
    """Vitesse de lecture XTTS : absente = 1 ; sinon nombre entre 0,5 et 2 (virgule ou point). ValueError sinon."""
    if value is None or value == "":
        return 1.0
    if isinstance(value, bool):
        raise ValueError("Vitesse invalide.")
    try:
        speed = float(str(value).replace(",", "."))
    except (TypeError, ValueError):
        raise ValueError("Vitesse invalide : saisis un nombre entre 0,5 et 2.")
    if speed != speed or not (TTS_SPEED_MIN <= speed <= TTS_SPEED_MAX):
        raise ValueError("La vitesse doit être comprise entre 0,5 et 2.")
    return round(speed, 2)


def _tts_python():
    """Carte graphique d'abord si son environnement existe et n'a pas échoué, sinon processeur."""
    if not _TTS_GPU_BROKEN and TTS_PYTHON_GPU.is_file():
        return TTS_PYTHON_GPU, "gpu"
    return TTS_PYTHON, "cpu"


def _tts_fallback_to_cpu(reason):
    """Le service carte graphique ne démarre pas : on l'arrête, on note pourquoi, on relance avec le processeur."""
    global TTS_PROCESS, _TTS_GPU_BROKEN
    with TTS_START_LOCK:
        _TTS_GPU_BROKEN = True
        if TTS_PROCESS is not None and TTS_PROCESS.poll() is None:
            try:
                TTS_PROCESS.terminate()
                TTS_PROCESS.wait(timeout=8)
            except Exception:
                try:
                    TTS_PROCESS.kill()
                except Exception:
                    pass
        TTS_PROCESS = None
    _journal("Voix XTTS : démarrage carte graphique", "refus", "Moteur carte graphique indisponible, retour au processeur.", str(reason)[:300])


def ensure_tts_service_started():
    global TTS_PROCESS
    with TTS_START_LOCK:
        status = tts_service_status()
        if status.get("state") in {"loading", "ready", "error"}:
            return
        if TTS_PROCESS is not None and TTS_PROCESS.poll() is None:
            return
        python_path, _engine = _tts_python()
        if not python_path.is_file():
            raise RuntimeError(f"Python VoiceTTS introuvable : {python_path}")
        if not TTS_SERVICE_SCRIPT.is_file():
            raise RuntimeError(f"Service vocal introuvable : {TTS_SERVICE_SCRIPT}")
        TTS_ROOT.mkdir(parents=True, exist_ok=True)
        with open(TTS_LOG_PATH, "a", encoding="utf-8") as log_handle:
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            TTS_PROCESS = subprocess.Popen(
                [str(python_path), "-u", str(TTS_SERVICE_SCRIPT)],
                cwd=str(TTS_ROOT), stdin=subprocess.DEVNULL,
                stdout=log_handle, stderr=subprocess.STDOUT,
                creationflags=flags, env=dict(os.environ, JARVIS_TTS_ROOT=str(TTS_ROOT)),
            )


def wait_for_tts_ready(timeout_seconds=600):
    ensure_tts_service_started()
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        _check_cancel()
        status = tts_service_status()
        current = status.get("state")
        if current == "ready":
            return status
        if current == "error":
            if _tts_python()[1] == "gpu" and TTS_PYTHON.is_file():
                _tts_fallback_to_cpu(status.get("error") or "erreur de chargement")
                ensure_tts_service_started()
                deadline = max(deadline, time.monotonic() + 300)
                continue
            raise RuntimeError(status.get("error") or "Erreur de chargement XTTS-v2")
        time.sleep(1)
    raise RuntimeError(f"Délai dépassé pendant le chargement de XTTS-v2. Consulte le journal : {TTS_LOG_PATH}")



def read_voice_profiles():
    VOICE_PROFILES_ROOT.mkdir(parents=True, exist_ok=True)
    profiles = []
    for folder in sorted(VOICE_PROFILES_ROOT.iterdir()):
        if not folder.is_dir():
            continue
        meta_path = folder / "profile.json"
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            files = sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in AUDIO_EXTENSIONS)
            profiles.append({"id": folder.name, "name": str(meta.get("name") or folder.name), "reference_count": len(files), "files": [p.name for p in files],
                             "extracts": [{"name": p.name, "bytes": p.stat().st_size} for p in files], "created_at": meta.get("created_at", "")})
        except (OSError, ValueError, TypeError):
            continue
    return profiles


def bootstrap_legacy_profile():
    """Copy existing top-level reference audios into a named profile without moving/deleting originals."""
    VOICE_PROFILES_ROOT.mkdir(parents=True, exist_ok=True)
    if read_voice_profiles():
        return
    legacy_dirs = [TTS_ROOT / "Voice Reference", TTS_ROOT / "Voice_Reference", TTS_ROOT / "voix_reference", TTS_ROOT / "voice_reference"]
    legacy_audio = []
    for folder in legacy_dirs:
        if folder.is_dir():
            files = sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in AUDIO_EXTENSIONS)
            if files:
                legacy_audio = files
                break
    # Also support the original root-level layout if the user placed audio files directly there.
    if not legacy_audio and TTS_ROOT.is_dir():
        legacy_audio = sorted(p for p in TTS_ROOT.iterdir() if p.is_file() and p.suffix.lower() in AUDIO_EXTENSIONS)
    if not legacy_audio:
        return
    profile_id = "voix-actuelle-" + uuid.uuid4().hex[:6]
    folder = VOICE_PROFILES_ROOT / profile_id
    folder.mkdir(parents=True, exist_ok=False)
    (folder / "profile.json").write_text(json.dumps({"name": "Voix actuelle (importée)", "created_at": datetime.now(timezone.utc).isoformat()}, ensure_ascii=False, indent=2), encoding="utf-8")
    for index, source in enumerate(legacy_audio, start=1):
        target = folder / f"reference_{index:02d}{source.suffix.lower()}"
        shutil.copy2(source, target)


def get_profile_folder(voice_id):
    if not isinstance(voice_id, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{1,80}", voice_id):
        return None
    folder = (VOICE_PROFILES_ROOT / voice_id).resolve()
    root = VOICE_PROFILES_ROOT.resolve()
    if folder.parent != root or not folder.is_dir() or not (folder / "profile.json").is_file():
        return None
    return folder


def save_uploaded_audio(voice_id, content_type, body):
    folder = get_profile_folder(voice_id)
    if folder is None:
        raise ValueError("Profil de voix introuvable.")
    message = BytesParser(policy=policy.default).parsebytes(
        f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("utf-8") + body
    )
    if not message.is_multipart():
        raise ValueError("Le formulaire d’envoi audio n’est pas au format attendu.")
    saved = []
    for part in message.iter_parts():
        field_name = part.get_param("name", header="content-disposition")
        filename = part.get_filename()
        if field_name != "files" or not filename:
            continue
        original = Path(filename.replace("\\", "/")).name
        extension = Path(original).suffix.lower()
        if extension not in AUDIO_EXTENSIONS:
            raise ValueError(f"Format non pris en charge pour {original}. Utilise MP3, WAV, FLAC, OGG ou M4A.")
        payload = part.get_payload(decode=True) or b""
        if not payload:
            continue
        if len(payload) > MAX_AUDIO_FILE_BYTES:
            raise ValueError(f"Le fichier {original} dépasse 50 Mo.")
        stem = slugify(Path(original).stem)[:30] or "extrait"
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        target = folder / f"{stem}_{stamp}_{len(saved)+1}{extension}"
        target.write_bytes(payload)
        saved.append({"original": original, "stored": target.name, "bytes": len(payload)})
        if len(saved) > 20:
            raise ValueError("Limite de 20 fichiers audio par envoi.")
    if not saved:
        raise ValueError("Aucun fichier audio accepté n’a été reçu.")
    return saved


# --------------------------------------------------------------------------------------------- temporaire / sauvegarde
def _marker():
    return Path(TTS_TEMP) / ".session"


def _write_marker():
    try:
        Path(TTS_TEMP).mkdir(parents=True, exist_ok=True)
        _marker().write_text(str(os.getpid()), encoding="utf-8")
    except OSError:
        pass


def _wipe_temp():
    """Efface toutes les générations temporaires (sauvegardes, profils et anciens fichiers du service jamais touchés)."""
    try:
        if not Path(TTS_TEMP).is_dir():
            return
        for folder in Path(TTS_TEMP).iterdir():
            if folder.is_dir() and _JOB_ID.match(folder.name):
                shutil.rmtree(folder, ignore_errors=True)
        _marker().unlink(missing_ok=True)
    except OSError:
        pass


def _read_job(job_id):
    if not _JOB_ID.match(str(job_id)):
        return None
    try:
        return json.loads((Path(TTS_TEMP) / job_id / "job.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _order(item):
    return (item.get("order") or 0, item.get("id", ""))


def tts_jobs(limit=KEEP_JOBS):
    items = []
    try:
        folders = [p for p in Path(TTS_TEMP).iterdir() if p.is_dir() and _JOB_ID.match(p.name)]
    except OSError:
        return []
    for folder in folders:
        item = _read_job(folder.name)
        if item and (folder / "audio.wav").is_file():
            items.append(item)
    return sorted(items, key=_order, reverse=True)[:limit]


def _prune(keep):
    """Garde les `keep` générations les plus récentes ; la nouvelle prend la place restante."""
    try:
        folders = [p for p in Path(TTS_TEMP).iterdir() if p.is_dir() and _JOB_ID.match(p.name)]
    except OSError:
        return
    ranked = sorted(folders, key=lambda f: _order(_read_job(f.name) or {"id": f.name}), reverse=True)
    for folder in ranked[keep:]:
        shutil.rmtree(folder, ignore_errors=True)


def _store_job(audio, voice_id, voice_name, text, speed, device, seconds, fallback):
    """Range une génération dans le tampon temporaire. Retourne son identifiant (ou '' si le disque refuse : l'audio reste jouable)."""
    try:
        _prune(KEEP_JOBS - 1)
        job_id = datetime.now().strftime("%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:6]
        folder = Path(TTS_TEMP) / job_id
        folder.mkdir(parents=True, exist_ok=False)
        (folder / "audio.wav").write_bytes(audio)
        meta = {"id": job_id, "voice_id": voice_id, "voice_name": voice_name, "text": text[:12000], "speed": speed, "device": device,
                "seconds": seconds, "fallback": fallback, "bytes": len(audio), "order": time.time_ns(), "saved": "",
                "date": datetime.now().strftime("%d/%m/%Y %H:%M")}
        (folder / "job.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        _write_marker()
        return job_id
    except OSError:
        return ""


def _sorties_snapshot():
    try:
        return {p.name for p in Path(TTS_SORTIES).glob("jarvis_*.wav")}
    except OSError:
        return set()


def _purge_service_copy(before, size):
    """Le service XTTS écrit une copie de chaque génération dans VoiceTTS\\sorties : on retire celle de CETTE génération
    (un seul nouveau fichier, de la même taille que l'audio reçu). Les anciens fichiers ne sont jamais touchés."""
    if not PURGE_SERVICE_COPY:
        return
    try:
        new = [p for p in Path(TTS_SORTIES).glob("jarvis_*.wav") if p.name not in before]
        if len(new) == 1 and new[0].stat().st_size == size:
            new[0].unlink()
    except OSError:
        pass


def save_job(job_id):
    """Copie l'audio d'une génération dans le dossier permanent. Retourne le nom, ou lève ValueError."""
    meta = _read_job(job_id)
    source = Path(TTS_TEMP) / str(job_id) / "audio.wav"
    if meta is None or not source.is_file():
        raise ValueError("Cette génération n'existe plus (effacée après 3 générations).")
    def plain(value):
        return unicodedata.normalize("NFKD", str(value)).encode("ascii", "ignore").decode("ascii")   # « numéro » -> « numero »
    stem = slugify(plain(meta.get("voice_name") or meta.get("voice_id") or "voix"))[:20] + "_" + slugify(plain(meta.get("text", "")))[:25].strip("-")
    stem = stem.strip("_-") + "_" + str(job_id)[:15]
    try:
        Path(TTS_SAVED).mkdir(parents=True, exist_ok=True)
        target = Path(TTS_SAVED) / (stem + ".wav")
        number = 2
        while target.exists():
            if target.read_bytes() == source.read_bytes():
                break
            target = Path(TTS_SAVED) / (stem + "-" + str(number) + ".wav")
            number += 1
        else:
            shutil.copy2(source, target)
        meta["saved"] = target.name
        (source.parent / "job.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    except OSError as exc:
        raise ValueError("Sauvegarde impossible : " + (exc.strerror or exc.__class__.__name__))
    return target.name


def saved_list(limit=40):
    items = []
    try:
        files = [f for f in Path(TTS_SAVED).iterdir() if f.is_file() and f.suffix.lower() == ".wav"]
        for f in sorted(files, key=lambda f: f.stat().st_mtime, reverse=True)[:limit]:
            items.append({"name": f.name, "bytes": f.stat().st_size, "date": datetime.fromtimestamp(f.stat().st_mtime).strftime("%d/%m/%Y %H:%M")})
    except OSError:
        pass
    return items


def saved_file(name):
    name = str(name)
    if name != Path(name.replace("\\", "/")).name or not name.lower().endswith(".wav"):
        return None
    path = Path(TTS_SAVED) / name
    return path if path.is_file() else None



# --------------------------------------------------------------------------------------------- arrêt du service (bouton « Off »)
def _run(cmd, timeout=12):
    """Lance une petite commande Windows (jamais de shell) et renvoie (code, sortie). Remplaçable dans les tests."""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    done = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                          stdin=subprocess.DEVNULL, creationflags=flags)
    return done.returncode, done.stdout or ""


def _service_port():
    match = re.search(r":(\d{2,5})$", TTS_SERVICE_URL.rstrip("/"))
    return int(match.group(1)) if match else 8767


def _listening_pid(port):
    """PID du processus qui écoute sur 127.0.0.1:<port> (lecture de netstat, indépendante de la langue de Windows)."""
    try:
        _code, out = _run(["netstat", "-ano", "-p", "TCP"])
    except Exception:
        return None
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[0].upper() == "TCP" and parts[1] == f"127.0.0.1:{port}" and parts[2] in ("0.0.0.0:0", "127.0.0.1:0"):
            try:
                return int(parts[-1])
            except ValueError:
                return None
    return None


def _is_our_service(pid):
    """Sécurité : on ne tue QUE un processus dont la ligne de commande contient jarvis_tts_service."""
    try:
        _code, out = _run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                           f"(Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}').CommandLine"])
    except Exception:
        return False
    return "jarvis_tts_service" in out.lower()


def stop_service(force=False):
    """Arrête le service XTTS tout de suite (libère la mémoire de la carte graphique).
    Retourne (code HTTP, dict). Refuse si une génération est en cours (sauf force=True, utilisé par le bouton Stop) ; ne tue jamais un autre programme."""
    global TTS_PROCESS
    if _SPEAKING[0] > 0 and not force:
        return 409, {"error": "Une génération est en cours : attends sa fin avant d'arrêter le service vocal."}
    with TTS_START_LOCK:
        port = _service_port()
        pid = _listening_pid(port)
        how = ""
        if pid is not None:
            if not _is_our_service(pid):
                return 409, {"error": f"Le programme qui utilise le port {port} (PID {pid}) n'est pas le service vocal de Jarvis : je ne l'arrête pas."}
            try:
                _run(["taskkill", "/PID", str(pid), "/T", "/F"])
            except Exception as exc:
                return 500, {"error": "Arrêt impossible : " + fr_error(exc)}
            how = f"service vocal arrêté (PID {pid})"
            for _ in range(10):
                if _listening_pid(port) != pid:
                    break
                time.sleep(0.5)
            else:
                return 500, {"error": f"Le service vocal (PID {pid}) ne s'est pas arrêté. Ferme-le depuis le Gestionnaire des tâches."}
        if TTS_PROCESS is not None and TTS_PROCESS.poll() is None:
            try:
                TTS_PROCESS.terminate()
                TTS_PROCESS.wait(timeout=5)
            except Exception:
                try:
                    TTS_PROCESS.kill()
                except Exception:
                    pass
            how = how or "service vocal arrêté"
        TTS_PROCESS = None
    if not how:
        return 200, {"ok": True, "stopped": False, "message": "Le service vocal n'était pas lancé : rien à libérer."}
    return 200, {"ok": True, "stopped": True, "message": how[:1].upper() + how[1:] + ". La mémoire de la carte graphique est libérée ; il redémarrera à la prochaine génération."}


# --------------------------------------------------------------------------------------------- routes
def cancel_generation():
    """Bouton « Stop » : interrompt la génération en cours en coupant le service XTTS (il ne sait pas s'arrêter en plein calcul).
    La carte graphique est libérée tout de suite ; le service redémarre seul à la génération suivante."""
    with _SPEAK_LOCK:
        if _SPEAKING[0] <= 0:
            return 200, {"ok": True, "cancelled": False, "message": "Aucune génération en cours : rien à arrêter."}
        _CANCEL_EPOCH[0] += 1
    code, payload = stop_service(force=True)
    if code != 200:
        payload["cancelled"] = False
        return code, payload
    payload["cancelled"] = True
    payload["message"] = ("Génération arrêtée. Le service vocal a été coupé (carte graphique libérée) ; il se recharge tout seul à la prochaine génération, "
                          "ce qui prend quelques dizaines de secondes.")
    return 200, payload


def _form_voice_id(content_type, body):
    message = BytesParser(policy=policy.default).parsebytes(
        f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("utf-8") + body)
    if message.is_multipart():
        for part in message.iter_parts():
            if part.get_param("name", header="content-disposition") == "voice_id":
                return (part.get_payload(decode=True) or b"").decode("utf-8", errors="replace").strip()
    return ""


def _json_body(body):
    try:
        data = json.loads(body.decode("utf-8")) if body else {}
    except (ValueError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _create_profile(data):
    name = str(data.get("name", "")).strip()
    if not name:
        return 400, {"error": "Donne un nom à cette voix."}, None
    if len(name) > 60:
        return 400, {"error": "Le nom est limité à 60 caractères."}, None
    try:
        VOICE_PROFILES_ROOT.mkdir(parents=True, exist_ok=True)
        voice_id = slugify(name) + "-" + uuid.uuid4().hex[:6]
        folder = VOICE_PROFILES_ROOT / voice_id
        folder.mkdir(parents=False, exist_ok=False)
        (folder / "profile.json").write_text(json.dumps({"name": name, "created_at": datetime.now(timezone.utc).isoformat()}, ensure_ascii=False, indent=2), encoding="utf-8")
        profile = next(v for v in read_voice_profiles() if v["id"] == voice_id)
        return 201, {"ok": True, "voice": profile}, None
    except Exception as exc:
        return 500, {"error": f"Impossible de créer le profil : {exc}"}, None


def _rename_profile(data):
    voice_id = str(data.get("voice_id", ""))
    name = str(data.get("name", "")).strip()
    folder = get_profile_folder(voice_id)
    if folder is None:
        return 404, {"error": "Profil de voix introuvable."}, None
    if not name or len(name) > 60:
        return 400, {"error": "Le nom doit contenir entre 1 et 60 caractères."}, None
    try:
        meta_path = folder / "profile.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta["name"] = name
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        return 200, {"ok": True, "voices": read_voice_profiles()}, None
    except Exception as exc:
        return 500, {"error": f"Impossible de renommer le profil : {exc}"}, None


_REF_MIME = {".wav": "audio/wav", ".mp3": "audio/mpeg", ".flac": "audio/flac", ".ogg": "audio/ogg", ".m4a": "audio/mp4"}


def ref_file(voice_id, name):
    """Chemin d'un extrait de référence d'une voix, seulement s'il est bien dans le dossier de cette voix (aucun « .. », aucun autre type de fichier)."""
    folder = get_profile_folder(str(voice_id or ""))
    if folder is None or not isinstance(name, str) or not name or name != Path(name).name or Path(name).suffix.lower() not in AUDIO_EXTENSIONS:
        return None
    path = folder / name
    return path if path.is_file() else None


def _delete_ref(data):
    """Met un extrait de côté (dossier « _supprimes » de la voix : rien n'est effacé définitivement). Le dernier extrait ne peut pas être retiré :
    une voix sans extrait ne peut plus parler."""
    voice_id, name = str(data.get("voice_id", "")), data.get("file", "")
    path = ref_file(voice_id, name)
    if path is None:
        return 404, {"error": "Extrait introuvable."}, None
    folder = path.parent
    remaining = [p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in AUDIO_EXTENSIONS and p != path]
    if not remaining:
        return 400, {"error": "C'est le dernier extrait de cette voix : sans extrait, elle ne pourrait plus parler. Ajoute d'abord un autre extrait, ou supprime le profil entier."}, None
    try:
        aside = folder / "_supprimes"
        aside.mkdir(exist_ok=True)
        target = aside / (datetime.now().strftime("%Y%m%d_%H%M%S_") + path.name)
        shutil.move(str(path), str(target))
    except OSError as exc:
        return 500, {"error": "Impossible de retirer l'extrait : " + (exc.strerror or exc.__class__.__name__)}, None
    _journal("Voix XTTS : extrait retiré", "action", f"« {path.name} » retiré de la voix « {folder.name} » (mis de côté dans _supprimes).")
    return 200, {"ok": True, "voices": read_voice_profiles()}, None


def _delete_profile(data):
    folder = get_profile_folder(str(data.get("voice_id", "")))
    if folder is None:
        return 404, {"error": "Profil de voix introuvable."}, None
    try:
        shutil.rmtree(folder)
        return 200, {"ok": True, "voices": read_voice_profiles()}, None
    except Exception as exc:
        return 500, {"error": f"Impossible de supprimer le profil : {exc}"}, None


def _upload(content_type, body):
    if len(body) > MAX_UPLOAD_BYTES:
        return 413, {"error": "La taille totale de l’envoi dépasse 150 Mo."}, None
    try:
        voice_id = _form_voice_id(content_type, body)
        if not voice_id:
            raise ValueError("Choisis un profil de voix avant d’envoyer les fichiers.")
        saved = save_uploaded_audio(voice_id, content_type, body)
        return 200, {"ok": True, "saved": saved, "voices": read_voice_profiles()}, None
    except Exception as exc:
        return 400, {"error": fr_error(exc)}, None


def _speak(data):
    text = str(data.get("text", "")).strip()
    voice_id = str(data.get("voice_id", "")).strip()
    if not text:
        return 400, {"error": "Le texte à lire est vide."}, None
    if len(text) > 12000:
        return 413, {"error": "Le texte dépasse la limite de 12 000 caractères."}, None
    try:
        tts_speed = _tts_parse_speed(data.get("speed"))
    except ValueError as exc:
        return 400, {"error": str(exc)}, None
    folder = get_profile_folder(voice_id)
    if folder is None:
        return 400, {"error": "Sélectionne une voix dans le menu « Profil XTTS à utiliser » ou crée un profil dans ce studio."}, None
    refs = [p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in AUDIO_EXTENSIONS]
    if not refs:
        return 400, {"error": "Ce profil ne contient pas encore d'extrait audio."}, None
    try:
        spoken, carnet_hits = _carnet_apply(text, "tts")       # carnet de mots : prononciations choisies (le texte d'origine reste gardé tel quel)
    except Exception:
        spoken, carnet_hits = text, 0
    with _SPEAK_LOCK:
        if _SPEAKING[0] <= 0:
            _SPEAK_T0[0] = time.time()
        _SPEAKING[0] += 1
        epoch = _CANCEL_EPOCH[0]
    _TL.epoch = epoch
    try:
        wait_for_tts_ready()
        before = _sorties_snapshot()
        request = urllib.request.Request(
            f"{TTS_SERVICE_URL}/api/synthesize",
            data=json.dumps({"text": spoken, "voice_id": voice_id, "speed": tts_speed}, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(request, timeout=900) as response:
            audio_data = response.read()
            content_type = response.headers.get("Content-Type", "audio/wav")
            device = response.headers.get("X-Jarvis-Device", "")
            seconds = response.headers.get("X-Jarvis-Seconds", "")
            speed_hdr = response.headers.get("X-Jarvis-Speed", "")
            fallback = response.headers.get("X-Jarvis-Fallback", "0")
        headers = {}
        if device in ("cuda", "cpu"):
            headers["X-Jarvis-Device"] = device
        if re.fullmatch(r"[0-9.]{1,8}", seconds or ""):
            headers["X-Jarvis-Seconds"] = seconds
        if re.fullmatch(r"[0-9.]{1,6}", speed_hdr or ""):
            headers["X-Jarvis-Speed"] = speed_hdr
        headers["X-Jarvis-Fallback"] = "1" if fallback == "1" else "0"
        if carnet_hits:
            headers["X-Jarvis-Carnet"] = str(min(carnet_hits, 999))
        _purge_service_copy(before, len(audio_data))
        try:
            meta = json.loads((folder / "profile.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            meta = {}
        # « ephemeral » : lecture à voix haute du chat (menu des voix). Rien n'est rangé : cela n'évince pas les narrations du studio.
        job_id = "" if data.get("ephemeral") is True else _store_job(audio_data, voice_id, str(meta.get("name") or voice_id), text, tts_speed, device,
                            seconds if re.fullmatch(r"[0-9.]{1,8}", seconds or "") else "", fallback == "1")
        if job_id:
            headers["X-Jarvis-Job"] = job_id
        if content_type not in ("audio/wav", "audio/mpeg", "audio/flac", "audio/ogg", "audio/mp4"):
            content_type = "audio/wav"
        return 200, audio_data, content_type, headers
    except _Cancelled:
        return 409, {"error": "Génération arrêtée.", "cancelled": True}, None
    except urllib.error.HTTPError as exc:
        if _CANCEL_EPOCH[0] != epoch:
            return 409, {"error": "Génération arrêtée.", "cancelled": True}, None
        detail = exc.read().decode("utf-8", errors="replace")
        try:
            error = json.loads(detail).get("error", detail[:1000])
        except Exception:
            error = detail[:1000]
        return exc.code, {"error": error or f"Service vocal HTTP {exc.code}"}, None
    except Exception as exc:
        if _CANCEL_EPOCH[0] != epoch:
            return 409, {"error": "Génération arrêtée.", "cancelled": True}, None
        return 502, {"error": fr_error(exc)}, None
    finally:
        _TL.epoch = None
        with _SPEAK_LOCK:
            _SPEAKING[0] -= 1


# --------------------------------------------------------------------------------------------- carnet de mots (1.6.0)
# Un seul carnet, deux sens :
#   « dit »     = comment lire le mot à voix haute (la voix clonée et la lecture du chat remplacent le mot écrit par sa prononciation) ;
#   « entendu » = ce que la dictée entend de travers : remplacé par le mot écrit (le mot écrit est aussi donné à Whisper comme aide de vocabulaire).
# Le texte d'origine n'est jamais modifié : seul le texte envoyé au moteur de voix (ou rendu par la dictée) est transformé.
CARNET_PATH = TTS_ROOT / "carnet_mots.json"
CARNET_MAX = 300
_CARNET_LOCK = threading.Lock()
_CARNET_CACHE = {"key": None, "entries": [], "tts": None, "stt": None}


def _carnet_text(value, limit):
    text = re.sub(r"\s+", " ", str(value or "")).strip().strip("«»\"'“”‘’ ").strip()
    if len(text) > limit or re.search(r"[\x00-\x1f]", text):
        raise ValueError("Mot trop long ou illisible (" + str(limit) + " caractères au maximum).")
    return text


def _carnet_key(word):
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", str(word)).casefold()).strip()


def carnet_load():
    """Liste des entrées {'mot', 'dit', 'entendu': [...]} ; fichier absent ou abîmé → liste vide (jamais d'exception)."""
    try:
        stat = CARNET_PATH.stat()
        key = (stat.st_mtime_ns, stat.st_size)
    except OSError:
        _CARNET_CACHE.update(key=None, entries=[], tts=None, stt=None)
        return []
    if _CARNET_CACHE["key"] == key:
        return [dict(e, entendu=list(e["entendu"])) for e in _CARNET_CACHE["entries"]]
    try:
        raw = json.loads(CARNET_PATH.read_text(encoding="utf-8"))
        rows = raw.get("mots") if isinstance(raw, dict) else raw
    except (OSError, ValueError):
        return []
    entries, seen = [], set()
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        try:
            mot = _carnet_text(row.get("mot"), 60)
            dit = _carnet_text(row.get("dit"), 120)
            heard = [_carnet_text(x, 60) for x in (row.get("entendu") or []) if str(x).strip()][:12]
        except ValueError:
            continue
        if not mot or _carnet_key(mot) in seen:
            continue
        seen.add(_carnet_key(mot))
        entries.append({"mot": mot, "dit": dit, "entendu": heard})
    _CARNET_CACHE.update(key=key, entries=entries, tts=None, stt=None)
    return [dict(e, entendu=list(e["entendu"])) for e in entries]


def carnet_save(entries):
    """Écriture atomique ; lève ValueError si le disque refuse."""
    clean = [{"mot": e["mot"], "dit": e.get("dit", ""), "entendu": list(e.get("entendu") or [])} for e in entries][:CARNET_MAX]
    try:
        CARNET_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = CARNET_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps({"version": 1, "mots": clean}, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, CARNET_PATH)
    except OSError as exc:
        raise ValueError("Écriture du carnet impossible : " + (exc.strerror or exc.__class__.__name__))
    _CARNET_CACHE["key"] = None


def carnet_set(mot, dit=None, entendu=None):
    """Ajoute ou complète une entrée. dit : prononciation (None = inchangée, '' = effacée). entendu : variantes mal entendues à AJOUTER.
    Retourne l'entrée enregistrée, relue depuis le disque. Lève ValueError."""
    mot = _carnet_text(mot, 60)
    if not mot:
        raise ValueError("Dis-moi quel mot noter.")
    if dit is not None:
        dit = _carnet_text(dit, 120)
        if dit and _carnet_key(dit) == _carnet_key(mot):
            raise ValueError("« " + mot + " » se lit déjà comme il s'écrit : rien à changer.")
    heard = []
    for item in ([entendu] if isinstance(entendu, str) else list(entendu or [])):
        item = _carnet_text(item, 60)
        if not item:
            continue
        if len(_carnet_key(item)) < 2:
            raise ValueError("Une seule lettre est trop courte pour corriger la dictée.")
        if _carnet_key(item) == _carnet_key(mot):
            raise ValueError("« " + mot + " » est déjà écrit pareil : rien à corriger.")
        heard.append(item)
    with _CARNET_LOCK:
        entries = carnet_load()
        found = next((e for e in entries if _carnet_key(e["mot"]) == _carnet_key(mot)), None)
        if found is None:
            if len(entries) >= CARNET_MAX:
                raise ValueError("Le carnet est plein (" + str(CARNET_MAX) + " mots). Retire d'abord quelques mots.")
            found = {"mot": mot, "dit": "", "entendu": []}
            entries.append(found)
        else:
            found["mot"] = mot
        if dit is not None:
            found["dit"] = dit
        for item in heard:
            others = [e for e in entries if e is not found and any(_carnet_key(x) == _carnet_key(item) for x in e["entendu"])]
            for other in others:                      # une même variante ne peut mener qu'à un seul mot
                other["entendu"] = [x for x in other["entendu"] if _carnet_key(x) != _carnet_key(item)]
            if not any(_carnet_key(x) == _carnet_key(item) for x in found["entendu"]):
                found["entendu"].append(item)
        del found["entendu"][12:]
        carnet_save(entries)
    again = next((e for e in carnet_load() if _carnet_key(e["mot"]) == _carnet_key(mot)), None)
    if again is None:
        raise ValueError("Le carnet n'a pas gardé ce mot après l'écriture.")
    return again


def carnet_remove(mot):
    """Retire un mot (ou une variante entendue). Retourne True si quelque chose a été retiré."""
    key = _carnet_key(_carnet_text(mot, 60))
    with _CARNET_LOCK:
        entries = carnet_load()
        kept = [e for e in entries if _carnet_key(e["mot"]) != key]
        changed = len(kept) != len(entries)
        if not changed:
            for e in kept:
                before = len(e["entendu"])
                e["entendu"] = [x for x in e["entendu"] if _carnet_key(x) != key]
                changed = changed or len(e["entendu"]) != before
        if changed:
            carnet_save(kept)
    return changed


def carnet_remove_variant(mot, variant):
    """V1.7.1 : retire UNE variante entendue d'un mot précis (le mot reste dans le carnet). Ne touche jamais un autre mot qui s'écrirait comme la variante."""
    mkey = _carnet_key(_carnet_text(mot, 60))
    vkey = _carnet_key(_carnet_text(variant, 60))
    with _CARNET_LOCK:
        entries = carnet_load()
        changed = False
        for e in entries:
            if _carnet_key(e["mot"]) == mkey:
                before = len(e["entendu"])
                e["entendu"] = [x for x in e["entendu"] if _carnet_key(x) != vkey]
                changed = changed or len(e["entendu"]) != before
        if changed:
            carnet_save(entries)
    return changed


def _carnet_regex(phrase):
    parts = [re.escape(p) for p in str(phrase).split()]
    return re.compile(r"(?<![\w])" + r"\s+".join(parts) + r"(?![\w])", re.IGNORECASE)


def _carnet_rules(direction):
    """[(regex, remplacement)] — les expressions les plus longues d'abord (« GTX 960M » avant « GTX »). Mises en cache jusqu'à la prochaine écriture."""
    entries = carnet_load()
    stamp = _CARNET_CACHE["key"]
    cached = _CARNET_CACHE.get(direction)
    if cached is not None and stamp is not None:
        return cached
    pairs = []
    for e in entries:
        if direction == "tts" and e["dit"]:
            pairs.append((e["mot"], e["dit"]))
        if direction == "stt":
            pairs.extend((x, e["mot"]) for x in e["entendu"])
    pairs.sort(key=lambda p: -len(p[0]))
    rules = [(_carnet_regex(a), b) for a, b in pairs]
    if stamp is not None:
        _CARNET_CACHE[direction] = rules
    return rules


def _carnet_apply(text, direction):
    text = str(text or "")
    count = 0
    for regex, repl in _carnet_rules(direction):
        text, n = regex.subn(lambda _m, r=repl: r, text)
        count += n
    return text, count


def carnet_apply_tts(text):
    """Texte à envoyer au moteur de voix : chaque mot du carnet remplacé par sa prononciation."""
    return _carnet_apply(text, "tts")[0]


def carnet_apply_stt(text):
    """Texte dicté : chaque variante mal entendue remplacée par le mot écrit."""
    return _carnet_apply(text, "stt")[0]


def carnet_prompt_words(limit=30):
    """Mots écrits à glisser dans l'aide de vocabulaire de Whisper (les plus récents d'abord ; ceux qui ont des variantes entendues en priorité)."""
    entries = carnet_load()
    entries.sort(key=lambda e: (0 if e["entendu"] else 1))
    words, total = [], 0
    for e in entries:
        if total + len(e["mot"]) > 300 or len(words) >= limit:
            break
        words.append(e["mot"])
        total += len(e["mot"]) + 2
    return words


def carnet_public():
    return {"entries": carnet_load(), "max": CARNET_MAX, "path": str(CARNET_PATH)}


# ---- le carnet par le chat
_CQ = r"[«\"“]?\s*"
_CE = r"\s*[»\"”]?"
_C_PRON = [
    re.compile(r"^(?:jarvis[ ,]+)?(?:(?:peux|pourrais|pouvez)[ -](?:tu|vous)\s+)?(?:prononce|prononces|prononcer)\s+(?:le mot\s+|le nom\s+|le sigle\s+)?" + _CQ + r"(?P<mot>.+?)" + _CE + r"\s+(?:comme|ainsi\s*:|ainsi|de la fa[çc]on suivante\s*:?|de cette fa[çc]on\s*:?)\s*" + _CQ + r"(?P<dit>.+?)" + _CE + r"\s*[.!]?$", re.IGNORECASE),
    re.compile(r"^(?:jarvis[ ,]+)?(?:le mot\s+|le nom\s+|le sigle\s+|l'acronyme\s+)?" + _CQ + r"(?P<mot>.+?)" + _CE + r"\s+se\s+prononce\s+(?:comme\s+|:\s*)?" + _CQ + r"(?P<dit>.+?)" + _CE + r"\s*[.!]?$", re.IGNORECASE),
    re.compile(r"^(?:jarvis[ ,]+)?la\s+(?:bonne\s+)?prononciation\s+(?:de|du mot)\s+" + _CQ + r"(?P<mot>.+?)" + _CE + r"\s+(?:est|c'est|:)\s*" + _CQ + r"(?P<dit>.+?)" + _CE + r"\s*[.!]?$", re.IGNORECASE),
]
_C_HEARD = [
    re.compile(r"^(?:jarvis[ ,]+)?(?:quand|lorsque|si)\s+(?:je\s+dis|j'entends|tu\s+entends|tu\s+comprends|tu\s+transcris|tu\s+[ée]coutes?|la\s+dict[ée]e\s+(?:entend|[ée]crit|comprend))\s+" + _CQ + r"(?P<ent>.+?)" + _CE + r"\s*[,;:]?\s+(?:alors\s+|tu\s+)?(?:[ée]cris|[ée]crit|mets|met|corrige(?:\s+en)?|transcris|remplace\s+par)\s+" + _CQ + r"(?P<mot>.+?)" + _CE + r"\s*[.!]?$", re.IGNORECASE),
    re.compile(r"^(?:jarvis[ ,]+)?(?:corrige|remplace)\s+" + _CQ + r"(?P<ent>.+?)" + _CE + r"\s+(?:en|par)\s+" + _CQ + r"(?P<mot>.+?)" + _CE + r"\s+(?:dans|[àa]|lors de|pour)\s+(?:la\s+)?(?:dict[ée]e|transcription|reconnaissance vocale)\s*[.!]?$", re.IGNORECASE),
]
_C_LEARN = [
    re.compile(r"^(?:jarvis[ ,]+)?(?:retiens|apprends|m[ée]morise|note)\s+(?:le\s+mot|le\s+nom|le\s+terme|ce\s+mot)\s*:?\s*" + _CQ + r"(?P<mot>.+?)" + _CE + r"(?:\s+(?:au|dans\s+le|dans\s+mon)\s+carnet(?:\s+de\s+mots)?)?\s*[.!]?$", re.IGNORECASE),
    re.compile(r"^(?:jarvis[ ,]+)?ajoute\s+(?:le\s+mot\s+)?" + _CQ + r"(?P<mot>.+?)" + _CE + r"\s+(?:au|dans\s+le|dans\s+mon)\s+carnet(?:\s+de\s+mots)?\s*[.!]?$", re.IGNORECASE),
]
_C_SHOW = re.compile(r"^(?:jarvis[ ,]+)?(?:(?:peux|pourrais|pouvez)[ -](?:tu|vous)\s+)?(?:montre|affiche|liste|donne|lis|ouvre|rappelle)(?:[ -]moi)?\s+(?:le|mon|ton|la liste d[eu]|la liste des)\s*(?:carnet\s+de\s+mots|mots du carnet|carnet)\b|^(?:jarvis[ ,]+)?(?:qu'est-ce qu'il y a|qu'y a-t-il|quels mots (?:y a-t-il|sont))\s+dans\s+(?:le|mon)\s+carnet(?:\s+de\s+mots)?\s*\??$", re.IGNORECASE)
_C_REMOVE = [
    re.compile(r"^(?:jarvis[ ,]+)?(?:retire|enl[èe]ve|supprime|efface|oublie)\s+(?:le\s+mot\s+)?" + _CQ + r"(?P<mot>.+?)" + _CE + r"\s+du\s+carnet(?:\s+de\s+mots)?\s*[.!]?$", re.IGNORECASE),
    re.compile(r"^(?:jarvis[ ,]+)?oublie\s+le\s+mot\s+" + _CQ + r"(?P<mot>.+?)" + _CE + r"\s*[.!]?$", re.IGNORECASE),
]
# V1.6.2 : « Efface ce qu'il y a dans le carnet de mots » (vider TOUT le carnet) — avant, la phrase tombait dans le carnet de contacts de Mails.
# Texte comparé sans accents ni apostrophes. « supprime le mot X du carnet » reste le retrait d'UN mot (_C_REMOVE).
_C_CLEAR = re.compile(
    r"^(?:jarvis )?(?:(?:peux|pourrais|pouvez) (?:tu|vous) )?"
    r"(?:(?:efface|effaces|effacer|effacez|vide|vides|vider|videz|supprime|supprimes|supprimer|supprimez|enleve|enleves|enlever|retire|retires|retirer|oublie|oublies|oublier|reinitialise|reinitialiser|nettoie|nettoies|nettoyer)"
    r" (?:tout |tous |toutes )?(?:(?:tout )?ce qu il y a (?:dans|sur) |ce qui est (?:dans|sur) |le contenu (?:du|de) |tous les mots (?:du|de|dans) |tout (?:le |de |du |dans )?)?"
    r"(?:le |mon |ton |notre )?carnet de mots"
    r"|remets? (?:le |mon |ton )?carnet de mots a zero)"
    r"(?: s il te plait| stp| svp)?$")


def _carnet_clear_request(text):
    f = unicodedata.normalize("NFD", str(text or "").casefold().replace("\u2019", "'"))
    f = "".join(ch for ch in f if unicodedata.category(ch) != "Mn")
    f = re.sub(r"[^a-z0-9]+", " ", f).strip()
    return bool(f) and len(f) < 120 and bool(_C_CLEAR.match(f))


_CARNET_FIRST = (r"\bcarnet de mots\b|^(?:jarvis )?(?:(?:peux|pourrais|pouvez) (?:tu|vous) )?(?:prononce|prononces|prononcer)\b|"
                 r"\bse prononce\b|\bla (?:bonne )?prononciation de\b|"
                 r"^(?:jarvis )?(?:quand|lorsque|si) (?:je dis|j entends|j'entends|tu entends|tu comprends|tu transcris)\b.*\b(?:ecris|écris|mets|met|corrige|transcris|remplace)\b|"
                 r"^(?:jarvis )?(?:retiens|apprends|memorise|mémorise|note) (?:le mot|le nom|le terme|ce mot)\b|^(?:jarvis )?oublie le mot\b")
MODULE["chat_first"] = _CARNET_FIRST
MODULE["chat_priority"] = r"\bcarnet de mots\b|\bmots du carnet\b"   # V1.6.1 : passe avant le carnet de contacts du module Mails


def _carnet_show_text(limit=25):
    entries = carnet_load()
    if not entries:
        return ("Le carnet de mots est vide. Exemples : « Prononce ASUS comme azouss », « Quand j'entends cuber nétesse, écris Kubernetes », "
                "« Retiens le mot Jarvis ».")
    lines = []
    for e in entries[:limit]:
        bits = []
        if e["dit"]:
            bits.append("se lit « " + e["dit"] + " »")
        if e["entendu"]:
            bits.append("dictée : « " + " », « ".join(e["entendu"]) + " » → corrigé")
        lines.append("• " + e["mot"] + (" — " + " · ".join(bits) if bits else " — mot donné à la dictée comme aide de vocabulaire"))
    more = ("\n… et " + str(len(entries) - limit) + " autre(s) dans la fenêtre 🎙 Studio vocal.") if len(entries) > limit else ""
    return "Ton carnet de mots (" + str(len(entries)) + ") :\n" + "\n".join(lines) + more


def _carnet_undoer(previous):
    def undo():
        try:
            carnet_save(previous)
            return "Carnet de mots remis comme avant."
        except ValueError as exc:
            return (False, "Annulation impossible : " + str(exc))
    return undo


def _carnet_note_undo(ctx, cid, label, previous):
    fn = getattr(ctx, "note_undo", None)
    if callable(fn) and cid and not str(cid).startswith("__"):
        try:
            fn(cid, label, _carnet_undoer(previous), "reglage")
        except Exception:
            pass


def chat(ctx, cid, message):
    """Le carnet de mots par le chat : prononciation, correction de la dictée, mot à retenir, liste, retrait. Reconnaissance déterministe ; l'effet est relu."""
    _CTX[0] = ctx
    text = str(message or "").strip().replace("’", "'")
    if not text or len(text) > 260 or str(cid) == "__probe__":
        return None
    try:
        for rx in _C_PRON:
            m = rx.match(text)
            if m:
                before = carnet_load()
                entry = carnet_set(m.group("mot"), dit=m.group("dit"))
                trial = carnet_apply_tts("Bonjour, " + entry["mot"] + ".")
                if entry["dit"] and entry["dit"].casefold() not in trial.casefold():
                    return {"reply": "NON vérifié : j'ai écrit la prononciation dans le carnet mais l'essai de lecture ne la montre pas. Rien n'est garanti."}
                _carnet_note_undo(ctx, cid, "carnet de mots : prononciation de « " + entry["mot"] + " »", before)
                _journal("Carnet de mots", "carnet", "prononciation : " + entry["mot"] + " → " + entry["dit"])
                return {"reply": "✓ Noté dans le carnet : « " + entry["mot"] + " » sera lu « " + entry["dit"] + " » (voix clonée et lecture à voix haute). "
                                 "Relu dans le carnet : essai « Bonjour, " + entry["mot"] + ". » → « " + trial + " ». Le texte écrit reste inchangé."}
        for rx in _C_HEARD:
            m = rx.match(text)
            if m:
                before = carnet_load()
                entry = carnet_set(m.group("mot"), entendu=[m.group("ent")])
                heard = _carnet_text(m.group("ent"), 60)
                trial = carnet_apply_stt("j'ai dit " + heard + " hier")
                if entry["mot"].casefold() not in trial.casefold():
                    return {"reply": "NON vérifié : la correction est écrite dans le carnet mais l'essai de dictée ne l'applique pas."}
                _carnet_note_undo(ctx, cid, "carnet de mots : « " + heard + " » → « " + entry["mot"] + " »", before)
                _journal("Carnet de mots", "carnet", "dictée : " + heard + " → " + entry["mot"])
                return {"reply": "✓ Noté dans le carnet : quand la dictée entend « " + heard + " », elle écrira « " + entry["mot"] + " ». "
                                 "Relu : « j'ai dit " + heard + " hier » → « " + trial + " ». « " + entry["mot"] + " » est aussi donné à la dictée comme aide de vocabulaire. "
                                 "S'applique à partir de la prochaine dictée."}
        for rx in _C_LEARN:
            m = rx.match(text)
            if m:
                before = carnet_load()
                entry = carnet_set(m.group("mot"))
                _carnet_note_undo(ctx, cid, "carnet de mots : « " + entry["mot"] + " »", before)
                _journal("Carnet de mots", "carnet", "mot retenu : " + entry["mot"])
                return {"reply": "✓ « " + entry["mot"] + " » est dans le carnet (relu). La dictée l'a désormais comme aide de vocabulaire. "
                                 "Dis « Prononce " + entry["mot"] + " comme … » pour fixer sa lecture à voix haute."}
        if _C_SHOW.match(text):
            reply = _carnet_show_text()
            if re.match(r"^(?:jarvis[ ,]+)?(?:ouvre|rappelle)\b", text, re.I):
                return {"reply": reply, "action": {"module": "studio_vocal"}}
            return {"reply": reply}
        if _carnet_clear_request(text):
            before = carnet_load()
            if not before:
                return {"reply": "Le carnet de mots est déjà vide : il n'y a rien à effacer."}
            safe = CARNET_PATH.with_name("carnet_mots_avant_vidage.json")
            try:
                safe.write_text(json.dumps({"version": 1, "mots": before}, ensure_ascii=False, indent=1), encoding="utf-8")
            except OSError:
                safe = None                                                    # copie de sécurité impossible : l'annulation en mémoire reste possible
            with _CARNET_LOCK:
                carnet_save([])
            if carnet_load():
                return {"reply": "NON vérifié : le carnet de mots n'est pas vide après la demande. Rien n'est garanti."}
            _carnet_note_undo(ctx, cid, "carnet de mots : vidé (" + str(len(before)) + " mot" + ("s" if len(before) > 1 else "") + ")", before)
            _journal("Carnet de mots", "carnet", "carnet vidé : " + str(len(before)) + " mot(s)")
            return {"reply": "✓ Le carnet de mots est vidé (" + str(len(before)) + " mot" + ("s" if len(before) > 1 else "") + " effacé" + ("s" if len(before) > 1 else "") + ", relu : il est vide). "
                             "Pour les remettre : « annule le dernier réglage »"
                             + (" (ou la copie « carnet_mots_avant_vidage.json » à côté du carnet)." if safe else ".")}
        for rx in _C_REMOVE:
            m = rx.match(text)
            if m:
                before = carnet_load()
                gone = carnet_remove(m.group("mot"))
                still = any(_carnet_key(e["mot"]) == _carnet_key(m.group("mot")) for e in carnet_load())
                if not gone:
                    return {"reply": "« " + _carnet_text(m.group("mot"), 60) + " » n'est pas dans le carnet de mots."}
                if still:
                    return {"reply": "NON vérifié : « " + _carnet_text(m.group("mot"), 60) + " » est toujours dans le carnet après la demande."}
                _carnet_note_undo(ctx, cid, "carnet de mots : retrait de « " + _carnet_text(m.group("mot"), 60) + " »", before)
                _journal("Carnet de mots", "carnet", "mot retiré : " + _carnet_text(m.group("mot"), 60))
                return {"reply": "✓ « " + _carnet_text(m.group("mot"), 60) + " » est retiré du carnet (relu : il n'y est plus)."}
    except ValueError as exc:
        return {"reply": str(exc)}
    return None


# --------------------------------------------------------------------------------------------- contrat Jarvis
def init(ctx):
    """Au démarrage de Jarvis (pas au rechargement à chaud) : efface le temporaire d'une session précédente."""
    _CTX[0] = ctx
    try:
        if Path(TTS_TEMP).is_dir():
            try:
                same_session = _marker().read_text(encoding="utf-8").strip() == str(os.getpid())
            except OSError:
                same_session = False
            if not same_session:
                _wipe_temp()
    except OSError:
        pass


def shutdown(ctx):
    """À la fermeture de Jarvis : arrête le service vocal qu'il a lancé."""
    global TTS_PROCESS
    if TTS_PROCESS is not None and TTS_PROCESS.poll() is None:
        try:
            TTS_PROCESS.terminate()
            TTS_PROCESS.wait(timeout=5)
        except Exception:
            try:
                TTS_PROCESS.kill()
            except Exception:
                pass
    _wipe_temp()


def busy():
    return _SPEAKING[0] > 0


def jobs():
    """V1.6.3 : génération vocale un peu longue, pour le bandeau « Tâches en cours » de Jarvis (les phrases courtes n'y passent pas)."""
    try:
        if _SPEAKING[0] > 0 and time.time() - _SPEAK_T0[0] >= SPEAK_SHOW_AFTER:
            return [{"id": "voix", "titre": "🔊 Studio vocal : génération de la voix", "detail": "en cours depuis %d s" % int(time.time() - _SPEAK_T0[0]),
                     "stop": "/api/mod/studio_vocal/speak/cancel", "stop_body": {}}]
    except Exception:
        return []
    return []


def emergency_stop():
    """Arrêt d'urgence de Jarvis : interrompt la génération vocale en cours (coupe le service XTTS)."""
    try:
        if _SPEAKING[0] <= 0:
            return []
        _code, payload = cancel_generation()
        return ["Studio vocal : génération en cours"] if payload.get("cancelled") else []
    except Exception:
        return []


def handle(method, sub, query, body, ctx):
    _CTX[0] = ctx
    if method == "GET" and sub == "/voices":
        try:
            bootstrap_legacy_profile()
            return 200, {"voices": read_voice_profiles(), "root": str(VOICE_PROFILES_ROOT)}, None
        except Exception as exc:
            return 500, {"error": fr_error(exc)}, None
    if method == "GET" and sub == "/tts-status":
        status = tts_service_status()
        if status.get("state") == "stopped":
            status["message"] = "Le service vocal sera lancé à la première lecture."
        return 200, status, None
    if method == "GET" and sub == "/jobs":
        return 200, {"jobs": tts_jobs(), "keep": KEEP_JOBS}, None
    if method == "GET" and sub == "/audio":
        job_id = (query.get("job") or [""])[0]
        path = Path(TTS_TEMP) / job_id / "audio.wav" if _JOB_ID.match(job_id) else None
        if path is None or not path.is_file():
            return 404, {"error": "Cette génération n'existe plus."}, None
        return 200, path.read_bytes(), "audio/wav"
    if method == "GET" and sub == "/saved":
        return 200, {"saved": saved_list(), "folder": str(TTS_SAVED)}, None
    if method == "GET" and sub == "/savedfile":
        target = saved_file((query.get("name") or [""])[0])
        if target is None:
            return 404, {"error": "Fichier introuvable."}, None
        return 200, target.read_bytes(), "audio/wav"
    if method == "POST" and sub == "/save":
        data = _json_body(body)
        if data is None:
            return 400, {"error": "Corps JSON invalide."}, None
        try:
            return 200, {"ok": True, "name": save_job(str(data.get("job", ""))), "folder": str(TTS_SAVED)}, None
        except ValueError as exc:
            return (404 if "n'existe plus" in str(exc) else 400), {"error": str(exc)}, None
    if method == "POST" and sub == "/speak/cancel":
        code, payload = cancel_generation()
        return code, payload, None
    if method == "POST" and sub == "/tts-stop":
        code, payload = stop_service()
        return code, payload, None
    if method == "GET" and sub == "/voices/ref":
        path = ref_file((query.get("voice") or [""])[0], (query.get("file") or [""])[0])
        if path is None:
            return 404, {"error": "Extrait introuvable."}, None
        return 200, path.read_bytes(), _REF_MIME.get(path.suffix.lower(), "application/octet-stream")
    if method == "POST" and sub == "/voices/upload":
        return _upload(getattr(ctx, "content_type", ""), body)
    if method == "GET" and sub == "/carnet":
        return 200, carnet_public(), None
    if method == "POST" and sub in ("/carnet/set", "/carnet/delete", "/carnet/essai"):
        if len(body) > 100_000:
            return 413, {"error": "Message trop volumineux."}, None
        data = _json_body(body)
        if data is None:
            return 400, {"error": "Corps JSON invalide."}, None
        try:
            if sub == "/carnet/essai":
                text = str(data.get("text", ""))[:2000]
                return 200, {"lu": carnet_apply_tts(text), "dicte": carnet_apply_stt(text)}, None
            if sub == "/carnet/delete":
                if str(data.get("de", "")).strip():          # V1.7.1 : {"de": mot, "mot": variante} = retire seulement cette variante de ce mot
                    return 200, {"ok": True, "removed": carnet_remove_variant(data.get("de", ""), data.get("mot", "")), "entries": carnet_load()}, None
                return 200, {"ok": True, "removed": carnet_remove(data.get("mot", "")), "entries": carnet_load()}, None
            heard = data.get("entendu")
            if isinstance(heard, str):
                heard = [x for x in re.split(r"[;\n]+", heard) if x.strip()]
            entry = carnet_set(data.get("mot", ""), dit=(str(data["dit"]) if "dit" in data and data["dit"] is not None else None),
                               entendu=heard if isinstance(heard, list) else None)
            return 200, {"ok": True, "entry": entry, "entries": carnet_load()}, None
        except ValueError as exc:
            return 400, {"error": str(exc)}, None
    if method == "POST" and sub in ("/voices/create", "/voices/rename", "/voices/delete", "/voices/refs/delete", "/speak"):
        if len(body) > 1_000_000:
            return 413, {"error": "Message trop volumineux."}, None
        data = _json_body(body)
        if data is None:
            return 400, {"error": "Corps JSON invalide."}, None
        if sub == "/speak":
            return _speak(data)
        return {"/voices/create": _create_profile, "/voices/rename": _rename_profile, "/voices/delete": _delete_profile, "/voices/refs/delete": _delete_ref}[sub](data)
    return 404, {"error": "Introuvable."}, None


def self_test():
    """Sans carte, sans service ni réseau : la logique doit être saine."""
    assert _tts_parse_speed(None) == 1.0 and _tts_parse_speed("1,25") == 1.25
    for bad in (0.2, 3, "vite", True):
        try:
            _tts_parse_speed(bad)
        except ValueError:
            continue
        raise AssertionError("vitesse invalide acceptée")
    assert get_profile_folder("../x") is None and get_profile_folder("") is None
    assert slugify("Voix Narrateur !") == "voix-narrateur"
    assert _tts_python()[1] in ("cpu", "gpu")
    assert _service_port() == 8767
    assert _JOB_ID.match("20261101_120000_abcdef") and not _JOB_ID.match("../x")
    assert ref_file("../x", "a.wav") is None and ref_file("", "") is None
    assert cancel_generation()[1]["cancelled"] is False, "rien à arrêter quand aucune génération n'est en cours"
    assert saved_file("../x.wav") is None and saved_file("a.exe") is None and _read_job("../x") is None
    for ok in ("Efface ce qu'il y a dans le carnet de mots.", "Vide le carnet de mots", "Supprime tous les mots du carnet de mots", "Remets le carnet de mots à zéro",
               "Jarvis, peux-tu effacer tout le contenu du carnet de mots s'il te plaît"):
        assert _carnet_clear_request(ok), ok
    for bad in ("Supprime le mot Asus du carnet de mots", "Efface le carnet d'adresses", "Montre le carnet de mots", "Efface le dernier mail", "Retiens le mot Jarvis"):
        assert not _carnet_clear_request(bad), bad


# --------------------------------------------------------------------------------------------- page
def body_html():
    return r"""
<p class="modal-intro">Cet outil est indépendant de la lecture habituelle de Jarvis. Importe des extraits audio directement ici. Chaque voix est conservée dans son propre dossier local ; changer de voix ne supprime pas les anciennes références.</p>
  <div class="voice-grid">
   <section class="panel-card">
    <h3>Créer un nouveau profil</h3>
    <form id="createVoiceForm">
     <div class="field"><label for="newVoiceName">Nom à donner à cette voix</label><input id="newVoiceName" type="text" maxlength="60" placeholder="Ex. Voix narrateur" required></div>
     <div class="field"><label for="newVoiceFiles">Extraits de référence (MP3, WAV, FLAC, OGG, M4A)</label><input id="newVoiceFiles" type="file" accept=".mp3,.wav,.flac,.ogg,.m4a,audio/*" multiple required><span class="tiny-note">Tu peux sélectionner plusieurs fichiers de la même voix. Maximum 50 Mo par fichier, 150 Mo par envoi.</span></div>
     <button class="primary-small" id="createVoiceBtn" type="submit">Créer le profil et importer les extraits</button>
    </form><div id="createVoiceStatus" class="panel-status"></div>
   </section>
   <section class="panel-card">
    <h3>Mes profils de voix</h3>
    <div id="voiceProfilesList" class="voice-list"><div class="tiny-note">Chargement des profils…</div></div>
   </section>
   <section class="panel-card" id="editVoiceCard" style="grid-column:1/-1">
    <form id="addRefsForm">
     <h3>Modifier une voix existante</h3>
     <div class="field"><label for="addRefsVoice">Voix à modifier</label><select id="addRefsVoice" required></select></div>
     <div class="field"><label>Extraits de cette voix <span class="tiny-note">(écouter, mettre en pause, ou retirer ceux qui ne conviennent pas)</span></label><div id="refsList" class="refs-list" style="max-height:340px;overflow:auto"></div></div>
     <div id="refsStatus" class="panel-status"></div>
     <div class="field"><label for="addRefsFiles">Sélectionner un fichier (ou plusieurs) à ajouter à cette voix</label><input id="addRefsFiles" type="file" accept=".mp3,.wav,.flac,.ogg,.m4a,audio/*" multiple required></div>
     <button class="primary-small" id="addRefsBtn" type="submit">Ajouter un extrait</button>
    </form><div id="addRefsStatus" class="panel-status"></div>
   </section>
  </div>
  <hr class="modal-divider">
  <section class="panel-card">
   <h3>Générer une narration avec une voix clonée</h3><div class="field"><label for="activeVoice">Profil XTTS à utiliser</label><select id="activeVoice" class="select-voice" style="max-width:100%"><option value="">Choisir un profil</option></select></div>
   <div class="field"><label for="ttsText">Texte à lire</label><div style="display:flex;gap:8px;align-items:flex-start"><textarea id="ttsText" class="read-text" maxlength="12000" placeholder="Écris ici le texte que tu veux entendre…" style="flex:1;min-width:0"></textarea><button id="ttsMic" class="iconbtn" type="button" title="Dicter le texte à lire">🎤</button></div></div>
   <div class="field"><label for="ttsSpeed">Vitesse de lecture</label>
   <div style="display:flex;gap:10px;align-items:center"><input id="ttsSpeed" type="range" min="0.5" max="2" step="0.05" value="1" style="flex:1;min-width:0" aria-label="Vitesse de lecture"><input id="ttsSpeedNum" type="text" inputmode="decimal" value="1.00" style="width:76px;text-align:center" aria-label="Vitesse précise"><button id="ttsSpeedReset" class="iconbtn" type="button" title="Revenir à la vitesse normale">1×</button></div>
   <div class="tiny-note" style="margin-top:6px">0,5 = deux fois plus lent · 1 = normal · 2 = deux fois plus rapide. Tape une valeur précise (ex. 1,25) ou déplace la barre. S'applique à la prochaine génération.</div></div>
   <div style="display:flex;gap:10px;flex-wrap:wrap"><button id="ttsCustomButton" class="primary-small" type="button">🔊 Générer et écouter</button><button id="ttsStopButton" class="primary-small danger hidden" type="button" title="Arrêter la génération en cours (le modèle sera rechargé à la prochaine)">⏹ Stop</button><button id="ttsListenButton" class="primary-small" type="button" disabled title="Disponible après une génération">↻ Réécouter</button><button id="ttsSaveButton" class="primary-small" type="button" disabled title="Disponible après une génération">💾 Sauvegarder</button><button id="ttsDownloadButton" class="primary-small" type="button" disabled title="Disponible après une génération">⬇ Télécharger</button></div>
   <div id="ttsCustomStatus" class="panel-status"></div><audio id="ttsCustomPlayer" class="modal-audio hidden" controls></audio>
  </section>
  <section class="panel-card" style="margin-top:10px">
   <h3>Dernières générations <span class="tiny-note">(3 gardées, la plus récente en haut)</span></h3>
   <div id="ttsJobs" class="voice-list"><div class="tiny-note">Aucune génération pour le moment.</div></div>
  </section>
  <section class="panel-card" style="margin-top:10px"><details id="ttsSavedBox"><summary style="cursor:pointer"><strong>Narrations sauvegardées</strong> <span id="ttsSavedDir" class="tiny-note"></span></summary><div id="ttsSaved" class="voice-list"><div class="tiny-note">Aucune narration sauvegardée.</div></div></details></section>
  <section class="panel-card" id="carnetCard" style="margin-top:10px">
   <h3>📒 Carnet de mots <span class="tiny-note">(lecture à voix haute et dictée)</span></h3>
   <p class="tiny-note" style="margin:0 0 8px">« Se lit » : comment la voix clonée et la lecture du chat prononcent le mot. « Mal entendu » : ce que la dictée comprend de travers ; Jarvis le remplace par le mot écrit (plusieurs variantes : sépare-les par « ; »). Les mots du carnet sont aussi donnés à la dictée comme aide de vocabulaire. Le texte d'origine n'est jamais modifié. Par le chat : « Prononce ASUS comme azouss », « Quand j'entends cuber nétesse, écris Kubernetes », « Retiens le mot Jarvis ».</p>
   <form id="carnetForm">
    <div class="field"><label for="carnetMot">Mot écrit</label><input id="carnetMot" type="text" maxlength="60" placeholder="Ex. ASUS" required></div>
    <div class="field"><label for="carnetDit">Se lit (voix) <span class="tiny-note">— facultatif</span></label><input id="carnetDit" type="text" maxlength="120" placeholder="Ex. azouss"></div>
    <div class="field"><label for="carnetEnt">Mal entendu par la dictée <span class="tiny-note">— facultatif, séparé par « ; »</span></label><input id="carnetEnt" type="text" maxlength="200" placeholder="Ex. azus ; a zus"></div>
    <button class="primary-small" id="carnetAdd" type="submit">Ajouter / compléter</button>
   </form>
   <div id="carnetStatus" class="panel-status"></div>
   <div id="carnetList" class="voice-list"><div class="tiny-note">Chargement…</div></div>
   <div class="field" style="margin-top:10px"><label for="carnetTry">Essai : une phrase avec tes mots</label>
    <div style="display:flex;gap:8px"><input id="carnetTry" type="text" maxlength="400" style="flex:1;min-width:0" placeholder="Ex. Mon ASUS est arrivé"><button id="carnetTryBtn" class="iconbtn" type="button">Voir</button></div></div>
   <div id="carnetTryOut" class="panel-status"></div>
  </section>
  <p class="tiny-note" style="margin:13px 2px 0">Les narrations sont temporaires : Jarvis garde les 3 dernières et efface tout à sa fermeture. « Sauvegarder » copie l'audio dans le dossier de données de Jarvis, sous VoiceTTS\sauvegardes ; « Télécharger » l'envoie seulement dans le dossier Téléchargements du navigateur. Les fichiers de référence restent sur ce PC, dans VoiceTTS\profils_voix (dossier de données de Jarvis). Un profil n'est supprimé que si tu le demandes explicitement. Le modèle XTTS-v2 utilise la carte graphique si son moteur est installé (script d'installation : install.ps1 -Voix), sinon le processeur ; la carte est libérée après 3 minutes sans lecture.</p>
"""


def script_js():
    return r"""
(function(){
const BASE='/api/mod/studio_vocal';
let voiceProfiles=[];let selectedVoiceId='';try{selectedVoiceId=localStorage.getItem('jarvis_voice_id')||''}catch(e){}
const activeAudioUrls=[];window.addEventListener('beforeunload',()=>activeAudioUrls.forEach(url=>URL.revokeObjectURL(url)));
function setPanelStatus(id,msg,isError=false){const e=document.getElementById(id);e.textContent=msg;e.classList.toggle('error',isError)}
function el(tag,cls,text){const e=document.createElement(tag);if(cls)e.className=cls;if(text!==undefined)e.textContent=text;return e}
function updateVoiceSelect(){const sel=document.getElementById('activeVoice');sel.replaceChildren();const none=document.createElement('option');none.value='';none.textContent=voiceProfiles.length?'Choisir une voix…':'Aucune voix créée';sel.append(none);voiceProfiles.forEach(v=>{const o=document.createElement('option');o.value=v.id;o.textContent=`${v.name} (${v.reference_count})`;sel.append(o)});if(!voiceProfiles.some(v=>v.id===selectedVoiceId)){selectedVoiceId=voiceProfiles[0]?.id||'';if(selectedVoiceId)localStorage.setItem('jarvis_voice_id',selectedVoiceId);else localStorage.removeItem('jarvis_voice_id')}sel.value=selectedVoiceId;}
let refPlayer=null;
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
function fmtSize(n){return n>=1048576?(n/1048576).toFixed(1).replace('.',',')+' Mo':Math.max(1,Math.round(n/1024))+' Ko'}
function renderRefs(){
  const box=document.getElementById('refsList');if(!box)return;box.replaceChildren();
  const v=voiceProfiles.find(x=>x.id===document.getElementById('addRefsVoice').value);
  if(!v){box.append(el('div','tiny-note','Crée d’abord une voix pour voir ses extraits.'));return}
  const rows=v.extracts||v.files.map(n=>({name:n,bytes:0}));
  box.append(el('div','tiny-note',rows.length+' extrait(s) dans « '+v.name+' »'));
  if(!rows.length)box.append(el('div','tiny-note','Aucun extrait audio. Ajoute-en ci-dessous.'));
  rows.forEach((x,idx)=>{
    const row=el('div','refs-row');row.dataset.file=x.name;row.style.cssText='display:flex;align-items:center;gap:8px;padding:6px 8px;flex-wrap:wrap;border-radius:8px;background:'+(idx%2?'transparent':'#151f2d');
    const label=el('span','',(idx+1)+'. '+x.name);label.style.cssText='flex:1 1 220px;word-break:break-all;font-size:13px';
    const size=el('span','tiny-note',x.bytes?fmtSize(x.bytes):'');size.style.cssText='flex:0 0 70px;text-align:right';
    const play=el('button','iconbtn','▶ Écouter');play.type='button';play.style.minWidth='104px';
    const player=new Audio();
    playToggle(play,player,async()=>{
      try{
        const r=await fetch(BASE+'/voices/ref?voice='+encodeURIComponent(v.id)+'&file='+encodeURIComponent(x.name));
        if(!r.ok)throw new Error('lecture impossible');
        const url=URL.createObjectURL(await r.blob());activeAudioUrls.push(url);
        player.src=url;await player.play();
      }catch(err){setPanelStatus('refsStatus','Erreur : '+err.message,true)}
    });
    const del=el('button','iconbtn','✕ Supprimer');del.type='button';
    del.addEventListener('click',async()=>{
      if(!confirm('Retirer cet extrait de la voix « '+v.name+' » ?\n\n'+x.name+'\n\nIl est seulement mis de côté dans le dossier de la voix (sous-dossier _supprimes), pas effacé.'))return;
      try{player.pause()}catch(e){}
      try{
        await ttsPostJson('/voices/refs/delete',{voice_id:v.id,file:x.name});
        await refreshVoices();setPanelStatus('refsStatus','Extrait retiré de « '+v.name+' » (mis de côté dans _supprimes).');
      }catch(err){setPanelStatus('refsStatus','Erreur : '+err.message,true)}
    });
    row.append(label,size,play,del);box.append(row);
  });
}
async function refreshVoices(){try{const r=await fetch(BASE+'/voices');const d=await r.json();if(!r.ok)throw new Error(d.error||'Impossible de charger les profils');voiceProfiles=d.voices||[];updateVoiceSelect();const addSel=document.getElementById('addRefsVoice');const keepSel=addSel.value||selectedVoiceId;addSel.replaceChildren();voiceProfiles.forEach(v=>{const o=document.createElement('option');o.value=v.id;o.textContent=v.name;addSel.append(o)});if(voiceProfiles.some(v=>v.id===keepSel))addSel.value=keepSel;renderRefs();const list=document.getElementById('voiceProfilesList');list.replaceChildren();if(!voiceProfiles.length){list.append(el('div','tiny-note','Aucune voix pour l’instant. Crée un profil à gauche et importe ses extraits.'));}for(const v of voiceProfiles){const card=el('div','voice-item'+(v.id===selectedVoiceId?' active':''));const title=el('div','voice-title');title.append(el('strong','',v.name),el('span','tiny-note',`${v.reference_count} extrait(s)`));card.append(title);const actions=el('div','voice-actions');const use=el('button','iconbtn','Utiliser cette voix');use.type='button';use.addEventListener('click',()=>{selectedVoiceId=v.id;localStorage.setItem('jarvis_voice_id',v.id);updateVoiceSelect();refreshVoices();});const rename=el('button','iconbtn','Renommer');rename.type='button';rename.addEventListener('click',async()=>{const name=prompt('Nouveau nom pour cette voix :',v.name);if(name===null||!name.trim())return;try{const rr=await fetch(BASE+'/voices/rename',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({voice_id:v.id,name:name.trim()})});const rd=await rr.json();if(!rr.ok)throw new Error(rd.error||'Échec du renommage');await refreshVoices();setPanelStatus('createVoiceStatus','Profil renommé.')}catch(err){setPanelStatus('createVoiceStatus',err.message,true)}});const del=el('button','iconbtn danger','Supprimer');del.type='button';del.addEventListener('click',async()=>{if(!confirm(`Supprimer le profil « ${v.name} » et ses ${v.reference_count} fichier(s) audio ? Cette action supprimera uniquement ce profil dans le dossier Jarvis.`))return;try{const rr=await fetch(BASE+'/voices/delete',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({voice_id:v.id})});const rd=await rr.json();if(!rr.ok)throw new Error(rd.error||'Échec de la suppression');if(selectedVoiceId===v.id){selectedVoiceId='';localStorage.removeItem('jarvis_voice_id')}await refreshVoices();setPanelStatus('createVoiceStatus',`Profil « ${v.name} » supprimé.`)}catch(err){setPanelStatus('createVoiceStatus',err.message,true)}});actions.append(use,rename,del);card.append(actions);list.append(card)}}catch(e){setPanelStatus('createVoiceStatus','Erreur : '+e.message,true)}}
async function uploadVoiceFiles(voiceId,files){const fd=new FormData();fd.append('voice_id',voiceId);for(const f of files)fd.append('files',f,f.name);const r=await fetch(BASE+'/voices/upload',{method:'POST',body:fd});const d=await r.json();if(!r.ok)throw new Error(d.error||'Échec de l’import audio');return d}
document.getElementById('activeVoice').addEventListener('change',e=>{selectedVoiceId=e.target.value;if(selectedVoiceId)localStorage.setItem('jarvis_voice_id',selectedVoiceId);else localStorage.removeItem('jarvis_voice_id');refreshVoices()});
document.getElementById('createVoiceForm').addEventListener('submit',async e=>{e.preventDefault();const name=document.getElementById('newVoiceName').value.trim();const files=Array.from(document.getElementById('newVoiceFiles').files);if(!name||!files.length){setPanelStatus('createVoiceStatus','Indique un nom et au moins un fichier audio.',true);return}const btn=document.getElementById('createVoiceBtn');btn.disabled=true;setPanelStatus('createVoiceStatus','Création du profil…');try{const r=await fetch(BASE+'/voices/create',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name})});const d=await r.json();if(!r.ok)throw new Error(d.error||'Impossible de créer le profil');const upload=await uploadVoiceFiles(d.voice.id,files);selectedVoiceId=d.voice.id;localStorage.setItem('jarvis_voice_id',selectedVoiceId);await refreshVoices();document.getElementById('newVoiceName').value='';document.getElementById('newVoiceFiles').value='';setPanelStatus('createVoiceStatus',`${upload.saved.length} extrait(s) importé(s) dans « ${d.voice.name} ». La voix est sélectionnée.`)}catch(err){setPanelStatus('createVoiceStatus','Erreur : '+err.message,true);await refreshVoices()}finally{btn.disabled=false}});
document.getElementById('addRefsVoice').addEventListener('change',()=>{setPanelStatus('refsStatus','');renderRefs()});
document.getElementById('addRefsForm').addEventListener('submit',async e=>{e.preventDefault();const voiceId=document.getElementById('addRefsVoice').value;const files=Array.from(document.getElementById('addRefsFiles').files);if(!voiceId||!files.length){setPanelStatus('addRefsStatus','Choisis un profil et au moins un fichier.',true);return}const btn=document.getElementById('addRefsBtn');btn.disabled=true;setPanelStatus('addRefsStatus','Import des extraits en cours…');try{const d=await uploadVoiceFiles(voiceId,files);await refreshVoices();document.getElementById('addRefsFiles').value='';setPanelStatus('addRefsStatus',`${d.saved.length} extrait(s) ajouté(s) au profil.`)}catch(err){setPanelStatus('addRefsStatus','Erreur : '+err.message,true)}finally{btn.disabled=false}});
function ttsLabel(d){return d==='cuda'?'carte graphique':(d==='cpu'?'processeur':'…')}
function ttsInfo(r){const d=r.headers.get('X-Jarvis-Device'),t=r.headers.get('X-Jarvis-Seconds'),f=r.headers.get('X-Jarvis-Fallback')==='1';if(!d)return '';const sp=parseFloat(r.headers.get('X-Jarvis-Speed')||'1');return ' ('+(t?t+' s · ':'')+(sp&&Math.abs(sp-1)>0.001?'vitesse ×'+sp.toFixed(2).replace('.',',')+' · ':'')+'calcul sur : '+ttsLabel(d)+(f?' — la carte a échoué, repris sur le processeur':'')+')'}
function clampTtsSpeed(v){v=parseFloat(String(v).replace(',','.'));if(!isFinite(v))return null;return Math.min(2,Math.max(0.5,Math.round(v*100)/100))}
function getTtsSpeed(){const v=clampTtsSpeed(document.getElementById('ttsSpeedNum').value);return v===null?1:v}
function setTtsSpeed(v,save){const n=clampTtsSpeed(v);if(n===null)return;document.getElementById('ttsSpeed').value=n;document.getElementById('ttsSpeedNum').value=n.toFixed(2);if(save){try{localStorage.setItem('jarvisTtsSpeed',String(n))}catch(e){}}}
(function(){const sl=document.getElementById('ttsSpeed'),nb=document.getElementById('ttsSpeedNum');sl.addEventListener('input',()=>setTtsSpeed(sl.value,true));const commit=()=>{const n=clampTtsSpeed(nb.value);if(n===null){setTtsSpeed(sl.value,false)}else{setTtsSpeed(n,true)}};nb.addEventListener('change',commit);nb.addEventListener('keydown',e=>{if(e.key==='Enter'){e.preventDefault();commit()}});document.getElementById('ttsSpeedReset').addEventListener('click',()=>setTtsSpeed(1,true));try{const saved=localStorage.getItem('jarvisTtsSpeed');if(saved)setTtsSpeed(saved,false)}catch(e){}})();
function ttsPostJson(path,obj){return fetch(BASE+path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(obj)}).then(async r=>{let d={};try{d=await r.json()}catch(e){}if(!r.ok)throw new Error(d.error||'Échec');return d})}
function ttsDownloadBlob(blob,name){const u=URL.createObjectURL(blob);const a=document.createElement('a');a.href=u;a.download=name;document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(u),4000)}
function ttsSetActions(){const sv=document.getElementById('ttsSaveButton'),dl=document.getElementById('ttsDownloadButton');if(!sv||!dl)return;const ok=!!(ttsLast&&ttsLast.url);dl.disabled=!ok;sv.disabled=!(ok&&ttsLast.jobId&&!ttsLast.saved);sv.textContent=ttsLast&&ttsLast.saved?'✓ Sauvegardé':'💾 Sauvegarder'}
async function ttsFetchBlob(url){const r=await fetch(url);if(!r.ok){let d={};try{d=await r.json()}catch(e){}throw new Error(d.error||'Fichier introuvable')}return await r.blob()}
function ttsRow(title,meta,getBlob,fileName,saveFn,savedName){const row=el('div','voice-item');const t=el('div','voice-title');t.append(el('strong','',title));row.append(t);row.append(el('div','voice-meta',meta));const player=el('audio','modal-audio hidden');player.controls=true;const status=el('div','panel-status');const actions=el('div','voice-actions');const play=el('button','iconbtn','▶ Écouter');play.type='button';const dl=el('button','iconbtn','⬇ Télécharger');dl.type='button';
 playToggle(play,player,async()=>{try{status.textContent='Chargement…';const blob=await getBlob();const u=URL.createObjectURL(blob);activeAudioUrls.push(u);player.src=u;player.classList.remove('hidden');await player.play().catch(()=>{});status.textContent=''}catch(e){status.textContent='Erreur : '+e.message}});
 dl.addEventListener('click',async()=>{try{ttsDownloadBlob(await getBlob(),fileName)}catch(e){status.textContent='Erreur : '+e.message}});actions.append(play,dl);
 if(saveFn){const sv=el('button','iconbtn',savedName?'✓ Sauvegardé':'💾 Sauvegarder');sv.type='button';sv.disabled=!!savedName;sv.addEventListener('click',async()=>{sv.disabled=true;try{const d=await saveFn();sv.textContent='✓ Sauvegardé';status.textContent='Copié dans les sauvegardes sous le nom : '+d.name;ttsSavedRefresh()}catch(e){sv.disabled=false;status.textContent='Erreur : '+e.message}});actions.append(sv)}
 row.append(actions,player,status);return row}
async function ttsJobsRefresh(){const box=document.getElementById('ttsJobs');if(!box)return;try{const r=await fetch(BASE+'/jobs');const d=await r.json();box.replaceChildren();if(!(d.jobs||[]).length){box.append(el('div','tiny-note','Aucune génération pour le moment.'));return}d.jobs.forEach(j=>{const snippet=(j.text||'').length>70?j.text.slice(0,70)+'…':(j.text||'');box.append(ttsRow('« '+snippet+' »',(j.date||'')+' · '+(j.voice_name||'')+' · '+(j.seconds?j.seconds+' s · ':'')+(j.speed&&Math.abs(j.speed-1)>0.001?'vitesse ×'+String(j.speed).replace('.',',')+' · ':'')+'calcul sur : '+ttsLabel(j.device),()=>ttsFetchBlob(BASE+'/audio?job='+encodeURIComponent(j.id)),'narration_'+j.id+'.wav',async()=>{const d2=await ttsPostJson('/save',{job:j.id});j.saved=d2.name;if(ttsLast&&ttsLast.jobId===j.id){ttsLast.saved=d2.name;ttsSetActions()}return d2},j.saved))})}catch(e){box.replaceChildren(el('div','tiny-note','Liste indisponible : '+e.message))}}
async function ttsSavedRefresh(){const box=document.getElementById('ttsSaved');if(!box)return;try{const r=await fetch(BASE+'/saved');const d=await r.json();document.getElementById('ttsSavedDir').textContent=d.folder?'· dossier : '+d.folder:'';box.replaceChildren();if(!(d.saved||[]).length){box.append(el('div','tiny-note','Aucune narration sauvegardée.'));return}d.saved.forEach(f=>box.append(ttsRow(f.name,(f.date||'')+' · '+(f.bytes/1048576).toFixed(1)+' Mo',()=>ttsFetchBlob(BASE+'/savedfile?name='+encodeURIComponent(f.name)),f.name,null,null)))}catch(e){box.replaceChildren(el('div','tiny-note','Liste indisponible : '+e.message))}}
let ttsLast=null;
function ttsStaleCheck(){if(!ttsLast)return;const st=document.getElementById('ttsCustomStatus');if(!st||st.dataset.busy==='1')return;const changed=document.getElementById('ttsText').value!==ttsLast.text||getTtsSpeed()!==ttsLast.speed||selectedVoiceId!==ttsLast.voiceId;if(changed){st.classList.remove('error');st.textContent='⚠ Le texte, la voix ou la vitesse ont changé depuis la dernière génération : « Réécouter » rejoue l’ancien audio. Appuie sur « Générer et écouter » pour le mettre à jour.'}else{st.classList.remove('error');st.textContent=ttsLast.msg}}
async function generateTts(text,voiceId,player,statusId,genBtn,listenBtn){const st=document.getElementById(statusId);if(!voiceId){setPanelStatus(statusId,'Crée ou sélectionne d’abord une voix de référence.',true);return}if(!text.trim()){setPanelStatus(statusId,'Saisis un texte à lire.',true);return}const speed=getTtsSpeed();genBtn.disabled=true;listenBtn.disabled=true;st.dataset.busy='1';genBtn.textContent='Génération en cours…';const stopBtn=document.getElementById('ttsStopButton');if(stopBtn){stopBtn.disabled=false;stopBtn.classList.remove('hidden')}setPanelStatus(statusId,'Chargement éventuel de XTTS-v2 puis synthèse…');setTtsStatus('loading','Synthèse vocale en cours…');try{const r=await fetch(BASE+'/speak',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({text,voice_id:voiceId,speed})});if(!r.ok){let d={};try{d=await r.json()}catch(e){}const ex=new Error(d.error||'Erreur de synthèse vocale');ex.cancelled=!!d.cancelled;throw ex}const blob=await r.blob();if(!blob.size)throw new Error('Fichier audio vide');const url=URL.createObjectURL(blob);activeAudioUrls.push(url);try{player.pause()}catch(e){}player.src=url;player.classList.remove('hidden');player.load();const msg='Audio généré'+ttsInfo(r)+' — « Réécouter » le rejoue autant de fois que tu veux, sans régénérer. Résultat temporaire : « Sauvegarder » pour le garder (3 dernières générations gardées).';ttsLast={text,voiceId,speed,msg,jobId:r.headers.get('X-Jarvis-Job')||'',url,saved:''};ttsSetActions();ttsJobsRefresh();st.dataset.busy='0';setPanelStatus(statusId,msg);let started=true;try{await player.play()}catch(e){started=false}if(!started)setPanelStatus(statusId,'Audio prêt'+ttsInfo(r)+' : la lecture automatique a été bloquée par le navigateur, appuie sur « Réécouter ».');setTtsStatus('ready','Voix sélectionnée · XTTS-v2 sur '+ttsLabel(r.headers.get('X-Jarvis-Device')))}catch(err){st.dataset.busy='0';if(err.cancelled){setPanelStatus(statusId,'⏹ Génération arrêtée. Corrige le texte ou la voix, puis relance : XTTS se recharge tout seul (quelques dizaines de secondes).');setTtsStatus('ready','Voix prête · XTTS-v2 arrêté, il se rechargera à la prochaine génération')}else{setPanelStatus(statusId,'Erreur : '+err.message,true);setTtsStatus('error','Synthèse vocale : erreur')}}finally{st.dataset.busy='0';{const sb=document.getElementById('ttsStopButton');if(sb)sb.classList.add('hidden')}genBtn.disabled=false;genBtn.textContent='🔊 Générer et écouter';listenBtn.disabled=!ttsLast;ttsSetActions()}}
function listenTts(player,statusId){if(!ttsLast){setPanelStatus(statusId,'Génère d’abord un audio.',true);return}if(!player.paused&&!player.ended){player.pause();return}if(player.paused&&!player.ended&&player.currentTime>0&&player.currentTime<player.duration-0.05){const q=player.play();if(q&&q.catch)q.catch(()=>{});return}try{player.currentTime=0}catch(e){}const p=player.play();if(p&&p.catch)p.catch(()=>setPanelStatus(statusId,'Lecture bloquée par le navigateur : utilise le lecteur ci-dessous.',true));ttsStaleCheck()}
document.getElementById('ttsCustomButton').addEventListener('click',()=>generateTts(document.getElementById('ttsText').value,selectedVoiceId,document.getElementById('ttsCustomPlayer'),'ttsCustomStatus',document.getElementById('ttsCustomButton'),document.getElementById('ttsListenButton')));
document.getElementById('ttsStopButton').addEventListener('click',async()=>{const b=document.getElementById('ttsStopButton');b.disabled=true;setPanelStatus('ttsCustomStatus','Arrêt en cours…');try{const d=await ttsPostJson('/speak/cancel',{});if(!d.cancelled)setPanelStatus('ttsCustomStatus',d.message||'Rien à arrêter.')}catch(e){b.disabled=false;setPanelStatus('ttsCustomStatus','Arrêt impossible : '+e.message,true)}});
document.getElementById('ttsListenButton').addEventListener('click',()=>listenTts(document.getElementById('ttsCustomPlayer'),'ttsCustomStatus'));
{const lb=document.getElementById('ttsListenButton'),cp=document.getElementById('ttsCustomPlayer');if(lb&&cp){const idle=lb.textContent;playGuard(cp);cp.addEventListener('play',()=>{lb.textContent='⏸ Pause'});cp.addEventListener('pause',()=>{lb.textContent=cp.ended?idle:'▶ Reprendre'});cp.addEventListener('ended',()=>{lb.textContent=idle})}}
['ttsText','ttsSpeed','ttsSpeedNum'].forEach(id=>{const el=document.getElementById(id);el.addEventListener('input',ttsStaleCheck);el.addEventListener('change',ttsStaleCheck)});
{const mb=document.getElementById('ttsMic'),st=document.getElementById('ttsCustomStatus'),tx=document.getElementById('ttsText');
 if(mb&&st&&tx)mb.addEventListener('click',()=>JarvisDictation.toggle(mb,tx,(m,err)=>{st.textContent=m;st.classList.toggle('error',!!err)}))}
window.JarvisModules=window.JarvisModules||{};
document.getElementById('ttsSaveButton').addEventListener('click',async()=>{if(!ttsLast||!ttsLast.jobId)return;const b=document.getElementById('ttsSaveButton');b.disabled=true;try{const d=await ttsPostJson('/save',{job:ttsLast.jobId});ttsLast.saved=d.name;ttsSetActions();setPanelStatus('ttsCustomStatus','Narration sauvegardée sous le nom : '+d.name);ttsSavedRefresh();ttsJobsRefresh()}catch(e){ttsSetActions();setPanelStatus('ttsCustomStatus','Erreur : '+e.message,true)}});
document.getElementById('ttsDownloadButton').addEventListener('click',()=>{if(!ttsLast||!ttsLast.url)return;const a=document.createElement('a');a.href=ttsLast.url;a.download='narration_'+(ttsLast.jobId||'jarvis')+'.wav';document.body.append(a);a.click();a.remove()});
document.getElementById('ttsSavedBox').addEventListener('toggle',()=>{if(document.getElementById('ttsSavedBox').open)ttsSavedRefresh()});
async function carnetPost(path,obj){const r=await fetch(BASE+path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(obj)});let d={};try{d=await r.json()}catch(e){}if(!r.ok)throw new Error(d.error||'Échec');return d}
function carnetRender(entries){const box=document.getElementById('carnetList');box.replaceChildren();if(!entries.length){box.append(el('div','tiny-note','Le carnet est vide.'));return}
 entries.forEach(e=>{const row=el('div','voice-item');const t=el('div','voice-title');t.append(el('strong','',e.mot));row.append(t);
  const bits=[];if(e.dit)bits.push('se lit « '+e.dit+' »');if(e.entendu&&e.entendu.length)bits.push('dictée : « '+e.entendu.join(' », « ')+' » → '+e.mot);if(!bits.length)bits.push('aide de vocabulaire pour la dictée');
  row.append(el('div','voice-meta',bits.join(' · ')));const act=el('div','voice-actions');
  const edit=el('button','iconbtn','✎ Modifier');edit.type='button';edit.addEventListener('click',()=>{document.getElementById('carnetMot').value=e.mot;document.getElementById('carnetDit').value=e.dit||'';document.getElementById('carnetEnt').value='';document.getElementById('carnetMot').focus();setPanelStatus('carnetStatus','Modifie la prononciation, ou ajoute de nouvelles variantes entendues (les anciennes sont gardées).')});
  const del=el('button','iconbtn','🗑 Retirer');del.type='button';del.addEventListener('click',async()=>{del.disabled=true;try{const d=await carnetPost('/carnet/delete',{mot:e.mot});carnetRender(d.entries||[]);setPanelStatus('carnetStatus',d.removed?'« '+e.mot+' » retiré du carnet.':'Déjà absent.')}catch(x){del.disabled=false;setPanelStatus('carnetStatus','Erreur : '+x.message,true)}});
  act.append(edit,del);row.append(act);box.append(row)})}
async function carnetRefresh(){try{const r=await fetch(BASE+'/carnet');const d=await r.json();carnetRender(d.entries||[])}catch(e){document.getElementById('carnetList').replaceChildren(el('div','tiny-note','Carnet indisponible : '+e.message))}}
document.getElementById('carnetForm').addEventListener('submit',async ev=>{ev.preventDefault();const mot=document.getElementById('carnetMot').value.trim(),dit=document.getElementById('carnetDit').value.trim(),ent=document.getElementById('carnetEnt').value.trim();
 const body={mot};if(dit)body.dit=dit;if(ent)body.entendu=ent;const b=document.getElementById('carnetAdd');b.disabled=true;
 try{const d=await carnetPost('/carnet/set',body);carnetRender(d.entries||[]);setPanelStatus('carnetStatus','✓ « '+d.entry.mot+' » est dans le carnet (relu depuis le fichier).');document.getElementById('carnetMot').value='';document.getElementById('carnetDit').value='';document.getElementById('carnetEnt').value=''}
 catch(x){setPanelStatus('carnetStatus','Erreur : '+x.message,true)}finally{b.disabled=false}});
document.getElementById('carnetTryBtn').addEventListener('click',async()=>{const text=document.getElementById('carnetTry').value;const out=document.getElementById('carnetTryOut');if(!text.trim()){out.textContent='Écris une phrase.';return}
 try{const d=await carnetPost('/carnet/essai',{text});out.classList.remove('error');out.textContent='Lu à voix haute : « '+d.lu+' »'+(d.dicte!==text?' · Corrigé à la dictée : « '+d.dicte+' »':'')}catch(x){out.classList.add('error');out.textContent='Erreur : '+x.message}});
window.JarvisModules.studio_vocal={onOpen:()=>{refreshVoices();ttsJobsRefresh();carnetRefresh()}};
})();
"""
