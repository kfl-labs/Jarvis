"""Studio Retouche photo de Jarvis — module autonome (V1.3.0).

Modifie UNE ZONE d'une image existante (photo réelle ou image générée par IA) sans refaire le reste : on dépose l'image,
on peint la zone à changer, on décrit ce qu'on veut à la place (ou on efface), et seul le contenu de la zone est recalculé
(inpainting Stable Diffusion XL sur la carte graphique, avec les modèles déjà installés pour le Studio photo).
Tout ce qui est hors de la zone (plus un petit bord adouci) reste identique, pixel pour pixel.
V1.3.0 : menus (Sélection, Pinceaux, Réglages, Image), lasso magnétique/polygone/main levée, rectangle/ellipse, pinceaux flou/netteté/doigt/couleur du décor/tampon/éclaircir/assombrir/éponge/correcteur/yeux rouges/pipette, réglages, rotation/miroir/recadrage/redimensionnement, annuler/rétablir, affinage des cheveux.
V1.2.0 : zoom/déplacement, baguette magique, contour réduit/nettoyé, réglages de l'élément, adaptation au décor.
V1.1.0 : moteur de retouche DÉDIÉ (SDXL inpainting 0.1, installé par install.ps1 -Retouche) bien plus cohérent que les
modèles de style, et deuxième image : on y prélève un élément, on le colle sur la première, puis on harmonise les bords.
Les résultats sont TEMPORAIRES (3 retouches gardées, effacées à la fermeture de Jarvis) tant qu'on n'a pas cliqué sur
« Sauvegarder » (copie dans ImageStudio\\retouches). « Télécharger » envoie seulement dans Téléchargements.
Le moteur tourne dans un processus séparé (venv ImageStudio) lancé pour chaque retouche : aucune mémoire de carte n'est
gardée ensuite. Contrat avec Jarvis : voir le commentaire « MODULES » de jarvis_chat.py.
"""
from pathlib import Path
from datetime import datetime
import base64
import binascii
import hashlib
import json
import os
import re
import secrets
import shutil
import struct
import subprocess
import threading
import time

MODULE = {"id": "studio_retouche", "name": "Studio Retouche photo", "icon": "🎨", "version": "1.5.0", "max_body": 48 * 1024 * 1024}
# V8.80 — règle fondamentale 11 (licence commerciale) : ce que ce module utilise et ce que la licence en autorise. Cette déclaration est lue par le cœur de Jarvis (jarvis_chat.py, « RÈGLE FONDAMENTALE 11 ») : badge à côté du titre, case, chat, /api/licences.
MODULE["licence"] = {"alternatives": True, "dynamique": True, "declarations_de": "studio_photo", "composants": [
        {"id": "inpaint", "nom": "Stable Diffusion XL inpainting 0.1 (moteur de retouche dédié)", "licence": "CreativeML Open RAIL++-M", "commercial": "condition",
         "condition": "usage commercial permis, avec les restrictions d'usage de la licence (contenus interdits)"},
        {"id": "sdxl-base", "nom": "Stable Diffusion XL base 1.0", "licence": "CreativeML Open RAIL++-M", "commercial": "condition",
         "condition": "usage commercial permis, avec les restrictions d'usage de la licence (contenus interdits)"}],
                    "note": "Tes propres modèles de style partagent les déclarations du Studio photo : déclare-les une seule fois, là-bas."}


try:                                    # réglages personnels (jarvis_config.py, à la racine du projet) : où ranger les données, quels modèles lire
    import jarvis_config as _CFG
except Exception:                       # module chargé hors du projet : valeurs par défaut sûres
    _CFG = None


def _data_dir(name):
    return _CFG.data_dir(name) if _CFG else Path(__file__).resolve().parent.parent / "data" / name

PHOTO_ROOT = _data_dir("ImageStudio")
PHOTO_PY = PHOTO_ROOT / "venv" / "Scripts" / "python.exe"
PHOTO_MODEL_DIR = PHOTO_ROOT / "modeles" / "sdxl-base-1.0"
INPAINT_DIR = PHOTO_ROOT / "modeles" / "sdxl-inpainting-0.1"   # seul le « unet » de retouche est téléchargé ; le reste vient du SDXL base
INPAINT_ID = "inpaint"
INPAINT_MIN_BYTES = 4_000_000_000
RET_OUT = PHOTO_ROOT / "temp_retouche"        # temporaire : 3 retouches, effacé à la fermeture
RET_SAVED = PHOTO_ROOT / "retouches"           # permanent : uniquement ce que l'utilisateur sauvegarde
KEEP_JOBS = 3
RET_ENGINE = PHOTO_ROOT / "moteur_retouche.py"
PHOTO_CONFIG = PHOTO_ROOT / "modeles_config.json"   # choix de modèles du Studio photo (lu seulement, jamais modifié ici)
MODEL_DIRS = list(_CFG.model_dirs()) if _CFG else []   # dossiers de modèles réglés par l'utilisateur (jarvis_config.json : model_dirs)
RET_TIMEOUT = 1800
MIN_MODEL_BYTES = 1_500_000_000
BUILTIN_ID = "sdxl-base"
MODEL_ID_RE = r"(?:m[0-9a-f]{10}|sdxl-base)"
ID_RE = r"[0-9]{8}_[0-9]{6}_[0-9a-f]{6}"
IMAGE_RE = r"retouche_[0-9]{8}_[0-9]{6}_[0-9a-f]{6}_[0-9]+_s[0-9]+\.png"

QUALITIES = {"rapide": (25, "Rapide (25 étapes)"), "standard": (35, "Standard (35 étapes)"), "fine": (50, "Fine (50 étapes)")}
STRENGTHS = {"legere": (0.60, "Légère : garde les formes et les couleurs d'origine"),
             "normale": (0.85, "Normale : change nettement la zone"),
             "complete": (0.99, "Complète : remplace tout dans la zone")}
MODES = {"replace": "Remplacer par ce que je décris", "erase": "Effacer (combler avec le décor autour)",
         "harmonize": "Harmoniser les bords (après avoir collé un élément)"}
ENGINES = {"auto": "Automatique : moteur dédié s'il est installé (recommandé)", "dedicated": "Moteur dédié de retouche (SDXL inpainting)",
           "style": "Mes modèles de style (moins précis pour la retouche)"}
HARMONIZE_STRENGTH = 0.45
HARMONIZE_PROMPT = "seamless natural blend, consistent lighting, color, shadows and texture, photorealistic"
HARMONIZE_NEGATIVE = "visible seam, cutout edge, sticker, floating object, mismatched lighting, blurry"
DEDICATED_GUIDANCE = 7.5
STYLES = {"photo": "Photo réaliste", "anime": "Anime / manga", "general": "Général"}
STYLE_GUIDANCE = {"photo": 6.0, "anime": 6.5, "general": 7.0}
MAX_IMAGES = 3
MAX_PROMPT = 800
MAX_NEGATIVE = 300
MAX_PROMPT_EN = 500
MAX_PNG_BYTES = 36 * 1024 * 1024
MIN_SIDE = 64
MAX_SIDE = 4096
MAX_PIXELS = 12_000_000
PHOTO_WORDS = ("realvis", "epicrealism", "juggernaut", "realism", "realistic", "reality", "photo", "real")
ANIME_WORDS = ("anime", "manga", "kemono", "illust", "pony", "waifu", "toon", "cartoon")
STYLE_NEGATIVE = {"photo": "cartoon, illustration, painting, drawing, 3d render, cgi, anime",
                  "anime": "photo, realistic, 3d render", "general": ""}
DEFAULT_NEGATIVE = "blurry, low quality, deformed, disfigured, watermark, signature, visible seam, text"
ERASE_PROMPT = "empty clean background, seamless natural continuation of the surrounding scene, nothing else"
ERASE_NEGATIVE = "person, people, hand, arm, object, animal, text, logo, watermark"

TRANSLATE_SYSTEM = (
    "Tu écris des prompts pour retoucher UNE ZONE d'une image avec Stable Diffusion XL (inpainting). "
    "À partir de la demande de l'utilisateur, réponds par EXACTEMENT deux lignes :\n"
    "PROMPT: un seul prompt en anglais décrivant uniquement ce qui doit apparaître DANS la zone retouchée "
    "(pas toute la scène), précis et visuel, 40 mots maximum.\n"
    "NEGATIVE: 5 à 10 éléments en anglais à éviter, séparés par des virgules.\n"
    "Aucune autre ligne, aucune explication, pas de guillemets. Ne change pas le sens de la demande.")

_JOBS = {}
_LOCK = threading.RLock()
_LOADED = [False]
_PROCESSES = {}


# --------------------------------------------------------------------------------------------- moteur (processus séparé)
ENGINE_SOURCE = r'''# Moteur du Studio Retouche photo de Jarvis — écrit automatiquement par le module, ne pas modifier à la main.
import gc, json, os, sys, time, traceback

def say(key, value):
    print("JARVIS_" + key + "=" + str(value), flush=True)

def plan_crop(width, height, bbox):
    """Zone de travail autour de la zone peinte (avec du décor autour pour que l'IA comprenne la scène) et taille de calcul."""
    x0, y0, x1, y1 = bbox
    margin = max(48, int(max(x1 - x0, y1 - y0) * 0.5))
    cx0, cy0, cx1, cy1 = max(0, x0 - margin), max(0, y0 - margin), min(width, x1 + margin), min(height, y1 + margin)
    for _ in range(2):
        cw, ch = cx1 - cx0, cy1 - cy0
        if cw > 4 * ch:
            need = cw // 4 - ch
            cy0, cy1 = max(0, cy0 - need // 2 - 1), min(height, cy1 + need // 2 + 1)
        elif ch > 4 * cw:
            need = ch // 4 - cw
            cx0, cx1 = max(0, cx0 - need // 2 - 1), min(width, cx1 + need // 2 + 1)
    cw, ch = cx1 - cx0, cy1 - cy0
    scale = min(3.0, 1024.0 / max(cw, ch))
    tw = min(1024, max(256, int(round(cw * scale / 8.0)) * 8))
    th = min(1024, max(256, int(round(ch * scale / 8.0)) * 8))
    return (cx0, cy0, cx1, cy1), (tw, th)

def grow_mask(mask):
    """Agrandit un peu la zone peinte (le raccord se fait dans le décor, pas sur le bord exact) ; renvoie (zone agrandie, adoucissement)."""
    from PIL import ImageFilter
    bbox = mask.getbbox()
    size = max(bbox[2] - bbox[0], bbox[3] - bbox[1]) if bbox else 0
    grow = min(20, max(6, int(size * 0.03)))
    grown = mask.filter(ImageFilter.GaussianBlur(grow)).point(lambda v: 255 if v > 10 else 0)
    return grown, max(3.0, grow * 0.6)

def compose(source, result_crop, grown_crop, feather, box):
    """Recolle le résultat dans l'image d'origine : hors de la zone agrandie et adoucie, chaque pixel reste identique."""
    from PIL import Image, ImageFilter
    alpha = grown_crop.filter(ImageFilter.GaussianBlur(feather))
    region = source.crop(box)
    blended = Image.composite(result_crop.convert("RGB"), region, alpha)
    out = source.copy()
    out.paste(blended, (box[0], box[1]))
    return out

def load_model(model, request, torch):
    from diffusers import StableDiffusionXLPipeline
    try:
        from diffusers import StableDiffusionXLInpaintPipeline
    except ImportError:
        raise RuntimeError("La version de diffusers installée est trop ancienne pour la retouche de zone (relance install.ps1 -Photo).")
    if model["kind"] == "inpaint":
        # moteur dédié : unet de retouche (9 canaux) + encodeurs de texte et décodeur d'image du SDXL base déjà installé
        from diffusers import UNet2DConditionModel
        unet = UNet2DConditionModel.from_pretrained(model["path"], subfolder="unet", torch_dtype=torch.float16, variant="fp16",
                                                    use_safetensors=True, local_files_only=True)
        pipe = StableDiffusionXLInpaintPipeline.from_pretrained(request["model_dir"], unet=unet, torch_dtype=torch.float16, variant="fp16",
                                                                use_safetensors=True, local_files_only=True)
        pipe.to("cuda")
        if next(pipe.unet.parameters()).device.type != "cuda":
            raise RuntimeError("Le modèle n'a pas pu être placé sur la carte graphique.")
        pipe.set_progress_bar_config(disable=True)
        return pipe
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
    inpaint = StableDiffusionXLInpaintPipeline.from_pipe(pipe)
    inpaint.set_progress_bar_config(disable=True)
    return inpaint

def main():
    request = json.load(open(sys.argv[1], encoding="utf-8"))
    started = time.time()
    import torch
    if not torch.cuda.is_available():
        say("ERROR", "PyTorch ne voit pas la carte NVIDIA (installation sans CUDA ou pilote absent).")
        return 3
    from PIL import Image
    from PIL.PngImagePlugin import PngInfo
    source = Image.open(request["image"]).convert("RGB")
    mask = Image.open(request["mask"]).convert("L")
    if mask.size != source.size:
        say("ERROR", "Le masque n'a pas la même taille que l'image.")
        return 1
    mask = mask.point(lambda v: 255 if v > 127 else 0)
    bbox = mask.getbbox()
    if not bbox:
        say("ERROR", "Aucune zone n'est peinte : peins d'abord la zone à modifier.")
        return 1
    box, size = plan_crop(source.size[0], source.size[1], bbox)
    crop = source.crop(box)
    grown, feather = grow_mask(mask.crop(box))
    crop_in = crop.resize(size, Image.LANCZOS)
    mask_in = grown.resize(size, Image.LANCZOS).point(lambda v: 255 if v > 127 else 0)
    models = request["models"]
    count = int(request["count"])
    total = count * len(models)
    done = produced = failed = 0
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
                    result = pipe(prompt=request["prompt"], negative_prompt=request["negative"], image=crop_in, mask_image=mask_in,
                                  width=size[0], height=size[1], strength=float(request["strength"]),
                                  num_inference_steps=int(request["steps"]), guidance_scale=float(model.get("guidance") or request["guidance"]),
                                  generator=generator).images[0]
                    break
                except torch.cuda.OutOfMemoryError:
                    if mode != "gpu" or attempt == 2:
                        raise
                    torch.cuda.empty_cache()
                    pipe.enable_model_cpu_offload()
                    mode = "offload"
                    say("FALLBACK", "offload")
            back = result.convert("RGB").resize(crop.size, Image.LANCZOS)
            final = compose(source, back, grown, feather, box)
            info = PngInfo()
            info.add_text("parameters", "retouche de zone | " + request["prompt"] + " | negative: " + request["negative"] + " | seed: " + str(seed)
                          + " | steps: " + str(request["steps"]) + " | strength: " + str(request["strength"]) + " | " + model["label"])
            produced += 1
            name = request["prefix"] + "_" + str(produced) + "_s" + str(seed) + ".png"
            final.save(os.path.join(request["out_dir"], name), pnginfo=info)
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


def inpaint_installed():
    """Le moteur de retouche dédié est-il installé (unet de retouche complet + SDXL base pour le reste) ?"""
    try:
        unet = INPAINT_DIR / "unet" / "diffusion_pytorch_model.fp16.safetensors"
        return installed() and (INPAINT_DIR / "unet" / "config.json").is_file() and unet.is_file() and unet.stat().st_size >= INPAINT_MIN_BYTES
    except OSError:
        return False


def png_size(data):
    """(largeur, hauteur) d'un PNG lu dans son en-tête, ou None si ce n'est pas un PNG valide."""
    if not isinstance(data, (bytes, bytearray)) or len(data) < 33 or data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        return None
    width, height = struct.unpack(">II", data[16:24])
    return (width, height) if width and height else None


def decode_png(text, label):
    """Décode une image PNG envoyée en base64. Renvoie (octets, (l, h), None) ou (None, None, message)."""
    if not isinstance(text, str) or not text:
        return None, None, f"{label} manquante."
    if text.startswith("data:"):
        text = text.partition(",")[2]
    if len(text) > MAX_PNG_BYTES * 4 // 3 + 16:
        return None, None, f"{label} trop volumineuse."
    try:
        data = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError):
        return None, None, f"{label} illisible."
    size = png_size(data)
    if size is None:
        return None, None, f"{label} : ce n'est pas un PNG valide."
    if not MIN_SIDE <= min(size) or max(size) > MAX_SIDE or size[0] * size[1] > MAX_PIXELS:
        return None, None, f"{label} : taille non acceptée (de {MIN_SIDE} à {MAX_SIDE} pixels de côté, 12 millions de pixels au plus)."
    return data, size, None


# ---- modèles : mêmes règles que le Studio photo (lecture seule de l'en-tête des fichiers, aucun chargement)
_HEADER_CACHE = {}


def read_safetensors_keys(path):
    with open(path, "rb") as handle:
        size = struct.unpack("<Q", handle.read(8))[0]
        if not 2 <= size <= 64 * 1024 * 1024:
            raise ValueError("en-tête invalide")
        header = json.loads(handle.read(size).decode("utf-8"))
    return [key for key in header if key != "__metadata__"]


def classify_keys(keys):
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


def _scan_models_raw():
    models = [{"id": BUILTIN_ID, "label": "Stable Diffusion XL base 1.0", "kind": "diffusers", "path": str(PHOTO_MODEL_DIR),
               "style": "general", "ok": installed(), "reason": "" if installed() else "non installé", "gb": 7.0, "builtin": True}]
    seen = set()
    try:
        skip = PHOTO_MODEL_DIR.resolve()
    except OSError:
        skip = None
    for base in list(MODEL_DIRS) + [PHOTO_ROOT / "modeles"]:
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
        return {k: v for k, v in (styles or {}).items() if k in STYLES and isinstance(v, str)}
    except (OSError, ValueError, AttributeError):
        return {}


def pick_model(style, models):
    """Modèle pour un style : celui que tu as imposé dans le Studio photo, sinon le mieux classé, sinon SDXL base."""
    usable = {m["id"]: m for m in models if m["ok"]}
    chosen = load_config().get(style)
    if chosen in usable:
        return usable[chosen], "choisi dans le Studio photo"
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
    mode = data.get("mode", "replace")
    if mode not in MODES:
        return None, "Mode inconnu."
    prompt = data.get("prompt") or ""
    if not isinstance(prompt, str):
        return None, "Description invalide."
    prompt = re.sub(r"\s+", " ", prompt).strip()
    if mode == "replace" and not prompt:
        return None, "Décris ce qui doit apparaître dans la zone peinte."
    if len(prompt) > MAX_PROMPT:
        return None, f"La description est trop longue ({MAX_PROMPT} caractères maximum)."
    negative = data.get("negative") or ""
    if not isinstance(negative, str) or len(negative) > MAX_NEGATIVE:
        return None, f"« À éviter » est trop long ({MAX_NEGATIVE} caractères maximum)."
    strength = data.get("strength", "normale" if mode == "replace" else "complete")
    if strength not in STRENGTHS:
        return None, "Intensité inconnue."
    engine = data.get("engine", "auto")
    if engine not in ENGINES:
        return None, "Moteur de retouche inconnu."
    quality = data.get("quality", "standard")
    if quality not in QUALITIES:
        return None, "Qualité inconnue."
    count = data.get("count", 1)
    if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= MAX_IMAGES:
        return None, f"Nombre de variantes : entre 1 et {MAX_IMAGES}."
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
    style = data.get("style", "photo")
    if style not in STYLES:
        return None, "Style inconnu."
    model = data.get("model") or ""
    if not isinstance(model, str) or (model and not re.fullmatch(MODEL_ID_RE, model)):
        return None, "Modèle inconnu."
    image, image_size, error = decode_png(data.get("image"), "L'image")
    if error:
        return None, error
    mask, mask_size, error = decode_png(data.get("mask"), "La zone peinte")
    if error:
        return None, error
    if mask_size != image_size:
        return None, "La zone peinte n'a pas la même taille que l'image."
    return {"mode": mode, "engine": engine, "prompt": prompt, "negative": negative.strip(), "strength": strength, "quality": quality, "count": count,
            "seed": seed, "translate": translate, "prompt_en": re.sub(r"\s+", " ", prompt_en).strip(), "style": style, "model": model,
            "image_bytes": image, "mask_bytes": mask, "size": list(image_size)}, None


def parse_qwen_reply(text):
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
    seen, out = set(), []
    for part in parts:
        for item in str(part or "").split(","):
            item = item.strip()
            if item and item.lower() not in seen:
                seen.add(item.lower())
                out.append(item)
    return ", ".join(out)


def qwen_prepare(ctx, text):
    reply = ctx.ask_llm(TRANSLATE_SYSTEM, text, 200, 90)
    return parse_qwen_reply(reply)


def parse_engine_line(line):
    match = re.fullmatch(r"JARVIS_([A-Z]+)=(.*)", line.strip())
    return (match.group(1), match.group(2)) if match else (None, None)


def friendly_error(tail_text):
    low = tail_text.lower()
    if "out of memory" in low:
        return "Mémoire de la carte insuffisante, même en mode économe. Ferme les autres programmes qui utilisent la carte ou retouche une image plus petite."
    if "no module named" in low:
        return "Le moteur n'est pas complètement installé. Relance install.ps1 -Photo."
    if "ne voit pas la carte" in low or "cuda" in low and "not available" in low:
        return "PyTorch ne voit pas la carte NVIDIA. Relance install.ps1 -Photo et envoie-moi ses dernières lignes."
    if "local_files_only" in low or "model_index" in low or "does not appear to have a file named" in low:
        return "Les fichiers du modèle sont incomplets. Relance install.ps1 -Photo pour les télécharger."
    return "Le moteur a échoué : " + (tail_text.strip().splitlines()[-1][:260] if tail_text.strip() else "aucun détail")


_FIELDS = ("id", "state", "date", "original", "prompt", "negative", "mode", "strength", "quality", "count", "seed", "error", "note",
           "accel", "progress", "outputs", "negative_used", "models", "size")


def _public(job):
    elapsed = job.get("elapsed_s")
    if job["state"] in ("queued", "running"):
        elapsed = round(time.monotonic() - job["started"], 1)
    return {k: job.get(k) for k in _FIELDS} | {"elapsed_s": elapsed or 0}


def _save(job):
    try:
        folder = RET_OUT / job["id"]
        folder.mkdir(parents=True, exist_ok=True)
        data = {k: job.get(k) for k in _FIELDS + ("elapsed_s", "order")}
        (folder / "job.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass


def _load_history():
    with _LOCK:
        if _LOADED[0]:
            return
        _LOADED[0] = True
        try:
            folders = sorted((f for f in RET_OUT.iterdir() if f.is_dir() and re.fullmatch(ID_RE, f.name)), reverse=True)[:KEEP_JOBS * 3] if RET_OUT.is_dir() else []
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
                data["error"] = "Interrompu : Jarvis a été fermé pendant la retouche."
            data["started"] = time.monotonic()
            _JOBS[data["id"]] = data
        _prune_locked(KEEP_JOBS)


def _delete_job(job_id):
    if not re.fullmatch(ID_RE, str(job_id)):
        return
    try:
        folder = (RET_OUT / job_id).resolve()
        if folder.parent == RET_OUT.resolve() and folder.is_dir():
            shutil.rmtree(folder, ignore_errors=True)
    except OSError:
        pass


def _marker():
    return RET_OUT / ".session"


def _write_marker():
    try:
        RET_OUT.mkdir(parents=True, exist_ok=True)
        _marker().write_text(str(os.getpid()), encoding="utf-8")
    except OSError:
        pass


def _wipe_temp():
    """Efface toutes les retouches temporaires (le dossier des sauvegardes n'est jamais touché)."""
    try:
        if not RET_OUT.is_dir():
            return
        for folder in RET_OUT.iterdir():
            if folder.is_dir() and re.fullmatch(ID_RE, folder.name):
                shutil.rmtree(folder, ignore_errors=True)
        _marker().unlink(missing_ok=True)
    except OSError:
        pass


def _order(job):
    return (job.get("order") or 0, job["id"])


def _prune_locked(keep=KEEP_JOBS - 1):
    done = sorted((j for j in _JOBS.values() if j["state"] not in ("queued", "running")), key=_order, reverse=True)
    for job in done[keep:]:
        _JOBS.pop(job["id"], None)
        _delete_job(job["id"])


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


def _unique_target(folder, name):
    """Chemin libre dans `folder` : jamais d'écrasement (suffixe -2, -3…)."""
    target = folder / name
    stem, suffix, n = Path(name).stem, Path(name).suffix, 2
    while target.exists():
        target = folder / f"{stem}-{n}{suffix}"
        n += 1
    return target


def _same_content(a, b):
    try:
        return a.stat().st_size == b.stat().st_size and hashlib.sha1(a.read_bytes()).digest() == hashlib.sha1(b.read_bytes()).digest()
    except OSError:
        return False


# --------------------------------------------------------------------------------------------- tâche
def _fail(job, ctx, message, detail=""):
    job["state"] = "error"
    job["error"] = message[:300]
    try:
        if detail:
            ctx.journal("Studio Retouche : " + job["original"][:80], "erreur_technique", job["error"], detail)
        else:
            ctx.journal("Studio Retouche : " + job["original"][:80], "erreur_technique", job["error"])
    except Exception:
        pass


def _run(job, ctx):
    folder = RET_OUT / job["id"]
    try:
        folder.mkdir(parents=True, exist_ok=True)
        job["state"] = "running"
        job["progress"] = "Préparation"
        (folder / "source.png").write_bytes(job.pop("_image"))
        (folder / "mask.png").write_bytes(job.pop("_mask"))
        notes = []
        user_text = job["prompt"]          # ce que tu as écrit (job["original"] est le titre affiché dans l'historique)
        qwen_negative = ""
        if job["mode"] == "erase":
            final, qwen_negative = (job.get("prompt_en") or ERASE_PROMPT), ERASE_NEGATIVE
            if job["prompt"] and not job.get("prompt_en"):
                notes.append("Mode effacement : la description est ignorée, la zone est comblée avec le décor.")
        elif job["mode"] == "harmonize" and not job["prompt"] and not job.get("prompt_en"):
            final, qwen_negative = HARMONIZE_PROMPT, HARMONIZE_NEGATIVE
        elif job.get("prompt_en"):
            final = job["prompt_en"]
        elif job["translate"]:
            job["progress"] = "Qwen prépare la description en anglais"
            final = user_text
            try:
                text, qwen_negative = qwen_prepare(ctx, user_text)
                if text:
                    final = text[:MAX_PROMPT_EN]
                else:
                    notes.append("Qwen n'a rien renvoyé : ta description est utilisée telle quelle.")
            except Exception:
                notes.append("Qwen n'a pas répondu : ta description est utilisée telle quelle (en anglais, le résultat est meilleur).")
        else:
            final = user_text
        job["prompt"] = final
        dedicated = job["engine"] == "dedicated" or (job["engine"] == "auto" and inpaint_installed())
        if dedicated and not inpaint_installed():
            raise RuntimeError("Le moteur de retouche dédié n'est pas installé : lance install.ps1 -Retouche, ou choisis « Mes modèles de style » (Options avancées).")
        if dedicated:
            chosen = {"id": INPAINT_ID, "label": "SDXL inpainting 0.1 (moteur dédié)", "kind": "inpaint", "path": str(INPAINT_DIR), "style": "general"}
            notes.append("Moteur de retouche dédié.")
        else:
            models = scan_models()
            by_id = {m["id"]: m for m in models if m["ok"]}
            if job["engine"] == "auto":
                notes.append("Moteur dédié non installé (install.ps1 -Retouche) : un de tes modèles de style est utilisé, résultat moins cohérent.")
            if job.get("model") and job["model"] in by_id:
                chosen = by_id[job["model"]]
                notes.append("Modèle imposé par toi : " + chosen["label"] + ".")
            else:
                if job.get("model"):
                    notes.append("Le modèle demandé n'est plus disponible : choix automatique.")
                chosen, why = pick_model(job["style"], models)
                if chosen is None:
                    raise RuntimeError("Aucun modèle utilisable : relance install.ps1 -Photo.")
                notes.append(f"Style {STYLES[job['style']].lower()} → modèle {chosen['label']} ({why}).")
        job["models"] = [{"id": chosen["id"], "label": chosen["label"]}]
        job["progress"] = "Libération de la mémoire de la carte"
        if not ctx.unload_llm():
            notes.append("Qwen n'a pas pu être déchargé (Ollama indisponible ?) : la carte est peut-être partagée.")
        release = getattr(ctx, "release_whisper", None)
        if callable(release):
            release()
        if job.get("cancelled"):
            job["state"], job["error"] = "cancelled", "Retouche annulée."
            return
        RET_ENGINE.parent.mkdir(parents=True, exist_ok=True)
        RET_ENGINE.write_text(ENGINE_SOURCE, encoding="utf-8")
        negative = merge_negative(job["negative"], qwen_negative, STYLE_NEGATIVE.get(job["style"], ""), DEFAULT_NEGATIVE)
        job["negative_used"] = negative
        if job["mode"] == "harmonize":
            strength = HARMONIZE_STRENGTH
        elif job["mode"] == "erase":
            strength = STRENGTHS["complete"][0]
        else:
            strength = STRENGTHS[job["strength"]][0]
        guidance = DEDICATED_GUIDANCE if chosen["kind"] == "inpaint" else STYLE_GUIDANCE.get(chosen["style"], 7.0)
        request = {"prompt": final, "negative": negative, "strength": strength, "steps": QUALITIES[job["quality"]][0],
                   "guidance": guidance, "seed": job["seed"], "count": job["count"],
                   "model_dir": str(PHOTO_MODEL_DIR), "out_dir": str(folder), "prefix": "retouche_" + job["id"],
                   "image": str(folder / "source.png"), "mask": str(folder / "mask.png"),
                   "models": [{"id": chosen["id"], "label": chosen["label"], "kind": chosen["kind"], "path": chosen["path"],
                               "guidance": guidance, "karras": chosen["kind"] == "single"}]}
        (folder / "request.json").write_text(json.dumps(request, ensure_ascii=False), encoding="utf-8")
        job["progress"] = "Chargement du modèle et retouche"
        env = dict(os.environ, PYTHONIOENCODING="utf-8", HF_HUB_OFFLINE="1")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        process = subprocess.Popen([str(PHOTO_PY), "-u", str(RET_ENGINE), str(folder / "request.json")], cwd=str(folder),
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                   encoding="utf-8", errors="replace", env=env, creationflags=flags)
        with _LOCK:
            _PROCESSES[job["id"]] = process
            if job.get("cancelled"):          # annulé pendant le lancement : le bouton n'avait encore rien à arrêter
                try:
                    process.kill()
                except OSError:
                    pass
        timer = threading.Timer(RET_TIMEOUT, lambda: process.kill())
        timer.start()
        tail, outputs, device, offload, model_errors = [], [], "", False, []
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
                    seed = rest.partition("|")[0]
                    if re.fullmatch(IMAGE_RE, name) and (folder / name).is_file():
                        outputs.append({"name": name, "seed": int(seed) if seed.isdigit() else None,
                                        "bytes": (folder / name).stat().st_size, "model": chosen["label"]})
                        job["outputs"] = list(outputs)
                elif key == "MODEL":
                    job["progress"] = "Chargement du modèle " + value[:60]
                elif key == "MODELERROR":
                    model_errors.append(value.partition("|")[2])
                elif key == "PROGRESS":
                    job["progress"] = f"Variante {value}"
                elif key == "FALLBACK":
                    offload = True
                elif key == "ERROR":
                    model_errors.append(value)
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
            job["error"] = "Retouche annulée."
        elif code == 0 and outputs and device.startswith("cuda|"):
            job["state"] = "done"
            name = device.split("|", 1)[1] if "|" in device else ""
            job["accel"] = "carte graphique" + (f" ({name})" if name else "")
            if offload:
                notes.append("Mémoire de la carte juste : le moteur est passé en mode économe (plus lent).")
        elif model_errors and not outputs:
            _fail(job, ctx, "La retouche n'a pas pu se faire : " + model_errors[0][:220], "\n".join(tail[-3:]))
        else:
            _fail(job, ctx, friendly_error("\n".join(tail)) if code != 0 else "Le moteur s'est terminé sans produire d'image.", "\n".join(tail[-3:]))
        job["note"] = " ".join(notes)
    except RuntimeError as exc:
        _fail(job, ctx, str(exc))
    except Exception as exc:
        _fail(job, ctx, f"Erreur inattendue : {exc.__class__.__name__}: {str(exc)[:200]}")
    finally:
        job.pop("_image", None)
        job.pop("_mask", None)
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
        _gpu_release("studio_retouche")
        if job.get("state") == "error":
            _record_job_error(ctx, "retouche", job)


def _start(request, ctx):
    job_id = datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + secrets.token_hex(3)
    base_label = "Effacer une zone" if request["mode"] == "erase" else "Harmoniser les bords"
    label = request["prompt"] if request["mode"] == "replace" else (base_label + (" — " + request["prompt"] if request["prompt"] else ""))
    job = {"id": job_id, "state": "queued", "date": _now(), "engine": request["engine"],
           "original": request["prompt"] if request["mode"] == "replace" else label,
           "prompt": request["prompt"], "negative": request["negative"], "mode": request["mode"], "strength": request["strength"],
           "quality": request["quality"], "count": request["count"], "seed": request["seed"], "translate": request["translate"],
           "prompt_en": request.get("prompt_en", ""), "style": request["style"], "model": request.get("model", ""), "models": [],
           "error": None, "note": "", "accel": "", "progress": "En attente", "outputs": [], "started": time.monotonic(), "elapsed_s": None,
           "order": time.time_ns(), "size": request["size"], "_image": request["image_bytes"], "_mask": request["mask_bytes"]}
    with _LOCK:
        _prune_locked()
        _JOBS[job_id] = job
    _write_marker()
    threading.Thread(target=_run_guarded, args=(job, ctx), daemon=True, name="studio-retouche").start()
    return job


# --------------------------------------------------------------------------------------------- contrat Jarvis
def busy():
    return _busy()


def jobs():
    """V1.3.2 : retouches en cours ou en attente, pour le bandeau « Tâches en cours » de Jarvis."""
    out = []
    try:
        with _LOCK:
            rows = [(j["id"], j["state"], str(j.get("original") or j.get("prompt") or ""), j.get("progress")) for j in _JOBS.values() if j["state"] in ("queued", "running")]
        for jid, state, label, progress in rows[:4]:
            step = progress if isinstance(progress, str) else ""
            detail = (("en attente" if state == "queued" else step) or "en cours") + " — " + label[:60]
            out.append({"id": str(jid), "titre": "🪄 Studio retouche : retouche en cours", "detail": detail,
                        "stop": "/api/mod/studio_retouche/cancel", "stop_body": {"id": jid}})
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
    return ["Studio Retouche : %d tâche(s)" % len(ids)] if ids else []


def _json_body(body):
    try:
        data = json.loads(body.decode("utf-8")) if body else {}
        return data if isinstance(data, dict) else None
    except (ValueError, UnicodeDecodeError):
        return None


def handle(method, sub, query, body, ctx):
    _licence_ctx(ctx)
    _load_history()
    if method == "GET" and sub == "/status":
        return 200, {"installed": installed(), "busy": _busy(), "version": MODULE["version"], "models_ok": sum(1 for m in scan_models() if m["ok"]), "inpaint_installed": inpaint_installed(),
                     "engines": ENGINES, "qualities": {k: v[1] for k, v in QUALITIES.items()}, "strengths": {k: v[1] for k, v in STRENGTHS.items()},
                     "modes": MODES, "styles": STYLES, "max_images": MAX_IMAGES, "saved_dir": str(RET_SAVED), "keep_jobs": KEEP_JOBS}, None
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
        try:
            return 200, (RET_OUT / job["id"] / name).read_bytes(), "image/png"
        except OSError:
            return 404, {"error": "Fichier introuvable."}, None
    if method == "GET" and sub == "/models":
        models = scan_models()
        defaults = {}
        for style in STYLES:
            picked, why = pick_model(style, models)
            defaults[style] = {"id": picked["id"] if picked else "", "label": picked["label"] if picked else "", "why": why}
        return 200, {"models": [_public_model(m) for m in models], "defaults": defaults}, None
    if method == "GET" and sub == "/saved":
        items = []
        try:
            files = [f for f in RET_SAVED.iterdir() if f.is_file() and f.suffix.lower() == ".png"] if RET_SAVED.is_dir() else []
            for f in sorted(files, key=lambda f: f.stat().st_mtime, reverse=True)[:24]:
                items.append({"name": f.name, "date": datetime.fromtimestamp(f.stat().st_mtime).strftime("%Y-%m-%d %H:%M"), "bytes": f.stat().st_size})
        except OSError:
            pass
        return 200, {"saved": items, "folder": str(RET_SAVED)}, None
    if method == "GET" and sub == "/savedfile":
        name = (query.get("name") or [""])[0]
        if not re.fullmatch(r"[A-Za-z0-9_\-]{1,120}\.png", name):
            return 404, {"error": "Fichier introuvable."}, None
        try:
            return 200, (RET_SAVED / name).read_bytes(), "image/png"
        except OSError:
            return 404, {"error": "Fichier introuvable."}, None
    if method == "POST" and sub == "/save":
        data = _json_body(body)
        if data is None:
            return 400, {"error": "Corps JSON invalide."}, None
        job_id, name = str(data.get("job", "")), str(data.get("name", ""))
        with _LOCK:
            job = _JOBS.get(job_id)
            output = next((o for o in (job.get("outputs") or []) if o["name"] == name), None) if job else None
            if output is None:
                return 404, {"error": "Cette retouche n'existe plus (elle a été effacée après 3 retouches)."}, None
            source = RET_OUT / job_id / name
            try:
                RET_SAVED.mkdir(parents=True, exist_ok=True)
                existing = RET_SAVED / name
                if existing.exists() and _same_content(existing, source):
                    target = existing
                else:
                    target = _unique_target(RET_SAVED, name)
                    shutil.copy2(source, target)
            except OSError as exc:
                return 500, {"error": "Sauvegarde impossible : " + (exc.strerror or exc.__class__.__name__)}, None
            output["saved"] = True
            _save(job)
        return 200, {"ok": True, "name": target.name, "folder": str(RET_SAVED)}, None
    if method == "POST" and sub == "/prepare":
        data = _json_body(body)
        if data is None:
            return 400, {"error": "Corps JSON invalide."}, None
        text = re.sub(r"\s+", " ", str(data.get("prompt", ""))).strip()
        if not text or len(text) > MAX_PROMPT:
            return 400, {"error": "Écris d'abord ce qui doit apparaître dans la zone (800 caractères maximum)."}, None
        try:
            prompt_en, negative = qwen_prepare(ctx, text)
        except Exception:
            return 502, {"error": "Qwen n'a pas répondu (Ollama est-il lancé ?). Tu peux écrire le prompt toi-même."}, None
        if not prompt_en:
            return 502, {"error": "Qwen n'a rien renvoyé d'utilisable. Réessaie ou écris le prompt toi-même."}, None
        return 200, {"prompt_en": prompt_en, "negative": merge_negative(negative)}, None
    if method == "POST" and sub == "/generate":
        data = _json_body(body)
        if data is None:
            return 400, {"error": "Corps JSON invalide."}, None
        request, error = validate_request(data)
        if error:
            return 400, {"error": error}, None
        if not installed():
            return 400, {"error": "Le moteur d'images n'est pas installé : lance install.ps1 -Photo (Studio photo), puis rouvre cette fenêtre."}, None
        if request["model"] and request["model"] not in {m["id"] for m in scan_models() if m["ok"]}:
            return 400, {"error": "Ce modèle n'est pas utilisable (introuvable ou incompatible)."}, None
        with _LOCK:
            if _busy():
                return 409, {"error": "Une retouche est déjà en cours."}, None
            other = _gpu_claim("studio_retouche", "Le Studio Retouche")
            if other:
                return 409, {"error": other + " utilise la carte graphique : attends la fin de son travail avant de lancer celui-ci."}, None
            job = _start(request, ctx)
        return 202, _public(job), None
    if method == "POST" and sub == "/cancel":
        data = _json_body(body) or {}
        wanted = data.get("id")
        with _LOCK:
            job = _JOBS.get(wanted)
            process = _PROCESSES.get(wanted)
            if not job or job["state"] not in ("queued", "running"):
                return 404, {"error": "Aucune retouche en cours avec cet identifiant."}, None
            job["cancelled"] = True
        if process is not None:
            try:
                process.kill()
            except OSError:
                pass
        return 200, {"ok": True}, None
    return 404, {"error": "Introuvable."}, None


def init(ctx):
    _licence_ctx(ctx)
    """Au démarrage de Jarvis (pas au rechargement à chaud) : efface le temporaire d'une session précédente."""
    try:
        if RET_OUT.is_dir():
            try:
                same_session = _marker().read_text(encoding="utf-8").strip() == str(os.getpid())
            except OSError:
                same_session = False
            if not same_session:
                _wipe_temp()
    except OSError:
        pass


def shutdown(ctx):
    """À la fermeture de Jarvis : arrête une retouche en cours et efface tout le temporaire."""
    with _LOCK:
        processes = list(_PROCESSES.values())
    for process in processes:
        try:
            process.kill()
        except OSError:
            pass
    _wipe_temp()


def _tiny_png(width, height):
    import zlib

    def chunk(kind, payload):
        return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF)
    raw = b"".join(b"\x00" + b"\x00\x00\x00" * width for _ in range(height))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def installs():
    """V8.81 : ce qui est installé pour ce module."""
    if inpaint_installed():
        return [("ok", "moteur de retouche dédié (SDXL inpainting 0.1) installé.")]
    return [("attention", "moteur de retouche dédié absent : install.ps1 -Retouche (en attendant, un de tes modèles de style est utilisé, résultat moins cohérent).")]


def self_test():
    """Sans carte ni réseau : le moteur et la logique doivent être sains."""
    compile(ENGINE_SOURCE, "moteur_retouche.py", "exec")
    png = base64.b64encode(_tiny_png(64, 64)).decode()
    ok, err = validate_request({"image": png, "mask": png, "prompt": "un panneau bleu", "seed": "42", "count": 2})
    assert err is None and ok["seed"] == 42 and ok["count"] == 2 and ok["size"] == [64, 64], "validation de base"
    for bad in ({}, {"image": png, "mask": png}, {"image": png, "mask": png, "prompt": "x", "count": 9},
                {"image": png, "mask": png, "prompt": "x", "seed": "abc"}, {"image": png, "mask": png, "prompt": "x", "strength": "z"},
                {"image": png, "mask": png, "prompt": "x", "mode": "z"}, {"image": "AAAA", "mask": png, "prompt": "x"},
                {"image": png, "mask": base64.b64encode(_tiny_png(64, 72)).decode(), "prompt": "x"},
                {"image": base64.b64encode(_tiny_png(32, 32)).decode(), "mask": base64.b64encode(_tiny_png(32, 32)).decode(), "prompt": "x"}):
        assert validate_request(bad)[1], "doit refuser : " + str(bad)[:40]
    assert validate_request({"image": png, "mask": png, "mode": "erase"})[1] is None, "effacer sans description"
    assert validate_request({"image": png, "mask": png, "mode": "harmonize"})[1] is None, "harmoniser sans description"
    assert validate_request({"image": png, "mask": png, "prompt": "x", "engine": "autre"})[1], "moteur inconnu refusé"
    assert HARMONIZE_STRENGTH < STRENGTHS["normale"][0] and INPAINT_ID not in ("sdxl-base",), "réglages"
    assert parse_engine_line("JARVIS_DEVICE=cuda|RTX") == ("DEVICE", "cuda|RTX") and parse_engine_line("autre") == (None, None)
    assert parse_qwen_reply("PROMPT: a blue sign\nNEGATIVE: blur, text") == ("a blue sign", "blur, text")
    assert merge_negative("blur, Text", "text, cartoon") == "blur, Text, cartoon"
    assert png_size(_tiny_png(70, 80)) == (70, 80) and png_size(b"pas un png") is None


# --------------------------------------------------------------------------------------------- page
def body_html():
    return r"""
<style>
.rt-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:12px;margin-top:10px}
.rt-card{background:#0d1420;border:1px solid var(--line);border-radius:12px;padding:8px;min-width:0}
.rt-card img{width:100%;display:block;border-radius:8px;cursor:zoom-in;background:#0a0f18;min-height:90px}
.rt-card .rt-seed{font-size:11px;color:var(--muted);margin-top:6px}
.rt-card .rt-actions{display:flex;gap:6px;flex-wrap:wrap;margin-top:6px}
.rt-card .rt-actions .iconbtn{font-size:11px;padding:5px 8px}
.rt-row{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px}.rt-row .field{margin:6px 0}
.rt-drop{border:2px dashed var(--line);border-radius:14px;padding:26px 14px;text-align:center;color:var(--muted);font-size:13px;transition:.15s}
.rt-drop.over{border-color:#6aa8ff;background:#13203a;color:#cfe3ff}
.rt-view{overflow:auto;max-height:72vh;border-radius:10px;background:#0a0f18;margin-top:8px;line-height:0;touch-action:none}
.rt-stage{position:relative;display:block;width:100%;line-height:0;touch-action:none}
.rt-stage canvas{display:block;width:100%;height:auto}
.rt-stage canvas.rt-over{position:absolute;left:0;top:0;width:100%;height:100%;opacity:.55;cursor:crosshair}
.rt-view.hand .rt-over{cursor:grab}
#rtSprite{position:absolute;left:0;top:0;width:100%;height:100%;pointer-events:none}
.rt-ring{position:absolute;border:2px solid #fff;border-radius:50%;pointer-events:none;display:none;box-shadow:0 0 0 1px #000a;transform:translate(-50%,-50%)}
.rt-tools{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-top:8px}
.rt-tools .iconbtn.on{background:#2c4a7c;border-color:#6aa8ff}
.rt-las{position:absolute;left:0;top:0;width:100%;height:100%;pointer-events:none}
.rt-stage canvas.rt-las{position:absolute;width:100%;height:100%}
.rt-menu{border:1px solid var(--line);border-radius:10px;padding:6px 10px;margin-top:8px}.rt-menu>summary{cursor:pointer;font-weight:600;font-size:13px}
.rt-tools select{background:#0d1420;color:var(--text);border:1px solid var(--line);border-radius:8px;padding:4px 6px;font-size:12px}
.rt-hist{max-height:190px;overflow:auto;display:flex;flex-direction:column;gap:8px;margin-top:8px}
.rt-item{display:flex;justify-content:space-between;align-items:center;gap:10px;background:#0d1420;border:1px solid var(--line);border-radius:10px;padding:8px 12px;font-size:12px}
.rt-item span.t{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.rt-sprite-panel{border:1px solid #6aa8ff;border-radius:12px;padding:10px;margin-top:10px;background:#0f1a2e}
#rtAdv summary,#rtSavedBox summary,#rtSrcBox summary,#rtSpFx summary,#rtHow summary{cursor:pointer}
@media(max-width:720px){.rt-row{grid-template-columns:1fr 1fr}}
</style>
<div id="rtRoot">
<p class="modal-intro" style="margin-bottom:8px">Dépose une photo ou une image, peins la zone à changer, dis ce que tu veux à la place (ou efface). Seule la zone peinte est recalculée sur la carte graphique, le reste de l’image ne bouge pas. Tu peux aussi prélever un élément dans une deuxième image et le coller sur la première. Les 3 dernières retouches sont gardées en mémoire ; ce qui n’est ni sauvegardé ni téléchargé est effacé ensuite, et à la fermeture de Jarvis.</p>
<section class="panel-card">
 <div id="rtStatus" class="tiny-note" style="margin-bottom:6px">Vérification du moteur…</div>
 <div id="rtEngineNote" class="tiny-note" style="margin-bottom:6px"></div>
 <div id="rtDrop" class="rt-drop"><div>📂 Glisse une image ici (PNG, JPEG ou WebP)</div><button id="rtPick" class="iconbtn" type="button" style="margin-top:8px">Choisir un fichier…</button><input id="rtFile" type="file" accept="image/png,image/jpeg,image/webp" class="hidden"></div>
 <div id="rtEditor" class="hidden">
  <div class="tiny-note" id="rtInfo" style="margin-top:8px"></div>
  <div class="rt-tools">
   <button id="rtZoomOut" class="iconbtn" type="button" title="Dézoomer (Ctrl + molette)">➖</button><span id="rtZoomVal" class="tiny-note">100 %</span><button id="rtZoomIn" class="iconbtn" type="button" title="Zoomer (Ctrl + molette)">➕</button><button id="rtZoomFit" class="iconbtn" type="button">⤢ Ajuster</button>
   <button id="rtHand" class="iconbtn" type="button" title="Déplace l’image quand elle est zoomée (ou clic molette)">✋ Déplacer</button>
   <label class="tiny-note" style="display:flex;gap:6px;align-items:center">Taille <input id="rtSize" type="range" min="4" max="200" value="40"></label>
   <label class="tiny-note" style="display:flex;gap:6px;align-items:center">Force <input id="rtForce" type="range" min="5" max="100" value="60"></label>
   <label class="tiny-note" style="display:flex;gap:4px;align-items:center" title="Si coché, les pinceaux et les réglages n’agissent que dans la zone peinte en rouge"><input id="rtLimitSel" type="checkbox"> Limiter à la zone peinte</label>
  </div>
  <div class="rt-tools">
   <button id="rtUndoPlace" class="iconbtn hidden" type="button">↶ Annuler</button><button id="rtRedo" class="iconbtn hidden" type="button">↷ Rétablir</button>
   <button id="rtHarmonize" class="iconbtn hidden" type="button">✨ Préparer l’harmonisation des bords de l’élément collé</button>
  </div>
  <details id="rtMnSel" class="rt-menu" open><summary>✂ Sélection</summary>
   <div class="rt-tools">
    <button id="rtBrush" class="iconbtn on" type="button">🖌 Pinceau</button><button id="rtEraser" class="iconbtn" type="button">⌫ Gomme</button>
    <button id="rtWand" class="iconbtn" type="button" title="Clique sur l’image : les pixels de couleur proche sont sélectionnés. Alt + clic : retirer de la sélection.">🪄 Baguette magique</button>
    <button id="rtLasso" class="iconbtn" type="button" title="Trace une ligne autour de l’objet. Alt : retirer de la sélection. Entrée : fermer. Échap : annuler. Retour arrière : retirer le dernier point.">➰ Lasso</button><select id="rtLassoMode"><option value="mag">Magnétique</option><option value="poly">Polygone</option><option value="free">Main levée</option></select>
    <button id="rtRect" class="iconbtn" type="button">▭ Rectangle</button><button id="rtEllipse" class="iconbtn" type="button">◯ Ellipse</button>
   </div>
   <div class="rt-tools">
    <label class="tiny-note" style="display:flex;gap:6px;align-items:center">Tolérance <input id="rtTol" type="range" min="2" max="100" value="15"></label>
    <label class="tiny-note" style="display:flex;gap:4px;align-items:center"><input id="rtContig" type="checkbox" checked> Contigu</label>
    <label class="tiny-note" style="display:flex;gap:4px;align-items:center">Pixels <input id="rtSelPx" type="number" min="1" max="100" value="4" style="width:64px"></label>
    <button id="rtSelGrow" class="iconbtn" type="button">Agrandir</button><button id="rtSelShrink" class="iconbtn" type="button">Réduire</button><button id="rtSelSmooth" class="iconbtn" type="button" title="Arrondit les contours en escalier">Lisser</button>
   </div>
   <div class="rt-tools">
    <button id="rtUndo" class="iconbtn" type="button">↶ Annuler le dernier trait</button><button id="rtClear" class="iconbtn" type="button">Effacer la zone peinte</button><button id="rtSelAll" class="iconbtn" type="button">Tout sélectionner</button><button id="rtInvert" class="iconbtn" type="button">⇄ Inverser la sélection</button>
   </div>
  </details>
  <details id="rtMnPix" class="rt-menu"><summary>🖌 Pinceaux de retouche</summary>
   <div class="rt-tools">
    <select id="rtPixTool"><option value="">— choisir un pinceau —</option><option value="blur">Flou</option><option value="sharpen">Netteté</option><option value="smudge">Doigt (étaler)</option><option value="decor">Couleur du décor</option><option value="clone">Tampon de duplication</option><option value="dodge">Éclaircir</option><option value="burn">Assombrir</option><option value="sponge">Éponge : saturer</option><option value="desat">Éponge : désaturer</option><option value="heal">Correcteur de taches</option><option value="redeye">Yeux rouges (un clic)</option><option value="pipette">Pipette</option></select>
    <span class="tiny-note">Couleur de référence : <span id="rtRefSwatch" style="display:inline-block;width:18px;height:14px;border:1px solid #fff6;vertical-align:middle;background:transparent"></span> <span id="rtRefTxt">auto (autour du pinceau)</span></span><button id="rtRefAuto" class="iconbtn" type="button">Auto</button>
   </div>
   <div class="tiny-note">Les pinceaux agissent sur l’image principale (diamètre : « Taille », intensité : « Force »). Chaque coup de pinceau est annulable.</div>
  </details>
  <details id="rtMnFx" class="rt-menu"><summary>🎚 Réglages de l’image</summary>
   <div class="rt-row">
    <div class="field"><label for="rtFxBri">Luminosité : <span id="rtFxBriVal">0</span></label><input id="rtFxBri" type="range" min="-100" max="100" value="0"></div>
    <div class="field"><label for="rtFxCon">Contraste : <span id="rtFxConVal">0</span></label><input id="rtFxCon" type="range" min="-100" max="100" value="0"></div>
    <div class="field"><label for="rtFxSat">Saturation : <span id="rtFxSatVal">0</span></label><input id="rtFxSat" type="range" min="-100" max="100" value="0"></div>
    <div class="field"><label for="rtFxHue">Teinte : <span id="rtFxHueVal">0</span> °</label><input id="rtFxHue" type="range" min="-180" max="180" value="0"></div>
    <div class="field"><label for="rtFxTmp">Température : <span id="rtFxTmpVal">0</span></label><input id="rtFxTmp" type="range" min="-100" max="100" value="0"></div>
    <div class="field"><label for="rtFxSh">Ombres : <span id="rtFxShVal">0</span></label><input id="rtFxSh" type="range" min="-100" max="100" value="0"></div>
    <div class="field"><label for="rtFxHl">Hautes lumières : <span id="rtFxHlVal">0</span></label><input id="rtFxHl" type="range" min="-100" max="100" value="0"></div>
   </div>
   <div class="rt-tools"><button id="rtFxApply" class="primary-small" type="button">✔ Appliquer ces réglages</button></div>
   <div class="rt-row"><div class="field"><label for="rtFxAmt">Intensité (netteté) / rayon (flou) : <span id="rtFxAmtVal">4</span></label><input id="rtFxAmt" type="range" min="1" max="20" value="4"></div></div>
   <div class="rt-tools"><button id="rtFxSharpen" class="iconbtn" type="button">Netteté</button><button id="rtFxBlur" class="iconbtn" type="button">Flou</button><button id="rtFxBW" class="iconbtn" type="button">Noir et blanc</button><button id="rtFxAuto" class="iconbtn" type="button">Niveaux automatiques</button></div>
   <div class="tiny-note">Sur toute l’image, ou seulement sur la zone peinte si « Limiter à la zone peinte » est coché. Annulable.</div>
  </details>
  <details id="rtMnImg" class="rt-menu"><summary>📁 Image</summary>
   <div class="rt-tools">
    <button id="rtReset" class="iconbtn" type="button">↺ Revenir à l’image d’origine</button>
    <button id="rtCropGo" class="iconbtn" type="button" title="Puis trace un rectangle sur l’image">✂ Recadrer</button>
    <button id="rtRotL" class="iconbtn" type="button">⟲ 90° gauche</button><button id="rtRotR" class="iconbtn" type="button">⟳ 90° droite</button><button id="rtFlipX" class="iconbtn" type="button">⇋ Miroir horizontal</button><button id="rtFlipY" class="iconbtn" type="button">⇅ Miroir vertical</button>
    <label class="tiny-note" style="display:flex;gap:4px;align-items:center">Redimensionner <input id="rtResizePct" type="number" min="10" max="200" value="50" style="width:64px"> %</label><button id="rtResizeGo" class="iconbtn" type="button">Appliquer</button>
   </div>
  </details>
  <div class="rt-view" id="rtView"><div class="rt-stage" id="rtStage"><canvas id="rtBase"></canvas><canvas id="rtOver" class="rt-over"></canvas><canvas id="rtSprite"></canvas><canvas id="rtLas" class="rt-las"></canvas><div id="rtRing" class="rt-ring"></div></div></div>
  <div class="tiny-note" style="margin-top:4px">Peins en rouge ce qui doit changer, en débordant un peu autour de l’objet. Zone peinte : <span id="rtArea">aucune</span>.</div>
  <div id="rtSpritePanel" class="rt-sprite-panel hidden">
   <div class="tiny-note"><strong>Élément prélevé</strong> : glisse-le sur l’image ci-dessus pour le placer, règle sa taille et sa rotation, fonds-le dans le décor, puis pose-le.</div>
   <div class="rt-row">
    <div class="field"><label for="rtSpScale">Taille : <span id="rtSpScaleVal">100</span> %</label><input id="rtSpScale" type="range" min="5" max="400" value="100"></div>
    <div class="field"><label for="rtSpRot">Rotation : <span id="rtSpRotVal">0</span> °</label><input id="rtSpRot" type="range" min="-180" max="180" value="0"></div>
   </div>
   <details id="rtSpFx" open style="margin-top:6px"><summary class="tiny-note"><strong>Fondre l’élément dans le décor</strong> (contour, couleurs)</summary>
    <div class="rt-row">
     <div class="field"><label for="rtSpShrink">Réduire le contour : <span id="rtSpShrinkVal">2</span> px</label><input id="rtSpShrink" type="range" min="0" max="12" value="2"></div>
     <div class="field"><label for="rtSpClean">Nettoyer la couleur du bord : <span id="rtSpCleanVal">3</span> px</label><input id="rtSpClean" type="range" min="0" max="12" value="3"></div>
     <div class="field"><label for="rtSpFeather">Adoucir le bord : <span id="rtSpFeatherVal">2</span> px</label><input id="rtSpFeather" type="range" min="0" max="10" value="2"></div>
    </div>
    <div class="rt-row">
     <div class="field"><label for="rtSpBri">Luminosité : <span id="rtSpBriVal">0</span></label><input id="rtSpBri" type="range" min="-100" max="100" value="0"></div>
     <div class="field"><label for="rtSpCon">Contraste : <span id="rtSpConVal">0</span></label><input id="rtSpCon" type="range" min="-100" max="100" value="0"></div>
     <div class="field"><label for="rtSpSat">Saturation : <span id="rtSpSatVal">0</span></label><input id="rtSpSat" type="range" min="-100" max="100" value="0"></div>
     <div class="field"><label for="rtSpHue">Teinte : <span id="rtSpHueVal">0</span> °</label><input id="rtSpHue" type="range" min="-180" max="180" value="0"></div>
    </div>
    <div class="rt-row"><div class="field"><label for="rtSpMatchAmt">Adaptation au décor : <span id="rtSpMatchVal">0</span> %</label><input id="rtSpMatchAmt" type="range" min="0" max="100" value="0"></div></div>
    <div class="rt-tools"><button id="rtSpMatch" class="iconbtn" type="button" title="Mesure les couleurs et la lumière de l’image sous l’élément et rapproche l’élément de ces valeurs">🎯 Adapter aux couleurs du décor</button><button id="rtSpFxReset" class="iconbtn" type="button">↺ Réinitialiser ces réglages</button></div>
   </details>
   <div class="rt-tools"><button id="rtSpFlip" class="iconbtn" type="button">⇋ Miroir</button><button id="rtSpPlace" class="primary-small" type="button">✔ Poser sur l’image</button><button id="rtSpDrop" class="iconbtn" type="button">✕ Abandonner l’élément</button></div>
  </div>
  <details id="rtSrcBox" style="margin-top:12px"><summary class="tiny-note"><strong>📎 Deuxième image : prélever un élément à transférer sur la première</strong></summary>
   <details id="rtHow" style="margin-top:8px"><summary class="tiny-note">Mode d’emploi en 5 étapes</summary>
    <ol class="tiny-note" style="margin:6px 0 0 18px;line-height:1.5">
     <li>Ouvre la 2ᵉ image ci-dessous et sélectionne l’élément : au pinceau, ou à la baguette magique (clique sur le fond puis « Inverser la sélection » pour prendre l’objet).</li>
     <li>Clique sur « ✂ Prélever l’élément peint » : l’élément apparaît sur la 1ʳᵉ image, au centre, avec un cadre en pointillés.</li>
     <li>Glisse-le à sa place sur la 1ʳᵉ image, règle taille, rotation, et fonds-le dans le décor (contour, couleurs, « Adapter aux couleurs du décor »).</li>
     <li>Clique sur « ✔ Poser sur l’image ».</li>
     <li>Facultatif : « Préparer l’harmonisation des bords » puis « Générer » pour que l’IA raccorde les bords.</li>
    </ol></details>
   <div id="rtSrcDrop" class="rt-drop" style="margin-top:8px"><div>📂 Glisse ici l’image qui contient l’élément à prélever</div><button id="rtSrcPick" class="iconbtn" type="button" style="margin-top:8px">Choisir un fichier…</button><input id="rtSrcFile" type="file" accept="image/png,image/jpeg,image/webp" class="hidden"></div>
   <div id="rtSrcEditor" class="hidden">
    <div class="tiny-note" id="rtSrcInfo" style="margin-top:8px"></div>
    <div class="rt-tools">
     <button id="rtSrcBrush" class="iconbtn on" type="button">🖌 Pinceau</button><button id="rtSrcEraser" class="iconbtn" type="button">⌫ Gomme</button>
     <button id="rtSrcWand" class="iconbtn" type="button" title="Clique sur l’image : les pixels de couleur proche sont sélectionnés. Alt + clic : retirer de la sélection.">🪄 Baguette magique</button>
     <button id="rtSrcLasso" class="iconbtn" type="button" title="Trace une ligne autour de l’objet à prélever. Alt : retirer. Entrée : fermer. Échap : annuler. Retour arrière : retirer le dernier point.">➰ Lasso</button><select id="rtSrcLassoMode"><option value="mag">Magnétique</option><option value="poly">Polygone</option><option value="free">Main levée</option></select>
     <button id="rtSrcRect" class="iconbtn" type="button">▭ Rectangle</button><button id="rtSrcEllipse" class="iconbtn" type="button">◯ Ellipse</button>
     <button id="rtSrcRefine" class="iconbtn" type="button" title="Passe sur les cheveux et les bords fins après avoir fait la sélection : la transparence des mèches est calculée à partir des couleurs du fond et du sujet (marche mieux sur un fond assez uni).">💇 Affiner le bord (cheveux)</button>
     <button id="rtSrcHand" class="iconbtn" type="button" title="Déplace l’image quand elle est zoomée (ou clic molette)">✋ Déplacer</button>
    </div>
    <div class="rt-tools">
     <label class="tiny-note" style="display:flex;gap:6px;align-items:center">Taille <input id="rtSrcSize" type="range" min="4" max="200" value="30"></label>
     <label class="tiny-note" style="display:flex;gap:6px;align-items:center">Tolérance <input id="rtSrcTol" type="range" min="2" max="100" value="15"></label>
     <label class="tiny-note" style="display:flex;gap:4px;align-items:center"><input id="rtSrcContig" type="checkbox" checked> Contigu</label>
     <label class="tiny-note" style="display:flex;gap:4px;align-items:center">Pixels <input id="rtSrcSelPx" type="number" min="1" max="100" value="3" style="width:60px"></label>
     <button id="rtSrcGrow" class="iconbtn" type="button">Agrandir</button><button id="rtSrcShrink" class="iconbtn" type="button">Réduire</button><button id="rtSrcSmooth" class="iconbtn" type="button">Lisser</button>
    </div>
    <div class="rt-tools">
     <button id="rtSrcUndo" class="iconbtn" type="button">↶ Annuler le dernier trait</button><button id="rtSrcClear" class="iconbtn" type="button">Effacer la zone peinte</button><button id="rtSrcInvert" class="iconbtn" type="button">⇄ Inverser la sélection</button>
     <button id="rtSrcZoomOut" class="iconbtn" type="button" title="Dézoomer (Ctrl + molette)">➖</button><span id="rtSrcZoomVal" class="tiny-note">100 %</span><button id="rtSrcZoomIn" class="iconbtn" type="button" title="Zoomer (Ctrl + molette)">➕</button><button id="rtSrcZoomFit" class="iconbtn" type="button">⤢ Ajuster</button>
    </div>
    <div class="rt-tools"><button id="rtSrcCut" class="primary-small" type="button">✂ Prélever l’élément peint</button><button id="rtSrcRemove" class="iconbtn" type="button">✕ Retirer cette image</button></div>
    <div class="rt-view" id="rtSrcView"><div class="rt-stage" id="rtSrcStage"><canvas id="rtSrcBase"></canvas><canvas id="rtSrcOver" class="rt-over"></canvas><canvas id="rtSrcLas" class="rt-las"></canvas><div id="rtSrcRing" class="rt-ring"></div></div></div>
    <div class="tiny-note" style="margin-top:4px">Sélectionne en rouge l’élément à prélever (une canette, une personne…), au plus près de ses contours : zoome pour plus de précision. Zone sélectionnée : <span id="rtSrcArea">aucune</span>.</div>
   </div>
  </details>
 </div>
 <div id="rtForm" class="hidden">
  <div class="field" style="margin-top:10px"><label for="rtMode">Que faire de la zone peinte ?</label><select id="rtMode"></select></div>
  <div id="rtHarmHint" class="tiny-note hidden">Harmoniser : seule la bande peinte autour de l’élément collé est légèrement retravaillée (lumière, couleurs, raccord). Ta description est facultative.</div>
  <div class="field" id="rtPromptField"><label for="rtPrompt">Ce qui doit apparaître dans la zone (en français ou en anglais)</label>
   <div style="display:flex;gap:8px;align-items:flex-start"><textarea id="rtPrompt" class="read-text" maxlength="800" placeholder="Ex. Une main qui tient une canette de Coca-Cola rouge (décris toute la scène de la zone, pas seulement l’objet)" style="min-height:64px;height:64px;flex:1;min-width:0"></textarea><button id="rtMic" class="iconbtn" type="button" title="Dicter la description">🎤</button></div></div>
  <div class="tiny-note">Attention : l’IA dessine mal les textes (panneaux, affiches). Les lettres seront souvent fausses ou illisibles ; pour un texte exact, une retouche manuelle sera plus fiable.</div>
  <details id="rtAdv" style="margin:8px 0"><summary class="tiny-note">Options avancées (moteur, prompt envoyé au moteur, à éviter, modèle)</summary>
   <div class="field" style="margin-top:8px"><label for="rtEngine">Moteur de retouche</label><select id="rtEngine"></select></div>
   <label class="tiny-note" style="display:flex;gap:8px;align-items:center;margin:8px 0"><input id="rtTranslate" type="checkbox" checked> Laisser Qwen traduire et préciser ma description en anglais (recommandé)</label>
   <div class="field"><label for="rtPromptEn">Prompt anglais envoyé au moteur (vide = Qwen le prépare tout seul)</label><textarea id="rtPromptEn" class="read-text" maxlength="500" style="min-height:56px;height:56px"></textarea></div>
   <div class="field" style="margin:4px 0"><label for="rtNegative">À éviter (facultatif)</label><input id="rtNegative" type="text" maxlength="300" placeholder="Ex. foule, texte, flou"></div>
   <button id="rtPrepare" class="iconbtn" type="button" style="margin-top:6px">✨ Préparer avec Qwen (pour voir et corriger avant de lancer)</button>
   <div class="rt-row" style="margin-top:10px">
    <div class="field"><label for="rtStyle">Type d’image (moteur « mes modèles de style »)</label><select id="rtStyle"></select></div>
    <div class="field"><label for="rtModel">Modèle précis (moteur « mes modèles de style »)</label><select id="rtModel"><option value="">Selon le type (recommandé)</option></select></div>
   </div><div id="rtModelNote" class="tiny-note"></div>
  </details>
  <div class="rt-row">
   <div class="field"><label for="rtStrength">Intensité</label><select id="rtStrength"></select></div>
   <div class="field"><label for="rtQuality">Qualité</label><select id="rtQuality"></select></div>
   <div class="field"><label for="rtCount">Variantes</label><select id="rtCount"><option>1</option><option>2</option><option>3</option></select></div>
   <div class="field"><label for="rtSeed">Graine (vide = au hasard)</label><input id="rtSeed" type="text" inputmode="numeric" placeholder="aléatoire"></div>
  </div>
  <div style="display:flex;gap:10px;flex-wrap:wrap;margin-top:8px"><button id="rtGenerate" class="primary-small" type="button">🎨 Générer</button><button id="rtCancel" class="iconbtn hidden" type="button">✕ Annuler</button></div>
 </div>
 <div id="rtProgress" class="panel-status"></div>
 <div id="rtResult" class="hidden"><div id="rtMeta" class="tiny-note" style="margin-top:8px"></div><div id="rtImages" class="rt-grid"></div></div>
</section>
<section class="panel-card" style="margin-top:10px"><h3 style="margin-bottom:0">Dernières retouches (3 gardées en mémoire)</h3><div id="rtHistory" class="rt-hist"><div class="tiny-note">Aucune retouche pour le moment.</div></div></section>
<section class="panel-card" style="margin-top:10px"><details id="rtSavedBox"><summary><strong>Retouches sauvegardées</strong> <span id="rtSavedDir" class="tiny-note"></span></summary><div id="rtSaved" class="rt-grid"><div class="tiny-note">Aucune retouche sauvegardée.</div></div></details></section>
<div id="rtZoom" style="position:fixed;inset:0;background:#000d;z-index:80;display:none;place-items:center;cursor:zoom-out"><img id="rtZoomImg" alt="" style="max-width:94vw;max-height:94vh;border-radius:10px"></div>
</div>
"""


def script_js():
    return r"""
(function(){
const B='/api/mod/studio_retouche';
const $=id=>document.getElementById(id);
const MAXSIDE=2048,MAXSPRITE=1400,PAD=16;
let timer=null,currentJob=null,blobUrls=[],savedUrls=[],prepared=false,hasImage=false,origCanvas=null,origName='',sprite=null,hasPaste=false,placeHist=[],redoHist=[],srcLoaded=false,renderQueued=false;
async function api(path,opts){const r=await fetch(B+path,opts);let d=null;const ct=r.headers.get('Content-Type')||'';if(ct.indexOf('json')>=0){try{d=await r.json()}catch(e){}}return {r,d}}
function postJson(path,obj){return api(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(obj)})}
function fmtTime(s){s=Math.round(s||0);return s>=60?Math.floor(s/60)+' min '+(s%60)+' s':s+' s'}
function setProgress(msg,err){const p=$('rtProgress');p.textContent=msg||'';p.classList.toggle('error',!!err)}
function clearBlobs(){blobUrls.forEach(u=>URL.revokeObjectURL(u));blobUrls=[]}
function zoom(u){$('rtZoomImg').src=u;$('rtZoom').style.display='grid'}
function toB64(canvas){return new Promise((res,rej)=>canvas.toBlob(b=>{if(!b){rej(new Error('export'));return}const f=new FileReader();f.onload=()=>res(String(f.result).split(',')[1]);f.onerror=rej;f.readAsDataURL(b)},'image/png'))}
async function loadBitmap(blobOrFile){if(window.createImageBitmap){try{return await createImageBitmap(blobOrFile)}catch(e){}}
 return new Promise((res,rej)=>{const u=URL.createObjectURL(blobOrFile);const im=new Image();im.onload=()=>{URL.revokeObjectURL(u);res(im)};im.onerror=()=>{URL.revokeObjectURL(u);rej(new Error('image'))};im.src=u})}
// ---------- zoom / déplacement d'une image (barres de défilement, Ctrl + molette, bouton « Ajuster »)
function makeView(o){
 let z=1;
 function fitW(){const vw=o.view.clientWidth||600,maxH=Math.max(260,window.innerHeight*0.7),ar=o.canvas.width/Math.max(1,o.canvas.height);return Math.max(100,Math.min(vw,maxH*ar))}
 function apply(){o.stage.style.width=Math.round(fitW()*z)+'px';o.label.textContent=Math.round(z*100)+' %'}
 function set(nz,cx,cy){nz=Math.max(1,Math.min(10,nz));if(nz===z)return;const r=o.view.getBoundingClientRect(),ox=(cx==null?r.left+r.width/2:cx)-r.left,oy=(cy==null?r.top+r.height/2:cy)-r.top;
  const w0=o.stage.offsetWidth||1,h0=o.stage.offsetHeight||1,fx=(o.view.scrollLeft+ox)/w0,fy=(o.view.scrollTop+oy)/h0;z=nz;apply();
  o.view.scrollLeft=fx*o.stage.offsetWidth-ox;o.view.scrollTop=fy*o.stage.offsetHeight-oy}
 o.zin.addEventListener('click',()=>set(z*1.4));o.zout.addEventListener('click',()=>set(z/1.4));o.zfit.addEventListener('click',()=>{z=1;apply();o.view.scrollLeft=0;o.view.scrollTop=0});
 o.view.addEventListener('wheel',e=>{if(!e.ctrlKey)return;e.preventDefault();set(z*(e.deltaY<0?1.15:1/1.15),e.clientX,e.clientY)},{passive:false});
 window.addEventListener('resize',apply);
 return {reset(){z=1;apply();o.view.scrollLeft=0;o.view.scrollTop=0},apply,zoom:()=>z,set};
}
// ---------- pinceau, gomme, baguette magique, main (un jeu d'outils pour l'image, un pour la 2e image)
function makePainter(o){
 const over=o.over,octx=over.getContext('2d'),lc=o.las,lx=lc.getContext('2d'),TB=o.tools;
 let strokes=[],drawing=null,tool='brush',pan=null,las=null,freeDrawing=false,refining=null,pixDrag=false,soft=null,shape=null;
 function drawStroke(s){octx.save();
  if(s.two){octx.globalCompositeOperation='destination-out';octx.drawImage(s.two[0],0,0);octx.globalCompositeOperation='source-over';octx.drawImage(s.two[1],0,0);octx.restore();return}
  if(s.set){octx.clearRect(0,0,over.width,over.height);octx.drawImage(s.set,0,0);octx.restore();return}
  octx.globalCompositeOperation=s.erase?'destination-out':'source-over';
  if(s.inv){octx.globalCompositeOperation='xor';octx.fillStyle='#ff2828';octx.fillRect(0,0,over.width,over.height);octx.restore();return}
  if(s.bmp){octx.drawImage(s.bmp,0,0);octx.restore();return}
  octx.strokeStyle=octx.fillStyle='#ff2828';octx.lineCap=octx.lineJoin='round';octx.lineWidth=s.r*2;octx.beginPath();octx.moveTo(s.pts[0][0],s.pts[0][1]);
  if(s.pts.length===1){octx.arc(s.pts[0][0],s.pts[0][1],s.r,0,6.2832);octx.fill()}else{for(let i=1;i<s.pts.length;i++)octx.lineTo(s.pts[i][0],s.pts[i][1]);octx.stroke()}octx.restore()}
 function alphaData(){return octx.getImageData(0,0,over.width,over.height)}
 function area(){if(!over.width)return 0;const d=alphaData().data;let n=0;for(let i=3;i<d.length;i+=4)if(d[i]>127)n++;return n}
 function changed(){const n=area(),tot=over.width*over.height;o.areaEl.textContent=n?Math.max(0.1,Math.round(1000*n/tot)/10)+' % de l’image':'aucune'}
 function redraw(){octx.clearRect(0,0,over.width,over.height);strokes.forEach(drawStroke);changed()}
 function pos(ev){const r=over.getBoundingClientRect();return [(ev.clientX-r.left)*over.width/r.width,(ev.clientY-r.top)*over.height/r.height]}
 function radius(){const r=over.getBoundingClientRect();return parseInt(o.size.value,10)*over.width/Math.max(1,r.width)/2}
 function kpx(){return over.width/Math.max(1,over.getBoundingClientRect().width)}
 const noRing={wand:1,pan:1,lasso:1,rect:1,ellipse:1,crop:1,pipette:1,redeye:0};
 function ring(ev){const g=o.ring,st=o.stage.getBoundingClientRect(),d=parseInt(o.size.value,10);if(noRing[tool]){g.style.display='none';return}g.style.width=g.style.height=d+'px';g.style.left=(ev.clientX-st.left)+'px';g.style.top=(ev.clientY-st.top)+'px';g.style.display='block'}
 function toCanvasMask(m){const w=over.width,h=over.height,c=document.createElement('canvas');c.width=w;c.height=h;const x=c.getContext('2d'),im=x.createImageData(w,h);
  for(let q=0;q<w*h;q++)if(m[q]){im.data[q*4]=255;im.data[q*4+1]=40;im.data[q*4+2]=40;im.data[q*4+3]=255}x.putImageData(im,0,0);return c}
 function binary(){const d=alphaData().data,m=new Uint8Array(over.width*over.height);for(let q=0;q<m.length;q++)m[q]=d[q*4+3]>127?1:0;return m}
 // ---- baguette magique
 function wandAt(ev){const img=o.pixels(),w=img.width,h=img.height,d=img.data,p=pos(ev),x=Math.max(0,Math.min(w-1,Math.floor(p[0]))),y=Math.max(0,Math.min(h-1,Math.floor(p[1])));
  const i0=(y*w+x)*4,sr=d[i0],sg=d[i0+1],sb=d[i0+2],t=parseInt(o.tol.value,10)*4.41,t2=t*t,out=new Uint8Array(w*h);
  const ok=i=>{const dr=d[i]-sr,dg=d[i+1]-sg,db=d[i+2]-sb;return dr*dr+dg*dg+db*db<=t2};
  if(o.contig.checked){const st=new Int32Array(w*h);let n=0;out[y*w+x]=1;st[n++]=y*w+x;
   while(n){const q=st[--n],qx=q%w,qy=(q/w)|0;
    if(qx>0&&!out[q-1]&&ok((q-1)*4)){out[q-1]=1;st[n++]=q-1}
    if(qx<w-1&&!out[q+1]&&ok((q+1)*4)){out[q+1]=1;st[n++]=q+1}
    if(qy>0&&!out[q-w]&&ok((q-w)*4)){out[q-w]=1;st[n++]=q-w}
    if(qy<h-1&&!out[q+w]&&ok((q+w)*4)){out[q+w]=1;st[n++]=q+w}}}
  else{for(let q=0;q<w*h;q++)if(ok(q*4))out[q]=1}
  strokes.push({bmp:toCanvasMask(out),erase:!!ev.altKey});redraw()}
 // ---- lasso : magnétique (la ligne suit les contours), polygone, main levée
 function strokeTwice(fn){const k=kpx();lx.lineJoin='round';[['#000',3.5*k],['#fff',1.5*k]].forEach(([c,wd])=>{lx.beginPath();fn();lx.strokeStyle=c;lx.lineWidth=wd;lx.stroke()})}
 function lassoDraw(){lx.clearRect(0,0,lc.width,lc.height);if(!las)return;const path=las.pts.concat(las.live||[]);if(path.length>1)strokeTwice(()=>{lx.moveTo(path[0][0],path[0][1]);for(let i=1;i<path.length;i++)lx.lineTo(path[i][0],path[i][1])});
  const k=kpx();las.anchors.forEach((a,i)=>{lx.fillStyle=i?'#ffd400':'#35e08a';lx.beginPath();lx.arc(a[0],a[1],(i?3.5:6)*k,0,6.2832);lx.fill();lx.strokeStyle='#000';lx.lineWidth=k;lx.stroke()})}
 function prepLum(){const im=o.pixels(),d=im.data,n=im.width*im.height,L=new Float32Array(n);for(let i=0;i<n;i++)L[i]=0.299*d[i*4]+0.587*d[i*4+1]+0.114*d[i*4+2];las.lum=L;las.w=im.width;las.h=im.height}
 function wire(a,b){
  const w=las.w,h=las.h,L=las.lum;if(!L)return [b];
  const ax=Math.round(a[0]),ay=Math.round(a[1]),bx=Math.round(b[0]),by=Math.round(b[1]);
  if(Math.max(Math.abs(bx-ax),Math.abs(by-ay))>260)return [b];
  const m=24,x0=Math.max(1,Math.min(ax,bx)-m),x1=Math.min(w-2,Math.max(ax,bx)+m),y0=Math.max(1,Math.min(ay,by)-m),y1=Math.min(h-2,Math.max(ay,by)+m),cw=x1-x0+1,ch=y1-y0+1,n=cw*ch;
  if(cw<3||ch<3)return [b];
  const sx=ax-x0,sy=ay-y0,tx=bx-x0,ty=by-y0;if(sx<0||sy<0||sx>=cw||sy>=ch||tx<0||ty<0||tx>=cw||ty>=ch)return [b];
  const g=new Float32Array(n);let gm=1;
  for(let y=0;y<ch;y++)for(let x=0;x<cw;x++){const i=(y+y0)*w+x+x0,gx=-L[i-w-1]-2*L[i-1]-L[i+w-1]+L[i-w+1]+2*L[i+1]+L[i+w+1],gy=-L[i-w-1]-2*L[i-w]-L[i-w+1]+L[i+w-1]+2*L[i+w]+L[i+w+1],v=Math.sqrt(gx*gx+gy*gy);g[y*cw+x]=v;if(v>gm)gm=v}
  const ref=Math.max(40,gm*0.5),cost=new Float32Array(n);for(let i=0;i<n;i++){const t=1-Math.min(1,g[i]/ref);cost[i]=0.02+t*t}
  const dist=new Float64Array(n).fill(1e9),prev=new Int32Array(n).fill(-1),hk=[],hv=[];
  function push(k,v){let i=hk.length;hk.push(k);hv.push(v);while(i>0){const p=(i-1)>>1;if(hk[p]<=k)break;hk[i]=hk[p];hv[i]=hv[p];i=p}hk[i]=k;hv[i]=v}
  function pop(){const rk=hk[0],rv=hv[0],k=hk.pop(),v=hv.pop(),len=hk.length;if(len){let i=0;for(;;){let c=2*i+1;if(c>=len)break;if(c+1<len&&hk[c+1]<hk[c])c++;if(hk[c]>=k)break;hk[i]=hk[c];hv[i]=hv[c];i=c}hk[i]=k;hv[i]=v}return [rk,rv]}
  const s=sy*cw+sx,t=ty*cw+tx;dist[s]=0;push(0,s);
  while(hk.length){const [dk,u]=pop();if(dk>dist[u])continue;if(u===t)break;const ux=u%cw,uy=(u/cw)|0;
   for(let dy=-1;dy<=1;dy++)for(let dx=-1;dx<=1;dx++){if(!dx&&!dy)continue;const vx=ux+dx,vy=uy+dy;if(vx<0||vy<0||vx>=cw||vy>=ch)continue;const v=vy*cw+vx,nd=dk+cost[v]*(dx&&dy?1.414:1);if(nd<dist[v]){dist[v]=nd;prev[v]=u;push(nd,v)}}}
  const path=[];let u=t,guard=n+5;while(u!==-1&&u!==s&&guard-->0){path.push([x0+u%cw,y0+((u/cw)|0)]);u=prev[u]}
  if(u!==s)return [b];path.reverse();return path}
 function cancelLasso(){las=null;freeDrawing=false;lx.clearRect(0,0,lc.width,lc.height)}
 function lassoClose(){const L=las;cancelLasso();if(!L||L.pts.length<3)return;
  const c=document.createElement('canvas');c.width=over.width;c.height=over.height;const cx=c.getContext('2d');cx.fillStyle='#ff2828';cx.beginPath();cx.moveTo(L.pts[0][0],L.pts[0][1]);for(let i=1;i<L.pts.length;i++)cx.lineTo(L.pts[i][0],L.pts[i][1]);cx.closePath();cx.fill();
  strokes.push({bmp:c,erase:L.alt});redraw()}
 function lassoDown(ev){const m=o.lassoMode.value,p=pos(ev).map(Math.round);
  if(m==='free'){las={mode:'free',pts:[p],anchors:[],ai:[0],live:[],alt:ev.altKey};over.setPointerCapture(ev.pointerId);freeDrawing=true;lassoDraw();return}
  if(!las){las={mode:m,pts:[p],anchors:[p],ai:[1],live:[],alt:ev.altKey};if(m==='mag')prepLum();lassoDraw();return}
  const f=las.anchors[0],r=over.getBoundingClientRect(),near=las.anchors.length>=2&&Math.hypot((p[0]-f[0])*r.width/over.width,(p[1]-f[1])*r.height/over.height)<10,dest=near?f:p;
  const seg=las.mode==='mag'?wire(las.pts[las.pts.length-1],dest):[dest];las.pts=las.pts.concat(seg);
  if(near){lassoClose();return}
  las.anchors.push(p);las.ai.push(las.pts.length);las.live=[];lassoDraw()}
 // ---- rectangle, ellipse, recadrage
 function shapeDraw(){lx.clearRect(0,0,lc.width,lc.height);if(!shape)return;const x=Math.min(shape.a[0],shape.b[0]),y=Math.min(shape.a[1],shape.b[1]),w=Math.abs(shape.a[0]-shape.b[0]),h=Math.abs(shape.a[1]-shape.b[1]),k=kpx();lx.setLineDash([8*k,6*k]);
  strokeTwice(()=>{if(shape.kind==='ellipse')lx.ellipse(x+w/2,y+h/2,Math.max(0.5,w/2),Math.max(0.5,h/2),0,0,6.2832);else lx.rect(x,y,w,h)});lx.setLineDash([])}
 function shapeEnd(){const S=shape;shape=null;lx.clearRect(0,0,lc.width,lc.height);if(!S)return;
  const x=Math.max(0,Math.min(S.a[0],S.b[0])),y=Math.max(0,Math.min(S.a[1],S.b[1])),x2=Math.min(over.width,Math.max(S.a[0],S.b[0])),y2=Math.min(over.height,Math.max(S.a[1],S.b[1])),w=x2-x,h=y2-y;
  if(w<3||h<3)return;
  if(S.kind==='crop'){if(o.onCrop)o.onCrop(Math.round(x),Math.round(y),Math.round(w),Math.round(h));return}
  const c=document.createElement('canvas');c.width=over.width;c.height=over.height;const cx=c.getContext('2d');cx.fillStyle='#ff2828';cx.beginPath();
  if(S.kind==='ellipse')cx.ellipse(x+w/2,y+h/2,w/2,h/2,0,0,6.2832);else cx.rect(x,y,w,h);cx.fill();strokes.push({bmp:c,erase:S.alt});redraw()}
 // ---- affiner le bord (cheveux) : calcule la transparence des pixels qui sont un mélange fond / sujet
 function refineDown(ev){const img=o.pixels();refining={img,sel:alphaData().data,last:null,mark:new Uint8Array(over.width*over.height),touched:[]};over.setPointerCapture(ev.pointerId);refineMove(pos(ev))}
 function refineMove(p){const R=refining;if(!R)return;const r=Math.max(3,radius()),l=R.last||p,dx=p[0]-l[0],dy=p[1]-l[1],n=Math.max(1,Math.ceil(Math.hypot(dx,dy)/Math.max(2,r*0.3)));
  for(let i=1;i<=n;i++){const cx=l[0]+dx*i/n,cy=l[1]+dy*i/n;refineDab(R,Math.round(cx),Math.round(cy),Math.round(r));lx.fillStyle='rgba(80,200,255,.28)';lx.beginPath();lx.arc(cx,cy,r,0,6.2832);lx.fill()}
  R.last=p}
 function refineDab(R,cx,cy,r){const w=over.width,h=over.height,d=R.img.data,S=R.sel,E=Math.ceil(r*2.2),T=3;
  let fr=0,fg=0,fb=0,fn=0,br=0,bg=0,bb=0,bn=0;
  for(let y=Math.max(T,cy-E);y<=Math.min(h-1-T,cy+E);y+=2)for(let x=Math.max(T,cx-E);x<=Math.min(w-1-T,cx+E);x+=2){const i=y*w+x,a=S[i*4+3]>127,n1=S[(i-T)*4+3]>127,n2=S[(i+T)*4+3]>127,n3=S[(i-T*w)*4+3]>127,n4=S[(i+T*w)*4+3]>127;
   if(a&&n1&&n2&&n3&&n4){fr+=d[i*4];fg+=d[i*4+1];fb+=d[i*4+2];fn++}else if(!a&&!n1&&!n2&&!n3&&!n4){br+=d[i*4];bg+=d[i*4+1];bb+=d[i*4+2];bn++}}
  if(fn<8||bn<8)return;fr/=fn;fg/=fn;fb/=fn;br/=bn;bg/=bn;bb/=bn;
  const vr=fr-br,vg=fg-bg,vb=fb-bb,d2=vr*vr+vg*vg+vb*vb;if(d2<700)return;
  for(let y=Math.max(0,cy-r);y<=Math.min(h-1,cy+r);y++)for(let x=Math.max(0,cx-r);x<=Math.min(w-1,cx+r);x++){if(Math.hypot(x-cx,y-cy)>r)continue;const i=y*w+x,R0=d[i*4],G0=d[i*4+1],B0=d[i*4+2];
   let t=((R0-br)*vr+(G0-bg)*vg+(B0-bb)*vb)/d2;const er=R0-(br+t*vr),eg=G0-(bg+t*vg),eb=B0-(bb+t*vb);let a=Math.max(0,Math.min(1,t));
   if(er*er+eg*eg+eb*eb>4900)a=S[i*4+3]>127?1:0;
   soft.a[i]=Math.round(a*255);soft.f[i]=1;
   if(a>=0.5){soft.rgb[i*3]=Math.max(0,Math.min(255,br+(R0-br)/a));soft.rgb[i*3+1]=Math.max(0,Math.min(255,bg+(G0-bg)/a));soft.rgb[i*3+2]=Math.max(0,Math.min(255,bb+(B0-bb)/a))}else{soft.rgb[i*3]=fr;soft.rgb[i*3+1]=fg;soft.rgb[i*3+2]=fb}
   if(!R.mark[i]){R.mark[i]=1;R.touched.push(i)}}}
 function refineEnd(){const R=refining;refining=null;lx.clearRect(0,0,lc.width,lc.height);if(!R||!R.touched.length)return;
  const w=over.width,h=over.height,e=new ImageData(w,h),a=new ImageData(w,h);
  for(const i of R.touched){e.data[i*4+3]=255;a.data[i*4]=255;a.data[i*4+1]=40;a.data[i*4+2]=40;a.data[i*4+3]=soft.a[i]}
  const c1=document.createElement('canvas'),c2=document.createElement('canvas');c1.width=c2.width=w;c1.height=c2.height=h;c1.getContext('2d').putImageData(e,0,0);c2.getContext('2d').putImageData(a,0,0);
  strokes.push({two:[c1,c2]});redraw()}
 // ---- souris
 over.addEventListener('pointerdown',ev=>{
  if(ev.button===1||tool==='pan'){ev.preventDefault();over.setPointerCapture(ev.pointerId);pan={x:ev.clientX,y:ev.clientY,l:o.view.scrollLeft,t:o.view.scrollTop};return}
  if(ev.button!==0||!o.canDraw())return;ev.preventDefault();
  if(tool==='wand'){wandAt(ev);return}
  if(tool==='lasso'){lassoDown(ev);return}
  if(tool==='rect'||tool==='ellipse'||tool==='crop'){over.setPointerCapture(ev.pointerId);const p=pos(ev);shape={kind:tool,a:p,b:p,alt:ev.altKey};return}
  if(tool==='refine'&&soft){refineDown(ev);return}
  if(o.pixel&&o.pixel.names.indexOf(tool)>=0){pixDrag=!!o.pixel.down(tool,pos(ev),radius(),ev);if(pixDrag)over.setPointerCapture(ev.pointerId);return}
  over.setPointerCapture(ev.pointerId);drawing={erase:tool==='eraser',r:radius(),pts:[pos(ev)]};strokes.push(drawing);drawStroke(drawing)});
 over.addEventListener('pointermove',ev=>{ring(ev);
  if(pan){o.view.scrollLeft=pan.l-(ev.clientX-pan.x);o.view.scrollTop=pan.t-(ev.clientY-pan.y);return}
  if(freeDrawing&&las){const p=pos(ev).map(Math.round),q=las.pts[las.pts.length-1];if(Math.abs(p[0]-q[0])+Math.abs(p[1]-q[1])>=2){las.pts.push(p);lassoDraw()}return}
  if(las&&tool==='lasso'){const p=pos(ev).map(Math.round);if(las.mode==='mag'){las.cur=p;if(!las.q){las.q=1;requestAnimationFrame(()=>{if(!las)return;las.q=0;las.live=wire(las.pts[las.pts.length-1],las.cur);lassoDraw()})}}else{las.live=[p];lassoDraw()}return}
  if(shape){shape.b=pos(ev);shapeDraw();return}
  if(refining){refineMove(pos(ev));return}
  if(pixDrag){o.pixel.move(pos(ev),radius());return}
  if(!drawing)return;const p=pos(ev);drawing.pts.push(p);const n=drawing.pts.length;octx.save();octx.globalCompositeOperation=drawing.erase?'destination-out':'source-over';octx.strokeStyle='#ff2828';octx.lineCap='round';octx.lineWidth=drawing.r*2;octx.beginPath();octx.moveTo(drawing.pts[n-2][0],drawing.pts[n-2][1]);octx.lineTo(p[0],p[1]);octx.stroke();octx.restore()});
 const end=()=>{pan=null;if(drawing){drawing=null;changed()}if(freeDrawing)lassoClose();if(shape)shapeEnd();if(refining)refineEnd();if(pixDrag){pixDrag=false;o.pixel.up()}};
 over.addEventListener('pointerup',end);over.addEventListener('pointercancel',end);over.addEventListener('pointerleave',()=>{o.ring.style.display='none'});
 over.addEventListener('dblclick',()=>{if(las&&tool==='lasso'&&las.mode!=='free')lassoClose()});
 window.addEventListener('keydown',e=>{if(!las||tool!=='lasso')return;const tg=e.target&&e.target.tagName;if(tg==='INPUT'||tg==='TEXTAREA'||tg==='SELECT')return;
  if(e.key==='Enter'){e.preventDefault();lassoClose()}else if(e.key==='Escape'){e.preventDefault();cancelLasso()}
  else if(e.key==='Backspace'){e.preventDefault();if(las.anchors.length>1){las.anchors.pop();las.ai.pop();las.pts=las.pts.slice(0,las.ai[las.ai.length-1]);las.live=[];lassoDraw()}else cancelLasso()}});
 // ---- choix de l'outil
 const NAMES={brush:o.brushBtn,eraser:o.eraserBtn,wand:o.wandBtn,pan:o.handBtn,lasso:o.lassoBtn,rect:o.rectBtn,ellipse:o.ellipseBtn,refine:o.refineBtn,crop:o.cropBtn};
 function setTool(t){cancelLasso();shape=null;tool=t;Object.keys(NAMES).forEach(n=>{if(NAMES[n])NAMES[n].classList.toggle('on',t===n)});o.view.classList.toggle('hand',t==='pan');over.style.cursor=t==='pan'?'grab':'crosshair';if(o.onTool)o.onTool(t);if(o.hint){const h=o.hint(t);if(h)setProgress(h)}}
 Object.keys(NAMES).forEach(n=>{if(NAMES[n])NAMES[n].addEventListener('click',()=>setTool(n))});
 o.undoBtn.addEventListener('click',()=>{strokes.pop();redraw()});o.clearBtn.addEventListener('click',()=>{strokes=[];if(soft)soft.f.fill(0);redraw()});o.invertBtn.addEventListener('click',()=>{if(!over.width)return;strokes.push({inv:true});redraw()});
 function setMask(m){strokes.push({set:toCanvasMask(m)});redraw()}
 return {redraw,area,alphaData,setTool,getTool:()=>tool,getSoft:()=>soft,
  clear(){strokes=[];if(soft)soft.f.fill(0);redraw()},
  reset(w,h){cancelLasso();strokes=[];over.width=w;over.height=h;lc.width=w;lc.height=h;octx.clearRect(0,0,w,h);if(o.refineBtn)soft={a:new Uint8Array(w*h),f:new Uint8Array(w*h),rgb:new Uint8ClampedArray(w*h*3)};changed()},
  addBitmap(c){strokes=[{bmp:c}];redraw()},
  selectAll(){if(!over.width)return;const m=new Uint8Array(over.width*over.height).fill(1);setMask(m)},
  grow(r){if(!over.width||!area())return;setMask(morph(binary(),over.width,over.height,r,true))},
  shrinkSel(r){if(!over.width||!area())return;setMask(morph(binary(),over.width,over.height,r,false))},
  smooth(r){if(!over.width||!area())return;const w=over.width,h=over.height,b=binary(),f=new Float32Array(w*h);for(let i=0;i<f.length;i++)f[i]=b[i];const s=boxBlurF(boxBlurF(f,w,h,r),w,h,r),m=new Uint8Array(w*h);for(let i=0;i<m.length;i++)m[i]=s[i]>0.5?1:0;setMask(m)},
  exportMask(){const m=document.createElement('canvas');m.width=over.width;m.height=over.height;const c=m.getContext('2d');const src=alphaData();const out=c.createImageData(m.width,m.height);
   for(let i=0;i<src.data.length;i+=4){const v=src.data[i+3]>127?255:0;out.data[i]=out.data[i+1]=out.data[i+2]=v;out.data[i+3]=255}c.putImageData(out,0,0);return m}};
}

const base=$('rtBase'),bctx=base.getContext('2d'),spc=$('rtSprite'),spx=spc.getContext('2d'),pasteC=document.createElement('canvas'),pctx=pasteC.getContext('2d',{willReadFrequently:true});
const PIX_NAMES=['blur','sharpen','smudge','decor','clone','dodge','burn','sponge','desat','heal','redeye','pipette'];
function syncPixSelect(t){$('rtPixTool').value=PIX_NAMES.indexOf(t)>=0?t:''}
const HINT_MAIN={wand:'Baguette magique : clique sur une zone de couleur proche. Alt + clic retire de la sélection.',lasso:'Lasso : clique pour poser des points autour de la zone ; en magnétique la ligne suit les contours. Entrée ou clic sur le point vert pour fermer, Échap pour annuler, Retour arrière pour reculer, Alt au premier clic pour retirer de la sélection.',rect:'Rectangle : glisse sur l’image (Alt au départ pour retirer).',ellipse:'Ellipse : glisse sur l’image (Alt au départ pour retirer).',crop:'Recadrer : glisse un rectangle sur l’image.',brush:'',eraser:'',pan:'Déplacer : glisse l’image zoomée.'};
function hintMain(t){return PIX_HINTS[t]||HINT_MAIN[t]||''}
function hintSrc(t){return {lasso:HINT_MAIN.lasso,rect:HINT_MAIN.rect,ellipse:HINT_MAIN.ellipse,wand:HINT_MAIN.wand,refine:'Affiner le bord : passe le pinceau sur les cheveux ou les bords fins, en couvrant à la fois un peu de fond et un peu de sujet. La transparence est calculée à partir des couleurs locales.',pan:HINT_MAIN.pan}[t]||''}
const view=makeView({view:$('rtView'),stage:$('rtStage'),canvas:base,zin:$('rtZoomIn'),zout:$('rtZoomOut'),zfit:$('rtZoomFit'),label:$('rtZoomVal')});
const painter=makePainter({over:$('rtOver'),las:$('rtLas'),view:$('rtView'),stage:$('rtStage'),ring:$('rtRing'),size:$('rtSize'),tol:$('rtTol'),contig:$('rtContig'),areaEl:$('rtArea'),brushBtn:$('rtBrush'),eraserBtn:$('rtEraser'),wandBtn:$('rtWand'),handBtn:$('rtHand'),lassoBtn:$('rtLasso'),lassoMode:$('rtLassoMode'),rectBtn:$('rtRect'),ellipseBtn:$('rtEllipse'),undoBtn:$('rtUndo'),clearBtn:$('rtClear'),invertBtn:$('rtInvert'),
 pixel:{names:PIX_NAMES,down:(t,p,r,e)=>pixelApi.down(t,p,r,e),move:(p,r)=>pixelApi.move(p,r),up:()=>pixelApi.up()},onCrop:(x,y,w,h)=>doCrop(x,y,w,h),hint:hintMain,onTool:syncPixSelect,
 pixels:()=>bctx.getImageData(0,0,base.width,base.height),canDraw:()=>hasImage&&!currentJob&&!sprite});
const srcBase=$('rtSrcBase'),sctx=srcBase.getContext('2d',{willReadFrequently:true});
const srcView=makeView({view:$('rtSrcView'),stage:$('rtSrcStage'),canvas:srcBase,zin:$('rtSrcZoomIn'),zout:$('rtSrcZoomOut'),zfit:$('rtSrcZoomFit'),label:$('rtSrcZoomVal')});
const srcPainter=makePainter({over:$('rtSrcOver'),las:$('rtSrcLas'),view:$('rtSrcView'),stage:$('rtSrcStage'),ring:$('rtSrcRing'),size:$('rtSrcSize'),tol:$('rtSrcTol'),contig:$('rtSrcContig'),areaEl:$('rtSrcArea'),brushBtn:$('rtSrcBrush'),eraserBtn:$('rtSrcEraser'),wandBtn:$('rtSrcWand'),handBtn:$('rtSrcHand'),lassoBtn:$('rtSrcLasso'),lassoMode:$('rtSrcLassoMode'),rectBtn:$('rtSrcRect'),ellipseBtn:$('rtSrcEllipse'),refineBtn:$('rtSrcRefine'),undoBtn:$('rtSrcUndo'),clearBtn:$('rtSrcClear'),invertBtn:$('rtSrcInvert'),hint:hintSrc,
 pixels:()=>sctx.getImageData(0,0,srcBase.width,srcBase.height),canDraw:()=>srcLoaded});
$('rtPixTool').addEventListener('change',()=>{const v=$('rtPixTool').value;painter.setTool(v||'brush')});
const selPx=()=>Math.max(1,Math.min(100,parseInt($('rtSelPx').value,10)||4));
$('rtSelGrow').addEventListener('click',()=>painter.grow(selPx()));$('rtSelShrink').addEventListener('click',()=>painter.shrinkSel(selPx()));$('rtSelSmooth').addEventListener('click',()=>painter.smooth(selPx()));$('rtSelAll').addEventListener('click',()=>painter.selectAll());
const srcPx=()=>Math.max(1,Math.min(100,parseInt($('rtSrcSelPx').value,10)||3));
$('rtSrcGrow').addEventListener('click',()=>srcPainter.grow(srcPx()));$('rtSrcShrink').addEventListener('click',()=>srcPainter.shrinkSel(srcPx()));$('rtSrcSmooth').addEventListener('click',()=>srcPainter.smooth(srcPx()));
// ---------- historique (annuler / rétablir) : poses, pinceaux, réglages, rotations, recadrage
function snapNow(withPaste){return {w:base.width,h:base.height,b:bctx.getImageData(0,0,base.width,base.height),p:withPaste?pctx.getImageData(0,0,base.width,base.height):null,hp:hasPaste}}
function pushHist(withPaste){placeHist.push(snapNow(withPaste));if(placeHist.length>5)placeHist.shift();redoHist=[];syncPasteButtons()}
function resizeAll(w,h){base.width=spc.width=pasteC.width=w;base.height=spc.height=pasteC.height=h;painter.reset(w,h);view.apply()}
function restoreSnap(s){if(s.w!==base.width||s.h!==base.height)resizeAll(s.w,s.h);bctx.putImageData(s.b,0,0);if(s.p)pctx.putImageData(s.p,0,0);hasPaste=s.hp}
function undoHist(){if(sprite||!placeHist.length)return;const s=placeHist.pop();redoHist.push(snapNow(true));restoreSnap(s);syncPasteButtons();setProgress('Dernière modification annulée.')}
function redoHistory(){if(sprite||!redoHist.length)return;const s=redoHist.pop();placeHist.push(snapNow(true));restoreSnap(s);syncPasteButtons();setProgress('Modification rétablie.')}
$('rtRedo').addEventListener('click',redoHistory);
// ---------- pinceaux de retouche (sur l'image principale)
const PIX={names:['blur','sharpen','smudge','decor','clone','dodge','burn','sponge','desat','heal','redeye','pipette'],ref:null,cloneSrc:null,snap:null,off:null,carry:null,last:null,tool:null,lim:null,r:0};
const PIX_HINTS={blur:'Flou : passe sur les bords pour les adoucir. Règle Taille et Force.',sharpen:'Netteté : accentue les détails là où tu passes.',smudge:'Doigt : étale les couleurs comme dans de la peinture fraîche.',decor:'Couleur du décor : passe sur le bord de l’élément collé, la couleur de l’image autour est ramenée sur le bord (la texture reste). Alt + clic = choisir la couleur à la pipette ; « Auto » = couleur autour.',clone:'Tampon : Alt + clic sur la zone à copier, puis peins ailleurs.',dodge:'Éclaircir : éclaircit là où tu passes.',burn:'Assombrir : assombrit là où tu passes.',sponge:'Éponge : augmente les couleurs là où tu passes.',desat:'Éponge : réduit les couleurs là où tu passes.',heal:'Correcteur de taches : couvre un point ou un petit défaut avec les pixels autour (simple, sans texture).',redeye:'Yeux rouges : règle la Taille sur la taille de l’œil et clique dessus.',pipette:'Pipette : clique pour choisir la couleur de référence du pinceau « Couleur du décor ».'};
function falloff(d){const t=1-d*d;return t<=0?0:t*t}
function blurRegion(d,w,h,rad){const out=new Float32Array(w*h*3),tmp=new Float32Array(w*h*3);
 for(let c=0;c<3;c++){
  for(let y=0;y<h;y++){let s=0,cnt=0;const row=y*w;for(let x=-rad;x<=rad;x++){if(x>=0&&x<w){s+=d[(row+x)*4+c];cnt++}}
   for(let x=0;x<w;x++){tmp[(row+x)*3+c]=s/cnt;const add=x+rad+1,rem=x-rad;if(add<w){s+=d[(row+add)*4+c];cnt++}if(rem>=0){s-=d[(row+rem)*4+c];cnt--}}}
  for(let x=0;x<w;x++){let s=0,cnt=0;for(let y=-rad;y<=rad;y++){if(y>=0&&y<h){s+=tmp[(y*w+x)*3+c];cnt++}}
   for(let y=0;y<h;y++){out[(y*w+x)*3+c]=s/cnt;const add=y+rad+1,rem=y-rad;if(add<h){s+=tmp[(add*w+x)*3+c];cnt++}if(rem>=0){s-=tmp[(rem*w+x)*3+c];cnt--}}}}
 return out}
function sampleMean(p,rad){const x0=Math.max(0,Math.round(p[0]-rad)),y0=Math.max(0,Math.round(p[1]-rad)),x1=Math.min(base.width,Math.round(p[0]+rad)+1),y1=Math.min(base.height,Math.round(p[1]+rad)+1);if(x1-x0<1||y1-y0<1)return null;
 const d=bctx.getImageData(x0,y0,x1-x0,y1-y0).data;let r=0,g=0,b=0,n=d.length/4;for(let i=0;i<d.length;i+=4){r+=d[i];g+=d[i+1];b+=d[i+2]}return [r/n,g/n,b/n]}
function ringMean(cx,cy,r){const R=Math.ceil(r*1.9),x0=Math.max(0,cx-R),y0=Math.max(0,cy-R),x1=Math.min(base.width,cx+R+1),y1=Math.min(base.height,cy+R+1),w=x1-x0,h=y1-y0;if(w<2||h<2)return null;
 const im=bctx.getImageData(x0,y0,w,h).data,pm=pctx.getImageData(x0,y0,w,h).data;let s=[0,0,0],n=0,s2=[0,0,0],n2=0;
 for(let y=0;y<h;y++)for(let x=0;x<w;x++){const dd=Math.hypot(x+x0-cx,y+y0-cy);if(dd<r*1.1||dd>r*1.9)continue;const i=(y*w+x)*4;s2[0]+=im[i];s2[1]+=im[i+1];s2[2]+=im[i+2];n2++;if(pm[i+3]<20){s[0]+=im[i];s[1]+=im[i+1];s[2]+=im[i+2];n++}}
 const u=n>=6?s:s2,c=n>=6?n:n2;return c?[u[0]/c,u[1]/c,u[2]/c]:null}
function updateSwatch(){const c=PIX.ref;$('rtRefSwatch').style.background=c?'rgb('+Math.round(c[0])+','+Math.round(c[1])+','+Math.round(c[2])+')':'transparent';$('rtRefTxt').textContent=c?'choisie':'auto (autour du pinceau)'}
function pixDab(tool,cx,cy,r){
 cx=Math.round(cx);cy=Math.round(cy);r=Math.max(2,Math.round(r));const W=base.width,H=base.height,ex=tool==='heal'?4:0,R=r+ex,x0=Math.max(0,cx-R),y0=Math.max(0,cy-R),x1=Math.min(W,cx+R+1),y1=Math.min(H,cy+R+1),w=x1-x0,h=y1-y0;if(w<1||h<1)return;
 const str=Math.max(0.02,parseInt($('rtForce').value,10)/100),im=bctx.getImageData(x0,y0,w,h),d=im.data,lim=PIX.lim;
 let bl=null,orig=null,M=null,m=null;
 if(tool==='blur')bl=blurRegion(d,w,h,Math.max(1,Math.round(r*(0.1+0.25*str))));
 if(tool==='sharpen')bl=blurRegion(d,w,h,Math.max(1,Math.round(r*0.12)));
 if(tool==='heal')orig=new Uint8ClampedArray(d);
 if(tool==='decor'){M=PIX.ref||ringMean(cx,cy,r);if(!M)return;m=[0,0,0];let ws=0;for(let y=0;y<h;y++)for(let x=0;x<w;x++){const dd=Math.hypot(x+x0-cx,y+y0-cy)/r;if(dd>=1)continue;const f=falloff(dd),i=(y*w+x)*4;m[0]+=d[i]*f;m[1]+=d[i+1]*f;m[2]+=d[i+2]*f;ws+=f}if(ws<=0)return;m[0]/=ws;m[1]/=ws;m[2]/=ws}
 const S=2*r+1,car=PIX.carry,snap=PIX.snap,off=PIX.off;
 for(let y=0;y<h;y++)for(let x=0;x<w;x++){const X=x+x0,Y=y+y0,dd=Math.hypot(X-cx,Y-cy)/r;if(dd>=1)continue;let f=falloff(dd);if(f<=0.001)continue;
  if(lim){f*=lim[(Y*W+X)*4+3]/255;if(f<=0.001)continue}
  const i=(y*w+x)*4,j=(y*w+x)*3;let R0=d[i],G0=d[i+1],B0=d[i+2];
  switch(tool){
   case 'blur':{const a=f*Math.min(1,str*1.4);d[i]=R0+(bl[j]-R0)*a;d[i+1]=G0+(bl[j+1]-G0)*a;d[i+2]=B0+(bl[j+2]-B0)*a;break}
   case 'sharpen':{const a=f*str*1.5;d[i]=R0+(R0-bl[j])*a;d[i+1]=G0+(G0-bl[j+1])*a;d[i+2]=B0+(B0-bl[j+2])*a;break}
   case 'smudge':{const ci=((Y-cy+r)*S+(X-cx+r))*3,a=f*Math.min(0.95,str*0.9),k=(0.04+0.2*(1-str))*f;d[i]=R0+(car[ci]-R0)*a;d[i+1]=G0+(car[ci+1]-G0)*a;d[i+2]=B0+(car[ci+2]-B0)*a;car[ci]+=(R0-car[ci])*k;car[ci+1]+=(G0-car[ci+1])*k;car[ci+2]+=(B0-car[ci+2])*k;break}
   case 'decor':{const a=f*str*0.7;d[i]=R0+(M[0]-m[0])*a;d[i+1]=G0+(M[1]-m[1])*a;d[i+2]=B0+(M[2]-m[2])*a;break}
   case 'clone':{const sx=X-off[0],sy=Y-off[1];if(sx<0||sy<0||sx>=W||sy>=H)break;const si=(sy*W+sx)*4,a=Math.sqrt(f)*str;d[i]=R0+(snap.data[si]-R0)*a;d[i+1]=G0+(snap.data[si+1]-G0)*a;d[i+2]=B0+(snap.data[si+2]-B0)*a;break}
   case 'dodge':{const a=f*str*0.25;d[i]=R0+(255-R0)*a;d[i+1]=G0+(255-G0)*a;d[i+2]=B0+(255-B0)*a;break}
   case 'burn':{const a=1-f*str*0.25;d[i]=R0*a;d[i+1]=G0*a;d[i+2]=B0*a;break}
   case 'sponge':case 'desat':{const g=0.299*R0+0.587*G0+0.114*B0,k=1+(tool==='sponge'?1:-1)*f*str*0.35;d[i]=g+(R0-g)*k;d[i+1]=g+(G0-g)*k;d[i+2]=g+(B0-g)*k;break}
   case 'heal':{const ys=Y-cy,xs=X-cx,hx=Math.sqrt(Math.max(0,r*r-ys*ys)),hy=Math.sqrt(Math.max(0,r*r-xs*xs));
    const xl=Math.max(x0,Math.round(cx-hx)-3),xr=Math.min(x1-1,Math.round(cx+hx)+3),yt=Math.max(y0,Math.round(cy-hy)-3),yb=Math.min(y1-1,Math.round(cy+hy)+3);
    const pts=[[xl,Y,X-xl],[xr,Y,xr-X],[X,yt,Y-yt],[X,yb,yb-Y]];let sr=0,sg=0,sb=0,sw=0;
    for(const q of pts){if(q[2]<=0)continue;const k=(q[1]-y0)*w+(q[0]-x0),wt=1/q[2];sr+=orig[k*4]*wt;sg+=orig[k*4+1]*wt;sb+=orig[k*4+2]*wt;sw+=wt}
    if(sw>0){const a=Math.min(1,f*2.5)*Math.min(1,str*1.6);d[i]=R0+(sr/sw-R0)*a;d[i+1]=G0+(sg/sw-G0)*a;d[i+2]=B0+(sb/sw-B0)*a}break}
   case 'redeye':{const mx=Math.max(G0,B0);if(R0>60&&R0>1.4*mx){const wgt=Math.min(1,f*3*Math.min(1,(R0-1.4*mx)/(R0+1)*4)),t=(G0+B0)/2*0.85;d[i]=R0+(t-R0)*wgt;d[i+1]=G0*(1-0.2*wgt);d[i+2]=B0*(1-0.2*wgt)}break}
  }}
 bctx.putImageData(im,x0,y0)}
const pixelApi={
 down(tool,p,r,ev){
  if(tool==='pipette'){const c=sampleMean(p,Math.max(1,r*0.25));if(c){PIX.ref=c;updateSwatch();setProgress('Couleur de référence choisie pour le pinceau « Couleur du décor ».')}return false}
  if(ev.altKey&&tool==='clone'){PIX.cloneSrc=[p[0],p[1]];setProgress('Point de départ du tampon fixé. Peins maintenant à l’endroit à retoucher.');return false}
  if(ev.altKey&&tool==='decor'){const c=sampleMean(p,Math.max(1,r*0.25));if(c){PIX.ref=c;updateSwatch();setProgress('Couleur de référence choisie à la pipette.')}return false}
  if(tool==='clone'&&!PIX.cloneSrc){setProgress('Tampon : fais d’abord Alt + clic sur la zone à copier.',true);return false}
  pushHist(false);
  PIX.lim=($('rtLimitSel').checked&&painter.area()>0)?painter.alphaData().data:null;
  PIX.snap=tool==='clone'?bctx.getImageData(0,0,base.width,base.height):null;PIX.off=tool==='clone'?[Math.round(p[0]-PIX.cloneSrc[0]),Math.round(p[1]-PIX.cloneSrc[1])]:null;
  PIX.last=p;PIX.tool=tool;PIX.r=Math.max(2,Math.round(r));
  if(tool==='smudge'){const S=2*PIX.r+1,c=new Float32Array(S*S*3),cx=Math.round(p[0]),cy=Math.round(p[1]),W=base.width,H=base.height,rx0=Math.max(0,cx-PIX.r),ry0=Math.max(0,cy-PIX.r),rx1=Math.min(W,cx+PIX.r+1),ry1=Math.min(H,cy+PIX.r+1);
   if(rx1<=rx0||ry1<=ry0)return false;const rd=bctx.getImageData(rx0,ry0,rx1-rx0,ry1-ry0).data,rw=rx1-rx0;
   for(let y=0;y<S;y++)for(let x=0;x<S;x++){const X=Math.min(rx1-1,Math.max(rx0,cx-PIX.r+x))-rx0,Y=Math.min(ry1-1,Math.max(ry0,cy-PIX.r+y))-ry0,q=(Y*rw+X)*4;c[(y*S+x)*3]=rd[q];c[(y*S+x)*3+1]=rd[q+1];c[(y*S+x)*3+2]=rd[q+2]}
   PIX.carry=c}
  pixDab(tool,p[0],p[1],r);
  if(tool==='redeye'){setProgress('Yeux rouges corrigés (annulable).');return false}
  return true},
 move(p,r){const l=PIX.last,dx=p[0]-l[0],dy=p[1]-l[1],n=Math.max(1,Math.floor(Math.hypot(dx,dy)/Math.max(1,r*0.2)));for(let i=1;i<=n;i++)pixDab(PIX.tool,l[0]+dx*i/n,l[1]+dy*i/n,r);PIX.last=p},
 up(){PIX.snap=null;PIX.carry=null;PIX.lim=null}};
$('rtRefAuto').addEventListener('click',()=>{PIX.ref=null;updateSwatch()});
// ---------- réglages de l'image (sur toute l'image, ou seulement sur la zone peinte si la case est cochée)
function fxPixels(fn){
 if(!hasImage||sprite||currentJob){setProgress('Termine d’abord l’élément en cours ou attends la fin de la retouche.',true);return}
 pushHist(false);const W=base.width,H=base.height,im=bctx.getImageData(0,0,W,H),d=im.data,lim=($('rtLimitSel').checked&&painter.area()>0)?painter.alphaData().data:null,o3=[0,0,0];
 for(let i=0;i<W*H;i++){let f=1;if(lim){f=lim[i*4+3]/255;if(f<=0)continue}fn(d[i*4],d[i*4+1],d[i*4+2],o3);d[i*4]+=(o3[0]-d[i*4])*f;d[i*4+1]+=(o3[1]-d[i*4+1])*f;d[i*4+2]+=(o3[2]-d[i*4+2])*f}
 bctx.putImageData(im,0,0)}
function fxConv(blurMode){
 if(!hasImage||sprite||currentJob){setProgress('Termine d’abord l’élément en cours ou attends la fin de la retouche.',true);return}
 const amt=parseInt($('rtFxAmt').value,10);pushHist(false);const W=base.width,H=base.height,im=bctx.getImageData(0,0,W,H),d=im.data,lim=($('rtLimitSel').checked&&painter.area()>0)?painter.alphaData().data:null,bl=blurRegion(d,W,H,blurMode?amt:2),k=blurMode?1:amt/8;
 for(let i=0;i<W*H;i++){let f=lim?lim[i*4+3]/255:1;if(f<=0)continue;for(let c=0;c<3;c++){const v=d[i*4+c],b=bl[i*3+c],t=blurMode?b:v+(v-b)*k;d[i*4+c]=v+(t-v)*f}}
 bctx.putImageData(im,0,0)}
function readFxSliders(){const g=id=>parseInt($(id).value,10);return {bri:g('rtFxBri'),con:g('rtFxCon'),sat:g('rtFxSat'),hue:g('rtFxHue'),tmp:g('rtFxTmp'),sh:g('rtFxSh'),hl:g('rtFxHl')}}
function syncFxSliderLabels(){['Bri','Con','Sat','Hue','Tmp','Sh','Hl','Amt'].forEach(k=>{$('rtFx'+k+'Val').textContent=$('rtFx'+k).value})}
['Bri','Con','Sat','Hue','Tmp','Sh','Hl','Amt'].forEach(k=>$('rtFx'+k).addEventListener('input',syncFxSliderLabels));
$('rtFxApply').addEventListener('click',()=>{const p=readFxSliders();if(!(p.bri||p.con||p.sat||p.hue||p.tmp||p.sh||p.hl)){setProgress('Déplace d’abord un des curseurs de réglage.',true);return}
 const sat=1+p.sat/100,con=1+p.con/100,bri=p.bri*2.55,a=p.hue*Math.PI/180,c=Math.cos(a),s=Math.sin(a),tm=p.tmp*0.45;
 const m=[0.213+c*0.787-s*0.213,0.715-c*0.715-s*0.715,0.072-c*0.072+s*0.928,0.213-c*0.213+s*0.143,0.715+c*0.285+s*0.140,0.072-c*0.072-s*0.283,0.213-c*0.213-s*0.787,0.715-c*0.715+s*0.715,0.072+c*0.928+s*0.072];
 fxPixels((r,g,b,o)=>{const L=(0.299*r+0.587*g+0.114*b)/255,gr=0.299*r+0.587*g+0.114*b;r=gr+(r-gr)*sat;g=gr+(g-gr)*sat;b=gr+(b-gr)*sat;
  if(p.hue){const r2=m[0]*r+m[1]*g+m[2]*b,g2=m[3]*r+m[4]*g+m[5]*b,b2=m[6]*r+m[7]*g+m[8]*b;r=r2;g=g2;b=b2}
  const add=bri+p.sh*2.55*0.6*(1-L)*(1-L)+p.hl*2.55*0.6*L*L;
  o[0]=Math.max(0,Math.min(255,(r-128)*con+128+add+tm));o[1]=Math.max(0,Math.min(255,(g-128)*con+128+add));o[2]=Math.max(0,Math.min(255,(b-128)*con+128+add-tm))});
 ['Bri','Con','Sat','Hue','Tmp','Sh','Hl'].forEach(k=>{$('rtFx'+k).value=0});syncFxSliderLabels();setProgress('Réglages appliqués (annulable).')});
$('rtFxSharpen').addEventListener('click',()=>{fxConv(false);setProgress('Netteté appliquée (annulable).')});
$('rtFxBlur').addEventListener('click',()=>{fxConv(true);setProgress('Flou appliqué (annulable).')});
$('rtFxBW').addEventListener('click',()=>{fxPixels((r,g,b,o)=>{const l=0.299*r+0.587*g+0.114*b;o[0]=o[1]=o[2]=l});setProgress('Noir et blanc appliqué (annulable).')});
$('rtFxAuto').addEventListener('click',()=>{if(!hasImage||sprite)return;const W=base.width,H=base.height,d=bctx.getImageData(0,0,W,H).data,lo=[0,0,0],hi=[255,255,255];
 for(let c=0;c<3;c++){const hist=new Uint32Array(256);for(let i=0;i<W*H;i++)hist[d[i*4+c]]++;const tot=W*H;let acc=0;for(let v=0;v<256;v++){acc+=hist[v];if(acc>=tot*0.005){lo[c]=v;break}}acc=0;for(let v=255;v>=0;v--){acc+=hist[v];if(acc>=tot*0.005){hi[c]=v;break}}if(hi[c]-lo[c]<20){lo[c]=0;hi[c]=255}}
 fxPixels((r,g,b,o)=>{o[0]=Math.max(0,Math.min(255,(r-lo[0])*255/(hi[0]-lo[0])));o[1]=Math.max(0,Math.min(255,(g-lo[1])*255/(hi[1]-lo[1])));o[2]=Math.max(0,Math.min(255,(b-lo[2])*255/(hi[2]-lo[2])))});setProgress('Niveaux automatiques appliqués (annulable).')});
// ---------- image : rotation, miroir, redimensionnement, recadrage
function geom(nw,nh,tr){
 if(!hasImage||sprite||currentJob){setProgress('Termine d’abord l’élément en cours ou attends la fin de la retouche.',true);return}
 nw=Math.max(64,Math.min(MAXSIDE,Math.round(nw)));nh=Math.max(64,Math.min(MAXSIDE,Math.round(nh)));
 pushHist(true);const a=document.createElement('canvas'),b=document.createElement('canvas');a.width=base.width;a.height=base.height;b.width=base.width;b.height=base.height;a.getContext('2d').drawImage(base,0,0);b.getContext('2d').drawImage(pasteC,0,0);
 base.width=spc.width=pasteC.width=nw;base.height=spc.height=pasteC.height=nh;
 [[bctx,a],[pctx,b]].forEach(([cx,src])=>{cx.save();cx.imageSmoothingQuality='high';tr(cx,nw,nh,src);cx.restore()});
 painter.reset(nw,nh);view.apply();$('rtInfo').textContent='Image : '+origName+' · '+nw+'×'+nh+' px (modifiée)'}
$('rtRotL').addEventListener('click',()=>geom(base.height,base.width,(c,nw,nh,s)=>{c.translate(0,nh);c.rotate(-Math.PI/2);c.drawImage(s,0,0)}));
$('rtRotR').addEventListener('click',()=>geom(base.height,base.width,(c,nw,nh,s)=>{c.translate(nw,0);c.rotate(Math.PI/2);c.drawImage(s,0,0)}));
$('rtFlipX').addEventListener('click',()=>geom(base.width,base.height,(c,nw,nh,s)=>{c.translate(nw,0);c.scale(-1,1);c.drawImage(s,0,0)}));
$('rtFlipY').addEventListener('click',()=>geom(base.width,base.height,(c,nw,nh,s)=>{c.translate(0,nh);c.scale(1,-1);c.drawImage(s,0,0)}));
$('rtResizeGo').addEventListener('click',()=>{const k=parseInt($('rtResizePct').value,10)/100;if(!(k>0)){setProgress('Indique un pourcentage entre 10 et 200.',true);return}geom(base.width*k,base.height*k,(c,nw,nh,s)=>{c.drawImage(s,0,0,nw,nh)})});
$('rtCropGo').addEventListener('click',()=>{painter.setTool('crop')});
function doCrop(x,y,w,h){geom(w,h,(c,nw,nh,s)=>{c.drawImage(s,x,y,w,h,0,0,nw,nh)});painter.setTool('brush')}

function maskArea(){return hasImage?painter.area():0}
async function readFile(file){
 if(!file||!/^image\/(png|jpeg|webp)$/.test(file.type||'')){setProgress('Format non pris en charge : utilise une image PNG, JPEG ou WebP.',true);return null}
 if(file.size>40*1024*1024){setProgress('Fichier trop gros (40 Mo au maximum).',true);return null}
 let bmp;try{bmp=await loadBitmap(file)}catch(e){setProgress('Cette image ne peut pas être lue.',true);return null}
 if(bmp.width<64||bmp.height<64){setProgress('Image trop petite (64 pixels minimum de chaque côté).',true);return null}
 const k=Math.min(1,MAXSIDE/Math.max(bmp.width,bmp.height));return {bmp,w0:bmp.width,h0:bmp.height,w:Math.round(bmp.width*k),h:Math.round(bmp.height*k),k}}
// ---------- image principale
async function setImage(file,name){
 const r=await readFile(file);if(!r)return;
 base.width=spc.width=r.w;base.height=spc.height=r.h;pasteC.width=r.w;pasteC.height=r.h;bctx.clearRect(0,0,r.w,r.h);bctx.drawImage(r.bmp,0,0,r.w,r.h);if(r.bmp.close)r.bmp.close();
 origCanvas=document.createElement('canvas');origCanvas.width=r.w;origCanvas.height=r.h;origCanvas.getContext('2d').drawImage(base,0,0);
 painter.reset(r.w,r.h);hasImage=true;origName=name||'image';endSprite();clearPaste();
 $('rtInfo').textContent='Image : '+origName+' · '+r.w0+'×'+r.h0+' px'+(r.k<1?' (réduite à '+r.w+'×'+r.h+' pour le calcul ; le résultat aura cette taille)':'');
 $('rtEditor').classList.remove('hidden');$('rtForm').classList.remove('hidden');$('rtDrop').classList.add('hidden');view.reset();setProgress('')}
function clearPaste(){pctx.clearRect(0,0,pasteC.width,pasteC.height);placeHist=[];redoHist=[];hasPaste=false;syncPasteButtons()}
function syncPasteButtons(){$('rtUndoPlace').classList.toggle('hidden',!placeHist.length);$('rtRedo').classList.toggle('hidden',!redoHist.length);$('rtHarmonize').classList.toggle('hidden',!hasPaste)}
function resetToOriginal(){if(!origCanvas)return;if(origCanvas.width!==base.width||origCanvas.height!==base.height)resizeAll(origCanvas.width,origCanvas.height);bctx.clearRect(0,0,base.width,base.height);bctx.drawImage(origCanvas,0,0);painter.clear();endSprite();clearPaste();view.reset()}
$('rtReset').addEventListener('click',resetToOriginal);
// ---------- deuxième image
async function setSource(file,name){
 const r=await readFile(file);if(!r)return;
 srcBase.width=r.w;srcBase.height=r.h;sctx.clearRect(0,0,r.w,r.h);sctx.drawImage(r.bmp,0,0,r.w,r.h);if(r.bmp.close)r.bmp.close();
 srcPainter.reset(r.w,r.h);srcLoaded=true;
 $('rtSrcInfo').textContent='2ᵉ image : '+(name||'image')+' · '+r.w0+'×'+r.h0+' px'+(r.k<1?' (réduite à '+r.w+'×'+r.h+')':'');
 $('rtSrcEditor').classList.remove('hidden');$('rtSrcDrop').classList.add('hidden');srcView.reset();setProgress('')}
function removeSource(){srcLoaded=false;srcPainter.reset(1,1);$('rtSrcEditor').classList.add('hidden');$('rtSrcDrop').classList.remove('hidden')}
$('rtSrcRemove').addEventListener('click',removeSource);
$('rtSrcPick').addEventListener('click',()=>$('rtSrcFile').click());$('rtSrcFile').addEventListener('change',()=>{const f=$('rtSrcFile').files[0];$('rtSrcFile').value='';if(f)setSource(f,f.name)});
// ---------- traitement de l'élément prélevé (tout en pixels, dans le navigateur)
function boxBlurF(src,w,h,r){if(r<1)return src;const tmp=new Float32Array(w*h),out=new Float32Array(w*h),ps=new Float64Array(Math.max(w,h)+1);
 for(let y=0;y<h;y++){ps[0]=0;for(let x=0;x<w;x++)ps[x+1]=ps[x]+src[y*w+x];for(let x=0;x<w;x++){const lo=Math.max(0,x-r),hi=Math.min(w-1,x+r);tmp[y*w+x]=(ps[hi+1]-ps[lo])/(hi-lo+1)}}
 for(let x=0;x<w;x++){ps[0]=0;for(let y=0;y<h;y++)ps[y+1]=ps[y]+tmp[y*w+x];for(let y=0;y<h;y++){const lo=Math.max(0,y-r),hi=Math.min(h-1,y+r);out[y*w+x]=(ps[hi+1]-ps[lo])/(hi-lo+1)}}
 return out}
function morph(m,w,h,r,dilate){const tmp=new Uint8Array(w*h),out=new Uint8Array(w*h),ps=new Int32Array(Math.max(w,h)+1);
 for(let y=0;y<h;y++){ps[0]=0;for(let x=0;x<w;x++)ps[x+1]=ps[x]+m[y*w+x];for(let x=0;x<w;x++){const c=ps[Math.min(w-1,x+r)+1]-ps[Math.max(0,x-r)];tmp[y*w+x]=dilate?(c>0?1:0):(c===2*r+1?1:0)}}
 for(let x=0;x<w;x++){ps[0]=0;for(let y=0;y<h;y++)ps[y+1]=ps[y]+tmp[y*w+x];for(let y=0;y<h;y++){const c=ps[Math.min(h-1,y+r)+1]-ps[Math.max(0,y-r)];out[y*w+x]=dilate?(c>0?1:0):(c===2*r+1?1:0)}}
 return out}
const LIN=new Float32Array(256);for(let i=0;i<256;i++){const c=i/255;LIN[i]=c<=0.04045?c/12.92:Math.pow((c+0.055)/1.055,2.4)}
function rgb2lab(r,g,b,o,i){const R=LIN[r],G=LIN[g],B2=LIN[b];let x=(0.4124564*R+0.3575761*G+0.1804375*B2)/0.95047,y=0.2126729*R+0.7151522*G+0.0721750*B2,z=(0.0193339*R+0.1191920*G+0.9503041*B2)/1.08883;
 const f=t=>t>0.008856?Math.cbrt(t):7.787*t+16/116;x=f(x);y=f(y);z=f(z);o[i]=116*y-16;o[i+1]=500*(x-y);o[i+2]=200*(y-z)}
function lab2rgb(L,a,b){const fy=(L+16)/116,fx=a/500+fy,fz=fy-b/200,fi=t=>{const t3=t*t*t;return t3>0.008856?t3:(t-16/116)/7.787};const x=fi(fx)*0.95047,y=fi(fy),z=fi(fz)*1.08883;
 let R=3.2404542*x-1.5371385*y-0.4985314*z,G=-0.9692660*x+1.8760108*y+0.0415560*z,B2=0.0556434*x-0.2040259*y+1.0572252*z;
 const g=t=>{t=Math.max(0,Math.min(1,t));return 255*(t<=0.0031308?12.92*t:1.055*Math.pow(t,1/2.4)-0.055)};return [g(R),g(G),g(B2)]}
function labStats(px,idx){let n=0;const m=[0,0,0],lab=new Float32Array(3);for(const i of idx){rgb2lab(px[i],px[i+1],px[i+2],lab,0);m[0]+=lab[0];m[1]+=lab[1];m[2]+=lab[2];n++}
 if(!n)return null;m[0]/=n;m[1]/=n;m[2]/=n;const s=[0,0,0];for(const i of idx){rgb2lab(px[i],px[i+1],px[i+2],lab,0);s[0]+=(lab[0]-m[0])**2;s[1]+=(lab[1]-m[1])**2;s[2]+=(lab[2]-m[2])**2}
 return {m,s:[Math.sqrt(s[0]/n)+1e-3,Math.sqrt(s[1]/n)+1e-3,Math.sqrt(s[2]/n)+1e-3]}}
const DEF_FX={shrink:2,clean:3,feather:2,bri:0,con:0,sat:0,hue:0,match:0};
// recalcule l'élément (contour réduit, couleur du bord nettoyée, bord adouci, réglages, adaptation au décor)
function renderSprite(){
 const sp=sprite;if(!sp)return;const w=sp.w,h=sp.h,n=w*h,P=sp.p;
 let sel=sp.sel;if(P.shrink>0)sel=morph(sel,w,h,P.shrink,false);
 const rgb=new Float32Array(n*3),src=sp.rgb;for(let i=0;i<n;i++){rgb[i*3]=src[i*4];rgb[i*3+1]=src[i*4+1];rgb[i*3+2]=src[i*4+2]}
 if(P.clean>0){ // les pixels du bord prennent la couleur moyenne de l'intérieur proche : plus de liseré du fond d'origine
  const inner=morph(sel,w,h,P.clean,false),ch=[new Float32Array(n),new Float32Array(n),new Float32Array(n)],wt=new Float32Array(n);
  for(let i=0;i<n;i++)if(inner[i]){wt[i]=1;ch[0][i]=rgb[i*3];ch[1][i]=rgb[i*3+1];ch[2][i]=rgb[i*3+2]}
  const r=P.clean*2+2,bw=boxBlurF(wt,w,h,r),bc=ch.map(c=>boxBlurF(c,w,h,r));
  for(let i=0;i<n;i++)if(sel[i]&&!inner[i]&&bw[i]>1e-4){rgb[i*3]=bc[0][i]/bw[i];rgb[i*3+1]=bc[1][i]/bw[i];rgb[i*3+2]=bc[2][i]/bw[i]}}
 let al=new Float32Array(n);for(let i=0;i<n;i++)al[i]=sel[i]?255:0;if(P.feather>0){al=boxBlurF(al,w,h,P.feather);al=boxBlurF(al,w,h,Math.max(1,Math.round(P.feather/2)))}
 if(sp.rf){for(let i=0;i<n;i++)if(sp.rf[i]){al[i]=sp.a0[i];rgb[i*3]=sp.F[i*3];rgb[i*3+1]=sp.F[i*3+1];rgb[i*3+2]=sp.F[i*3+2]}} // cheveux : transparence calculée
 // réglages de couleur
 if(P.bri||P.con||P.sat||P.hue){const sat=1+P.sat/100,con=1+P.con/100,bri=P.bri*2.55,a=P.hue*Math.PI/180,c=Math.cos(a),s=Math.sin(a);
  const m=[0.213+c*0.787-s*0.213,0.715-c*0.715-s*0.715,0.072-c*0.072+s*0.928,0.213-c*0.213+s*0.143,0.715+c*0.285+s*0.140,0.072-c*0.072-s*0.283,0.213-c*0.213-s*0.787,0.715-c*0.715+s*0.715,0.072+c*0.928+s*0.072];
  for(let i=0;i<n;i++){let r=rgb[i*3],g=rgb[i*3+1],b=rgb[i*3+2];const gr=0.299*r+0.587*g+0.114*b;r=gr+(r-gr)*sat;g=gr+(g-gr)*sat;b=gr+(b-gr)*sat;
   if(P.hue){const r2=m[0]*r+m[1]*g+m[2]*b,g2=m[3]*r+m[4]*g+m[5]*b,b2=m[6]*r+m[7]*g+m[8]*b;r=r2;g=g2;b=b2}
   rgb[i*3]=Math.max(0,Math.min(255,(r-128)*con+128+bri));rgb[i*3+1]=Math.max(0,Math.min(255,(g-128)*con+128+bri));rgb[i*3+2]=Math.max(0,Math.min(255,(b-128)*con+128+bri))}}
 // adaptation au décor : transfert de statistiques dans l'espace Lab (Reinhard), dosé par le curseur
 if(P.match>0&&sp.target){const px=new Uint8ClampedArray(n*4),idx=[];for(let i=0;i<n;i++){px[i*4]=rgb[i*3];px[i*4+1]=rgb[i*3+1];px[i*4+2]=rgb[i*3+2];if(sel[i])idx.push(i*4)}
  const st=labStats(px,idx);if(st){const t=sp.target,amt=P.match/100,k=[0,1,2].map(j=>Math.max(0.4,Math.min(2.5,t.s[j]/st.s[j]))),lab=new Float32Array(3);
   for(let i=0;i<n;i++){rgb2lab(px[i*4],px[i*4+1],px[i*4+2],lab,0);const L=lab[0]+((lab[0]-st.m[0])*k[0]+t.m[0]-lab[0])*amt,A=lab[1]+((lab[1]-st.m[1])*k[1]+t.m[1]-lab[1])*amt,Bv=lab[2]+((lab[2]-st.m[2])*k[2]+t.m[2]-lab[2])*amt;
    const o=lab2rgb(L,A,Bv);rgb[i*3]=o[0];rgb[i*3+1]=o[1];rgb[i*3+2]=o[2]}}}
 const cx=sp.cut.getContext('2d'),im=cx.createImageData(w,h),ax=sp.alpha.getContext('2d'),ai=ax.createImageData(w,h);
 for(let i=0;i<n;i++){const A=Math.max(0,Math.min(255,Math.round(al[i])));im.data[i*4]=rgb[i*3];im.data[i*4+1]=rgb[i*3+1];im.data[i*4+2]=rgb[i*3+2];im.data[i*4+3]=A;ai.data[i*4]=ai.data[i*4+1]=ai.data[i*4+2]=255;ai.data[i*4+3]=A}
 cx.putImageData(im,0,0);ax.putImageData(ai,0,0);drawSprite()}
function scheduleRender(){if(renderQueued)return;renderQueued=true;requestAnimationFrame(()=>{renderQueued=false;renderSprite()})}
function measureDecor(){ // couleurs et lumière de l'image sous l'élément (rectangle englobant, léger sous-échantillonnage)
 if(!sprite)return null;const sp=sprite,hw=sp.w*sp.scale/2,hh=sp.h*sp.scale/2,a=sp.rot*Math.PI/180,ex=Math.abs(hw*Math.cos(a))+Math.abs(hh*Math.sin(a)),ey=Math.abs(hw*Math.sin(a))+Math.abs(hh*Math.cos(a));
 const x0=Math.max(0,Math.floor(sp.cx-ex)),y0=Math.max(0,Math.floor(sp.cy-ey)),x1=Math.min(base.width,Math.ceil(sp.cx+ex)),y1=Math.min(base.height,Math.ceil(sp.cy+ey));
 if(x1-x0<4||y1-y0<4)return null;const d=bctx.getImageData(x0,y0,x1-x0,y1-y0).data,idx=[],step=Math.max(1,Math.floor(Math.sqrt((x1-x0)*(y1-y0)/60000)));
 const w=x1-x0;for(let y=0;y<y1-y0;y+=step)for(let x=0;x<w;x+=step)idx.push((y*w+x)*4);return labStats(d,idx)}
function readFx(){const g=id=>parseInt($(id).value,10);return {shrink:g('rtSpShrink'),clean:g('rtSpClean'),feather:g('rtSpFeather'),bri:g('rtSpBri'),con:g('rtSpCon'),sat:g('rtSpSat'),hue:g('rtSpHue'),match:g('rtSpMatchAmt')}}
function writeFx(p){[['rtSpShrink','shrink'],['rtSpClean','clean'],['rtSpFeather','feather'],['rtSpBri','bri'],['rtSpCon','con'],['rtSpSat','sat'],['rtSpHue','hue'],['rtSpMatchAmt','match']].forEach(([id,k])=>{$(id).value=p[k]});syncFxLabels()}
function syncFxLabels(){[['rtSpShrink'],['rtSpClean'],['rtSpFeather'],['rtSpBri'],['rtSpCon'],['rtSpSat'],['rtSpHue']].forEach(([id])=>{$(id+'Val').textContent=$(id).value});$('rtSpMatchVal').textContent=$('rtSpMatchAmt').value}
['rtSpShrink','rtSpClean','rtSpFeather','rtSpBri','rtSpCon','rtSpSat','rtSpHue','rtSpMatchAmt'].forEach(id=>$(id).addEventListener('input',()=>{syncFxLabels();if(sprite){sprite.p=readFx();scheduleRender()}}));
$('rtSpFxReset').addEventListener('click',()=>{writeFx(DEF_FX);if(sprite){sprite.p=readFx();scheduleRender()}});
$('rtSpMatch').addEventListener('click',()=>{if(!sprite)return;const t=measureDecor();if(!t){setProgress('Place d’abord l’élément sur une zone de l’image.',true);return}sprite.target=t;$('rtSpMatchAmt').value=100;syncFxLabels();sprite.p=readFx();renderSprite();setProgress('Élément adapté aux couleurs et à la lumière du décor. Ajuste le dosage avec le curseur « Adaptation au décor ». Si tu le déplaces ailleurs, reclique sur le bouton.')});
// prélèvement : la sélection (pinceau ou baguette) devient un élément avec un bord traitable
function cutElement(){
 if(sprite){setProgress('Pose ou abandonne d’abord l’élément en cours.',true);return}
 const w=srcBase.width,h=srcBase.height,a=srcPainter.alphaData().data;let x0=w,y0=h,x1=-1,y1=-1;
 for(let y=0;y<h;y++)for(let x=0;x<w;x++)if(a[(y*w+x)*4+3]>20){if(x<x0)x0=x;if(x>x1)x1=x;if(y<y0)y0=y;if(y>y1)y1=y}
 if(x1<0){setProgress('Sélectionne d’abord l’élément à prélever sur la deuxième image (pinceau ou baguette magique).',true);return}
 let cw=x1-x0+1+2*PAD,ch=y1-y0+1+2*PAD,f=Math.min(1,MAXSPRITE/Math.max(cw,ch));
 const full=document.createElement('canvas');full.width=cw;full.height=ch;const fx=full.getContext('2d');fx.drawImage(srcBase,PAD-x0,PAD-y0);
 const selc=document.createElement('canvas');selc.width=cw;selc.height=ch;const sx=selc.getContext('2d'),si=sx.createImageData(cw,ch);
 for(let y=0;y<ch;y++)for(let x=0;x<cw;x++){const X=x+x0-PAD,Y=y+y0-PAD,on=X>=0&&Y>=0&&X<w&&Y<h&&a[(Y*w+X)*4+3]>127;const o=(y*cw+x)*4;si.data[o]=si.data[o+1]=si.data[o+2]=255;si.data[o+3]=on?255:0}sx.putImageData(si,0,0);
 let rgbCanvas=full,selCanvas=selc;
 if(f<1){const nw=Math.round(cw*f),nh=Math.round(ch*f);rgbCanvas=document.createElement('canvas');rgbCanvas.width=nw;rgbCanvas.height=nh;rgbCanvas.getContext('2d').drawImage(full,0,0,nw,nh);selCanvas=document.createElement('canvas');selCanvas.width=nw;selCanvas.height=nh;selCanvas.getContext('2d').drawImage(selc,0,0,nw,nh);cw=nw;ch=nh}
 const rgb=rgbCanvas.getContext('2d').getImageData(0,0,cw,ch).data,sd=selCanvas.getContext('2d').getImageData(0,0,cw,ch).data,sel=new Uint8Array(cw*ch);for(let i=0;i<cw*ch;i++)sel[i]=sd[i*4+3]>127?1:0;
 const cut=document.createElement('canvas');cut.width=cw;cut.height=ch;const alc=document.createElement('canvas');alc.width=cw;alc.height=ch;
 const s0=Math.min(1,0.4*Math.min(base.width,base.height)/Math.max(cw,ch))/f>1/f?1/f:Math.min(1,0.4*Math.min(base.width,base.height)/Math.max(cw,ch))/f;
 let rf=null,FF=null,a0=null;const sf=srcPainter.getSoft();
 if(sf){rf=new Uint8Array(cw*ch);a0=new Uint8Array(cw*ch);FF=new Uint8ClampedArray(cw*ch*3);let any=false;
  for(let y=0;y<ch;y++)for(let x=0;x<cw;x++){const X=Math.round(x/f)+x0-PAD,Y=Math.round(y/f)+y0-PAD;if(X<0||Y<0||X>=w||Y>=h)continue;const si=Y*w+X;if(sf.f[si]){const q=y*cw+x;rf[q]=1;any=true;a0[q]=a[si*4+3];FF[q*3]=sf.rgb[si*3];FF[q*3+1]=sf.rgb[si*3+1];FF[q*3+2]=sf.rgb[si*3+2]}}
  if(!any){rf=null;FF=null;a0=null}}
 sprite={cut,alpha:alc,w:cw,h:ch,rgb,sel,rf,F:FF,a0,cx:base.width/2,cy:base.height/2,scale:s0,rot:0,flip:false,p:Object.assign({},DEF_FX),target:null};
 $('rtSpScale').value=Math.max(5,Math.min(400,Math.round(s0*100)));$('rtSpRot').value=0;writeFx(DEF_FX);syncSpriteLabels();
 $('rtSpritePanel').classList.remove('hidden');spc.style.pointerEvents='auto';spc.style.cursor='move';renderSprite();
 setProgress('Élément prélevé : glisse-le sur l’image du dessus, règle sa taille et sa rotation, fonds-le dans le décor, puis clique sur « Poser sur l’image ».');
 $('rtSpritePanel').scrollIntoView&&$('rtSpritePanel').scrollIntoView({block:'nearest'})}
$('rtSrcCut').addEventListener('click',cutElement);
function spTransform(c,sp){c.translate(sp.cx,sp.cy);c.rotate(sp.rot*Math.PI/180);c.scale(sp.scale*(sp.flip?-1:1),sp.scale)}
function drawSprite(){spx.clearRect(0,0,spc.width,spc.height);if(!sprite)return;const k=spc.width/Math.max(1,spc.getBoundingClientRect().width);
 spx.save();spTransform(spx,sprite);spx.drawImage(sprite.cut,-sprite.w/2,-sprite.h/2);spx.lineWidth=2*k/sprite.scale;spx.setLineDash([8*k/sprite.scale,6*k/sprite.scale]);spx.strokeStyle='#fff';spx.strokeRect(-sprite.w/2,-sprite.h/2,sprite.w,sprite.h);spx.restore()}
function syncSpriteLabels(){$('rtSpScaleVal').textContent=$('rtSpScale').value;$('rtSpRotVal').textContent=$('rtSpRot').value}
function endSprite(){sprite=null;spx.clearRect(0,0,spc.width,spc.height);spc.style.pointerEvents='none';$('rtSpritePanel').classList.add('hidden')}
$('rtSpScale').addEventListener('input',()=>{if(sprite){sprite.scale=parseInt($('rtSpScale').value,10)/100;drawSprite()}syncSpriteLabels()});
$('rtSpRot').addEventListener('input',()=>{if(sprite){sprite.rot=parseInt($('rtSpRot').value,10);drawSprite()}syncSpriteLabels()});
$('rtSpFlip').addEventListener('click',()=>{if(sprite){sprite.flip=!sprite.flip;drawSprite()}});
$('rtSpDrop').addEventListener('click',()=>{endSprite();setProgress('Élément abandonné.')});
let dragOff=null;
function spPos(ev){const r=spc.getBoundingClientRect();return [(ev.clientX-r.left)*spc.width/r.width,(ev.clientY-r.top)*spc.height/r.height]}
spc.addEventListener('pointerdown',ev=>{if(!sprite)return;ev.preventDefault();spc.setPointerCapture(ev.pointerId);const p=spPos(ev);dragOff=[sprite.cx-p[0],sprite.cy-p[1]]});
spc.addEventListener('pointermove',ev=>{if(!sprite||!dragOff)return;const p=spPos(ev);sprite.cx=p[0]+dragOff[0];sprite.cy=p[1]+dragOff[1];drawSprite()});
const endDrag=()=>{dragOff=null};spc.addEventListener('pointerup',endDrag);spc.addEventListener('pointercancel',endDrag);
$('rtView').addEventListener('wheel',e=>{if(e.ctrlKey&&sprite)drawSprite()},{passive:true});
function placeSprite(){
 if(!sprite)return;const w=base.width,h=base.height;
 pushHist(true);
 bctx.save();spTransform(bctx,sprite);bctx.drawImage(sprite.cut,-sprite.w/2,-sprite.h/2);bctx.restore();
 pctx.save();spTransform(pctx,sprite);pctx.drawImage(sprite.alpha,-sprite.w/2,-sprite.h/2);pctx.restore();
 endSprite();hasPaste=true;syncPasteButtons();setProgress('Élément posé. Pour le fondre dans l’image, clique sur « Préparer l’harmonisation des bords », puis sur Générer.')}
$('rtSpPlace').addEventListener('click',placeSprite);
$('rtUndoPlace').addEventListener('click',undoHist);
// bande d'harmonisation : un anneau autour de tout ce qui a été collé (dilatation moins érosion, sur la zone collée)
function prepareHarmonize(){
 if(sprite){setProgress('Pose ou abandonne d’abord l’élément en cours.',true);return}
 const w=base.width,h=base.height,pd=pctx.getImageData(0,0,w,h).data,m=new Uint8Array(w*h);let x0=w,y0=h,x1=-1,y1=-1;
 for(let y=0;y<h;y++)for(let x=0;x<w;x++)if(pd[(y*w+x)*4+3]>127){m[y*w+x]=1;if(x<x0)x0=x;if(x>x1)x1=x;if(y<y0)y0=y;if(y>y1)y1=y}
 if(x1<0){setProgress('Aucun élément collé à harmoniser.',true);return}
 const r=Math.max(8,Math.min(40,Math.round(0.04*Math.max(x1-x0,y1-y0)))),dil=morph(m,w,h,r,true),ero=morph(m,w,h,r,false);
 const c=document.createElement('canvas');c.width=w;c.height=h;const cx=c.getContext('2d'),im=cx.createImageData(w,h);
 for(let i=0;i<w*h;i++)if(dil[i]&&!ero[i]){im.data[i*4]=255;im.data[i*4+1]=40;im.data[i*4+2]=40;im.data[i*4+3]=255}
 cx.putImageData(im,0,0);painter.addBitmap(c);$('rtMode').value='harmonize';syncMode();
 setProgress('Bande d’harmonisation peinte autour de l’élément collé (tu peux la corriger au pinceau ou à la gomme). Clique sur Générer.')}
$('rtHarmonize').addEventListener('click',prepareHarmonize);
// ---------- glisser-déposer : la 2ᵉ image si on dépose dans son cadre, sinon l'image principale
const root=$('rtRoot');
const inSrc=e=>!!(e.target&&e.target.closest&&e.target.closest('#rtSrcBox'));
['dragenter','dragover'].forEach(n=>root.addEventListener(n,e=>{e.preventDefault();if(e.dataTransfer)e.dataTransfer.dropEffect='copy';const s=inSrc(e);$('rtDrop').classList.toggle('over',!s);$('rtSrcDrop').classList.toggle('over',s)}));
['dragleave','drop'].forEach(n=>root.addEventListener(n,e=>{e.preventDefault();if(n==='dragleave'&&e.relatedTarget&&root.contains(e.relatedTarget))return;$('rtDrop').classList.remove('over');$('rtSrcDrop').classList.remove('over')}));
root.addEventListener('drop',e=>{e.preventDefault();const f=e.dataTransfer&&e.dataTransfer.files&&e.dataTransfer.files[0];if(!f)return;if(currentJob){setProgress('Une retouche est en cours : attends sa fin.',true);return}
 if(inSrc(e)){if(!hasImage){setProgress('Ouvre d’abord l’image à retoucher.',true);return}setSource(f,f.name);$('rtSrcBox').open=true}else setImage(f,f.name)});
$('rtPick').addEventListener('click',()=>$('rtFile').click());$('rtFile').addEventListener('change',()=>{const f=$('rtFile').files[0];$('rtFile').value='';if(f)setImage(f,f.name)});
// ---------- état du moteur, historique, sauvegardes
async function status(){const {d}=await api('/status');if(!d)return;
 const fill=(sel,obj,def)=>{if(!sel.options.length)Object.entries(obj).forEach(([k,v])=>sel.add(new Option(v,k,false,k===def)))};
 fill($('rtMode'),d.modes,'replace');fill($('rtStrength'),d.strengths,'normale');fill($('rtQuality'),d.qualities,'standard');fill($('rtStyle'),d.styles,'photo');fill($('rtEngine'),d.engines,'auto');
 $('rtSavedDir').textContent='· dossier : '+d.saved_dir;
 $('rtStatus').textContent=d.installed?'Moteur d’images prêt · '+d.models_ok+' modèle(s) de style utilisable(s). Le calcul se fait sur la carte graphique ; l’appareil réellement utilisé est indiqué après chaque retouche.':'Moteur non installé — lance install.ps1 -Photo (Studio photo), puis rouvre cette fenêtre.';
 $('rtEngineNote').textContent=d.inpaint_installed?'Moteur de retouche dédié (SDXL inpainting) : installé et utilisé par défaut.':'Moteur de retouche dédié : non installé — lance install.ps1 -Retouche pour une retouche bien plus cohérente. En attendant, un de tes modèles de style est utilisé.';
 $('rtGenerate').disabled=!d.installed||d.busy}
async function loadModels(){const {d}=await api('/models');if(!d)return;const ok=d.models.filter(m=>m.ok);const pick=$('rtModel'),keep=pick.value;pick.replaceChildren(new Option('Selon le type (recommandé)',''));ok.forEach(m=>pick.add(new Option(m.label+' ('+m.gb+' Go)',m.id)));pick.value=[...pick.options].some(o=>o.value===keep)?keep:'';
 const bad=d.models.filter(m=>!m.ok&&!m.licence_ecartee),lic=d.models.filter(m=>m.licence_ecartee);$('rtModelNote').textContent=(bad.length?'Modèles ignorés (incompatibles) : '+bad.map(m=>m.label+' — '+m.reason).join(' ; ')+'. ':'')+(lic.length?'Écartés par la licence commerciale : '+lic.map(m=>m.label).join(', ')+' (déclare leur licence dans le Studio photo si elle l’autorise).':'')}
document.addEventListener('jarvis-licence',()=>{try{loadModels();status()}catch(e){}});
async function showImages(job){clearBlobs();const box=$('rtImages');box.replaceChildren();$('rtResult').classList.remove('hidden');
 let meta='Terminé en '+fmtTime(job.elapsed_s)+' · calcul sur : '+(job.accel||'—');if(job.models&&job.models.length)meta+=' · modèle : '+job.models.map(m=>m.label).join(', ');if(job.mode==='replace'&&job.prompt&&job.prompt!==job.original)meta+=' · description envoyée au moteur : « '+job.prompt+' »';if(job.note)meta+=' · '+job.note;$('rtMeta').textContent=meta;
 for(const o of (job.outputs||[])){const card=document.createElement('div');card.className='rt-card';const img=document.createElement('img');img.alt='Image retouchée';card.append(img);
  const seed=document.createElement('div');seed.className='rt-seed';seed.textContent='graine '+o.seed;card.append(seed);
  const act=document.createElement('div');act.className='rt-actions';
  const sv=document.createElement('button');sv.type='button';sv.className='iconbtn';sv.textContent=o.saved?'✓ Sauvegardée':'💾 Sauvegarder';sv.disabled=!!o.saved;
  sv.addEventListener('click',async()=>{sv.disabled=true;const {r,d}=await postJson('/save',{job:job.id,name:o.name});if(r.ok){o.saved=true;sv.textContent='✓ Sauvegardée';sv.title='Dossier : '+d.folder;loadSaved()}else{sv.disabled=false;setProgress((d&&d.error)||'Sauvegarde impossible.',true)}});
  const dl=document.createElement('a');dl.className='iconbtn';dl.textContent='⬇ Télécharger';dl.style.textDecoration='none';dl.download=o.name;
  const again=document.createElement('button');again.type='button';again.className='iconbtn';again.textContent='✎ Continuer sur cette image';again.title='Charge ce résultat dans l’éditeur pour retoucher une autre zone';
  act.append(sv,dl,again);card.append(act);box.append(card);
  try{const r=await fetch(B+'/file?job='+encodeURIComponent(job.id)+'&name='+encodeURIComponent(o.name));if(!r.ok)throw new Error();const blob=await r.blob();const u=URL.createObjectURL(blob);blobUrls.push(u);img.src=u;dl.href=u;img.addEventListener('click',()=>zoom(u));again.addEventListener('click',()=>{if(currentJob){setProgress('Une retouche est en cours.',true);return}setImage(blob,'résultat de la retouche')})}catch(e){img.alt='Image indisponible'}}}
function renderHistory(jobs){const h=$('rtHistory');h.replaceChildren();if(!jobs.length){h.innerHTML='<div class="tiny-note">Aucune retouche pour le moment.</div>';return}
 jobs.forEach(j=>{const row=document.createElement('div');row.className='rt-item';const t=document.createElement('span');t.className='t';const st=j.state==='done'?(j.outputs.length+' variante(s) · '+fmtTime(j.elapsed_s)+' · '+(j.accel||'')):(j.state==='error'?'échec':(j.state==='cancelled'?'annulée':'en cours'));t.textContent=j.date.slice(0,16)+' · '+(j.original||'').slice(0,70)+' · '+st;row.append(t);if(j.outputs&&j.outputs.length){const b=document.createElement('button');b.className='iconbtn';b.type='button';b.textContent='Afficher';b.addEventListener('click',()=>showImages(j));row.append(b)}h.append(row)})}
async function loadHistory(){const {d}=await api('/jobs');if(d)renderHistory(d.jobs||[]);return d?d.jobs||[]:[]}
async function loadSaved(){const {d}=await api('/saved');if(!d)return;savedUrls.forEach(u=>URL.revokeObjectURL(u));savedUrls=[];const box=$('rtSaved');box.replaceChildren();
 if(!d.saved.length){box.innerHTML='<div class="tiny-note">Aucune retouche sauvegardée.</div>';return}
 for(const it of d.saved){const card=document.createElement('div');card.className='rt-card';const img=document.createElement('img');img.alt='Retouche sauvegardée';card.append(img);const sd=document.createElement('div');sd.className='rt-seed';sd.textContent=it.date;card.append(sd);
  const act=document.createElement('div');act.className='rt-actions';const dl=document.createElement('a');dl.className='iconbtn';dl.textContent='⬇ Télécharger';dl.style.textDecoration='none';dl.download=it.name;act.append(dl);card.append(act);box.append(card);
  try{const r=await fetch(B+'/savedfile?name='+encodeURIComponent(it.name));if(!r.ok)throw new Error();const u=URL.createObjectURL(await r.blob());savedUrls.push(u);img.src=u;dl.href=u;img.addEventListener('click',()=>zoom(u))}catch(e){img.alt='Image indisponible'}}}
function lock(on){$('rtGenerate').disabled=on;$('rtCancel').classList.toggle('hidden',!on)}
async function poll(){if(!currentJob)return;const {d}=await api('/job?id='+encodeURIComponent(currentJob));if(!d){timer=setTimeout(poll,2000);return}
 if(d.state==='queued'||d.state==='running'){setProgress((d.progress||'En cours')+' · '+fmtTime(d.elapsed_s));timer=setTimeout(poll,1500);return}
 lock(false);currentJob=null;await status();
 if(d.state==='done'){setProgress('');await showImages(d)}else if(d.state==='cancelled'){setProgress('Retouche annulée.')}else{setProgress(d.error||'Échec de la retouche.',true)}
 loadHistory()}
async function generate(){
 if(!hasImage){setProgress('Dépose d’abord une image.',true);return}
 if(sprite){setProgress('Pose ou abandonne d’abord l’élément prélevé.',true);return}
 const mode=$('rtMode').value,prompt=$('rtPrompt').value.trim();
 if(mode==='replace'&&!prompt){setProgress('Décris ce qui doit apparaître dans la zone peinte.',true);return}
 if(!maskArea()){setProgress('Peins d’abord la zone à modifier sur l’image.',true);return}
 lock(true);setProgress('Préparation de l’image…');
 let image,mask;try{image=await toB64(base);mask=await toB64(painter.exportMask())}catch(e){lock(false);setProgress('Impossible de préparer l’image.',true);return}
 const seed=$('rtSeed').value.trim();
 const body={image,mask,mode,prompt,prompt_en:$('rtPromptEn').value.trim(),negative:$('rtNegative').value.trim(),strength:mode==='replace'?$('rtStrength').value:(mode==='erase'?'complete':'legere'),quality:$('rtQuality').value,count:parseInt($('rtCount').value,10),translate:$('rtTranslate').checked,seed:seed===''?null:seed,style:$('rtStyle').value,model:$('rtModel').value,engine:$('rtEngine').value};
 setProgress('Envoi de la demande…');const {r,d}=await postJson('/generate',body);
 if(r.status!==202){lock(false);setProgress((d&&d.error)||'Demande refusée.',true);return}
 currentJob=d.id;poll()}
async function cancel(){if(!currentJob)return;await postJson('/cancel',{id:currentJob});setProgress('Annulation…')}
async function prepare(){const prompt=$('rtPrompt').value.trim();if(!prompt){setProgress('Écris ou dicte d’abord ce qui doit apparaître dans la zone.',true);return}
 const b=$('rtPrepare');b.disabled=true;setProgress('Qwen prépare le prompt…');const {r,d}=await postJson('/prepare',{prompt});b.disabled=false;
 if(r.ok){$('rtPromptEn').value=d.prompt_en;$('rtNegative').value=d.negative||'';prepared=true;setProgress('Prompt prêt : corrige-le si tu veux, puis clique sur Générer.')}else{setProgress((d&&d.error)||'Préparation impossible.',true)}}
function syncMode(){const m=$('rtMode').value;$('rtPromptField').classList.toggle('hidden',m==='erase');$('rtHarmHint').classList.toggle('hidden',m!=='harmonize');$('rtStrength').disabled=m!=='replace'}
$('rtMode').addEventListener('change',syncMode);
$('rtMic').addEventListener('click',()=>{if(!window.JarvisDictation){setProgress('La dictée demande jarvis_chat.py V8.25.2 ou plus récent.',true);return}JarvisDictation.toggle($('rtMic'),$('rtPrompt'),(m,err)=>setProgress(m,err))});
$('rtPrompt').addEventListener('input',()=>{if(prepared){prepared=false;$('rtPromptEn').value=''}});
$('rtPrepare').addEventListener('click',prepare);$('rtGenerate').addEventListener('click',generate);$('rtCancel').addEventListener('click',cancel);
$('rtZoom').addEventListener('click',()=>{$('rtZoom').style.display='none'});
$('rtSavedBox').addEventListener('toggle',()=>{if($('rtSavedBox').open)loadSaved()});
window.JarvisModules=window.JarvisModules||{};
window.JarvisModules.studio_retouche={onOpen:async()=>{await status();loadModels();syncMode();view.apply();const jobs=await loadHistory();const running=jobs.find(j=>j.state==='queued'||j.state==='running');if(running&&!currentJob){currentJob=running.id;lock(true);poll()}}};
})();
"""
