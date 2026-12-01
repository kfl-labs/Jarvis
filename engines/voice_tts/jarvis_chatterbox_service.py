"""Service Chatterbox multilingue pour Jarvis (V8.79) : voix clonée à usage COMMERCIAL possible (licence MIT, voir README).

Même interface que le service XTTS (jarvis_tts_service.py), sur le port 8768 :
- GET  /api/status      état (loading / ready / error), appareil réellement utilisé, profils de voix
- POST /api/synthesize  {text, voice_id, speed, language, exaggeration, cfg_weight, temperature} -> audio WAV

Ce que ce moteur fait autrement que XTTS :
- une SEULE référence vocale est utilisée par Chatterbox : les extraits du profil sont mis bout à bout (≈ 12 s, 24 s au plus) ;
- le texte est coupé en phrases d'au plus 250 caractères (le modèle est fait pour ≈ 300 caractères) puis recollé avec de courtes pauses ;
- la vitesse n'existe pas dans le modèle : elle est appliquée APRÈS la synthèse (étirement du temps, hauteur conservée) ;
- « exaggeration » (émotion), « cfg_weight » (rythme / fidélité à la référence) et « temperature » (variabilité) sont ceux du modèle ;
- chaque audio porte le filigrane inaudible PerTh de Resemble AI (posé par le modèle lui-même, on ne le retire pas).
Carte NVIDIA si l'environnement Python la gère, sinon processeur ; sur carte graphique le service s'arrête seul après
JARVIS_TTS_IDLE_SECONDS (180 par défaut, 0 = jamais) pour rendre toute la mémoire.
`python jarvis_chatterbox_service.py --check` charge le modèle une fois (le télécharge si besoin) puis s'arrête : sert à l'installateur.
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from datetime import datetime
import io
import json
import os
import re
import sys
import threading
import time
import traceback
import wave

HOST = "127.0.0.1"
PORT = int(os.environ.get("JARVIS_CHATTERBOX_PORT", "8768") or 8768)
BASE_DIR = Path(os.environ.get("JARVIS_TTS_ROOT") or Path(__file__).resolve().parent)   # le projet transmet son dossier de données
PROFILE_ROOT = BASE_DIR / "profils_voix"
REF_DIR = BASE_DIR / "chatterbox_references"          # référence assemblée par profil (copie de travail, recréée au besoin)
AUDIO_EXTENSIONS = {".wav", ".mp3", ".flac", ".ogg", ".m4a"}
T3_MODEL = os.environ.get("JARVIS_CHATTERBOX_T3", "v3")   # « v3 » = dernière version multilingue ; « v2 » = précédente
MAX_CHARS = 250                                            # taille d'un morceau de texte envoyé au modèle
GAP_SENTENCE = 0.18                                        # secondes de silence entre deux morceaux d'un même paragraphe
GAP_PARAGRAPH = 0.45
REF_TARGET_SECONDS = 12.0
REF_MAX_SECONDS = 24.0
LANGUAGES = {"ar": "arabe", "da": "danois", "de": "allemand", "el": "grec", "en": "anglais", "es": "espagnol", "fi": "finnois", "fr": "français",
             "he": "hébreu", "hi": "hindi", "it": "italien", "ja": "japonais", "ko": "coréen", "ms": "malais", "nl": "néerlandais",
             "no": "norvégien", "pl": "polonais", "pt": "portugais", "ru": "russe", "sv": "suédois", "sw": "swahili", "tr": "turc", "zh": "chinois"}
EXAG_MIN, EXAG_MAX, EXAG_DEFAULT = 0.25, 2.0, 0.5
CFG_MIN, CFG_MAX, CFG_DEFAULT = 0.0, 1.0, 0.5
TEMP_MIN, TEMP_MAX, TEMP_DEFAULT = 0.05, 5.0, 0.8
SPEED_MIN, SPEED_MAX = 0.5, 2.0

state_lock = threading.Lock()
synthesis_lock = threading.Lock()
model = None
state = "loading"
error_message = ""
device_used = "cpu"
device_name = ""
device_note = ""
model_version = ""
last_seconds = None
last_activity = time.monotonic()
IDLE_SECONDS = int(os.environ.get("JARVIS_TTS_IDLE_SECONDS", "180") or 0)
server_ref = None
_prepared = [None]            # clé de la référence dont les « conditionnements » sont déjà calculés dans le modèle
_ref_cache = {}


def set_state(new_state, error=""):
    global state, error_message
    with state_lock:
        state = new_state
        error_message = error


def get_state():
    with state_lock:
        return state, error_message


def json_bytes(data):
    return json.dumps(data, ensure_ascii=False).encode("utf-8")


# ------------------------------------------------------------------------------------------------ réglages reçus
def _number(value, lo, hi, default, label):
    """Nombre entre lo et hi ; absent = valeur par défaut ; ValueError (message français) sinon."""
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        raise ValueError(f"{label} invalide.")
    try:
        number = float(str(value).replace(",", "."))
    except (TypeError, ValueError):
        raise ValueError(f"{label} invalide : saisis un nombre.")
    if number != number or not (lo <= number <= hi):
        raise ValueError(f"{label} : la valeur doit être comprise entre {lo} et {hi}.")
    return round(number, 2)


def parse_speed(value):
    return _number(value, SPEED_MIN, SPEED_MAX, 1.0, "La vitesse")


def parse_params(data):
    """(langue, expressivité, rythme, variabilité) ; ValueError si l'un est hors limites."""
    language = str(data.get("language") or "fr").strip().lower()
    if language not in LANGUAGES:
        raise ValueError("Langue non gérée par Chatterbox : " + language[:12])
    return (language,
            _number(data.get("exaggeration"), EXAG_MIN, EXAG_MAX, EXAG_DEFAULT, "L'expressivité"),
            _number(data.get("cfg_weight"), CFG_MIN, CFG_MAX, CFG_DEFAULT, "Le rythme"),
            _number(data.get("temperature"), TEMP_MIN, TEMP_MAX, TEMP_DEFAULT, "La variabilité"))


# ------------------------------------------------------------------------------------------------ profils et référence
def voice_folder(voice_id):
    if not isinstance(voice_id, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{1,80}", voice_id):
        return None
    folder = (PROFILE_ROOT / voice_id).resolve()
    root = PROFILE_ROOT.resolve()
    if folder.parent != root or not folder.is_dir() or not (folder / "profile.json").is_file():
        return None
    return folder


def profile_audio_files(folder):
    return sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in AUDIO_EXTENSIONS)


def _load_audio(path, sr):
    """Extrait audio -> tableau numpy mono à la fréquence voulue (librosa, présent avec Chatterbox). Remplaçable dans les tests."""
    import librosa
    data, _ = librosa.load(str(path), sr=sr, mono=True)
    return data


def _write_wav_bytes(samples, sr):
    import numpy as np
    pcm = (np.clip(np.asarray(samples, dtype="float32"), -1.0, 1.0) * 32767.0).astype("<i2")
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(int(sr))
        out.writeframes(pcm.tobytes())
    return buffer.getvalue()


def build_reference(voice_id, refs, sr):
    """Une seule référence pour Chatterbox : les extraits du profil bout à bout jusqu'à ≈ 12 s (24 s au plus). Retourne (chemin du wav, clé)."""
    import numpy as np
    key = (voice_id, sr, tuple((p.name, p.stat().st_size, p.stat().st_mtime_ns) for p in refs))
    if key in _ref_cache and Path(_ref_cache[key]).is_file():
        return _ref_cache[key], key
    pieces, total, gap = [], 0.0, np.zeros(int(0.2 * sr), dtype="float32")
    for path in sorted(refs, key=lambda p: -p.stat().st_size):     # les plus longs d'abord : moins de collages
        try:
            audio = np.asarray(_load_audio(path, sr), dtype="float32").reshape(-1)
        except Exception:
            continue
        if audio.size < sr // 2:                                    # moins d'une demi-seconde : inutilisable
            continue
        room = int((REF_MAX_SECONDS - total) * sr)
        if room <= 0:
            break
        audio = audio[:room]
        pieces.append(audio)
        total += audio.size / sr
        if total >= REF_TARGET_SECONDS:
            break
        pieces.append(gap)
        total += gap.size / sr
    if not pieces:
        raise ValueError("Aucun extrait de ce profil n'a pu être lu.")
    REF_DIR.mkdir(parents=True, exist_ok=True)
    target = REF_DIR / (voice_id + ".wav")
    target.write_bytes(_write_wav_bytes(np.concatenate(pieces), sr))
    _ref_cache[key] = str(target)
    return str(target), key


# ------------------------------------------------------------------------------------------------ texte
_SENT_END = re.compile(r"(?<=[.!?…][\"'»”)\]])\s+|(?<=[.!?…])\s+")
_SOFT_BREAK = re.compile(r"(?<=[,;:—–])\s+")


def _pack_words(text, limit):
    """Mots mis bout à bout sans dépasser la limite ; un mot plus long que la limite est tronçonné (dernier recours)."""
    out, current = [], ""
    for word in text.split(" "):
        while len(word) > limit:
            if current:
                out.append(current)
                current = ""
            out.append(word[:limit])
            word = word[limit:]
        if not word:
            continue
        if current and len(current) + 1 + len(word) > limit:
            out.append(current)
            current = word
        else:
            current = (current + " " + word) if current else word
    if current:
        out.append(current)
    return out


def _cut_long(piece, limit):
    """Phrase plus longue que la limite : coupée de préférence après une virgule / un point-virgule, sinon entre deux mots."""
    out, current = [], ""
    for part in _SOFT_BREAK.split(piece):
        if len(part) > limit:
            if current:
                out.append(current)
                current = ""
            out.extend(_pack_words(part, limit))
        elif current and len(current) + 1 + len(part) > limit:
            out.append(current)
            current = part
        else:
            current = (current + " " + part) if current else part
    if current:
        out.append(current)
    return out


def split_text(text, limit=MAX_CHARS):
    """Texte -> [(morceau, silence après en secondes)]. Une ligne vide ou un retour à la ligne = fin de paragraphe (pause plus longue)."""
    chunks = []
    for block in re.split(r"\n+", str(text).replace("\r", "")):
        block = " ".join(block.split())
        if not block:
            continue
        sentences = []
        for s in _SENT_END.split(block):
            s = s.strip()
            if s:
                sentences.extend([s] if len(s) <= limit else _cut_long(s, limit))
        current = ""
        paragraph = []
        for s in sentences:
            if current and len(current) + 1 + len(s) > limit:
                paragraph.append(current)
                current = s
            else:
                current = (current + " " + s) if current else s
        if current:
            paragraph.append(current)
        for index, piece in enumerate(paragraph):
            chunks.append([piece, GAP_PARAGRAPH if index == len(paragraph) - 1 else GAP_SENTENCE])
    if chunks:
        chunks[-1][1] = 0.0
    return [(c, g) for c, g in chunks]


# ------------------------------------------------------------------------------------------------ modèle
def _wanted_device():
    if os.environ.get("JARVIS_TTS_DEVICE", "auto").strip().lower() == "cpu":
        return "cpu", "processeur imposé (JARVIS_TTS_DEVICE=cpu)"
    try:
        import torch
        if torch.cuda.is_available():
            return "cuda", ""
        return "cpu", "PyTorch de cet environnement ne voit pas de carte NVIDIA (version processeur ou pilote)"
    except Exception as exc:
        return "cpu", f"PyTorch inutilisable pour la carte : {type(exc).__name__}: {exc}"


def _free_cuda():
    try:
        import torch
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:
        pass


def _cuda_trouble(exc):
    text = (type(exc).__name__ + " " + str(exc)).lower()
    return any(k in text for k in ("cuda", "out of memory", "cublas", "cudnn", "device-side"))


def _load_on(device):
    """Charge le modèle sur l'appareil demandé (télécharge les poids au premier lancement). Retourne (modèle, version)."""
    try:
        import huggingface_hub.file_download as _hf_fd      # Windows sans privilège des liens symboliques : copie au lieu de lier
        _hf_fd.are_symlinks_supported = lambda *a, **k: False
    except Exception:
        pass
    if os.environ.get("JARVIS_TTS_ROOT") and not os.environ.get("HF_HOME"):     # lancé par Jarvis ou l'installateur : les poids restent dans le dossier des données (règle : tout ce qui touche à l'IA sur le disque choisi)
        os.environ["HF_HOME"] = str(BASE_DIR / "huggingface")
    from chatterbox.mtl_tts import ChatterboxMultilingualTTS
    try:
        return ChatterboxMultilingualTTS.from_pretrained(device=device, t3_model=T3_MODEL), T3_MODEL.upper()
    except TypeError:                                      # paquet plus ancien : pas de choix de version, c'est la V2
        return ChatterboxMultilingualTTS.from_pretrained(device=device), "V2"


def load_model():
    global model, device_used, device_name, device_note, last_activity, model_version
    try:
        PROFILE_ROOT.mkdir(parents=True, exist_ok=True)
        wanted, why = _wanted_device()
        print(f"Chargement de Chatterbox multilingue (appareil visé : {wanted}) ; premier lancement : téléchargement des poids…", flush=True)
        chosen, note = wanted, why
        try:
            loaded, version = _load_on(wanted)
        except Exception as exc:
            if wanted == "cuda" and _cuda_trouble(exc):
                note = f"chargement sur la carte impossible, repli processeur ({type(exc).__name__}: {exc})"
                print("Repli processeur : " + note, flush=True)
                _free_cuda()
                loaded, version = _load_on("cpu")
                chosen = "cpu"
            else:
                raise
        model = loaded
        model_version = version
        _prepared[0] = None
        device_used = chosen
        device_note = note if chosen == "cpu" else ""
        device_name = ""
        if chosen == "cuda":
            try:
                import torch
                device_name = torch.cuda.get_device_name(0)
            except Exception:
                pass
        last_activity = time.monotonic()
        set_state("ready")
        label = "la carte graphique" + (f" ({device_name})" if device_name else "") if chosen == "cuda" else "le processeur"
        print(f"Chatterbox multilingue {version} prêt sur {label}." + (f" Motif : {device_note}" if device_note else ""), flush=True)
        return True
    except Exception as exc:
        detail = f"{type(exc).__name__}: {exc}"
        set_state("error", detail)
        print("Échec du chargement de Chatterbox : " + detail, flush=True)
        traceback.print_exc()
        return False


def _reload_on_cpu(reason):
    """Erreur côté carte pendant une synthèse : on recharge le modèle sur le processeur (il y reste jusqu'au prochain démarrage)."""
    global model, device_used, device_name, device_note, model_version
    set_state("loading")
    model = None
    _free_cuda()
    loaded, version = _load_on("cpu")
    model, model_version = loaded, version
    _prepared[0] = None
    device_used, device_name = "cpu", ""
    device_note = "repli processeur après une erreur de la carte : " + reason
    set_state("ready")
    print("Repli processeur : " + device_note, flush=True)


def _to_numpy(wav):
    import numpy as np
    if hasattr(wav, "detach"):
        wav = wav.detach().cpu().numpy()
    return np.asarray(wav, dtype="float32").reshape(-1)


def _time_stretch(samples, rate):
    """Vitesse après coup : rate > 1 = plus rapide, hauteur conservée (librosa, présent avec Chatterbox). Remplaçable dans les tests."""
    import librosa
    return librosa.effects.time_stretch(samples, rate=rate)


def _run_chunks(chunks, language, exaggeration, cfg_weight, temperature):
    import numpy as np
    sr = int(getattr(model, "sr", 24000))
    pieces = []
    for text, gap in chunks:
        pieces.append(_to_numpy(model.generate(text, language_id=language, exaggeration=exaggeration, cfg_weight=cfg_weight, temperature=temperature)))
        if gap > 0:
            pieces.append(np.zeros(int(gap * sr), dtype="float32"))
    return np.concatenate(pieces), sr


def synthesize_audio(text, refs, voice_id, speed, language, exaggeration, cfg_weight, temperature):
    """Synthèse ; une erreur côté carte déclenche UN nouvel essai sur le processeur. Retourne (octets WAV, secondes, repli?)."""
    started = time.monotonic()
    fell_back = False
    chunks = split_text(text)
    if not chunks:
        raise ValueError("Le texte à lire est vide.")
    ref_path, ref_key = build_reference(voice_id, refs, int(getattr(model, "sr", 24000)))
    def attempt():
        if _prepared[0] != ref_key:
            model.prepare_conditionals(ref_path, exaggeration=exaggeration)
            _prepared[0] = ref_key
        return _run_chunks(chunks, language, exaggeration, cfg_weight, temperature)
    try:
        samples, sr = attempt()
    except Exception as exc:
        if device_used == "cuda" and _cuda_trouble(exc):
            _reload_on_cpu(f"{type(exc).__name__}: {str(exc)[:160]}")
            fell_back = True
            started = time.monotonic()
            samples, sr = attempt()
        else:
            raise
    if abs(speed - 1.0) > 1e-9:
        samples = _time_stretch(samples, speed)
    return _write_wav_bytes(samples, sr), round(time.monotonic() - started, 1), fell_back


def idle_watcher():
    """Sur carte graphique : arrêt du service après une période sans lecture, pour rendre toute la mémoire."""
    while True:
        time.sleep(15)
        if IDLE_SECONDS <= 0 or device_used != "cuda" or get_state()[0] != "ready":
            continue
        if synthesis_lock.locked():
            continue
        if time.monotonic() - last_activity >= IDLE_SECONDS:
            print(f"Aucune lecture depuis {IDLE_SECONDS} s : arrêt du service pour libérer la carte graphique.", flush=True)
            if server_ref is not None:
                server_ref.shutdown()
            return


class Handler(BaseHTTPRequestHandler):
    server_version = "JarvisChatterbox/0.1"

    def log_message(self, fmt, *args):
        print("[JarvisChatterbox] " + fmt % args, flush=True)

    def send_json(self, status_code, payload):
        body = json_bytes(payload)
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path != "/api/status":
            self.send_json(404, {"error": "Introuvable"})
            return
        current, error = get_state()
        profiles = []
        try:
            for folder in sorted(PROFILE_ROOT.iterdir()):
                if not folder.is_dir():
                    continue
                try:
                    meta = json.loads((folder / "profile.json").read_text(encoding="utf-8"))
                    profiles.append({"id": folder.name, "name": meta.get("name", folder.name), "reference_count": len(profile_audio_files(folder))})
                except Exception:
                    continue
        except OSError:
            pass
        self.send_json(200, {
            "engine": "chatterbox", "state": current, "ready": current == "ready", "error": error, "voice_profiles": profiles,
            "device": device_used, "device_name": device_name, "device_note": device_note, "model_version": model_version,
            "last_seconds": last_seconds, "idle_exit_seconds": IDLE_SECONDS if device_used == "cuda" else 0,
            "watermark": "PerTh (inaudible)",
        })

    def do_POST(self):
        if self.path != "/api/synthesize":
            self.send_json(404, {"error": "Introuvable"})
            return
        length = int(self.headers.get("Content-Length", "0"))
        if length > 300_000:
            self.send_json(413, {"error": "Texte trop volumineux."})
            return
        try:
            raw = self.rfile.read(length)
            data = json.loads(raw.decode("utf-8")) if raw else {}
        except Exception:
            self.send_json(400, {"error": "Corps JSON invalide."})
            return
        text = str(data.get("text", "")).strip()
        try:
            speed = parse_speed(data.get("speed"))
            language, exaggeration, cfg_weight, temperature = parse_params(data)
        except ValueError as exc:
            self.send_json(400, {"error": str(exc)})
            return
        voice_id = str(data.get("voice_id", "")).strip()
        if not text:
            self.send_json(400, {"error": "Le texte à lire est vide."})
            return
        if len(text) > 12000:
            self.send_json(413, {"error": "Limite de 12 000 caractères pour une lecture."})
            return
        folder = voice_folder(voice_id)
        if folder is None:
            self.send_json(400, {"error": "Profil de voix introuvable. Sélectionne une voix dans Jarvis Chat."})
            return
        refs = profile_audio_files(folder)
        if not refs:
            self.send_json(400, {"error": "Ce profil ne contient aucun extrait audio."})
            return
        current, error = get_state()
        if current != "ready" or model is None:
            self.send_json(503, {"error": error or "Le moteur vocal n'est pas encore prêt.", "state": current})
            return
        try:
            global last_seconds, last_activity
            with synthesis_lock:
                audio_data, seconds, fell_back = synthesize_audio(text, refs, voice_id, speed, language, exaggeration, cfg_weight, temperature)
                last_seconds = seconds
                last_activity = time.monotonic()
            self.send_response(200)
            self.send_header("X-Jarvis-Device", device_used)
            self.send_header("X-Jarvis-Seconds", str(seconds))
            self.send_header("X-Jarvis-Speed", str(speed))
            self.send_header("X-Jarvis-Fallback", "1" if fell_back else "0")
            self.send_header("X-Jarvis-Engine", "chatterbox")
            self.send_header("Content-Type", "audio/wav")
            self.send_header("Content-Length", str(len(audio_data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(audio_data)
            print(f"Audio créé pour {voice_id} en {seconds} s sur {device_used} ({language}, expressivité {exaggeration}, rythme {cfg_weight}, "
                  f"variabilité {temperature}, vitesse {speed}).", flush=True)
        except ValueError as exc:
            self.send_json(400, {"error": str(exc)})
        except Exception as exc:
            self.send_json(500, {"error": f"Échec de la synthèse : {type(exc).__name__}: {exc}"})
            traceback.print_exc()


def main():
    global server_ref
    if "--check" in sys.argv[1:]:                          # installateur : le modèle se charge-t-il vraiment ? (télécharge les poids au besoin)
        ok = load_model()
        print(("VERIFICATION REUSSIE : appareil " + device_used + ", modèle " + model_version) if ok else "VERIFICATION ECHOUEE : " + get_state()[1], flush=True)
        sys.exit(0 if ok else 1)
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    server.daemon_threads = True
    server_ref = server
    threading.Thread(target=idle_watcher, daemon=True, name="chatterbox-idle").start()
    threading.Thread(target=load_model, daemon=True, name="chatterbox-loader").start()
    print(f"Service Chatterbox de Jarvis sur http://{HOST}:{PORT}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
