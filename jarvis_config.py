# -*- coding: utf-8 -*-
"""Réglages personnels de Jarvis (prénom, ville de la météo) — sans rien d'écrit en dur dans le code.

Le fichier `jarvis_config.json` (à côté de jarvis_chat.py, ou celui désigné par la variable d'environnement JARVIS_CONFIG)
n'est JAMAIS publié : il est dans le .gitignore. Un exemple commenté est fourni : `config.example.json`.

    {"user_name": "Alex",
     "city": {"name": "Lyon", "latitude": 45.764, "longitude": 4.8357, "timezone": "Europe/Paris", "aliases": ["lion"]}}

* user_name : prénom utilisé par Jarvis (vide = « l'utilisateur »).
* data_root : dossier où Jarvis range ses données et moteurs (Navigateur, ImageStudio, AudioSeparation, VoiceTTS). Vide = le dossier « data »
              du projet. Variable d'environnement JARVIS_DATA_ROOT : prioritaire. Exemple : "D:\\Jarvis_data".
* model_dirs : dossiers de modèles d'images (.safetensors) déjà présents sur la machine, lus sur place, jamais copiés (liste).
* search_roots : dossiers où l'assistant Windows cherche des fichiers (liste ; vide = ton dossier utilisateur).
* city      : ville de la météo rapide. `aliases` = écritures que la reconnaissance vocale confond avec le nom de la ville.
* internet  : true / false = Jarvis peut / ne peut pas chercher sur Internet de lui-même (absent ou null : oui). C'est le bouton « Internet » du chat.
* setup_done : false ou absent = les questions du premier démarrage (prénom, Internet, ville) n'ont pas encore été posées ; true = faites ou passées.
              Une installation qui a déjà un prénom ou une ville ne les reçoit pas. Dire « configuration de départ » dans le chat les repose.
* setup_step, setup_filled : avancement des questions en cours (écrits par Jarvis, à ne pas modifier).
Depuis le chat : « ma ville est Lyon » (Jarvis cherche les coordonnées via le service gratuit Open-Meteo, sans clé),
« appelle-moi Alex ». Rien n'est inventé : si la ville n'est pas trouvée, rien n'est enregistré.
Bibliothèque standard uniquement.
"""
import json
import os
import re
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
DEFAULT_LABEL = "l'utilisateur"
SETUP_STEPS = ("name", "internet", "city")          # V8.74 : questions du premier démarrage, dans cet ordre


def path():
    """Chemin du fichier de réglages (relu à chaque appel : les tests et l'utilisateur peuvent le changer)."""
    env = os.environ.get("JARVIS_CONFIG", "").strip()
    return Path(env) if env else ROOT / "jarvis_config.json"


def _clean_name(value, limit=60):
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    text = re.sub(r"[\x00-\x1f<>{}\[\]\\\"]", "", text)
    return text[:limit].strip()


def _clean_path(value):
    text = str(value or "").strip().strip('"')
    return "" if re.search(r"[\x00-\x1f<>|*?]", text) else text[:260]


def _clean_paths(value):
    return [p for p in (_clean_path(x) for x in (value[:30] if isinstance(value, list) else [])) if p]


def data_root():
    """Dossier des données et moteurs de Jarvis : JARVIS_DATA_ROOT, sinon `data_root` du fichier de réglages, sinon <projet>/data."""
    env = os.environ.get("JARVIS_DATA_ROOT", "").strip().strip('"')
    chosen = env or load()["data_root"]
    return Path(os.path.expandvars(os.path.expanduser(chosen))) if chosen else ROOT / "data"


def appliquer_caches():
    """Range les caches de modèles là où l'installateur les a mis : <données>/cache/huggingface et <données>/cache/tts.

    Sans cela, Hugging Face et Coqui cherchent dans le profil de l'utilisateur (disque C:) alors que l'installateur
    les a téléchargés dans le dossier de données (le disque choisi). Un dossier absent, ou une variable déjà réglée
    par l'utilisateur : rien ne change (installations plus anciennes)."""
    try:
        base = data_root() / "cache"
        for variable, sous_dossier in (("HF_HOME", "huggingface"), ("TTS_HOME", "tts")):
            dossier = base / sous_dossier
            if dossier.is_dir() and not os.environ.get(variable):
                os.environ[variable] = str(dossier)
    except Exception:
        pass


def data_dir(name):
    """Sous-dossier de données d'un module (ex. « Navigateur », « VoiceTTS »)."""
    return data_root() / name


def model_dirs():
    """Dossiers de modèles d'images déjà présents sur la machine (JARVIS_MODEL_DIRS, séparés par « ; » sous Windows, + `model_dirs`)."""
    env = [x for x in os.environ.get("JARVIS_MODEL_DIRS", "").split(os.pathsep) if x.strip()]
    return [Path(os.path.expandvars(os.path.expanduser(x))) for x in env + load()["model_dirs"]]


def search_roots():
    """Dossiers où l'assistant Windows cherche des fichiers ; à défaut, le dossier de l'utilisateur."""
    roots = load()["search_roots"]
    return roots or [str(Path.home())]


def load():
    """Réglages courants. Un fichier absent ou abîmé donne les valeurs par défaut (jamais d'exception)."""
    cfg = {"user_name": "", "data_root": "", "model_dirs": [], "search_roots": [],
           "internet": None, "setup_done": None, "setup_step": "", "setup_filled": [],
           "city": {"name": "", "latitude": None, "longitude": None, "timezone": "auto", "aliases": []}}
    try:
        raw = json.loads(path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return cfg
    if not isinstance(raw, dict):
        return cfg
    cfg["user_name"] = _clean_name(raw.get("user_name"))
    cfg["data_root"] = _clean_path(raw.get("data_root"))
    cfg["model_dirs"] = _clean_paths(raw.get("model_dirs"))
    cfg["search_roots"] = _clean_paths(raw.get("search_roots"))
    cfg["internet"] = raw.get("internet") if isinstance(raw.get("internet"), bool) else None
    cfg["setup_done"] = raw.get("setup_done") if isinstance(raw.get("setup_done"), bool) else None
    cfg["setup_step"] = raw.get("setup_step") if raw.get("setup_step") in SETUP_STEPS else ""
    filled = raw.get("setup_filled")
    cfg["setup_filled"] = [x for x in filled if x in SETUP_STEPS] if isinstance(filled, list) else []
    city = raw.get("city")
    if isinstance(city, dict):
        try:
            lat, lon = float(city.get("latitude")), float(city.get("longitude"))
            valid = -90 <= lat <= 90 and -180 <= lon <= 180
        except (TypeError, ValueError):
            lat = lon = None
            valid = False
        name = _clean_name(city.get("name"))
        if name and valid:
            aliases = city.get("aliases") if isinstance(city.get("aliases"), list) else []
            cfg["city"] = {"name": name, "latitude": lat, "longitude": lon,
                           "timezone": _clean_name(city.get("timezone"), 40) or "auto",
                           "aliases": [a for a in (_clean_name(x, 40) for x in aliases[:20]) if a]}
    return cfg


def save(cfg):
    """Écriture atomique (fichier temporaire puis remplacement)."""
    target = path()
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".jarvis_config_", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(cfg, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, target)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def user_name():
    return load()["user_name"]


def user_label(capital=False):
    """Prénom, ou « l'utilisateur » si aucun n'est réglé (capital=True : début de phrase)."""
    label = user_name() or DEFAULT_LABEL
    return label[:1].upper() + label[1:] if capital else label


def city():
    """Ville configurée (dict) ou None."""
    c = load()["city"]
    return c if c.get("name") else None


def set_user_name(name):
    name = _clean_name(name, 40)
    if not name:
        raise ValueError("prénom vide")
    cfg = load()
    cfg["user_name"] = name
    save(cfg)
    return name


def set_city(name, latitude, longitude, timezone="auto", aliases=None):
    name = _clean_name(name)
    if not name:
        raise ValueError("ville vide")
    cfg = load()
    old = cfg["city"] if cfg["city"].get("name", "").lower() == name.lower() else {}
    cfg["city"] = {"name": name, "latitude": float(latitude), "longitude": float(longitude),
                   "timezone": _clean_name(timezone, 40) or "auto",
                   "aliases": list(aliases) if aliases is not None else list(old.get("aliases", []))}
    save(cfg)
    return cfg["city"]


# --------------------------------------------------------------------------------------------- premier démarrage (V8.74)
def internet_allowed():
    """Jarvis peut-il chercher sur Internet DE LUI-MÊME ? Oui tant que l'utilisateur ne l'a pas refusé (réglage absent = oui)."""
    return load()["internet"] is not False


def internet_decided():
    """L'utilisateur a-t-il déjà répondu à la question sur Internet (ou touché au bouton) ?"""
    return load()["internet"] is not None


def set_internet(allowed):
    cfg = load()
    cfg["internet"] = bool(allowed)
    save(cfg)
    return cfg["internet"]


def setup_needed():
    """Faut-il poser les questions du premier démarrage ? Oui tant qu'elles n'ont pas été terminées ou passées (setup_done) ; une installation
    déjà réglée (prénom ou ville connus, setup_done absent) ne les reçoit pas : l'utilisateur n'est jamais interrogé après coup."""
    c = load()
    if c["setup_step"]:
        return True
    if c["setup_done"] is True:
        return False
    if c["setup_done"] is None and (c["user_name"] or c["city"].get("name")):
        return False
    return True


def setup_state():
    c = load()
    return {"step": c["setup_step"], "filled": list(c["setup_filled"]), "done": c["setup_done"]}


def set_setup(step=None, done=None, filled=None):
    """Avancement des questions : step (« » = aucune en cours), done (True : terminées ou passées ; False : à poser), filled (étapes déjà réglées par une phrase complète)."""
    cfg = load()
    if step is not None:
        cfg["setup_step"] = step if step in SETUP_STEPS else ""
    if done is not None:
        cfg["setup_done"] = bool(done)
    if filled is not None:
        cfg["setup_filled"] = [x for x in filled if x in SETUP_STEPS]
    save(cfg)
    return setup_state()


def _fold_name(value):
    import unicodedata
    text = unicodedata.normalize("NFKD", str(value or "").lower())
    return re.sub(r"[^a-z0-9]+", " ", "".join(c for c in text if not unicodedata.combining(c))).strip()


def geocode(query, opener=None, timeout=12, postcode=None):
    """Cherche une ville (Open-Meteo, gratuit, sans clé). Retourne {name, latitude, longitude, timezone, country, admin, postcode, postcode_unverified} ou lève LookupError.
    V8.74.1 : `postcode` (code postal à 5 chiffres, facultatif) départage les communes qui portent le même nom (« Saint-Rémy » : plusieurs dizaines en France).
    Le code est confirmé quand une réponse du service le porte (`postcode` rempli) ; sinon on prend la première réponse et on le dit (`postcode_unverified` rempli).
    Un code postal seul (query = « 79410 ») est accepté : le service sait chercher par code postal."""
    query = _clean_name(query)
    postcode = re.sub(r"\D", "", str(postcode or ""))
    postcode = postcode if len(postcode) == 5 else ""
    code_only = False
    if len(query) < 2 and postcode:
        query, postcode, code_only = postcode, "", True
    if len(query) < 2:
        raise LookupError("nom de ville trop court")

    def fetch(name, count):
        url = GEOCODING_URL + "?" + urllib.parse.urlencode({"name": name, "count": count, "language": "fr", "format": "json"})
        request = urllib.request.Request(url, headers={"User-Agent": "JarvisLocal/1.0"})
        try:
            with (opener or urllib.request.urlopen)(request, timeout=timeout) as response:
                data = json.load(response)
        except Exception as exc:                                  # réseau coupé, service indisponible, réponse illisible
            raise LookupError("service de recherche de villes injoignable (" + exc.__class__.__name__ + ")") from exc
        found = data.get("results") if isinstance(data, dict) else None
        return [r for r in found if isinstance(r, dict) and "latitude" in r and "longitude" in r] if isinstance(found, list) else []

    def has_code(r):
        codes = r.get("postcodes")
        return isinstance(codes, list) and postcode in [re.sub(r"\D", "", str(c)) for c in codes]

    results = fetch(query, 20 if postcode else 1)
    r, verified = (results[0] if results else None), False
    if postcode:
        match = next((x for x in results if has_code(x)), None)
        if match is None:                                         # la commune est peut-être au-delà des 20 premières réponses : on cherche aussi par le code postal
            wanted = _fold_name(query)
            match = next((x for x in fetch(postcode, 20) if has_code(x) and _fold_name(x.get("name")) == wanted), None)
        if match is not None:
            r, verified = match, True
    if r is None:
        raise LookupError("aucune ville trouvée pour « " + query + " »" + (" (code postal " + postcode + ")" if postcode else ""))
    return {"name": _clean_name(r.get("name")) or query, "latitude": float(r["latitude"]), "longitude": float(r["longitude"]),
            "timezone": _clean_name(r.get("timezone"), 40) or "auto", "country": _clean_name(r.get("country"), 40),
            "admin": _clean_name(r.get("admin1"), 40), "postcode": postcode if verified else "",
            "postcode_unverified": postcode if postcode and not verified else "", "code_seul": code_only}


# --------------------------------------------------------------------------------------------- position de l'ordinateur
_WINDOWS_POSITION_SCRIPT = (
    "Add-Type -AssemblyName System.Device; "
    "$w = New-Object System.Device.Location.GeoCoordinateWatcher([System.Device.Location.GeoPositionAccuracy]::Default); "
    "$null = $w.TryStart($false, [TimeSpan]::FromSeconds(8)); "
    "$t = 0; while ($w.Status -ne 'Ready' -and $w.Status -ne 'Disabled' -and $t -lt 100) { Start-Sleep -Milliseconds 100; $t++ }; "
    "if ($w.Status -eq 'Disabled') { 'DISABLED'; exit 0 }; "
    "$l = $w.Position.Location; "
    "if ($l.IsUnknown) { 'UNKNOWN' } else { ('{0};{1}' -f $l.Latitude.ToString([Globalization.CultureInfo]::InvariantCulture), $l.Longitude.ToString([Globalization.CultureInfo]::InvariantCulture)) }")


def parse_windows_position(output):
    """Sortie du script PowerShell -> (latitude, longitude), ou LookupError avec la raison (jamais de valeur inventée)."""
    text = str(output or "").strip().splitlines()[-1].strip() if str(output or "").strip() else ""
    if text == "DISABLED":
        raise LookupError("la localisation est désactivée dans Windows (Paramètres > Confidentialité > Localisation)")
    if text == "UNKNOWN" or not text:
        raise LookupError("Windows n'a pas pu déterminer la position")
    try:
        lat, lon = (float(x) for x in text.split(";"))
    except ValueError:
        raise LookupError("réponse de Windows illisible")
    if not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0):
        raise LookupError("position fournie par Windows incohérente")
    return lat, lon


def windows_position(runner=None, timeout=30):
    """Position de l'ordinateur donnée par Windows (service de localisation), sans service tiers.
    runner(script) -> texte : remplaçable pour les tests. Non testé sur un vrai Windows par l'auteur de ce module."""
    if runner is None:
        if os.name != "nt":
            raise LookupError("la position Windows n'est disponible que sous Windows")
        import subprocess

        def runner(script):
            r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                               capture_output=True, text=True, timeout=timeout, creationflags=0x08000000)
            return r.stdout
    try:
        out = runner(_WINDOWS_POSITION_SCRIPT)
    except LookupError:
        raise
    except Exception as exc:
        raise LookupError("la position Windows n'a pas pu être lue (" + exc.__class__.__name__ + ")") from exc
    return parse_windows_position(out)


IP_SERVICES = ("https://ipwho.is/", "https://ipapi.co/json/")


def ip_position(opener=None, timeout=10):
    """Estimation APPROXIMATIVE de la ville par l'adresse IP (service gratuit : il reçoit l'adresse IP de l'utilisateur).
    Retourne {name, latitude, longitude, timezone, country, admin, source} ou lève LookupError."""
    errors = []
    for url in IP_SERVICES:
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "JarvisLocal/1.0"})
            with (opener or urllib.request.urlopen)(request, timeout=timeout) as response:
                data = json.load(response)
            if not isinstance(data, dict) or data.get("success") is False or data.get("error"):
                raise ValueError("réponse refusée")
            tz = data.get("timezone")
            tz = tz.get("id") if isinstance(tz, dict) else tz
            name = _clean_name(data.get("city"))
            lat, lon = float(data.get("latitude")), float(data.get("longitude"))
            if not name or not (-90 <= lat <= 90 and -180 <= lon <= 180):
                raise ValueError("ville ou coordonnées absentes")
            return {"name": name, "latitude": lat, "longitude": lon, "timezone": _clean_name(tz, 40) or "auto",
                    "country": _clean_name(data.get("country") or data.get("country_name"), 40),
                    "admin": _clean_name(data.get("region"), 40), "source": url.split("/")[2]}
        except Exception as exc:
            errors.append(url.split("/")[2] + " : " + exc.__class__.__name__)
    raise LookupError("aucun service de localisation par adresse IP n'a répondu (" + "; ".join(errors) + ")")


def set_data_root(folder):
    """Enregistre le dossier de données dans jarvis_config.json (les autres réglages sont conservés)."""
    text = _clean_path(folder)
    if not text:
        raise ValueError("dossier invalide")
    cfg = load()
    cfg["data_root"] = text
    save(cfg)
    return text


def _main(argv):
    """Petit outil pour les scripts d'installation :  python jarvis_config.py --show | --data-root <dossier>"""
    if argv[:1] == ["--data-root"] and len(argv) == 2:
        print(set_data_root(argv[1]))
        return 0
    if argv[:1] == ["--show"]:
        print("fichier de réglages :", path())
        print("dossier de données :", data_root())
        print("dossiers de modèles :", [str(x) for x in model_dirs()])
        print("dossiers de recherche :", search_roots())
        return 0
    print(_main.__doc__)
    return 2


if __name__ == "__main__":
    import sys
    sys.exit(_main(sys.argv[1:]))
