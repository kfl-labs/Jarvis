"""Studio audio de Jarvis — module autonome (V1.5.0) : séparer la voix et l'instrumental d'une chanson, transcrire un fichier, nettoyer une voix — en local.

Code déplacé tel quel depuis jarvis_chat.py (V8.20 à V8.23.4) : même moteur, mêmes fichiers (<dossier de données>\\AudioSeparation),
même page, même comportement. Moteur : « audio-separator » (modèles UVR/MDX-Net) installé dans son propre environnement
Python par install.ps1 -Audio. Jarvis ne fait que lancer le moteur (jamais de shell), suivre la tâche et servir les
fichiers produits. Le fichier d'origine n'est jamais modifié ; un seul traitement à la fois ; rien n'est supprimé automatiquement.
Contrat avec Jarvis : voir le commentaire « MODULES » de jarvis_chat.py.
"""
from datetime import datetime
from email import policy
from email.parser import BytesParser
from pathlib import Path
import json
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
import unicodedata

MODULE = {"id": "studio_audio", "name": "Studio audio", "icon": "🎚", "version": "1.6.0",
          "title": "Studio audio — séparer, transcrire, nettoyer", "max_body": 150 * 1024 * 1024 + 65536}
# V8.80 — règle fondamentale 11 (licence commerciale) : ce que ce module utilise et ce que la licence en autorise. Cette déclaration est lue par le cœur de Jarvis (jarvis_chat.py, « RÈGLE FONDAMENTALE 11 ») : badge à côté du titre, case, chat, /api/licences.
MODULE["licence"] = {"composants": [
        {"id": "uvr-mdx", "nom": "UVR-MDX-NET Inst HQ 3 (séparation voix / instrumental)", "licence": "MIT (annoncée par les dépôts du projet UVR ; sources secondaires)",
         "commercial": "condition", "condition": "séparer un morceau ne t'en donne pas les droits : la licence du morceau d'origine reste à respecter"},
        {"id": "whisper", "nom": "Whisper (transcription)", "licence": "MIT (code et poids, OpenAI)", "commercial": "oui"}],
                    "note": "Séparer ou nettoyer un morceau ne change pas ses droits d'auteur : seuls les morceaux dont tu as les droits peuvent servir à un projet commercial."}

MAX_UPLOAD_BYTES = 150 * 1024 * 1024
_CTX = [None]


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



try:                                    # réglages personnels (jarvis_config.py, à la racine du projet) : où ranger les données, quels modèles lire
    import jarvis_config as _CFG
except Exception:                       # module chargé hors du projet : valeurs par défaut sûres
    _CFG = None


def _data_dir(name):
    return _CFG.data_dir(name) if _CFG else Path(__file__).resolve().parent.parent / "data" / name

AUDIO_SEP_ROOT = _data_dir("AudioSeparation")
AUDIO_SEP_EXE = AUDIO_SEP_ROOT / "venv" / "Scripts" / "audio-separator.exe"          # moteur processeur (secours)
AUDIO_SEP_EXE_GPU = AUDIO_SEP_ROOT / "venv_gpu" / "Scripts" / "audio-separator.exe"  # moteur carte graphique (DirectML)
AUDIO_SEP_IN = AUDIO_SEP_ROOT / "entrees"
AUDIO_SEP_OUT = AUDIO_SEP_ROOT / "sorties"        # anciennes séparations (avant V1.1.0) : lues, jamais effacées
AUDIO_SEP_TEMP = AUDIO_SEP_ROOT / "temp"          # séparations temporaires : 3 gardées, effacées à la fermeture de Jarvis
AUDIO_SEP_SAVED = AUDIO_SEP_ROOT / "sauvegardes"  # permanent : uniquement ce que l'utilisateur sauvegarde
KEEP_JOBS = 3
AUDIO_SEP_MODELS = AUDIO_SEP_ROOT / "modeles"
AUDIO_SEP_MODEL = "UVR-MDX-NET-Inst_HQ_3.onnx"
AUDIO_SEP_TIMEOUT = 1800
AUDIO_SEP_EXTENSIONS = {".mp3", ".wav", ".flac", ".ogg", ".m4a"}
SAVED_EXTENSIONS = AUDIO_SEP_EXTENSIONS | {".txt", ".srt"}      # ce que le dossier « sauvegardes » peut contenir (audio, texte, sous-titres)
_AUDIO_JOBS = {}
_PROCS = []
_ABORT = [False]                # arrêt d'urgence demandé : pas de moteur de secours, la tâche s'arrête
_AUDIO_LOCK = threading.Lock()
_AUDIO_JOB_ID = re.compile(r"^\d{8}_\d{6}_[0-9a-f]{6}$")


def _audio_sep_exists(path):
    try:
        return Path(path).is_file()
    except OSError:
        return False


def _audio_sep_installed():
    return _audio_sep_exists(AUDIO_SEP_EXE) or _audio_sep_exists(AUDIO_SEP_EXE_GPU)


def _audio_sep_engines():
    """Moteurs disponibles, dans l'ordre d'essai : carte graphique d'abord, processeur en secours."""
    engines = []
    if _audio_sep_exists(AUDIO_SEP_EXE_GPU):
        engines.append("gpu")
    if _audio_sep_exists(AUDIO_SEP_EXE):
        engines.append("cpu")
    return engines


def _audio_sep_command(input_path, output_dir, engine="cpu"):
    exe = AUDIO_SEP_EXE_GPU if engine == "gpu" else AUDIO_SEP_EXE
    command = [str(exe), str(input_path), "--model_filename", AUDIO_SEP_MODEL,
               "--output_dir", str(output_dir), "--model_file_dir", str(AUDIO_SEP_MODELS)]
    if engine == "gpu":
        command.append("--use_directml")   # sans cette option, le moteur n'utilise pas DirectML (constaté dans sa documentation)
    return command


SEP_MODES = ("auto", "cpu", "gpu")
SEP_LEAK_MAX = 0.60      # au-delà, la « voix » ressemble trop à l'instrumental : séparation ratée (constaté : 0,72 sur un résultat où toute la musique restait dans la voix)


def _audio_sep_settings_path():
    return Path(AUDIO_SEP_ROOT) / "reglages.json"


def _audio_sep_settings():
    try:
        data = json.loads(_audio_sep_settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _audio_sep_settings_save(data):
    path = _audio_sep_settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, path)


def audio_sep_mode():
    """Moteur choisi : « auto » (carte graphique, processeur si le résultat est raté), « cpu » (processeur seul) ou « gpu » (carte graphique seule)."""
    mode = _audio_sep_settings().get("moteur")
    return mode if mode in SEP_MODES else "auto"


def audio_sep_set_mode(mode):
    mode = str(mode or "").strip().lower()
    if mode not in SEP_MODES:
        raise ValueError("Moteur inconnu : choisis auto, cpu ou gpu.")
    data = _audio_sep_settings()
    data["moteur"] = mode
    if mode == "gpu":
        data.pop("gpu_ko", None)         # choix explicite : on réessaie la carte graphique
    _audio_sep_settings_save(data)
    return mode


def audio_sep_retest_gpu():
    """Efface la mémoire « la carte graphique a raté » : la prochaine séparation en mode automatique réessaie la carte graphique. Retourne True s'il y avait quelque chose à effacer."""
    data = _audio_sep_settings()
    had = bool(data.get("gpu_ko"))
    if had:
        data.pop("gpu_ko", None)
        _audio_sep_settings_save(data)
    return had


def _audio_sep_gpu_ko(flag):
    """Mémorise que la dernière séparation sur la carte graphique était ratée (le mode automatique passe alors directement au processeur)."""
    data = _audio_sep_settings()
    if bool(data.get("gpu_ko")) == bool(flag):
        return
    if flag:
        data["gpu_ko"] = True
    else:
        data.pop("gpu_ko", None)
    try:
        _audio_sep_settings_save(data)
    except OSError:
        pass


def _audio_sep_plan(engines):
    """Moteurs à essayer selon le choix : « cpu » = processeur seul ; « auto » = processeur direct si la carte graphique a raté la dernière fois ; sinon l'ordre habituel."""
    mode = audio_sep_mode()
    if "cpu" in engines and (mode == "cpu" or (mode == "auto" and _audio_sep_settings().get("gpu_ko"))):
        return ["cpu"]
    return list(engines)


def _audio_pcm_mono(path, rate=8000, max_s=420):
    """Son décodé en mono 8 kHz (liste d'entiers 16 bits) par ffmpeg, ou None."""
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        return None
    try:
        done = subprocess.run([ffmpeg, "-v", "error", "-i", str(path), "-t", str(max_s), "-ac", "1", "-ar", str(rate), "-f", "s16le", "-"],
                              capture_output=True, timeout=240, stdin=subprocess.DEVNULL, creationflags=_flags())
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0 or len(done.stdout) < 2 * rate:
        return None
    import array
    data = array.array("h")
    data.frombytes(done.stdout[: len(done.stdout) // 2 * 2])
    if data.itemsize != 2:
        return None
    import sys as _sys
    if _sys.byteorder == "big":
        data.byteswap()
    return data


def _audio_sep_check(outdir):
    """Contrôle d'une séparation : une voix bien isolée ne ressemble presque pas à l'instrumental.
    Retourne {"leak": ressemblance 0..1, "suspect": bool} ou None si on ne peut pas mesurer (pas de ffmpeg, fichier illisible, piste muette)."""
    voice = music = None
    try:
        for item in sorted(Path(outdir).iterdir()):
            if item.is_file():
                kind = _audio_kind(item.name)
                if kind == "voix" and voice is None:
                    voice = item
                elif kind == "instrumental" and music is None:
                    music = item
    except OSError:
        return None
    if voice is None or music is None:
        return None
    a, b = _audio_pcm_mono(voice), _audio_pcm_mono(music)
    if a is None or b is None:
        return None
    from operator import mul
    n = min(len(a), len(b))
    if n < 16000:
        return None
    a, b = a[:n], b[:n]
    saa, sbb, sab = sum(map(mul, a, a)), sum(map(mul, b, b)), sum(map(mul, a, b))
    if saa <= 0 or sbb <= 0:
        return None
    leak = max(0.0, sab / ((saa * sbb) ** 0.5))
    return {"leak": round(leak, 3), "suspect": leak >= SEP_LEAK_MAX}


# V1.5.0 : la langue parlée d'une transcription est en détection automatique par défaut (menu : on peut toujours en imposer une).
SEP_SILENT_STEM_DB = -50.0     # V1.4.0 : une séparation dont LES DEUX pistes sont plus basses que ça (alors que le morceau ne l'est pas) n'a rien séparé
SEP_SILENT_SOURCE_DB = -40.0   # (constaté : 2 pistes à -66 dB de moyenne pour un morceau normal, voix = exactement l'opposé de l'instrumental : le moteur avait reçu du silence)
_RE_MEAN_DB = re.compile(r"mean_volume:\s*(-?[\d.]+|-inf)\s*dB")


def _audio_mean_db(path):
    """Volume moyen d'un fichier audio en dB (volumedetect de ffmpeg), -120.0 si silence numérique, None si on ne peut pas mesurer."""
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        return None
    try:
        done = subprocess.run([ffmpeg, "-hide_banner", "-nostats", "-i", str(path), "-vn", "-af", "volumedetect", "-f", "null", "-"],
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300, stdin=subprocess.DEVNULL, creationflags=_flags())
    except (OSError, subprocess.SubprocessError):
        return None
    found = _RE_MEAN_DB.search(done.stderr or "")
    if not found:
        return None
    return -120.0 if found.group(1) == "-inf" else float(found.group(1))


def _audio_prepare_wav(src, dest):
    """V1.4.0 : le moteur de séparation ne lit plus le MP3 lui-même (un morceau donnait du silence à l'entrée du moteur) : ffmpeg le décode en WAV 44,1 kHz stéréo, première piste audio seulement (pas de pochette). True si le WAV est prêt."""
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        return False
    try:
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        done = subprocess.run([ffmpeg, "-y", "-v", "error", "-i", str(src), "-vn", "-map", "0:a:0", "-ac", "2", "-ar", "44100", "-c:a", "pcm_s16le", str(dest)],
                              capture_output=True, timeout=600, stdin=subprocess.DEVNULL, creationflags=_flags())
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0 and Path(dest).is_file() and Path(dest).stat().st_size > 4096


def _audio_sep_stems_silent(outputs, outdir, source_db):
    """True si le morceau est audible mais que TOUTES les pistes obtenues sont presque muettes."""
    if source_db is None or source_db < SEP_SILENT_SOURCE_DB or not outputs:
        return False
    levels = [_audio_mean_db(Path(outdir) / o["name"]) for o in outputs]
    return all(v is not None for v in levels) and all(v < SEP_SILENT_STEM_DB for v in levels)


_AUDIO_ACCEL_SEEN = re.compile(r"(CUDAExecutionProvider|DmlExecutionProvider|DirectML|CoreMLExecutionProvider)", re.I)
_AUDIO_ACCEL_FALLBACK = re.compile(r"(?:fall(?:ing)? back|falling back).{0,60}CPUExecutionProvider|CPUExecutionProvider.{0,30}fallback", re.I)


def _audio_kind(name):
    n = name.lower()
    if n.endswith(".txt"):
        return "texte"
    if n.endswith(".srt"):
        return "sous-titres"
    if "_nettoyee" in n:
        return "voix nettoyée"
    if "(vocals)" in n or "_vocals" in n or n.startswith("vocals"):
        return "voix"
    if "(instrumental)" in n or "no_vocals" in n or "instrumental" in n:
        return "instrumental"
    return "autre"


def _audio_eta(job):
    """Secondes restantes estimées d'après la vitesse réellement mesurée (avancement gagné / temps écoulé), ou None si c'est trop tôt pour le dire.
    La mesure repart de zéro quand l'avancement recule (nouvel essai sur le processeur)."""
    if job.get("state") != "running":
        return None
    progress, now = float(job.get("progress") or 0.0), time.monotonic()
    base = job.get("_eta0")
    if progress <= 0.0:
        job["_eta0"] = None
        return None
    if not base or progress < base[1]:
        job["_eta0"] = (now, progress)
        return None
    waited, gained = now - base[0], progress - base[1]
    if waited < 8.0 or gained < 0.03:
        return None
    return int(max(0.0, (1.0 - progress) * waited / gained))


def fmt_eta(seconds):
    """« moins d'une minute », « environ 3 min » : une estimation, pas une promesse."""
    if seconds is None:
        return ""
    if seconds < 45:
        return "moins d'une minute"
    if seconds < 3600:
        return "environ %d min" % max(1, round(seconds / 60.0))
    return "plus d'une heure"


def _audio_sep_public(job):
    elapsed = job.get("elapsed_s")
    if job["state"] in ("queued", "running"):
        elapsed = round(time.monotonic() - job["started"], 1)
    return {"id": job["id"], "state": job["state"], "original": job.get("original", ""), "date": job.get("date", ""),
            "elapsed_s": elapsed or 0, "error": job.get("error"), "outputs": list(job.get("outputs") or []),
            "accel": job.get("accel", ""), "note": job.get("note", ""), "engine": job.get("engine", ""),
            "order": job.get("order", 0), "tool": job.get("tool", "separation"), "progress": job.get("progress", 0.0),
            "step": job.get("step", ""), "report": list(job.get("report") or []), "saved_names": list(job.get("saved_names") or []),
            "remaining_s": _audio_eta(job)}


def _audio_sep_busy():
    with _AUDIO_LOCK:
        for job in _AUDIO_JOBS.values():
            if job["state"] in ("queued", "running"):
                return job["id"]
    return None


def _audio_sep_collect(outdir):
    found = []
    for item in sorted(Path(outdir).iterdir()):
        if item.is_file() and item.suffix.lower() in AUDIO_SEP_EXTENSIONS | {".aac"}:
            size = item.stat().st_size
            if size >= 1024:
                found.append({"name": item.name, "kind": _audio_kind(item.name), "bytes": size})
    return found


def _audio_sep_clean(outdir):
    """Efface les fichiers audio d'un essai raté (jamais autre chose), avant l'essai de secours."""
    for item in Path(outdir).iterdir():
        if item.is_file() and item.suffix.lower() in AUDIO_SEP_EXTENSIONS | {".aac"}:
            try:
                item.unlink()
            except OSError:
                pass


_AUDIO_PCT = re.compile(r"(?<![\d.])(\d{1,3})%\|")        # V1.2.2 : barre d'avancement du moteur (« 37%|███ | 43/116 »), lue pour afficher un pourcentage réel
_SEP_JOB = [None]                                          # tâche en cours (pour y écrire l'avancement sans changer la signature de _audio_sep_run_once)


def _audio_sep_run_once(engine, input_path, outdir):
    """Lance UN moteur. Retourne (code, dernières lignes, accélération vue dans le journal du moteur)."""
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    tail, seen, fell_back = [], set(), False
    process = subprocess.Popen(_audio_sep_command(input_path, outdir, engine), cwd=str(outdir), stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                               errors="replace", env=env, creationflags=flags)
    _PROCS[:] = [process]
    timer = threading.Timer(AUDIO_SEP_TIMEOUT, lambda: process.kill())
    timer.start()
    try:
        for line in process.stdout:
            line = line.strip()
            if not line:
                continue
            tail.append(line[:300])
            del tail[:-25]
            job_now = _SEP_JOB[0]
            if job_now is not None:
                pm = _AUDIO_PCT.search(line)
                if pm and int(pm.group(1)) <= 100:
                    job_now["progress"] = round(min(0.98, int(pm.group(1)) / 100.0), 3)
            if _AUDIO_ACCEL_FALLBACK.search(line):
                fell_back = True
            for found in _AUDIO_ACCEL_SEEN.findall(line):
                seen.add(found.lower())
        code = process.wait()
    finally:
        timer.cancel()
        _PROCS[:] = []
        try:
            process.stdout.close()
        except OSError:
            pass
    return code, tail, ("" if fell_back else ("directml" if seen & {"dmlexecutionprovider", "directml"}
                                              else "cuda" if "cudaexecutionprovider" in seen else ""))

def _record_job_error(ctx, where, job):
    """V8.81 : une génération ou un traitement en échec est aussi écrit dans le journal des erreurs (« diagnostique-toi »)."""
    try:
        fn = getattr(ctx, "erreur", None)
        if callable(fn):
            fn(where, RuntimeError(str(job.get("error") or "erreur inconnue")[:400]), {"job": str(job.get("id"))})
    except Exception:
        pass



def _audio_sep_worker(job, input_path, outdir):
    _SEP_JOB[0] = job
    try:
        job["state"] = "running"
        notes = []
        all_engines = _audio_sep_engines() or ["cpu"]
        engines = _audio_sep_plan(all_engines)
        mode = audio_sep_mode()
        if mode == "auto" and engines == ["cpu"] and "gpu" in all_engines:
            notes.append("Carte graphique ignorée : sa dernière séparation était ratée (la voix restait mêlée à la musique). Choisis « Carte graphique seule » pour la réessayer.")
        outputs, last_error = [], ""
        source_db, work_input = None, input_path
        job["step"] = "Préparation du son…"
        wav = Path(input_path).parent / ("_prep_" + str(job["id"])) / (Path(input_path).stem + ".wav")
        if _audio_prepare_wav(input_path, wav):
            work_input = wav
            source_db = _audio_mean_db(wav)
        job["step"] = ""
        if source_db is not None and source_db < -65.0:
            raise ValueError("Ce fichier est (presque) silencieux : volume moyen " + str(round(source_db)) + " dB. Vérifie qu'il contient du son.")
        for index, engine in enumerate(engines):
            job["engine"] = engine
            job["progress"] = 0.0
            if engine == "cpu" and index == 0:
                job["step"] = "sur le processeur (plus lent que la carte graphique : plusieurs minutes pour un morceau)"
            elif engine == "gpu":
                job["step"] = "sur la carte graphique (la qualité est contrôlée ensuite)"
            code, tail, accel = _audio_sep_run_once(engine, work_input, outdir)
            if index == 0 and engine != "cpu":
                job["step"] = ""
            outputs = _audio_sep_collect(outdir) if code == 0 else []
            if _ABORT[0]:
                outputs, last_error = [], "Arrêté par l'arrêt d'urgence (aucun moteur de secours lancé)."
                break
            if outputs and _audio_sep_stems_silent(outputs, outdir, source_db):      # V1.4.0 : « les deux fichiers n'ont aucun son »
                last_error = ("La séparation a produit des pistes sans son (le morceau, lui, est audible : " + str(round(source_db)) + " dB de volume moyen). "
                              "Essaie un autre exemplaire du fichier (WAV ou FLAC) ou l'autre moteur.")
                _audio_sep_clean(outdir)
                outputs = []
                if index + 1 < len(engines):
                    notes.append("Pistes sans son avec " + ("la carte graphique" if engine == "gpu" else "le processeur") + " : essai avec l'autre moteur.")
                    continue
                break
            if code == 0 and outputs:
                if engine == "cpu":
                    job["accel"] = "processeur"
                elif accel == "cuda":
                    job["accel"] = "carte graphique (CUDA)"
                elif accel == "directml":
                    job["accel"] = "carte graphique (DirectML)"
                else:
                    job["accel"] = "moteur carte graphique lancé, mais l'usage réel de la carte n'est pas confirmé par le moteur"
                if engine == "gpu":
                    job["step"] = "Contrôle de la séparation…"
                    verdict = _audio_sep_check(outdir)
                    job["step"] = ""
                    if verdict is not None:
                        _audio_sep_gpu_ko(verdict["suspect"])
                    if verdict and verdict["suspect"]:
                        pct = str(round(verdict["leak"] * 100)) + " %"
                        if mode == "auto" and "cpu" in all_engines and not _ABORT[0]:
                            aside = Path(outdir) / "_gpu"
                            aside.mkdir(exist_ok=True)
                            for o in outputs:
                                try:
                                    shutil.move(str(Path(outdir) / o["name"]), str(aside / o["name"]))
                                except OSError:
                                    pass
                            job["engine"], job["progress"] = "cpu", 0.0
                            job["step"] = "Voix mêlée à la musique avec la carte graphique (défaut connu de DirectML) : nouvel essai sur le processeur, plus lent, plusieurs minutes…"
                            code2, tail2, _ = _audio_sep_run_once("cpu", work_input, outdir)
                            again = _audio_sep_collect(outdir) if code2 == 0 else []
                            if _ABORT[0]:
                                outputs, last_error = [], "Arrêté par l'arrêt d'urgence (aucun moteur de secours lancé)."
                                shutil.rmtree(aside, ignore_errors=True)
                                break
                            verdict2 = _audio_sep_check(outdir) if again else None
                            job["step"] = ""
                            if again and (verdict2 is None or verdict2["leak"] < verdict["leak"] - 0.05):
                                outputs, job["accel"] = again, "processeur"
                                notes.append("La séparation sur la carte graphique laissait la musique dans la voix (ressemblance entre les deux pistes : " + pct +
                                             ") : refaite sur le processeur" + (" (ressemblance : " + str(round(verdict2["leak"] * 100)) + " %)." if verdict2 else "."))
                                shutil.rmtree(aside, ignore_errors=True)
                            else:
                                _audio_sep_clean(outdir)
                                for item in sorted(aside.iterdir()):
                                    try:
                                        shutil.move(str(item), str(Path(outdir) / item.name))
                                    except OSError:
                                        pass
                                shutil.rmtree(aside, ignore_errors=True)
                                outputs = _audio_sep_collect(outdir)
                                job["engine"] = "gpu"
                                notes.append("La voix reste mêlée à la musique (ressemblance : " + pct + ") et le processeur n'a pas fait mieux : résultat de la carte graphique gardé.")
                        else:
                            notes.append("Attention : la voix semble encore mêlée à la musique (ressemblance entre les deux pistes : " + pct +
                                         "). Choisis « Processeur seul » dans le Studio audio et relance.")
                break
            last_error = (("Le moteur s'est arrêté (code " + str(code) + "). " if code != 0 else
                           "Le moteur a terminé sans produire de fichier audio. ") +
                          "Dernières lignes : " + " | ".join(tail[-4:]))[:700]
            if index + 1 < len(engines):
                notes.append("Le moteur « carte graphique » a échoué (" + last_error[:200] + "), j'ai réessayé avec le processeur.")
                _audio_sep_clean(outdir)
        if outputs:
            kinds = {o["kind"] for o in outputs}
            job["outputs"] = outputs
            if not ({"voix", "instrumental"} <= kinds):
                notes.append("Fichiers obtenus : " + ", ".join(sorted(kinds)) +
                             " (la voix et l'instrumental n'ont pas tous deux été reconnus).")
            job["state"] = "done"
        else:
            job["error"] = last_error or "Le moteur n'a produit aucun fichier."
            job["state"] = "error"
        job["note"] = " ".join(notes)
    except Exception as exc:
        job["error"] = "Erreur technique : " + type(exc).__name__ + " : " + str(exc)[:300]
        job["state"] = "error"
    finally:
        _SEP_JOB[0] = None
        if job.get("state") == "error":
            _record_job_error(_CTX[0], "séparation voix / instrumental", job)
        job["step"] = ""
        job["elapsed_s"] = round(time.monotonic() - job["started"], 1)
        try:
            (Path(outdir) / "job.json").write_text(json.dumps(_audio_sep_public(job), ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass
        try:
            Path(input_path).unlink()   # simple copie envoyée par le navigateur ; l'original de l'utilisateur n'est pas touché
        except OSError:
            pass
        shutil.rmtree(Path(input_path).parent / ("_prep_" + str(job["id"])), ignore_errors=True)    # V1.4.0 : copie WAV de travail
        if job["state"] == "error":
            _journal("Studio audio : " + str(job.get("original", "")), "erreur_technique", job.get("error", ""))
        elif job.get("note"):
            _journal("Studio audio : " + str(job.get("original", "")), "refus", job.get("note", ""),
                     "moteur carte graphique en échec, secours processeur")


def audio_sep_start(filename, payload):
    """Enregistre le fichier envoyé et lance la séparation. Retourne l'identifiant de tâche, ou lève ValueError."""
    original = Path(str(filename).replace("\\", "/")).name
    extension = Path(original).suffix.lower()
    if extension not in AUDIO_SEP_EXTENSIONS:
        raise ValueError("Format non pris en charge. Utilise MP3, WAV, FLAC, OGG ou M4A.")
    if not payload or len(payload) < 1024:
        raise ValueError("Le fichier audio est vide ou trop petit.")
    if len(payload) > MAX_UPLOAD_BYTES:
        raise ValueError("Le fichier dépasse 150 Mo.")
    if not _audio_sep_installed():
        raise ValueError("Le moteur de séparation n'est pas installé. Lance install.ps1 -Audio, puis réessaie.")
    busy = _audio_sep_busy()
    if busy:
        raise ValueError("Une séparation est déjà en cours. Attends qu'elle se termine.")
    _ABORT[0] = False
    job_id = datetime.now().strftime("%Y%m%d_%H%M%S_") + secrets.token_hex(3)
    _audio_prune(KEEP_JOBS - 1)   # la nouvelle séparation prend la place restante
    outdir = AUDIO_SEP_TEMP / job_id
    AUDIO_SEP_IN.mkdir(parents=True, exist_ok=True)
    outdir.mkdir(parents=True, exist_ok=True)
    AUDIO_SEP_MODELS.mkdir(parents=True, exist_ok=True)
    stem = slugify(Path(original).stem)[:40] or "chanson"
    input_path = AUDIO_SEP_IN / (job_id + "_" + stem + extension)
    input_path.write_bytes(payload)
    job = {"id": job_id, "state": "queued", "original": original, "date": datetime.now().strftime("%d/%m/%Y %H:%M"),
           "started": time.monotonic(), "outputs": [], "error": None, "order": time.time_ns()}
    _audio_write_marker()
    with _AUDIO_LOCK:
        _AUDIO_JOBS[job_id] = job
    threading.Thread(target=_audio_sep_worker, args=(job, input_path, outdir), daemon=True).start()
    return job_id


def _audio_job_dir(job_id):
    """Dossier d'une tâche : temporaire d'abord, anciennes séparations ensuite. Identifiant strictement contrôlé."""
    if not _AUDIO_JOB_ID.match(str(job_id)):
        return None, False
    for base, legacy in ((AUDIO_SEP_TEMP, False), (AUDIO_SEP_OUT, True)):
        folder = Path(base) / job_id
        if folder.is_dir():
            return folder, legacy
    return None, False


def audio_sep_job(job_id):
    folder, legacy = _audio_job_dir(job_id)
    with _AUDIO_LOCK:
        job = _AUDIO_JOBS.get(job_id) if _AUDIO_JOB_ID.match(str(job_id)) else None
    if job is not None:
        return _audio_sep_public(job)
    if folder is None:
        return None
    try:
        data = json.loads((folder / "job.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if legacy:
        data["legacy"] = True
    return data


def _audio_order(item):
    return (item.get("order") or 0, item.get("id", ""))


def audio_sep_jobs(limit=KEEP_JOBS):
    """Séparations temporaires terminées, la plus récente d'abord."""
    jobs = []
    try:
        folders = [p for p in Path(AUDIO_SEP_TEMP).iterdir() if p.is_dir() and _AUDIO_JOB_ID.match(p.name)]
    except OSError:
        folders = []
    for folder in folders:
        item = audio_sep_job(folder.name)
        if item and item.get("state") == "done":
            jobs.append(item)
    return sorted(jobs, key=_audio_order, reverse=True)[:limit]


def audio_sep_legacy(limit=15):
    """Anciennes séparations (dossier « sorties » d'avant V1.1.0) : jamais effacées par Jarvis."""
    jobs = []
    try:
        folders = sorted((p for p in Path(AUDIO_SEP_OUT).iterdir() if p.is_dir() and _AUDIO_JOB_ID.match(p.name)), reverse=True)
    except OSError:
        folders = []
    for folder in folders[:limit]:
        item = audio_sep_job(folder.name)
        if item and item.get("state") == "done":
            jobs.append(item)
    return jobs


def audio_sep_file(job_id, name):
    """Chemin d'un fichier produit : uniquement un nom listé dans la tâche, jamais un chemin libre."""
    job = audio_sep_job(job_id)
    folder, _ = _audio_job_dir(job_id)
    if not job or folder is None or name not in {o["name"] for o in job.get("outputs", [])}:
        return None
    path = (folder / name).resolve()
    if folder.resolve() not in path.parents or not path.is_file():
        return None
    return path


# --------------------------------------------------------------------------------------------- temporaire / sauvegarde
def _audio_marker():
    return Path(AUDIO_SEP_TEMP) / ".session"


def _audio_write_marker():
    try:
        Path(AUDIO_SEP_TEMP).mkdir(parents=True, exist_ok=True)
        _audio_marker().write_text(str(os.getpid()), encoding="utf-8")
    except OSError:
        pass


def _audio_wipe_temp():
    """Efface toutes les séparations temporaires (les sauvegardes et les anciennes séparations ne sont jamais touchées)."""
    try:
        if not Path(AUDIO_SEP_TEMP).is_dir():
            return
        for folder in Path(AUDIO_SEP_TEMP).iterdir():
            if folder.is_dir() and _AUDIO_JOB_ID.match(folder.name):
                shutil.rmtree(folder, ignore_errors=True)
        _audio_marker().unlink(missing_ok=True)
    except OSError:
        pass
    with _AUDIO_LOCK:
        for key in [k for k, j in _AUDIO_JOBS.items() if j["state"] not in ("queued", "running")]:
            _AUDIO_JOBS.pop(key, None)


def _audio_prune(keep):
    """Garde les `keep` dernières séparations réussies ; les échecs terminés sont effacés ; jamais une tâche en cours."""
    finished = []
    try:
        folders = [p for p in Path(AUDIO_SEP_TEMP).iterdir() if p.is_dir() and _AUDIO_JOB_ID.match(p.name)]
    except OSError:
        return
    for folder in folders:
        item = audio_sep_job(folder.name)
        if item is None or item.get("state") in ("queued", "running"):
            continue
        finished.append((item, folder))
    finished.sort(key=lambda pair: _audio_order(pair[0]), reverse=True)
    kept = 0
    for item, folder in finished:
        if item.get("state") == "done" and kept < keep:
            kept += 1
            continue
        shutil.rmtree(folder, ignore_errors=True)
        with _AUDIO_LOCK:
            _AUDIO_JOBS.pop(item["id"], None)


_AUDIO_PREFIX = re.compile(r"^\d{8}_\d{6}_[0-9a-f]{6}_")


def audio_sep_save(job_id, name):
    """Copie un fichier produit dans le dossier permanent. Retourne le nom enregistré, ou lève ValueError."""
    source = audio_sep_file(job_id, name)
    if source is None:
        raise ValueError("Ce fichier n'existe plus (effacé après 3 séparations).")
    wanted = _AUDIO_PREFIX.sub("", name) or name
    wanted = Path(wanted.replace("\\", "/")).name
    try:
        Path(AUDIO_SEP_SAVED).mkdir(parents=True, exist_ok=True)
        target = Path(AUDIO_SEP_SAVED) / wanted
        number = 2
        while target.exists():
            if target.stat().st_size == source.stat().st_size and target.read_bytes() == source.read_bytes():
                return target.name   # déjà sauvegardé à l'identique
            target = Path(AUDIO_SEP_SAVED) / (Path(wanted).stem + "-" + str(number) + Path(wanted).suffix)
            number += 1
        shutil.copy2(source, target)
    except OSError as exc:
        raise ValueError("Sauvegarde impossible : " + (exc.strerror or exc.__class__.__name__))
    with _AUDIO_LOCK:
        job = _AUDIO_JOBS.get(job_id)
        if job:
            for output in job.get("outputs", []):
                if output["name"] == name:
                    output["saved"] = target.name
    folder, legacy = _audio_job_dir(job_id)
    if folder is not None and not legacy:
        try:
            current = audio_sep_job(job_id)
            if current:
                (folder / "job.json").write_text(json.dumps(current, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass
    return target.name


def audio_sep_saved(limit=40):
    items = []
    try:
        files = [f for f in Path(AUDIO_SEP_SAVED).iterdir() if f.is_file() and f.suffix.lower() in SAVED_EXTENSIONS]
        for f in sorted(files, key=lambda f: f.stat().st_mtime, reverse=True)[:limit]:
            items.append({"name": f.name, "bytes": f.stat().st_size, "kind": _audio_kind(f.name),
                          "date": datetime.fromtimestamp(f.stat().st_mtime).strftime("%d/%m/%Y %H:%M")})
    except OSError:
        pass
    return items


def audio_sep_saved_file(name):
    name = str(name)
    if name != Path(name.replace("\\", "/")).name or Path(name).suffix.lower() not in SAVED_EXTENSIONS:
        return None
    path = Path(AUDIO_SEP_SAVED) / name
    return path if path.is_file() else None


def audio_sep_status():
    return {"installed": _audio_sep_installed(), "model": AUDIO_SEP_MODEL, "busy": bool(_audio_sep_busy()),
            "current": _audio_sep_busy(), "engines": _audio_sep_engines(), "gpu_installed": "gpu" in _audio_sep_engines(),
            "saved_dir": str(AUDIO_SEP_SAVED), "keep_jobs": KEEP_JOBS, "mode": audio_sep_mode(),
            "gpu_ko": bool(_audio_sep_settings().get("gpu_ko")) and "gpu" in _audio_sep_engines()}


AUDIO_MIME = {".wav": "audio/wav", ".mp3": "audio/mpeg", ".flac": "audio/flac", ".ogg": "audio/ogg", ".m4a": "audio/mp4",
              ".txt": "text/plain; charset=utf-8", ".srt": "text/plain; charset=utf-8"}


def _parse_upload(content_type, body):
    """Extrait (nom de fichier, contenu) du formulaire d'envoi, ou lève ValueError."""
    message = BytesParser(policy=policy.default).parsebytes(
        f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("utf-8") + body)
    if not message.is_multipart():
        raise ValueError("Formulaire d'envoi invalide.")
    for part in message.iter_parts():
        if part.get_param("name", header="content-disposition") == "file" and part.get_filename():
            return part.get_filename(), part.get_payload(decode=True) or b""
    raise ValueError("Aucun fichier audio reçu.")


# --------------------------------------------------------------------------------------------- outils (1.2.0) : transcription et nettoyage de la voix
# Même principe que la séparation : le fichier d'origine n'est jamais modifié, un seul traitement à la fois, résultat temporaire
# (3 gardés, effacés à la fermeture de Jarvis) sauf ce que l'utilisateur sauvegarde. Les traitements lancés par le chat sont sauvegardés d'office.
TOOL_EXTENSIONS = AUDIO_SEP_EXTENSIONS | {".aac", ".opus", ".wma", ".mp4", ".mkv", ".mov", ".webm", ".avi", ".m4v"}
TOOL_NAMES = ("transcription", "nettoyage")
TOOL_LABELS = {"separation": "Séparation", "transcription": "Transcription", "nettoyage": "Nettoyage de la voix"}
LANGUAGES = {"fr": "français", "auto": "détection automatique", "en": "anglais", "es": "espagnol", "de": "allemand",
             "it": "italien", "pt": "portugais", "nl": "néerlandais"}
CLEAN_LEVELS = {"leger": 8.0, "normal": 14.0, "fort": 22.0}      # décibels de bruit retirés (réglage nr de afftdn)
TOOL_TIMEOUT = 3 * 3600
FFMPEG_HELP = ("ffmpeg n'est pas installé sur ce PC. Double-clique sur « Installer_ffmpeg.bat » (dans le dossier de Jarvis), "
               "ou tape dans une fenêtre PowerShell : winget install -e --id Gyan.FFmpeg — puis rouvre cette fenêtre.")


class ToolError(ValueError):
    """Échec lisible d'un traitement (message en français)."""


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


def _flags():
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


_RE_DURATION = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_RE_RATE = re.compile(r"Audio:.*?(\d{4,6}) Hz")


def ff_probe(ffmpeg, path):
    """{'duration', 'has_audio', 'has_video', 'rate'} d'un fichier ; lève ToolError s'il est illisible."""
    done = subprocess.run([ffmpeg, "-hide_banner", "-i", str(path)], capture_output=True, timeout=60, stdin=subprocess.DEVNULL, creationflags=_flags())
    err = (done.stderr or b"").decode("utf-8", errors="replace")
    m = _RE_DURATION.search(err)
    if not m:
        raise ToolError("Je ne peux pas lire ce fichier comme un son ou une vidéo.")
    rate = _RE_RATE.search(err)
    return {"duration": int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)),
            "has_audio": bool(re.search(r"Stream #\S+.*: Audio:", err)), "has_video": bool(re.search(r"Stream #\S+.*: Video:", err)),
            "rate": int(rate.group(1)) if rate else 44100}


def _safe_stem(name):
    stem = re.sub(r"[^\w\-.() ]+", "_", Path(str(name)).stem, flags=re.UNICODE).strip(" ._")
    return stem[:60] or "fichier"


def fmt_clock(seconds):
    seconds = int(round(max(0.0, float(seconds or 0))))
    h, rest = divmod(seconds, 3600)
    m, s = divmod(rest, 60)
    return ("%d:%02d:%02d" % (h, m, s)) if h else ("%d:%02d" % (m, s))


# ---- texte et sous-titres
def _srt_time(t):
    ms = int(round(max(0.0, float(t)) * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return "%02d:%02d:%02d,%03d" % (h, m, s, ms)


def split_cues(segments, max_chars=84, max_seconds=7.0):
    """Découpe les passages trop longs en sous-titres lisibles (2 lignes de 42 signes, 7 s au plus), temps répartis selon la longueur du texte, sans chevauchement."""
    cues = []
    for seg in segments:
        text = re.sub(r"\s+", " ", str(seg.get("text", ""))).strip()
        start, end = float(seg.get("start", 0)), float(seg.get("end", 0))
        if not text or end <= start:
            continue
        n = max(1, -(-len(text) // max_chars), int(-(-(end - start) // max_seconds)))
        if n == 1:
            cues.append((start, end, text))
            continue
        target, chunks, cur, curlen = len(text) / n, [], [], 0
        for word in text.split(" "):
            if cur and curlen + len(word) + 1 > target and len(chunks) < n - 1:
                chunks.append(cur)
                cur, curlen = [], 0
            cur.append(word)
            curlen += len(word) + 1
        if cur:
            chunks.append(cur)
        lens = [sum(len(w) + 1 for w in c) for c in chunks]
        total, t = float(sum(lens)), start
        for c, ln in zip(chunks, lens):
            d = (end - start) * ln / total
            cues.append((t, t + d, " ".join(c)))
            t += d
    out, last = [], 0.0
    for a, b, text in cues:
        a = max(a, last)
        b = max(b, a + 0.2)
        out.append((a, b, text))
        last = b
    return out


def _wrap_cue(text, width=42):
    import textwrap
    lines = textwrap.wrap(text, width=width, break_long_words=False) or [text]
    return lines if len(lines) <= 2 else [lines[0], " ".join(lines[1:])]


def format_srt(cues):
    blocks = []
    for i, (a, b, text) in enumerate(cues, 1):
        blocks.append(str(i) + "\n" + _srt_time(a) + " --> " + _srt_time(b) + "\n" + "\n".join(_wrap_cue(text)))
    return "\n\n".join(blocks) + "\n"


def format_txt(segments, gap=1.5):
    """Un paragraphe par pause de plus de `gap` secondes."""
    paragraphs, cur, last_end = [], [], None
    for seg in segments:
        text = re.sub(r"\s+", " ", str(seg.get("text", ""))).strip()
        if not text:
            continue
        if cur and last_end is not None and float(seg["start"]) - last_end >= gap:
            paragraphs.append(" ".join(cur))
            cur = []
        cur.append(text)
        last_end = float(seg["end"])
    if cur:
        paragraphs.append(" ".join(cur))
    return "\n\n".join(paragraphs) + "\n"


_RE_CUE_TIME = re.compile(r"^(\d\d):(\d\d):(\d\d),(\d{3}) --> (\d\d):(\d\d):(\d\d),(\d{3})$")


def check_srt(text, expected):
    """Relecture d'un .srt : (ok, message). Nombre de sous-titres, numéros, horodatages valides et croissants."""
    blocks = [b for b in re.split(r"\n\s*\n", text.strip()) if b.strip()]
    if len(blocks) != expected:
        return False, "%d sous-titres relus au lieu de %d" % (len(blocks), expected)
    previous = -1.0
    for i, block in enumerate(blocks, 1):
        lines = block.split("\n")
        m = _RE_CUE_TIME.match(lines[1]) if len(lines) >= 3 else None
        if lines[0].strip() != str(i) or not m:
            return False, "sous-titre %d mal formé" % i
        v = [int(x) for x in m.groups()]
        a, b = v[0] * 3600 + v[1] * 60 + v[2] + v[3] / 1000, v[4] * 3600 + v[5] * 60 + v[6] + v[7] / 1000
        if b <= a or a < previous - 1e-6:
            return False, "horodatage incohérent au sous-titre %d" % i
        previous = b
    return True, "%d sous-titres, horodatages croissants" % len(blocks)


# ---- exécution de ffmpeg avec suivi
def _run_ff(job, cmd, duration, frac_from, frac_to, label):
    """Lance ffmpeg (jamais de shell), suit sa progression, honore l'arrêt demandé. Retourne les dernières lignes ; lève ToolError si échec."""
    job["step"] = label
    full = [cmd[0], "-hide_banner", "-nostdin", "-nostats", "-progress", "pipe:1"] + cmd[1:]
    process = subprocess.Popen(full, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                               encoding="utf-8", errors="replace", creationflags=_flags())
    _PROCS[:] = [process]
    timer = threading.Timer(TOOL_TIMEOUT, process.kill)
    timer.start()
    tail = []
    try:
        for line in process.stdout:
            line = line.strip()
            if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
                try:
                    done = int(line.split("=", 1)[1]) / 1_000_000.0
                    if duration > 0:
                        job["progress"] = round(frac_from + (frac_to - frac_from) * min(1.0, done / duration), 3)
                except ValueError:
                    pass
            elif line and "=" not in line.split(" ")[0]:
                tail.append(line[:300])
                del tail[:-20]
        code = process.wait()
    finally:
        timer.cancel()
        _PROCS[:] = []
        try:
            process.stdout.close()
        except OSError:
            pass
    if _stop_requested(job):
        raise _Stopped()
    if code != 0:
        raise ToolError("ffmpeg s'est arrêté (code %s). %s" % (code, " | ".join(tail[-3:])))
    return tail


class _Stopped(Exception):
    pass


def _stop_requested(job):
    return bool(job.get("cancel") or _ABORT[0])


_RE_RMS = re.compile(r"lavfi\.astats\.Overall\.RMS_level=(-?\d+(?:\.\d+)?|-inf)")


def noise_floor(ffmpeg, path, rate=16000):
    """Plancher de bruit estimé en dB : niveau (RMS, fenêtres de 0,1 s) des 10 % de fenêtres les plus faibles. None si non mesurable."""
    window = max(1, rate // 10)
    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-i", str(path), "-vn", "-af",
           "aresample=%d,aformat=channel_layouts=mono,asetnsamples=n=%d:p=0,astats=metadata=1:reset=1,ametadata=print:key=lavfi.astats.Overall.RMS_level:file=-" % (rate, window),
           "-f", "null", "-"]
    done = subprocess.run(cmd, capture_output=True, timeout=600, stdin=subprocess.DEVNULL, creationflags=_flags())
    values = []
    for raw in _RE_RMS.findall((done.stdout or b"").decode("utf-8", errors="replace")):
        values.append(-90.0 if raw == "-inf" else max(-90.0, float(raw)))
    if len(values) < 5:
        return None
    values.sort()
    low = values[:max(1, len(values) // 10)]
    return round(sum(low) / len(low), 1)


_RE_LOUD_JSON = re.compile(r"\{[^{}]*\"input_i\"[^{}]*\}", re.S)


def measure_loudness(ffmpeg, path):
    """{'i','tp','lra','thresh'} du loudnorm (première passe), ou None."""
    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-i", str(path), "-vn", "-af", "loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json", "-f", "null", "-"]
    done = subprocess.run(cmd, capture_output=True, timeout=1800, stdin=subprocess.DEVNULL, creationflags=_flags())
    m = _RE_LOUD_JSON.search((done.stderr or b"").decode("utf-8", errors="replace"))
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
        return {"i": float(data["input_i"]), "tp": float(data["input_tp"]), "lra": float(data["input_lra"]), "thresh": float(data["input_thresh"]),
                "offset": float(data.get("target_offset", 0))}
    except (ValueError, KeyError):
        return None


# ---- transcription
def drop_loops(segments, max_repeat=2):
    """Sans détection de parole, Whisper peut répéter la même ligne dans les passages instrumentaux : au-delà de max_repeat répétitions de suite, on les retire."""
    out, run, last = [], 0, None
    for seg in segments:
        key = re.sub(r"\W+", " ", str(seg.get("text", "")).lower()).strip()
        run = run + 1 if key and key == last else 1
        last = key
        if run <= max_repeat:
            out.append(seg)
    return out


# V1.4.0 : phrases que Whisper invente quand il n'entend que de la musique ou du silence (sous-titres de vidéos qu'il a vues à l'entraînement)
_PHANTOM_ALWAYS = re.compile(r"^\W*(?:sous[- ]?titr\w*(?: par| realis\w*| et| de)?\b.*|(?:sous[- ]?titres? )?(?:realise\w* par|par) (?:la )?communaute amara\.?org.*|amara\.org.*|"
                             r"subtitles? (?:by|made by).*|transcrit par.*|traduction.*sous[- ]?titr.*)\W*$", re.I)
_PHANTOM_MUSIC = re.compile(r"^\W*(?:(?:c'?est la fin de la video|merci d'?avoir (?:regarde|ecoute)\w*|merci a tous|a plus|a bientot|au revoir|generique|abonnez[- ]vous.*|"
                            r"n'?oubliez pas de vous abonner.*|thanks? for (?:watching|listening)|thank you(?: for watching)?|bye|musique|music|applaudissements|"
                            r"\.{2,}|[\u266a\u266b\s]+)\W*)+$", re.I)


def _fold_text(text):
    return "".join(c for c in unicodedata.normalize("NFD", str(text or "").lower()) if unicodedata.category(c) != "Mn").replace("’", "'")


def drop_phantoms(segments, music=False):
    """Retire les phrases fantômes. Les signatures de sous-titreurs sont toujours retirées ; les formules de fin de vidéo seulement pour une chanson
    (dans une vraie conversation, « merci d'avoir regardé » peut être dit)."""
    out = []
    for seg in segments:
        folded = _fold_text(seg.get("text", "")).strip()
        if not folded or _PHANTOM_ALWAYS.match(folded) or (music and _PHANTOM_MUSIC.match(folded)):
            continue
        out.append(seg)
    return out


def _tool_transcribe(job, source, params, outdir):
    fn = getattr(_CTX[0], "transcribe_file", None)
    if not callable(fn):
        raise ToolError("Cette version de Jarvis ne sait pas transcrire un fichier : le noyau jarvis_chat.py doit être en version 8.66.0 ou plus.")
    language = params.get("language", "auto")
    ffmpeg = find_ffmpeg()
    target, duration_hint = Path(source), 0.0
    if ffmpeg:
        info = ff_probe(ffmpeg, source)
        if not info["has_audio"]:
            raise ToolError("Ce fichier n'a pas de son à transcrire.")
        duration_hint = info["duration"]
        work = Path(outdir) / "_travail.wav"
        _run_ff(job, [ffmpeg, "-y", "-i", str(source), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(work)], duration_hint, 0.0, 0.08, "Préparation du son")
        target = work
    job["step"] = "Écoute en cours (au premier lancement, le modèle vocal se charge d'abord)"

    def on_segment(row, duration):
        total = duration or duration_hint
        if total > 0:
            job["progress"] = max(float(job.get("progress") or 0.0), round(0.08 + 0.9 * min(1.0, row["end"] / total), 3))     # ne recule jamais (relecture par tranches)
        job["step"] = "Écoute en cours · " + fmt_clock(row["end"]) + (" / " + fmt_clock(total) if total else "")

    try:
        extra = {"vad": False} if params.get("musique") else {}       # chanson : pas de détection de parole (elle coupait tout après la première minute)
        if params.get("musique"):
            try:
                import inspect
                if "music" in inspect.signature(fn).parameters:       # noyau 8.69+ : langue votée, pas de tranche sautée, relecture par tranches
                    extra["music"] = True
            except (TypeError, ValueError):
                pass
        result = fn(str(target), language, on_segment, lambda: _stop_requested(job), **extra)
    except Exception as exc:
        if type(exc).__name__ == "TranscribeStopped":
            raise _Stopped()
        raise
    finally:
        try:
            (Path(outdir) / "_travail.wav").unlink()
        except OSError:
            pass
    segments = [s for s in result.get("segments", []) if str(s.get("text", "")).strip()]
    heard_count = len(segments)
    segments = drop_phantoms(segments, music=bool(params.get("musique")))
    phantoms = heard_count - len(segments)
    if params.get("musique"):
        segments = drop_loops(segments)
    if not segments:
        raise ToolError("Aucune parole reconnue dans ce fichier (silence, musique seule, ou langue différente de celle demandée)." +
                        (" Le moteur n'a sorti que des phrases fantômes (« Générique », « Sous-titrage »…), retirées." if phantoms else "") +
                        (" Pour une chanson, sépare d'abord la voix puis dis « transcris les paroles de la voix »." if params.get("musique") else ""))
    stem = _safe_stem(job.get("original", "fichier"))
    txt, cues = format_txt(segments), split_cues(segments)
    srt = format_srt(cues)
    (Path(outdir) / (stem + ".txt")).write_text(txt, encoding="utf-8")
    (Path(outdir) / (stem + ".srt")).write_text(srt, encoding="utf-8")
    # relecture : on relit les fichiers écrits, pas la mémoire
    back_srt = (Path(outdir) / (stem + ".srt")).read_text(encoding="utf-8")
    back_txt = (Path(outdir) / (stem + ".txt")).read_text(encoding="utf-8")
    ok, message = check_srt(back_srt, len(cues))
    last_words = " ".join(str(segments[-1]["text"]).split()[-3:])
    ok_txt = bool(back_txt.strip()) and last_words in re.sub(r"\s+", " ", back_txt)
    words = len(back_txt.split())
    device = {"cuda": "carte graphique", "cpu": "processeur"}.get(str(result.get("device")), "")
    seen = result.get("language") or ""
    report = ["%d passages, %d mots, parole jusqu'à %s" % (len(segments), words, fmt_clock(segments[-1]["end"])) +
              (" · langue : " + LANGUAGES.get(seen, seen) if seen else "") + (" · calcul sur : " + device if device else ""),
              "Relecture des fichiers : " + ("texte ✓, sous-titres ✓ (" + message + ")" if ok and ok_txt else "⚠ " + ("sous-titres : " + message if not ok else "le texte relu ne contient pas la fin attendue"))]
    total = float(result.get("duration") or duration_hint or 0)
    if not params.get("musique") and total >= 60 and segments[-1]["end"] < 0.5 * total:
        report.append("⚠ La parole s'arrête à " + fmt_clock(segments[-1]["end"]) + " alors que le fichier dure " + fmt_clock(total) +
                      " : si c'est une chanson (ou de la parole sur de la musique), relance en cochant « Chanson / musique ».")
    voted = result.get("voted") or None
    if voted:
        report.append("Langue : " + LANGUAGES.get(voted["language"], voted["language"]) + " (reconnue sur " + str(voted["heard"]) + " passage" + ("s" if voted["heard"] > 1 else "") + " du morceau, accord " +
                      str(round(float(voted["agree"]) * 100)) + " %)" + (" · tu avais demandé " + LANGUAGES.get(voted["asked"], voted["asked"]) + ", ignoré pour une chanson" if voted.get("asked") and voted["asked"] != voted["language"] else ""))
    if phantoms:
        report.append(str(phantoms) + " phrase" + ("s" if phantoms > 1 else "") + " fantôme" + ("s" if phantoms > 1 else "") + " retirée" + ("s" if phantoms > 1 else "") + " (« Générique », « Sous-titrage »… : Whisper en invente quand il n'entend que de la musique).")
    if params.get("musique") and total >= 90 and segments[-1]["end"] < 0.5 * total:
        report.append("⚠ La parole s'arrête à " + fmt_clock(segments[-1]["end"]) + " sur " + fmt_clock(total) + " : le mélange voix + instruments gêne l'écoute. " +
                      "Pour de meilleures paroles : sépare la voix (« sépare la voix et la musique »), puis dis « transcris les paroles de la voix ».")
    if language != "auto" and seen and seen != language and not voted:
        report.append("⚠ Langue demandée : " + LANGUAGES.get(language, language) + ", langue entendue : " + LANGUAGES.get(seen, seen) + ".")
    job["report"] = report
    job["outputs"] = [{"name": stem + ".txt", "kind": "texte", "bytes": (Path(outdir) / (stem + ".txt")).stat().st_size},
                      {"name": stem + ".srt", "kind": "sous-titres", "bytes": (Path(outdir) / (stem + ".srt")).stat().st_size}]
    if not (ok and ok_txt):
        job["note"] = "La relecture signale un problème : vérifie les fichiers avant de t'en servir."


# ---- nettoyage de la voix
def clean_noise_setting(floor):
    """Réglage « nf » de afftdn (niveau de bruit à retirer) d'après le plancher de bruit mesuré : un peu au-dessus de la mesure, jamais au-delà de −30 dB.
    Mesuré sur de vrais essais : c'est ce qui fait baisser le bruit autant que le niveau demandé (le suivi automatique du bruit, lui, ne retirait presque rien)."""
    if floor is None:
        return -45.0
    return float(max(-70.0, min(-30.0, floor + 5.0)))


def build_clean_filter(level, floor=None, high_pass=80):
    return "highpass=f=%d,afftdn=nr=%s:nf=%s" % (high_pass, "%g" % CLEAN_LEVELS[level], "%g" % clean_noise_setting(floor))


def _tool_clean(job, source, params, outdir):
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise ToolError(FFMPEG_HELP)
    info = ff_probe(ffmpeg, source)
    if not info["has_audio"]:
        raise ToolError("Ce fichier n'a pas de son à nettoyer.")
    level, norm, fmt = params["level"], bool(params["normalize"]), params["format"]
    stem = _safe_stem(job.get("original", "fichier")) + "_nettoyee"
    out = Path(outdir) / (stem + "." + fmt)
    rate = info["rate"] if 8000 <= info["rate"] <= 96000 else 44100
    codec = ["-c:a", "pcm_s16le"] if fmt == "wav" else ["-c:a", "libmp3lame", "-q:a", "2"]
    before = None
    try:
        job["step"] = "Mesure du bruit de fond d'origine"
        before = noise_floor(ffmpeg, source)
    except Exception:
        before = None
    job["progress"] = 0.08
    tmp = Path(outdir) / "_debruitee.wav"
    _run_ff(job, [ffmpeg, "-y", "-i", str(source), "-vn", "-af", build_clean_filter(level, before), "-ar", str(rate), "-c:a", "pcm_s16le", str(tmp)],
            info["duration"], 0.08, 0.6 if norm else 0.9, "Réduction du bruit")
    loud, mid = None, None
    if norm:
        job["step"] = "Mesure du volume"
        try:
            mid = noise_floor(ffmpeg, tmp)          # bruit mesuré AVANT la hausse de volume : sinon la comparaison serait faussée
        except Exception:
            mid = None
        measured = measure_loudness(ffmpeg, tmp)
        if measured is None:
            raise ToolError("Le volume n'a pas pu être mesuré : rien n'est uniformisé.")
        af = ("loudnorm=I=-16:TP=-1.5:LRA=11:measured_I=%g:measured_TP=%g:measured_LRA=%g:measured_thresh=%g:offset=%g:linear=true:print_format=summary"
              % (measured["i"], measured["tp"], measured["lra"], measured["thresh"], measured["offset"]))
        _run_ff(job, [ffmpeg, "-y", "-i", str(tmp), "-af", af, "-ar", str(rate)] + codec + [str(out)], info["duration"], 0.65, 0.95, "Uniformisation du volume")
        loud = measured
    else:
        _run_ff(job, [ffmpeg, "-y", "-i", str(tmp), "-ar", str(rate)] + codec + [str(out)], info["duration"], 0.9, 0.97, "Écriture du fichier")
    try:
        tmp.unlink()
    except OSError:
        pass
    # relecture du fichier produit
    back = ff_probe(ffmpeg, out)
    problems = []
    if not back["has_audio"]:
        problems.append("le fichier produit n'a pas de son")
    if abs(back["duration"] - info["duration"]) > max(0.5, info["duration"] * 0.02):
        problems.append("durée %s au lieu de %s" % (fmt_clock(back["duration"]), fmt_clock(info["duration"])))
    after, final_loud = None, None
    try:
        job["step"] = "Relecture du fichier produit"
        after = mid if (norm and mid is not None) else noise_floor(ffmpeg, out)
        if norm:
            final_loud = measure_loudness(ffmpeg, out)
    except Exception:
        after = None
    report = ["Réduction « %s » (%g dB) · coupure des graves sous 80 Hz · durée %s%s" % (level, CLEAN_LEVELS[level], fmt_clock(back["duration"]),
                                                                                       " · volume uniformisé à −16 LUFS" if norm else "")]
    if before is not None and before > -30.0:
        report.append("⚠ Aucune vraie pause dans l'enregistrement : le bruit de fond n'a pas pu être estimé finement, réglage prudent.")
    if before is not None and after is not None:
        if after < before - 1.0:
            report.append("Plancher de bruit relu : %g dB → %g dB (%g dB de moins%s)" % (before, after, round(before - after, 1), ", mesuré avant l'uniformisation du volume" if norm else ""))
        else:
            report.append("⚠ Plancher de bruit relu : %g dB → %g dB : peu de différence (essaie le niveau « fort », ou le bruit est déjà faible)." % (before, after))
    else:
        report.append("Plancher de bruit : non mesurable sur ce fichier.")
    if norm:
        if final_loud is None:
            report.append("⚠ Volume final non relu.")
        elif abs(final_loud["i"] + 16.0) > 1.0:
            report.append("⚠ Volume final relu : %g LUFS au lieu de −16." % final_loud["i"])
        else:
            report.append("Volume final relu : %g LUFS (cible −16)." % final_loud["i"])
    if problems:
        report.append("⚠ Relecture : " + " ; ".join(problems) + ".")
        job["note"] = "La relecture signale un problème : vérifie le fichier avant de t'en servir."
    job["report"] = report
    job["outputs"] = [{"name": out.name, "kind": "voix nettoyée", "bytes": out.stat().st_size}]


def _audio_tool_worker(job, tool, source, params, outdir, delete_source):
    try:
        job["state"] = "running"
        if tool == "transcription":
            _tool_transcribe(job, source, params, outdir)
        else:
            _tool_clean(job, source, params, outdir)
        job["progress"] = 1.0
        job["step"] = ""
        if params.get("autosave"):
            saved = []
            for output in job.get("outputs", []):
                try:
                    saved.append(audio_sep_save(job["id"], output["name"]))
                except ValueError as exc:
                    job.setdefault("report", []).append("⚠ Sauvegarde de « " + output["name"] + " » impossible : " + str(exc))
            if saved:
                job["saved_names"] = saved
    except _Stopped:
        job["error"] = "Arrêté sur ta demande."
        job["state"] = "cancelled"
    except ToolError as exc:
        job["error"] = str(exc)
        job["state"] = "error"
    except Exception as exc:
        job["error"] = "Erreur technique : " + type(exc).__name__ + " : " + str(exc)[:300]
        job["state"] = "error"
    finally:
        job["elapsed_s"] = round(time.monotonic() - job["started"], 1)
        if job.get("state") == "error":
            _record_job_error(_CTX[0], "traitement audio", job)
        for leftover in ("_travail.wav", "_debruitee.wav"):
            try:
                (Path(outdir) / leftover).unlink()
            except OSError:
                pass
        if delete_source:
            try:
                Path(source).unlink()
            except OSError:
                pass
        if job["state"] == "running":
            job["state"] = "done"                   # 1.5.1 : « terminé » seulement quand tout est rangé (sauvegarde faite, copie envoyée effacée) : une lecture à cet instant voyait un état à moitié fini
        try:
            (Path(outdir) / "job.json").write_text(json.dumps(_audio_sep_public(job), ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass
        if job["state"] == "error":
            _journal(TOOL_LABELS.get(tool, "Studio audio") + " : " + str(job.get("original", "")), "erreur_technique", job.get("error", ""))
        elif job["state"] == "done":
            _journal(TOOL_LABELS.get(tool, "Studio audio") + " : " + str(job.get("original", "")), "outil", " ".join(job.get("report") or [])[:400])


def parse_tool_params(tool, get):
    """Réglages d'un traitement depuis un accesseur get(clé, défaut). Lève ToolError."""
    if tool == "transcription":
        language = str(get("language", "auto") or "auto").strip().lower()   # V1.5 : détection automatique par défaut
        if language not in LANGUAGES:
            raise ToolError("Langue non prise en charge : " + language + ".")
        raw_music = get("musique", False)
        music = raw_music if isinstance(raw_music, bool) else str(raw_music).strip().lower() in ("1", "true", "oui", "on", "yes")
        return {"language": language, "musique": music}
    if tool == "nettoyage":
        level = str(get("level", "normal") or "normal").strip().lower()
        if level not in CLEAN_LEVELS:
            raise ToolError("Niveau de réduction inconnu : " + level + " (léger, normal ou fort).")
        fmt = str(get("format", "wav") or "wav").strip().lower()
        if fmt not in ("wav", "mp3"):
            raise ToolError("Format de sortie inconnu : " + fmt + " (wav ou mp3).")
        raw = get("normalize", False)
        norm = raw if isinstance(raw, bool) else str(raw).strip().lower() in ("1", "true", "oui", "on", "yes")
        return {"level": level, "format": fmt, "normalize": norm}
    raise ToolError("Traitement inconnu.")


def audio_tool_start(tool, original, source, params, delete_source=False, autosave=False):
    """Lance une transcription ou un nettoyage. source = fichier sur disque (jamais modifié). Retourne l'identifiant de tâche, ou lève ValueError."""
    if tool not in TOOL_NAMES:
        raise ToolError("Traitement inconnu.")
    original = Path(str(original).replace("\\", "/")).name
    if Path(original).suffix.lower() not in TOOL_EXTENSIONS:
        raise ToolError("Format non pris en charge (son : MP3, WAV, FLAC, OGG, M4A ; vidéo : MP4, MKV, MOV, WEBM, AVI).")
    source = Path(source)
    if not source.is_file():
        raise ToolError("Fichier introuvable : " + str(source))
    if tool == "nettoyage" and not find_ffmpeg():
        raise ToolError(FFMPEG_HELP)
    if _audio_sep_busy():
        raise ToolBusy("Un traitement du Studio audio est déjà en cours. Attends qu'il se termine.")
    _ABORT[0] = False
    job_id = datetime.now().strftime("%Y%m%d_%H%M%S_") + secrets.token_hex(3)
    _audio_prune(KEEP_JOBS - 1)
    outdir = AUDIO_SEP_TEMP / job_id
    outdir.mkdir(parents=True, exist_ok=True)
    params = dict(params, autosave=bool(autosave))
    job = {"id": job_id, "state": "queued", "original": original, "date": datetime.now().strftime("%d/%m/%Y %H:%M"), "started": time.monotonic(),
           "outputs": [], "error": None, "order": time.time_ns(), "tool": tool, "progress": 0.0, "step": "", "report": []}
    _audio_write_marker()
    with _AUDIO_LOCK:
        _AUDIO_JOBS[job_id] = job
    threading.Thread(target=_audio_tool_worker, args=(job, tool, source, params, outdir, delete_source), daemon=True).start()
    return job_id


class ToolBusy(ToolError):
    pass


def audio_tool_upload(tool, filename, payload, params):
    """Fichier envoyé par la page : copie de travail (effacée à la fin), puis lancement."""
    original = Path(str(filename).replace("\\", "/")).name
    if Path(original).suffix.lower() not in TOOL_EXTENSIONS:
        raise ToolError("Format non pris en charge (son : MP3, WAV, FLAC, OGG, M4A ; vidéo : MP4, MKV, MOV, WEBM, AVI).")
    if not payload or len(payload) < 1024:
        raise ToolError("Le fichier est vide ou trop petit.")
    if len(payload) > MAX_UPLOAD_BYTES:
        raise ToolError("Le fichier dépasse 150 Mo (pour un fichier plus gros, indique son chemin sur ce PC).")
    if _audio_sep_busy():
        raise ToolBusy("Un traitement du Studio audio est déjà en cours. Attends qu'il se termine.")
    AUDIO_SEP_IN.mkdir(parents=True, exist_ok=True)
    temp = AUDIO_SEP_IN / (datetime.now().strftime("%Y%m%d_%H%M%S_") + secrets.token_hex(3) + "_" + slugify(Path(original).stem)[:30] + Path(original).suffix.lower())
    temp.write_bytes(payload)
    try:
        return audio_tool_start(tool, original, temp, params, delete_source=True)
    except Exception:
        try:
            temp.unlink()
        except OSError:
            pass
        raise


def audio_transcribe_voice(job_id, name, language="auto"):
    """Transcrit la piste de VOIX d'une séparation terminée (les paroles, sans la musique). Travaille sur une copie : le résultat temporaire peut être effacé entre-temps."""
    target = audio_sep_file(job_id, name)
    if target is None:
        raise ToolError("Cette piste n'existe plus (les résultats temporaires sont effacés après 3 traitements ou à la fermeture de Jarvis). Refais la séparation.")
    if _audio_kind(name) != "voix":
        raise ToolError("Ce n'est pas la piste de voix.")
    if _audio_sep_busy():
        raise ToolBusy("Un traitement du Studio audio est déjà en cours. Attends qu'il se termine.")
    params = parse_tool_params("transcription", lambda k, d=None: {"language": language, "musique": True}.get(k, d))
    song = Path(str((audio_sep_job(job_id) or {}).get("original") or "chanson")).stem
    suffix = target.suffix.lower() if target.suffix.lower() in TOOL_EXTENSIONS else ".wav"
    AUDIO_SEP_IN.mkdir(parents=True, exist_ok=True)
    temp = AUDIO_SEP_IN / (datetime.now().strftime("%Y%m%d_%H%M%S_") + secrets.token_hex(3) + "_voix" + suffix)
    shutil.copyfile(target, temp)
    try:
        return audio_tool_start("transcription", song + " (voix)" + suffix, temp, params, delete_source=True)
    except Exception:
        try:
            temp.unlink()
        except OSError:
            pass
        raise


def _last_voice_stem():
    """(chemin, nom de la chanson) de la piste de voix de la séparation la plus récente, ou (None, explication)."""
    for job in audio_sep_jobs():
        if job.get("tool", "separation") != "separation":
            continue
        for out in job.get("outputs", []):
            if out.get("kind") == "voix":
                path = audio_sep_file(job["id"], out["name"])
                if path is not None:
                    return path, Path(str(job.get("original") or "chanson")).stem
    return None, "Je n'ai aucune séparation récente sous la main (les résultats temporaires sont effacés après 3 traitements ou à la fermeture de Jarvis). Sépare d'abord la chanson, puis redemande."


def audio_cancel():
    """Arrêt demandé par l'utilisateur : traitement en cours (moteur de séparation, ffmpeg, écoute)."""
    stopped = False
    with _AUDIO_LOCK:
        for job in _AUDIO_JOBS.values():
            if job["state"] in ("queued", "running"):
                job["cancel"] = True
                stopped = True
    if stopped:
        _ABORT[0] = True
        for process in list(_PROCS):
            try:
                process.kill()
            except OSError:
                pass
    return stopped


# --------------------------------------------------------------------------------------------- commandes par le chat (1.2.0)
_QCUR = [None]
_SEARCH_SKIP = {"windows", "program files", "program files (x86)", "appdata", "node_modules", "venv", "__pycache__", "$recycle.bin", "system volume information"}
_FILLER = ("le", "la", "les", "de", "du", "des", "d", "l", "un", "une", "fichier", "video", "film", "son", "audio", "musique", "enregistrement", "mon", "ma", "mes",
           "chanson", "podcast", "reunion", "interview", "extrait")


def _fold_name(text):
    t = unicodedata.normalize("NFKD", str(text).lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def _media_roots():
    roots = [Path(AUDIO_SEP_SAVED)]
    home = Path.home()
    for sub in ("Videos", "Vidéos", "Music", "Musique", "Downloads", "Téléchargements", "Documents", "Desktop", "Bureau"):
        roots.append(home / sub)
    for item in os.environ.get("JARVIS_MEDIA_DIRS", "").split(os.pathsep):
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


def find_media(text, roots=None, max_depth=3, limit=2000):
    """Fichiers son/vidéo dont le nom correspond à ce que dit l'utilisateur (chemin complet accepté). Renvoie (liste de Path, message d'aide ou '')."""
    raw = str(text or "").strip().strip(" .,;:!?«»\"'")
    if re.match(r"^[A-Za-z]:[\\/]", raw) or raw.startswith("\\\\"):
        p = Path(raw)
        if p.is_file() and p.suffix.lower() in TOOL_EXTENSIONS:
            return [p], ""
        return [], "Je ne trouve pas ce fichier (ou ce n'est pas un son ou une vidéo)."
    words = [w for w in _fold_name(raw).split() if w not in _FILLER] or _fold_name(raw).split()
    if not words:
        return [], "Dis-moi le nom du fichier (ou son chemin complet)."
    exact = _fold_name(raw)
    hits, scanned = [], 0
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
                            elif entry.is_file() and Path(entry.name).suffix.lower() in TOOL_EXTENSIONS:
                                nm, full = _fold_name(Path(entry.name).stem), _fold_name(entry.name)
                                if exact in (nm, full) or all(w in nm.split() or w in nm for w in words):
                                    hits.append(Path(entry.path))
                        except OSError:
                            continue
            except OSError:
                continue
    unique, seen_keys = [], set()
    for h in hits:
        k = str(h).lower()
        if k not in seen_keys:
            seen_keys.add(k)
            unique.append(h)
    perfect = [h for h in unique if _fold_name(h.stem) == exact or _fold_name(h.name) == exact]
    if perfect:
        unique = perfect
    return unique[:8], ""


_PRE = r"^(?:jarvis )?(?:(?:peux|pourrais|pouvez)[ -](?:tu|vous) )?(?:me |nous )?"
_POL = r"(?: s il te plait| stp| svp)?"
_SUF = r"(?:en (?:francais|anglais|espagnol|allemand|italien|portugais|neerlandais)|a fond|fort|fortement|beaucoup|legerement|leger|doucement)?(?: s il te plait| stp| svp)?$"
_DET = (r"(?:la |le |l |mon |ma |mes |ces |cette |ce |un |une )?"
        r"(?:(?:video |fichier |film |clip |son |audio |musique |podcast |enregistrement |extrait |reunion |interview |chanson |piste )(?!" + _SUF + r"))?")
_R_TRANS = [
    re.compile(_PRE + r"(?:transcris|transcrire|retranscris|retranscrire)(?: moi)? " + _DET + r"(?!en (?:francais|anglais|espagnol|allemand|italien|portugais|neerlandais)\b)(?P<f>.+?)(?: en (?P<l>francais|anglais|espagnol|allemand|italien|portugais|neerlandais))?" + _POL + "$"),
    re.compile(_PRE + r"(?:fais|fait|genere|generer|cree|creer|produis|prepare)(?: moi)? (?:la |une |le )?(?:transcription|retranscription|texte) (?:de|du|d) " + _DET + r"(?!en (?:francais|anglais|espagnol|allemand|italien|portugais|neerlandais)\b)(?P<f>.+?)(?: en (?P<l>francais|anglais|espagnol|allemand|italien|portugais|neerlandais))?" + _POL + "$"),
    re.compile(_PRE + r"(?:fais|fait|genere|generer|cree|creer|produis|prepare|ajoute)(?: moi)? (?:les |des |le )?sous titres?(?: srt)? (?:de|du|d|pour|sur) " + _DET + r"(?!en (?:francais|anglais|espagnol|allemand|italien|portugais|neerlandais)\b)(?P<f>.+?)(?: en (?P<l>francais|anglais|espagnol|allemand|italien|portugais|neerlandais))?" + _POL + "$"),
]
_R_TRANS_VOICE = re.compile(_PRE + r"(?:transcris|transcrire|retranscris|retranscrire)(?: moi)? (?:les paroles|le texte|la voix|les voix)(?: chantees?)?(?: de| du| d)?(?: la| le| l)?(?: voix| piste| chanson| musique)?"
                            r"(?: (?:que|qu) (?:tu|on|je) (?:viens de|as|a) (?:separer|separee?|isoler|isolee?|extraire|extraite?)|(?: deja)? separee?s?| isolee?s?| extraite?s?| seules?| de la derniere separation| de la separation| derniere separation)(?: a l instant)?" + _POL + "$")
_R_ENGINE = re.compile(_PRE + r"(?:passe|passer|mets|mettre|bascule|basculer|force|forcer|utilise|utiliser|regle|regler)(?: moi)? (?:la )?separation (?:sur|en|avec) (?:le |la |l )?(?P<m>processeur|cpu|carte graphique|gpu|automatique|auto)" + _POL + "$")
_R_RETEST = re.compile(_PRE + r"(?:reteste|retester|reessaie|reessayer|essaie|essayer)(?: a nouveau| de nouveau| encore)? (?:avec )?(?:la |le )?(?:carte graphique|gpu)(?: pour| de| dans)? (?:la )?(?:separation|separer|voix)" + _POL + "$")
_R_CLEAN = [
    re.compile(_PRE + r"(?:nettoie|nettoyer|ameliore|ameliorer|debruite|debruiter|desbruite|assainis|epure|epurer)(?: moi)? (?:la voix|le son|l audio|la parole|la piste audio|le micro|la prise de son|la bande son)(?: de| du| d| dans| sur)? " + _DET + r"(?P<f>.+?)" + _POL + "$"),
    re.compile(_PRE + r"(?:enleve|enlever|retire|retirer|supprime|supprimer|reduis|reduire|elimine|eliminer|vire|virer|attenue|attenuer)(?: moi)? (?:tout )?(?:le |les |du )?(?:bruits?|souffles?|ronflements?|parasites?)(?: de fond| parasites?| ambiant)?(?: de| du| d| dans| sur| sur l enregistrement| dans l enregistrement de)? " + _DET + r"(?P<f>.+?)" + _POL + "$"),
    re.compile(_PRE + r"(?:debruite|debruiter|desbruite)(?: moi)? " + _DET + r"(?P<f>.+?)" + _POL + "$"),
]
_R_SEP = [
    re.compile(_PRE + r"(?:separe|separer|isole|isoler|extrais|extraire)(?: moi)? (?:la voix et (?:la musique|l instrumental|l accompagnement)|les voix et (?:la musique|l instrumental)|la voix de la musique|la voix et l instrumental|la voix de l instrumental|l instrumental et la voix|la voix|les voix|l instrumental|l accompagnement)(?: seule| seul| uniquement)?(?: de| du| d| dans| sur)? " + _DET + r"(?P<f>.+?)" + _POL + "$"),
    re.compile(_PRE + r"(?:separe|separer)(?: moi)? " + _DET + r"(?P<f>.+?) (?:en voix et (?:musique|instrumental|accompagnement)|entre voix et (?:musique|instrumental))" + _POL + "$"),
]
_CHAT_FIRST = (r"^(?:jarvis )?(?:(?:peux|pourrais|pouvez)[ -](?:tu|vous) )?(?:me |nous )?(?:(?:transcris|transcrire|retranscris|retranscrire)\b|"
               r"(?:fais|fait|genere|generer|cree|creer|produis|prepare|ajoute)(?: moi)? (?:la |une |le |les |des )?(?:transcription|retranscription|sous[ -]titres?)\b|"
               r"(?:nettoie|nettoyer|ameliore|ameliorer|debruite|debruiter|assainis|epure|epurer)(?: moi)? (?:la voix|le son|l audio|la parole|la piste audio|le micro|la prise de son)\b|"
               r"(?:debruite|debruiter)\b|"
               r"(?:enleve|enlever|retire|retirer|supprime|supprimer|reduis|reduire|elimine|eliminer|vire|virer|attenue|attenuer)(?: moi)? (?:tout )?(?:le |les |du )?(?:bruits?|souffles?|ronflements?|parasites?)\b.*\b(?:de|du|d|dans|sur)\b|"
               r"(?:separe|separer|isole|isoler)(?: moi)? (?:la voix|les voix|l instrumental|l accompagnement)\b|(?:separe|separer)(?: moi)? .+ en voix et|"
               r"(?:passe|passer|mets|mettre|bascule|basculer|force|forcer|utilise|utiliser|regle|regler)(?: moi)? (?:la )?separation (?:sur|en|avec)\b|"
               r"(?:reteste|retester|reessaie|reessayer|essaie|essayer)(?: a nouveau| de nouveau| encore)? (?:avec )?(?:la |le )?(?:carte graphique|gpu)(?: pour| de| dans)? (?:la )?(?:separation|separer|voix)\b)")
MODULE["chat_first"] = _CHAT_FIRST


def _fold_chat(text):
    t = unicodedata.normalize("NFKD", str(text or "").lower().replace("’", "'"))
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = re.sub(r"[^a-z0-9.,\-:\\/' ]+", " ", t).replace("'", " ")
    t = re.sub(r"(?<=[a-z])-(?=[a-z])", " ", t)
    return re.sub(r"\s+", " ", t).strip().rstrip(".!?, ")


def _chat_file(original, folded_name):
    """(chemin | None, message). Chemin complet cité dans la phrase, sinon recherche par nom dans les dossiers habituels."""
    exts = "|".join(e.lstrip(".") for e in sorted(TOOL_EXTENSIONS))
    m = re.search(r'([A-Za-z]:[\\/][^"«»<>|?*\r\n]+?\.(?:' + exts + r'))', str(original), flags=re.I)
    name = _fold_name(folded_name)
    if not m and name in ("video", "fichier", "film", "son", "audio", "musique", "podcast", "enregistrement", "ce fichier", "cette video", "cet enregistrement", "ce film", ""):
        return None, "Quel fichier ? Donne son nom (par exemple reunion.mp4) ou son chemin complet."
    found, hint = find_media(m.group(1) if m else folded_name)
    if len(found) == 1:
        return found[0], ""
    if not found:
        return None, (hint or "Je ne trouve pas « " + str(folded_name).strip() + " » dans tes dossiers habituels (Vidéos, Musique, Téléchargements, Documents, Bureau).") + \
            " Donne-moi le chemin complet (par exemple D:\\Videos\\reunion.mp4)."
    lines = [f"{i}. {p}" for i, p in enumerate(found[:5], 1)]
    return None, "J'ai trouvé plusieurs fichiers :\n" + "\n".join(lines) + "\nRedis la commande avec le chemin complet de celui que tu veux."


_LANG_FROM_WORD = {"francais": "fr", "anglais": "en", "espagnol": "es", "allemand": "de", "italien": "it", "portugais": "pt", "neerlandais": "nl"}


def _chat_task(tool, path, **opts):
    """(réponse, tâche) pour la file d'attente de Jarvis, ou (message d'erreur, None)."""
    path = Path(path)
    name = str(opts.get("label") or path.name)
    if tool == "separation":
        if not _audio_sep_installed():
            return "Le moteur de séparation n'est pas installé : lance install.ps1 -Audio, puis redemande.", None
        try:
            size = path.stat().st_size
        except OSError:
            return "Je ne peux pas lire « " + name + " »", None
        if size > MAX_UPLOAD_BYTES:
            return "« " + name + " » dépasse 150 Mo : trop gros pour la séparation.", None
        if path.suffix.lower() not in AUDIO_SEP_EXTENSIONS:
            return "La séparation prend un son (MP3, WAV, FLAC, OGG, M4A), pas « " + name + " ».", None
        params = {"tool": tool, "path": str(path)}
        what = "séparer la voix et l'instrumental de « " + name + " »"
        tail = "\n• Je prends une copie : ton fichier n'est pas touché. Le moteur travaille sur ce PC."
    elif tool == "transcription":
        try:
            params = dict({"tool": tool, "path": str(path)}, **parse_tool_params(tool, lambda k, d=None: opts.get(k, d)))
        except ToolError as exc:
            return str(exc), None
        what = ("transcrire « " + name + " » en texte et en sous-titres (langue : " + LANGUAGES[params["language"]] +
                (", mode chanson : écoute sans détection de parole" if params.get("musique") else "") + ")")
        tail = ("\n• Le fichier d'origine n'est pas touché. Résultat : un .txt et un .srt, relus, enregistrés dans " + str(AUDIO_SEP_SAVED) +
                ".\n• La dictée vocale reste utilisable pendant la transcription, mais plus lente.")
    else:
        if not find_ffmpeg():
            return FFMPEG_HELP, None
        try:
            params = dict({"tool": tool, "path": str(path)}, **parse_tool_params(tool, lambda k, d=None: opts.get(k, d)))
        except ToolError as exc:
            return str(exc), None
        what = "nettoyer la voix de « " + name + " » (bruit de fond réduit « " + params["level"] + " », graves parasites coupés" + (", volume uniformisé" if params["normalize"] else "") + ")"
        tail = "\n• Le fichier d'origine n'est pas touché. Résultat : " + _safe_stem(name) + "_nettoyee." + params["format"] + ", relu (durée, bruit de fond mesuré avant et après), enregistré dans " + str(AUDIO_SEP_SAVED) + "."
    if opts.get("label"):
        params["label"] = str(opts["label"])
    champs = {"audioPath": str(path), "audioTool": tool}
    if tool == "transcription":
        champs["audioTrLang"] = params["language"]
        champs["audioTrMusic"] = "1" if params.get("musique") else "0"
    if tool == "nettoyage":
        champs.update(audioClLevel=params["level"], audioClNorm="1" if params["normalize"] else "0", audioClFmt=params["format"])
    recap = "J'ai compris : " + what + "." + tail
    return recap, {"titre": ("🎚 " + what)[:60], "resume": recap, "params": params, "champs": champs}


def chat(ctx, cid, message):
    """Transcrire, nettoyer la voix, séparer voix et instrumental d'un fichier. Reconnaissance déterministe ; récap puis OK / Modifier / Annuler."""
    _CTX[0] = ctx
    f = _fold_chat(message)
    if not f or len(f) > 220:
        return None
    if _R_TRANS_VOICE.match(f):
        path, song = _last_voice_stem()
        if path is None:
            return {"reply": song}
        reply, task = _chat_task("transcription", path, language="auto", musique=True, label=song + " (voix séparée)")
        return {"reply": reply, "tache": task} if task else {"reply": reply}
    m = _R_ENGINE.match(f)
    if m:
        word = m.group("m")
        mode = "cpu" if word in ("processeur", "cpu") else "gpu" if word in ("carte graphique", "gpu") else "auto"
        if mode == "gpu" and "gpu" not in _audio_sep_engines():
            return {"reply": "Le moteur carte graphique n'est pas installé (install.ps1 -Audio) : je reste sur le processeur."}
        try:
            audio_sep_set_mode(mode)
        except (ValueError, OSError) as exc:
            return {"reply": "Réglage non enregistré : " + str(exc)}
        return {"reply": {"cpu": "C'est réglé : la séparation se fera sur le processeur seul (plus lent, plus sûr).",
                          "gpu": "C'est réglé : la séparation se fera sur la carte graphique seule (rapide ; la voix peut rester mêlée à la musique sur certains PC, je te le signalerai).",
                          "auto": "C'est réglé : mode automatique (carte graphique d'abord, processeur si la voix reste mêlée à la musique)."}[mode]}
    if _R_RETEST.match(f):
        try:
            had = audio_sep_retest_gpu()
        except OSError as exc:
            return {"reply": "Réglage non enregistré : " + str(exc)}
        if audio_sep_mode() == "cpu":
            return {"reply": "Le mode actuel est « processeur seul » : dis « passe la séparation en automatique » pour que la carte graphique soit réessayée."}
        return {"reply": "C'est noté : la prochaine séparation essaiera de nouveau la carte graphique" + (" (si elle rate encore, je repasse sur le processeur)." if audio_sep_mode() == "auto" else ".")}
    for rx in _R_TRANS:
        m = rx.match(f)
        if m:
            language = _LANG_FROM_WORD.get(m.group("l") or "", "auto")
            path, why = _chat_file(message, m.group("f"))
            if path is None:
                return {"reply": why}
            music = bool(re.search(r"\b(?:chansons?|paroles?|morceaux?|musiques?)\b", f))
            reply, task = _chat_task("transcription", path, language=language, musique=music)
            return {"reply": reply, "tache": task} if task else {"reply": reply}
    for rx in _R_CLEAN:
        m = rx.match(f)
        if m:
            name = m.group("f")
            if _fold_name(name) in ("windows", "le pc", "l ordinateur", "ordinateur", "pc", "du pc", "de windows", "micro"):
                return None
            level = "normal"
            strong = re.search(r"\b(?:a fond|fort|fortement|beaucoup)\b$", name)
            light = re.search(r"\b(?:legerement|leger|doucement)\b$", name)
            if strong or light:
                level = "fort" if strong else "leger"
                name = name[:(strong or light).start()].strip()
            path, why = _chat_file(message, name)
            if path is None:
                if rx is _R_CLEAN[1] and not re.search(r"\b(?:enregistrement|fichier|video|audio|musique|podcast|reunion|interview|chanson|piste|voix)\b|\.[a-z0-9]{2,4}\b", f):
                    return None    # « supprime le bruit de la rue » : aucun fichier visé, ce n'est pas pour moi
                return {"reply": why}
            reply, task = _chat_task("nettoyage", path, level=level)
            return {"reply": reply, "tache": task} if task else {"reply": reply}
    for rx in _R_SEP:
        m = rx.match(f)
        if m:
            path, why = _chat_file(message, m.group("f"))
            if path is None:
                return {"reply": why}
            reply, task = _chat_task("separation", path)
            return {"reply": reply, "tache": task} if task else {"reply": reply}
    return None


# ---- liste d'attente de Jarvis : une tâche à la fois, dans l'ordre
def queue_check(params):
    tool = str(params.get("tool") or "")
    if tool not in TOOL_NAMES + ("separation",):
        return False, "Traitement inconnu."
    p = Path(str(params.get("path") or ""))
    if not p.is_absolute() or not p.is_file():
        return False, "Fichier introuvable : " + str(p)
    if p.suffix.lower() not in TOOL_EXTENSIONS:
        return False, "Format non pris en charge."
    if tool == "nettoyage" and not find_ffmpeg():
        return False, FFMPEG_HELP
    if tool == "separation" and not _audio_sep_installed():
        return False, "Le moteur de séparation n'est pas installé (install.ps1 -Audio)."
    try:
        if tool != "separation":
            parse_tool_params(tool, lambda k, d=None: params.get(k, d))
    except ToolError as exc:
        return False, str(exc)
    return True, ""


def queue_run(ctx, params):
    _CTX[0] = ctx
    tool = str(params.get("tool") or "")
    path = Path(str(params.get("path") or ""))
    try:
        if tool == "separation":
            if _audio_sep_busy():
                return "occupe", "Un traitement du Studio audio est déjà en cours."
            _QCUR[0] = audio_sep_start(path.name, path.read_bytes())
            return "ok", "Séparation lancée."
        tool_params = parse_tool_params(tool, lambda k, d=None: params.get(k, d))
        try:
            in_temp = Path(AUDIO_SEP_TEMP).resolve() in path.resolve().parents
        except OSError:
            in_temp = False
        if in_temp:                     # piste d'un résultat temporaire (voix séparée) : copie de travail, le résultat pourrait être effacé entre-temps
            AUDIO_SEP_IN.mkdir(parents=True, exist_ok=True)
            temp = AUDIO_SEP_IN / (datetime.now().strftime("%Y%m%d_%H%M%S_") + secrets.token_hex(3) + "_voix" + path.suffix.lower())
            shutil.copyfile(path, temp)
            try:
                _QCUR[0] = audio_tool_start(tool, str(params.get("label") or "voix") + path.suffix.lower(), temp, tool_params, delete_source=True, autosave=True)
            except Exception:
                try:
                    temp.unlink()
                except OSError:
                    pass
                raise
        else:
            _QCUR[0] = audio_tool_start(tool, path.name, path, tool_params, autosave=True)
        return "ok", "Traitement lancé."
    except ToolBusy as exc:
        return "occupe", str(exc)
    except (ValueError, OSError) as exc:
        return "refuse", str(exc)


def queue_poll(ctx):
    job = audio_sep_job(_QCUR[0]) if _QCUR[0] else None
    if not job:
        return {"etat": "echec", "message": "Tâche introuvable."}
    if job["state"] in ("queued", "running"):
        pct = round(100 * float(job.get("progress") or 0))
        return {"etat": "en_cours", "message": TOOL_LABELS.get(job.get("tool", "separation"), "Traitement") + " en cours…" + (f" {pct} %" if pct else "") + (" · il reste " + fmt_eta(job.get("remaining_s")) if job.get("remaining_s") is not None else "") + (" · " + job["step"] if job.get("step") else "")}
    if job["state"] == "done":
        lines = " ".join(job.get("report") or [])
        names = ", ".join(o["name"] for o in job.get("outputs", []))
        if job.get("tool") in TOOL_NAMES:
            return {"etat": "termine", "message": ("Terminé : " + names + " (enregistré dans " + str(AUDIO_SEP_SAVED) + "). " + lines + " " + (job.get("note") or "")).strip()}
        return {"etat": "termine", "message": "Séparation terminée : " + names + ". Ouvre 🎚 Studio audio pour écouter et sauvegarder (résultat temporaire)."}
    if job["state"] == "cancelled":
        return {"etat": "annule", "message": "Traitement arrêté."}
    return {"etat": "echec", "message": job.get("error") or "Le traitement a échoué."}


def queue_cancel(ctx):
    return audio_cancel()


# --------------------------------------------------------------------------------------------- contrat Jarvis
def init(ctx):
    """Au démarrage de Jarvis (pas au rechargement à chaud) : efface le temporaire d'une session précédente."""
    _CTX[0] = ctx
    try:
        if Path(AUDIO_SEP_TEMP).is_dir():
            try:
                same_session = _audio_marker().read_text(encoding="utf-8").strip() == str(os.getpid())
            except OSError:
                same_session = False
            if not same_session:
                _audio_wipe_temp()
    except OSError:
        pass


def shutdown(ctx):
    """À la fermeture de Jarvis : arrête une séparation en cours et efface tout le temporaire."""
    for process in list(_PROCS):
        try:
            process.kill()
        except OSError:
            pass
    time.sleep(0.2)
    _audio_wipe_temp()


def busy():
    return bool(_audio_sep_busy())


def jobs():
    """V1.5.2 : traitements en cours (séparation voix / instruments, outils), pour le bandeau « Tâches en cours » de Jarvis."""
    out = []
    try:
        with _AUDIO_LOCK:
            rows = [(j["id"], str(j.get("original") or ""), j.get("tool") or "separation", float(j.get("progress") or 0.0), str(j.get("note") or ""))
                    for j in _AUDIO_JOBS.values() if j["state"] in ("queued", "running")]
        for jid, original, tool, progress, note in rows[:4]:
            label = "séparation voix / instruments" if tool == "separation" else str(tool)[:40]
            detail = "%s — %d %%" % (original[-50:], int(round(max(0.0, min(1.0, progress)) * 100)))
            out.append({"id": str(jid), "titre": "🎚 Studio audio : " + label, "detail": detail + (" — " + note[:80] if note else ""),
                        "stop": "/api/mod/studio_audio/cancel", "stop_body": {}})
    except Exception:
        return out
    return out


def emergency_stop():
    """Arrêt d'urgence de Jarvis : tue la séparation en cours, sans relancer de moteur de secours."""
    try:
        procs = list(_PROCS)
        if not procs and not busy():
            return []
        audio_cancel()
        _ABORT[0] = True                       # même sans tâche inscrite : plus aucun moteur de secours
        for process in procs:
            try:
                process.kill()
            except OSError:
                pass
        return ["Studio audio : traitement en cours (séparation, transcription ou nettoyage)"]
    except Exception:
        return []


def handle(method, sub, query, body, ctx):
    _CTX[0] = ctx
    if method == "GET" and sub == "/status":
        return 200, audio_sep_status(), None
    if method == "GET" and sub == "/jobs":
        return 200, {"jobs": audio_sep_jobs(), "legacy": audio_sep_legacy()}, None
    if method == "GET" and sub == "/saved":
        return 200, {"saved": audio_sep_saved(), "folder": str(AUDIO_SEP_SAVED)}, None
    if method == "GET" and sub == "/savedfile":
        target = audio_sep_saved_file((query.get("name") or [""])[0])
        if target is None:
            return 404, {"error": "Fichier introuvable."}, None
        return 200, target.read_bytes(), AUDIO_MIME.get(target.suffix.lower(), "application/octet-stream")
    if method == "POST" and sub == "/save":
        try:
            data = json.loads(body.decode("utf-8")) if body else {}
            saved = audio_sep_save(str(data.get("job", "")), str(data.get("name", "")))
        except (ValueError, UnicodeDecodeError, AttributeError) as exc:
            text = str(exc)
            return (404 if "n'existe plus" in text else 400), {"error": text if isinstance(exc, ValueError) and text else "Corps JSON invalide."}, None
        return 200, {"ok": True, "name": saved, "folder": str(AUDIO_SEP_SAVED)}, None
    if method == "GET" and sub == "/job":
        job = audio_sep_job((query.get("id") or [""])[0])
        return (200, job, None) if job else (404, {"error": "Tâche introuvable."}, None)
    if method == "GET" and sub == "/file":
        target = audio_sep_file((query.get("job") or [""])[0], (query.get("name") or [""])[0])
        if target is None:
            return 404, {"error": "Fichier introuvable."}, None
        return 200, target.read_bytes(), AUDIO_MIME.get(target.suffix.lower(), "application/octet-stream")
    if method == "POST" and sub == "/cancel":
        return 200, {"ok": True, "stopped": audio_cancel()}, None
    if method == "POST" and sub == "/engine":
        try:
            data = json.loads(body.decode("utf-8")) if body else {}
            if isinstance(data, dict) and data.get("retest"):
                return 200, {"ok": True, "retest": audio_sep_retest_gpu(), "mode": audio_sep_mode()}, None
            return 200, {"ok": True, "mode": audio_sep_set_mode(data.get("mode") if isinstance(data, dict) else "")}, None
        except (ValueError, UnicodeDecodeError) as exc:
            return 400, {"error": str(exc) or "Corps JSON invalide."}, None
        except OSError as exc:
            return 500, {"error": "Réglage non enregistré : " + str(exc)}, None
    if method == "POST" and sub == "/transcribe-voice":
        try:
            data = json.loads(body.decode("utf-8")) if body else {}
            if not isinstance(data, dict):
                raise ToolError("Corps JSON invalide.")
            return 200, {"ok": True, "job": audio_transcribe_voice(str(data.get("job", "")), str(data.get("name", "")), str(data.get("language") or "auto"))}, None
        except ToolBusy as exc:
            return 409, {"error": str(exc)}, None
        except (ValueError, UnicodeDecodeError) as exc:
            return 400, {"error": str(exc) or "Requête invalide."}, None
    if method == "POST" and sub in ("/transcribe", "/clean"):
        tool = "transcription" if sub == "/transcribe" else "nettoyage"
        ctype = str(getattr(ctx, "content_type", "") or "")
        try:
            if ctype.lower().startswith("multipart/"):
                if len(body) > MAX_UPLOAD_BYTES + 65536:
                    return 413, {"error": "Le fichier dépasse 150 Mo (pour un fichier plus gros, indique son chemin sur ce PC)."}, None
                name, payload = _parse_upload(ctype, body)
                params = parse_tool_params(tool, lambda k, d=None: (query.get(k) or [d])[0])
                return 200, {"ok": True, "job": audio_tool_upload(tool, name, payload, params)}, None
            data = json.loads(body.decode("utf-8")) if body else {}
            if not isinstance(data, dict):
                raise ToolError("Corps JSON invalide.")
            path = Path(str(data.get("path") or "").strip().strip('"'))
            if not path.is_absolute():
                raise ToolError("Indique le chemin complet du fichier (par exemple D:\\Videos\\reunion.mp4).")
            params = parse_tool_params(tool, lambda k, d=None: data.get(k, d))
            return 200, {"ok": True, "job": audio_tool_start(tool, path.name, path, params)}, None
        except ToolBusy as exc:
            return 409, {"error": str(exc)}, None
        except (ValueError, UnicodeDecodeError) as exc:
            return 400, {"error": str(exc) or "Requête invalide."}, None
    if method == "POST" and sub == "/separate":
        if len(body) > MAX_UPLOAD_BYTES + 65536:
            return 413, {"error": "Le fichier dépasse 150 Mo."}, None
        try:
            name, payload = _parse_upload(getattr(ctx, "content_type", ""), body)
            return 200, {"ok": True, "job": audio_sep_start(name, payload)}, None
        except ValueError as exc:
            return 400, {"error": str(exc)}, None
    return 404, {"error": "Introuvable."}, None


def installs():
    """V8.81 : ce qui est installé pour ce module."""
    rows = []
    if AUDIO_SEP_EXE.is_file() or AUDIO_SEP_EXE_GPU.is_file():
        rows.append(("ok", "moteur de séparation installé (" + ("carte graphique" if AUDIO_SEP_EXE_GPU.is_file() else "processeur") + ")."))
    else:
        rows.append(("probleme", "moteur de séparation absent : install.ps1 -Audio."))
    if (AUDIO_SEP_MODELS / AUDIO_SEP_MODEL).is_file():
        rows.append(("ok", "modèle de séparation " + AUDIO_SEP_MODEL + " présent."))
    else:
        rows.append(("attention", "modèle de séparation " + AUDIO_SEP_MODEL + " absent : il se télécharge à la première séparation (ou install.ps1 -Audio)."))
    return rows


def self_test():
    """Sans moteur ni réseau : la logique doit être saine."""
    assert _AUDIO_PREFIX.sub("", "20261101_120000_abcdef_song_(Vocals)_m.wav") == "song_(Vocals)_m.wav"
    assert audio_sep_saved_file("../x.wav") is None and audio_sep_saved_file("a.exe") is None
    assert _audio_kind("song_(Vocals)_x.wav") == "voix" and _audio_kind("song_(Instrumental).wav") == "instrumental" and _audio_kind("x.wav") == "autre"
    gpu, cpu = _audio_sep_command("in.mp3", "out", "gpu"), _audio_sep_command("in.mp3", "out", "cpu")
    assert "--use_directml" in gpu and "--use_directml" not in cpu, "DirectML seulement pour le moteur carte graphique"
    assert _AUDIO_JOB_ID.match("20261101_120000_abcdef") and not _AUDIO_JOB_ID.match("../../etc")
    boundary = "xyz"
    sample = ("--xyz\r\nContent-Disposition: form-data; name=\"file\"; filename=\"a.mp3\"\r\nContent-Type: audio/mpeg\r\n\r\nDATA\r\n--xyz--\r\n").encode()
    assert _parse_upload("multipart/form-data; boundary=" + boundary, sample) == ("a.mp3", b"DATA"), "lecture de l'envoi"
    assert _audio_kind("a.txt") == "texte" and _audio_kind("a.srt") == "sous-titres" and _audio_kind("x_nettoyee.wav") == "voix nettoyée"
    assert audio_sep_saved_file("../x.txt") is None and audio_sep_saved_file("a.srt") is None   # un nom valide mais absent n'existe pas : jamais d'exception
    segs = [{"start": 0.0, "end": 3.0, "text": "Bonjour à tous."}, {"start": 3.2, "end": 20.0, "text": " ".join(["mot"] * 60)}]
    cues = split_cues(segs)
    assert len(cues) >= 3 and all(b > a for a, b, _ in cues) and all(cues[i][1] <= cues[i + 1][0] + 1e-9 for i in range(len(cues) - 1)), "sous-titres ordonnés"
    assert check_srt(format_srt(cues), len(cues))[0] and not check_srt(format_srt(cues), len(cues) + 1)[0]
    assert _srt_time(3723.5) == "01:02:03,500" and fmt_clock(75) == "1:15" and fmt_clock(3725) == "1:02:05"
    assert format_txt(segs, gap=0.1).count("\n\n") == 1 and format_txt(segs, gap=5).count("\n\n") == 0
    assert parse_tool_params("nettoyage", lambda k, d=None: d)["level"] == "normal" and parse_tool_params("transcription", lambda k, d=None: d)["language"] == "auto"
    for tool, key, value in (("transcription", "language", "klingon"), ("nettoyage", "level", "extreme"), ("nettoyage", "format", "exe")):
        try:
            parse_tool_params(tool, lambda k, d=None, key=key, value=value: value if k == key else d)
        except ToolError:
            continue
        raise AssertionError("réglage invalide accepté : " + value)
    assert _R_TRANS[0].match(_fold_chat("Transcris la réunion du lundi")) and _R_CLEAN[0].match(_fold_chat("Nettoie la voix de mon enregistrement"))
    assert _R_SEP[0].match(_fold_chat("Sépare la voix et la musique de la chanson démo")) and not _R_TRANS[0].match(_fold_chat("ouvre la réunion"))
    for bad in (b"pas multipart",):
        try:
            _parse_upload("text/plain", bad)
        except ValueError:
            continue
        raise AssertionError("doit refuser un envoi invalide")


# --------------------------------------------------------------------------------------------- page
def body_html():
    return r"""
<p class="modal-intro">Outil indépendant de la discussion. Tout se passe sur ce PC (rien n'est envoyé sur Internet, sauf le téléchargement unique du modèle de séparation). Ton fichier d'origine n'est jamais modifié. Trois outils : séparer la voix et l'instrumental d'une chanson, transcrire un fichier en texte et sous-titres, nettoyer une voix bruitée. Un seul traitement à la fois. Tu peux aussi les demander par le chat : « Transcris la réunion », « Nettoie la voix de mon enregistrement ».</p>
  <section class="panel-card">
   <h3>🎚 Séparer des chansons <span class="tiny-note">(voix seule + instrumental)</span></h3>
   <div id="audioEngine" class="panel-status">Vérification du moteur…</div>
   <div class="field"><label for="audioMode">Moteur de calcul</label><select id="audioMode"><option value="auto">Automatique : carte graphique, puis processeur si la voix reste mêlée à la musique</option><option value="cpu">Processeur seul (plus lent, plus sûr)</option><option value="gpu">Carte graphique seule (rapide)</option></select></div>
   <div id="audioGpuKo" class="field hidden"><span class="tiny-note">La carte graphique a raté la dernière séparation (voix mêlée à la musique) : en mode automatique, Jarvis passe donc directement au processeur.</span> <button id="audioGpuRetest" class="iconbtn" type="button">Réessayer la carte graphique</button></div>
   <div class="field"><label for="audioFile">Chansons (MP3, WAV, FLAC, OGG, M4A — 150 Mo maximum chacune ; plusieurs fichiers = lot, traités l'un après l'autre)</label><input id="audioFile" type="file" accept=".mp3,.wav,.flac,.ogg,.m4a,audio/*" multiple></div>
   <button id="audioStart" class="primary-small" type="button" disabled>🎚 Séparer voix et instrumental</button>
  </section>
  <section class="panel-card" style="margin-top:10px">
   <h3>📝 Transcrire un fichier <span class="tiny-note">(texte + sous-titres .srt)</span></h3>
   <div class="field"><label for="audioTrFile">Son ou vidéo (MP3, WAV, FLAC, OGG, M4A, MP4, MKV, MOV, WEBM, AVI — 150 Mo maximum)</label><input id="audioTrFile" type="file" accept=".mp3,.wav,.flac,.ogg,.m4a,.aac,.opus,.mp4,.mkv,.mov,.webm,.avi,audio/*,video/*"></div>
   <div class="field"><label for="audioTrPath">… ou chemin complet d'un fichier sur ce PC <span class="tiny-note">(pour les fichiers de plus de 150 Mo)</span></label><input id="audioTrPath" type="text" placeholder="D:\Videos\reunion.mp4"></div>
   <div class="field"><label for="audioTrLang">Langue parlée</label><select id="audioTrLang"><option value="auto" selected>Détection automatique</option><option value="fr">Français</option><option value="en">Anglais</option><option value="es">Espagnol</option><option value="de">Allemand</option><option value="it">Italien</option><option value="pt">Portugais</option><option value="nl">Néerlandais</option></select></div>
   <div class="field"><label><input id="audioTrMusic" type="checkbox"> Chanson ou parole sur de la musique <span class="tiny-note">(écoute tout le morceau sans détection de parole : plus complet, avec parfois quelques erreurs)</span></label></div>
   <button id="audioTrStart" class="primary-small" type="button">📝 Transcrire</button>
   <div class="tiny-note" style="margin-top:6px">Utilise le même modèle vocal que la dictée (la première fois, il se charge : compte une minute). Les mots de ton 🎙 carnet de mots aident la reconnaissance et corrigent les erreurs habituelles. Le texte n'est pas parfait : relis-le avant de t'en servir.</div>
  </section>
  <section class="panel-card" style="margin-top:10px">
   <h3>🧼 Nettoyer une voix <span class="tiny-note">(bruit de fond, souffle, ronflement)</span></h3>
   <div class="field"><label for="audioClFile">Son ou vidéo (même formats, 150 Mo maximum ; d'une vidéo, seule la voix nettoyée est rendue)</label><input id="audioClFile" type="file" accept=".mp3,.wav,.flac,.ogg,.m4a,.aac,.opus,.mp4,.mkv,.mov,.webm,.avi,audio/*,video/*"></div>
   <div class="field"><label for="audioClPath">… ou chemin complet d'un fichier sur ce PC</label><input id="audioClPath" type="text" placeholder="D:\Enregistrements\interview.wav"></div>
   <div class="field"><label for="audioClLevel">Réduction du bruit</label><select id="audioClLevel"><option value="leger">Légère (8 dB)</option><option value="normal" selected>Normale (14 dB)</option><option value="fort">Forte (22 dB)</option></select></div>
   <div class="field"><label for="audioClFmt">Format du fichier rendu</label><select id="audioClFmt"><option value="wav">WAV (sans perte)</option><option value="mp3">MP3</option></select></div>
   <div class="field"><label><input id="audioClNorm" type="checkbox"> Uniformiser le volume à −16 LUFS (norme des podcasts)</label></div>
   <button id="audioClStart" class="primary-small" type="button">🧼 Nettoyer la voix</button>
   <div class="tiny-note" style="margin-top:6px">Jarvis mesure le bruit de fond de ton fichier, le réduit, puis relit le résultat : durée et bruit mesuré avant / après. Une réduction forte peut rendre la voix un peu métallique : commence par « normale ».</div>
  </section>
  <section class="panel-card" style="margin-top:10px">
   <h3>Résultat du traitement</h3>
   <div id="audioStatus" class="panel-status"></div>
   <button id="audioCancel" class="primary-small danger hidden" type="button">⏹ Arrêter</button>
   <div id="audioResult"></div>
  </section>
  <hr class="modal-divider">
  <section class="panel-card">
   <h3>Derniers traitements <span class="tiny-note">(3 gardés, le plus récent en haut)</span></h3>
   <div id="audioHistory" class="voice-list"><div class="tiny-note">Chargement…</div></div>
  </section>
  <section class="panel-card" style="margin-top:10px"><details id="audioSavedBox"><summary style="cursor:pointer"><strong>Fichiers sauvegardés</strong> <span id="audioSavedDir" class="tiny-note"></span></summary><div id="audioSaved" class="voice-list"><div class="tiny-note">Aucun fichier sauvegardé.</div></div></details></section>
  <section class="panel-card" id="audioLegacyCard" style="margin-top:10px;display:none"><details id="audioLegacyBox"><summary style="cursor:pointer"><strong>Anciennes séparations</strong> <span class="tiny-note">(avant la version temporaire ; jamais effacées par Jarvis)</span></summary><div id="audioLegacy" class="voice-list"></div></details></section>
  <p class="tiny-note" style="margin:13px 2px 0">Les résultats sont temporaires : Jarvis garde les 3 derniers traitements et efface tout à sa fermeture (sauf ceux demandés par le chat, sauvegardés d'office). « Sauvegarder » copie un fichier dans le dossier de données de Jarvis, sous AudioSeparation\sauvegardes ; « Télécharger » l'envoie seulement dans le dossier Téléchargements du navigateur. Une séparation dure de quelques dizaines de secondes à quelques minutes selon la chanson et le processeur. Elle n'est jamais parfaite : un peu de voix peut rester dans l'instrumental.</p>
"""


def script_js():
    return r"""
(function(){
const BASE='/api/mod/studio_audio';
const el=(tag,cls,text)=>{const e=document.createElement(tag);if(cls)e.className=cls;if(text!==undefined)e.textContent=text;return e};
const activeAudioUrls=[];window.addEventListener('beforeunload',()=>activeAudioUrls.forEach(url=>URL.revokeObjectURL(url)));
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
let audioTimer=null,audioBusyId=null;
function audioKind(k){return k==='voix'?'Voix seule':k==='instrumental'?'Instrumental':k==='voix nettoyée'?'Voix nettoyée':k==='texte'?'Texte de la transcription':k==='sous-titres'?'Sous-titres (.srt)':'Fichier audio'}
const AUDIO_TOOL_NAMES={separation:'Séparation',transcription:'Transcription',nettoyage:'Nettoyage de la voix'};
function audioMb(n){return (n/1048576).toFixed(1)+' Mo'}
function audioEta(s){return s<45?'moins d’une minute':s<3600?'environ '+Math.max(1,Math.round(s/60))+' min':'plus d’une heure'}
function audioDuration(s){s=Math.round(s||0);return s>=60?Math.floor(s/60)+' min '+(s%60)+' s':s+' s'}
async function audioBlobFrom(url){const r=await fetch(url);if(!r.ok){let d={};try{d=await r.json()}catch(e){}throw new Error(d.error||'Fichier introuvable')}return await r.blob()}
async function audioPostJson(path,obj){const r=await fetch(BASE+path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(obj)});let d={};try{d=await r.json()}catch(e){}if(!r.ok)throw new Error(d.error||'Échec');return d}
function audioRow(title,name,bytes,getBlob,saveFn,savedName){
 const isText=/\.(txt|srt)$/i.test(name);
 const row=el('div','voice-item');const t=el('div','voice-title');t.append(el('strong','',title));row.append(t);row.append(el('div','voice-meta',name+' · '+audioMb(bytes)));
 const player=el('audio','modal-audio hidden');player.controls=true;const pre=el('pre','panel-status hidden');pre.style.cssText='white-space:pre-wrap;max-height:240px;overflow:auto;margin:6px 0';const status=el('div','panel-status');const actions=el('div','voice-actions');
 const play=el('button','iconbtn',isText?'👁 Lire':'▶ Écouter');play.type='button';const dl=el('button','iconbtn','⬇ Télécharger');dl.type='button';
 const loadAndPlay=async()=>{try{status.textContent='Chargement…';const blob=await getBlob();if(isText){const txt=await blob.text();pre.textContent=txt.length>6000?txt.slice(0,6000)+'\n… (suite dans le fichier)':txt;pre.classList.remove('hidden');status.textContent='';return}const url=URL.createObjectURL(blob);activeAudioUrls.push(url);player.src=url;player.classList.remove('hidden');await player.play().catch(()=>{});status.textContent=''}catch(e){status.textContent='Erreur : '+e.message}};
 if(isText)play.addEventListener('click',loadAndPlay);else playToggle(play,player,loadAndPlay);
 dl.addEventListener('click',async()=>{try{const blob=await getBlob();const url=URL.createObjectURL(blob);const a=document.createElement('a');a.href=url;a.download=name;document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),4000)}catch(e){status.textContent='Erreur : '+e.message}});
 actions.append(play,dl);
 if(saveFn){const sv=el('button','iconbtn',savedName?'✓ Sauvegardé':'💾 Sauvegarder');sv.type='button';sv.disabled=!!savedName;
  sv.addEventListener('click',async()=>{sv.disabled=true;try{const d=await saveFn();sv.textContent='✓ Sauvegardé';status.textContent='Copié dans les sauvegardes sous le nom : '+d.name;audioSavedRefresh()}catch(e){sv.disabled=false;status.textContent='Erreur : '+e.message}});actions.append(sv)}
 row.append(actions,player,pre,status);return row}
function audioRenderOutputs(job,box){box.replaceChildren();(job.outputs||[]).forEach(o=>{const row=audioRow(audioKind(o.kind),o.name,o.bytes,()=>audioBlobFrom(BASE+'/file?job='+encodeURIComponent(job.id)+'&name='+encodeURIComponent(o.name)),async()=>{const d=await audioPostJson('/save',{job:job.id,name:o.name});o.saved=d.name;return d},o.saved);
 if(o.kind==='voix'&&(job.tool||'separation')==='separation'){const acts=row.querySelector('.voice-actions');if(acts){const tb=el('button','iconbtn','📝 Transcrire les paroles');tb.type='button';tb.addEventListener('click',()=>audioVoiceTranscribe(job.id,o.name));acts.append(tb)}}
 box.append(row)})}
async function audioVoiceTranscribe(jobId,name){const st=document.getElementById('audioStatus');document.getElementById('audioResult').replaceChildren();st.classList.remove('error');st.textContent='Envoi…';audioSetBusy(true);
 try{const d=await audioPostJson('/transcribe-voice',{job:jobId,name:name,language:'auto'});const j=await audioWatch(d.job,'Paroles · ');audioAppendResult(j);audioHistory()}
 catch(e){st.textContent='Erreur : '+e.message;st.classList.add('error');audioSetBusy(false)}}
async function audioRefresh(){try{const r=await fetch(BASE+'/status');const d=await r.json();const box=document.getElementById('audioEngine');const start=document.getElementById('audioStart');if(!d.installed){box.textContent='Moteur de séparation non installé. Lance install.ps1 -Audio (fourni avec cette version), puis rouvre cette fenêtre.';box.classList.add('error');start.disabled=true}else{box.textContent='Moteur prêt (modèle '+d.model+') · '+(d.gpu_installed?'carte graphique installée (le processeur sert de secours)':'processeur seul — lance install.ps1 -Audio pour activer la carte graphique')+'. Le modèle est téléchargé à la première séparation (Internet nécessaire une seule fois).';box.classList.remove('error');start.disabled=!!d.busy;audioToolsBusy(!!d.busy);if(d.busy&&d.current&&!audioTimer)audioWatch(d.current)}document.getElementById('audioSavedDir').textContent=d.saved_dir?'· dossier : '+d.saved_dir:'';const md=document.getElementById('audioMode');if(md&&d.mode&&document.activeElement!==md)md.value=d.mode;const gk=document.getElementById('audioGpuKo');if(gk)gk.classList.toggle('hidden',!(d.gpu_ko&&d.mode==='auto'))}catch(e){const box=document.getElementById('audioEngine');box.textContent='Erreur : '+e.message;box.classList.add('error')}audioHistory()}
function audioHistoryItem(j){const item=el('div','voice-item');const t=el('div','voice-title');t.append(el('strong','',(AUDIO_TOOL_NAMES[j.tool||'separation']||'')+' · '+(j.original||j.id)));item.append(t);item.append(el('div','voice-meta',(j.date||'')+' · '+audioDuration(j.elapsed_s)+(j.accel?' · '+j.accel:'')));const box=el('div');const toggle=el('button','iconbtn','Afficher les fichiers');toggle.type='button';toggle.setAttribute('aria-expanded','false');
 toggle.addEventListener('click',()=>{if(box.childElementCount){box.replaceChildren();toggle.textContent='Afficher les fichiers';toggle.setAttribute('aria-expanded','false')}else{audioRenderOutputs(j,box);toggle.textContent='Masquer les fichiers';toggle.setAttribute('aria-expanded','true')}});item.append(toggle,box);return item}
async function audioHistory(){const list=document.getElementById('audioHistory');try{const r=await fetch(BASE+'/jobs');const d=await r.json();list.replaceChildren();const jobs=(d.jobs||[]).filter(j=>j.state==='done');if(!jobs.length){list.append(el('div','tiny-note','Aucune séparation pour le moment.'))}else jobs.forEach(j=>list.append(audioHistoryItem(j)));
 const legacy=(d.legacy||[]).filter(j=>j.state==='done');const card=document.getElementById('audioLegacyCard');const lbox=document.getElementById('audioLegacy');lbox.replaceChildren();card.style.display=legacy.length?'':'none';legacy.forEach(j=>lbox.append(audioHistoryItem(j)))}catch(e){list.replaceChildren(el('div','tiny-note','Historique indisponible : '+e.message))}}
async function audioSavedRefresh(){const box=document.getElementById('audioSaved');try{const r=await fetch(BASE+'/saved');const d=await r.json();box.replaceChildren();if(!(d.saved||[]).length){box.append(el('div','tiny-note','Aucun fichier sauvegardé.'));return}d.saved.forEach(f=>box.append(audioRow(audioKind(f.kind),f.name,f.bytes,()=>audioBlobFrom(BASE+'/savedfile?name='+encodeURIComponent(f.name)),null,null)))}catch(e){box.replaceChildren(el('div','tiny-note','Liste indisponible : '+e.message))}}
function audioToolsBusy(b){['audioTrStart','audioClStart'].forEach(id=>{const e=document.getElementById(id);if(e)e.disabled=b})}
function audioSetBusy(b){const sp=document.getElementById('audioStart');if(sp)sp.disabled=b;audioToolsBusy(b);const c=document.getElementById('audioCancel');if(c){c.classList.toggle('hidden',!b);c.disabled=false}}
function audioAppendResult(j){const box=document.getElementById('audioResult');const grp=el('div');grp.style.marginTop='8px';grp.append(el('div','voice-meta',(AUDIO_TOOL_NAMES[j.tool||'separation']||'Traitement')+' · '+(j.original||'')));
 if(j.state==='done'){const sub=el('div');audioRenderOutputs(j,sub);grp.append(sub);(j.report||[]).forEach(line=>{const d=el('div','tiny-note',line);if(line.startsWith('⚠'))d.style.color='var(--danger,#c0392b)';grp.append(d)});if(j.note)grp.append(el('div','tiny-note',j.note))}
 else grp.append(el('div','panel-status error',j.state==='cancelled'?'Arrêté sur ta demande.':'Échec : '+(j.error||'erreur inconnue')));box.append(grp)}
function audioWatch(jobId,prefix){audioBusyId=jobId;audioSetBusy(true);clearInterval(audioTimer);
 return new Promise(resolve=>{const st=document.getElementById('audioStatus');
  const finish=j=>{clearInterval(audioTimer);audioTimer=null;audioBusyId=null;audioSetBusy(false);resolve(j)};
  const tick=async()=>{try{const r=await fetch(BASE+'/job?id='+encodeURIComponent(jobId));const j=await r.json();if(!r.ok)throw new Error(j.error||'Suivi impossible');
   const tool=j.tool||'separation';
   if(j.state==='running'||j.state==='queued'){st.textContent=(prefix||'')+(AUDIO_TOOL_NAMES[tool]||'Traitement')+' en cours… '+audioDuration(j.elapsed_s)+(j.progress>0?' · '+Math.round(j.progress*100)+' %':'')+(j.remaining_s!=null?' · il reste '+audioEta(j.remaining_s):'')+(j.step?' · '+j.step:'')+(tool==='separation'&&j.elapsed_s<20?' (au premier lancement, le modèle est d’abord téléchargé)':'');st.classList.remove('error');return}
   if(j.state==='done'){st.textContent=(prefix||'')+'Terminé en '+audioDuration(j.elapsed_s)+(j.accel?' · calcul sur : '+j.accel:'')+'. Résultat temporaire : clique sur « Sauvegarder » pour le garder (effacé après 3 traitements ou à la fermeture de Jarvis).'+(j.note&&tool==='separation'?'\n'+j.note:'');st.classList.remove('error')}
   else{st.textContent=(prefix||'')+(j.state==='cancelled'?'Arrêté sur ta demande.':'Échec : '+(j.error||'erreur inconnue'));st.classList.toggle('error',j.state!=='cancelled')}
   finish(j)}catch(e){document.getElementById('audioStatus').textContent='Suivi interrompu : '+e.message;document.getElementById('audioStatus').classList.add('error');finish({state:'error',error:e.message,tool:'separation',original:''})}};
  tick();audioTimer=setInterval(tick,1500)})}
async function audioUpload(path,file,query){const fd=new FormData();fd.append('file',file,file.name);const r=await fetch(BASE+path+(query?'?'+new URLSearchParams(query):''),{method:'POST',body:fd});let d={};try{d=await r.json()}catch(e){}if(!r.ok)throw new Error(d.error||'Envoi refusé');return d}
document.getElementById('audioStart').addEventListener('click',async()=>{const input=document.getElementById('audioFile');const st=document.getElementById('audioStatus');
 if(!input.files||!input.files.length){st.textContent='Choisis d’abord une chanson.';st.classList.add('error');return}
 const files=Array.from(input.files);const big=files.find(f=>f.size>150*1024*1024);if(big){st.textContent='« '+big.name+' » dépasse 150 Mo.';st.classList.add('error');return}
 document.getElementById('audioResult').replaceChildren();st.classList.remove('error');audioSetBusy(true);let ok=0,bad=0;
 for(let i=0;i<files.length;i++){const prefix=files.length>1?'('+(i+1)+'/'+files.length+') '+files[i].name+' — ':'';
  try{st.textContent=prefix+'Envoi du fichier…';const d=await audioUpload('/separate',files[i]);const j=await audioWatch(d.job,prefix);audioAppendResult(j);if(j.state==='done')ok++;else{bad++;if(j.state==='cancelled')break}}
  catch(e){bad++;audioAppendResult({state:'error',error:e.message,tool:'separation',original:files[i].name});st.classList.add('error')}}
 audioSetBusy(false);audioHistory();if(files.length>1){st.textContent='Lot terminé : '+ok+' réussie(s)'+(bad?', '+bad+' en échec ou arrêtée(s)':'')+'.';st.classList.toggle('error',bad>0)}});
async function audioToolRun(tool){const tr=tool==='transcription';const st=document.getElementById('audioStatus');
 const file=document.getElementById(tr?'audioTrFile':'audioClFile').files[0];const path=document.getElementById(tr?'audioTrPath':'audioClPath').value.trim().replace(/^"|"$/g,'');
 if(!file&&!path){st.textContent='Choisis un fichier, ou indique son chemin complet.';st.classList.add('error');return}
 const q=tr?{language:document.getElementById('audioTrLang').value,musique:document.getElementById('audioTrMusic').checked?'1':'0'}:{level:document.getElementById('audioClLevel').value,format:document.getElementById('audioClFmt').value,normalize:document.getElementById('audioClNorm').checked?'1':'0'};
 document.getElementById('audioResult').replaceChildren();st.classList.remove('error');st.textContent='Envoi…';audioSetBusy(true);
 try{let d;if(file){if(file.size>150*1024*1024)throw new Error('Ce fichier dépasse 150 Mo : indique plutôt son chemin complet.');d=await audioUpload(tr?'/transcribe':'/clean',file,q)}
  else{const r=await fetch(BASE+(tr?'/transcribe':'/clean'),{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(Object.assign({path},q))});d=await r.json();if(!r.ok)throw new Error(d.error||'Refusé')}
  const j=await audioWatch(d.job,'');audioAppendResult(j);audioHistory()}
 catch(e){st.textContent='Erreur : '+e.message;st.classList.add('error');audioSetBusy(false)}}
document.getElementById('audioTrStart').addEventListener('click',()=>audioToolRun('transcription'));
document.getElementById('audioClStart').addEventListener('click',()=>audioToolRun('nettoyage'));
document.getElementById('audioGpuRetest').addEventListener('click',async()=>{const st=document.getElementById('audioStatus');try{await audioPostJson('/engine',{retest:true});st.textContent='Compris : la prochaine séparation essaiera de nouveau la carte graphique.';st.classList.remove('error');audioRefresh()}catch(e){st.textContent='Réglage non enregistré : '+e.message;st.classList.add('error')}});
document.getElementById('audioMode').addEventListener('change',async()=>{const md=document.getElementById('audioMode');try{await audioPostJson('/engine',{mode:md.value})}catch(e){const st=document.getElementById('audioStatus');st.textContent='Réglage non enregistré : '+e.message;st.classList.add('error')}});
document.getElementById('audioCancel').addEventListener('click',async()=>{const b=document.getElementById('audioCancel');b.disabled=true;document.getElementById('audioStatus').textContent='Arrêt en cours…';try{await audioPostJson('/cancel',{})}catch(e){document.getElementById('audioStatus').textContent='Arrêt impossible : '+e.message;b.disabled=false}});
document.getElementById('audioSavedBox').addEventListener('toggle',()=>{if(document.getElementById('audioSavedBox').open)audioSavedRefresh()});
window.JarvisModules=window.JarvisModules||{};
window.JarvisModules.studio_audio={onOpen:()=>audioRefresh(),onAction:a=>{try{const c=(a&&a.champs)||{};const set=(id,v)=>{const e=document.getElementById(id);if(e&&v!==undefined){if(e.type==='checkbox')e.checked=(v==='1'||v===true);else e.value=v}};
 if(c.audioTool==='transcription'){set('audioTrPath',c.audioPath);set('audioTrLang',c.audioTrLang);set('audioTrMusic',c.audioTrMusic)}
 else if(c.audioTool==='nettoyage'){set('audioClPath',c.audioPath);set('audioClLevel',c.audioClLevel);set('audioClNorm',c.audioClNorm);set('audioClFmt',c.audioClFmt)}
 else if(c.audioTool==='separation'){const st=document.getElementById('audioStatus');if(st&&c.audioPath)st.textContent='Séparation demandée pour : '+c.audioPath+' (choisis le fichier dans la liste ci-dessus pour la lancer ici).'}}catch(e){}}};
})();
"""
