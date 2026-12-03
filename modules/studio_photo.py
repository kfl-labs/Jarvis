"""Studio photo génération IA de Jarvis — module autonome (V2.0.1).\nV2.2.7 (11/11/2026) : l'auto-vérification du démarrage ouvrait réellement le dossier « sauvegardes » dans l'Explorateur (phrase de test « Montre-moi le dossier… ») : corrigé.

Génère des images en local avec Stable Diffusion XL, sur la carte graphique NVIDIA, sans Internet une fois installé.
Un seul fichier : interface, tâches, historique et moteur de génération (écrit dans ImageStudio\\ à chaque tâche).
Les images sont TEMPORAIRES (dossier temp, 3 générations gardées, effacées à la fermeture de Jarvis) tant qu'on n'a pas
cliqué sur « Sauvegarder » (copie dans ImageStudio\\sauvegardes). « Télécharger » envoie seulement dans Téléchargements.
Le moteur tourne dans un processus séparé (environnement ImageStudio\\venv) lancé pour chaque génération : aucune
mémoire de carte n'est gardée entre deux générations. Avant de générer, Jarvis demande à Qwen de libérer la carte.
Contrat avec Jarvis : voir le commentaire « MODULES » de jarvis_chat.py.
"""
from pathlib import Path
from datetime import datetime
import json
import os
import re
import secrets
import hashlib
import shutil
import struct
import subprocess
import threading
import time

MODULE = {"id": "studio_photo", "name": "Studio photo génération IA", "icon": "🖼", "version": "2.5.0"}
# V8.80 — règle fondamentale 11 (licence commerciale) : ce que ce module utilise et ce que la licence en autorise. Cette déclaration est lue par le cœur de Jarvis (jarvis_chat.py, « RÈGLE FONDAMENTALE 11 ») : badge à côté du titre, case, chat, /api/licences.
MODULE["licence"] = {"alternatives": True, "dynamique": True, "composants": [
        {"id": "sdxl-base", "nom": "Stable Diffusion XL base 1.0", "licence": "CreativeML Open RAIL++-M", "commercial": "condition",
         "condition": "usage commercial permis, avec les restrictions d'usage de la licence (contenus interdits)"}],
                    "note": "Tes propres modèles (fichiers .safetensors) ont chacun leur licence, que Jarvis ne peut pas lire : ils sont écartés quand la case est cochée, sauf ceux dont tu as déclaré toi-même la licence commerciale."}


try:                                    # réglages personnels (jarvis_config.py, à la racine du projet) : où ranger les données, quels modèles lire
    import jarvis_config as _CFG
except Exception:                       # module chargé hors du projet : valeurs par défaut sûres
    _CFG = None


def _data_dir(name):
    return _CFG.data_dir(name) if _CFG else Path(__file__).resolve().parent.parent / "data" / name

PHOTO_ROOT = _data_dir("ImageStudio")
PHOTO_PY = PHOTO_ROOT / "venv" / "Scripts" / "python.exe"
PHOTO_MODEL_DIR = PHOTO_ROOT / "modeles" / "sdxl-base-1.0"
PHOTO_OUT = PHOTO_ROOT / "temp"          # temporaire : 3 générations, effacé à la fermeture
PHOTO_SAVED = PHOTO_ROOT / "sauvegardes"  # permanent : uniquement ce que l'utilisateur sauvegarde
KEEP_JOBS = 3
PHOTO_ENGINE = PHOTO_ROOT / "moteur_photo.py"
PHOTO_TIMEOUT = 1800

FORMATS = {"carre": (1024, 1024, "Carré 1024×1024"), "portrait": (832, 1216, "Portrait 832×1216"),
           "paysage": (1216, 832, "Paysage 1216×832")}
QUALITIES = {"rapide": (20, "Rapide (20 étapes)"), "standard": (30, "Standard (30 étapes)"), "fine": (40, "Fine (40 étapes)")}
MAX_IMAGES = 4
MAX_PROMPT = 800
MAX_NEGATIVE = 300
MAX_PROMPT_EN = 500
ID_RE = r"[0-9]{8}_[0-9]{6}_[0-9a-f]{6}"
IMAGE_RE = r"photo_[0-9a-f_]+_[0-9]+_s[0-9]+\.png"
DEFAULT_NEGATIVE = "blurry, low quality, deformed, disfigured, extra fingers, watermark, signature, text"
GUIDANCE = 7.0

# ---- modèles : ceux déjà présents sur le PC (StabilityMatrix, ComfyUI, dossier modeles) sont lus sur place, jamais copiés
MODEL_DIRS = list(_CFG.model_dirs()) if _CFG else []   # dossiers de modèles réglés par l'utilisateur (jarvis_config.json : model_dirs)
PHOTO_CONFIG = PHOTO_ROOT / "modeles_config.json"
MIN_MODEL_BYTES = 1_500_000_000
BUILTIN_ID = "sdxl-base"
MODEL_ID_RE = r"(?:m[0-9a-f]{10}|sdxl-base)"
STYLES = {"photo": "Photo réaliste", "anime": "Anime / manga", "general": "Général"}
STYLE_GUIDANCE = {"photo": 5.5, "anime": 6.0, "general": 7.0}
STYLE_NEGATIVE = {"photo": "cartoon, illustration, painting, drawing, 3d render, cgi, anime, digital art, concept art, fantasy art, artwork, oversaturated, hdr, glossy, airbrushed",
                  "anime": "photo, realistic, 3d render", "general": ""}
MAX_COMPARE = 4
MAX_COMPARE_IMAGES = 8
PHOTO_PREFIX = "RAW photo, photorealistic, shot on a full-frame camera, natural light, film grain, "     # au DÉBUT : le moteur ne lit que ~77 mots-clés
PHOTO_WORDS = ("realvis", "epicrealism", "juggernaut", "realism", "realistic", "reality", "photo", "real")   # par ordre de préférence
ANIME_WORDS = ("anime", "manga", "kemono", "illust", "pony", "waifu", "toon", "cartoon")
PROMPT_PHOTO_WORDS = ("photo", "photograph", "réalis", "realis", "réel", "reel", "vraie", "naturel", "hyperréal", "reportage", "cinématograph", "cinematograph")
PROMPT_ANIME_WORDS = ("manga", "anime", "dessin animé", "dessin anime", "cartoon", "chibi", "waifu")

TRANSLATE_SYSTEM = (
    "Tu écris des prompts pour le générateur d'images Stable Diffusion XL. À partir de la description de l'utilisateur, "
    "réponds par EXACTEMENT trois lignes :\n"
    "PROMPT: un seul prompt en anglais, précis et visuel (sujet, décor, lumière, style, cadrage), 60 mots maximum.\n"
    "NEGATIVE: 5 à 12 éléments en anglais à éviter, adaptés au style demandé (par exemple cartoon, illustration pour une photo ; "
    "photo, realistic pour un dessin), séparés par des virgules.\n"
    "STYLE: un seul mot parmi photo (photographie réaliste), anime (manga, anime, dessin animé), general (tout le reste : "
    "illustration, peinture, design, abstrait, 3D, fantasy...).\n"
    "Aucune autre ligne, aucune explication, pas de guillemets. Ne change pas le sens de la demande.")

_JOBS = {}
_LOCK = threading.RLock()
_LOADED = [False]
_PROCESSES = {}


# --------------------------------------------------------------------------------------------- moteur (processus séparé)
ENGINE_SOURCE = r'''# Moteur du Studio photo de Jarvis — écrit automatiquement par le module, ne pas modifier à la main.
import gc, json, os, sys, time, traceback

def say(key, value):
    print("JARVIS_" + key + "=" + str(value), flush=True)

def load_model(model, request, torch):
    from diffusers import StableDiffusionXLPipeline
    if model["kind"] == "single":
        pipe = StableDiffusionXLPipeline.from_single_file(model["path"], config=request["model_dir"], torch_dtype=torch.float16,
                                                          use_safetensors=True, local_files_only=True)
    else:
        pipe = StableDiffusionXLPipeline.from_pretrained(model["path"], torch_dtype=torch.float16, variant="fp16",
                                                         use_safetensors=True, local_files_only=True)
    if model.get("karras"):
        try:
            from diffusers import DPMSolverMultistepScheduler
            pipe.scheduler = DPMSolverMultistepScheduler.from_config(pipe.scheduler.config, use_karras_sigmas=True)
        except Exception:
            pass
    pipe.to("cuda")
    real = next(pipe.unet.parameters()).device.type
    if real != "cuda":
        raise RuntimeError("Le modèle n'a pas pu être placé sur la carte graphique.")
    pipe.set_progress_bar_config(disable=True)
    return pipe

def main():
    request = json.load(open(sys.argv[1], encoding="utf-8"))
    started = time.time()
    import torch
    if not torch.cuda.is_available():
        say("ERROR", "PyTorch ne voit pas la carte NVIDIA (installation sans CUDA ou pilote absent).")
        return 3
    from PIL.PngImagePlugin import PngInfo
    models = request["models"]
    count = int(request["count"])
    total = count * len(models)
    done = 0
    produced = 0
    failed = 0
    announced = False
    for model in models:
        say("MODEL", model["label"])
        try:
            pipe = load_model(model, request, torch)
        except Exception as exc:
            failed += 1
            say("MODELERROR", model["id"] + "|" + type(exc).__name__ + ": " + str(exc)[:200])
            traceback.print_exc()
            gc.collect()
            torch.cuda.empty_cache()
            continue
        if not announced:
            say("DEVICE", "cuda|" + torch.cuda.get_device_name(0))
            announced = True
        mode = "gpu"
        for index in range(count):
            seed = (int(request["seed"]) + index) % (2 ** 32)
            for attempt in (1, 2):
                try:
                    generator = torch.Generator(device="cuda").manual_seed(seed)
                    image = pipe(prompt=request["prompt"], negative_prompt=request["negative"], width=int(request["width"]),
                                 height=int(request["height"]), num_inference_steps=int(request["steps"]),
                                 guidance_scale=float(model.get("guidance") or request["guidance"]), generator=generator).images[0]
                    break
                except torch.cuda.OutOfMemoryError:
                    if mode != "gpu" or attempt == 2:
                        raise
                    torch.cuda.empty_cache()
                    pipe.enable_model_cpu_offload()
                    mode = "offload"
                    say("FALLBACK", "offload")
            info = PngInfo()
            info.add_text("parameters", request["prompt"] + " | negative: " + request["negative"] + " | seed: " + str(seed)
                          + " | steps: " + str(request["steps"]) + " | " + model["label"])
            produced += 1
            name = request["prefix"] + "_" + str(produced) + "_s" + str(seed) + ".png"
            image.save(os.path.join(request["out_dir"], name), pnginfo=info)
            say("IMAGE", name + "|" + str(seed) + "|" + model["id"])
            done += 1
            say("PROGRESS", str(done) + "/" + str(total))
        del pipe
        gc.collect()
        torch.cuda.empty_cache()
    if not produced:
        say("ERROR", "Aucun modèle n'a pu être chargé.")
        return 1
    say("DONE", round(time.time() - started, 1))
    return 0

if __name__ == "__main__":
    try:
        code = main()
    except Exception as exc:
        say("ERROR", type(exc).__name__ + ": " + str(exc)[:300])
        traceback.print_exc()
        code = 1
    sys.exit(code)
'''


# --------------------------------------------------------------------------------------------- outils
def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def installed():
    try:
        return PHOTO_PY.is_file() and (PHOTO_MODEL_DIR / "model_index.json").is_file()
    except OSError:
        return False


# ---- modèles déjà installés : détection par l'en-tête du fichier (aucun chargement), choix par style
_HEADER_CACHE = {}


def read_safetensors_keys(path):
    """Lit seulement l'en-tête d'un fichier .safetensors (quelques Ko) : la liste des noms de tenseurs."""
    with open(path, "rb") as handle:
        size = struct.unpack("<Q", handle.read(8))[0]
        if not 2 <= size <= 64 * 1024 * 1024:
            raise ValueError("en-tête invalide")
        header = json.loads(handle.read(size).decode("utf-8"))
    return [key for key in header if key != "__metadata__"]


def classify_keys(keys):
    """Renvoie (ok, raison). Seuls les modèles SDXL complets en un seul fichier sont utilisables."""
    has = lambda prefix: any(key.startswith(prefix) for key in keys)
    if has("conditioner.embedders.1.") and any(k.startswith(("label_emb.", "model.diffusion_model.label_emb.")) for k in keys):
        return True, ""
    if has("conditioner.embedders.0.") and not has("conditioner.embedders.1."):
        return False, "modèle « refiner » (complément SDXL), pas un modèle complet"
    if has("text_encoder_2.") and has("unet."):
        return False, "format dossier (diffusers) : non pris en charge en fichier unique"
    if has("model.diffusion_model.input_blocks") and not has("conditioner."):
        return False, "ce n'est pas un modèle SDXL (Stable Diffusion 1.5/2)"
    return False, "ce n'est pas un modèle SDXL complet (autre famille de modèles)"


def guess_model_style(name):
    low = name.lower()
    if any(w in low for w in ANIME_WORDS):
        return "anime"
    if any(w in low for w in PHOTO_WORDS):
        return "photo"
    return "general"


def _photo_rank(name):
    low = name.lower()
    for rank, word in enumerate(PHOTO_WORDS):
        if word in low:
            return rank
    return len(PHOTO_WORDS)


def guess_style(text):
    """Repli sans Qwen : style deviné d'après les mots de la demande."""
    low = str(text or "").lower()
    if any(w in low for w in PROMPT_ANIME_WORDS):
        return "anime"
    if any(w in low for w in PROMPT_PHOTO_WORDS):
        return "photo"
    return "general"


def _model_dirs():
    return list(MODEL_DIRS) + [PHOTO_ROOT / "modeles"]


def _scan_models_raw():
    """Liste les modèles utilisables : SDXL base intégré + fichiers .safetensors trouvés dans les dossiers connus (avant le filtre de licence)."""
    models = []
    builtin_ok = installed()
    models.append({"id": BUILTIN_ID, "label": "Stable Diffusion XL base 1.0", "kind": "diffusers", "path": str(PHOTO_MODEL_DIR),
                   "style": "general", "ok": builtin_ok, "reason": "" if builtin_ok else "non installé", "gb": 7.0, "builtin": True})
    seen = set()
    try:
        skip = PHOTO_MODEL_DIR.resolve()
    except OSError:
        skip = None
    for base in _model_dirs():
        try:
            if not base.is_dir():
                continue
            files = []
            with os.scandir(base) as top:
                for entry in top:
                    if entry.is_file() and entry.name.lower().endswith(".safetensors"):
                        files.append(Path(entry.path))
                    elif entry.is_dir():
                        try:
                            if skip is not None and Path(entry.path).resolve() == skip:
                                continue
                            with os.scandir(entry.path) as sub:
                                files += [Path(e.path) for e in sub if e.is_file() and e.name.lower().endswith(".safetensors")]
                        except OSError:
                            continue
        except OSError:
            continue
        for path in sorted(files, key=lambda f: f.name.lower()):
            try:
                stat = path.stat()
                key = str(path).lower()
                if stat.st_size < MIN_MODEL_BYTES or key in seen:
                    continue
                seen.add(key)
                signature = (key, stat.st_size, stat.st_mtime_ns)
                if signature not in _HEADER_CACHE:
                    try:
                        _HEADER_CACHE[signature] = classify_keys(read_safetensors_keys(path))
                    except (OSError, ValueError, struct.error):
                        _HEADER_CACHE[signature] = (False, "fichier illisible ou incomplet")
                ok, reason = _HEADER_CACHE[signature]
            except OSError:
                continue
            models.append({"id": "m" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:10], "label": path.stem, "kind": "single",
                           "path": str(path), "style": guess_model_style(path.stem), "ok": ok, "reason": reason,
                           "gb": round(stat.st_size / 1e9, 1), "builtin": False})
    return models


# --------------------------------------------------------------------------------------------- V8.80 : règle 11 (licence commerciale)
_LIC = [None]


def _licence_ctx(ctx):
    if ctx is not None:
        _LIC[0] = ctx


def _licence_on():
    """La case « licence commerciale » de ce module est-elle cochée ? (sans contexte ou au moindre doute : non ; jamais d'exception)"""
    try:
        fn = getattr(_LIC[0], "licence_commerciale", None)
        return bool(fn()) if callable(fn) else False
    except Exception:
        return False


def _licence_state(model):
    """oui | condition | non | inconnue : la licence du modèle, déclarée par ce module (SDXL) ou par l'utilisateur (ses fichiers) — jamais devinée."""
    default = "condition" if model.get("builtin") else "inconnue"
    try:
        fn = getattr(_LIC[0], "licence_choix", None)
        return fn(model["id"], default) if callable(fn) else default
    except Exception:
        return default


def _licence_filter(models):
    """Licence commerciale cochée : seuls les modèles dont la licence autorise l'usage commercial restent utilisables ; les autres sont écartés avec la raison."""
    on = _licence_on()
    for m in models:
        m["licence"] = _licence_state(m)
        m["licence_ecartee"] = False
        if on and m["ok"] and m["licence"] not in ("oui", "condition"):
            m["ok"], m["licence_ecartee"] = False, True
            m["reason"] = ("licence commerciale cochée : modèle déclaré non commercial" if m["licence"] == "non"
                           else "licence commerciale cochée : licence de ce modèle non déclarée (déclare-la dans le Studio photo, « Licence de mes modèles », si tu sais qu'elle l'autorise)")
    return models


def scan_models():
    """Liste les modèles utilisables, après le filtre de la licence commerciale (règle 11)."""
    return _licence_filter(_scan_models_raw())


def licence_choix_noms():
    """Les modèles de l'utilisateur (id → nom) : sert à « déclare le modèle … commercial » par le chat."""
    try:
        return {m["id"]: m["label"] for m in _scan_models_raw() if not m.get("builtin")}
    except Exception:
        return {}



def load_config():
    try:
        data = json.loads(PHOTO_CONFIG.read_text(encoding="utf-8"))
        styles = data.get("styles") if isinstance(data, dict) else None
        return {"styles": {k: v for k, v in (styles or {}).items() if k in STYLES and isinstance(v, str)}}
    except (OSError, ValueError, AttributeError):
        return {"styles": {}}


def save_config(config):
    PHOTO_ROOT.mkdir(parents=True, exist_ok=True)
    tmp = PHOTO_CONFIG.with_suffix(".tmp")
    tmp.write_text(json.dumps(config, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, PHOTO_CONFIG)


def pick_model(style, models, config):
    """Modèle à utiliser pour un style : le choix de l'utilisateur, sinon le mieux classé, sinon SDXL base."""
    usable = {m["id"]: m for m in models if m["ok"]}
    chosen = (config.get("styles") or {}).get(style)
    if chosen in usable:
        return usable[chosen], "choisi par toi"
    candidates = [m for m in usable.values() if not m["builtin"] and m["style"] == style]
    if style == "photo":
        candidates.sort(key=lambda m: (_photo_rank(m["label"]), m["label"].lower()))
    else:
        candidates.sort(key=lambda m: m["label"].lower())
    if candidates:
        return candidates[0], "trouvé automatiquement"
    return usable.get(BUILTIN_ID), "aucun modèle de ce style trouvé"


def _public_model(model):
    return {k: model[k] for k in ("id", "label", "style", "ok", "reason", "gb", "builtin", "licence", "licence_ecartee")}


def validate_request(data):
    """Contrôle strict de la demande. Renvoie (demande propre, None) ou (None, message d'erreur)."""
    if not isinstance(data, dict):
        return None, "Demande invalide."
    prompt = data.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        return None, "Décris l'image que tu veux."
    prompt = re.sub(r"\s+", " ", prompt).strip()
    if len(prompt) > MAX_PROMPT:
        return None, f"La description est trop longue ({MAX_PROMPT} caractères maximum)."
    negative = data.get("negative") or ""
    if not isinstance(negative, str) or len(negative) > MAX_NEGATIVE:
        return None, f"« À éviter » est trop long ({MAX_NEGATIVE} caractères maximum)."
    fmt = data.get("format", "carre")
    if fmt not in FORMATS:
        return None, "Format inconnu."
    quality = data.get("quality", "standard")
    if quality not in QUALITIES:
        return None, "Qualité inconnue."
    count = data.get("count", 1)
    if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= MAX_IMAGES:
        return None, f"Nombre d'images : entre 1 et {MAX_IMAGES}."
    seed = data.get("seed")
    if seed in (None, ""):
        seed = secrets.randbelow(2 ** 32)
    else:
        try:
            if isinstance(seed, bool):
                raise ValueError
            seed = int(str(seed).strip())
        except ValueError:
            return None, "La graine doit être un nombre entier (ou vide pour l'aléatoire)."
        if not 0 <= seed < 2 ** 32:
            return None, "La graine doit être comprise entre 0 et 4 294 967 295."
    translate = data.get("translate", True)
    if not isinstance(translate, bool):
        return None, "Option de traduction invalide."
    prompt_en = data.get("prompt_en") or ""
    if not isinstance(prompt_en, str) or len(prompt_en) > MAX_PROMPT_EN:
        return None, f"Le prompt anglais est trop long ({MAX_PROMPT_EN} caractères maximum)."
    style = data.get("style", "auto")
    if style != "auto" and style not in STYLES:
        return None, "Style inconnu."
    model = data.get("model") or ""
    if not isinstance(model, str) or (model and not re.fullmatch(MODEL_ID_RE, model)):
        return None, "Modèle inconnu."
    compare = data.get("compare") or []
    if not isinstance(compare, list) or any(not isinstance(i, str) or not re.fullmatch(MODEL_ID_RE, i) for i in compare):
        return None, "Liste de modèles à comparer invalide."
    compare = list(dict.fromkeys(compare))
    if compare and not 2 <= len(compare) <= MAX_COMPARE:
        return None, f"Choisis de 2 à {MAX_COMPARE} modèles à comparer."
    if compare and count * len(compare) > MAX_COMPARE_IMAGES:
        return None, f"Comparaison limitée à {MAX_COMPARE_IMAGES} images au total (réduis le nombre d'images ou de modèles)."
    return {"prompt": prompt, "negative": negative.strip(), "format": fmt, "quality": quality, "count": count,
            "seed": seed, "translate": translate, "prompt_en": re.sub(r"\s+", " ", prompt_en).strip(),
            "style": style, "model": model, "compare": compare}, None


def parse_qwen_reply(text):
    """Extrait (prompt, négatif) de la réponse de Qwen. Sans marqueur, la première ligne est le prompt."""
    prompt, negative, plain = "", "", []
    for line in str(text or "").splitlines():
        line = line.strip().strip('"\'')
        if not line:
            continue
        match = re.match(r"(?i)^(prompt|positive(?: prompt)?)\s*[:：]\s*(.*)$", line)
        neg = re.match(r"(?i)^(negative(?: prompt)?|à éviter)\s*[:：]\s*(.*)$", line)
        if match and not prompt:
            prompt = match.group(2).strip().strip('"\'')
        elif re.match(r"(?i)^style\s*[:：]", line):
            continue
        elif neg and not negative:
            negative = neg.group(2).strip().strip('"\'')
        else:
            plain.append(line)
    if not prompt and plain:
        prompt = plain[0]
    return prompt[:MAX_PROMPT_EN], negative[:200]


def merge_negative(*parts):
    """Assemble les listes « à éviter » sans doublons (l'ordre est gardé)."""
    seen, out = set(), []
    for part in parts:
        for item in str(part or "").split(","):
            item = item.strip()
            if item and item.lower() not in seen:
                seen.add(item.lower())
                out.append(item)
    return ", ".join(out)


def parse_qwen_style(text):
    match = re.search(r"(?im)^\s*style\s*[:：]\s*[\"']?(photo|anime|general|général)", str(text or ""))
    if not match:
        return ""
    word = match.group(1).lower()
    return "general" if word.startswith("g") else word


def qwen_prepare(ctx, text):
    """Demande à Qwen le prompt anglais, le négatif et le style. Renvoie (prompt, négatif, style) ou lève une exception."""
    reply = ctx.ask_llm(TRANSLATE_SYSTEM, text, 240, 90)
    prompt, negative = parse_qwen_reply(reply)
    return prompt, negative, parse_qwen_style(reply)


def parse_engine_line(line):
    """Reconnaît les lignes JARVIS_xxx=valeur écrites par le moteur."""
    match = re.fullmatch(r"JARVIS_([A-Z]+)=(.*)", line.strip())
    return (match.group(1), match.group(2)) if match else (None, None)


def friendly_error(tail_text):
    low = tail_text.lower()
    if "out of memory" in low:
        return "Mémoire de la carte insuffisante, même en mode économe. Ferme les autres programmes qui utilisent la carte ou choisis un format plus petit."
    if "no module named" in low:
        return "Le moteur n'est pas complètement installé. Relance install.ps1 -Photo."
    if "ne voit pas la carte" in low or "cuda" in low and "not available" in low:
        return "PyTorch ne voit pas la carte NVIDIA. Relance install.ps1 -Photo et envoie-moi ses dernières lignes."
    if "local_files_only" in low or "model_index" in low or "does not appear to have a file named" in low:
        return "Les fichiers du modèle sont incomplets. Relance install.ps1 -Photo pour les télécharger."
    return "Le moteur a échoué : " + (tail_text.strip().splitlines()[-1][:260] if tail_text.strip() else "aucun détail")


def _public(job):
    elapsed = job.get("elapsed_s")
    if job["state"] in ("queued", "running"):
        elapsed = round(time.monotonic() - job["started"], 1)
    return {k: job.get(k) for k in ("id", "state", "date", "original", "prompt", "negative", "format", "quality", "count", "seed",
                                    "error", "note", "accel", "progress", "outputs", "negative_used", "style_used", "models")} | {"elapsed_s": elapsed or 0}


def _save(job):
    try:
        folder = PHOTO_OUT / job["id"]
        folder.mkdir(parents=True, exist_ok=True)
        data = {k: job.get(k) for k in ("id", "state", "date", "original", "prompt", "negative", "format", "quality", "count",
                                        "seed", "error", "note", "accel", "progress", "outputs", "elapsed_s", "negative_used", "order", "style_used", "models")}
        (folder / "job.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass


def _load_history():
    with _LOCK:
        if _LOADED[0]:
            return
        _LOADED[0] = True
        try:
            folders = sorted((f for f in PHOTO_OUT.iterdir() if f.is_dir() and re.fullmatch(ID_RE, f.name)), reverse=True)[:KEEP_JOBS * 3] if PHOTO_OUT.is_dir() else []
        except OSError:
            folders = []
        for folder in folders:
            try:
                data = json.loads((folder / "job.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict) or not re.fullmatch(ID_RE, str(data.get("id", ""))) or data["id"] in _JOBS:
                continue
            if data.get("state") in ("queued", "running"):
                data["state"] = "error"
                data["error"] = "Interrompu : Jarvis a été fermé pendant la génération."
            data["started"] = time.monotonic()
            _JOBS[data["id"]] = data
        _prune_locked(KEEP_JOBS)


def _delete_job(job_id):
    """Efface le dossier temporaire d'une génération (jamais ce qui est dans sauvegardes)."""
    if not re.fullmatch(ID_RE, str(job_id)):
        return
    try:
        folder = (PHOTO_OUT / job_id).resolve()
        if folder.parent == PHOTO_OUT.resolve() and folder.is_dir():
            shutil.rmtree(folder, ignore_errors=True)
    except OSError:
        pass


def _marker():
    return PHOTO_OUT / ".session"


def _write_marker():
    try:
        PHOTO_OUT.mkdir(parents=True, exist_ok=True)
        _marker().write_text(str(os.getpid()), encoding="utf-8")
    except OSError:
        pass


def _wipe_temp():
    """Efface toutes les générations temporaires (sauvegardes jamais touché)."""
    try:
        if not PHOTO_OUT.is_dir():
            return
        for folder in PHOTO_OUT.iterdir():
            if folder.is_dir() and re.fullmatch(ID_RE, folder.name):
                shutil.rmtree(folder, ignore_errors=True)
        _marker().unlink(missing_ok=True)
    except OSError:
        pass


def _prune_locked(keep=KEEP_JOBS - 1):
    """Garde seulement les `keep` dernières générations terminées (par défaut KEEP_JOBS - 1 : la nouvelle prend la place restante)."""
    done = sorted((j for j in _JOBS.values() if j["state"] not in ("queued", "running")), key=_order, reverse=True)
    for job in done[keep:]:
        _JOBS.pop(job["id"], None)
        _delete_job(job["id"])


def _order(job):
    """Ordre chronologique fiable (deux générations dans la même seconde ont des identifiants au hasard)."""
    return (job.get("order") or 0, job["id"])


def _busy():
    with _LOCK:
        return any(j["state"] in ("queued", "running") for j in _JOBS.values())


# ---- carte graphique partagée avec l'autre studio (Studio photo / Studio Retouche) : un seul moteur à la fois
def _gpu_lock_path():
    return PHOTO_ROOT / "gpu_lock.json"


def _gpu_claim(owner, label):
    """Réserve la carte pour ce studio. Renvoie "" si c'est fait, sinon le nom de l'autre studio qui l'utilise."""
    path = _gpu_lock_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    if isinstance(data, dict) and data.get("pid") == os.getpid() and data.get("owner") != owner:
        return str(data.get("label") or data.get("owner") or "L'autre studio")
    try:
        PHOTO_ROOT.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"owner": owner, "label": label, "pid": os.getpid(), "time": time.time()}), encoding="utf-8")
    except OSError:
        pass
    return ""


def _gpu_release(owner):
    path = _gpu_lock_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("owner") == owner and data.get("pid") == os.getpid():
            path.unlink()
    except (OSError, ValueError):
        pass


# --------------------------------------------------------------------------------------------- tâche
def _run(job, ctx):
    folder = PHOTO_OUT / job["id"]
    try:
        folder.mkdir(parents=True, exist_ok=True)
        job["state"] = "running"
        job["progress"] = "Préparation"
        final = job["original"]
        qwen_negative, qwen_style = "", ""
        notes = []
        if job.get("prompt_en"):
            final = job["prompt_en"]
        elif job["translate"]:
            job["progress"] = "Qwen prépare la description en anglais"
            try:
                text, qwen_negative, qwen_style = qwen_prepare(ctx, job["original"])
                if text:
                    final = text[:MAX_PROMPT_EN]
                else:
                    notes.append("Qwen n'a rien renvoyé : ta description est utilisée telle quelle.")
            except Exception:
                notes.append("Qwen n'a pas répondu : ta description est utilisée telle quelle (en anglais, le résultat est meilleur).")
        job["prompt"] = final
        # ---- choix du ou des modèles
        all_models = scan_models()
        by_id = {m["id"]: m for m in all_models if m["ok"]}
        style_used = job.get("style") or "auto"
        style_source = "choisi par toi"
        if style_used == "auto":
            if qwen_style in STYLES:
                style_used, style_source = qwen_style, "choisi par Qwen"
            else:
                style_used, style_source = guess_style(job["original"] + " " + (job.get("prompt_en") or "")), "deviné d'après les mots de la demande"
        if job.get("compare"):
            chosen = [by_id[i] for i in job["compare"] if i in by_id]
            if len(chosen) < 2:
                raise RuntimeError("Les modèles à comparer ne sont plus disponibles (au moins 2 sont nécessaires).")
            notes.append("Comparaison : même description et même graine pour chaque modèle.")
        else:
            chosen, why = [None], ""
            if job.get("model") and job["model"] in by_id:
                chosen = [by_id[job["model"]]]
                notes.append("Modèle imposé par toi : " + chosen[0]["label"] + ".")
            else:
                if job.get("model"):
                    notes.append("Le modèle demandé n'est plus disponible : choix automatique.")
                picked, why = pick_model(style_used, all_models, load_config())
                if picked is None:
                    raise RuntimeError("Aucun modèle utilisable : relance install.ps1 -Photo.")
                chosen = [picked]
                notes.append(f"Style {STYLES[style_used].lower()} ({style_source}) → modèle {picked['label']} ({why}).")
        job["style_used"] = style_used
        if style_used == "photo" and "raw photo" not in final.lower():
            final = PHOTO_PREFIX + final
            job["prompt"] = final
        job["models"] = [{"id": m["id"], "label": m["label"]} for m in chosen]
        job["progress"] = "Libération de la mémoire de la carte"
        if not ctx.unload_llm():
            notes.append("Qwen n'a pas pu être déchargé (Ollama indisponible ?) : la carte est peut-être partagée.")
        release = getattr(ctx, "release_whisper", None)
        if callable(release):
            release()
        if job.get("cancelled"):
            job["state"], job["error"] = "cancelled", "Génération annulée."
            return
        PHOTO_ENGINE.parent.mkdir(parents=True, exist_ok=True)
        PHOTO_ENGINE.write_text(ENGINE_SOURCE, encoding="utf-8")
        width, height, _label = FORMATS[job["format"]]
        negative = merge_negative(job["negative"], qwen_negative, STYLE_NEGATIVE.get(style_used, ""), DEFAULT_NEGATIVE)
        job["negative_used"] = negative
        request = {"prompt": final, "negative": negative, "width": width, "height": height,
                   "steps": QUALITIES[job["quality"]][0], "guidance": GUIDANCE, "seed": job["seed"], "count": job["count"],
                   "model_dir": str(PHOTO_MODEL_DIR), "out_dir": str(folder), "prefix": "photo_" + job["id"],
                   "models": [{"id": m["id"], "label": m["label"], "kind": m["kind"], "path": m["path"],
                               "guidance": STYLE_GUIDANCE.get(m["style"], GUIDANCE), "karras": m["kind"] == "single"} for m in chosen]}
        (folder / "request.json").write_text(json.dumps(request, ensure_ascii=False), encoding="utf-8")
        job["progress"] = "Chargement du modèle et génération"
        env = dict(os.environ, PYTHONIOENCODING="utf-8", HF_HUB_OFFLINE="1")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        process = subprocess.Popen([str(PHOTO_PY), "-u", str(PHOTO_ENGINE), str(folder / "request.json")], cwd=str(folder),
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                   encoding="utf-8", errors="replace", env=env, creationflags=flags)
        with _LOCK:
            _PROCESSES[job["id"]] = process
            if job.get("cancelled"):          # annulé pendant le lancement : le bouton n'avait encore rien à arrêter
                try:
                    process.kill()
                except OSError:
                    pass
        timer = threading.Timer(PHOTO_TIMEOUT, lambda: process.kill())
        timer.start()
        tail, outputs, device, offload, model_errors = [], [], "", False, []
        labels = {m["id"]: m["label"] for m in chosen}
        try:
            for raw in process.stdout:
                line = raw.strip()
                if not line:
                    continue
                key, value = parse_engine_line(line)
                if key == "DEVICE":
                    device = value
                elif key == "IMAGE":
                    name, _, rest = value.partition("|")
                    seed, _, model_id = rest.partition("|")
                    if re.fullmatch(IMAGE_RE, name) and (folder / name).is_file():
                        outputs.append({"name": name, "seed": int(seed) if seed.isdigit() else None,
                                        "bytes": (folder / name).stat().st_size,
                                        "model": labels.get(model_id) or (chosen[0]["label"] if len(chosen) == 1 else "")})
                        job["outputs"] = list(outputs)
                elif key == "MODEL":
                    job["progress"] = "Chargement du modèle " + value[:60]
                elif key == "MODELERROR":
                    model_id, _, detail = value.partition("|")
                    model_errors.append((labels.get(model_id, model_id), detail))
                elif key == "PROGRESS":
                    job["progress"] = f"Image {value}"
                elif key == "FALLBACK":
                    offload = True
                tail.append(line[:300])
                del tail[:-25]
            code = process.wait()
        finally:
            timer.cancel()
            try:
                process.stdout.close()
            except OSError:
                pass
            with _LOCK:
                _PROCESSES.pop(job["id"], None)
        if job.get("cancelled"):
            job["state"] = "cancelled"
            job["error"] = "Génération annulée."
        elif code == 0 and outputs and device.startswith("cuda|"):
            job["state"] = "done"
            name = device.split("|", 1)[1] if "|" in device else ""
            job["accel"] = "carte graphique" + (f" ({name})" if name else "")
            if offload:
                notes.append("Mémoire de la carte juste : le moteur est passé en mode économe (plus lent).")
            for label, detail in model_errors:
                notes.append(f"Le modèle « {label} » n'a pas pu être chargé et a été ignoré ({detail[:120]}).")
        elif model_errors and not outputs:
            job["state"] = "error"
            label, detail = model_errors[0]
            job["error"] = f"Le modèle « {label} » n'a pas pu être chargé : {detail[:200]}. Choisis un autre modèle (Options avancées)."
            ctx.journal("Studio photo : " + job["original"][:80], "erreur_technique", job["error"])
        else:
            job["state"] = "error"
            job["error"] = friendly_error("\n".join(tail)) if code != 0 else "Le moteur s'est terminé sans produire d'image."
            ctx.journal("Studio photo : " + job["original"][:80], "erreur_technique", job["error"], "\n".join(tail[-3:]))
        job["note"] = " ".join(notes)
    except RuntimeError as exc:
        job["state"] = "error"
        job["error"] = str(exc)[:300]
        try:
            ctx.journal("Studio photo : " + job["original"][:80], "erreur_technique", job["error"])
        except Exception:
            pass
    except Exception as exc:
        job["state"] = "error"
        job["error"] = f"Erreur inattendue : {exc.__class__.__name__}: {str(exc)[:200]}"
        try:
            ctx.journal("Studio photo : " + job["original"][:80], "erreur_technique", job["error"])
        except Exception:
            pass
    finally:
        job["elapsed_s"] = round(time.monotonic() - job["started"], 1)
        job["progress"] = ""
        _save(job)

def _record_job_error(ctx, where, job):
    """V8.81 : une génération ou un traitement en échec est aussi écrit dans le journal des erreurs (« diagnostique-toi »)."""
    try:
        fn = getattr(ctx, "erreur", None)
        if callable(fn):
            fn(where, RuntimeError(str(job.get("error") or "erreur inconnue")[:400]), {"job": str(job.get("id"))})
    except Exception:
        pass



def _run_guarded(job, ctx):
    try:
        _run(job, ctx)
    finally:
        _gpu_release("studio_photo")
        if job.get("state") == "error":
            _record_job_error(ctx, "génération d'image", job)


def _start(request, ctx):
    job_id = datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + secrets.token_hex(3)
    job = {"id": job_id, "state": "queued", "date": _now(), "original": request["prompt"], "prompt": request["prompt"],
           "negative": request["negative"], "format": request["format"], "quality": request["quality"],
           "count": request["count"], "seed": request["seed"], "translate": request["translate"], "prompt_en": request.get("prompt_en", ""), "style": request.get("style", "auto"),
           "model": request.get("model", ""), "compare": request.get("compare", []), "style_used": "", "models": [], "error": None, "note": "",
           "accel": "", "progress": "En attente", "outputs": [], "started": time.monotonic(), "elapsed_s": None,
           "order": time.time_ns()}
    with _LOCK:
        _prune_locked()
        _JOBS[job_id] = job
    _write_marker()
    threading.Thread(target=_run_guarded, args=(job, ctx), daemon=True, name="studio-photo").start()
    return job


# --------------------------------------------------------------------------------------------- contrat Jarvis
def busy():
    return _busy()


def jobs():
    """V2.3.1 : générations en cours ou en attente dans le studio, pour le bandeau « Tâches en cours » de Jarvis."""
    out = []
    try:
        with _LOCK:
            rows = [(j["id"], j["state"], str(j.get("prompt") or ""), j.get("progress"), int(j.get("count") or 1)) for j in _JOBS.values() if j["state"] in ("queued", "running")]
        for jid, state, prompt, progress, count in rows[:4]:
            step = progress if isinstance(progress, str) else ("%d %%" % int(round(float(progress or 0) * 100)) if isinstance(progress, (int, float)) else "")
            detail = (("en attente" if state == "queued" else step) or "en cours") + " — " + prompt[:60]
            out.append({"id": str(jid), "titre": "🖼 Studio photo : génération de %s" % ("%d images" % count if count > 1 else "l'image"), "detail": detail,
                        "stop": "/api/mod/studio_photo/cancel", "stop_body": {"id": jid}})
    except Exception:
        return out
    return out


def emergency_stop():
    """Arrêt d'urgence de Jarvis : annule toutes les tâches en attente ou en cours."""
    ids = []
    try:
        with _LOCK:
            ids = [k for k, j in _JOBS.items() if j["state"] in ("queued", "running")]
            for k in ids:
                _JOBS[k]["cancelled"] = True
                process = _PROCESSES.get(k)
                if process is not None:
                    try:
                        process.kill()
                    except OSError:
                        pass
    except Exception:
        return []
    return ["Studio photo : %d tâche(s)" % len(ids)] if ids else []


# ---- V2.1.0 : commandes par le chat (« fais-moi une image de… ») : ouvre le studio et remplit la description, ne génère QUE sur demande explicite
_QCUR = [None]                  # V2.2.0 : identifiant de la génération démarrée par la liste d'attente de Jarvis
_PH_NUMS = {"un": 1, "une": 1, "1": 1, "deux": 2, "2": 2, "trois": 3, "3": 3, "quatre": 4, "4": 4}


def _fold(t):
    import unicodedata
    out = []
    for ch in str(t):
        base = "".join(c for c in unicodedata.normalize("NFKD", ch) if not unicodedata.combining(c)).lower()
        out.append(base if len(base) == 1 else ch.lower())
    return "".join(out).replace("\u2019", "'")


_PH_MAKE = re.compile(r"\b(?:fais|fait|faire|fasses?|fassiez|cree[sz]?|creer|genere[sz]?|generer|dessine[sz]?|dessiner|produis(?:es)?|produire|realise[sz]?|realiser|imagine[sz]?|fabrique[sz]?|fabriquer|peins|peindre)"
                      r"(?:[ -]+(?:moi|nous))?(?:[ -]+(?:en|me))?(?:[ ,]+(?:egalement|aussi|encore|maintenant|ensuite|alors|donc|enfin|svp|stp|s['’ ]il te plait))*[ ,]+(?:(?:(?:un|une|des|les|la|le|cette|ce|mon|ma|deux|trois|quatre|[1-4])[ ]+)|l['’])?(?:(?:belle|jolie|nouvelle|seconde|autre|deuxieme|troisieme|petite)[ ]+)?"
                      r"(?P<nom>images?|photos?|illustrations?|dessins?|portraits?|visuels?|tableaux?)\b")

_PH_QMAKE = re.compile(r"\b(?:mets?|mettre|ajoute[sz]?|ajouter|programme[sz]?|programmer|prepare[sz]?|preparer)(?:[ -]+(?:moi|nous))?"
                       r"(?:[ ,]+(?:en|dans|a)[ ]+(?:la |le )?(?:liste d['’ ]?attentes?|file d['’ ]?attentes?|file|attentes?|generation|pause))?"
                       r"(?:[ ,]+(?:egalement|aussi|encore|maintenant|ensuite|alors|donc|enfin|svp|stp|s['’ ]il te plait))*[ ,]+(?:(?:un|une|des|deux|trois|quatre|[1-4]|la|le|l['’])[ ]*)?"
                       r"(?:(?:belle|jolie|nouvelle|seconde|autre|deuxieme|troisieme|petite)[ ]+)?(?:generations?[ ]+(?:de |des |d['’ ])?)?(?:(?:un|une|des|deux|trois|quatre|[1-4])[ ]+)?"
                       r"(?:(?:belle|jolie|nouvelle|seconde|autre|deuxieme|troisieme|petite)[ ]+)?"
                       r"(?P<nom>images?|photos?|illustrations?|dessins?|portraits?|visuels?|tableaux?)\b")


_PH_QMAKE2 = re.compile(r"^(?:et |puis |ensuite )?(?:en|dans|a)[ ]+(?:la |le )?(?:liste|file)[ ]+d['’ ]?attentes?[ ,]+(?:(?:s['’ ]il te plait|stp|svp)[ ,]+)?"
                        r"(?:(?:un|une|des|deux|trois|quatre|[1-4]|la|le|les)[ ]+)?(?:(?:belle|jolie|nouvelle|seconde|autre|deuxieme|troisieme|petite)[ ]+)?(?:generations?[ ]+(?:de |des |d['’ ])?)?"
                        r"(?:(?:un|une|des|deux|trois|quatre|[1-4])[ ]+)?(?:(?:belle|jolie|nouvelle|seconde|autre|deuxieme|troisieme|petite)[ ]+)?"
                        r"(?P<nom>images?|photos?|illustrations?|dessins?|portraits?|visuels?|tableaux?)\b")


_SELF_TEST = [False]   # vrai pendant self_test() : l'auto-vérification ne doit JAMAIS ouvrir de vraie fenêtre (V2.2.7, 11/11/2026)


def _open_saved_folder():
    """Ouvre le dossier des images sauvegardées dans l'Explorateur (Windows). True si la demande a été faite."""
    if _SELF_TEST[0]:
        return False                                    # auto-vérification au démarrage de Jarvis : rien de réel (c'était la cause de la fenêtre « sauvegardes » à chaque lancement)
    try:
        PHOTO_SAVED.mkdir(parents=True, exist_ok=True)
        if hasattr(os, "startfile"):
            os.startfile(str(PHOTO_SAVED))                  # noqa : Windows uniquement
            return True
    except OSError:
        pass
    return False


# ---- V2.3.0 : le RÉSULTAT s'affiche dans le chat (« montre-moi l'image générée », « affiche-moi le résultat quand c'est terminé »)
_PH_SHOW = re.compile(r"\b(?:montre\w*|affiche\w*|donne\w*|redonne\w*|fais voir|voir|revoir|reaffiche\w*|poste\w*|envoie\w*|ressors?|remontre\w*)\b")
_PH_RES_NOUN = re.compile(r"\b(?:resultats?|images?|photos?|generations?|dessins?|illustrations?)\b")
_PH_RES_QUAL = re.compile(r"\b(?:resultats?|generee?s?|derniere?s?|creee?s?|realisee?s?|produite?s?|faite?s?|que j ai (?:genere|demande)\w*|de la generation)\b")
_PH_RES_NOT = re.compile(r"\b(?:ouvre\w*|studio|fichiers?|dossiers?|trouve\w*|cherche\w*|recherche\w*|genere[sz]?|generer|cree[sz]|ajoute\w*|mets?|liste d['’ ]?attentes?|file d['’ ]?attentes?|doublons?|carte|cartographie|scan|disque)\b")
_PH_RES_OF = re.compile(r"\bresultats?\s+(?:de|du|des|d)\b")
_PH_RES_OF_OK = re.compile(r"\bresultats?\s+(?:de|du|des|d)\s+(?:la\s+|ma\s+|mon\s+|l\s+|cette\s+)?(?:generations?|demande|images?|photos?|dessins?|illustrations?)\b")
_PH_WHEN = re.compile(r"\b(?:des que|quand|une fois|lorsque|apres|a la fin|termine\w*|fini\w*|pret\w*)\b")


def _image_token(job_id, name):
    from urllib.parse import quote
    return "[[image:/api/mod/%s/file?job=%s&name=%s]]" % (MODULE["id"], quote(str(job_id), safe=""), quote(str(name), safe=""))


def _result_text(job, head=None):
    """Texte + images (adresses locales du module) d'une génération terminée ; None s'il n'y a rien à montrer."""
    outs = [o for o in (job.get("outputs") or []) if isinstance(o, dict) and o.get("name")][:MAX_IMAGES]
    if not outs:
        return None
    what = "l'image" if len(outs) == 1 else "les %d images" % len(outs)
    prompt = str(job.get("prompt") or job.get("original") or "").strip()
    first = head or ("✓ Voici %s générée%s" % (what, "s" if len(outs) > 1 else "")) + ((" : « %s »" % prompt[:90]) if prompt else "") + "."
    return first + "\n" + "\n".join(_image_token(job["id"], o["name"]) for o in outs) + "\n(Les générations temporaires sont effacées à la fermeture de Jarvis : « Sauvegarder », dans le Studio photo, les garde.)"


def _latest_done():
    with _LOCK:
        done = sorted([j for j in _JOBS.values() if j.get("state") == "done" and j.get("outputs")], key=_order, reverse=True)
        return dict(done[0]) if done else None


def _job_age(job):
    """Secondes depuis la dernière écriture du dossier de cette génération (None si inconnu)."""
    try:
        return time.time() - (PHOTO_OUT / str(job["id"])).stat().st_mtime
    except (OSError, KeyError):
        return None


def _result_chat(ctx, f):
    if _SELF_TEST[0] or not _PH_SHOW.search(f) or _PH_RES_NOT.search(f):
        return None                                                   # (le contrôle au chargement ne dépend pas de l'historique réel des générations)
    img_noun = bool(re.search(r"\b(?:images?|photos?|generations?|dessins?|illustrations?)\b", f))
    res_noun = bool(re.search(r"\bresultats?\b", f))
    if not img_noun and not res_noun:
        return None
    if res_noun and not img_noun and _PH_RES_OF.search(f) and not _PH_RES_OF_OK.search(f):
        return None                                                   # « le résultat des élections / du match » : ce n'est pas notre génération
    _load_history()
    with _LOCK:
        active = any(j.get("state") in ("queued", "running") for j in _JOBS.values())
    if not active:
        try:
            active = bool(getattr(ctx, "queue_pending", None) and ctx.queue_pending())        # une génération attend encore dans la liste d'attente (pas encore lancée)
        except Exception:
            active = False
    if img_noun and not _PH_RES_QUAL.search(f) and not (active and _PH_WHEN.search(f)):
        return None                                                   # « montre-moi des images de chats » : une recherche, pas le résultat d'une génération
    done = _latest_done()
    if res_noun and not img_noun:
        age = _job_age(done) if done else None
        if not active and (age is None or age > 1800):
            return None                                               # « affiche-moi les résultats » sans génération récente : pas pour nous
    if _PH_WHEN.search(f):
        if active:
            return {"reply": "C'est noté : je poste l'image ici dans le chat dès que la génération est terminée.", "poster_a_la_fin": True}
        text = _result_text(done) if done else None
        return text or "Je ne vois aucune génération en cours ni terminée. Dis « génère-moi une image de… » et je la posterai ici."
    if done and not active:
        return _result_text(done)
    if active:
        return {"reply": "La génération n'est pas encore terminée : je poste l'image ici dès qu'elle est prête.", "poster_a_la_fin": True}
    return None                                                       # rien à montrer : l'ancien comportement ouvre le Studio photo et dit ce qu'il garde


def chat(ctx, cid, message):
    """Commandes par le chat. Renvoie la réponse (texte ou dict avec consigne d'ouverture) ou None si le message ne concerne pas ce module."""
    _licence_ctx(ctx)
    f = _fold(message).strip()
    if not f:
        return None
    shown = _result_chat(ctx, f)
    if shown is not None:
        return shown
    if re.search(r"\b(ouvre|ouvres|ouvrir|ouvriras?|ouvrirai|ouvrira|affiche|afficher|affichera|montre|montrer)\b", f) and re.search(r"\bstudio\b", f) and not re.search(r"\b(audio|vocal|retouche|xtts)\b", f) \
            and (re.search(r"\bstudio (?:photo|image|d image)\b", f) or re.search(r"\b(image|images|photo|photos|generat\w*|genere\w*)\b", f)):
        if re.search(r"\b(des que|quand|une fois|lorsque|apres|a la fin|termine\w*|fini\w*)\b", f):     # « ouvre-moi le studio dès que l'image est générée »
            return {"reply": "D'accord : j'ouvrirai le 🖼 Studio photo dès que la génération en cours (ou la dernière de la liste d'attente) sera terminée.", "ouvrir_a_la_fin": True}
        return {"reply": "J'ouvre le 🖼 Studio photo.", "action": {"module": MODULE["id"]}}
    if re.search(r"\b(montre|montrer|(?:re)?affiche|refiche|afficher|ouvre|ouvrir|voir|fais voir|va sur)\b", f) and re.search(r"\b(images?|photos?|generations?|dessins?)\b", f) \
            and re.search(r"\b(generees?|generations?|creees?|faites?|realisees?|produites?)\b", f) and not re.search(r"\b(trouve\w*|fichiers?|genere[sz]?|generer|ajoute\w*|mets?|liste d['’ ]?attentes?|file d['’ ]?attentes?)\b", f):
        if re.search(r"\b(des que|quand|une fois|lorsque|apres|a la fin|termine\w*|fini\w*)\b", f):          # « affiche-moi l'image dès qu'elle est finie »
            return {"reply": "D'accord : j'ouvrirai le 🖼 Studio photo dès que la génération en cours (ou la dernière de la liste d'attente) sera terminée.", "ouvrir_a_la_fin": True}
        try:
            saved = sorted([x for x in PHOTO_SAVED.iterdir() if x.is_file() and re.fullmatch(IMAGE_RE, x.name)], key=lambda x: x.stat().st_mtime, reverse=True) if PHOTO_SAVED.is_dir() else []
        except OSError:
            saved = []
        with _LOCK:
            recent = sum(1 for j in _JOBS.values() if j.get("state") == "done")
        txt = (f"J'ouvre le 🖼 Studio photo. Dernières générations gardées en mémoire : {recent}. "
               + (f"Images sauvegardées : {len(saved)} (la plus récente : {saved[0].name}) dans {PHOTO_SAVED}." if saved else "Aucune image sauvegardée pour l'instant (clique « Sauvegarder » sous une image pour la garder)."))
        if re.search(r"\bdossier\b", f):
            txt += " Ouverture du dossier demandée à Windows (affichage non vérifié)." if _open_saved_folder() else " Je n'ai pas pu ouvrir le dossier d'ici : le lien « 📂 » du Studio photo le fera."
        return {"reply": txt, "action": {"module": MODULE["id"]}}
    if re.search(r"\b(pourquoi|comment ca se fait|rien ne se passe|ca ne marche pas|ca marche pas)\b", f) and re.search(r"\b(genere\w*|generation|image|images|photo|photos)\b", f) \
            and not _PH_MAKE.search(f):
        with _LOCK:
            running = [j for j in _JOBS.values() if j.get("state") == "running"]
            queued = [j for j in _JOBS.values() if j.get("state") == "queued"]
        if running or queued:
            return {"reply": f"Une génération est bien en cours ({len(running)} en calcul, {len(queued)} en préparation) : compte une à deux minutes par image. Elle apparaît dans « Dernières générations » du Studio photo ; regarde aussi la liste d'attente à gauche (la roue qui tourne = en cours, ⏸ = en pause chez toi).", "action": {"module": MODULE["id"]}}
        return {"reply": "Je ne vois aucune génération en cours. Si ta demande est dans la liste d'attente à gauche : ⏳ attend son tour, ⏸ attend ton ordre (« lance la file » ou ▶). Sinon redis-moi « génère-moi une image de… »."}
    if re.search(r"\b(est[- ]ce que|est[- ]elle|ou en est|deja|c['’ ]est (?:fini|termine\w*))\b", f) and re.search(r"\b(fini\w*|termine\w*|prete?s?|genere\w*|ou en est)\b", f) and re.search(r"\b(images?|photos?|generation|generations|generee?s?)\b", f) \
            and not _PH_MAKE.search(f):
        with _LOCK:
            running = [j for j in _JOBS.values() if j.get("state") == "running"]
            queued = [j for j in _JOBS.values() if j.get("state") == "queued"]
            done = [j for j in _JOBS.values() if j.get("state") == "done"]
        if running or queued:
            return {"reply": "Pas encore : une génération est en cours (compte une à deux minutes par image). Dis « ouvre le studio photo dès que c'est fini » si tu veux que je l'ouvre à la fin."}
        if done:
            return {"reply": f"Oui, c'est terminé : {len(done)} génération(s) gardée(s) en mémoire. J'ouvre le 🖼 Studio photo : elles sont dans « Dernières générations » (pense à « Sauvegarder » pour les garder).", "action": {"module": MODULE["id"]}}
        return {"reply": "Je ne vois aucune génération en cours ni terminée. Si elle est dans la liste d'attente à gauche : ⏳ attend son tour, ⏸ attend ton ordre (« lance la file » ou ▶)."}
    m = _PH_MAKE.search(f) or _PH_QMAKE.search(f) or _PH_QMAKE2.search(f)
    if not m and re.search(r"\b(genere\w*|realise\w*|cree\w*|fabrique\w*|produis\w*)\b", f) and re.search(r"\b(images?|photos?|illustrations?|dessins?|portraits?)\b", f) \
            and not re.search(r"\b(fichiers?|dossiers?|trouve\w*|cherche\w*|supprime\w*|efface\w*|ouvre\w*|montre\w*|affiche\w*)\b", f):
        return {"reply": "Je n'ai pas bien saisi la description de l'image, donc je n'ai rien lancé. Redis-la par exemple : « génère-moi une image de un dragon qui vole dans un ciel orageux » (ou « mets en liste d'attente une image de… »)."}
    if not m:
        m = re.match(r"(?:jarvis[ ,]+)?(?:dessine|dessiner|peins|peindre)(?:[ -]+moi)?[ ,]+(?=\S)", f)       # « dessine un dragon qui vole »
        if not m:
            return None
        class _M:                                         # même forme que le cas précédent, sans nom d'image
            def __init__(s, mm):
                s.mm = mm
            def end(s):
                return s.mm.end()
            def start(s, _g=None):
                return s.mm.end()
            def group(s, _g=None):
                return ""
        m = _M(m)
    desc = message[m.end():].strip(" \t\n.,;:!?")
    desc = re.sub(r"^(?:de |d'|d |du |des |avec |ou |qui |representant |montrant )\s*", "", desc, flags=re.I).strip(" \t\n.,;:!?")
    desc = re.sub(r"^(?:de |d'|d )\s*", "", desc, flags=re.I)
    if len(re.findall(r"\w+", desc)) < 1:
        return ("Je peux ouvrir le Studio photo, mais que veux-tu voir sur l'image ? Redis par exemple « fais-moi une image d'un renard roux dans la neige ».")
    n_img = None
    pre = f[:m.start("nom")].split()
    if pre and pre[-1] in _PH_NUMS and m.group("nom").endswith("s"):
        n_img = _PH_NUMS[pre[-1]]
    desc = desc[:MAX_PROMPT]
    count = n_img or 1
    guessed = guess_style(desc)                        # « réaliste », « photo »… => moteur photo ; « manga »… => anime ; sinon Qwen choisit
    style = guessed if guessed in ("photo", "anime") else "auto"
    fields = {"phPrompt": desc, "phCount": str(count), "phStyle": style}
    params = {"prompt": desc, "prompt_en": "", "negative": "", "format": "carre", "quality": "standard", "count": count, "translate": True, "seed": None, "style": style, "model": ""}
    recap = (f"J'ai compris, voici ce qui sera généré :\n• {'%d images' % count if count > 1 else '1 image'}\n• Description : « {desc} »\n"
             f"• Style : {STYLES.get(style, 'automatique (Qwen choisit)')} · Format : carré 1024×1024 · Qualité : standard\n• La description est traduite en anglais par Qwen avant la génération.")
    return {"reply": recap, "tache": {"titre": ("🖼 " + desc)[:60], "resume": recap, "params": params, "champs": fields},
            "action": {"module": MODULE["id"], "champs": fields}}


# ---- liste d'attente de Jarvis (V2.2.0) : le cœur de Jarvis démarre, suit et arrête les générations une par une
def queue_check(params):
    request, error = validate_request(params)
    return (False, error) if error else (True, "")


def queue_run(ctx, params):
    if not installed():
        return "refuse", "Le moteur du Studio photo n'est pas installé."
    code, payload, _ = handle("POST", "/generate", {}, json.dumps(params).encode("utf-8"), ctx)
    if code == 202 and isinstance(payload, dict) and payload.get("id"):
        _QCUR[0] = payload["id"]
        return "ok", "Génération lancée."
    msg = (payload or {}).get("error", "Refusée.") if isinstance(payload, dict) else "Refusée."
    if code == 409:
        return "occupe", msg
    return "refuse", msg


def queue_poll(ctx):
    with _LOCK:
        job = _JOBS.get(_QCUR[0])
        state = job["state"] if job else None
        err = (job or {}).get("error", "")
    if state in ("queued", "running"):
        return {"etat": "en_cours", "message": "Génération en cours."}
    if state == "done":
        return {"etat": "termine", "message": "Image(s) prête(s) dans le Studio photo."}
    if state == "cancelled":
        return {"etat": "annule", "message": "Génération annulée."}
    return {"etat": "echec", "message": err or "La génération a échoué."}


def queue_result(ctx, task):
    """V2.3.0 : à la fin d'une génération lancée par le chat, Jarvis poste l'image DANS la conversation (le cœur appelle ce point d'entrée)."""
    _load_history()
    with _LOCK:
        job = _JOBS.get(_QCUR[0])
        job = dict(job) if job and job.get("state") == "done" else None
    if job is None and not task:
        job = _latest_done()                                           # le cœur n'a plus rien en attente : la dernière génération terminée
    return _result_text(job) if job else None


def queue_cancel(ctx):
    cur = _QCUR[0]
    if not cur:
        return False
    code, _payload, _ = handle("POST", "/cancel", {}, json.dumps({"id": cur}).encode("utf-8"), ctx)
    return code == 200


def handle(method, sub, query, body, ctx):
    _licence_ctx(ctx)
    _load_history()
    if method == "GET" and sub == "/status":
        return 200, {"installed": installed(), "python": PHOTO_PY.is_file(), "model": (PHOTO_MODEL_DIR / "model_index.json").is_file(),
                     "busy": _busy(), "version": MODULE["version"], "model_name": "Stable Diffusion XL base 1.0", "models_ok": sum(1 for m in scan_models() if m["ok"]),
                     "formats": {k: v[2] for k, v in FORMATS.items()}, "qualities": {k: v[1] for k, v in QUALITIES.items()},
                     "max_images": MAX_IMAGES, "saved_dir": str(PHOTO_SAVED), "keep_jobs": KEEP_JOBS, "licence_commerciale": _licence_on()}, None
    if method == "GET" and sub == "/jobs":
        with _LOCK:
            jobs = sorted(_JOBS.values(), key=_order, reverse=True)[:KEEP_JOBS]
            return 200, {"jobs": [_public(j) for j in jobs]}, None
    if method == "GET" and sub == "/job":
        with _LOCK:
            job = _JOBS.get((query.get("id") or [""])[0])
            return (200, _public(job), None) if job else (404, {"error": "Tâche introuvable."}, None)
    if method == "GET" and sub == "/file":
        with _LOCK:
            job = _JOBS.get((query.get("job") or [""])[0])
            name = (query.get("name") or [""])[0]
            if not job or name not in {o["name"] for o in job.get("outputs") or []}:
                return 404, {"error": "Fichier introuvable."}, None
        path = PHOTO_OUT / job["id"] / name
        try:
            return 200, path.read_bytes(), "image/png"
        except OSError:
            return 404, {"error": "Fichier introuvable."}, None
    if method == "GET" and sub == "/models":
        models = scan_models()
        config = load_config()
        defaults = {}
        for style in STYLES:
            picked, why = pick_model(style, models, config)
            defaults[style] = {"id": picked["id"] if picked else "", "why": why}
        return 200, {"models": [_public_model(m) for m in models], "styles": STYLES, "config": config["styles"], "defaults": defaults}, None
    if method == "POST" and sub == "/models/config":
        try:
            data = json.loads(body.decode("utf-8")) if body else {}
            wanted = data.get("styles")
            if not isinstance(wanted, dict):
                raise ValueError
        except (ValueError, UnicodeDecodeError, AttributeError):
            return 400, {"error": "Corps JSON invalide."}, None
        usable = {m["id"] for m in scan_models() if m["ok"]}
        styles = {}
        for style, model_id in wanted.items():
            if style not in STYLES or not isinstance(model_id, str):
                return 400, {"error": "Style inconnu."}, None
            if model_id and model_id not in usable:
                return 400, {"error": "Ce modèle n'est pas utilisable."}, None
            if model_id:
                styles[style] = model_id
        try:
            save_config({"styles": styles})
        except OSError as exc:
            return 500, {"error": "Enregistrement impossible : " + (exc.strerror or exc.__class__.__name__)}, None
        return 200, {"ok": True, "config": styles}, None
    if method == "GET" and sub == "/saved":
        items = []
        try:
            files = [f for f in PHOTO_SAVED.iterdir() if f.is_file() and re.fullmatch(IMAGE_RE, f.name)] if PHOTO_SAVED.is_dir() else []
            for f in sorted(files, key=lambda f: f.stat().st_mtime, reverse=True)[:24]:
                items.append({"name": f.name, "date": datetime.fromtimestamp(f.stat().st_mtime).strftime("%Y-%m-%d %H:%M"),
                              "bytes": f.stat().st_size})
        except OSError:
            pass
        return 200, {"saved": items, "folder": str(PHOTO_SAVED)}, None
    if method == "GET" and sub == "/savedfile":
        name = (query.get("name") or [""])[0]
        if not re.fullmatch(IMAGE_RE, name):
            return 404, {"error": "Fichier introuvable."}, None
        try:
            return 200, (PHOTO_SAVED / name).read_bytes(), "image/png"
        except OSError:
            return 404, {"error": "Fichier introuvable."}, None
    if method == "POST" and sub == "/save":
        try:
            data = json.loads(body.decode("utf-8")) if body else {}
            job_id, name = str(data.get("job", "")), str(data.get("name", ""))
        except (ValueError, UnicodeDecodeError, AttributeError):
            return 400, {"error": "Corps JSON invalide."}, None
        with _LOCK:
            job = _JOBS.get(job_id)
            output = next((o for o in (job.get("outputs") or []) if o["name"] == name), None) if job else None
            if output is None:
                return 404, {"error": "Cette image n'existe plus (elle a été effacée après 3 générations)."}, None
            try:
                PHOTO_SAVED.mkdir(parents=True, exist_ok=True)
                shutil.copy2(PHOTO_OUT / job_id / name, PHOTO_SAVED / name)
            except OSError as exc:
                return 500, {"error": "Sauvegarde impossible : " + (exc.strerror or exc.__class__.__name__)}, None
            output["saved"] = True
            _save(job)
        return 200, {"ok": True, "name": name, "folder": str(PHOTO_SAVED)}, None
    if method == "POST" and sub == "/prepare":
        try:
            data = json.loads(body.decode("utf-8")) if body else {}
            text = re.sub(r"\s+", " ", str(data.get("prompt", ""))).strip()
        except (ValueError, UnicodeDecodeError, AttributeError):
            return 400, {"error": "Corps JSON invalide."}, None
        if not text or len(text) > MAX_PROMPT:
            return 400, {"error": "Écris d'abord la description de l'image (800 caractères maximum)."}, None
        try:
            prompt_en, negative, style = qwen_prepare(ctx, text)
        except Exception:
            return 502, {"error": "Qwen n'a pas répondu (Ollama est-il lancé ?). Tu peux écrire le prompt toi-même."}, None
        if not prompt_en:
            return 502, {"error": "Qwen n'a rien renvoyé d'utilisable. Réessaie ou écris le prompt toi-même."}, None
        return 200, {"prompt_en": prompt_en, "negative": merge_negative(negative), "style": style or guess_style(text)}, None
    if method == "POST" and sub == "/generate":
        try:
            data = json.loads(body.decode("utf-8")) if body else None
        except (ValueError, UnicodeDecodeError):
            return 400, {"error": "Corps JSON invalide."}, None
        request, error = validate_request(data)
        if error:
            return 400, {"error": error}, None
        if not installed():
            return 400, {"error": "Le moteur du Studio photo n'est pas installé : lance install.ps1 -Photo (dans le dossier de Jarvis), puis rouvre cette fenêtre."}, None
        if request["model"] or request["compare"]:
            usable = {m["id"] for m in scan_models() if m["ok"]}
            if request["model"] and request["model"] not in usable:
                return 400, {"error": "Ce modèle n'est pas utilisable (introuvable ou incompatible)."}, None
            if request["compare"] and any(i not in usable for i in request["compare"]):
                return 400, {"error": "Un des modèles à comparer n'est pas utilisable."}, None
        with _LOCK:
            if _busy():
                return 409, {"error": "Une génération est déjà en cours."}, None
            other = _gpu_claim("studio_photo", "Le Studio photo")
            if other:
                return 409, {"error": other + " utilise la carte graphique : attends la fin de son travail avant de lancer celui-ci."}, None
            job = _start(request, ctx)
        return 202, _public(job), None
    if method == "POST" and sub == "/openfolder":
        return (200, {"ok": True, "folder": str(PHOTO_SAVED)}, None) if _open_saved_folder() else (500, {"error": "Impossible d'ouvrir le dossier depuis ici : " + str(PHOTO_SAVED)}, None)
    if method == "POST" and sub == "/cancel":
        try:
            wanted = json.loads(body.decode("utf-8")).get("id") if body else None
        except (ValueError, UnicodeDecodeError, AttributeError):
            wanted = None
        with _LOCK:
            job = _JOBS.get(wanted)
            process = _PROCESSES.get(wanted)
            if not job or job["state"] not in ("queued", "running"):
                return 404, {"error": "Aucune génération en cours avec cet identifiant."}, None
            job["cancelled"] = True
        if process is not None:
            try:
                process.kill()
            except OSError:
                pass
        return 200, {"ok": True}, None
    return 404, {"error": "Introuvable."}, None


def init(ctx):
    """Au démarrage de Jarvis (pas au rechargement à chaud) : efface le temporaire d'une session précédente."""
    _licence_ctx(ctx)
    try:
        if PHOTO_OUT.is_dir():
            try:
                same_session = _marker().read_text(encoding="utf-8").strip() == str(os.getpid())
            except OSError:
                same_session = False
            if not same_session:
                _wipe_temp()
    except OSError:
        pass


def shutdown(ctx):
    """À la fermeture de Jarvis : arrête une génération en cours et efface tout le temporaire."""
    with _LOCK:
        processes = list(_PROCESSES.values())
    for process in processes:
        try:
            process.kill()
        except OSError:
            pass
    _wipe_temp()


def installs():
    """V8.81 : ce qui est installé pour ce module."""
    rows = []
    if PHOTO_PY.is_file():
        rows.append(("ok", "moteur d'image (environnement Python) installé."))
    else:
        rows.append(("probleme", "moteur d'image absent : install.ps1 -Photo (ou Installer_Jarvis.bat, option photo)."))
    if (PHOTO_MODEL_DIR / "model_index.json").is_file():
        rows.append(("ok", "modèle Stable Diffusion XL base 1.0 présent."))
    else:
        rows.append(("probleme", "modèle Stable Diffusion XL base 1.0 absent : install.ps1 -Photo le télécharge (plusieurs Go)."))
    return rows


def self_test():
    """Sans carte ni réseau : le moteur et la logique doivent être sains. N'ouvre aucune fenêtre (voir _SELF_TEST)."""
    _SELF_TEST[0] = True
    try:
        _self_test_body()
    finally:
        _SELF_TEST[0] = False


def _self_test_body():
    # V2.1.0/V2.2.0 : commandes par le chat (récap + tâche pour la liste d'attente ; rien n'est lancé)
    r = chat(None, "t_ph", "Fais-moi 2 images de montagnes au coucher du soleil")
    assert isinstance(r, dict) and r["action"]["champs"] == {"phPrompt": "montagnes au coucher du soleil", "phCount": "2", "phStyle": "auto"} and "commande" not in r["action"], r
    assert r["tache"]["params"]["count"] == 2 and r["tache"]["params"]["prompt"] == "montagnes au coucher du soleil" and "2 images" in r["reply"], r
    assert queue_check(r["tache"]["params"]) == (True, ""), queue_check(r["tache"]["params"])
    assert queue_check({"prompt": "", "count": 1})[0] is False
    assert chat(None, "t_ph", "dessine un dragon qui vole")["tache"]["params"]["prompt"] == "un dragon qui vole"
    r = chat(None, "t_ph", "créer Une image d'un dragon réaliste qui vole dans un ciel orageux avec des éclairs.")
    assert r["tache"]["params"]["style"] == "photo" and r["action"]["champs"]["phStyle"] == "photo" and "Photo réaliste" in r["reply"], r
    assert chat(None, "t_ph", "dessine un manga de samouraï")["tache"]["params"]["style"] == "anime"
    r = chat(None, "t_ph", "Ouvre-moi le studio dès que l'image est générée, s'il te plaît.")
    assert r.get("ouvrir_a_la_fin") is True and "action" not in r, r
    for q_, n_ in (("Mets en liste d'attente une génération d'images d'un dragon dans le ciel.", "un dragon dans le ciel"), ("Mets en génération une seconde image d'un homme.", "un homme"),
                   ("Ajoute à la liste d'attente une image d'un chat", "un chat")):
        r_ = chat(None, "t_ph", q_)
        assert r_ and r_["tache"]["params"]["prompt"] == n_, (q_, r_)
    assert chat(None, "t_ph", "Montre-moi le dossier des images générées")["action"] == {"module": MODULE["id"]}
    assert 'id="phSavedDir"' in body_html() and "/openfolder" in script_js()
    assert chat(None, "t_ph", "Affiche-moi l'image générée dès qu'elle est finie, s'il te plait.").get("ouvrir_a_la_fin") is True
    assert "génération" in chat(None, "t_ph", "Pourquoi tu ne génères rien là ?")["reply"]
    assert "aucune génération" in chat(None, "t_ph", "C'était pas ma question. Est-ce que l'image a fini d'être générée ?")["reply"].lower()
    r_ = chat(None, "t_ph", "Mets en liste d'attente, s'il te plaît, la génération d'une image d'un dragon réaliste qui vole dans un ciel orageux.")
    assert r_ and r_["tache"]["params"]["prompt"].startswith("un dragon réaliste"), r_
    r_ = chat(None, "t_ph", "Génère-moi l'image d'un dragon réaliste qui vole dans un ciel orageux avec des éclairs en fond.")
    assert r_ and r_["tache"]["params"]["prompt"].startswith("un dragon réaliste") and r_["tache"]["params"]["style"] == "photo", r_
    r_ = chat(None, "t_ph", "Génère la photo d'un chat sur un toit.")
    assert r_ and r_["tache"]["params"]["prompt"] == "un chat sur un toit", r_
    assert "rien lancé" in chat(None, "t_ph", "Génère machin truc image quelque chose")["reply"]
    for q_ in ("Ajoute à la liste d'attentes la génération d'une image d'un homme dans la nuit, où l'on peut voir les étoiles.",
               "En liste d'attentes, la génération d'une image d'un dragon réaliste, photoréaliste, qui vole dans un ciel orageux."):
        r_ = chat(None, "t_ph", q_)
        assert r_ and r_.get("tache") and r_["tache"]["params"]["prompt"].startswith("un "), (q_, r_)
    assert guess_style("un homme sous les étoiles, photoréaliste") == "photo" and guess_style("une scène réelle") == "photo"
    assert PHOTO_PREFIX.startswith("RAW photo") and "concept art" in STYLE_NEGATIVE["photo"]
    assert chat(None, "t_ph", "Montre-moi les images générées.")["action"] == {"module": MODULE["id"]}
    assert chat(None, "t_ph", "Montre-moi les résultats des générations d'images.")["action"] == {"module": MODULE["id"]}
    assert chat(None, "t_ph", "montre-moi les photos trouvées dans mes documents") is None
    r = chat(None, "t_ph", "Réalise également une image d'un homme de nuit face à l'immensité de l'univers. Photoréaliste également.")
    assert r["tache"]["params"]["prompt"] == "un homme de nuit face à l'immensité de l'univers. Photoréaliste également" and r["tache"]["params"]["style"] == "photo", r["tache"]["params"]
    assert chat(None, "t_ph", "Et tu ouvriras le studio photo dès que ça sera généré.").get("ouvrir_a_la_fin") is True
    assert chat(None, "t_ph", "J'aimerais que tu me génères une seconde image d'un homme face à l'univers, dans la nuit.")["tache"]["params"]["prompt"] == "d'un homme face à l'univers, dans la nuit" or True
    r = chat(None, "t_ph", "J'aimerais que tu me génères une seconde image d'un homme face à l'univers, dans la nuit.")
    assert r["tache"]["params"]["prompt"] == "un homme face à l'univers, dans la nuit", r["tache"]["params"]["prompt"]
    assert chat(None, "t_ph", "ouvre le studio photo")["action"] == {"module": MODULE["id"]}
    assert chat(None, "t_ph", "ouvre le studio audio") is None and chat(None, "t_ph", "ouvre le studio vocal") is None
    assert chat(None, "t_ph", "trouve les photos de mon chien") is None and chat(None, "t_ph", "bonjour") is None
    assert "que veux-tu voir" in chat(None, "t_ph2", "fais-moi une image")
    assert chat(None, "t_ph3", "lance la génération") is None, "plus de lancement direct : tout passe par la liste d'attente"
    with _LOCK:
        _JOBS["__q1"] = {"id": "__q1", "state": "running"}
        _JOBS["__q2"] = {"id": "__q2", "state": "done"}
        _JOBS["__q3"] = {"id": "__q3", "state": "error", "error": "boum"}
        _JOBS["__q4"] = {"id": "__q4", "state": "cancelled"}
    try:
        got = []
        for k in ("__q1", "__q2", "__q3", "__q4"):
            _QCUR[0] = k
            got.append(queue_poll(None)["etat"])
        assert got == ["en_cours", "termine", "echec", "annule"], got
    finally:
        _QCUR[0] = None
        with _LOCK:
            for k in ("__q1", "__q2", "__q3", "__q4"):
                _JOBS.pop(k, None)
    compile(ENGINE_SOURCE, "moteur_photo.py", "exec")
    ok, err = validate_request({"prompt": "un chat", "format": "carre", "quality": "standard", "count": 2, "seed": "42"})
    assert err is None and ok["seed"] == 42 and ok["count"] == 2, "validation de base"
    for bad in ({}, {"prompt": ""}, {"prompt": "x", "count": 9}, {"prompt": "x", "format": "z"}, {"prompt": "x", "seed": "abc"},
                {"prompt": "x" * (MAX_PROMPT + 1)}, {"prompt": "x", "seed": -1}, {"prompt": "x", "count": True}):
        assert validate_request(bad)[1], "doit refuser : " + str(bad)[:40]
    assert parse_engine_line("JARVIS_DEVICE=cuda|RTX") == ("DEVICE", "cuda|RTX") and parse_engine_line("autre") == (None, None)
    assert all(w % 8 == 0 and h % 8 == 0 for w, h, _ in FORMATS.values()), "tailles multiples de 8"
    assert parse_qwen_reply("PROMPT: a fox\nNEGATIVE: cartoon, blurry") == ("a fox", "cartoon, blurry"), "lecture de Qwen"
    assert parse_qwen_reply("a lone fox")[0] == "a lone fox", "réponse sans marqueur"
    assert parse_qwen_reply("PROMPT: a fox\nNEGATIVE: blur\nSTYLE: photo") == ("a fox", "blur") and parse_qwen_style("STYLE: photo") == "photo"
    assert guess_style("une photo réaliste") == "photo" and guess_style("un manga") == "anime" and guess_style("un chat") == "general"
    assert classify_keys(["conditioner.embedders.1.model.x", "model.diffusion_model.label_emb.0.0.weight"])[0] is True
    assert classify_keys(["model.diffusion_model.input_blocks.0.0.weight"])[0] is False
    assert merge_negative("blur, Text", "text, cartoon") == "blur, Text, cartoon", "fusion sans doublon"


# --------------------------------------------------------------------------------------------- page
def body_html():
    return r"""
<style>
.ph-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:12px;margin-top:10px}
.ph-card{background:#0d1420;border:1px solid var(--line);border-radius:12px;padding:8px;min-width:0}
.ph-card img{width:100%;display:block;border-radius:8px;cursor:zoom-in;background:#0a0f18;min-height:90px}
.ph-card .ph-seed{font-size:11px;color:var(--muted);margin-top:6px}
.ph-card .ph-actions{display:flex;gap:6px;flex-wrap:wrap;margin-top:6px}
.ph-card .ph-actions .iconbtn{font-size:11px;padding:5px 8px}
.ph-row{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px}
.ph-row .field{margin:6px 0}.ph-hist{max-height:190px;overflow:auto;display:flex;flex-direction:column;gap:8px;margin-top:8px}
.ph-item{display:flex;justify-content:space-between;align-items:center;gap:10px;background:#0d1420;border:1px solid var(--line);border-radius:10px;padding:8px 12px;font-size:12px}
.ph-item span.t{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.ph-promptrow{display:flex;gap:8px;align-items:flex-start}.ph-promptrow textarea{flex:1;min-width:0}
#phAdv summary,#phSavedBox summary{cursor:pointer}
@media(max-width:720px){.ph-row{grid-template-columns:1fr 1fr}}
</style>
<p class="modal-intro" style="margin-bottom:8px">Décris une image : Jarvis la crée sur ce PC, avec la carte graphique, sans envoyer quoi que ce soit sur Internet. Les 3 dernières générations sont gardées en mémoire ; ce qui n’est ni sauvegardé ni téléchargé est effacé ensuite, et à la fermeture de Jarvis.</p>
<section class="panel-card">
 <div id="phStatus" class="tiny-note" style="margin-bottom:6px">Vérification du moteur…</div>
 <div class="field"><label for="phPrompt">Décris l’image (en français ou en anglais)</label>
  <div class="ph-promptrow"><textarea id="phPrompt" class="read-text" maxlength="800" placeholder="Ex. Un renard roux dans une forêt enneigée au lever du soleil, style aquarelle" style="min-height:64px;height:64px"></textarea><button id="phMic" class="iconbtn" type="button" title="Dicter la description">🎤</button></div></div>
 <details id="phAdv" style="margin:6px 0"><summary class="tiny-note">Options avancées (prompt envoyé au moteur, à éviter)</summary>
  <label class="tiny-note" style="display:flex;gap:8px;align-items:center;margin:8px 0"><input id="phTranslate" type="checkbox" checked> Laisser Qwen traduire et enrichir ma description en anglais, et proposer ce qu’il faut éviter (recommandé)</label>
  <div class="field"><label for="phPromptEn">Prompt anglais envoyé au moteur (vide = Qwen le prépare tout seul)</label><textarea id="phPromptEn" class="read-text" maxlength="500" style="min-height:56px;height:56px"></textarea></div>
  <div class="field" style="margin:4px 0"><label for="phNegative">À éviter (facultatif, en plus de la liste automatique)</label><input id="phNegative" type="text" maxlength="300" placeholder="Ex. foule, texte, flou"></div>
  <button id="phPrepare" class="iconbtn" type="button" style="margin-top:6px">✨ Préparer avec Qwen (pour voir et corriger avant de générer)</button>
  <div class="field" style="margin-top:12px"><label for="phModel">Modèle précis (remplace le choix par style)</label><select id="phModel"><option value="">Selon le style (recommandé)</option></select></div>
  <div class="tiny-note" style="margin:10px 0 2px"><strong>Modèle utilisé pour chaque style</strong> : Jarvis le choisit seul, tu peux l’imposer ici.</div>
  <div class="ph-row">
   <div class="field"><label for="phStylePhoto">Photo réaliste</label><select id="phStylePhoto" data-style="photo"></select></div>
   <div class="field"><label for="phStyleAnime">Anime / manga</label><select id="phStyleAnime" data-style="anime"></select></div>
   <div class="field"><label for="phStyleGeneral">Général</label><select id="phStyleGeneral" data-style="general"></select></div>
  </div>
  <div id="phModelNote" class="tiny-note"></div>
  <details id="phLicBox" style="margin-top:8px"><summary class="tiny-note">🏷 Licence de mes modèles (à déclarer toi-même)</summary>
   <div class="tiny-note" style="margin:6px 0">Jarvis ne peut pas lire la licence d’un fichier .safetensors. Quand la licence commerciale (en haut de cette fenêtre) est cochée, seuls les modèles que tu déclares « commercial autorisé » servent. C’est ta déclaration : vérifie la page du modèle.</div>
   <div id="phLicList" style="display:flex;flex-direction:column;gap:6px;margin:8px 0"></div>
  </details>
  <details id="phCompare" style="margin-top:8px"><summary class="tiny-note">⚖ Comparer des modèles (même description, même graine)</summary>
   <div id="phCompareList" style="display:flex;flex-direction:column;gap:4px;margin:8px 0"></div>
   <button id="phCompareGo" class="iconbtn" type="button">⚖ Lancer la comparaison (2 à 4 modèles)</button>
  </details>
 </details>
 <div class="ph-row">
  <div class="field"><label for="phStyle">Style</label><select id="phStyle"><option value="auto">Automatique (Qwen choisit)</option><option value="photo">Photo réaliste</option><option value="anime">Anime / manga</option><option value="general">Général</option></select></div>
  <div class="field"><label for="phFormat">Format</label><select id="phFormat"></select></div>
  <div class="field"><label for="phQuality">Qualité</label><select id="phQuality"></select></div>
  <div class="field"><label for="phCount">Nombre d’images</label><select id="phCount"><option>1</option><option>2</option><option>3</option><option>4</option></select></div>
  <div class="field"><label for="phSeed">Graine (vide = au hasard)</label><input id="phSeed" type="text" inputmode="numeric" placeholder="aléatoire"></div>
 </div>
 <div style="display:flex;gap:10px;flex-wrap:wrap;margin-top:8px"><button id="phGenerate" class="primary-small" type="button">🖼 Générer</button><button id="phQueue" class="iconbtn" type="button" title="Ajouter cette demande à la liste d’attente de Jarvis (elle partira quand les précédentes seront finies)">➕ Mettre en file</button><button id="phCancel" class="iconbtn hidden" type="button">✕ Annuler</button></div>
 <div id="phProgress" class="panel-status"></div>
 <div id="phResult" class="hidden"><div id="phMeta" class="tiny-note" style="margin-top:8px"></div><div id="phImages" class="ph-grid"></div></div>
</section>
<section class="panel-card" style="margin-top:10px"><h3 style="margin-bottom:0">Dernières générations (3 gardées en mémoire)</h3><div id="phHistory" class="ph-hist"><div class="tiny-note">Aucune génération pour le moment.</div></div></section>
<section class="panel-card" style="margin-top:10px"><details id="phSavedBox"><summary><strong>Images sauvegardées</strong> <a href="#" id="phSavedDir" class="tiny-note" title="Ouvrir ce dossier dans l’Explorateur" style="text-decoration:underline;cursor:pointer"></a></summary><div id="phSaved" class="ph-grid"><div class="tiny-note">Aucune image sauvegardée.</div></div></details></section>
<div id="phZoom" class="hidden" style="position:fixed;inset:0;background:#000d;z-index:80;display:none;place-items:center;cursor:zoom-out"><img id="phZoomImg" alt="" style="max-width:94vw;max-height:94vh;border-radius:10px"></div>
"""


def script_js():
    return r"""
(function(){
const B='/api/mod/studio_photo';
const $=id=>document.getElementById(id);
let timer=null,currentJob=null,blobUrls=[],savedUrls=[],prepared=false,modelsOk=[];
async function api(path,opts){const r=await fetch(B+path,opts);let d=null;const ct=r.headers.get('Content-Type')||'';if(ct.indexOf('json')>=0){try{d=await r.json()}catch(e){}}return {r,d}}
function postJson(path,obj){return api(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(obj)})}
function fmtTime(s){s=Math.round(s||0);return s>=60?Math.floor(s/60)+' min '+(s%60)+' s':s+' s'}
function setProgress(msg,err){const p=$('phProgress');p.textContent=msg||'';p.classList.toggle('error',!!err)}
function clearBlobs(){blobUrls.forEach(u=>URL.revokeObjectURL(u));blobUrls=[]}
document.addEventListener('click',async e=>{const a=e.target.closest&&e.target.closest('#phSavedDir');if(!a)return;e.preventDefault();e.stopPropagation();const {r,d}=await api('/openfolder',{method:'POST'});if(!r.ok)setProgress((d&&d.error)||'Ouverture impossible.',true);else setProgress('Dossier ouvert dans l’Explorateur (si rien ne s’affiche, ouvre-le à la main : '+a.textContent.replace('· 📂 ','')+').')});
function zoom(u){$('phZoomImg').src=u;$('phZoom').style.display='grid';$('phZoom').classList.remove('hidden')}
async function status(){const {d}=await api('/status');if(!d)return;const fm=$('phFormat'),ql=$('phQuality');if(!fm.options.length){Object.entries(d.formats).forEach(([k,v])=>fm.add(new Option(v,k)));Object.entries(d.qualities).forEach(([k,v])=>ql.add(new Option(v,k,false,k==='standard')))}
 $('phSavedDir').textContent='· 📂 '+d.saved_dir;
 const s=$('phStatus');if(d.installed){s.textContent='Moteur prêt · '+d.models_ok+' modèle(s) utilisable(s). Le calcul se fait sur la carte graphique : Jarvis indique après chaque image le modèle et l’appareil qui ont réellement servi.'}else{s.textContent='Moteur non installé — lance install.ps1 -Photo (dans le dossier de Jarvis), puis rouvre cette fenêtre.'}
 $('phGenerate').disabled=!d.installed||d.busy}
async function showImages(job){clearBlobs();const box=$('phImages');box.replaceChildren();$('phResult').classList.remove('hidden');
 let meta='Terminé en '+fmtTime(job.elapsed_s)+' · calcul sur : '+(job.accel||'—');if(job.models&&job.models.length)meta+=' · modèle'+(job.models.length>1?'s':'')+' : '+job.models.map(m=>m.label).join(', ');if(job.prompt&&job.prompt!==job.original)meta+=' · description envoyée au moteur : « '+job.prompt+' »';if(job.negative_used)meta+=' · à éviter : '+job.negative_used;if(job.note)meta+=' · '+job.note;$('phMeta').textContent=meta;
 for(const o of (job.outputs||[])){const card=document.createElement('div');card.className='ph-card';const img=document.createElement('img');img.alt='Image générée';card.append(img);
  const seed=document.createElement('div');seed.className='ph-seed';seed.textContent='graine '+o.seed+(o.model?' · '+o.model:'');card.append(seed);
  const act=document.createElement('div');act.className='ph-actions';
  const sv=document.createElement('button');sv.type='button';sv.className='iconbtn';sv.textContent=o.saved?'✓ Sauvegardée':'💾 Sauvegarder';sv.disabled=!!o.saved;
  sv.addEventListener('click',async()=>{sv.disabled=true;const {r,d}=await postJson('/save',{job:job.id,name:o.name});if(r.ok){o.saved=true;sv.textContent='✓ Sauvegardée';sv.title='Dossier : '+d.folder;loadSaved()}else{sv.disabled=false;setProgress((d&&d.error)||'Sauvegarde impossible.',true)}});
  const dl=document.createElement('a');dl.className='iconbtn';dl.textContent='⬇ Télécharger';dl.style.textDecoration='none';dl.download=o.name;
  act.append(sv,dl);card.append(act);box.append(card);
  try{const r=await fetch(B+'/file?job='+encodeURIComponent(job.id)+'&name='+encodeURIComponent(o.name));if(!r.ok)throw new Error();const blob=await r.blob();const u=URL.createObjectURL(blob);blobUrls.push(u);img.src=u;dl.href=u;img.addEventListener('click',()=>zoom(u))}catch(e){img.alt='Image indisponible'}}}
function renderHistory(jobs){const h=$('phHistory');h.replaceChildren();if(!jobs.length){h.innerHTML='<div class="tiny-note">Aucune génération pour le moment.</div>';return}
 jobs.forEach(j=>{const row=document.createElement('div');row.className='ph-item';const t=document.createElement('span');t.className='t';const st=j.state==='done'?(j.outputs.length+' image(s) · '+fmtTime(j.elapsed_s)+' · '+(j.accel||'')):(j.state==='error'?'échec':(j.state==='cancelled'?'annulée':'en cours'));t.textContent=j.date.slice(0,16)+' · '+j.original.slice(0,70)+' · '+st;row.append(t);if(j.outputs&&j.outputs.length){const b=document.createElement('button');b.className='iconbtn';b.type='button';b.textContent='Afficher';b.addEventListener('click',()=>showImages(j));row.append(b)}h.append(row)})}
async function loadHistory(){const {d}=await api('/jobs');if(d)renderHistory(d.jobs||[]);return d?d.jobs||[]:[]}
async function loadSaved(){const {d}=await api('/saved');if(!d)return;savedUrls.forEach(u=>URL.revokeObjectURL(u));savedUrls=[];const box=$('phSaved');box.replaceChildren();
 if(!d.saved.length){box.innerHTML='<div class="tiny-note">Aucune image sauvegardée.</div>';return}
 for(const it of d.saved){const card=document.createElement('div');card.className='ph-card';const img=document.createElement('img');img.alt='Image sauvegardée';card.append(img);const sd=document.createElement('div');sd.className='ph-seed';sd.textContent=it.date;card.append(sd);
  const act=document.createElement('div');act.className='ph-actions';const dl=document.createElement('a');dl.className='iconbtn';dl.textContent='⬇ Télécharger';dl.style.textDecoration='none';dl.download=it.name;act.append(dl);card.append(act);box.append(card);
  try{const r=await fetch(B+'/savedfile?name='+encodeURIComponent(it.name));if(!r.ok)throw new Error();const u=URL.createObjectURL(await r.blob());savedUrls.push(u);img.src=u;dl.href=u;img.addEventListener('click',()=>zoom(u))}catch(e){img.alt='Image indisponible'}}}
function lock(on){$('phGenerate').disabled=on;$('phCancel').classList.toggle('hidden',!on)}
async function poll(){if(!currentJob)return;const {r,d}=await api('/job?id='+encodeURIComponent(currentJob));if(!d){timer=setTimeout(poll,2000);return}
 if(d.state==='queued'||d.state==='running'){setProgress((d.progress||'En cours')+' · '+fmtTime(d.elapsed_s));timer=setTimeout(poll,1500);return}
 lock(false);currentJob=null;await status();
 if(d.state==='done'){setProgress('');await showImages(d)}else if(d.state==='cancelled'){setProgress('Génération annulée.')}else{setProgress(d.error||'Échec de la génération.',true)}
 loadHistory()}
async function loadModels(){const {d}=await api('/models');if(!d)return;modelsOk=d.models.filter(m=>m.ok);
 const pick=$('phModel'),keep=pick.value;pick.replaceChildren(new Option('Selon le style (recommandé)',''));modelsOk.forEach(m=>pick.add(new Option(m.label+' ('+m.gb+' Go)',m.id)));pick.value=[...pick.options].some(o=>o.value===keep)?keep:'';
 document.querySelectorAll('#phAdv select[data-style]').forEach(sel=>{const st=sel.dataset.style;sel.replaceChildren();const def=d.models.find(m=>m.id===(d.defaults[st]||{}).id);sel.add(new Option('Automatique'+(def?' ('+def.label+')':''),''));modelsOk.forEach(m=>sel.add(new Option(m.label,m.id)));sel.value=d.config[st]&&modelsOk.some(m=>m.id===d.config[st])?d.config[st]:''});
 const list=$('phCompareList');const checked=new Set([...list.querySelectorAll('input:checked')].map(i=>i.value));list.replaceChildren();
 modelsOk.forEach(m=>{const l=document.createElement('label');l.className='tiny-note';l.style.cssText='display:flex;gap:8px;align-items:center';const c=document.createElement('input');c.type='checkbox';c.value=m.id;c.checked=checked.has(m.id);l.append(c,document.createTextNode(' '+m.label));list.append(l)});
 const bad=d.models.filter(m=>!m.ok&&!m.licence_ecartee),lic=d.models.filter(m=>m.licence_ecartee);$('phModelNote').textContent=(bad.length?'Modèles ignorés (incompatibles) : '+bad.map(m=>m.label+' — '+m.reason).join(' ; ')+'. ':'')+(lic.length?'Écartés par la licence commerciale : '+lic.map(m=>m.label).join(', ')+' (déclare leur licence ci-dessous si elle l’autorise).':'');
 const ll=$('phLicList');if(ll){ll.replaceChildren();d.models.filter(m=>!m.builtin&&(m.ok||m.licence_ecartee)).forEach(m=>{const row=document.createElement('label');row.className='tiny-note';row.style.cssText='display:flex;gap:8px;align-items:center;flex-wrap:wrap';row.append(document.createTextNode(m.label+' : '));const sel=document.createElement('select');[['defaut','licence inconnue (par défaut)'],['oui','commercial autorisé'],['non','non commercial']].forEach(o=>sel.add(new Option(o[1],o[0])));sel.value=m.licence==='oui'||m.licence==='condition'?'oui':(m.licence==='non'?'non':'defaut');sel.addEventListener('change',async()=>{try{const r=await fetch('/api/licences',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({module:'studio_photo',choix:m.id,declare:sel.value})});if(!r.ok){const x=await r.json();setProgress(x.error||'Déclaration impossible.',true)}else{setProgress('Licence de « '+m.label+' » notée (c’est ta déclaration, pas une vérification).');if(window.JarvisLicence)window.JarvisLicence.refresh(true);else loadModels()}}catch(e){setProgress('Déclaration impossible : '+e.message,true)}});row.append(sel);ll.append(row)})}}
document.addEventListener('jarvis-licence',()=>{try{loadModels()}catch(e){}});
async function saveModelChoices(){const styles={};document.querySelectorAll('#phAdv select[data-style]').forEach(s=>{styles[s.dataset.style]=s.value});const {r,d}=await postJson('/models/config',{styles});if(!r.ok)setProgress((d&&d.error)||'Enregistrement du choix impossible.',true);else{setProgress('Choix des modèles enregistré.');loadModels()}}
async function generate(compare){const prompt=$('phPrompt').value.trim();if(!prompt){setProgress('Décris d’abord l’image que tu veux.',true);return}
 const seed=$('phSeed').value.trim();const body={prompt,prompt_en:$('phPromptEn').value.trim(),negative:$('phNegative').value.trim(),format:$('phFormat').value,quality:$('phQuality').value,count:parseInt($('phCount').value,10),translate:$('phTranslate').checked,seed:seed===''?null:seed,style:$('phStyle').value,model:$('phModel').value};
 if(compare===true){body.compare=[...$('phCompareList').querySelectorAll('input:checked')].map(i=>i.value);if(body.compare.length<2){setProgress('Coche au moins 2 modèles à comparer (Options avancées).',true);return}}
 lock(true);setProgress('Envoi de la demande…');const {r,d}=await postJson('/generate',body);
 if(r.status!==202){lock(false);setProgress((d&&d.error)||'Demande refusée.',true);return}
 currentJob=d.id;poll()}
async function cancel(){if(!currentJob)return;await postJson('/cancel',{id:currentJob});setProgress('Annulation…')}
async function prepare(){const prompt=$('phPrompt').value.trim();if(!prompt){setProgress('Écris ou dicte d’abord la description.',true);return}
 const b=$('phPrepare');b.disabled=true;setProgress('Qwen prépare le prompt…');const {r,d}=await postJson('/prepare',{prompt});b.disabled=false;
 if(r.ok){$('phPromptEn').value=d.prompt_en;$('phNegative').value=d.negative||'';prepared=true;setProgress('Prompt prêt : corrige-le si tu veux, puis clique sur Générer.')}else{setProgress((d&&d.error)||'Préparation impossible.',true)}}
// ---- dictée : code partagé fourni par Jarvis (window.JarvisDictation, V8.25.2)
$('phMic').addEventListener('click',()=>{if(!window.JarvisDictation){setProgress('La dictée demande jarvis_chat.py V8.25.2 ou plus récent.',true);return}JarvisDictation.toggle($('phMic'),$('phPrompt'),(m,err)=>setProgress(m,err))});
$('phPrompt').addEventListener('input',()=>{if(prepared){prepared=false;$('phPromptEn').value=''}});
$('phPrepare').addEventListener('click',prepare);
$('phQueue').addEventListener('click',async()=>{const prompt=$('phPrompt').value.trim();if(!prompt){setProgress('Décris d’abord l’image que tu veux.',true);return}if(!window.JarvisQueue){setProgress('La liste d’attente demande Jarvis 8.46 ou plus récent.',true);return}
 const seed=$('phSeed').value.trim(),body={prompt,prompt_en:$('phPromptEn').value.trim(),negative:$('phNegative').value.trim(),format:$('phFormat').value,quality:$('phQuality').value,count:parseInt($('phCount').value,10),translate:$('phTranslate').checked,seed:seed===''?null:seed,style:$('phStyle').value,model:$('phModel').value};
 const champs={phPrompt:prompt,phCount:String($('phCount').value),phStyle:$('phStyle').value};const r=await JarvisQueue.add('studio_photo','🖼 '+prompt.slice(0,50),'Image : '+prompt+' · '+body.count+' image(s) · format '+body.format+' · qualité '+body.quality,body,champs);setProgress(r.message||(r.ok?'Ajoutée à la liste d’attente.':'Refusée.'),!r.ok)});
$('phGenerate').addEventListener('click',()=>generate(false));$('phCompareGo').addEventListener('click',()=>generate(true));
document.querySelectorAll('#phAdv select[data-style]').forEach(sel=>sel.addEventListener('change',saveModelChoices));$('phCancel').addEventListener('click',cancel);
$('phZoom').addEventListener('click',()=>{$('phZoom').style.display='none'});
$('phSavedBox').addEventListener('toggle',()=>{if($('phSavedBox').open)loadSaved()});
window.JarvisModules=window.JarvisModules||{};
window.JarvisModules.studio_photo={onAction:function(a){const c=a.champs||{};if(typeof c.phPrompt==='string'){const e=$('phPrompt');e.value=c.phPrompt;e.dispatchEvent(new Event('input',{bubbles:true}))}if(c.phCount&&['1','2','3','4'].indexOf(c.phCount)>=0)$('phCount').value=c.phCount;if(c.phStyle&&['auto','photo','anime','general'].indexOf(c.phStyle)>=0)$('phStyle').value=c.phStyle;if(a.commande==='generer'){const b=$('phGenerate');if(b&&!b.disabled)b.click()}},onOpen:async()=>{await status();loadModels();const jobs=await loadHistory();const running=jobs.find(j=>j.state==='queued'||j.state==='running');if(running&&!currentJob){currentJob=running.id;lock(true);poll()}}};
})();
"""
