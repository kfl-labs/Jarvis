"""Studio musique de Jarvis — module autonome (V0.1.0).

Compose une chanson (ou un morceau instrumental) en local avec ACE-Step 1.5 (licence MIT), sur la carte graphique NVIDIA, sans Internet une fois installé.
Le moteur est le serveur local d'ACE-Step (installé dans Musique\\ace-step par Installer_Studio_musique.bat). Il est lancé pour CHAQUE génération puis arrêté :
aucune mémoire de carte n'est gardée entre deux morceaux. Avant de générer, Jarvis demande à Qwen de libérer la carte.
Les morceaux sont TEMPORAIRES (5 gardés, effacés au démarrage suivant de Jarvis) tant qu'on n'a pas cliqué sur « Sauvegarder » (Musique\\sauvegardes).
Chaque échec est écrit en clair dans Musique\\journal_musique.log et dans jarvis_erreurs.jsonl (« diagnostique-toi »).
Contrat avec Jarvis : voir le commentaire « MODULES » de jarvis_chat.py.
"""
from pathlib import Path
from datetime import datetime
import json
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

MODULE = {"id": "studio_musique", "name": "Studio musique", "icon": "🎵", "version": "0.4.0"}
# Règle fondamentale 11 : ce que ce module utilise et ce que la licence en autorise.
MODULE["licence"] = {"composants": [
        {"id": "ace-step", "nom": "ACE-Step 1.5 (code et modèles)", "licence": "MIT (code et poids, annoncée par le dépôt et les fiches Hugging Face)", "commercial": "oui"}],
                     "note": "Le projet demande de vérifier l'originalité du morceau, de signaler l'usage de l'IA et d'obtenir les permissions si tu adaptes une œuvre protégée : "
                             "il décline toute responsabilité sur les ressemblances involontaires. Stable Audio 3.0 (licence communautaire, conditions de chiffre d'affaires) n'est pas encore proposé."}

try:
    import jarvis_config as _CFG
except Exception:
    _CFG = None


def _data_dir(name):
    return _CFG.data_dir(name) if _CFG else Path(__file__).resolve().parent.parent / "data" / name


MUSIC_ROOT = _data_dir("Musique")
ACE_DIR = MUSIC_ROOT / "ace-step"
ACE_PY = ACE_DIR / ".venv" / "Scripts" / "python.exe"
CHECKPOINTS = MUSIC_ROOT / "checkpoints"
MUSIC_TEMP = MUSIC_ROOT / "temp"
MUSIC_SAVED = MUSIC_ROOT / "sauvegardes"
MUSIC_LOG = MUSIC_ROOT / "journal_musique.log"
SERVER_PORT = 8771
START_TIMEOUT = 900          # premier démarrage : chargement des modèles (secondes)
JOB_TIMEOUT = 1800
KEEP_JOBS = 5
MIN_DURATION, MAX_DURATION, DEFAULT_DURATION = 10, 240, 90
MAX_STYLE, MAX_LYRICS = 600, 4000
JOB_ID_RE = r"[0-9]{8}_[0-9]{6}_[0-9a-f]{6}"
FILE_RE = r"musique_[0-9a-f_]+_[0-9]+\.mp3"
MAX_TITLE = 80
_RESERVED = {"con", "prn", "aux", "nul"} | {"com%d" % n for n in range(1, 10)} | {"lpt%d" % n for n in range(1, 10)}
TURBO, SFT = "acestep-v15-turbo", "acestep-v15-sft"
LM_06, LM_17 = "acestep-5Hz-lm-0.6B", "acestep-5Hz-lm-1.7B"
# Qualité : un seul menu, en mots simples. « dit » = le modèle qui fabrique le son, « lm » = le petit modèle qui prépare le plan de la chanson.
QUALITIES = {
    "rapide": {"label": "Rapide et fiable", "dit": TURBO, "lm": LM_06, "steps": 8,
               "note": "Le plus sûr pour ta carte : quelques dizaines de secondes, le moins de risques d'erreur de mémoire."},
    "equilibre": {"label": "Équilibré (à tester sur 12 Go)", "dit": TURBO, "lm": LM_17, "steps": 8,
                  "note": "Un plan de chanson plus fin. Limite pour 12 Go de carte : si une erreur de mémoire apparaît, reviens à « Rapide et fiable »."},
    "precis": {"label": "Précis (plus lent)", "dit": SFT, "lm": LM_17, "steps": 50,
               "note": "La meilleure finesse, beaucoup plus lent. À ajouter une fois les deux premiers validés (Ajouter_mode_precis.bat)."},
}
DEFAULT_QUALITY = "rapide"
LANGS = {"fr": "Français (à écouter : non confirmé par le projet)", "en": "Anglais", "es": "Espagnol", "de": "Allemand", "it": "Italien", "pt": "Portugais", "ja": "Japonais"}

# Préréglages de style : mots-clés ANGLAIS (le modèle les comprend mieux que du français). « confirme » = validé par un vrai essai de l'utilisateur ; les autres sont à confirmer.
GENRES = [
    {"id": "techno", "label": "Techno", "style": "techno, 130 bpm, driving four-on-the-floor kick, dark analog synth bassline, hypnotic, club, male vocal", "confirme": True,
     "conseil": "Pour de la techno, peu de paroles : une ou deux phrases répétées marchent mieux."},
    {"id": "rap", "label": "Rap / hip-hop", "style": "hip-hop, trap beat, heavy 808 bass, crisp hi-hats, male rapper, aggressive flow", "confirme": True,
     "verse": "spoken word", "chorus": "",
     "conseil": "Les menus « Manière de chanter » sont remplis : le bouton d'aide écrira [Verse 1 - spoken word] pour chaque couplet."},
    {"id": "metal", "label": "Metal", "style": "heavy metal, distorted electric guitars, double bass drums, aggressive male vocal, powerful, raspy", "confirme": True,
     "verse": "raspy vocal", "chorus": "aggressive",
     "conseil": "Les menus « Manière de chanter » sont remplis : le bouton d'aide écrira [Verse 1 - raspy vocal] pour chaque couplet et [Chorus - aggressive] pour chaque refrain."},
    {"id": "funk", "label": "Funk", "style": "funk, slap bass, tight rhythm guitar, brass section, groovy, upbeat, male vocal", "confirme": False, "conseil": ""},
    {"id": "reggae", "label": "Reggae", "style": "reggae, offbeat guitar skank, deep bass, laid-back groove, warm organ, male vocal", "confirme": False, "conseil": ""},
    {"id": "classique", "label": "Classique / orchestral", "style": "classical orchestral, strings, piano, woodwinds, elegant, emotional, instrumental", "confirme": False,
     "conseil": "Laisse les paroles vides : morceau instrumental."},
    {"id": "jazz", "label": "Jazz", "style": "smooth jazz, upright bass, brushed drums, piano, warm saxophone, relaxed, late night, male vocal", "confirme": False, "conseil": ""},
    {"id": "pop", "label": "Pop", "style": "modern pop, catchy melody, bright synths, punchy drums, uplifting, female vocal", "confirme": False, "conseil": ""},
    {"id": "rock", "label": "Rock", "style": "classic rock, electric guitars, driving drums, bass guitar, energetic, anthemic chorus, male vocal", "confirme": False, "conseil": ""},
    {"id": "blues", "label": "Blues", "style": "blues, slow tempo, expressive electric guitar, shuffle drums, warm, soulful male vocal", "confirme": False, "conseil": ""},
    {"id": "disco", "label": "Disco", "style": "disco, four-on-the-floor beat, funky bass, string section, shimmering guitar, danceable, female vocal", "confirme": False, "conseil": ""},
    {"id": "electro", "label": "Électro / house", "style": "house, electronic, pulsing bass, bright synth lead, four-on-the-floor kick, energetic, festival", "confirme": False, "conseil": ""},
    {"id": "synthwave", "label": "Synthwave 80s", "style": "80s synthwave, retro analog synths, gated drums, nostalgic, neon, driving bass, male vocal", "confirme": False, "conseil": ""},
    {"id": "chiptune", "label": "Chiptune / jeu vidéo", "style": "chiptune adventure, joyful retro video game melody, 8-bit synths, bouncy bass, upbeat, catchy chorus", "confirme": False, "conseil": ""},
    {"id": "lofi", "label": "Lo-fi calme", "style": "lo-fi hip-hop, mellow, dusty drums, warm electric piano, vinyl crackle, relaxed, instrumental", "confirme": False,
     "conseil": "Laisse les paroles vides : morceau instrumental."},
    {"id": "folk", "label": "Folk acoustique", "style": "acoustic folk, fingerpicked guitar, warm, intimate, gentle percussion, storytelling, male vocal", "confirme": False, "conseil": ""},
    {"id": "country", "label": "Country", "style": "country, acoustic guitar, steel guitar, upbeat rhythm, warm, sing-along chorus, male vocal", "confirme": False, "conseil": ""},
    {"id": "cinema", "label": "Musique de film", "style": "cinematic, epic orchestral, powerful percussion, soaring strings, brass, dramatic, building tension, instrumental", "confirme": False,
     "conseil": "Laisse les paroles vides : morceau instrumental."},
]
STYLE_SYSTEM = ("Tu traduis une description de musique, écrite en français, en mots-clés ANGLAIS pour un générateur de musique. "
                "Réponds UNIQUEMENT par une liste de 6 à 12 mots-clés anglais séparés par des virgules, sans phrase, sans guillemets, sans explication. "
                "Couvre : le genre, l'ambiance, les instruments, le tempo, et la voix (« male vocal », « female vocal », « no vocals » ou « choir »). "
                "Si l'utilisateur précise une voix d'homme, écris « male vocal » ; une voix de femme, « female vocal ». "
                "Ne rajoute ni genre ni instrument que l'utilisateur n'a pas évoqués, sauf pour compléter naturellement. Garde tel quel un nom d'artiste cité.")
MAX_ARTIST = 60
# Manière de chanter proposée dans les menus (un mot de la documentation d'ACE-Step, ajouté DANS la balise de section : [Verse 1 - raspy vocal]).
SING_STYLES = ["raspy vocal", "aggressive", "powerful", "anthemic", "whispered", "spoken word", "falsetto", "soft"]

_JOBS = {}
_LOCK = threading.RLock()
_PROCESSES = {}
_CTX = [None]


# ------------------------------------------------------------------------------------------------ journal et messages clairs
def _log(text):
    try:
        MUSIC_LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(MUSIC_LOG, "a", encoding="utf-8") as fh:
            fh.write("[" + datetime.now().strftime("%d/%m/%Y %H:%M:%S") + "] " + str(text).replace("\n", " ")[:600] + "\n")
        if MUSIC_LOG.stat().st_size > 400_000:                      # le journal ne grossit pas sans fin
            lines = MUSIC_LOG.read_text(encoding="utf-8", errors="replace").splitlines()[-1500:]
            MUSIC_LOG.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError:
        pass


def explain_error(raw):
    """Transforme un message technique en phrase claire pour le débutant. Une cause inconnue est dite inconnue, jamais devinée."""
    t = str(raw or "")
    low = t.lower()
    if "out of memory" in low or "outofmemory" in low or "cuda error: out of memory" in low:
        return "La carte graphique n'a plus assez de mémoire. Choisis « Rapide et fiable », raccourcis la durée, ou ferme ce qui occupe la carte (jeu, autre génération)."
    if "no file named" in low or "5hz lm init failed" in low or "error initializing 5hz lm" in low:
        return "Un modèle de musique est introuvable à l'endroit où le moteur le cherche. Relance Installer_Studio_musique.bat (ou Ajouter_mode_precis.bat pour le mode Précis) : ils vérifient les modèles et reprennent un téléchargement interrompu."
    if "no module named" in low or "modulenotfounderror" in low:
        return "Le moteur de musique est incomplet (une bibliothèque manque). Relance Installer_Studio_musique.bat : il vérifie et répare."
    if "connection refused" in low or "winerror 10061" in low or "urlopen error" in low:
        return "Le moteur de musique n'a pas répondu. Regarde la fin de journal_musique.log (« Si ça casse » dans la fenêtre) ; au besoin relance Installer_Studio_musique.bat."
    if "address already in use" in low or "winerror 10048" in low or "only one usage of each socket" in low:
        return "Le port du moteur de musique est déjà pris (une ancienne génération tourne peut-être encore). Ferme-la dans le Gestionnaire des tâches (python.exe) puis réessaie."
    if "timed out" in low or "délai" in low:
        return "Le moteur a mis trop de temps. Au premier lancement le chargement des modèles est long : réessaie une fois."
    if "hf_hub" in low or "huggingface" in low or "repository not found" in low or "name resolution" in low:
        return "Un modèle n'a pas pu être téléchargé (Internet ou Hugging Face indisponible). Réessaie, ou relance Installer_Studio_musique.bat."
    return "Échec de la génération (cause non reconnue). Détail dans journal_musique.log : " + t.strip()[:200]


# ------------------------------------------------------------------------------------------------ installation
# Fichier de poids attendu pour chaque modèle et taille minimale (octets) : un dossier qui ne contient qu'un petit fichier ou un reste de téléchargement n'est PAS installé.
WEIGHT_FILES = {"acestep-v15-turbo": ("model.safetensors", 3_000_000_000), "acestep-v15-sft": ("model.safetensors", 1_500_000_000),
                "acestep-5Hz-lm-0.6B": ("model.safetensors", 1_000_000_000), "acestep-5Hz-lm-1.7B": ("model.safetensors", 3_000_000_000),
                "vae": ("diffusion_pytorch_model.safetensors", 300_000_000), "Qwen3-Embedding-0.6B": ("model.safetensors", 1_000_000_000)}


def model_state(name):
    """'ok', 'absent' ou 'incomplet' pour un modèle du dossier checkpoints."""
    folder = Path(CHECKPOINTS) / name
    wanted, minimum = WEIGHT_FILES.get(name, ("model.safetensors", 1))
    try:
        if not folder.is_dir():
            return "absent"
        if any(folder.rglob("*.incomplete")):
            return "incomplet"
        weights = folder / wanted
        if not weights.is_file():
            return "incomplet" if any(folder.iterdir()) else "absent"
        return "ok" if weights.stat().st_size >= minimum else "incomplet"
    except OSError:
        return "absent"


def installed():
    return ACE_PY.is_file()


def quality_state(qid):
    q = QUALITIES[qid]
    if not installed():
        return "moteur"
    states = [(n, model_state(n)) for n in (q["dit"], q["lm"], "vae", "Qwen3-Embedding-0.6B")]
    if any(st == "incomplet" for _n, st in states):
        return "incomplet:" + ",".join(n for n, st in states if st == "incomplet")
    missing = [n for n, st in states if st == "absent"]
    return "ok" if not missing else "modeles:" + ",".join(missing)


def fix_hint(qid, state):
    """Phrase claire : quoi faire quand un mode n'est pas prêt."""
    if state == "moteur":
        return "installe d'abord le moteur : Installer_Studio_musique.bat"
    bat = "Ajouter_mode_precis.bat" if QUALITIES[qid]["dit"] == SFT and ("acestep-v15-sft" in state) else "Installer_Studio_musique.bat"
    if state.startswith("incomplet"):
        return "téléchargement incomplet : relance " + bat + " (il reprend et vérifie)"
    return "modèle manquant : lance " + bat


def qualities_public():
    out = []
    for qid, q in QUALITIES.items():
        st = quality_state(qid)
        out.append({"id": qid, "label": q["label"], "note": q["note"], "ok": st == "ok", "why": "" if st == "ok" else fix_hint(qid, st)})
    return out


def installs():
    rows = []
    if installed():
        rows.append(("ok", "moteur de musique ACE-Step installé."))
    else:
        rows.append(("probleme", "moteur de musique absent : lance Installer_Studio_musique.bat (il annonce le poids avant de télécharger)."))
    for qid in ("rapide", "equilibre", "precis"):
        st = quality_state(qid)
        label = QUALITIES[qid]["label"]
        if st == "ok":
            rows.append(("ok", "mode « " + label + " » prêt."))
        elif st != "moteur":
            rows.append(("info" if (qid == "precis" and st.startswith("modeles")) else "attention", "mode « " + label + " » : " + fix_hint(qid, st) + "."))
    return rows


def jobs():
    """Compositions en cours ou en attente, pour le bandeau « Tâches en cours » de Jarvis."""
    out = []
    try:
        with _LOCK:
            rows = [(j["id"], j["state"], j["req"]["style"], j.get("progress", ""), j["req"]["duration"], j["started"]) for j in _JOBS.values() if j["state"] in ("queued", "running")]
        for jid, state, style, progress, duration, started in rows[:2]:
            detail = (("en attente" if state == "queued" else (progress or "en cours")) + " — " + str(round(time.time() - started)) + " s — " + style[:50])
            out.append({"id": str(jid), "titre": "🎵 Studio musique : composition de " + str(duration) + " s", "detail": detail,
                        "stop": "/api/mod/studio_musique/cancel", "stop_body": {"id": jid}})
    except Exception:
        return out
    return out


def emergency_stop():
    """Arrêt d'urgence de Jarvis : annule la composition en cours et arrête le moteur."""
    names = []
    try:
        with _LOCK:
            for j in _JOBS.values():
                if j["state"] in ("queued", "running"):
                    j["cancelled"] = True
                    names.append(j["id"])
            processes = list(_PROCESSES.values())
        for process in processes:
            _stop(process)
    except Exception:
        return []
    return ["Studio musique : composition en cours"] if names else []


def journaux():
    return [("Studio musique", str(MUSIC_LOG))]


# ------------------------------------------------------------------------------------------------ travail
def busy():
    with _LOCK:
        return any(j["state"] in ("queued", "running") for j in _JOBS.values())


def clean_request(body):
    """Valide la demande. Retourne (dict propre, message d'erreur)."""
    body = body if isinstance(body, dict) else {}
    style = re.sub(r"\s+", " ", str(body.get("style") or "")).strip()
    lyrics = str(body.get("lyrics") or "").replace("\r\n", "\n").strip()
    if not style:
        return None, "Décris le style du morceau (par exemple : « pop douce, piano et voix féminine »)."
    if len(style) > MAX_STYLE:
        return None, "La description du style est trop longue (" + str(MAX_STYLE) + " caractères au plus)."
    if len(lyrics) > MAX_LYRICS:
        return None, "Les paroles sont trop longues (" + str(MAX_LYRICS) + " caractères au plus)."
    quality = str(body.get("quality") or DEFAULT_QUALITY)
    if quality not in QUALITIES:
        return None, "Qualité inconnue."
    try:
        duration = int(float(body.get("duration", DEFAULT_DURATION)))
    except (TypeError, ValueError):
        return None, "La durée doit être un nombre de secondes."
    if not MIN_DURATION <= duration <= MAX_DURATION:
        return None, "La durée doit être entre " + str(MIN_DURATION) + " et " + str(MAX_DURATION) + " secondes (au-delà, la carte de 12 Go risque de manquer de mémoire)."
    lang = str(body.get("language") or "fr")
    if lang not in LANGS:
        return None, "Langue inconnue."
    seed = body.get("seed")
    if seed in (None, "", -1, "-1"):
        seed = None
    else:
        try:
            seed = int(seed)
            if not 0 <= seed <= 2_000_000_000:
                raise ValueError
        except (TypeError, ValueError):
            return None, "La graine doit être un nombre entre 0 et 2 000 000 000 (ou vide)."
    artist = re.sub(r"\s+", " ", re.sub(r"[^\w\s&'.\-]", "", str(body.get("artist") or ""))).strip()[:MAX_ARTIST]
    return {"style": style, "lyrics": lyrics, "instrumental": bool(body.get("instrumental")) or not lyrics, "quality": quality,
            "duration": duration, "language": lang, "seed": seed, "artist": artist, "rewrite": body.get("rewrite", True) not in (False, "false", "0", 0)}, ""


def task_payload(req):
    """Ce qui est envoyé au serveur ACE-Step (POST /release_task)."""
    q = QUALITIES[req["quality"]]
    prompt = req["style"] + (", in the style of " + req["artist"] if req.get("artist") else "")
    payload = {"prompt": prompt, "use_cot_caption": bool(req.get("rewrite", True)), "lyrics": "[Instrumental]" if req["instrumental"] else req["lyrics"], "thinking": True,
               "vocal_language": req["language"], "audio_format": "mp3", "audio_duration": req["duration"], "inference_steps": q["steps"],
               "batch_size": 1, "model": q["dit"]}
    if req["seed"] is None:
        payload["use_random_seed"] = True
    else:
        payload.update({"use_random_seed": False, "seed": req["seed"]})
    return payload


def _http(method, url, payload=None, timeout=30, raw=False):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"} if data else {})
    with urllib.request.urlopen(request, timeout=timeout) as resp:
        body = resp.read()
    return body if raw else json.loads(body.decode("utf-8", errors="replace"))


def _ensure_checkpoints_link():
    """Le serveur ACE-Step cherche ses modèles dans <moteur>\\checkpoints, quoi qu'on lui dise. Les modèles sont dans Musique\\checkpoints :
    on fait donc de <moteur>\\checkpoints un lien (jonction Windows) vers eux. Un vrai dossier déjà là est RENOMMÉ (checkpoints_ancien), jamais effacé."""
    link, target = ACE_DIR / "checkpoints", CHECKPOINTS
    target.mkdir(parents=True, exist_ok=True)
    try:
        if os.path.lexists(link) and (os.path.islink(link) or getattr(os.path, "isjunction", lambda _p: False)(link)):
            if Path(os.path.realpath(link)) == Path(os.path.realpath(target)):
                return
            os.rmdir(link) if os.name == "nt" else os.unlink(link)         # ancien lien vers ailleurs : on le retire (pas les fichiers)
        if os.path.lexists(link):
            old, n = ACE_DIR / "checkpoints_ancien", 1
            while os.path.lexists(old):
                n += 1
                old = ACE_DIR / ("checkpoints_ancien" + str(n))
            os.rename(link, old)
            _log("Ancien dossier checkpoints renommé en " + old.name + " (tu peux le supprimer pour récupérer de la place).")
        if os.name == "nt":
            done = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, text=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if done.returncode != 0:
                raise OSError((done.stdout + done.stderr).strip()[:200])
        else:
            os.symlink(target, link, target_is_directory=True)
    except OSError as exc:
        raise RuntimeError("impossible de relier les modèles au moteur (" + str(exc) + ")")


def _launch(quality):
    """Démarre le serveur ACE-Step (processus séparé). Retourne (process, port). Remplacé dans les tests."""
    _ensure_checkpoints_link()
    q = QUALITIES[quality]
    env = dict(os.environ)
    env.update({"ACESTEP_CHECKPOINTS_DIR": str(CHECKPOINTS), "ACESTEP_PROJECT_ROOT": str(ACE_DIR), "ACESTEP_CONFIG_PATH": q["dit"], "ACESTEP_INIT_LLM": "true",
                "ACESTEP_LM_MODEL_PATH": q["lm"], "ACESTEP_API_HOST": "127.0.0.1", "ACESTEP_API_PORT": str(SERVER_PORT), "ACESTEP_DOWNLOAD_SOURCE": "huggingface",
                "ACESTEP_TMPDIR": str(MUSIC_TEMP / "serveur"), "PYTHONIOENCODING": "utf-8"})
    MUSIC_LOG.parent.mkdir(parents=True, exist_ok=True)
    logfile = open(MUSIC_LOG, "a", encoding="utf-8", errors="replace")
    logfile.write("[" + datetime.now().strftime("%d/%m/%Y %H:%M:%S") + "] --- démarrage du moteur (" + q["dit"] + " + " + q["lm"] + ")\n")
    logfile.flush()
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    process = subprocess.Popen([str(ACE_PY), "-c", "from acestep.api_server import main; main()", "--host", "127.0.0.1", "--port", str(SERVER_PORT), "--init-llm",
                                "--lm-model-path", q["lm"]], cwd=str(ACE_DIR), env=env, stdout=logfile, stderr=subprocess.STDOUT, creationflags=flags)
    logfile.close()                                    # le moteur garde sa propre copie du fichier
    return process, SERVER_PORT


def _stop(process):
    if process is None:
        return
    try:
        process.kill()
    except OSError:
        pass
    try:
        process.wait(timeout=20)
    except Exception:
        pass


def _unwrap(answer):
    """Les réponses d'ACE-Step ont la forme {"data": …, "code": 200, "error": null}."""
    if isinstance(answer, dict) and "data" in answer:
        if answer.get("code") not in (None, 200):
            raise RuntimeError(str(answer.get("error") or "erreur du moteur"))
        return answer["data"]
    return answer


def _log_since(offset):
    try:
        with open(MUSIC_LOG, "rb") as fh:
            fh.seek(max(0, offset))
            return fh.read().decode("utf-8", errors="replace")[-6000:]
    except OSError:
        return ""


def _job_view(job):
    now = time.time()
    return {"id": job["id"], "state": job["state"], "progress": job.get("progress", ""), "error": job.get("error", ""), "style": job["req"]["style"],
            "quality": job["req"]["quality"], "duration": job["req"]["duration"], "outputs": [{"name": o["name"], "seed": o.get("seed"), "saved": o.get("saved", False)} for o in job["outputs"]],
            "elapsed_s": round((job.get("ended") or now) - job["started"], 1)}


def _run_job(ctx, job):
    req, jid = job["req"], job["id"]
    process = None
    try:
        job["state"], job["progress"] = "running", "Libération de la mémoire de la carte"
        if ctx is not None:
            if not ctx.unload_llm():
                _log("Qwen n'a pas pu être déchargé (Ollama indisponible ?) : la carte est peut-être partagée.")
            release = getattr(ctx, "release_whisper", None)
            if callable(release):
                release()
        if job.get("cancelled"):
            job["state"], job["error"] = "cancelled", "Génération annulée."
            return
        job["progress"] = "Démarrage du moteur de musique (le premier lancement est long)"
        try:
            job["log_offset"] = MUSIC_LOG.stat().st_size
        except OSError:
            job["log_offset"] = 0
        process, port = _launch(req["quality"])
        with _LOCK:
            _PROCESSES[jid] = process
        base = "http://127.0.0.1:" + str(port)
        t0 = time.time()
        while True:
            if job.get("cancelled"):
                job["state"], job["error"] = "cancelled", "Génération annulée."
                return
            if process.poll() is not None:
                raise RuntimeError("le moteur s'est arrêté au démarrage (code " + str(process.poll()) + ")")
            try:
                _http("GET", base + "/health", timeout=3)
                break
            except (urllib.error.URLError, OSError, ValueError):
                if time.time() - t0 > START_TIMEOUT:
                    raise RuntimeError("délai dépassé au démarrage du moteur")
                time.sleep(1.5)
        job["progress"] = "Composition en cours"
        task = _unwrap(_http("POST", base + "/release_task", task_payload(req), timeout=60))
        task_id = task.get("task_id") if isinstance(task, dict) else None
        if not task_id:
            raise RuntimeError("le moteur n'a pas donné de numéro de tâche")
        t1 = time.time()
        results = None
        while results is None:
            if job.get("cancelled"):
                job["state"], job["error"] = "cancelled", "Génération annulée."
                return
            if time.time() - t1 > JOB_TIMEOUT:
                raise RuntimeError("délai dépassé pendant la composition")
            rows = _unwrap(_http("POST", base + "/query_result", {"task_id_list": [task_id]}, timeout=30))
            row = rows[0] if isinstance(rows, list) and rows else {}
            status = row.get("status")
            if status == 1:
                results = json.loads(row.get("result") or "[]") if isinstance(row.get("result"), str) else (row.get("result") or [])
            elif status == 2:
                raise RuntimeError(str(row.get("result") or "le moteur a signalé un échec")[:300])
            else:
                time.sleep(1.5)
        job["progress"] = "Récupération du morceau"
        out_dir = MUSIC_TEMP / jid
        out_dir.mkdir(parents=True, exist_ok=True)
        for n, item in enumerate(results or [], 1):
            url = str(item.get("file") or "")
            if not url.startswith("/v1/audio"):
                continue
            audio = _http("GET", base + url, timeout=120, raw=True)
            name = "musique_" + jid + "_" + str(n) + ".mp3"
            (out_dir / name).write_bytes(audio)
            job["outputs"].append({"name": name, "seed": str(item.get("seed_value", ""))[:30]})
        if not job["outputs"]:
            raise RuntimeError("le moteur n'a renvoyé aucun morceau")
        job["state"], job["progress"] = "done", ""
        _log("Morceau composé (" + req["quality"] + ", " + str(req["duration"]) + " s) en " + str(round(time.time() - job["started"])) + " s.")
    except Exception as exc:
        if job.get("cancelled"):
            job["state"], job["error"] = "cancelled", "Génération annulée."
            return
        message = explain_error(str(exc))
        if "non reconnue" in message:                      # le message du moteur ne dit rien : on cherche dans son journal
            deeper = explain_error(_log_since(job.get("log_offset", 0)))
            message = message if "non reconnue" in deeper else deeper
        job["state"], job["error"] = "failed", message
        _log("ÉCHEC : " + type(exc).__name__ + " : " + str(exc))
        if ctx is not None and hasattr(ctx, "erreur"):
            try:
                ctx.erreur("Studio musique : génération", exc, {"qualite": req["quality"], "duree": req["duration"]})
            except Exception:
                pass
    finally:
        _stop(process)
        with _LOCK:
            _PROCESSES.pop(jid, None)
        job["ended"] = time.time()
        _trim_jobs()


def _trim_jobs():
    with _LOCK:
        done = [j for j in _JOBS.values() if j["state"] not in ("queued", "running")]
        done.sort(key=lambda j: j["started"])
        for old in done[:-KEEP_JOBS]:
            _JOBS.pop(old["id"], None)
            shutil.rmtree(MUSIC_TEMP / old["id"], ignore_errors=True)


def start_job(ctx, req):
    with _LOCK:
        if busy():
            return None, "Une composition est déjà en cours."
        jid = datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + secrets.token_hex(3)
        job = {"id": jid, "state": "queued", "progress": "En attente", "req": req, "outputs": [], "started": time.time()}
        _JOBS[jid] = job
    threading.Thread(target=_run_job, args=(ctx, job), daemon=True).start()
    return job, ""


def _audio_path(jid, name):
    if not (re.fullmatch(JOB_ID_RE, str(jid)) and re.fullmatch(FILE_RE, str(name))):
        return None
    path = MUSIC_TEMP / jid / name
    return path if path.is_file() else None


def clean_song_name(raw):
    """Nom de morceau sûr pour Windows (sans l'extension). Retourne (nom, erreur). Jamais de chemin : seuls lettres, chiffres, accents, espaces et - _ ( ) . , ' & ! sont admis."""
    name = re.sub(r"\s+", " ", str(raw or "")).strip()
    if name.lower().endswith(".mp3"):
        name = name[:-4].strip()
    if not name:
        return "", "Donne un nom au morceau."
    if len(name) > MAX_TITLE:
        return "", "Nom trop long (" + str(MAX_TITLE) + " caractères au plus)."
    if re.search(r"[\\/:*?\"<>|\x00-\x1f]", name):
        return "", "Caractères interdits dans un nom : \\ / : * ? \" < > |"
    if not re.fullmatch(r"[\w \-().,'&!]+", name):
        return "", "Ce nom contient un caractère non pris en charge : utilise des lettres, chiffres, espaces et - _ ( ) . , ' & !"
    if name.startswith(".") or name.endswith((".", " ")) or name.split(".")[0].strip().lower() in _RESERVED:
        return "", "Ce nom n'est pas autorisé par Windows : change-le."
    return name, ""


def _saved_ok(filename):
    return filename.lower().endswith(".mp3") and not clean_song_name(filename)[1] and clean_song_name(filename)[0] + ".mp3" == filename


FICHE_VERSION = 1


def _fiche_path(audio):
    return Path(str(audio)[:-4] + ".json") if str(audio).lower().endswith(".mp3") else Path(str(audio) + ".json")


def _write_fiche(dest, job, output_name):
    """Fiche de résultat commune (même format pour tous les studios) : écrite à côté du morceau sauvegardé. Permet de le reprendre dans un autre outil (cover, vidéo, montage)."""
    req = (job or {}).get("req") or {}
    seed = next((o.get("seed") for o in (job or {}).get("outputs", []) if o.get("name") == output_name), None)
    fiche = {"fiche": FICHE_VERSION, "type": "audio", "outil": "studio_musique", "version_outil": MODULE["version"], "fichier": dest.name, "cree": datetime.now().isoformat(timespec="seconds"),
             "demande": {"style": req.get("style"), "paroles": None if req.get("instrumental") else req.get("lyrics"), "instrumental": bool(req.get("instrumental")), "duree_s": req.get("duration"),
                         "qualite": req.get("quality"), "langue": req.get("language"), "artiste": req.get("artist") or None, "graine": seed}, "parent": None}
    try:
        _fiche_path(dest).write_text(json.dumps(fiche, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError as exc:
        _log("Fiche non écrite : " + str(exc))


def _read_fiche(audio):
    try:
        data = json.loads(_fiche_path(audio).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("fiche") == FICHE_VERSION else None


def _move_fiche(src, dest):
    """La fiche suit son morceau (renommage, corbeille) ; un échec ici ne bloque pas le morceau."""
    old, new = _fiche_path(src), _fiche_path(dest)
    if old.is_file():
        try:
            data = json.loads(old.read_text(encoding="utf-8"))
            data["fichier"] = dest.name
            new.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            old.unlink()
        except (OSError, ValueError) as exc:
            _log("Fiche non déplacée : " + str(exc))


def _saved_list():
    try:
        files = sorted((f for f in MUSIC_SAVED.iterdir() if f.is_file() and _saved_ok(f.name)), key=lambda f: f.stat().st_mtime, reverse=True)
    except OSError:
        return []
    return [{"name": f.name, "mb": round(f.stat().st_size / 1_048_576, 1)} for f in files[:40]]


def _wipe_temp():
    shutil.rmtree(MUSIC_TEMP, ignore_errors=True)


def init(ctx):
    _CTX[0] = ctx
    try:
        _wipe_temp()
    except OSError:
        pass


def shutdown(ctx):
    with _LOCK:
        processes = list(_PROCESSES.values())
    for process in processes:
        _stop(process)
    _wipe_temp()


def _log_tail(lines=25):
    try:
        return MUSIC_LOG.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:]
    except OSError:
        return []


# ------------------------------------------------------------------------------------------------ routes
def _json_body(body):
    if isinstance(body, (bytes, bytearray)):
        try:
            body = json.loads(bytes(body).decode("utf-8")) if body else {}
        except ValueError:
            return None
    return body if isinstance(body, dict) else {}


def handle(method, sub, query, body, ctx):
    ctx = ctx or _CTX[0]
    if method == "POST":
        body = _json_body(body)
        if body is None:
            return 400, {"error": "Demande illisible."}, None
    q = query if isinstance(query, dict) else {}
    if method == "GET" and sub == "/status":
        return 200, {"installed": installed(), "busy": busy(), "qualities": qualities_public(), "default_quality": DEFAULT_QUALITY, "languages": LANGS,
                     "limits": {"min": MIN_DURATION, "max": MAX_DURATION, "default": DEFAULT_DURATION}, "saved_dir": str(MUSIC_SAVED)}, None
    if method == "GET" and sub == "/jobs":
        with _LOCK:
            return 200, {"jobs": [_job_view(j) for j in sorted(_JOBS.values(), key=lambda j: j["started"], reverse=True)]}, None
    if method == "GET" and sub == "/job":
        job = _JOBS.get(str((q.get("id") or [""])[0] if isinstance(q.get("id"), list) else q.get("id") or ""))
        return (200, _job_view(job), None) if job else (404, {"error": "Composition introuvable."}, None)
    if method == "GET" and sub == "/file":
        jid = str((q.get("job") or [""])[0] if isinstance(q.get("job"), list) else q.get("job") or "")
        name = str((q.get("name") or [""])[0] if isinstance(q.get("name"), list) else q.get("name") or "")
        path = _audio_path(jid, name)
        return (200, path.read_bytes(), "audio/mpeg") if path else (404, {"error": "Morceau introuvable."}, None)
    if method == "GET" and sub == "/saved":
        return 200, {"saved": _saved_list()}, None
    if method == "GET" and sub == "/savedfile":
        name = str((q.get("name") or [""])[0] if isinstance(q.get("name"), list) else q.get("name") or "")
        path = MUSIC_SAVED / name
        return (200, path.read_bytes(), "audio/mpeg") if _saved_ok(name) and path.is_file() else (404, {"error": "Morceau introuvable."}, None)
    if method == "GET" and sub == "/fiche":
        name = str((q.get("name") or [""])[0] if isinstance(q.get("name"), list) else q.get("name") or "")
        fiche = _read_fiche(MUSIC_SAVED / name) if _saved_ok(name) else None
        return (200, fiche, None) if fiche else (404, {"error": "Pas de fiche pour ce morceau."}, None)
    if method == "GET" and sub == "/presets":
        return 200, {"genres": GENRES, "max_artist": MAX_ARTIST}, None
    if method == "GET" and sub == "/aide":
        return 200, {"lines": _log_tail(30), "log": str(MUSIC_LOG)}, None
    if method == "POST" and sub == "/help_style":
        code, payload = help_style(ctx, (body or {}).get("text"))
        return code, payload, None
    if method == "POST" and sub == "/help_lyrics":
        lyrics = str((body or {}).get("text") or "")
        if len(lyrics) > MAX_LYRICS:
            return 400, {"error": "Les paroles sont trop longues (" + str(MAX_LYRICS) + " caractères au plus)."}, None
        b_ = body if isinstance(body, dict) else {}
        return 200, restructure_lyrics(lyrics, str(b_.get("verse") or ""), str(b_.get("chorus") or "")), None
    if method == "POST" and sub == "/generate":
        req, err = clean_request(body)
        if err:
            return 400, {"error": err}, None
        st = quality_state(req["quality"])
        if st != "ok":
            return 409, {"error": "Ce mode n'est pas prêt (" + fix_hint(req["quality"], st) + ")."}, None
        job, err = start_job(ctx, req)
        return (202, {"id": job["id"]}, None) if job else (409, {"error": err}, None)
    if method == "POST" and sub == "/cancel":
        job = _JOBS.get(str((body or {}).get("id", ""))) if isinstance(body, dict) else None
        if not job or job["state"] not in ("queued", "running"):
            return 404, {"error": "Aucune composition à annuler."}, None
        job["cancelled"] = True
        with _LOCK:
            _stop(_PROCESSES.get(job["id"]))
        return 200, {"ok": True}, None
    if method == "POST" and sub == "/save":
        b = body if isinstance(body, dict) else {}
        path = _audio_path(str(b.get("job", "")), str(b.get("name", "")))
        if path is None:
            return 404, {"error": "Morceau introuvable (les morceaux non sauvegardés sont effacés au prochain démarrage)."}, None
        MUSIC_SAVED.mkdir(parents=True, exist_ok=True)
        title = str(b.get("title") or "").strip()
        if title:
            clean, err = clean_song_name(title)
            if err:
                return 400, {"error": err}, None
            dest = MUSIC_SAVED / (clean + ".mp3")
        else:
            dest = MUSIC_SAVED / path.name
        if dest.exists():
            return 409, {"error": "Un morceau porte déjà ce nom : choisis-en un autre."}, None
        shutil.copy2(path, dest)
        job = _JOBS.get(str(b.get("job")))
        for o in (job or {}).get("outputs", []):
            if o["name"] == path.name:
                o["saved"] = True
        _write_fiche(dest, job, path.name)
        return 200, {"ok": True, "folder": str(MUSIC_SAVED), "name": dest.name}, None
    if method == "POST" and sub == "/delete":
        name = str((body or {}).get("name") or "") if isinstance(body, dict) else ""
        src = MUSIC_SAVED / name
        if not _saved_ok(name) or not src.is_file():
            return 404, {"error": "Morceau introuvable."}, None
        bin_dir = MUSIC_ROOT / "corbeille"
        try:
            bin_dir.mkdir(parents=True, exist_ok=True)
            dest = bin_dir / name
            if dest.exists():
                dest = bin_dir / (src.stem + " " + datetime.now().strftime("%Y%m%d_%H%M%S") + ".mp3")
            os.replace(src, dest)
            _move_fiche(src, dest)
        except OSError as exc:
            _log("Suppression impossible : " + str(exc))
            return 500, {"error": "Suppression impossible (le fichier est peut-être en cours de lecture ailleurs)."}, None
        _log("Morceau mis à la corbeille : " + name)
        return 200, {"ok": True, "folder": str(bin_dir)}, None
    if method == "POST" and sub == "/rename":
        b = body if isinstance(body, dict) else {}
        old = str(b.get("old") or "")
        src = MUSIC_SAVED / old
        if not _saved_ok(old) or not src.is_file():
            return 404, {"error": "Morceau introuvable."}, None
        clean, err = clean_song_name(b.get("new"))
        if err:
            return 400, {"error": err}, None
        dest = MUSIC_SAVED / (clean + ".mp3")
        if dest.name == src.name:
            return 200, {"ok": True, "name": src.name}, None
        if dest.exists() and dest.name.lower() != src.name.lower():
            return 409, {"error": "Un morceau porte déjà ce nom : choisis-en un autre."}, None
        try:
            os.rename(src, dest)
            _move_fiche(src, dest)
        except OSError as exc:
            _log("Renommage impossible : " + str(exc))
            return 500, {"error": "Renommage impossible (le fichier est peut-être en cours de lecture ailleurs)."}, None
        return 200, {"ok": True, "name": dest.name}, None
    return 404, {"error": "Route inconnue."}, None


# ------------------------------------------------------------------------------------------------ aide à l'écriture
def clean_style_reply(text):
    """Nettoie la réponse de Qwen : une seule ligne de mots-clés anglais. Retourne (style, erreur)."""
    text = re.sub(r"```\w*", "", str(text or "")).strip()
    lines = [ln.strip(" \t\"'*-•") for ln in text.splitlines() if ln.strip()]
    if not lines:
        return "", "Qwen n'a rien répondu."
    line = max(lines, key=lambda ln: ln.count(","))
    line = re.sub(r"^(?:style|caption|mots[- ]cl[eé]s|keywords?)\s*[:：]\s*", "", line, flags=re.I).strip(" \"'")
    if len(line) < 6 or line.count(",") < 2:
        return "", "Qwen n'a pas répondu avec une liste de mots-clés."
    if sum(1 for c in line if ord(c) > 127) > max(2, len(line) // 12) or re.search(r"\b(?:le|la|les|une|des|avec|pour|dans)\b", line, re.I):
        return "", "Qwen a répondu en français : réessaie, ou écris les mots-clés toi-même (voir la fiche d'aide)."
    if len(line) > MAX_STYLE:
        line = line[:MAX_STYLE].rsplit(",", 1)[0]
    return line.strip(" ,"), ""


def help_style(ctx, text):
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    if not text:
        return 400, {"error": "Écris d'abord ta description en français."}
    if len(text) > 400:
        return 400, {"error": "Description trop longue pour l'aide (400 caractères au plus)."}
    if busy():
        return 409, {"error": "Une composition est en cours : attends sa fin pour utiliser l'aide."}
    if ctx is None or not callable(getattr(ctx, "ask_llm", None)):
        return 503, {"error": "L'aide n'est pas disponible (Qwen injoignable)."}
    try:
        reply = ctx.ask_llm(STYLE_SYSTEM, text, 160, 60)
    except Exception as exc:
        _log("Aide au style : Qwen n'a pas répondu : " + type(exc).__name__)
        return 503, {"error": "Qwen n'a pas répondu (Ollama est-il lancé ?). Tu peux écrire les mots-clés toi-même."}
    style, err = clean_style_reply(reply)
    if err:
        _log("Aide au style : réponse inutilisable : " + str(reply)[:200].replace("\n", " "))
        return 502, {"error": err}
    return 200, {"style": style}


_SECTION_RULES = [
    (r"(?:dernier|derniere|ultime)\s+refrain|refrain\s+final|final\s+chorus|last\s+chorus", "Final Chorus", False),
    (r"pre\s*-?\s*refrain|pre\s*-?\s*chorus", "Pre-Chorus", False),
    (r"refrain|chorus|ref", "Chorus", False),
    (r"couplet|strophe|verse|verset", "Verse", True),
    (r"pont|bridge", "Bridge", False),
    (r"introduction|intro", "Intro", False),
    (r"outro|conclusion|fin", "Outro", False),
    (r"interlude", "Interlude", False),
    (r"instrumental|instrumentale|pause instrumentale", "Instrumental", False),
    (r"solo\s+(?:de\s+)?guitare|guitar\s+solo", "Guitar Solo", False),
    (r"montee|build", "Build", False),
    (r"breakdown", "Breakdown", False),
    (r"drop", "Drop", False),
]
_QUALIFIERS = {"puissant": "powerful", "puissante": "powerful", "chuchote": "whispered", "murmure": "whispered", "murmuree": "whispered", "rauque": "raspy vocal", "agressif": "aggressive",
               "agressive": "aggressive", "doux": "soft", "douce": "soft", "hymne": "anthemic", "epique": "epic", "energique": "high energy", "mélancolique": "melancholic",
               "melancolique": "melancholic", "rap": "spoken word", "parle": "spoken word", "falsetto": "falsetto", "harmonies": "harmonies", "choeurs": "harmonies"}


def _fold(s):
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFD", str(s).lower()) if unicodedata.category(c) != "Mn")


def _section_tag(line):
    """Si la ligne ne contient QUE le nom d'une section (Couplet 1, [Refrain], Pont :…), retourne (tag anglais, qualificatifs gardés tels quels)."""
    raw = line.strip()
    if not raw or len(raw) > 48:
        return None
    inner = re.sub(r"^[\[\(\*#\s]+|[\]\)\*:\s]+$", "", raw)
    parts = re.split(r"\s+-\s+|\s*[–—]\s*", inner, maxsplit=1)
    name, qual = parts[0], (parts[1] if len(parts) > 1 else "")
    folded = _fold(name).strip()
    for pattern, english, numbered in _SECTION_RULES:
        m = re.fullmatch("(" + pattern + r")(?:\s*(\d+))?", folded)
        if m:
            number = (" " + m.group(2)) if (m.group(2) and numbered) else ""
            kept, quals = [], []
            for part in [x.strip() for x in re.split(r"\s*[-–—]\s*", qual) if x.strip()]:
                translated = _QUALIFIERS.get(_fold(part))
                quals.append(translated or part)
                if not translated and re.search(r"[^\x00-\x7f]|\b(?:le|la|les|tres|très)\b", part, re.I):
                    kept.append(part)
            return english + number + ((" - " + quals[0]) if quals else ""), kept
    return None


def restructure_lyrics(text, verse="", chorus=""):
    """Met les noms de sections en anglais comme ACE-Step les attend ([Verse 1], [Chorus]…), une ligne vide avant chaque section. Les paroles ne sont JAMAIS modifiées.
    Retourne {"lyrics", "changes": [(avant, après)], "notes": [...]}."""
    lines = str(text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out, changes, notes, found = [], [], [], 0
    verse, chorus = (verse if verse in SING_STYLES else ""), (chorus if chorus in SING_STYLES else "")
    for line in lines:
        hit = _section_tag(line)
        if hit:
            tag, kept = hit
            found += 1
            if " - " not in tag:                                   # la manière de chanter choisie n'écrase jamais celle que tu as écrite toi-même
                if verse and re.fullmatch(r"Verse(?: \d+)?", tag):
                    tag += " - " + verse
                elif chorus and tag in ("Chorus", "Final Chorus"):
                    tag += " - " + chorus
            new = "[" + tag + "]"
            if line.strip() != new:
                changes.append((line.strip(), new))
            if out and out[-1].strip():
                out.append("")
            out.append(new)
            for q in kept:
                notes.append("Le qualificatif « " + q + " » est gardé tel quel : écris-le en anglais (par exemple powerful, whispered, raspy vocal).")
        else:
            out.append(line.rstrip())
    result = re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip("\n")
    if not found and result.strip():
        notes.append("Aucune section reconnue (Couplet, Refrain, Pont…) : tes paroles sont gardées telles quelles. Sans balise, le modèle ne sait pas où est le refrain.")
    return {"lyrics": result, "changes": changes, "notes": list(dict.fromkeys(notes))}


# ------------------------------------------------------------------------------------------------ commande par le chat
# ------------------------------------------------------------------------------------------------ dialogue par le chat (voix ou texte)
DIALOG_TTL = 600                # une conversation de questions reste ouverte 10 minutes d'inactivité
CONFIRM_TTL = 300               # le « oui » de lancement vaut 5 minutes ET seulement pour le message qui suit le récapitulatif
_DIALOG = {}                    # conversation -> état du dialogue
_MSGNO = {}                     # conversation -> nombre de messages de l'utilisateur (compté par le cœur via on_message)
LYRICS_SYSTEM = ("Tu écris des paroles de chanson EN FRANÇAIS, simples et rythmées. Structure obligatoire, une balise par ligne : [Couplet 1], [Refrain], [Couplet 2], [Refrain], [Pont], [Refrain final]. "
                 "4 lignes courtes par couplet, 4 par refrain, 2 à 4 par pont. Réponds UNIQUEMENT avec les paroles et leurs balises : pas de titre, pas de commentaire, pas de mise en forme.")
_MAKE_VERBS = r"(?:compose|composer|genere|generer|cree|creer|fais|faire|produis|produire|lance|lancer)"
_CHAT_MAKE = re.compile(r"\b" + _MAKE_VERBS + r"\b[^.!?]{0,40}?\b(?:chanson|musique|morceau|titre musical)\b")
_CHAT_STUDIO = re.compile(r"\bstudio (?:de )?(?:musique|music)\b")
_CHAT_SEND = re.compile(r"\b(?:envoie|envoyer|mets|mettre|met|copie|copier|colle|coller|passe|passer|transfere|transferer)\b[^.!?]{0,40}?\b(?:texte|paroles?|chanson)\b")
_CHAT_NOT = re.compile(r"\b(?:separ\w*|extrai\w*|transcri\w*|couper|coupe|liste|playlist|spotify|youtube|volume|ecoute\w*|joue\w*|lecteur|radio|telecharg\w*)\b")
_GENRE_WORDS = [("metal", r"metal|hard rock|heavy"), ("rap", r"rap|hip ?hop|trap"), ("techno", r"techno"), ("funk", r"funk"), ("reggae", r"reggae"), ("classique", r"classique|orchestre|symphon\w*"),
                ("jazz", r"jazz"), ("pop", r"pop"), ("rock", r"rock"), ("blues", r"blues"), ("disco", r"disco"), ("electro", r"electro|house"), ("synthwave", r"synthwave|synth wave"),
                ("chiptune", r"chiptune|8 ?bits?|jeu video"), ("lofi", r"lo ?fi"), ("folk", r"folk|acoustique"), ("country", r"country"), ("cinema", r"cinema|film|epique")]
_YES_CORE = {"oui", "ouais", "ok", "okay", "go", "yes", "parfait", "allez", "lance", "lances", "accord", "dac", "carrement", "exactement", "voila", "bon", "vas"}
_YES_MORE = {"y", "c", "est", "d", "fais", "le", "la", "stp", "svp", "s", "il", "te", "plait", "maintenant", "bien", "sur", "je", "t", "en", "prie"}
_NO_CORE = {"non", "nan", "annule", "annuler", "stop", "oublie", "arrete", "arreter", "nope"}
_NUM_WORDS = {"un": 1, "une": 1, "deux": 2, "trois": 3, "quatre": 4, "cinq": 5}


def clean_reply_lyrics(text):
    """Tire des paroles d'une réponse de Qwen : retire titre, mise en forme (**, ---, *), notes ; garde les noms de sections et les vers. Les mots ne sont pas changés."""
    out = []
    for line in str(text or "").replace("\r\n", "\n").split("\n"):
        raw = line.strip()
        if re.fullmatch(r"[-–—_=*#\s]{3,}", raw):
            continue
        plain = re.sub(r"^[#>\s]+", "", raw)
        plain = re.sub(r"\*{1,3}|__", "", plain).rstrip()
        low = _fold(plain).strip()
        if re.match(r"^(?:titre|title|style|genre|note|remarque|astuce|si tu veux|n'hesite|voici)\b", low):
            continue
        out.append(plain)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()[:MAX_LYRICS]


def on_message(conversation_id):
    """Appelé par le cœur à CHAQUE message de l'utilisateur, avant tout traitement : le « oui » de lancement ne vaut que pour le message qui suit le récapitulatif."""
    _MSGNO[conversation_id] = _MSGNO.get(conversation_id, 0) + 1


def dialog_active(conversation_id):
    d = _DIALOG.get(conversation_id)
    return bool(d and time.time() - d["t"] < DIALOG_TTL)


def _tokens(folded):
    return re.findall(r"[a-z0-9]+", folded)


def _is_yes(folded):
    t = _tokens(folded)
    return 0 < len(t) <= 8 and all(x in _YES_CORE or x in _YES_MORE for x in t) and any(x in _YES_CORE for x in t)


def _is_no(folded):
    t = _tokens(folded)
    return 0 < len(t) <= 6 and any(x in _NO_CORE for x in t)


def _genre(gid):
    return next((g for g in GENRES if g["id"] == gid), None)


def _parse_duration(folded, bare=False):
    m = re.search(r"\b(\d+|un|une|deux|trois|quatre|cinq)\s*(?:minutes?|min)\b(?:\s*(?:et\s*)?(\d{1,2})\b(?!\s*(?:minutes?|min)))?", folded)
    if m:
        n = _NUM_WORDS.get(m.group(1)) or int(m.group(1))
        return n * 60 + (int(m.group(2)) if m.group(2) else 0)
    m = re.search(r"\b(\d{2,4})\s*(?:secondes?|sec|s)\b", folded)
    if m:
        return int(m.group(1))
    if bare:
        m = re.fullmatch(r"\s*(?:environ\s+)?(\d{1,3})\s*", folded)
        if m:
            n = int(m.group(1))
            return n * 60 if n < 10 else n
    return None


def _parse_settings(folded, asking=""):
    out = {}
    dur = _parse_duration(folded, bare=(asking == "duration"))
    if dur is not None:
        out["duration"] = dur
    m = re.search(r"\b(rapide|equilibre\w*|precis\w*)\b", folded)
    if m:
        out["quality"] = {"r": "rapide", "e": "equilibre", "p": "precis"}[m.group(1)[0]]
    voice_word = asking == "voice" or re.search(r"\b(?:voix|chant\w*|chanteu\w+|chanteur)\b", folded)
    if voice_word:
        if re.search(r"\b(?:homme|masculin\w*|male|garcon|baryton|ténor|tenor)\b", folded):
            out["voice"] = "male"
        elif re.search(r"\b(?:femme|feminin\w*|female|fille|soprano)\b", folded):
            out["voice"] = "female"
        elif asking == "voice" and re.search(r"\b(?:peu importe|comme tu veux|au hasard|aucune|indifferent\w*|n importe|egal)\b", folded):
            out["voice"] = "any"
    if re.search(r"\b(?:instrumental\w*|sans paroles?|sans chant)\b", folded):
        out["instrumental"] = True
    if re.search(r"\b(?:comme d habitude|par defaut|peu importe le reste|le reste par defaut|tout par defaut|comme tu veux pour le reste)\b", folded):
        out["defaults"] = True
    return out


def _new_dialog(cid):
    d = {"t": time.time(), "stage": "ask", "asking": "", "genre": "", "artist": "", "style_fr": "", "style": "", "subject": "", "lyrics": "", "instrumental": None,
         "voice": None, "duration": None, "quality": None, "lang": "fr", "defaults": False, "confirm_no": -10}
    _DIALOG[cid] = d
    return d


def _from_command(text, folded, d):
    genre = next((gid for gid, pat in _GENRE_WORDS if re.search(r"\b(?:" + pat + r")\b", folded)), "")
    if genre:
        d["genre"] = genre
    m = re.search(r"\b(?:style|genre|ambiance)\s+([^.!?,]+)", text, flags=re.I)
    if m:
        value = m.group(1).strip(" ,.")
        if value and value[0].isupper() and len(value) <= 40 and _fold(value) not in ("toujours", "metal", "rap"):
            d["artist"] = re.sub(r"[^\w\s&'.\-]", "", value)[:MAX_ARTIST]            # « style ACDC » : une influence, pas une imitation
        elif value and not genre:
            d["style_fr"] = value[:MAX_STYLE]
    m = re.search(r"\b(?:sur|a propos de|qui parle (?:de |d')|autour de)\s+([^.!?]+)", text.replace("’", "'"), flags=re.I)
    if m:
        d["subject"] = m.group(1).strip(" ,.")[:120]
    if not d["genre"] and not d["style_fr"]:
        m = re.search(r"\b(?:chanson|musique|morceau)\s+([^.!?]+)", text, flags=re.I)
        if m:
            rest = re.split(r"\b(?:sur|a propos|qui parle)\b", m.group(1), maxsplit=1, flags=re.I)[0].strip(" ,.")
            rest = re.sub(r"^(?:de|d')\s*", "", rest, flags=re.I).strip()
            if rest and _fold(rest) not in ("toujours",):
                d["style_fr"] = rest[:MAX_STYLE]
    d.update({k: v for k, v in _parse_settings(folded).items() if k != "defaults"})
    if _parse_settings(folded).get("defaults"):
        d["defaults"] = True


def _resolve_style(ctx, d):
    """Style anglais : préréglage du genre si trouvé, sinon traduction par Qwen de la description française (en cas d'échec : le texte tel quel, dit à l'utilisateur)."""
    note = ""
    g = _genre(d["genre"])
    if g:
        d["style"] = g["style"]
    elif d["style_fr"] and not d["style"]:
        code, payload = help_style(ctx, d["style_fr"])
        if code == 200:
            d["style"] = payload["style"]
        else:
            d["style"] = d["style_fr"]
            note = " (Qwen n'a pas pu traduire : le style est en français, relis-le dans le Studio)"
    return note


def _style_final(d):
    style = d["style"]
    if not d["instrumental"] and d["voice"] in ("male", "female") and "vocal" not in style.lower():
        style = (style + ", " + d["voice"] + " vocal").strip(", ")
    return style[:MAX_STYLE]


def _fields(d):
    g = _genre(d["genre"]) or {}
    f = {"muStyle": _style_final(d), "muDuration": d["duration"] or DEFAULT_DURATION, "muQuality": d["quality"] or _default_quality(), "muLang": d["lang"],
         "muVerseStyle": g.get("verse", ""), "muChorusStyle": g.get("chorus", "")}
    if d["genre"]:
        f["muPreset"] = d["genre"]
    if d["artist"]:
        f["muArtist"] = d["artist"]
    if d["style_fr"]:
        f["muStyleFr"] = d["style_fr"]
    if d["lyrics"] and not d["instrumental"]:
        f["muLyricsFr"] = d["lyrics"]
        f["muLyrics"] = restructure_lyrics(d["lyrics"], g.get("verse", ""), g.get("chorus", ""))["lyrics"]
    return f


def _default_quality():
    return "equilibre" if quality_state("equilibre") == "ok" else DEFAULT_QUALITY


def _ask_next(d, prefix=""):
    """Prochaine question (une seule) ou, si tout est là, le récapitulatif avec la demande de confirmation."""
    if not d["style"] and not d["style_fr"] and not d["genre"]:
        d["asking"] = "style"
        return prefix + "Quel style de musique ? Par exemple « pop douce avec piano » ou « metal »."
    if d["instrumental"] is None and not d["lyrics"]:
        d["asking"] = "lyrics"
        if d["subject"]:
            return prefix + ("Je n'ai pas de paroles. Dis « écris les paroles » (Qwen les écrit sur « " + d["subject"] + " »), « instrumental » (sans voix), "
                             "ou demande d'abord les paroles à Qwen puis dis « envoie le texte ».")
        return prefix + ("Je n'ai pas de paroles. Dis « instrumental » (sans voix), « écris les paroles sur … » (Qwen les écrit), "
                         "ou demande d'abord les paroles à Qwen puis dis « envoie le texte ».")
    if not d["defaults"]:
        if not d["instrumental"] and d["voice"] is None and "vocal" not in d["style"].lower():
            d["asking"] = "voice"
            return prefix + "Voix d'homme ou de femme ? (ou « peu importe »)"
        if d["duration"] is None:
            d["asking"] = "duration"
            return prefix + "Quelle durée ? 90 secondes minimum pour atteindre le refrain (par exemple « 2 minutes »)."
        if d["quality"] is None:
            d["asking"] = "quality"
            return prefix + "Quelle qualité : rapide, équilibré ou précis ? (ou « comme d'habitude »)"
    return None


def _recap(d):
    d["asking"] = ""
    d["stage"] = "confirm"
    q = d["quality"] or _default_quality()
    dur = d["duration"] or DEFAULT_DURATION
    lyr = "instrumental (sans paroles)" if d["instrumental"] else "paroles : " + " / ".join([l for l in d["lyrics"].split("\n") if l.strip() and not l.strip().startswith("[")][:3])[:140] + " …"
    lines = ["Récapitulatif :", "• Style : " + (_style_final(d) or d["style_fr"]),
             "• " + lyr,
             "• Durée : %d s · Qualité : %s" % (dur, QUALITIES[q]["label"] if q in QUALITIES else q)]
    if d["artist"]:
        lines.append("• Inspiré de : " + d["artist"] + " (une influence, pas une imitation)")
    lines.append("Je lance la composition ? Dis « oui » tout de suite, « non » pour annuler, ou corrige (« durée 2 minutes », « qualité précis »).")
    return "\n".join(lines)


def _launch_from_dialog(ctx, cid, d):
    g = _genre(d["genre"]) or {}
    lyrics = "" if d["instrumental"] else restructure_lyrics(d["lyrics"], g.get("verse", ""), g.get("chorus", ""))["lyrics"]
    req, err = clean_request({"style": _style_final(d) or d["style_fr"], "artist": d["artist"], "lyrics": lyrics, "instrumental": bool(d["instrumental"]), "quality": d["quality"] or _default_quality(),
                              "duration": d["duration"] or DEFAULT_DURATION, "language": d["lang"], "rewrite": True})
    if err:
        return "Je ne peux pas lancer : " + err
    st = quality_state(req["quality"])
    if st != "ok":
        return "Je ne peux pas lancer : ce mode n'est pas prêt (" + fix_hint(req["quality"], st) + "). Choisis une autre qualité (« qualité rapide »)."
    job, err = start_job(ctx, req)
    if not job:
        return "Je ne peux pas lancer : " + err
    _DIALOG.pop(cid, None)
    _log("Composition lancée par le chat : " + req["style"][:80])
    return {"job": job["id"]}


def _dialog_turn(ctx, cid, message, folded, d):
    now = time.time()
    if d["stage"] == "confirm" and _is_yes(folded):
        if now - d["t"] > CONFIRM_TTL or _MSGNO.get(cid, 0) != d["confirm_no"] + 1:
            return None                                              # un « oui » trop tardif ou séparé du récap ne lance rien
        out = _launch_from_dialog(ctx, cid, d)
        if isinstance(out, dict):
            fields = _fields(d)
            fields["muJob"] = out["job"]
            return {"reply": "C'est lancé. Suis la composition dans « Tâches en cours » (bouton d'arrêt), ou dans le Studio musique. Le morceau n'est sauvegardé que si tu cliques sur 💾.",
                    "action": {"module": "studio_musique", "champs": fields}}
        return {"reply": out, "action": {"module": "studio_musique", "champs": _fields(d)}}
    if _is_no(folded):
        _DIALOG.pop(cid, None)
        return {"reply": "D'accord, j'annule : rien n'est lancé. Les champs du Studio restent remplis.", "action": {"module": "studio_musique", "champs": _fields(d)}}
    d["t"] = now
    changed = False
    if _CHAT_SEND.search(folded):
        last = getattr(ctx, "last_reply", None)
        lyrics = clean_reply_lyrics(last(cid) if callable(last) else "")
        if len(lyrics) < 40:
            return {"reply": "Je n'ai pas trouvé de paroles récentes dans cette conversation. Demande d'abord « écris-moi une chanson sur … », puis dis « envoie le texte ».", "action": {"module": "studio_musique", "champs": _fields(d)}}
        d["lyrics"], d["instrumental"], changed = lyrics, False, True
    st = _parse_settings(folded, d["asking"])
    for k in ("duration", "quality", "voice", "instrumental", "defaults"):
        if k in st:
            d[k] = st[k]
            changed = True
    if st.get("instrumental"):
        d["lyrics"] = ""
    if d["duration"] is not None and not MIN_DURATION <= d["duration"] <= MAX_DURATION:
        bad, d["duration"] = d["duration"], None
        return {"reply": "La durée doit être entre %d et %d secondes (tu as dit %d). Redis-la." % (MIN_DURATION, MAX_DURATION, bad), "action": {"module": "studio_musique", "champs": _fields(d)}}
    if d["asking"] == "lyrics" and not changed and re.search(r"\becri\w*\b.*\bparoles?\b|\bparoles?\b.*\bsur\b|^oui\b|\bqwen\b", folded):
        m = re.search(r"\bsur\s+(.+)$", message, flags=re.I)
        if m:
            d["subject"] = m.group(1).strip(" .!?")[:120]
        if not d["subject"]:
            return {"reply": "Sur quel sujet ? Dis par exemple « écris les paroles sur les dragons ».", "action": {"module": "studio_musique", "champs": _fields(d)}}
        if not callable(getattr(ctx, "ask_llm", None)):
            return {"reply": "Qwen n'est pas joignable pour écrire les paroles. Dis « instrumental » ou réessaie.", "action": {"module": "studio_musique", "champs": _fields(d)}}
        try:
            raw = ctx.ask_llm(LYRICS_SYSTEM, "Sujet : " + d["subject"] + ". Genre : " + (d["genre"] or d["style_fr"] or "chanson") + ".", 700, 150)
        except Exception as exc:
            _log("Paroles par le chat : Qwen n'a pas répondu : " + type(exc).__name__)
            return {"reply": "Qwen n'a pas répondu (Ollama est-il lancé ?). Dis « instrumental » ou réessaie.", "action": {"module": "studio_musique", "champs": _fields(d)}}
        lyrics = clean_reply_lyrics(raw)
        if len(lyrics) < 40:
            return {"reply": "Qwen n'a rien écrit d'utilisable. Réessaie (« écris les paroles sur … ») ou dis « instrumental ».", "action": {"module": "studio_musique", "champs": _fields(d)}}
        d["lyrics"], d["instrumental"], changed = lyrics, False, True
    elif d["asking"] == "lyrics" and not changed and len(message) >= 40 and "\n" in message:
        d["lyrics"], d["instrumental"], changed = message.strip()[:MAX_LYRICS], False, True
    if d["asking"] == "style" and not changed and 1 <= len(_tokens(folded)) <= 14 and "?" not in message and not _CHAT_MAKE.search(folded):
        d["style_fr"], d["style"], d["genre"], changed = message.strip()[:MAX_STYLE], "", "", True
        gid = next((g for g, pat in _GENRE_WORDS if re.fullmatch(r"(?:" + pat + r")", folded.strip())), "")
        if gid:
            d["genre"] = gid
    if d["asking"] == "voice" and "voice" not in st and not changed:
        return None
    if d["asking"] in ("duration", "quality", "lyrics") and not changed:
        return None
    if not changed:
        return None
    note = _resolve_style(ctx, d)
    nxt = _ask_next(d, "")
    if nxt is None:
        d["confirm_no"] = _MSGNO.get(cid, 0)
        nxt = _recap(d)
    return {"reply": nxt + note, "action": {"module": "studio_musique", "champs": _fields(d)}}


def chat(ctx, cid, message):
    """Commandes par le chat (voix ou texte) : « compose-moi une chanson … », « envoie le texte dans le Studio musique ».
    Le Studio s'ouvre et se REMPLIT ; Jarvis pose ensuite, une par une, les questions qui manquent, fait un récapitulatif et ne lance qu'après un « oui » donné juste après.
    « Écris-moi une chanson » (les paroles) reste pour Qwen."""
    text = re.sub(r"\s+", " ", str(message or "")).strip()
    folded = re.sub(r"\s+", " ", re.sub(r"[’'\-]", " ", _fold(text))).strip()          # « d'habitude », « compose-moi » : apostrophes et traits d'union = espaces
    d = _DIALOG.get(cid)
    if d and time.time() - d["t"] >= DIALOG_TTL:
        _DIALOG.pop(cid, None)
        d = None
    starts = _CHAT_MAKE.search(folded) or (_CHAT_STUDIO.search(folded) and (_CHAT_SEND.search(folded) or re.search(r"\b(?:ouvre|ouvrir|lance|lancer|va)\b", folded)))
    if _CHAT_NOT.search(folded):
        return None                                                  # « sépare la voix… », « joue… » : jamais pris pour une réponse du dialogue
    if d and not starts:
        return _dialog_turn(ctx, cid, message, folded, d)
    if not starts:
        return None
    open_only = not _CHAT_MAKE.search(folded) and not _CHAT_SEND.search(folded)
    if open_only:
        return {"reply": "D'accord, j'ouvre le Studio musique.", "action": {"module": "studio_musique", "champs": {}}}
    d = _new_dialog(cid)
    _from_command(text, folded, d)
    if _CHAT_SEND.search(folded):
        last = getattr(ctx, "last_reply", None)
        lyrics = clean_reply_lyrics(last(cid) if callable(last) else "")
        if len(lyrics) < 40:
            _DIALOG.pop(cid, None)
            return {"reply": "Je n'ai pas trouvé de paroles récentes dans cette conversation. Demande-moi d'abord « écris-moi une chanson sur … », puis dis « envoie le texte dans le Studio musique ».",
                    "action": {"module": "studio_musique"}}
        d["lyrics"], d["instrumental"] = lyrics, False
    note = _resolve_style(ctx, d)
    got = []
    if d["genre"]:
        got.append("le genre « " + d["genre"] + " »")
    if d["lyrics"]:
        got.append("les paroles")
    if d["artist"]:
        got.append("l'influence « " + d["artist"] + " »")
    head = "J'ouvre le Studio musique" + (" et je remplis " + ", ".join(got) if got else "") + "." + note + " "
    nxt = _ask_next(d)
    if nxt is None:
        d["confirm_no"] = _MSGNO.get(cid, 0)
        nxt = _recap(d)
    return {"reply": head + nxt, "action": {"module": "studio_musique", "champs": _fields(d)}}


# ------------------------------------------------------------------------------------------------ page
def body_html():
    return r"""
<style>
.mu-grid{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:14px}@media(max-width:760px){.mu-grid{grid-template-columns:1fr}}
.mu-row{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px}
.mu-box{border:1px solid var(--line);border-radius:12px;padding:10px;margin-top:10px;background:#0b111b}
.mu-box h4{margin:0 0 6px;font-size:13px}
.mu-card{background:#0d1420;border:1px solid var(--line);border-radius:12px;padding:10px;margin-top:8px}
.mu-card audio{width:100%;margin-top:6px}.mu-act{display:flex;gap:6px;flex-wrap:wrap;margin-top:6px}.mu-act .iconbtn{font-size:11px;padding:5px 8px}
.mu-hist{max-height:170px;overflow:auto;display:flex;flex-direction:column;gap:6px;margin-top:8px}
.mu-item{display:flex;justify-content:space-between;gap:10px;background:#0d1420;border:1px solid var(--line);border-radius:10px;padding:7px 10px;font-size:12px}
.mu-warn{color:#f2c46d}.mu-sheet p,.mu-sheet li{font-size:12px;line-height:1.5}.mu-sheet code{background:#0d1420;padding:1px 5px;border-radius:5px}
</style>
<div class="panel-status" id="muStatus">Vérification…</div>
<div class="mu-grid">
 <section class="panel-card">
  <h3>🎵 Composer</h3>
  <div class="mu-box">
   <h4>1. Le style</h4>
   <div class="field"><label for="muPreset">Point de départ (préréglage de genre)</label><select id="muPreset"></select><div class="tiny-note" id="muPresetNote"></div></div>
   <div class="field"><label for="muStyleFr">Ta description, en français <span class="tiny-note">— facultatif</span></label><textarea id="muStyleFr" rows="2" maxlength="400" placeholder="Ex. un rap agressif avec une voix d'homme et une grosse basse"></textarea></div>
   <button class="iconbtn" id="muHelpStyle" type="button">✨ Aider à écrire le style</button> <span class="tiny-note" id="muHelpStyleMsg"></span>
   <div class="field" style="margin-top:8px"><label for="muStyle">Style envoyé au moteur <span class="tiny-note">— mots-clés anglais, modifiables</span></label><textarea id="muStyle" rows="3" maxlength="600" placeholder="Ex. soft pop, piano, female vocal, warm, uplifting"></textarea></div>
   <div class="field"><label for="muArtist">Artiste ou groupe <span class="tiny-note">— facultatif : une influence, pas une imitation</span></label><input id="muArtist" type="text" maxlength="60" placeholder="Ex. Queen"></div>
  </div>
  <div class="mu-box">
   <h4>2. Les paroles <span class="tiny-note">— vide = morceau instrumental</span></h4>
   <div class="field"><label for="muLyricsFr">Tes paroles, comme tu les écris <span class="tiny-note">— avec Couplet 1, Refrain, Pont…</span></label><textarea id="muLyricsFr" rows="5" maxlength="4000" placeholder="Couplet 1&#10;…&#10;&#10;Refrain&#10;…"></textarea></div>
   <div class="mu-row" style="margin-bottom:6px">
    <div class="field"><label for="muVerseStyle">Manière de chanter : couplets</label><select id="muVerseStyle"></select></div>
    <div class="field"><label for="muChorusStyle">Manière de chanter : refrains</label><select id="muChorusStyle"></select></div>
   </div>
   <button class="iconbtn" id="muHelpLyrics" type="button">✨ Aider à écrire les paroles</button> <span class="tiny-note" id="muHelpLyricsMsg"></span>
   <div class="field" style="margin-top:8px"><label for="muLyrics">Paroles envoyées au moteur <span class="tiny-note">— balises anglaises [Verse 1] [Chorus]…, modifiables</span></label><textarea id="muLyrics" rows="6" maxlength="4000" placeholder="[Verse 1]&#10;…&#10;&#10;[Chorus]&#10;…"></textarea></div>
  </div>
  <div class="mu-box">
   <h4>3. Les réglages</h4>
   <div class="mu-row">
    <div class="field"><label for="muQuality">Qualité</label><select id="muQuality"></select></div>
    <div class="field"><label for="muDuration">Durée (secondes)</label><input id="muDuration" type="number" min="10" max="240" value="90"></div>
    <div class="field"><label for="muLang">Langue des paroles</label><select id="muLang"></select></div>
    <div class="field"><label for="muSeed">Graine <span class="tiny-note">— vide = au hasard</span></label><input id="muSeed" type="text" inputmode="numeric" placeholder="Ex. 1234"></div>
   </div>
   <div class="tiny-note" id="muDurationNote" style="margin-top:4px"></div>
   <div class="tiny-note" id="muQualityNote" style="margin-top:4px"></div>
   <label style="display:flex;gap:8px;align-items:flex-start;margin-top:8px;font-size:12px"><input id="muRewrite" type="checkbox" checked style="margin-top:2px"><span>Laisser l'IA du moteur réécrire mon style <span class="tiny-note">(coché = comme avant, plus riche ; décoché = ton style est suivi tel quel, plus fidèle)</span></span></label>
  </div>
  <div style="display:flex;gap:8px;margin-top:10px;flex-wrap:wrap"><button class="primary-small" id="muGenerate" type="button">🎵 Composer</button><button class="iconbtn hidden" id="muCancel" type="button">✕ Annuler</button></div>
  <div class="panel-status" id="muProgress"></div>
 </section>
 <section class="panel-card">
  <h3>Résultat</h3>
  <div id="muResult" class="tiny-note">Aucun morceau pour le moment.</div>
  <h3 style="margin-top:14px">Historique</h3><div class="mu-hist" id="muHistory"></div>
  <h3 style="margin-top:14px">Sauvegardés <span class="tiny-note" id="muSavedDir"></span></h3><div id="muSaved"></div>
 </section>
</div>
<details class="panel-card mu-sheet" style="margin-top:12px"><summary><strong>Fiche : comment décrire sa musique</strong></summary>
 <p>Le moteur comprend mieux de <b>courts mots-clés en anglais</b>, séparés par des virgules, que des phrases. Le bouton « Aider à écrire le style » fait cette traduction pour toi.</p>
 <ul>
  <li><b>Combine plusieurs idées</b> : genre + ambiance + instruments + voix + rythme. Exemple : <code>heavy metal, distorted guitars, double bass drums, aggressive male vocal</code>.</li>
  <li><b>La voix</b> : écris <code>male vocal</code>, <code>female vocal</code>, <code>choir</code>, ou <code>instrumental</code>. En français (« voix masculine »), c'est mal compris.</li>
  <li><b>Évite les contradictions</b> (« violons classiques » et « metal hardcore » ensemble) : le résultat se dégrade.</li>
  <li><b>Un artiste ou un groupe</b> donne une influence, pas une imitation : la voix et le rythme du groupe ne sont pas reproduits.</li>
  <li><b>Plus tu décris, moins le hasard joue.</b> Peu de mots = surprises. Beaucoup de détails = plus de contrôle.</li>
 </ul>
 <p><b>Les paroles</b> : les sections se notent en anglais entre crochets : <code>[Verse 1]</code> (couplet), <code>[Chorus]</code> (refrain), <code>[Bridge]</code> (pont), <code>[Intro]</code>, <code>[Outro]</code>. Mets une ligne vide entre deux sections. Le bouton « Aider à écrire les paroles » convertit Couplet / Refrain / Pont sans toucher à tes mots.</p>
 <ul>
  <li><b>Manière de chanter</b> : un seul mot dans la balise, par exemple <code>[Chorus - anthemic]</code>, <code>[Verse 1 - raspy vocal]</code>, <code>[Verse - spoken word]</code> (rap). N'empile pas plusieurs mots.</li>
  <li><b>6 à 10 syllabes par ligne</b> donnent un rythme plus naturel. Les MAJUSCULES poussent la voix ; les (parenthèses) font les chœurs.</li>
  <li>La description et les paroles doivent aller dans le même sens (voix, ambiance).</li>
  <li><b>Durée</b> : pour atteindre le refrain, prévois 90 secondes ou plus.</li>
 </ul>
</details>
<details class="panel-card" style="margin-top:12px"><summary><strong>Si ça casse</strong></summary>
 <div class="tiny-note" style="margin-top:8px">
  1. « La carte n'a plus assez de mémoire » : choisis « Rapide et fiable », raccourcis la durée, ferme ce qui occupe la carte.<br>
  2. « Le moteur est incomplet » ou absent : relance <b>Installer_Studio_musique.bat</b> (il vérifie, répare et reprend un téléchargement interrompu).<br>
  3. Mode « Précis » absent ou « téléchargement incomplet » : double-clique <b>Ajouter_mode_precis.bat</b> et laisse la fenêtre ouverte jusqu'à « Termine ».<br>
  4. Le premier lancement est long (chargement des modèles) : c'est normal.<br>
  5. Sinon, dis « rapport de diagnostic » à Jarvis et envoie-moi <b>jarvis_rapport_diagnostic.txt</b> et <b>journal_musique.log</b>.<br>
  6. Licence : ACE-Step est sous licence MIT (usage commercial permis) ; vérifie l'originalité de ce que tu publies et signale l'usage de l'IA.
 </div>
 <div class="mini-actions" style="margin-top:8px"><button class="iconbtn" id="muLogBtn" type="button">Voir la fin du journal</button></div><pre class="tiny-note" id="muLog" style="white-space:pre-wrap;max-height:200px;overflow:auto"></pre>
</details>
"""


def script_js():
    return r"""
(function(){
const B='/api/mod/studio_musique';
const $=id=>document.getElementById(id);
let timer=null,currentJob=null,blobUrls=[],savedUrls=[],qualities=[],genres=[];
async function api(path,opts){const r=await fetch(B+path,opts);let d=null;const ct=r.headers.get('Content-Type')||'';if(ct.indexOf('json')>=0){try{d=await r.json()}catch(e){}}return {r,d}}
function postJson(path,obj){return api(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(obj)})}
function suggest(job){const base=String(job.style||'morceau').replace(/[^\p{L}\p{N} \-_().,'&!]/gu,' ').replace(/\s+/g,' ').trim().slice(0,45).trim()||'morceau';return base+' '+new Date().toISOString().slice(0,10)}
function fmtTime(s){s=Math.round(s||0);return s>=60?Math.floor(s/60)+' min '+(s%60)+' s':s+' s'}
function setProgress(msg,err){const p=$('muProgress');p.textContent=msg||'';p.classList.toggle('error',!!err)}
function qNote(){const q=qualities.find(x=>x.id===$('muQuality').value);$('muQualityNote').textContent=q?(q.ok?q.note:q.note+' — '+q.why):''}
function durNote(){const n=$('muDurationNote');const d=parseInt($('muDuration').value,10)||0;const hasChorus=/\[\s*(?:final\s+)?chorus/i.test($('muLyrics').value);
 n.className='tiny-note'+((hasChorus&&d<75)?' mu-warn':'');n.textContent=(hasChorus&&d<75)?'Attention : avec moins de 75 s, le morceau risque de ne pas arriver au refrain. Prévois 90 s ou plus.':'Pour atteindre le refrain, prévois 90 s ou plus.'}
async function status(){const {d}=await api('/status');if(!d)return;
 const ql=$('muQuality'),keep=ql.value;qualities=d.qualities;ql.replaceChildren();d.qualities.forEach(q=>{const o=new Option(q.label+(q.ok?'':' (non prêt)'),q.id);o.disabled=!q.ok;ql.add(o)});
 const firstOk=d.qualities.find(q=>q.ok);ql.value=(keep&&d.qualities.some(q=>q.id===keep&&q.ok))?keep:(firstOk?firstOk.id:d.default_quality);
 const lg=$('muLang');if(!lg.options.length)Object.entries(d.languages).forEach(([k,v])=>lg.add(new Option(v,k)));
 $('muDuration').min=d.limits.min;$('muDuration').max=d.limits.max;$('muSavedDir').textContent='· 📂 '+d.saved_dir;qNote();durNote();
 const s=$('muStatus');if(d.installed){s.textContent='Moteur ACE-Step prêt. Chaque composition libère d’abord la carte graphique (Jarvis décharge Qwen), puis la recharge ensuite.'}else{s.textContent='Moteur de musique non installé : double-clique sur Installer_Studio_musique.bat (il annonce le poids avant de télécharger).'}
 $('muGenerate').disabled=!d.installed||d.busy}
const SING=[['','(aucune)'],['raspy vocal','rauque (raspy vocal)'],['aggressive','agressive (aggressive)'],['powerful','puissante (powerful)'],['anthemic','hymne (anthemic)'],['whispered','murmurée (whispered)'],['spoken word','parlée / rap (spoken word)'],['falsetto','voix de tête (falsetto)'],['soft','douce (soft)']];
function fillSing(){['muVerseStyle','muChorusStyle'].forEach(id=>{const sel=$(id);if(sel.options.length)return;SING.forEach(([v,l])=>sel.add(new Option(l,v)))})}
async function loadPresets(){fillSing();if(genres.length)return;const {d}=await api('/presets');if(!d)return;genres=d.genres;const sel=$('muPreset');sel.replaceChildren();sel.add(new Option('— choisir un genre —',''));
 genres.forEach(g=>sel.add(new Option(g.label+(g.confirme?'':' (à confirmer)'),g.id)))}
function lock(on){$('muGenerate').disabled=on;$('muCancel').classList.toggle('hidden',!on)}
async function showResult(job){blobUrls.forEach(u=>URL.revokeObjectURL(u));blobUrls=[];const box=$('muResult');box.replaceChildren();
 for(const o of (job.outputs||[])){const card=document.createElement('div');card.className='mu-card';const t=document.createElement('div');t.className='tiny-note';t.textContent='Terminé en '+fmtTime(job.elapsed_s)+' · graine '+(o.seed||'—');card.append(t);
  const au=document.createElement('audio');au.controls=true;card.append(au);const act=document.createElement('div');act.className='mu-act';
  const ti=document.createElement('input');ti.type='text';ti.maxLength=80;ti.placeholder='Nom du morceau';ti.value=suggest(job);ti.disabled=!!o.saved;ti.style.cssText='flex:1;min-width:140px';const sv=document.createElement('button');sv.type='button';sv.className='iconbtn';sv.textContent=o.saved?'✓ Sauvegardé':'💾 Sauvegarder';sv.disabled=!!o.saved;
  sv.addEventListener('click',async()=>{sv.disabled=true;const {r,d}=await postJson('/save',{job:job.id,name:o.name,title:ti.value});if(r.ok){sv.textContent='✓ Sauvegardé';sv.title='Dossier : '+d.folder;ti.disabled=true;setProgress('');loadSaved()}else{sv.disabled=false;setProgress((d&&d.error)||'Sauvegarde impossible.',true)}});
  const dl=document.createElement('a');dl.className='iconbtn';dl.textContent='⬇ Télécharger';dl.style.textDecoration='none';dl.download=o.name;act.append(ti,sv,dl);card.append(act);box.append(card);
  try{const r=await fetch(B+'/file?job='+encodeURIComponent(job.id)+'&name='+encodeURIComponent(o.name));if(!r.ok)throw new Error();const u=URL.createObjectURL(await r.blob());blobUrls.push(u);au.src=u;dl.href=u}catch(e){t.textContent='Morceau illisible (effacé ?)'}}}
function renderHistory(jobs){const h=$('muHistory');h.replaceChildren();if(!jobs.length){h.innerHTML='<div class="tiny-note">Aucune composition pour le moment.</div>';return}
 jobs.forEach(j=>{const row=document.createElement('div');row.className='mu-item';const t=document.createElement('span');t.textContent=(j.state==='done'?'✔ ':j.state==='failed'?'✘ ':j.state==='cancelled'?'⏹ ':'… ')+j.style.slice(0,60)+' · '+j.duration+' s';row.append(t);
  if(j.state==='done'){const b=document.createElement('button');b.type='button';b.className='iconbtn';b.textContent='Revoir';b.addEventListener('click',()=>showResult(j));row.append(b)}h.append(row)})}
async function loadHistory(){const {d}=await api('/jobs');if(d)renderHistory(d.jobs||[]);return d?d.jobs||[]:[]}
async function loadSaved(){const {d}=await api('/saved');if(!d)return;savedUrls.forEach(u=>URL.revokeObjectURL(u));savedUrls=[];const box=$('muSaved');box.replaceChildren();
 if(!d.saved.length){box.innerHTML='<div class="tiny-note">Aucun morceau sauvegardé.</div>';return}
 for(const it of d.saved){const card=document.createElement('div');card.className='mu-card';const t=document.createElement('div');t.className='tiny-note';t.textContent=it.name+' · '+it.mb+' Mo';const au=document.createElement('audio');au.controls=true;const rb=document.createElement('button');rb.type='button';rb.className='iconbtn';rb.textContent='✏ Renommer';rb.style.marginTop='6px';
  rb.addEventListener('click',()=>{const inp=document.createElement('input');inp.type='text';inp.maxLength=80;inp.value=it.name.replace(/\.mp3$/i,'');inp.style.cssText='width:100%;margin-top:6px';const ok=document.createElement('button');ok.type='button';ok.className='iconbtn';ok.textContent='OK';ok.style.marginTop='6px';const msg=document.createElement('span');msg.className='tiny-note';rb.replaceWith(inp);inp.after(ok);ok.after(msg);inp.focus();inp.select();
   const go=async()=>{const {r,d}=await postJson('/rename',{old:it.name,new:inp.value});if(r.ok){loadSaved()}else{msg.textContent=' '+((d&&d.error)||'Renommage impossible.')}};ok.addEventListener('click',go);inp.addEventListener('keydown',e=>{if(e.key==='Enter')go()})});
  const db=document.createElement('button');db.type='button';db.className='iconbtn';db.textContent='🗑 Supprimer';db.style.cssText='margin-top:6px;margin-left:6px';
  db.addEventListener('click',()=>{const q=document.createElement('span');q.className='tiny-note mu-warn';q.textContent=' Supprimer ce morceau (déplacé dans la corbeille) ? ';const yes=document.createElement('button');yes.type='button';yes.className='iconbtn';yes.textContent='Oui';const no=document.createElement('button');no.type='button';no.className='iconbtn';no.textContent='Non';no.style.marginLeft='4px';db.replaceWith(q);q.after(yes);yes.after(no);
   no.addEventListener('click',()=>{q.replaceWith(db);yes.remove();no.remove()});yes.addEventListener('click',async()=>{yes.disabled=true;const {r,d}=await postJson('/delete',{name:it.name});if(r.ok){loadSaved()}else{q.textContent=' '+((d&&d.error)||'Suppression impossible.')+' ';yes.remove()}})});
  card.append(t,au,rb,db);box.append(card);
  try{const r=await fetch(B+'/savedfile?name='+encodeURIComponent(it.name));if(!r.ok)throw new Error();const u=URL.createObjectURL(await r.blob());savedUrls.push(u);au.src=u}catch(e){t.textContent=it.name+' (illisible)'}}}
async function poll(){if(!currentJob)return;const {d}=await api('/job?id='+encodeURIComponent(currentJob));if(!d){timer=setTimeout(poll,2500);return}
 if(d.state==='queued'||d.state==='running'){setProgress((d.progress||'En cours')+' · '+fmtTime(d.elapsed_s));timer=setTimeout(poll,2000);return}
 lock(false);currentJob=null;await status();
 if(d.state==='done'){setProgress('');await showResult(d)}else if(d.state==='cancelled'){setProgress('Composition annulée.')}else{setProgress(d.error||'Échec de la composition.',true)}
 loadHistory()}
$('muQuality').addEventListener('change',qNote);
$('muDuration').addEventListener('input',durNote);$('muLyrics').addEventListener('input',durNote);
$('muPreset').addEventListener('change',()=>{const g=genres.find(x=>x.id===$('muPreset').value);$('muPresetNote').textContent='';if(!g)return;$('muStyle').value=g.style;$('muVerseStyle').value=g.verse||'';$('muChorusStyle').value=g.chorus||'';
 $('muPresetNote').textContent=(g.confirme?'Réglage testé et validé.':'Réglage à confirmer : dis-moi s\'il te convient.')+(g.conseil?' '+g.conseil:'')});
$('muHelpStyle').addEventListener('click',async()=>{const msg=$('muHelpStyleMsg');msg.textContent='Qwen traduit…';const b=$('muHelpStyle');b.disabled=true;
 const {r,d}=await postJson('/help_style',{text:$('muStyleFr').value});b.disabled=false;
 if(r.ok&&d&&d.style){$('muStyle').value=d.style;msg.textContent='✓ Mots-clés ajoutés dans « Style envoyé au moteur » : relis-les et corrige si besoin.'}else{msg.textContent=(d&&d.error)||'Aide indisponible.'}});
$('muHelpLyrics').addEventListener('click',async()=>{const msg=$('muHelpLyricsMsg');const {r,d}=await postJson('/help_lyrics',{text:$('muLyricsFr').value,verse:$('muVerseStyle').value,chorus:$('muChorusStyle').value});
 if(r.ok&&d){$('muLyrics').value=d.lyrics;durNote();msg.textContent=d.changes.length?('✓ '+d.changes.length+' balise(s) mises en anglais. '+(d.notes||[]).join(' ')):((d.notes||[]).join(' ')||'Rien à changer.')}else{msg.textContent=(d&&d.error)||'Aide indisponible.'}});
$('muGenerate').addEventListener('click',async()=>{setProgress('');const {r,d}=await postJson('/generate',{style:$('muStyle').value,artist:$('muArtist').value,lyrics:$('muLyrics').value,quality:$('muQuality').value,duration:$('muDuration').value,language:$('muLang').value,seed:$('muSeed').value,rewrite:$('muRewrite').checked});
 if(!r.ok){setProgress((d&&d.error)||'Demande refusée.',true);return}currentJob=d.id;lock(true);setProgress('En attente…');clearTimeout(timer);poll()});
$('muCancel').addEventListener('click',async()=>{if(currentJob)await postJson('/cancel',{id:currentJob})});
$('muLogBtn').addEventListener('click',async()=>{const {d}=await api('/aide');$('muLog').textContent=d&&d.lines&&d.lines.length?d.lines.join('\n'):'Journal vide pour le moment.'});
async function onOpen(){await loadPresets();await status();await loadHistory();await loadSaved()}
async function onAction(a){await onOpen();const f=(a&&a.champs)||{};
 if(f.muPreset){const sel=$('muPreset');if([...sel.options].some(o=>o.value===f.muPreset)){sel.value=f.muPreset;sel.dispatchEvent(new Event('change'))}}
 ['muStyle','muStyleFr','muLyricsFr','muLyrics','muArtist','muVerseStyle','muChorusStyle'].forEach(id=>{if(f[id]!==undefined&&$(id))$(id).value=f[id]});
 if(f.muDuration)$('muDuration').value=f.muDuration;if(f.muLang&&$('muLang'))$('muLang').value=f.muLang;
 if(f.muQuality&&[...$('muQuality').options].some(o=>o.value===f.muQuality&&!o.disabled))$('muQuality').value=f.muQuality;
 durNote();qNote();
 if(f.muJob){currentJob=f.muJob;lock(true);setProgress('En attente…');clearTimeout(timer);poll()}}
window.JarvisModules=window.JarvisModules||{};window.JarvisModules.studio_musique={onOpen:onOpen,onAction:onAction};
})();
"""


# ------------------------------------------------------------------------------------------------ auto-test (sans carte, sans réseau)
def self_test():
    req, err = clean_request({"style": "pop douce", "duration": 60})
    assert req and not err and req["instrumental"] is True and req["quality"] == "rapide", (req, err)
    assert clean_request({"style": ""})[0] is None and clean_request({"style": "x", "duration": 5})[0] is None and clean_request({"style": "x", "duration": 9999})[0] is None
    assert clean_request({"style": "x", "quality": "zzz"})[0] is None and clean_request({"style": "x", "seed": "abc"})[0] is None and clean_request({"style": "x", "language": "xx"})[0] is None
    full, _ = clean_request({"style": "rock", "lyrics": "[Couplet]\nla la", "quality": "precis", "seed": "42", "language": "en", "duration": 30})
    p = task_payload(full)
    assert p["model"] == SFT and p["inference_steps"] == 50 and p["seed"] == 42 and p["use_random_seed"] is False and p["lyrics"].startswith("[Couplet]") and p["thinking"] is True, p
    p2 = task_payload(req)
    assert p2["model"] == TURBO and p2["lyrics"] == "[Instrumental]" and p2["use_random_seed"] is True and "seed" not in p2 and p2["inference_steps"] == 8, p2
    assert QUALITIES["rapide"]["lm"] == LM_06 and QUALITIES["equilibre"]["lm"] == LM_17 and QUALITIES["precis"]["dit"] == SFT
    assert "mémoire" in explain_error("CUDA error: out of memory") and "Installer_Studio_musique" in explain_error("No module named torch") and "non reconnue" in explain_error("???")
    assert _audio_path("../x", "musique_a_1.mp3") is None and _audio_path("20260101_000000_abcdef", "../../x.mp3") is None
    r = chat(None, "t", "compose-moi une chanson douce sur la mer")
    assert isinstance(r, dict) and r["action"]["module"] == "studio_musique" and "rien" not in r["reply"][:0], r
    assert dialog_active("t") and "t" in _DIALOG; _DIALOG.pop("t", None)
    assert chat(None, "t", "écris-moi une chanson sur la mer") is None and chat(None, "t", "sépare la voix de cette chanson") is None and chat(None, "t", "bonjour") is None
    assert "introuvable" in explain_error("Error no file named model.safetensors found in directory x") and callable(jobs) and jobs() == []
    assert restructure_lyrics("Couplet 1\nla la\nRefrain\nho ho")["lyrics"] == "[Verse 1]\nla la\n\n[Chorus]\nho ho"
    assert clean_style_reply("techno, dark synth, male vocal")[0] == "techno, dark synth, male vocal" and all(g["style"].count(",") >= 3 for g in GENRES)
    assert "licence" in MODULE and MODULE["licence"]["composants"][0]["commercial"] == "oui"
