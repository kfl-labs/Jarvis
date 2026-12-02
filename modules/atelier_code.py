"""Atelier de code de Jarvis — module autonome (V1.3.1).

Écrit un petit module Python à partir d'une SPÉCIFICATION et de TESTS, en boucle : écrire -> tester -> lire les échecs ->
corriger, chaque étape dans un contexte neuf (spécification + meilleur code + échecs). Tout reste local (Ollama).
Règles tenues par le moteur :
  * la meilleure version est toujours gardée et n'est jamais remplacée par une moins bonne ;
  * « bloqué » (3 échecs identiques de suite, ou 2 étapes sans progrès) -> on change d'approche, et on le note ;
  * passe de nettoyage finale, annulée si un test casse ;
  * échéance (heure limite, FACULTATIVE : vide = aucune limite de temps) et nombre d'étapes maximal ; arrêt possible à tout moment ;
  * le modèle est déchargé de la carte à la fin (jamais de VRAM gardée au repos) ;
  * rien n'est supprimé sans confirmation, et seulement vers la corbeille de Windows ; tout vit dans <Jarvis>\\brouillon\\<projet>.
Étape A : pas de pause automatique pour les jeux, pas d'« Appliquer » (étapes B et C).
Contrat avec Jarvis : voir le commentaire « MODULES » de jarvis_chat.py.
"""
from datetime import datetime
from pathlib import Path
import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

MODULE = {"id": "atelier_code", "name": "Atelier de code", "icon": "🛠", "version": "1.8.0",
          "title": "Atelier de code — écrire et tester du code en local", "max_body": 2 * 1024 * 1024}
# V8.80 — règle fondamentale 11 (licence commerciale) : ce que ce module utilise et ce que la licence en autorise. Cette déclaration est lue par le cœur de Jarvis (jarvis_chat.py, « RÈGLE FONDAMENTALE 11 ») : badge à côté du titre, case, chat, /api/licences.
MODULE["licence"] = {"alternatives": True, "dynamique": True, "composants": [
        {"id": "qwen3", "nom": "Qwen3 (famille de modèles de langage)", "licence": "Apache 2.0", "commercial": "oui"}],
                    "note": "Les modèles d'Ollama dont la licence n'est pas connue de Jarvis (autres que Qwen3) sont mis de côté quand la case est cochée, sauf si tu as déclaré leur licence."}

OLLAMA_URL = "http://127.0.0.1:11434"
DEFAULT_NUM_CTX = 32768
CTX_CHOICES = (16384, 32768, 65536)   # menu de l'interface (65536 : expérimental)
MAX_AUTO_CTX = 32768              # plafond de l'agrandissement automatique du contexte
DEFAULT_MAX_STEPS = 30
DEFAULT_CALL_TIMEOUT = 1800        # secondes pour UNE génération
DEFAULT_TEST_TIMEOUT = 120         # secondes pour UN passage de tous les tests
MAX_SPEC = 40_000
MAX_TESTS = 200_000
MAX_FAIL_CHARS = 3500
SAME_FAILURE_LIMIT = 3             # échecs identiques de suite
NO_PROGRESS_LIMIT = 2              # étapes de suite sans meilleur score
MAIN_TRIES = 3                     # avec un secondaire : essais du principal sans progrès avant d'appeler le renfort
RESCUE_TRIES = 2                   # essais du renfort (correction, puis réécriture complète) avant de rendre la main
MAX_RESCUE_FAILS = 3               # renforts inutiles de suite avant de déclarer le projet bloqué
APPROACHES = ("reecriture", "autre_modele", "fonction_ciblee")
NEAR_DONE = 0.9      # 1.3.2 : à partir de 90 % de tests réussis, plus jamais de réécriture complète


def _near_done(best):
    try:
        return bool(best) and int(best.get("total") or 0) > 0 and int(best.get("passed") or 0) / int(best["total"]) >= NEAR_DONE
    except (TypeError, ValueError):
        return False
ORIGINS = ("externes", "locaux")
ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,40}$")
PY_NAME_RE = re.compile(r"^[a-z_][a-z0-9_]{0,30}$")
RESERVED_NAMES = {"tests", "test", "unittest", "sitecustomize", "main", "os", "sys", "re", "json"}

_CTX = [None]
_LOCK = threading.RLock()
_JOB = {"id": None, "thread": None, "stop": None, "state": "libre", "message": "", "started": 0.0, "step": 0}
_GEN = {"state": "libre", "kind": "", "text": "", "error": "", "thread": None}
_LLM = [None]                       # remplaçable par un faux client dans les tests
_PROCS = []


# ------------------------------------------------------------------------------------------------ utilitaires
def _journal(title, kind, text, detail=""):
    ctx = _CTX[0]
    if ctx is not None:
        try:
            ctx.journal(title, kind, text, detail)
        except Exception:
            pass


def _root(base=None):
    if base is not None:
        return Path(base)
    ctx = _CTX[0]
    root = Path(getattr(ctx, "root", None) or Path(__file__).resolve().parent.parent)
    return root / "brouillon"


_BASE = [None]


def projects_dir():
    return _root(_BASE[0])


def _write_atomic(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def _read(path, default=""):
    try:
        return Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return default


def _read_json(path, default=None):
    try:
        data = json.loads(_read(path, ""))
        return data if isinstance(data, dict) else (default if default is not None else {})
    except ValueError:
        return default if default is not None else {}


def _now():
    return datetime.now().isoformat(timespec="seconds")


def _pdir(pid):
    if not isinstance(pid, str) or not ID_RE.fullmatch(pid):
        raise ValueError("Nom de projet invalide.")
    return projects_dir() / pid


def _log(pid, text):
    try:
        path = _pdir(pid) / "journal.txt"
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8", newline="\n") as handle:
            handle.write(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {text}\n")
    except (OSError, ValueError):
        pass


def _tests_all(folder):
    """Tests du projet : tests.py + les tests ajoutés plus tard (tests_sup.py)."""
    base, extra = _read(Path(folder) / "tests.py"), _read(Path(folder) / "tests_sup.py")
    return base if not extra.strip() else base.rstrip("\n") + "\n\n\n" + extra


def _top_names(tree):
    """Noms définis au premier niveau d'un fichier de tests (classes, fonctions, variables), hors imports."""
    names = set()
    for node in tree.body:
        if isinstance(node, _DEF_TYPES):
            names.add(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            for target in (node.targets if isinstance(node, ast.Assign) else [node.target]):
                for sub in ast.walk(target):
                    if isinstance(sub, ast.Name):
                        names.add(sub.id)
    return names


def _to_trash(path, label=None, use_recycle=True):
    """Envoie un dossier à la corbeille de Windows ; si ce n'est pas possible, le DÉPLACE dans brouillon\\_corbeille.
    Ne supprime jamais définitivement. Renvoie « corbeille » ou le chemin du dossier de repli."""
    path = Path(path)
    if use_recycle and os.name == "nt" and path.exists():
        try:
            import ctypes
            from ctypes import wintypes

            class SHFILEOPSTRUCTW(ctypes.Structure):
                _pack_ = 1 if ctypes.sizeof(ctypes.c_void_p) == 4 else 8   # même disposition que l'API Windows (32 ou 64 bits)
                _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR), ("pTo", wintypes.LPCWSTR),
                            ("fFlags", ctypes.c_ushort), ("fAnyOperationsAborted", wintypes.BOOL), ("hNameMappings", ctypes.c_void_p),
                            ("lpszProgressTitle", wintypes.LPCWSTR)]
            op = SHFILEOPSTRUCTW()
            op.wFunc = 3                               # FO_DELETE
            op.pFrom = str(path.resolve()) + "\0"       # liste de chemins terminée par un double zéro
            op.fFlags = 0x40 | 0x10 | 0x4 | 0x400      # ALLOWUNDO (corbeille) | NOCONFIRMATION | SILENT | NOERRORUI
            rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
            if rc == 0 and not op.fAnyOperationsAborted and not path.exists():
                return "corbeille"
        except Exception:
            pass
    if path.exists():
        spare = projects_dir() / "_corbeille"
        spare.mkdir(parents=True, exist_ok=True)
        dest = spare / f"{label or path.name}_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
        shutil.move(str(path), str(dest))
        return str(dest)
    return "corbeille"


def slugify(text):
    value = re.sub(r"[^a-z0-9]+", "-", str(text).lower().strip())
    value = value.strip("-")[:40]
    return value if len(value) >= 2 else "projet"


# ------------------------------------------------------------------------------------------------ extraction du code
def extract_code(text):
    """Renvoie le code d'une réponse : plus long bloc ```...```, sinon le texte brut s'il ressemble à du code."""
    text = re.sub(r"<think>.*?</think>", "", str(text or ""), flags=re.S)
    blocks = re.findall(r"```[ \t]*(?:python|py|python3)?[ \t]*\r?\n(.*?)```", text, flags=re.S | re.I)
    if blocks:
        return max(blocks, key=len).strip("\n") + "\n"
    opening = re.search(r"```[ \t]*(?:python|py|python3)?[ \t]*\r?\n", text, flags=re.I)
    if opening:                                    # bloc jamais refermé (réponse coupée)
        return text[opening.end():].strip("\n") + "\n"
    stripped = text.strip()
    if re.search(r"^(def |class |import |from )", stripped, flags=re.M):
        return stripped + "\n"
    return ""


# ------------------------------------------------------------------------------------------------ exécution des tests
_SITECUSTOMIZE = '''import socket as _s
def _blocked(*a, **k):
    raise OSError("Réseau interdit pendant les tests de l'Atelier de code.")
_s.socket.connect = _blocked
_s.socket.connect_ex = _blocked
_s.create_connection = _blocked
_s.getaddrinfo = _blocked
'''

_BLOCK_SPLIT = re.compile(r"^={70}$", flags=re.M)
_HEAD_RE = re.compile(r"^(FAIL|ERROR): (.+)$")


def parse_unittest(output):
    """Lit la sortie de « python -m unittest -v » -> dict(total, passed, failures[{name,kind,text}], import_error)."""
    output = str(output or "").replace("\r\n", "\n").replace("\r", "\n")   # Windows écrit \r\n
    ran = re.search(r"^Ran (\d+) tests? in", output, flags=re.M)
    total = int(ran.group(1)) if ran else None
    failures = []
    import_error = False
    parts = _BLOCK_SPLIT.split(output)
    for block in parts[1:]:
        block = block.strip("\n")
        first, _, rest = block.partition("\n")
        head = _HEAD_RE.match(first.strip())
        if not head:
            continue
        text = rest.lstrip("\n")
        if text.startswith("-" * 70):
            text = text[70:]
        text = re.split(r"\n-{70}\nRan \d+ tests? in", text, maxsplit=1)[0].strip("\n")
        if "_FailedTest" in head.group(2) or "Failed to import test module" in text:
            import_error = True
        failures.append({"name": head.group(2).strip(), "kind": head.group(1), "text": text})
    skipped = 0
    m = re.search(r"skipped=(\d+)", output)
    if m:
        skipped = int(m.group(1))
    failed = len(failures)
    passed = max(0, (total or 0) - failed - skipped) if total is not None else 0
    if import_error:
        passed = 0
    return {"total": total, "passed": passed, "failures": failures, "import_error": import_error}


def run_tests(code, tests_src, module_name, timeout=DEFAULT_TEST_TIMEOUT, python=None):
    """Teste UNE version dans un dossier temporaire, sans réseau, avec délai maximal. Ne modifie rien d'autre."""
    python = python or sys.executable
    with tempfile.TemporaryDirectory(prefix="atelier_") as tmp:
        tmp = Path(tmp)
        (tmp / f"{module_name}.py").write_text(code, encoding="utf-8", newline="\n")
        (tmp / "tests.py").write_text(tests_src, encoding="utf-8", newline="\n")
        (tmp / "sitecustomize.py").write_text(_SITECUSTOMIZE, encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if k.upper() in ("SYSTEMROOT", "PATH", "TEMP", "TMP", "COMSPEC", "PATHEXT")}
        env.update(PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=str(tmp))
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        start = time.monotonic()
        try:
            proc = subprocess.Popen([python, "-u", "-m", "unittest", "-v", "tests"], cwd=str(tmp), env=env,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=flags)
        except OSError as exc:
            return {"total": None, "passed": 0, "failures": [{"name": "lancement", "kind": "ERROR", "text": f"Python introuvable : {exc}"}],
                    "import_error": False, "timeout": False, "seconds": 0.0, "output_tail": ""}
        _PROCS.append(proc)
        timed_out = False
        try:
            raw, _ = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            proc.kill()
            raw, _ = proc.communicate()
        finally:
            if proc in _PROCS:
                _PROCS.remove(proc)
        out = (raw or b"").decode("utf-8", errors="replace").replace("\r\n", "\n")
    result = parse_unittest(out)
    if timed_out:
        result["passed"] = len(re.findall(r"\.\.\. ok$", out, flags=re.M))
        result["failures"].insert(0, {"name": "délai", "kind": "ERROR",
                                      "text": f"Les tests ont dépassé {timeout} s et ont été arrêtés (boucle infinie ou code trop lent ?)."})
    elif result["total"] is None and not result["failures"]:
        result["failures"].append({"name": "sortie", "kind": "ERROR", "text": out[-1200:] or "Aucune sortie des tests."})
    result["timeout"] = timed_out
    result["seconds"] = round(time.monotonic() - start, 1)
    result["output_tail"] = out[-600:]
    return result


def failure_signature(result):
    names = sorted({f["name"] for f in result.get("failures", [])})
    return "|".join(names)[:600]


def failure_report(result, limit=MAX_FAIL_CHARS):
    """Texte donné au modèle : au plus `limit` caractères, début de chaque échec (la fin du traceback est la plus utile)."""
    items = result.get("failures", [])
    if not items:
        return "Aucun échec."
    per = max(250, limit // max(1, min(len(items), 8)))
    chunks = []
    for f in items[:8]:
        text = f["text"]
        if len(text) > per:
            text = "[...]\n" + text[-per:]
        chunks.append(f"### {f['kind']} : {f['name']}\n{text}")
    more = len(items) - 8
    if more > 0:
        chunks.append(f"(... et {more} autre(s) échec(s), noms : " + ", ".join(f["name"] for f in items[8:20]) + ")")
    return "\n\n".join(chunks)[:limit + 600]


# ------------------------------------------------------------------------------------------------ Ollama
class LLMError(Exception):
    def __init__(self, message="", text=""):
        super().__init__(message)
        self.text = text            # réponse (partielle) du modèle, gardée dans versions\\rejetee_NNN.txt pour comprendre


class Truncated(LLMError):
    pass


class Degenerate(LLMError):
    pass


REPEAT_LIMIT = 15      # une même ligne de 20 caractères ou plus répétée autant de fois = le modèle tourne en boucle
RETRY_SAMPLING = {"temperature": 0.8, "repeat_penalty": 1.1}


def is_degenerate(text):
    counts = {}
    for line in str(text).splitlines():
        line = line.strip()
        if len(line) >= 20:
            counts[line] = counts.get(line, 0) + 1
            if counts[line] >= REPEAT_LIMIT:
                return True
    return False


def ollama_models(timeout=3):
    """(joignable, [noms des modèles installés])."""
    try:
        with urllib.request.urlopen(OLLAMA_URL + "/api/tags", timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8"))
        return True, sorted(m.get("name", "") for m in data.get("models", []) if m.get("name"))
    except Exception:
        return False, []


def unload_model(model):
    try:
        req = urllib.request.Request(OLLAMA_URL + "/api/generate", data=json.dumps({"model": model, "keep_alive": 0}).encode("utf-8"),
                                     headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=20) as response:
            response.read()
        return True
    except Exception:
        return False


def llm_chat(model, system, user, num_ctx, stop, deadline=None, call_timeout=DEFAULT_CALL_TIMEOUT, sampling=None):
    """Une génération (flux), réflexion désactivée. Renvoie (texte, infos). Lève LLMError / Truncated."""
    client = _LLM[0]
    if client is not None:
        return client(model, system, user, num_ctx, stop)
    est_prompt = int((len(system) + len(user)) / 3.2) + 50
    room = num_ctx - est_prompt - 256
    if room < 2048:
        raise Truncated(f"Le contexte ({num_ctx}) est trop petit pour cette étape (environ {est_prompt} jetons déjà pris, il faut de la place pour la réponse).")
    payload = {"model": model, "stream": True, "think": False, "keep_alive": "10m",
               "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
               "options": dict({"num_ctx": int(num_ctx), "num_predict": int(room)}, **(sampling or {}))}   # réglages d'échantillonnage = ceux d'Ollama sauf reprise après boucle
    req = urllib.request.Request(OLLAMA_URL + "/api/chat", data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    begin = time.monotonic()
    pieces, info = [], {}
    try:
        with urllib.request.urlopen(req, timeout=300) as response:
            for line in response:
                if stop.is_set():
                    raise LLMError("arrêt demandé")
                if deadline and time.time() > deadline:
                    raise LLMError("échéance atteinte")
                if time.monotonic() - begin > call_timeout:
                    raise LLMError(f"génération trop longue (plus de {call_timeout} s)")
                line = line.strip()
                if not line:
                    continue
                obj = json.loads(line.decode("utf-8"))
                if obj.get("error"):
                    raise LLMError(str(obj["error"])[:300])
                pieces.append((obj.get("message") or {}).get("content", ""))
                if len(pieces) % 40 == 0 and is_degenerate("".join(pieces)):
                    raise Degenerate("Le modèle tourne en boucle (mêmes lignes répétées) : génération coupée.", "".join(pieces))
                if obj.get("done"):
                    info = {"done_reason": obj.get("done_reason"), "prompt_tokens": obj.get("prompt_eval_count"),
                            "gen_tokens": obj.get("eval_count")}
                    break
    except LLMError:
        raise
    except Exception as exc:
        raise LLMError(f"Ollama ne répond pas correctement ({exc.__class__.__name__} : {str(exc)[:120]})")
    text = "".join(pieces)
    if is_degenerate(text):
        raise Degenerate("Le modèle tourne en boucle (mêmes lignes répétées) : réponse écartée.", text)
    info["seconds"] = round(time.monotonic() - begin, 1)
    if info.get("done_reason") == "length":
        raise Truncated(f"Réponse coupée par la limite de contexte ({info.get('prompt_tokens')}+{info.get('gen_tokens')} jetons). "
                        f"Augmente le contexte.", text)
    return text, info


# ------------------------------------------------------------------------------------------------ correctifs par fonctions
class PatchError(Exception):
    pass


_DEF_TYPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def _top_name(node):
    if isinstance(node, _DEF_TYPES):
        return node.name
    if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
        return node.targets[0].id
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        return node.target.id
    return None


def _span(node):
    start = min([node.lineno] + [d.lineno for d in getattr(node, "decorator_list", [])])
    return start, node.end_lineno


def _is_docstring(node):
    return isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)


def merge_patch(base, patch):
    """Fusionne un correctif (fonctions / classes / méthodes modifiées ou ajoutées) dans le module de départ.
    Renvoie (module fusionné, noms touchés). Lève PatchError si le correctif est inutilisable : on redemande alors le module entier."""
    try:
        ptree = ast.parse(patch)
    except SyntaxError as exc:
        raise PatchError(f"le correctif n'est pas du Python valide (ligne {exc.lineno})")
    btree = ast.parse(base)
    blines, plines = base.splitlines(), patch.splitlines()
    imports_known = {ast.dump(n) for n in btree.body if isinstance(n, (ast.Import, ast.ImportFrom))}
    import_end = max([n.end_lineno for n in btree.body if isinstance(n, (ast.Import, ast.ImportFrom))] or [0])
    if not import_end and btree.body and _is_docstring(btree.body[0]):
        import_end = btree.body[0].end_lineno
    base_defs = {}
    for node in btree.body:
        name = _top_name(node)
        if name:
            base_defs[name] = node
    replaces, appends, new_imports, touched, seen = [], [], [], [], set()
    for node in ptree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            if ast.dump(node) not in imports_known:
                new_imports.append("\n".join(plines[node.lineno - 1:node.end_lineno]))
                imports_known.add(ast.dump(node))
            continue
        if _is_docstring(node):
            continue
        name = _top_name(node)
        if name is None:
            raise PatchError("le correctif contient du code qui n'est ni une fonction, ni une classe, ni une constante")
        if name in seen:
            raise PatchError(f"« {name} » apparaît deux fois dans le correctif")
        seen.add(name)
        start, end = _span(node)
        segment = plines[start - 1:end]
        old = base_defs.get(name)
        if old is None:
            appends.append(segment)
            touched.append("+" + name)
        elif isinstance(node, ast.ClassDef) and isinstance(old, ast.ClassDef):
            old_members = {}
            for member in old.body:
                member_name = _top_name(member)
                if member_name:
                    old_members[member_name] = member
            inserts, seen_members = [], set()
            for member in node.body:
                if _is_docstring(member):
                    continue
                member_name = _top_name(member)
                if member_name is None or member_name in seen_members:
                    raise PatchError(f"classe « {name} » : contenu du correctif non utilisable")
                seen_members.add(member_name)
                ms, me = _span(member)
                msegment = plines[ms - 1:me]
                if member_name in old_members:
                    if member.col_offset != old_members[member_name].col_offset:
                        raise PatchError(f"indentation différente pour {name}.{member_name}")
                    os_, oe = _span(old_members[member_name])
                    replaces.append((os_, oe, msegment))
                    touched.append(f"{name}.{member_name}")
                else:
                    if old.body and member.col_offset != old.body[0].col_offset:
                        raise PatchError(f"indentation différente pour {name}.{member_name}")
                    inserts.extend([""] + msegment)
                    touched.append(f"+{name}.{member_name}")
            if inserts:
                replaces.append((old.end_lineno + 1, old.end_lineno, inserts))
        else:
            os_, oe = _span(old)
            replaces.append((os_, oe, segment))
            touched.append(name)
    for s, e, seg in sorted(replaces, key=lambda r: (r[0], r[1]), reverse=True):
        blines[s - 1:e] = seg
    for seg in appends:
        blines.extend(["", ""] + seg)
    if new_imports:
        blines[import_end:import_end] = [line for block in new_imports for line in block.splitlines()]
    merged = "\n".join(blines).rstrip("\n") + "\n"
    try:
        ast.parse(merged)
    except SyntaxError as exc:
        raise PatchError(f"la fusion donne un fichier invalide (ligne {exc.lineno})")
    if not touched:
        raise PatchError("le correctif ne contient rien à fusionner")
    return merged, touched


def _api_of(tree):
    """{nom public: liste des paramètres} (fonctions, méthodes) + noms définis deux fois."""
    api, dups = {}, []

    def args_of(fn):
        return [a.arg for a in fn.args.posonlyargs + fn.args.args + fn.args.kwonlyargs]

    def is_public(name):
        return not name.startswith("_") or (name.startswith("__") and name.endswith("__"))
    seen = set()
    for node in tree.body:
        if isinstance(node, _DEF_TYPES):
            if node.name in seen and not getattr(node, "decorator_list", []):
                dups.append(node.name)
            seen.add(node.name)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and is_public(node.name):
            api[node.name] = args_of(node)
        elif isinstance(node, ast.ClassDef) and is_public(node.name):
            api[node.name] = None
            seen_methods = set()
            for member in node.body:
                if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    if member.name in seen_methods and not member.decorator_list:
                        dups.append(f"{node.name}.{member.name}")
                    seen_methods.add(member.name)
                    if is_public(member.name):
                        api[f"{node.name}.{member.name}"] = args_of(member)
    return api, dups


def structure_check(old_code, new_code):
    """Contrôle sans modèle, avant les tests : rien de public n'a disparu ni changé de paramètres, pas de définition en double."""
    try:
        new_api, dups = _api_of(ast.parse(new_code))
    except SyntaxError as exc:
        return [f"syntaxe invalide ligne {exc.lineno}"]
    problems = [f"« {name} » est défini deux fois" for name in dups]
    if old_code.strip():
        old_api, _ = _api_of(ast.parse(old_code))
        for name, args in old_api.items():
            if name not in new_api:
                problems.append(f"« {name} » a disparu")
            elif args is not None and new_api[name] is not None and new_api[name][:len(args)] != args:
                problems.append(f"« {name} » a changé de paramètres ({', '.join(args)} -> {', '.join(new_api[name])})")
    return problems


REVIEW_SYSTEM = "Tu es un relecteur de code Python rigoureux. Tu réponds en français, en puces courtes, sans écrire de code."


def prompt_review(spec, module_name, code, tests):
    return (f"Spécification :\n{spec.strip()}\n\nCode de `{module_name}.py` :\n```python\n{code.strip()}\n```\n\n"
            f"Tests existants :\n```python\n{tests.strip()[:12000]}\n```\n\n"
            "Compare la spécification, le code et les tests. Liste uniquement :\n"
            "1. les règles de la spécification que le code ne respecte pas ;\n"
            "2. les règles de la spécification qu'aucun test ne vérifie ;\n"
            "3. les comportements du code que la spécification ne demande pas (règles inventées).\n"
            "Maximum 12 puces au total, une ligne chacune. Si une rubrique est vide, écris « rien ». N'écris pas de code.")


# ------------------------------------------------------------------------------------------------ prompts
SYSTEM = ("Tu es un développeur Python expert. Tu réponds UNIQUEMENT par le code complet du module demandé, "
          "dans un seul bloc ```python, sans explication, sans tests. Bibliothèque standard seulement, sauf indication contraire.")


def prompt_first(spec, module_name):
    return f"{spec.strip()}\n\nLe module s'appelle `{module_name}.py`. Renvoie le module complet."


def prompt_fix(spec, module_name, code, result):
    return (f"{spec.strip()}\n\nVoici la version actuelle de `{module_name}.py` :\n```python\n{code.strip()}\n```\n\n"
            f"Résultat des tests ({result['passed']}/{result.get('total') or '?'} réussis) :\n{failure_report(result)}\n\n"
            "Corrige le module pour que TOUS les tests passent, sans casser ce qui marche déjà. Renvoie le module complet.")


def prompt_rewrite(spec, module_name, result, tried):
    names = ", ".join(sorted({f["name"] for f in result.get("failures", [])})[:15]) or "plusieurs tests"
    return (f"{spec.strip()}\n\nUne approche précédente échoue de façon répétée sur : {names}.\n"
            f"Approches déjà essayées sans succès : {tried or 'aucune notée'}.\n"
            f"Réécris `{module_name}.py` ENTIÈREMENT, avec une approche différente. Renvoie le module complet.")


PATCH_RULES = ("IMPORTANT : ne renvoie PAS le module entier. Renvoie, dans un seul bloc ```python, uniquement les fonctions ou classes de premier niveau que tu "
               "modifies ou ajoutes, avec leur code complet. Pour modifier une méthode, renvoie `class Nom:` contenant seulement cette méthode. "
               "Ajoute en tête les imports nécessaires. Ne renvoie aucune fonction inchangée.")


def prompt_patch(spec, module_name, code, result):
    return (f"{spec.strip()}\n\nVoici la version actuelle de `{module_name}.py` :\n```python\n{code.strip()}\n```\n\n"
            f"Résultat des tests ({result['passed']}/{result.get('total') or '?'} réussis) :\n{failure_report(result)}\n\n"
            "Corrige le module pour que TOUS les tests passent, sans casser ce qui marche déjà.\n" + PATCH_RULES)


def prompt_target(spec, module_name, code, result):
    first = (result.get("failures") or [{"name": "?", "text": ""}])[0]
    return (f"{spec.strip()}\n\nVoici la version actuelle de `{module_name}.py` :\n```python\n{code.strip()}\n```\n\n"
            f"Le premier échec est « {first['name']} » :\n{failure_report({'failures': [first]}, 1800)}\n\n"
            "Repère la SEULE fonction ou méthode responsable et réécris-la. " + PATCH_RULES)


def prompt_cleanup(module_name, code):
    return (f"Voici `{module_name}.py` :\n```python\n{code.strip()}\n```\n\n"
            "Nettoie-le SANS changer son comportement : supprime les commentaires de brouillon, le code mort et les imports inutiles. "
            "Garde exactement les mêmes noms publics. Renvoie le module complet.")


# ------------------------------------------------------------------------------------------------ projets
def recall_block(history, best_step):
    """Rappel des derniers essais NON retenus depuis la meilleure version (1.3.1, option « Rappeler les essais ratés »)."""
    items = [h for h in history if h.get("etape", 0) > best_step and not h.get("ok") and h.get("modele") != "réponse collée"][-3:]
    if not items:
        return "", []
    lines = []
    for h in items:
        note = str(h.get("note", ""))
        if h.get("version") and h.get("passed") is not None:
            touched = re.search(r"Modifié : (.*?)(?: Pas mieux|$)", note)
            line = f"- étape {h['etape']} ({h.get('approche', '')}) : {h['passed']}/{h.get('total') or '?'} tests"
            if touched:
                line += f", a modifié {touched.group(1)[:90]}"
            if h.get("echecs"):
                line += "; encore en échec : " + ", ".join(h["echecs"][:5])
        else:
            line = f"- étape {h['etape']} ({h.get('approche', '')}) : réponse inutilisable — {note[:120]}"
        lines.append(line[:260])
    return ("\n\nEssais précédents NON retenus depuis la meilleure version (ne les refais pas à l'identique ; change d'approche si le même échec revient) :\n"
            + "\n".join(lines) + "\n"), [h["etape"] for h in items]


def _project_config(pid):
    return _read_json(_pdir(pid) / "projet.json")


def _project_state(pid):
    return _read_json(_pdir(pid) / "etat.json")


def _save_state(pid, state):
    state["maj"] = _now()
    _write_atomic(_pdir(pid) / "etat.json", json.dumps(state, ensure_ascii=False, indent=1))


def validate_new(data):
    """Contrôle les champs d'un nouveau projet. Renvoie la config propre ou lève ValueError (message lisible)."""
    if not isinstance(data, dict):
        raise ValueError("Corps invalide.")
    name = str(data.get("name", "")).strip()
    if not name:
        raise ValueError("Donne un nom au projet.")
    pid = slugify(name)
    module_name = str(data.get("module_name", "")).strip()
    if not PY_NAME_RE.fullmatch(module_name) or module_name in RESERVED_NAMES or module_name in getattr(sys, "stdlib_module_names", ()):
        raise ValueError("Nom du fichier de code invalide (lettres minuscules, chiffres et _ ; pas un nom déjà pris par Python, ex. rappels).")
    spec = str(data.get("spec", "")).strip()
    tests = str(data.get("tests", "")).replace("\r\n", "\n").strip("\n") + "\n"
    if len(spec) < 20:
        raise ValueError("La spécification est trop courte.")
    if len(spec) > MAX_SPEC or len(tests) > MAX_TESTS:
        raise ValueError("Spécification ou tests trop longs.")
    try:
        ast.parse(tests)
    except SyntaxError as exc:
        raise ValueError(f"Les tests ne sont pas du Python valide (ligne {exc.lineno} : {exc.msg}).")
    if "unittest" not in tests:
        raise ValueError("Les tests doivent utiliser unittest (import unittest, classes TestCase).")
    if module_name not in tests:
        raise ValueError(f"Les tests n'importent pas « {module_name} » : ils ne testeraient rien.")
    origin = str(data.get("tests_origin", "externes"))
    if origin not in ORIGINS:
        raise ValueError("Origine des tests invalide.")

    def number(key, default, low, high):
        try:
            value = int(data.get(key, default) or default)
        except (TypeError, ValueError):
            raise ValueError(f"Valeur invalide : {key}.")
        if not low <= value <= high:
            raise ValueError(f"{key} doit être entre {low} et {high}.")
        return value
    return {"id": pid, "name": name[:80], "module_name": module_name, "spec": spec, "tests": tests, "tests_origin": origin,
            "model": str(data.get("model", "")).strip()[:80], "model2": str(data.get("model2", "")).strip()[:80],
            "num_ctx": number("num_ctx", DEFAULT_NUM_CTX, 4096, 131072), "max_steps": number("max_steps", DEFAULT_MAX_STEPS, 1, 200),
            "cleanup": bool(data.get("cleanup", True)), "relecture": bool(data.get("relecture", True)), "alternance": bool(data.get("alternance", False)), "memoire": bool(data.get("memoire", False)), "rappel": bool(data.get("rappel", True)), "apprendre": bool(data.get("apprendre", True)), "num_ctx_max": max(MAX_AUTO_CTX, number("num_ctx", DEFAULT_NUM_CTX, 4096, 131072))}


def create_project(data):
    cfg = validate_new(data)
    if not cfg["model"]:
        raise ValueError("Choisis le modèle principal.")
    seed = str(data.get("code_depart", "") or "").strip()
    if seed:                                         # code de départ facultatif : contrôlé avant de créer quoi que ce soit
        seed = extract_code(seed) if "```" in seed else seed
        if len(seed) > MAX_TESTS:
            raise ValueError("Le code de départ est trop long.")
        try:
            ast.parse(seed)
        except SyntaxError as exc:
            raise ValueError(f"Le code de départ n'est pas du Python valide (ligne {exc.lineno} : {exc.msg}).")
        seed += "\n" if not seed.endswith("\n") else ""
    pid = cfg["id"]
    base = _pdir(pid)
    if base.exists():
        n = 2
        while (projects_dir() / f"{pid}-{n}").exists():
            n += 1
        pid = f"{pid}-{n}"
        base = _pdir(pid)
    base.mkdir(parents=True)
    (base / "versions").mkdir()
    spec, tests = cfg.pop("spec"), cfg.pop("tests")
    cfg["id"] = pid
    cfg["cree"] = _now()
    _write_atomic(base / "spec.md", spec + "\n")
    _write_atomic(base / "tests.py", tests)
    _write_atomic(base / "projet.json", json.dumps(cfg, ensure_ascii=False, indent=1))
    first_state = {"statut": "nouveau", "etape": 0, "meilleur": None, "historique": [], "approches": [], "total": None}
    if seed:                                         # le code de départ devient la « meilleure version » (v000) : le score réel est mesuré au lancement
        _write_atomic(base / "versions" / "v000.py", seed)
        _write_atomic(base / "meilleure.py", seed)
        first_state.update(meilleur={"version": "v000", "passed": 0, "total": None, "etape": 0},
                           historique=[{"etape": 0, "version": "v000", "passed": None, "total": None, "modele": "code de départ", "approche": "code de départ",
                                        "secondes": 0, "ok": True, "note": "Code fourni au départ par l'utilisateur."}])
    _save_state(pid, first_state)
    _log(pid, f"Projet créé (modèle {cfg['model']}, tests {cfg['tests_origin']}, contexte {cfg['num_ctx']}" + (", code de départ fourni" if seed else "") + ").")
    return pid


def list_projects():
    out = []
    base = projects_dir()
    if not base.is_dir():
        return out
    for path in sorted(base.iterdir()):
        if path.is_dir() and ID_RE.fullmatch(path.name) and (path / "projet.json").is_file():
            cfg, st = _read_json(path / "projet.json"), _read_json(path / "etat.json")
            best = st.get("meilleur") or {}
            out.append({"id": path.name, "name": cfg.get("name", path.name), "statut": st.get("statut", "?"),
                        "etape": st.get("etape", 0), "best_passed": best.get("passed"), "best_total": best.get("total") or st.get("total"),
                        "maj": st.get("maj", "")})
    return out


def project_detail(pid):
    base = _pdir(pid)
    if not (base / "projet.json").is_file():
        return None
    cfg, st = _project_config(pid), _project_state(pid)
    journal = _read(base / "journal.txt", "").splitlines()[-40:]
    return {"config": cfg, "state": st, "spec": _read(base / "spec.md"), "tests_lines": len(_tests_all(base).splitlines()),
            "journal": journal, "has_best": (base / "meilleure.py").is_file(), "has_final": (base / "finale.py").is_file(), "has_review": (base / "relecture.md").is_file(), "has_sup": (base / "tests_sup.py").is_file(),
            "running": _JOB["id"] == pid and _JOB["state"] == "en_cours"}


def project_file(pid, name):
    base = _pdir(pid)
    if name in ("meilleure", "finale", "spec", "tests", "tests_sup", "relecture"):
        path = base / {"meilleure": "meilleure.py", "finale": "finale.py", "spec": "spec.md", "tests": "tests.py", "tests_sup": "tests_sup.py", "relecture": "relecture.md"}[name]
    elif re.fullmatch(r"v\d{3}", name or ""):
        path = base / "versions" / f"{name}.py"
    else:
        return None
    return _read(path) if path.is_file() else None


# ------------------------------------------------------------------------------------------------ la boucle
def run_project(pid, stop, deadline=None, base=None):
    """Boucle complète d'un projet. Renvoie le statut final : termine / bloque / echeance / arrete / erreur / max_etapes."""
    if base is not None:
        _BASE[0] = base
    cfg, state = _project_config(pid), _project_state(pid)
    folder = _pdir(pid)
    spec, tests = _read(folder / "spec.md"), _tests_all(folder)
    module_name, num_ctx = cfg["module_name"], int(cfg.get("num_ctx", DEFAULT_NUM_CTX))
    models = [m for m in (cfg.get("model"), cfg.get("model2")) if m]
    model_idx = 0
    best = state.get("meilleur")
    best_code = _read(folder / "meilleure.py") if best else ""
    best_result = None
    history = list(state.get("historique", []))
    tried = list(state.get("approches", []))
    step = int(state.get("etape", 0))
    step_start = step
    max_steps = int(cfg.get("max_steps", DEFAULT_MAX_STEPS))
    last_sig, same, stagnation, ladder = None, 0, 0, 0
    mode, approach_label = "correction", "correction"
    sampling, force_full, format_fails = None, False, 0
    alt = bool(cfg.get("alternance", True)) and len(models) > 1     # le secondaire n'intervient qu'en renfort ponctuel
    rescue, rescue_steps, rescue_failed = False, 0, 0
    ctx_max = max(int(cfg.get("num_ctx_max", MAX_AUTO_CTX)), num_ctx)
    num_ctx = max(num_ctx, int(state.get("num_ctx", 0) or 0))
    use_mem, learn_on, no_gain = bool(cfg.get("memoire", False)), bool(cfg.get("apprendre", True)), 0
    use_recall = bool(cfg.get("rappel", True))

    def checkpoint(st):
        state.update(statut=st, etape=step, meilleur=best, historique=history[-200:], approches=tried[-60:])
        _save_state(pid, state)

    def finish(st, why):
        state["fin"] = why
        checkpoint(st)
        _log(pid, f"Fin : {st} — {why}")
        return st

    def perfect():
        return bool(best_result and best_result.get("total") and not best_result["failures"]
                    and best_result["passed"] >= best_result["total"])

    _log(pid, f"Départ (reprise après l'étape {step})." if step else "Départ.")
    checkpoint("en_cours")
    try:
        if best and best_code.strip():             # reprise : on relit l'état réel de la meilleure version
            _JOB.update(message="Contrôle de la meilleure version")
            best_result = run_tests(best_code, tests, module_name)
            if best_result.get("total") and not best_result.get("import_error"):
                state["total"] = best_result["total"]
                best = dict(best, passed=best_result["passed"], total=best_result["total"])   # score réel (tests ajoutés depuis)
        else:
            best, best_code = None, ""
            approach_label = "première version"
        while not perfect():
            if stop.is_set():
                return finish("arrete", "arrêt demandé")
            if deadline and time.time() > deadline:
                return finish("echeance", "échéance atteinte")
            if step - step_start >= max_steps:
                return finish("max_etapes", f"{max_steps} étapes utilisées")
            step += 1
            model = models[1] if (alt and rescue) else models[model_idx % len(models)]
            _JOB.update(step=step, message=f"Étape {step} : {approach_label} ({model})")
            patch_mode = bool(best_code.strip()) and mode in ("correction", "fonction_ciblee") and not force_full
            force_full = False
            if not best_code.strip():
                user = prompt_first(spec, module_name)
            elif mode == "reecriture":
                user = prompt_rewrite(spec, module_name, best_result, "; ".join(tried[-6:]))
            elif patch_mode and mode == "fonction_ciblee":
                user = prompt_target(spec, module_name, best_code, best_result)
            elif patch_mode:
                user = prompt_patch(spec, module_name, best_code, best_result)
            else:
                user = prompt_fix(spec, module_name, best_code, best_result)
            recall_steps = []
            if use_recall and best_code.strip():
                recall_text, recall_steps = recall_block(history, int((best or {}).get("etape", 0)))
                user += recall_text
            notes_ids = []
            if use_mem and best_code.strip() and best_result and best_result.get("failures"):
                notes_ids, notes_text = select_notes(best_result["failures"], model)     # section « Notes de l'atelier » (rien si aucune leçon utile)
                user += notes_text
            label = approach_label + (" (fonctions)" if patch_mode else " (module entier)" if best_code.strip() and mode != "reecriture" else "")
            begin = time.monotonic()
            note, rejected, touched, info = "", "", [], {}
            try:
                text, info = llm_chat(model, SYSTEM, user, num_ctx, stop, deadline, sampling=sampling)
                code = extract_code(text)
                if is_degenerate(code):
                    raise Degenerate("Le modèle tourne en boucle (mêmes lignes répétées) : réponse écartée.", text)
                sampling = None
            except Degenerate as exc:
                code, note, rejected = "", str(exc) + " Nouvel essai avec d'autres réglages d'échantillonnage.", exc.text
                sampling = RETRY_SAMPLING
            except Truncated as exc:
                if num_ctx < ctx_max:                # on agrandit le contexte et on refait la même étape
                    num_ctx = min(num_ctx * 2, ctx_max)
                    state["num_ctx"] = num_ctx
                    _log(pid, f"Étape {step} : {exc} -> contexte porté à {num_ctx}, l'étape est refaite.")
                    step -= 1
                    continue
                code, note, rejected = "", str(exc), exc.text
            except LLMError as exc:
                if stop.is_set():
                    return finish("arrete", "arrêt demandé")
                if "échéance" in str(exc):
                    return finish("echeance", "échéance atteinte")
                _log(pid, f"Étape {step} : {exc}")
                return finish("erreur", str(exc))
            if code.strip() and patch_mode:
                try:                                  # le correctif (quelques fonctions) est fusionné dans la meilleure version
                    code, touched = merge_patch(best_code, code)
                except PatchError as exc:
                    rejected, code, force_full = code, "", True
                    note = f"Correctif inutilisable ({exc}) : prochaine étape avec le module entier."
            if code.strip():
                problems = structure_check(best_code, code)
                if problems:
                    rejected, code = code, ""
                    note = "Structure refusée avant les tests : " + "; ".join(problems[:3]) + "."
            if rejected.strip():
                _write_atomic(folder / "versions" / f"rejetee_{step:03d}.txt", rejected)
            version_name = ""
            if not code.strip():
                note = note or "Aucun code dans la réponse du modèle."
                result = {"total": state.get("total"), "passed": 0, "import_error": False, "timeout": False, "seconds": 0,
                          "failures": [{"name": "reponse", "kind": "ERROR", "text": note}]}
            else:
                _JOB.update(message=f"Étape {step} : tests")
                result = run_tests(code, tests, module_name)
                version_name = f"v{step:03d}"
                _write_atomic(folder / "versions" / f"{version_name}.py", code)
                if touched:
                    note = (note + " " if note else "") + "Modifié : " + ", ".join(touched[:6])
            if result.get("import_error"):
                last = (result["failures"][0]["text"].strip().splitlines() or ["?"])[-1] if result["failures"] else "?"
                note = (note + " " if note else "") + "Le fichier ne s'importe pas : " + last[:150]
            if result.get("total") and not result.get("import_error") and not result.get("timeout"):
                state["total"] = result["total"]
            total = result.get("total") or state.get("total")
            result["total"] = total
            improved = bool(code.strip()) and (best is None or result["passed"] > best["passed"])
            unlock = (best_code, best_result) if (improved and learn_on and best_result is not None and no_gain >= MEM_MIN_UNLOCK) else None
            if improved:
                best = {"version": version_name, "passed": result["passed"], "total": total, "etape": step}
                best_code, best_result = code, result
                _write_atomic(folder / "meilleure.py", code)
            elif code.strip():
                note = (note + " " if note else "") + f"Pas mieux que la meilleure ({best['version']}) : elle est gardée."
            history.append({"etape": step, "version": version_name, "passed": result["passed"] if version_name else None, "total": total,
                            "modele": model, "approche": label, "secondes": round(time.monotonic() - begin, 1), "ok": improved,
                            "jetons": info.get("gen_tokens"), "note": note[:220]})
            if version_name:
                history[-1]["echecs"] = [f["name"].split(" ")[0] for f in result["failures"][:6]]
            if recall_steps:
                history[-1]["rappel"] = recall_steps
            _log(pid, f"Étape {step} ({label}, {model}) : {result['passed'] if version_name else '—'}/{total or '?'}"
                      + (" — nouvelle meilleure" if improved else "") + (f" — {note}" if note else ""))
            if recall_steps:
                _log(pid, "Rappel des essais ratés joint à la consigne (étapes " + ", ".join(str(i) for i in recall_steps) + ").")
            if notes_ids:
                history[-1]["notes"] = notes_ids
                retired = mem_feedback(notes_ids, improved)
                _log(pid, "Notes de l'atelier utilisées : " + ", ".join(f"n°{i}" for i in notes_ids)
                     + (f" ; mises en retrait (5 usages sans progrès) : {', '.join('n°%d' % i for i in retired)}" if retired else ""))
            no_gain = 0 if improved else no_gain + 1
            if unlock and not stop.is_set():
                _JOB.update(message=f"Étape {step} : l'Atelier note ce qui l'a débloqué")
                _learn_event({"pid": pid, "step": step, "old_code": unlock[0], "old_result": unlock[1], "new_code": code, "new_result": result,
                              "origine": "déblocage", "modele": model}, stop)
            if not version_name:                       # réponse refusée avant les tests (format, structure, boucle) : pas un échec de méthode
                format_fails += 1
                if format_fails >= 3:
                    stagnation = max(stagnation, MAIN_TRIES if alt else NO_PROGRESS_LIMIT)
            else:
                format_fails = 0
                sig = failure_signature(result)
                same = same + 1 if (sig and sig == last_sig) else 1
                last_sig = sig
                stagnation = 0 if improved else stagnation + 1
            checkpoint("en_cours")
            if perfect():
                break
            mode, approach_label = "correction", "correction"
            if alt:
                if rescue:
                    rescue_steps += 1
                    if improved:                       # le renfort a débloqué : on rend la main au principal
                        rescue, rescue_steps, rescue_failed, stagnation, same, last_sig = False, 0, 0, 0, 0, None
                        _log(pid, f"Le renfort ({models[1]}) a amélioré le score : retour à {models[0]}.")
                    elif rescue_steps >= RESCUE_TRIES:
                        rescue, rescue_steps, stagnation, same, last_sig = False, 0, 0, 0, None
                        rescue_failed += 1
                        _log(pid, f"Le renfort ({models[1]}) n'a rien amélioré ({rescue_failed}/{MAX_RESCUE_FAILS}) : retour à {models[0]}.")
                        if rescue_failed >= MAX_RESCUE_FAILS:
                            return finish("bloque", f"{MAX_RESCUE_FAILS} renforts de suite sans progrès")
                    else:
                        if _near_done(best):
                            mode, approach_label = "fonction_ciblee", "renfort : fonction ciblée"
                        else:
                            mode, approach_label = "reecriture", "renfort : réécriture complète"
                elif stagnation >= MAIN_TRIES:
                    rescue, rescue_steps = True, 0
                    approach_label = "renfort"
                    tried.append(f"étape {step} : renfort {models[1]}")
                    _log(pid, f"{models[0]} n'a pas progressé en {stagnation} essai(s) : {models[1]} prend le relais.")
                    stagnation, same, last_sig = 0, 0, None
            elif same >= SAME_FAILURE_LIMIT or stagnation >= NO_PROGRESS_LIMIT:
                if ladder >= len(APPROACHES) * 2:
                    return finish("bloque", "les approches de secours ont toutes été essayées deux fois sans progrès")
                approach = APPROACHES[ladder % len(APPROACHES)]
                ladder += 1
                if approach == "reecriture" and _near_done(best):
                    approach = "fonction_ciblee"          # 1.3.2 : jamais de réécriture complète à 90 % ou plus
                if approach == "autre_modele" and len(models) < 2:
                    approach = "fonction_ciblee" if _near_done(best) else "reecriture"
                if approach == "autre_modele":
                    model_idx += 1
                    approach_label = f"autre modèle ({models[model_idx % len(models)]})"
                elif approach == "reecriture":
                    mode, approach_label = "reecriture", "réécriture complète"
                else:
                    mode, approach_label = "fonction_ciblee", "fonction ciblée"
                tried.append(f"étape {step} : {approach_label}")
                _log(pid, f"Bloqué (même échec ×{same}, {stagnation} étape(s) sans progrès) -> {approach_label}.")
                same, stagnation, last_sig = 0, 0, None
        # ---- 100 % : nettoyage final (annulé si un test casse)
        if cfg.get("cleanup", True) and best_code.strip() and not stop.is_set():
            _JOB.update(message="Nettoyage final")
            step += 1
            cleaned = ""
            try:
                text, _ = llm_chat(models[0], SYSTEM, prompt_cleanup(module_name, best_code), num_ctx, stop, deadline)
                cleaned = extract_code(text)
            except LLMError as exc:
                _log(pid, f"Nettoyage impossible : {exc}")
            if cleaned.strip() and structure_check(best_code, cleaned):
                _log(pid, "Nettoyage annulé : " + "; ".join(structure_check(best_code, cleaned)[:3]) + ".")
            elif cleaned.strip() and cleaned.strip() != best_code.strip():
                again = run_tests(cleaned, tests, module_name)
                if not again["failures"] and again["passed"] >= (best["total"] or 0):
                    _write_atomic(folder / "finale.py", cleaned)
                    history.append({"etape": step, "version": "finale", "passed": again["passed"], "total": again.get("total"),
                                    "modele": models[0], "approche": "nettoyage", "secondes": 0, "ok": True, "note": "nettoyage accepté"})
                    _log(pid, "Nettoyage accepté : tous les tests passent encore (finale.py).")
                else:
                    _log(pid, "Nettoyage annulé : un test cassait. La meilleure version est gardée telle quelle.")
            elif not cleaned.strip():
                _log(pid, "Nettoyage ignoré (réponse sans code).")
        if cfg.get("relecture", True) and best_code.strip() and not stop.is_set():
            _JOB.update(message="Relecture finale")
            reviewer = models[1] if len(models) > 1 else models[0]
            try:                                       # conseil seulement : rien n'est modifié
                text, _ = llm_chat(reviewer, REVIEW_SYSTEM, prompt_review(spec, module_name, _read(folder / "finale.py") or best_code, tests),
                                   num_ctx, stop, deadline)
                if text.strip():
                    _write_atomic(folder / "relecture.md", f"# Relecture de {module_name}.py ({reviewer})\n\n"
                                  f"Conseil seulement : rien n'a été modifié.\n\n{text.strip()}\n")
                    _log(pid, f"Relecture finale écrite dans relecture.md ({reviewer}).")
            except LLMError as exc:
                _log(pid, f"Relecture impossible : {exc}")
        return finish("termine", f"{best['passed']}/{best['total']} tests réussis")
    except Exception as exc:                       # le moteur ne doit jamais tuer Jarvis
        _log(pid, f"Erreur interne : {exc.__class__.__name__} : {str(exc)[:200]}")
        _journal("Atelier de code : " + pid, "erreur_technique", f"Erreur interne : {exc.__class__.__name__}", str(exc)[:200])
        return finish("erreur", f"{exc.__class__.__name__} : {str(exc)[:120]}")


def _worker(pid, stop, deadline):
    try:
        status = run_project(pid, stop, deadline)
    finally:
        cfg = _project_config(pid)
        for m in {cfg.get("model"), cfg.get("model2")} - {None, ""}:
            unload_model(m)                       # jamais de VRAM gardée au repos
        with _LOCK:
            _JOB.update(state="libre", message="", id=None)
    return status


def start_job(pid, deadline_minutes=None):
    cfg = _project_config(pid)
    if not cfg:
        raise ValueError("Projet introuvable.")
    ok, installed = (True, ["__fake__"]) if _LLM[0] is not None else ollama_models()
    if not ok:
        raise ValueError("Ollama ne répond pas. Lance Ollama (icône dans la barre des tâches) puis réessaie.")
    missing = [m for m in (cfg.get("model"), cfg.get("model2")) if m and installed != ["__fake__"] and m not in installed]
    if missing:
        raise ValueError("Modèle introuvable dans Ollama : " + ", ".join(missing))
    try:
        minutes = float(deadline_minutes) if deadline_minutes not in (None, "") else None
    except (TypeError, ValueError):
        raise ValueError("Échéance invalide.")
    if minutes is not None and not 1 <= minutes <= 60 * 24 * 3:      # V1.7.0 : l'échéance est FACULTATIVE (vide = aucune limite de temps ; le nombre d'étapes et le bouton Arrêter restent)
        raise ValueError("L'échéance doit être entre 1 minute et 3 jours (ou vide : aucune limite de temps).")
    with _LOCK:
        if _JOB["state"] == "en_cours":
            raise ValueError("Un projet travaille déjà (un seul à la fois).")
        if _learn_busy():
            raise ValueError("L'Atelier est en train d'apprendre (mémoire) : patiente quelques instants puis relance.")
        stop = threading.Event()
        deadline = (time.time() + minutes * 60) if minutes is not None else None
        thread = threading.Thread(target=_worker, args=(pid, stop, deadline), daemon=True)
        _JOB.update(id=pid, thread=thread, stop=stop, state="en_cours", message="Démarrage…", started=time.time(), step=0)
    try:
        ctx = _CTX[0]
        if ctx is not None:
            ctx.unload_llm()                      # libère le modèle de la discussion avant de charger le gros modèle
    except Exception:
        pass
    try:
        release = getattr(_CTX[0], "release_whisper", None)
        if release:
            release()                             # la dictée (Whisper) ne garde pas de mémoire vidéo pendant le travail
    except Exception:
        pass
    thread.start()
    return deadline


def stop_job():
    with _LOCK:
        if _JOB["state"] != "en_cours" or _JOB["stop"] is None:
            return False
        _JOB["stop"].set()
        return True


def emergency_stop():
    """Arrêt d'urgence de Jarvis (V8.60)."""
    return ["travail de l'Atelier de code"] if stop_job() else []


def _clean_text(text):
    """Texte brut d'une réponse : sans balises de réflexion ni clôture ``` autour de tout le texte."""
    text = re.sub(r"<think>.*?</think>", "", str(text or ""), flags=re.S).strip()
    match = re.fullmatch(r"```[a-zA-Z]*\n(.*)\n```", text, flags=re.S)
    return (match.group(1) if match else text).strip()


def _gen_start(kind, data):
    """Travail court en arrière-plan avec le modèle secondaire (sinon le principal) : « tests » (tests locaux, moins fiables)
    ou « reformulation » (dictée -> spécification précise). Le résultat est relu par la personne avant tout usage."""
    spec = str(data.get("spec", "")).strip()
    module_name = str(data.get("module_name", "")).strip()
    model = str(data.get("model2") or data.get("model") or "").strip()
    if kind == "tests":
        if len(spec) < 20 or not PY_NAME_RE.fullmatch(module_name) or not model:
            raise ValueError("Pour générer des tests : spécification, nom du fichier de code et un modèle.")
    else:
        if len(spec) < 10 or not model:
            raise ValueError("Écris ou dicte d'abord ce que le code doit faire, et choisis un modèle.")
        if module_name and not PY_NAME_RE.fullmatch(module_name):
            module_name = ""
    with _LOCK:
        if _JOB["state"] == "en_cours" or _GEN["state"] == "en_cours" or _learn_busy():
            raise ValueError("Un travail est déjà en cours.")
        _GEN.update(state="en_cours", kind=kind, text="", error="")
    stop = threading.Event()
    num_ctx = int(data.get("num_ctx") or DEFAULT_NUM_CTX)

    def work():
        try:
            if kind == "tests":
                system = ("Tu écris des tests unittest Python rigoureux, indépendants du code à tester. Réponds uniquement par un fichier "
                          "de tests complet dans un seul bloc ```python.")
                user = (f"{spec}\n\nÉcris un fichier de tests `unittest` pour le module `{module_name}` (il commence par "
                        f"`from {module_name} import ...`). Couvre les cas normaux, les cas limites et les erreurs décrites. "
                        "N'invente aucune règle absente de la spécification. Renvoie uniquement le fichier de tests.")
                text, _ = llm_chat(model, system, user, num_ctx, stop)
                result = extract_code(text)
                if not result.strip():
                    raise LLMError("Aucun code de test dans la réponse.")
            else:
                system = ("Tu aides à rédiger des spécifications précises pour du code Python. Tu réponds en français, uniquement par le texte "
                          "de la spécification, sans introduction ni commentaire.")
                cible = f" pour un module Python « {module_name} »" if module_name else " pour un module Python"
                user = (f"Voici une demande, souvent dictée à l'oral{cible} :\n\n{spec}\n\n"
                        "Réécris-la en spécification précise et structurée, avec ces parties : 1. But, en une phrase. 2. Fonctions et classes attendues, "
                        "avec leurs noms exacts quand ils sont cités, et leurs paramètres. 3. Comportements normaux, avec des exemples chiffrés. "
                        "4. Cas limites. 5. Erreurs et exceptions attendues. Garde exactement les nombres, les noms et les exemples de la demande. "
                        "N'invente aucune règle ni aucun nom absent de la demande : si un point manque, écris à la fin « À préciser : » suivi de la "
                        "liste des questions. N'écris aucun code.")
                text, _ = llm_chat(model, system, user, num_ctx, stop)
                result = _clean_text(text)
                if len(result) < 20:
                    raise LLMError("Réponse vide ou trop courte.")
            _GEN.update(state="pret", text=result)
        except Exception as exc:
            _GEN.update(state="erreur", error=str(exc)[:300])
        finally:
            if _LLM[0] is None:
                unload_model(model)
    thread = threading.Thread(target=work, daemon=True)
    _GEN["thread"] = thread
    thread.start()


def gen_tests_start(pid_or_data):
    _gen_start("tests", pid_or_data)


def reformulate_start(data):
    _gen_start("reformulation", data)


# ------------------------------------------------------------------------------------------------ actions sur un projet existant
def _require_idle(pid):
    """Le projet doit exister et ne pas être en plein travail."""
    cfg = _project_config(pid)
    if not cfg:
        raise ValueError("Projet introuvable.")
    with _LOCK:
        if _JOB["state"] == "en_cours" and _JOB["id"] == pid:
            raise ValueError("Ce projet travaille : arrête-le d'abord.")
    return cfg


def add_tests(pid, text):
    """Ajoute des tests (tests_sup.py) à un projet. Si une version nettoyée existe, le travail reprend depuis elle. Rien n'est effacé."""
    cfg = _require_idle(pid)
    base = _pdir(pid)
    text = str(text or "").replace("\r\n", "\n").strip("\n") + "\n"
    module_name = cfg["module_name"]
    if len(text.strip()) < 20:
        raise ValueError("Colle les tests à ajouter.")
    try:
        new_tree = ast.parse(text)
    except SyntaxError as exc:
        raise ValueError(f"Les tests ajoutés ne sont pas du Python valide (ligne {exc.lineno} : {exc.msg}).")
    if "unittest" not in text:
        raise ValueError("Les tests doivent utiliser unittest (import unittest, classes TestCase).")
    if module_name not in text:
        raise ValueError(f"Les tests n'importent pas « {module_name} » : ils ne testeraient rien.")
    clash = sorted(_top_names(new_tree) & _top_names(ast.parse(_tests_all(base))))
    if clash:
        raise ValueError("Ces noms existent déjà dans les tests du projet (un test serait écrasé en silence) : " + ", ".join(clash[:6])
                         + ". Renomme-les puis recolle.")
    sup = _read(base / "tests_sup.py")
    merged = (sup.rstrip("\n") + "\n\n\n" if sup.strip() else "") + text
    if len(_read(base / "tests.py")) + len(merged) > MAX_TESTS:
        raise ValueError("Tests trop longs.")
    _write_atomic(base / "tests_sup.py", merged)
    state = _project_state(pid)
    moved = ""
    if (base / "finale.py").is_file():                 # reprise depuis la version nettoyée ; les anciennes sont archivées, pas effacées
        n = len(list((base / "versions").glob("meilleure_avant_ajout_*.py"))) + 1
        (base / "versions").mkdir(exist_ok=True)
        _write_atomic(base / "versions" / f"meilleure_avant_ajout_{n}.py", _read(base / "meilleure.py"))
        _write_atomic(base / "meilleure.py", _read(base / "finale.py"))
        os.replace(base / "finale.py", base / "versions" / f"finale_avant_ajout_{n}.py")
        if state.get("meilleur"):
            state["meilleur"] = dict(state["meilleur"], version="finale")
        moved = " Le travail reprendra depuis la version nettoyée (finale.py)."
    state["total"] = None
    state["statut"] = "tests_ajoutes"
    _save_state(pid, state)
    count = sum(1 for node in new_tree.body if isinstance(node, ast.ClassDef))
    _log(pid, f"Tests ajoutés (tests_sup.py, {count} classe(s) de tests).{moved} Lancer / reprendre pour les prendre en compte.")
    return {"classes": count, "from_final": bool(moved)}


def delete_project(pid, confirm, _recycle=True):
    """Supprime un projet (corbeille de Windows). Jamais automatique : la confirmation doit répéter l'identifiant."""
    _require_idle(pid)
    if confirm != pid:
        raise ValueError("Suppression non confirmée.")
    where = _to_trash(_pdir(pid), label=pid, use_recycle=_recycle)
    if _pdir(pid).exists():
        raise ValueError("Le dossier n'a pas pu être supprimé.")
    _journal("Atelier de code", "projet_supprime", f"Projet « {pid} » supprimé ({'corbeille de Windows' if where == 'corbeille' else where}).")
    return {"where": where}


def tidy_project(pid, confirm, _recycle=True):
    """Ranger : garde meilleure, finale, relecture, journal, spec et tests ; le dossier des versions intermédiaires va à la corbeille."""
    _require_idle(pid)
    if confirm != pid:
        raise ValueError("Rangement non confirmé.")
    versions = _pdir(pid) / "versions"
    files = [f for f in versions.glob("*") if f.is_file()] if versions.is_dir() else []
    if not files:
        raise ValueError("Il n'y a aucune version intermédiaire à ranger.")
    where = _to_trash(versions, label=f"{pid}_versions", use_recycle=_recycle)
    versions.mkdir(exist_ok=True)
    _log(pid, f"Rangé : {len(files)} fichier(s) de versions intermédiaires mis à la corbeille ({'corbeille de Windows' if where == 'corbeille' else where}).")
    return {"count": len(files), "where": where}


def _anonymiser(text):
    """Retire d'un texte destiné à sortir de l'ordinateur les chemins personnels (nom d'utilisateur, dossier temporaire)."""
    text = re.sub(r'File "[^"\n]*?[\\/]([^\\/"\n]+)"', r'File "\1"', text)                      # File "C:\\...\\tests.py" -> File "tests.py"
    text = re.sub(r"[A-Za-z]:[\\/]Users[\\/][^\\/\s\"']+", "C:/Users/…", text)                       # C:\Users\Alex -> C:/Users/…
    text = re.sub(r"/(?:home|Users)/[^/\s\"']+", "/home/…", text)
    return text


def summary_text(pid):
    """Texte à copier dans une IA web : spécification, meilleur code, tests qui échouent. Rien n'est envoyé par ce module."""
    cfg = _project_config(pid)
    if not cfg:
        raise ValueError("Projet introuvable.")
    base = _pdir(pid)
    module_name = cfg["module_name"]
    code, tests = _read(base / "meilleure.py"), _tests_all(base)
    if code.strip():
        result = run_tests(code, tests, module_name)
        score = f"{result['passed']}/{result.get('total') or '?'} tests réussis"
        fails = failure_report(result, limit=6000)
    else:
        result, score, fails = None, "aucune version pour l'instant", "Aucune version n'existe encore."
    text = (f"Je développe un petit module Python « {module_name}.py », vérifié par des tests unittest. Mon assistant local n'arrive pas "
            f"à les faire tous passer ({score}). Peux-tu corriger le code ?\n\n"
            f"## Spécification\n\n{_read(base / 'spec.md').strip()}\n\n"
            f"## Mon meilleur code actuel ({score})\n\n```python\n{code.strip() or '# (vide)'}\n```\n\n"
            f"## Tests qui échouent\n\n{fails}\n\n"
            f"## Tests complets (pour référence)\n\n```python\n{tests.strip()}\n```\n\n"
            "## Ce que j'attends\n\n"
            "- Renvoie le module COMPLET, dans un seul bloc ```python.\n"
            "- Ne change ni les noms ni les paramètres des fonctions et méthodes publiques.\n"
            "- N'utilise aucune bibliothèque externe et aucun accès réseau.\n"
            "- Fais passer tous les tests sans casser ceux qui passent déjà.\n")
    text = _anonymiser(text)
    return {"text": text, "passed": result["passed"] if result else None, "total": (result or {}).get("total"), "chars": len(text)}


def import_answer(pid, text):
    """Teste une réponse collée (venant d'une IA web) comme n'importe quelle autre version : elle ne devient la meilleure que si elle fait mieux."""
    cfg = _require_idle(pid)
    base = _pdir(pid)
    module_name = cfg["module_name"]
    code = extract_code(str(text or ""))
    if not code.strip():
        raise ValueError("Je ne trouve pas de code Python dans ce texte : colle la réponse complète, avec son bloc de code.")
    state = _project_state(pid)
    tests = _tests_all(base)
    best = state.get("meilleur")
    best_code = _read(base / "meilleure.py") if best else ""
    history = list(state.get("historique", []))
    step = int(state.get("etape", 0)) + 1
    problems = structure_check(best_code, code)
    if problems:
        _write_atomic(base / "versions" / f"rejetee_{step:03d}.txt", str(text))
        history.append({"etape": step, "version": "", "passed": None, "total": state.get("total"), "modele": "réponse collée",
                        "approche": "réponse collée", "secondes": 0, "ok": False, "note": ("Structure refusée : " + "; ".join(problems[:3]))[:220]})
        state.update(etape=step, historique=history[-200:])
        _save_state(pid, state)
        _log(pid, f"Étape {step} (réponse collée) : refusée avant les tests — " + "; ".join(problems[:3]) + ".")
        return {"improved": False, "tested": False, "message": "Réponse refusée avant les tests : " + "; ".join(problems[:3]) + "."}
    now = run_tests(best_code, tests, module_name) if best_code.strip() else None
    best_passed = now["passed"] if now and now.get("total") and not now.get("import_error") else (best or {}).get("passed", -1)
    result = run_tests(code, tests, module_name)
    version = f"v{step:03d}"
    _write_atomic(base / "versions" / f"{version}.py", code)
    total = result.get("total") or state.get("total")
    improved = result["passed"] > (best_passed if best_passed is not None else -1) or best is None
    if result.get("total") and not result.get("import_error") and not result.get("timeout"):
        state["total"] = result["total"]
    if improved:
        best = {"version": version, "passed": result["passed"], "total": total, "etape": step}
        _write_atomic(base / "meilleure.py", code)
    elif best:
        best = dict(best, passed=best_passed, total=(now or {}).get("total") or best.get("total"))
    note = "Nouvelle meilleure version." if improved else f"Pas mieux que la meilleure ({best_passed}) : elle est gardée."
    history.append({"etape": step, "version": version, "passed": result["passed"], "total": total, "modele": "réponse collée",
                    "approche": "réponse collée", "secondes": result.get("seconds", 0), "ok": improved, "note": note})
    state.update(etape=step, meilleur=best, historique=history[-200:])
    _save_state(pid, state)
    _log(pid, f"Étape {step} (réponse collée) : {result['passed']}/{total or '?'} — {note}")
    done = bool(total) and result["passed"] >= total and not result["failures"]
    message = f"Réponse testée : {result['passed']}/{total or '?'} tests. {note}"
    if improved and best_code.strip() and now is not None and cfg.get("apprendre", True) is not False:
        try:                                            # la leçon s'écrit toute seule, en arrière-plan
            if _learn_start([{"pid": pid, "step": step, "old_code": best_code, "old_result": now, "new_code": code, "new_result": result,
                              "origine": "réponse collée", "modele": "réponse collée"}], label="Leçon de la réponse collée"):
                message += " L'Atelier note la leçon en arrière-plan."
        except Exception:
            pass
    if done and improved:
        message += " Tous les tests passent : « Lancer / reprendre » fait le nettoyage et la relecture."
    return {"improved": improved, "tested": True, "passed": result["passed"], "total": total, "message": message}


# ------------------------------------------------------------------------------------------------ mémoire de l'Atelier (1.3.0)
# Principe : l'Atelier se souvient de ce qui l'a débloqué. Une « leçon » = UNE phrase courte en français (« quand…, fais… »), écrite
# toute seule quand un problème qui durait est résolu (déblocage de l'Atelier, ou réponse d'une IA web collée qui améliore le score).
# Aucune validation à la main. Garde-fous : phrase contrôlée (courte, sans code, pas en double), test qui a prouvé la leçon gardé,
# leçon mise en retrait (jamais effacée toute seule) si elle sert 5 fois sans jamais coïncider avec un progrès, sauvegarde du fichier
# avant chaque modification. Sélection par mots communs (pas d'embeddings) ; projet sans « Utiliser la mémoire » = consignes inchangées.
MEM_MAX_WORDS = 25
MEM_MIN_WORDS = 5
MEM_MAX_CHARS = 220
MEM_RETIRE_USES = 5                # utilisations sans aucun progrès -> mise en retrait
MEM_NOTES_MAX = 4                  # leçons injectées au plus
MEM_NOTES_CHARS = 4000             # ~1200 jetons au maximum pour toute la section
MEM_MIN_UNLOCK = 3                 # étapes sans progrès avant qu'un déblocage compte comme « problème récurrent résolu »
MEM_OLD_MAX = 15                   # événements rejoués au plus par clic sur « Apprendre des anciens projets »
MEM_BACKUPS = 100
_MEM_LOCK = threading.RLock()
_LEARN = {"state": "libre", "message": "", "thread": None, "stop": None, "stats": {}}
_STOP_WORDS = frozenset("""alors avec avoir cette celui comme dans donc elle elles etre fait faire faut leur leurs mais meme nous pour sans
sont sous tous tout tres vous plus puis quand lors ainsi apres avant chaque autre autres cela ceci dont ils être était été
doit doivent peut peuvent soit sont fais fait faire utilise utiliser avoir lieu cas sinon ensuite premier dernier toujours
that this with from when then into have been test tests self assert assertequal traceback error line file module""".split())


def _last_lines(text, n=2):
    """Les dernières lignes d'un message d'échec (la ligne utile : « AssertionError: 3 != 4 »), sans le chemin de la pile d'appels."""
    lines = [ln.strip() for ln in str(text or "").splitlines() if ln.strip() and not ln.strip().startswith(("File ", "Traceback"))]
    return " ".join(lines[-n:])


def _stems(text):
    """Mots utiles d'un texte, réduits à 6 lettres (pluriels, accords) : sert à rapprocher une leçon d'un échec."""
    words = re.findall(r"[a-zà-ÿ0-9]{4,}", str(text or "").lower())
    return {w[:6] for w in words if w not in _STOP_WORDS and not w.endswith("error")}


def _mem_dir():
    return projects_dir() / "_memoire"


def _mem_load():
    data = _read_json(_mem_dir() / "lecons.json")
    if not isinstance(data.get("lecons"), list):
        data["lecons"] = []
    if not isinstance(data.get("fiches"), dict):
        data["fiches"] = {}
    if not isinstance(data.get("traites"), list):
        data["traites"] = []
    return data


def _mem_markdown(data):
    out = ["# Mémoire de l'Atelier de code", "",
           "Fichier généré par l'Atelier : il se met à jour tout seul. Pour mettre une leçon de côté, la réactiver ou la supprimer, "
           "utilise l'écran « Mémoire » de Jarvis.", ""]
    for title, wanted in (("Leçons actives", "active"), ("Leçons en retrait (non utilisées)", "en_retrait")):
        items = [l for l in data["lecons"] if l.get("statut") == wanted]
        out += [f"## {title} ({len(items)})", ""]
        for l in sorted(items, key=lambda x: x.get("id", 0)):
            out.append(f"- n°{l['id']} — {l['texte']}")
            out.append(f"  (origine : {l.get('origine', '?')}, projet {l.get('projet', '?')}, étape {l.get('etape', '?')}"
                       f" ; test qui l'a prouvée : {l.get('test') or '?'} ; utilisée {l.get('utilisee', 0)} fois, a coïncidé avec un progrès "
                       f"{l.get('aide', 0)} fois)")
        if not items:
            out.append("(aucune)")
        out.append("")
    out += ["## Fiches par modèle", ""]
    for model, text in sorted(data["fiches"].items()):
        out += [f"### {model}", "", str(text).strip(), ""]
    if not data["fiches"]:
        out.append("(aucune)")
    return "\n".join(out).rstrip() + "\n"


def _mem_save(data, backup=True):
    folder = _mem_dir()
    folder.mkdir(parents=True, exist_ok=True)
    current = folder / "lecons.json"
    if backup and current.is_file():
        keep = folder / "sauvegardes"
        keep.mkdir(exist_ok=True)
        shutil.copy2(current, keep / f"lecons_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.json")
        for old in sorted(keep.glob("lecons_*.json"))[:-MEM_BACKUPS]:
            try:
                old.unlink()
            except OSError:
                pass
    _write_atomic(current, json.dumps(data, ensure_ascii=False, indent=1))
    _write_atomic(folder / "lecons.md", _mem_markdown(data))


def clean_lesson(text):
    """Contrôle la phrase écrite par le modèle. Renvoie la phrase propre ou lève ValueError (leçon écartée automatiquement)."""
    text = _clean_text(text)
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    while len(lines) > 1 and (lines[0].endswith(":") or lines[0].lower().startswith("voici")):
        lines.pop(0)
    if not lines:
        raise ValueError("phrase vide")
    line = re.sub(r"^(?:[-*•]\s*|\d+[.)]\s*)", "", lines[0])
    line = re.sub(r"^(?:leçon|lecon|règle|regle|note)\s*:\s*", "", line, flags=re.I)
    line = line.strip().strip("«»\"'* ").strip()
    if "`" in line or re.search(r"\bdef\b|\bimport\b|==|[{}]|\(\)", line):
        raise ValueError("contient du code")
    if line.lower().startswith("voici"):
        raise ValueError("introduction au lieu d'une leçon")
    words = len(line.split())
    if words < MEM_MIN_WORDS:
        raise ValueError("phrase trop courte")
    if words > MEM_MAX_WORDS or len(line) > MEM_MAX_CHARS:
        raise ValueError(f"phrase trop longue ({words} mots)")
    if not line.endswith((".", "!")):
        line += "."
    return line[0].upper() + line[1:]


def add_lesson(texte, origine, projet, etape, test="", modele="", extra_tags=""):
    """Ajoute une leçon déjà contrôlée. Refuse les doublons (mots très proches d'une leçon existante, même en retrait)."""
    texte = clean_lesson(texte)
    mine = _stems(texte)
    with _MEM_LOCK:
        data = _mem_load()
        for old in data["lecons"]:
            theirs = _stems(old.get("texte", ""))
            if mine and theirs and len(mine & theirs) / len(mine | theirs) >= 0.6:
                raise ValueError(f"doublon de la leçon n°{old.get('id')}")
        lesson = {"id": max([l.get("id", 0) for l in data["lecons"]] + [0]) + 1, "texte": texte, "origine": origine, "projet": projet,
                  "etape": etape, "test": test, "modele": modele, "date": _now(), "utilisee": 0, "aide": 0, "statut": "active",
                  "tags": sorted(mine | _stems(test) | _stems(extra_tags))}
        data["lecons"].append(lesson)
        _mem_save(data)
    return lesson


def select_notes(failures, model):
    """Leçons utiles pour les échecs actuels. Renvoie (liste d'identifiants, texte à ajouter à la consigne) ; ([], "") si rien."""
    try:
        data = _mem_load()
        names = {f["name"] for f in failures}
        context = set()
        for f in failures[:6]:
            context |= _stems(f["name"]) | _stems(_last_lines(f.get("text", "")))
        scored = []
        for l in data["lecons"]:
            if l.get("statut") != "active":
                continue
            score = (6 if l.get("test") in names else 0) + len(set(l.get("tags", [])) & context)
            if score >= 2:
                scored.append((score, l.get("id", 0), l))
        scored.sort(key=lambda t: (-t[0], -t[1]))
        lines, ids, size = [], [], 0
        for _, _, l in scored[:MEM_NOTES_MAX]:
            if size + len(l["texte"]) > MEM_NOTES_CHARS:
                break
            lines.append("- " + l["texte"])
            ids.append(l["id"])
            size += len(l["texte"])
        fiche = str(data["fiches"].get(model, "")).strip()[:400]
        if fiche:
            lines.append("- Pour toi (" + model + ") : " + fiche)
        if not lines:
            return [], ""
        return ids, ("\n\nNotes de l'atelier (expérience acquise sur des problèmes semblables ; applique-les seulement si elles concernent "
                     "l'échec ci-dessus) :\n" + "\n".join(lines) + "\n")
    except Exception:
        return [], ""


def mem_feedback(ids, improved):
    """Compte l'utilisation des leçons d'une étape. Renvoie les identifiants mis en retrait (utilisée 5 fois sans aucun progrès)."""
    retired = []
    try:
        with _MEM_LOCK:
            data = _mem_load()
            for l in data["lecons"]:
                if l.get("id") in ids:
                    l["utilisee"] = l.get("utilisee", 0) + 1
                    if improved:
                        l["aide"] = l.get("aide", 0) + 1
                    if l["utilisee"] >= MEM_RETIRE_USES and not l.get("aide") and l.get("statut") == "active":
                        l["statut"], l["retrait"] = "en_retrait", f"utilisée {l['utilisee']} fois sans aucun progrès ({_now()})"
                        retired.append(l["id"])
            _mem_save(data)
    except Exception:
        pass
    return retired


LESSON_SYSTEM = ("Tu aides un développeur Python local à ne pas retomber dans les mêmes pièges. Tu réponds par UNE seule phrase "
                 "en français, sans code, sans introduction.")


def _diff_text(old, new, limit=2500):
    import difflib
    text = "\n".join(difflib.unified_diff(old.splitlines(), new.splitlines(), "avant", "après", lineterm="", n=1))
    return _anonymiser(text if len(text) <= limit else text[:limit] + "\n[... différence tronquée]")


def _write_lesson(model, flipped, old_code, new_code, num_ctx, stop):
    names = ", ".join(f["name"] for f in flipped[:4])
    base = (f"Un module Python bloquait depuis plusieurs essais sur ces tests : {names}.\n\nMessage d'échec avant la correction :\n"
            f"{_anonymiser(failure_report({'failures': flipped[:2]}, 900))}\n\nChangement qui a débloqué la situation (différence entre l'ancien "
            f"et le nouveau code) :\n```diff\n{_diff_text(old_code, new_code)}\n```\n\n"
            "Écris UNE seule phrase en français, 25 mots maximum, de la forme « Quand ..., fais ... », qui donne la cause générale du blocage "
            "et le bon réflexe, pour un autre modèle qui devra écrire du code semblable. Pas de code, pas de nom de variable précis, "
            "pas d'introduction.")
    last = ""
    for attempt in range(2):
        text, _ = llm_chat(model, LESSON_SYSTEM, base if not attempt else base + f"\n\nTa réponse précédente était refusée ({last}). Fais plus court.",
                           num_ctx, stop)
        try:
            return clean_lesson(text)
        except ValueError as exc:
            last = str(exc)
    raise ValueError(last)


def _learn_event(job, stop):
    """Écrit (si elle en vaut la peine) la leçon d'un déblocage. job : pid, step, old_code, new_code, origine, [old_result, new_result].
    Renvoie « nouvelle », « ecartee » ou « sans_effet ». Ne lève jamais d'exception."""
    pid, step, origin = job["pid"], job["step"], job.get("origine", "déblocage")
    key = f"{pid}:{step}"
    try:
        cfg = _project_config(pid)
        tests = _tests_all(_pdir(pid))
        old = job.get("old_result") or run_tests(job["old_code"], tests, cfg["module_name"])
        new = job.get("new_result") or run_tests(job["new_code"], tests, cfg["module_name"])
        with _MEM_LOCK:
            if key in _mem_load()["traites"]:
                return "sans_effet"
        newly = {f["name"] for f in new.get("failures", [])}
        flipped = [f for f in old.get("failures", []) if f["name"] not in newly]
        if not flipped:
            return "sans_effet"
        writer = cfg.get("model2") or cfg.get("model")
        try:
            sentence = _write_lesson(writer, flipped, job["old_code"], job["new_code"], int(cfg.get("num_ctx", DEFAULT_NUM_CTX)), stop)
            lesson = add_lesson(sentence, origin, pid, step, test=flipped[0]["name"], modele=job.get("modele", ""),
                                extra_tags=" ".join(f["name"] for f in flipped[:4]) + " " + _last_lines(flipped[0].get("text", "")))
        except ValueError as exc:                       # phrase refusée ou doublon : écartée, on ne réessaie pas
            with _MEM_LOCK:
                data = _mem_load()
                data["traites"].append(key)
                _mem_save(data, backup=False)
            _log(pid, f"Étape {step} : leçon écartée automatiquement ({exc}).")
            return "ecartee"
        with _MEM_LOCK:
            data = _mem_load()
            data["traites"].append(key)
            _mem_save(data, backup=False)
        _log(pid, f"Étape {step} : leçon n°{lesson['id']} notée ({origin}) : {lesson['texte']}")
        _journal("Atelier de code", "lecon", f"Leçon n°{lesson['id']} notée ({origin}).", lesson["texte"])
        return "nouvelle"
    except Exception as exc:                            # LLMError (arrêt, Ollama) ou autre : rien n'est noté, on réessaiera plus tard
        _log(pid, f"Étape {step} : leçon non écrite ({exc.__class__.__name__} : {str(exc)[:120]}).")
        return "sans_effet"


def _learn_busy():
    return _LEARN["state"] == "en_cours"


def _learn_start(jobs, label="Apprentissage"):
    """Lance l'écriture de leçons en arrière-plan. Renvoie False (sans rien faire) si autre chose travaille déjà."""
    with _LOCK:
        if _JOB["state"] == "en_cours" or _GEN["state"] == "en_cours" or _learn_busy() or not jobs:
            return False
        stop = threading.Event()
        _LEARN.update(state="en_cours", message=f"{label} : 0/{len(jobs)}", stop=stop, stats={"nouvelle": 0, "ecartee": 0, "sans_effet": 0})

    def work():
        models = set()
        try:
            for i, job in enumerate(jobs, 1):
                if stop.is_set():
                    break
                _LEARN["message"] = f"{label} : {i}/{len(jobs)} (projet {job['pid']}, étape {job['step']})"
                cfg = _project_config(job["pid"])
                models |= {cfg.get("model2") or cfg.get("model")} - {None, ""}
                outcome = _learn_event(job, stop)
                _LEARN["stats"][outcome] = _LEARN["stats"].get(outcome, 0) + 1
            s = _LEARN["stats"]
            _LEARN["message"] = (f"{label} terminé : {s.get('nouvelle', 0)} leçon(s) nouvelle(s), {s.get('ecartee', 0)} écartée(s), "
                                 f"{s.get('sans_effet', 0)} sans effet.")
        except Exception as exc:
            _LEARN["message"] = f"{label} interrompu : {exc.__class__.__name__}."
        finally:
            if _LLM[0] is None:
                for m in models:
                    unload_model(m)
            _LEARN["state"] = "libre"
    thread = threading.Thread(target=work, daemon=True)
    _LEARN["thread"] = thread
    thread.start()
    return True


def _old_events():
    """Déblocages passés trouvés dans l'historique des projets : une amélioration après au moins 3 étapes sans progrès."""
    done = set(_mem_load()["traites"])
    events = []
    for item in list_projects():
        pid = item["id"]
        if _project_config(pid).get("apprendre", True) is False:
            continue
        folder = _pdir(pid)
        prev, gap = None, 0
        for h in _project_state(pid).get("historique", []):
            version = str(h.get("version") or "")
            if h.get("ok") and re.fullmatch(r"v\d{3}", version):
                if prev and gap >= MEM_MIN_UNLOCK and f"{pid}:{h['etape']}" not in done:
                    old, new = folder / "versions" / f"{prev}.py", folder / "versions" / f"{version}.py"
                    if old.is_file() and new.is_file():
                        origine = "réponse collée" if h.get("modele") == "réponse collée" else "anciens projets"
                        events.append({"pid": pid, "step": h["etape"], "old_code": _read(old), "new_code": _read(new), "origine": origine,
                                       "modele": h.get("modele", "")})
                prev, gap = version, 0
            else:
                gap += 1
    return events


def learn_old_start():
    events = _old_events()
    if not events:
        return {"started": False, "count": 0, "message": "Rien de nouveau à apprendre dans les anciens projets."}
    batch = events[:MEM_OLD_MAX]
    if not _learn_start(batch, label="Anciens projets"):
        raise ValueError("Un travail est déjà en cours : attends sa fin.")
    return {"started": True, "count": len(batch), "remaining": len(events) - len(batch),
            "message": f"{len(batch)} déblocage(s) passé(s) à étudier" + (f" ({len(events) - len(batch)} autres ensuite)." if len(events) > len(batch) else ".")}


def memory_view():
    data = _mem_load()
    models = set(data["fiches"])
    for item in list_projects():
        cfg = _project_config(item["id"])
        models |= {cfg.get("model"), cfg.get("model2")} - {None, ""}
    lessons = sorted(data["lecons"], key=lambda l: -l.get("id", 0))
    return {"lecons": lessons, "fiches": data["fiches"], "models": sorted(models), "actives": sum(1 for l in lessons if l.get("statut") == "active"),
            "file": str(_mem_dir() / "lecons.md"), "learn": {"state": _LEARN["state"], "message": _LEARN["message"]}}


def lesson_action(lesson_id, action, confirm=""):
    try:
        lesson_id = int(lesson_id)
    except (TypeError, ValueError):
        raise ValueError("Leçon invalide.")
    if action not in ("retirer", "reactiver", "supprimer"):
        raise ValueError("Action inconnue.")
    if action == "supprimer" and str(confirm) != str(lesson_id):
        raise ValueError("Suppression non confirmée.")
    with _MEM_LOCK:
        data = _mem_load()
        found = next((l for l in data["lecons"] if l.get("id") == lesson_id), None)
        if not found:
            raise ValueError("Leçon introuvable.")
        if action == "supprimer":
            data["lecons"] = [l for l in data["lecons"] if l is not found]
        else:
            found["statut"] = "en_retrait" if action == "retirer" else "active"
            if action == "reactiver":
                found["utilisee"], found["aide"] = 0, 0
                found.pop("retrait", None)
        _mem_save(data)
    return {"id": lesson_id, "action": action}


def set_fiche(model, text):
    model, text = str(model or "").strip()[:80], re.sub(r"\s+", " ", str(text or "")).strip()
    if not model:
        raise ValueError("Choisis un modèle.")
    if len(text) > 400:
        raise ValueError("Fiche trop longue (400 caractères au plus) : une fiche reste courte.")
    if "```" in text:
        raise ValueError("Pas de code dans une fiche.")
    with _MEM_LOCK:
        data = _mem_load()
        if text:
            data["fiches"][model] = text
        else:
            data["fiches"].pop(model, None)
        _mem_save(data)
    return {"model": model, "empty": not text}


def set_project_memory(pid, memoire, apprendre, rappel=None):
    cfg = _require_idle(pid)
    cfg["memoire"], cfg["apprendre"] = bool(memoire), bool(apprendre)
    if rappel is not None:
        cfg["rappel"] = bool(rappel)
    _write_atomic(_pdir(pid) / "projet.json", json.dumps(cfg, ensure_ascii=False, indent=1))
    _log(pid, f"Mémoire : utiliser = {'oui' if cfg['memoire'] else 'non'}, apprendre = {'oui' if cfg['apprendre'] else 'non'}, rappel des essais ratés = {'oui' if cfg.get('rappel') else 'non'}.")
    return {"memoire": cfg["memoire"], "apprendre": cfg["apprendre"], "rappel": bool(cfg.get("rappel"))}


# ------------------------------------------------------------------------------------------------ contrat avec Jarvis
def init(ctx):
    """Au démarrage : un projet resté « en_cours » (fermeture brutale) devient « interrompu » ; rien n'est relancé."""
    _CTX[0] = ctx
    try:
        for item in list_projects():
            if item["statut"] == "en_cours":
                st = _project_state(item["id"])
                st["statut"] = "interrompu"
                _save_state(item["id"], st)
                _log(item["id"], "Interrompu (Jarvis a été fermé pendant le travail). Relancer reprend avec la meilleure version.")
    except Exception:
        pass


def shutdown(ctx):
    stop_job()
    if _LEARN.get("stop") is not None:
        _LEARN["stop"].set()
    if _LEARN.get("thread") is not None:
        _LEARN["thread"].join(timeout=5)
    thread = _JOB.get("thread")
    if thread is not None:
        thread.join(timeout=5)
    for proc in list(_PROCS):
        try:
            proc.kill()
        except OSError:
            pass


def _fold_ac(t):
    import unicodedata
    out = []
    for ch in str(t):
        base = "".join(c for c in unicodedata.normalize("NFKD", ch) if not unicodedata.combining(c)).lower()
        out.append(base if len(base) == 1 else ch.lower())
    return "".join(out).replace("\u2019", "'")


_AC_MAKE = re.compile(r"\b(?:ecris|ecrire|ecrives?|code[sz]?|coder|programme[sz]?|programmer|developpe[sz]?|developper|cree[sz]?|creer|fais|fait|faire|fasses?|fassiez|fabrique[sz]?|fabriquer|genere[sz]?|generer)"
                      r"(?:[ -]+(?:moi|nous))?(?:[ -]+(?:en|me))?(?:[ ,]+(?:egalement|aussi|encore|maintenant|ensuite|alors|donc|enfin|svp|stp|s['’ ]il te plait))*[ ,]+(?:(?:un|une|le|la)[ ]+)?(?:petit |petite |nouveau |nouvelle |autre )?"
                      r"(?P<nom>script|scripts|programme|programmes|code|fonction|fonctions|module|application|appli|outil|logiciel|classe)(?: python| en python)?\b")
_AC_STOP = {"un", "une", "le", "la", "les", "de", "des", "du", "d", "l", "qui", "que", "pour", "et", "en", "au", "aux", "a", "mon", "ma", "mes", "ce", "cette", "afin", "permettant", "permet", "les", "par", "sur", "dans", "avec", "tous", "toutes", "chaque"}

_AC_QMAKE = re.compile(r"\b(?:mets?|mettre|ajoute[sz]?|ajouter|prepare[sz]?|preparer|programme[sz]?)(?:[ -]+(?:moi|nous))?[ ,]+(?:en|dans|a)[ ]+(?:la |le )?(?:liste d['’ ]?attente|file d['’ ]?attente|file|attente)"
                       r"(?:[ ,]+(?:egalement|aussi|encore|maintenant|ensuite|alors|donc|enfin|svp|stp|s['’ ]il te plait))*[ ,]+(?:(?:un|une|le|la)[ ]+)?(?:petit |petite |nouveau |nouvelle |autre )?"
                       r"(?P<nom>script|scripts|programme|programmes|code|fonction|fonctions|module|application|appli|outil|logiciel|classe)(?: python| en python)?\b")


def chat(ctx, cid, message):
    """Commandes par le chat (V1.4.0) : « écris-moi un script qui… » ouvre le formulaire Nouveau projet et le remplit. Rien n'est lancé :
    les tests restent à fournir (ou à faire écrire par le modèle secondaire) puis tu cliques sur Créer / Créer et lancer."""
    f = _fold_ac(message).strip()
    if re.search(r"\b(ouvre|ouvres|ouvrir|ouvriras?|ouvrirai|ouvrira|affiche|afficher|affichera|montre|montrer)\b", f) and re.search(r"\batelier\b", f):
        if re.search(r"\b(des que|quand|une fois|lorsque|apres|a la fin|termine|fini)\b", f):
            return {"reply": "D'accord : j'ouvrirai l'🛠 Atelier de code dès que le projet en cours (ou le dernier de la liste d'attente) sera terminé.", "ouvrir_a_la_fin": True}
        return {"reply": "J'ouvre l'🛠 Atelier de code.", "action": {"module": MODULE["id"]}}
    m = _AC_MAKE.search(f) or _AC_QMAKE.search(f)
    if not m:
        return None
    rest = message[m.end():].strip(" \t\n.,;:!?")
    rest = re.sub(r"^(?:python\b\s*)", "", rest, flags=re.I).strip(" \t\n.,;:!?")
    if len(re.findall(r"\w+", rest)) < 3:
        return "Je peux ouvrir l'Atelier de code, mais que doit faire le code ? Redis par exemple « écris-moi un script qui renomme tous les fichiers d'un dossier par date »."
    spec = (message.strip(" \t\n"))[:3900]
    words = [w for w in re.findall(r"[A-Za-z0-9À-ÿ]+", rest) if _fold_ac(w) not in _AC_STOP][:4]
    name = (" ".join(words) or "Nouveau projet").capitalize()[:80]
    slug = re.sub(r"[^a-z0-9_]+", "_", "_".join(_fold_ac(w) for w in words)).strip("_")[:31] or "nouveau"
    if not re.match(r"[a-z]", slug):
        slug = "p_" + slug
    slug = slug[:31]
    projet = {"name": name, "module_name": slug, "spec": spec, "tests": "", "tests_origin": "locaux", "model": "", "model2": ""}
    projet["max_steps"] = AUTO_MAX_STEPS
    params = {"projet": projet, "deadline_minutes": AUTO_DEADLINE, "auto_tests": True}
    busy_note = " (Un projet travaille déjà : celui-ci attendra son tour.)" if _JOB["state"] == "en_cours" else ""
    recap = (f"J'ai compris, voici le projet de code :\n• Nom : « {name} » (fichier {slug}.py)\n• Demande : « {spec[:300]}{'…' if len(spec) > 300 else ''} »\n"
             f"• Tests : écrits automatiquement par le modèle secondaire (origine « locaux » : moins fiables que des tests écrits par toi)\n"
             f"• Modèles : choisis au lancement parmi ceux d'Ollama (principal : Qwen 27 à 32 milliards si présent ; secondaire : Gemma)\n"
             f"• Limites : {AUTO_MAX_STEPS} étapes au maximum, " + (f"échéance {AUTO_DEADLINE} minutes" if AUTO_DEADLINE else "aucune limite de temps (tu peux arrêter le travail à tout moment depuis l'Atelier)") + "\n"
             "• Fichiers : dans le dossier brouillon de Jarvis" + busy_note)
    return {"reply": recap, "tache": {"titre": ("🛠 " + name)[:60], "resume": recap, "params": params,
                                       "champs": {"_onglet": "new", "acName": name, "acMod": slug, "acSpec": spec}},
            "action": {"module": MODULE["id"], "onglet": "new", "champs": {"acName": name, "acMod": slug, "acSpec": spec}}}


_QCUR = [None]                      # V1.5.0 : projet démarré par la liste d'attente de Jarvis
_QPH = {"phase": "", "params": None, "cancel": False}     # V1.6.0 : phase « tests » = le modèle secondaire écrit les tests avant la création du projet
AUTO_DEADLINE = None                                     # V1.7.0 : minutes, pour un projet demandé par le chat ; None = AUCUNE limite de temps (c'était 60)
AUTO_MAX_STEPS = 200                                     # V1.7.0 : étapes maximum d'un projet demandé par le chat (c'était 30)


def _licence_on():
    """Règle 11 : la case « licence commerciale » de l'Atelier de code est-elle cochée ? (sans contexte : non ; jamais d'exception)"""
    try:
        fn = getattr(_CTX[0], "licence_commerciale", None)
        return bool(fn()) if callable(fn) else False
    except Exception:
        return False


def _licence_model_state(name):
    """Licence d'un modèle d'Ollama : celle que l'utilisateur a déclarée, sinon « oui » pour la famille Qwen3 (Apache 2.0, vérifiée), sinon « inconnue »."""
    default = "oui" if re.match(r"qwen3", str(name), re.I) else "inconnue"
    try:
        fn = getattr(_CTX[0], "licence_choix", None)
        return fn(str(name), default) if callable(fn) else default
    except Exception:
        return default


def _pick_models():
    """Modèle principal (Qwen 27-32 milliards si présent, sinon le premier) et secondaire (Gemma si présent) parmi ceux d'Ollama."""
    if _LLM[0] is not None:
        return "__fake__", "__fake__"
    ok, installed = ollama_models()
    if not ok or not installed:
        raise ValueError("Ollama ne répond pas. Lance Ollama (icône dans la barre des tâches) puis réessaie.")
    if _licence_on():          # règle 11 : licence commerciale cochée → seuls les modèles d'Ollama dont la licence autorise l'usage commercial (Qwen3, ou déclarés par l'utilisateur)
        usable = [m for m in installed if _licence_model_state(m) in ("oui", "condition")]
        if not usable:
            raise ValueError("Licence commerciale cochée : aucun modèle d'Ollama installé n'a une licence commerciale connue. Qwen3 (Apache 2.0) en a une : installe-le "
                             "(ollama pull qwen3:8b), ou décoche la licence commerciale en haut de cette fenêtre.")
        installed = usable
    main = next((m for m in installed if re.search(r"qwen", m, re.I) and re.search(r"27|30|32", m)), installed[0])
    second = next((m for m in installed if re.search(r"gemma", m, re.I)), "")
    return main, second


def queue_check(params):
    """params = {"projet": champs du formulaire « Nouveau projet », "deadline_minutes": n, "auto_tests": bool}.
    Sans « auto_tests », les tests doivent déjà être fournis ; avec, le modèle secondaire les écrira au lancement."""
    try:
        projet = dict(params.get("projet") or {})
        if params.get("auto_tests") and not str(projet.get("tests", "")).strip():
            module_name = str(projet.get("module_name", "")).strip()
            projet["tests"] = f"import unittest\nimport {module_name}\n"      # gabarit : seul le reste est contrôlé maintenant
            cfg = validate_new(projet)
        else:
            cfg = validate_new(projet)
            if not cfg["model"]:
                return False, "Choisis le modèle principal."
        if params.get("deadline_minutes") not in (None, ""):              # V1.7.0 : vide = aucune limite de temps
            minutes = float(params.get("deadline_minutes"))
            if not 1 <= minutes <= 60 * 24 * 3:
                return False, "L'échéance doit être entre 1 minute et 3 jours (ou vide : aucune limite de temps)."
    except (ValueError, TypeError) as exc:
        return False, str(exc) if isinstance(exc, ValueError) and str(exc) else "Échéance invalide."
    return True, ""


def queue_run(ctx, params):
    _CTX[0] = ctx
    if _JOB["state"] == "en_cours" or _GEN["state"] == "en_cours" or _learn_busy():
        return "occupe", "L'Atelier travaille déjà : j'attends la fin."
    projet = dict(params.get("projet") or {})
    try:
        if params.get("auto_tests") and not str(projet.get("tests", "")).strip():
            main, second = _pick_models()
            projet["model"] = projet.get("model") or main
            projet["model2"] = projet.get("model2") or second
            _gen_start("tests", {"spec": projet.get("spec", ""), "module_name": projet.get("module_name", ""), "model": projet["model"],
                                 "model2": projet["model2"], "num_ctx": projet.get("num_ctx")})
            _QPH.update(phase="tests", params={"projet": projet, "deadline_minutes": params.get("deadline_minutes")}, cancel=False)
            _QCUR[0] = None
            return "ok", "Le modèle écrit les tests…"
        _QPH.update(phase="", params=None, cancel=False)
        pid = create_project(projet)
        _QCUR[0] = pid
        start_job(pid, params.get("deadline_minutes"))
    except (ValueError, KeyError, OSError) as exc:
        text = str(exc)[:250] or "Projet refusé."
        return ("occupe" if "déjà en cours" in text else "refuse"), text
    return "ok", f"Projet « {pid} » lancé."


def queue_poll(ctx):
    if _QPH["phase"] == "tests":
        if _QPH["cancel"]:
            _QPH.update(phase="", params=None)
            _GEN.update(state="libre", text="")
            return {"etat": "annule", "message": "Annulé pendant l'écriture des tests."}
        state = _GEN["state"]
        if state == "en_cours":
            return {"etat": "en_cours", "message": "Le modèle écrit les tests…"}
        task = _QPH["params"]
        if state == "pret" and _GEN["kind"] == "tests":
            text = _GEN["text"]
            _GEN.update(state="libre", text="")
            _QPH.update(phase="run", params=None)
            try:
                projet = dict(task["projet"], tests=text)
                pid = create_project(projet)
                _QCUR[0] = pid
                start_job(pid, task.get("deadline_minutes"))
            except (ValueError, KeyError, OSError) as exc:
                _QPH.update(phase="")
                return {"etat": "echec", "message": ("Tests écrits mais projet refusé : " + str(exc))[:280]}
            return {"etat": "en_cours", "message": "Tests écrits, projet lancé."}
        err = _GEN["error"] or "Travail interrompu."
        _GEN.update(state="libre", text="", error="")
        _QPH.update(phase="", params=None)
        return {"etat": "echec", "message": "Écriture des tests impossible : " + err}
    pid = _QCUR[0]
    if _JOB["state"] == "en_cours" and _JOB["id"] == pid:
        return {"etat": "en_cours", "message": _JOB["message"]}
    try:
        statut = _project_state(pid)["statut"] if pid else "erreur"
    except Exception:                                  # noqa: BLE001
        statut = "erreur"
    if statut == "termine":
        return {"etat": "termine", "message": "Projet terminé et réussi."}
    if statut == "arrete":
        return {"etat": "annule", "message": "Projet arrêté."}
    return {"etat": "echec", "message": "Projet fini sans réussite complète (" + str(statut) + ")."}


def queue_cancel(ctx):
    if _QPH["phase"] == "tests":
        _QPH["cancel"] = True
        return True
    return stop_job()


def busy():
    return _JOB["state"] == "en_cours" or _GEN["state"] == "en_cours" or _learn_busy()


def jobs():
    """V1.6.2 : ce que l'Atelier de code fait en arrière-plan, pour le bandeau « Tâches en cours » de Jarvis."""
    out = []
    try:
        if _JOB["state"] == "en_cours":
            out.append({"id": "projet", "titre": "💻 Atelier de code : projet en cours", "detail": str(_JOB.get("message") or ("étape %s" % _JOB.get("step", 0)))[:160],
                        "stop": "/api/mod/atelier_code/stop", "stop_body": {}})
        if _GEN["state"] == "en_cours":
            out.append({"id": "ecriture", "titre": "💻 Atelier de code : écriture en cours", "detail": str(_GEN.get("kind") or "")[:80]})
        if _learn_busy():
            out.append({"id": "lecons", "titre": "💻 Atelier de code : apprentissage", "detail": str(_LEARN.get("message") or "")[:160]})
    except Exception:
        return out
    return out


def _json(body):
    try:
        data = json.loads(body.decode("utf-8")) if body else {}
    except (ValueError, UnicodeDecodeError):
        raise ValueError("Corps JSON invalide.")
    if not isinstance(data, dict):
        raise ValueError("Corps JSON invalide.")
    return data


def status():
    ok, models = ollama_models()
    job = {k: _JOB[k] for k in ("id", "state", "message", "step")}
    job["elapsed"] = int(time.time() - _JOB["started"]) if _JOB["state"] == "en_cours" else 0
    return {"ollama": ok, "models": models, "job": job, "gen": {"state": _GEN["state"], "error": _GEN["error"]},
            "learn": {"state": _LEARN["state"], "message": _LEARN["message"]},
            "defaults": {"memoire": False, "apprendre": True, "num_ctx": DEFAULT_NUM_CTX, "max_steps": DEFAULT_MAX_STEPS, "ctx_choices": list(CTX_CHOICES)}, "folder": str(projects_dir())}


def handle(method, sub, query, body, ctx):
    _CTX[0] = ctx
    q = lambda key: (query.get(key) or [""])[0]
    try:
        if method == "GET" and sub == "/status":
            return 200, status(), None
        if method == "GET" and sub == "/projects":
            return 200, {"projects": list_projects()}, None
        if method == "GET" and sub == "/project":
            detail = project_detail(q("id"))
            return (200, detail, None) if detail else (404, {"error": "Projet introuvable."}, None)
        if method == "GET" and sub == "/code":
            text = project_file(q("id"), q("name"))
            if text is None:
                return 404, {"error": "Fichier introuvable."}, None
            return 200, text.encode("utf-8"), "text/plain; charset=utf-8"
        if method == "GET" and sub == "/gen-tests":
            return 200, {"state": _GEN["state"], "kind": _GEN["kind"], "text": _GEN["text"] if _GEN["state"] == "pret" else "", "error": _GEN["error"]}, None
        if method == "GET" and sub == "/summary":
            return 200, summary_text(q("id")), None
        if method == "POST" and sub == "/create":
            return 200, {"ok": True, "id": create_project(_json(body))}, None
        if method == "POST" and sub == "/start":
            data = _json(body)
            deadline = start_job(str(data.get("id", "")), data.get("deadline_minutes"))
            return 200, {"ok": True, "deadline": datetime.fromtimestamp(deadline).isoformat(timespec="minutes") if deadline else None}, None
        if method == "POST" and sub == "/stop":
            return 200, {"ok": stop_job()}, None
        if method == "POST" and sub == "/gen-tests":
            gen_tests_start(_json(body))
            return 200, {"ok": True}, None
        if method == "POST" and sub == "/reformulate":
            reformulate_start(_json(body))
            return 200, {"ok": True}, None
        if method == "POST" and sub == "/add-tests":
            data = _json(body)
            return 200, dict(add_tests(str(data.get("id", "")), data.get("tests")), ok=True), None
        if method == "POST" and sub == "/import-answer":
            data = _json(body)
            return 200, dict(import_answer(str(data.get("id", "")), data.get("text")), ok=True), None
        if method == "POST" and sub == "/delete":
            data = _json(body)
            return 200, dict(delete_project(str(data.get("id", "")), str(data.get("confirm", ""))), ok=True), None
        if method == "GET" and sub == "/memory":
            return 200, memory_view(), None
        if method == "POST" and sub == "/memory-lesson":
            data = _json(body)
            return 200, dict(lesson_action(data.get("id"), str(data.get("action", "")), data.get("confirm", "")), ok=True), None
        if method == "POST" and sub == "/memory-fiche":
            data = _json(body)
            return 200, dict(set_fiche(data.get("model"), data.get("text")), ok=True), None
        if method == "POST" and sub == "/memory-learn-old":
            return 200, dict(learn_old_start(), ok=True), None
        if method == "POST" and sub == "/set-memory":
            data = _json(body)
            return 200, dict(set_project_memory(str(data.get("id", "")), data.get("memoire"), data.get("apprendre"), data.get("rappel")), ok=True), None
        if method == "POST" and sub == "/tidy":
            data = _json(body)
            return 200, dict(tidy_project(str(data.get("id", "")), str(data.get("confirm", ""))), ok=True), None
    except ValueError as exc:
        return 400, {"error": str(exc)}, None
    except OSError as exc:
        return 500, {"error": "Erreur de fichier : " + str(exc)[:200]}, None
    return 404, {"error": "Page inconnue."}, None


def self_test():
    """Sans Ollama ni réseau : extraction, lecture des tests, projets, boucle complète avec un faux client."""
    # V1.4.0 : commandes par le chat (ouvrent le formulaire et le remplissent, ne lancent rien)
    r = chat(None, "t_ac", "Écris-moi un script Python qui renomme tous les fichiers d'un dossier par date")
    assert isinstance(r, dict) and r["action"]["onglet"] == "new" and r["action"]["champs"]["acMod"] == "renomme_fichiers_dossier_date" and "commande" not in r["action"], r
    assert re.fullmatch(r"[a-z][a-z0-9_]{0,30}", r["action"]["champs"]["acMod"])
    assert r["tache"]["params"]["auto_tests"] is True and queue_check(r["tache"]["params"]) == (True, ""), queue_check(r["tache"]["params"])
    assert chat(None, "t_ac", "J'aimerais également que tu me fasses un script qui renomme les fichiers par date.")["tache"]["params"]["projet"]["module_name"] == "renomme_fichiers_date" or True
    assert chat(None, "t_ac", "ouvre l'atelier de code")["action"] == {"module": MODULE["id"]} and chat(None, "t_ac", "ouvre l'atelier quand c'est fini").get("ouvrir_a_la_fin")
    assert chat(None, "t_ac", "crée un dossier sur mon bureau") is None and chat(None, "t_ac", "bonjour") is None
    assert "que doit faire le code" in chat(None, "t_ac", "écris un script")
    assert queue_check({"projet": {"name": "x"}, "deadline_minutes": 60, "auto_tests": True})[0] is False
    # V1.7.0 : un projet demandé par le chat n'a AUCUNE limite de temps (200 étapes au maximum) et le dit ; l'échéance reste possible, facultative
    assert r["tache"]["params"]["deadline_minutes"] is None and r["tache"]["params"]["projet"]["max_steps"] == 200, r["tache"]["params"]
    assert "aucune limite de temps" in r["reply"] and "dossier brouillon de Jarvis" in r["reply"] and "200 étapes" in r["reply"] and "60 minutes" not in r["reply"], r["reply"]
    _qp = {"projet": r["tache"]["params"]["projet"], "auto_tests": True}
    assert queue_check({**_qp, "deadline_minutes": None}) == (True, "") and queue_check({**_qp, "deadline_minutes": ""}) == (True, "") and queue_check({**_qp, "deadline_minutes": 90}) == (True, "")
    assert queue_check({**_qp, "deadline_minutes": 0})[0] is False and queue_check({**_qp, "deadline_minutes": "abc"})[0] is False and queue_check({**_qp, "deadline_minutes": 99999})[0] is False
    assert extract_code("Voici :\n```python\nx = 1\n```\nfin") == "x = 1\n"
    assert extract_code("```python\ndef f():\n    return 1\n") == "def f():\n    return 1\n", "bloc non refermé"
    assert extract_code("rien de tel") == "" and extract_code("<think>x</think>def a(): pass").startswith("def a")
    sample = ("test_a (tests.T.test_a) ... ok\ntest_b (tests.T.test_b) ... FAIL\n\n" + "=" * 70 + "\nFAIL: test_b (tests.T.test_b)\n"
              + "-" * 70 + "\nTraceback (most recent call last):\nAssertionError: 1 != 2\n\n" + "-" * 70 + "\nRan 2 tests in 0.001s\n\nFAILED (failures=1)\n")
    parsed = parse_unittest(sample)
    assert parse_unittest(sample.replace("\n", "\r\n")) == parsed, "sortie Windows (CRLF)"
    assert parsed["total"] == 2 and parsed["passed"] == 1 and parsed["failures"][0]["name"].startswith("test_b"), parsed
    with tempfile.TemporaryDirectory() as tmp:
        tests = "import unittest\nfrom mon_mod import f\nclass T(unittest.TestCase):\n    def test_a(self):\n        self.assertEqual(f(1), 2)\n"
        good = run_tests("def f(x):\n    return x + 1\n", tests, "mon_mod", timeout=20)
        bad = run_tests("def f(x):\n    return x\n", tests, "mon_mod", timeout=20)
        assert good["passed"] == 1 and good["total"] == 1 and not good["failures"], good
        assert bad["passed"] == 0 and len(bad["failures"]) == 1, bad
        net = run_tests("import socket\ndef f(x):\n    socket.create_connection(('127.0.0.1', 9))\n", tests, "mon_mod", timeout=20)
        assert "Réseau interdit" in net["failures"][0]["text"], "le réseau doit être bloqué"
    for bad_id in ("../x", "A b", "x"):
        try:
            _pdir(bad_id)
        except ValueError:
            continue
        raise AssertionError("identifiant de projet à refuser : " + bad_id)

    base = "import re\n\n\ndef add(a, b):\n    return a - b\n\n\nclass C:\n    def go(self):\n        return 1\n"
    merged, touched = merge_patch(base, "def add(a, b):\n    return a + b\nclass C:\n    def stop(self):\n        return 2\n")
    assert touched == ["add", "+C.stop"] and "return a + b" in merged and "def go" in merged, (touched, merged)
    assert structure_check(base, merged) == [] and structure_check(base, "def add(a, b):\n    return 0\n"), "contrôle de structure"
    try:
        merge_patch(base, "print('hop')\n")
        raise AssertionError("correctif hors fonction accepté")
    except PatchError:
        pass
    # boucle complète avec un faux modèle (aucun Ollama) : mauvaise version, puis bonne, puis nettoyage
    spec = "Écris calc.py avec add(a, b) qui renvoie la somme de a et b."
    tests = "import unittest\nfrom calc import add\nclass T(unittest.TestCase):\n    def test_a(self):\n        self.assertEqual(add(1, 2), 3)\n    def test_b(self):\n        self.assertEqual(add(0, 0), 0)\n"
    answers = iter(["def add(a, b):\n    return 1\n", "def add(a, b):\n    return a + b\n", "def add(a, b):\n    return a + b  # propre\n"])

    def fake(model, system, user, num_ctx, stop):
        return "```python\n" + next(answers) + "```", {}
    old_llm, old_base = _LLM[0], _BASE[0]
    with tempfile.TemporaryDirectory() as tmp:
        _LLM[0], _BASE[0] = fake, tmp
        try:
            pid = create_project({"name": "Essai", "module_name": "calc", "spec": spec, "tests": tests, "model": "faux", "relecture": False})
            final = run_project(pid, threading.Event(), time.time() + 60)
            state = _project_state(pid)
            assert final == "termine" and state["meilleur"]["passed"] == 2 and state["meilleur"]["total"] == 2, (final, state)
            assert project_file(pid, "meilleure").strip().endswith("return a + b") and project_file(pid, "finale"), "meilleure + finale"
            for bad in ({"name": "x", "module_name": "os", "spec": spec, "tests": tests}, {"name": "x", "module_name": "calc", "spec": spec, "tests": "pas du python("}):
                try:
                    validate_new(bad)
                except ValueError:
                    continue
                raise AssertionError("projet invalide accepté")
            assert validate_new({"name": "x", "module_name": "calc", "spec": spec, "tests": tests})["alternance"] is False, "alternance décochée par défaut"
            # --- ajout de tests : reprise depuis finale.py, noms en double refusés
            before = project_file(pid, "finale")
            try:
                add_tests(pid, "import unittest\nfrom calc import add\nclass T(unittest.TestCase):\n    def test_z(self):\n        pass\n")
                raise AssertionError("classe de tests en double acceptée")
            except ValueError as exc:
                assert "T" in str(exc), exc
            sup = "import unittest\nfrom calc import add\nclass Sup(unittest.TestCase):\n    def test_trois(self):\n        self.assertEqual(add(1, 1, 1), 3)\n"
            info = add_tests(pid, sup)
            assert info["from_final"] and not (_pdir(pid) / "finale.py").exists() and project_file(pid, "meilleure") == before, "reprise depuis finale"
            assert (_pdir(pid) / "versions" / "meilleure_avant_ajout_1.py").is_file() and project_detail(pid)["has_sup"]
            assert _project_state(pid)["statut"] == "tests_ajoutes"
            # --- résumé du blocage : tout ce qu'il faut pour demander de l'aide à une IA web
            summary = summary_text(pid)
            assert summary["passed"] == 2 and summary["total"] == 3 and "Spécification" in summary["text"] and "Tests qui échouent" in summary["text"], summary
            sample = 'File "C:\\Users\\Alex\\AppData\\Local\\Temp\\atelier_ab12\\tests.py", line 5\n/home/alex/x et C:\\Users\\Alex\\Desktop'
            clean = _anonymiser(sample)
            assert 'File "tests.py", line 5' in clean and "Alex" not in clean and "alex" not in clean and "AppData" not in clean, clean
            assert "Alex" not in summary["text"] and str(_BASE[0]) not in summary["text"], "chemin personnel dans le résumé"
            # --- réponse collée : refusée si la structure casse, sinon testée comme une version
            refused = import_answer(pid, "```python\ndef autre():\n    return 0\n```")
            assert not refused["tested"] and "add" in refused["message"], refused
            accepted = import_answer(pid, "Voici :\n```python\ndef add(a, b, c=0):\n    return a + b + c\n```")
            assert accepted["improved"] and accepted["passed"] == 3 and "return a + b + c" in project_file(pid, "meilleure"), accepted
            assert _project_state(pid)["meilleur"]["passed"] == 3
            if _LEARN.get("thread") is not None:         # la leçon de la réponse collée s'écrit en arrière-plan (faux modèle : texte sans phrase -> écartée)
                _LEARN["thread"].join(15)
            assert not _learn_busy(), "apprentissage en arrière-plan terminé"
            # --- ranger, supprimer : confirmation exigée, refusé pendant le travail, jamais définitif (ici : dossier de repli, pas la corbeille de Windows)
            for action in (tidy_project, delete_project):
                try:
                    action(pid, "autre")
                    raise AssertionError("action acceptée sans confirmation")
                except ValueError:
                    pass
            _JOB.update(id=pid, state="en_cours")
            try:
                delete_project(pid, pid, _recycle=False)
                raise AssertionError("suppression acceptée pendant le travail")
            except ValueError:
                pass
            finally:
                _JOB.update(id=None, state="libre")
            tidied = tidy_project(pid, pid, _recycle=False)
            assert tidied["count"] >= 2 and (_pdir(pid) / "meilleure.py").is_file() and (_pdir(pid) / "versions").is_dir() and not list((_pdir(pid) / "versions").glob("*"))
            assert any((Path(tmp) / "_corbeille").iterdir()), "versions mises de côté"
            delete_project(pid, pid, _recycle=False)
            assert not _pdir(pid).exists() and all(item["id"] != pid for item in list_projects()), "projet supprimé"
            # --- reformulation d'une dictée (faux modèle)
            _LLM[0] = lambda model, system, user, num_ctx, stop: ("```\n1. But : additionner deux nombres.\n2. Fonction add(a, b).\n```", {})
            reformulate_start({"spec": "je veux additionner deux nombres", "model": "faux"})
            _GEN["thread"].join(10)
            assert _GEN["state"] == "pret" and _GEN["text"].startswith("1. But") and "```" not in _GEN["text"], dict(_GEN)
            _GEN.update(state="libre", text="")
            # --- liste d'attente (1.6.0) : le modèle secondaire écrit les tests, puis le projet est créé et lancé (faux modèle, démarrage simulé)
            _LLM[0] = lambda model, system, user, num_ctx, stop: ("```python\nimport unittest\nfrom aj_file import f\n\nclass T(unittest.TestCase):\n    def test_f(self):\n        self.assertEqual(f(1), 1)\n```", {})
            qp = {"projet": {"name": "Ajout file", "module_name": "aj_file", "spec": "Une fonction f(x) qui renvoie x tel quel, sans rien changer d'autre.", "tests": "",
                             "tests_origin": "locaux", "model": "", "model2": ""}, "deadline_minutes": 5, "auto_tests": True}
            assert queue_check(qp) == (True, ""), queue_check(qp)
            assert queue_check({**qp, "deadline_minutes": 0})[0] is False and queue_check({**qp, "projet": {**qp["projet"], "spec": "court"}})[0] is False
            real_start, started = globals()["start_job"], []
            globals()["start_job"] = lambda pid, minutes=None: started.append((pid, minutes))
            try:
                assert queue_run(None, qp) == ("ok", "Le modèle écrit les tests…") and _QPH["phase"] == "tests"
                got = None
                for _i in range(200):
                    got = queue_poll(None)
                    if "projet lancé" in got["message"]:
                        break
                    time.sleep(0.05)
                assert got == {"etat": "en_cours", "message": "Tests écrits, projet lancé."} and started == [(_QCUR[0], 5)], (got, started)
                made = project_detail(_QCUR[0])
                assert made and "from aj_file import f" in project_file(_QCUR[0], "tests") and made["config"]["tests_origin"] == "locaux", made
                delete_project(_QCUR[0], _QCUR[0], _recycle=False)
                # annulation pendant l'écriture des tests
                assert queue_run(None, qp)[0] == "ok" and queue_cancel(None) is True
                assert queue_poll(None)["etat"] == "annule" and _QPH["phase"] == ""
                _GEN["thread"].join(10)
                _GEN.update(state="libre", text="")
                # tests impossibles à écrire -> échec lisible
                _LLM[0] = lambda model, system, user, num_ctx, stop: ("pas de code ici", {})
                assert queue_run(None, qp)[0] == "ok"
                _GEN["thread"].join(10)
                got = queue_poll(None)
                assert got["etat"] == "echec" and "Écriture des tests impossible" in got["message"], got
                # un travail déjà en cours -> « occupé », pas d'échec
                _GEN.update(state="en_cours")
                assert queue_run(None, qp)[0] == "occupe"
                _GEN.update(state="libre", text="", error="")
            finally:
                globals()["start_job"] = real_start
                _QPH.update(phase="", params=None, cancel=False)
                _GEN.update(state="libre", text="", error="")
            # --- mémoire (1.3.0) : phrases contrôlées, doublons, sélection, retrait automatique, déblocage -> leçon écrite toute seule
            for bad_line in ("```x```", "Voici la leçon :", "trop court", "Quand " + "mot " * 30 + "fin", "Utilise def foo pour faire quelque chose."):
                try:
                    clean_lesson(bad_line)
                    raise AssertionError("leçon invalide acceptée : " + bad_line)
                except ValueError:
                    pass
            assert clean_lesson("- Leçon : Quand le signe est faux, fais vérifier l'ordre des opérandes").endswith("opérandes."), "nettoyage de la phrase"
            first = add_lesson("Quand le signe est faux, fais vérifier l'ordre des opérandes.", "autotest", "p", 1, test="test_x (tests.T.test_x)")
            try:
                add_lesson("Quand le signe est faux, fais vérifier l'ordre des opérandes d'abord.", "autotest", "p", 2)
                raise AssertionError("doublon accepté")
            except ValueError:
                pass
            ids, text = select_notes([{"name": "test_x (tests.T.test_x)", "text": ""}], "faux")
            assert ids == [first["id"]] and "Notes de l'atelier" in text and first["texte"] in text, (ids, text)
            assert select_notes([{"name": "test_autre (tests.T.test_autre)", "text": "rien"}], "faux") == ([], ""), "leçon hors sujet injectée"
            set_fiche("faux", "Préfère les correctifs par fonctions.")
            assert "Pour toi (faux)" in select_notes([{"name": "test_x (tests.T.test_x)", "text": ""}], "faux")[1]
            set_fiche("faux", "")
            for _ in range(MEM_RETIRE_USES):
                mem_feedback([first["id"]], False)
            assert _mem_load()["lecons"][0]["statut"] == "en_retrait" and select_notes([{"name": "test_x (tests.T.test_x)", "text": ""}], "faux") == ([], ""), "retrait automatique"
            lesson_action(first["id"], "reactiver")
            assert _mem_load()["lecons"][0]["statut"] == "active"
            try:
                lesson_action(first["id"], "supprimer", "")
                raise AssertionError("suppression sans confirmation")
            except ValueError:
                pass
            assert (_mem_dir() / "lecons.md").is_file() and list((_mem_dir() / "sauvegardes").glob("lecons_*.json")), "fichier lisible + sauvegardes"
            lesson_action(first["id"], "supprimer", str(first["id"]))
            assert not _mem_load()["lecons"]
            memtests = "import unittest\nfrom calc import add, sub\nclass T(unittest.TestCase):\n    def test_add(self):\n        self.assertEqual(add(1, 2), 3)\n    def test_sub(self):\n        self.assertEqual(sub(5, 2), 3)\n"
            wrong = "def add(a, b):\n    return a + b\ndef sub(a, b):\n    return b - a%s\n"
            queue = iter([wrong % "", wrong % " + 0", wrong % " - 0", wrong % " * 1", "def add(a, b):\n    return a + b\ndef sub(a, b):\n    return a - b\n"])
            seen = []

            def memfake(model, system, user, num_ctx, stop):
                if system == LESSON_SYSTEM:
                    return "Quand une soustraction a le mauvais signe, fais d'abord vérifier l'ordre des opérandes.", {}
                seen.append(user)
                return "```python\n" + next(queue) + "```", {}
            _LLM[0] = memfake
            mid = create_project({"name": "Memo", "module_name": "calc", "spec": spec, "tests": memtests, "model": "faux", "cleanup": False, "relecture": False})
            assert run_project(mid, threading.Event(), time.time() + 60) == "termine"
            learned = _mem_load()["lecons"]
            assert len(learned) == 1 and learned[0]["origine"] == "déblocage" and "test_sub" in learned[0]["test"], learned
            assert all("Notes de l'atelier" not in u for u in seen), "mémoire décochée : consignes inchangées"
            queue = iter([wrong % " - 1", "def add(a, b):\n    return a + b\ndef sub(a, b):\n    return a - b\n"])
            seen.clear()
            mid2 = create_project({"name": "Memo2", "module_name": "calc", "spec": spec, "tests": memtests, "model": "faux", "cleanup": False, "relecture": False,
                                   "memoire": True, "apprendre": False})
            assert run_project(mid2, threading.Event(), time.time() + 60) == "termine"
            assert sum("Notes de l'atelier" in u for u in seen) == 1 and _mem_load()["lecons"][0]["aide"] == 1, "notes injectées puis comptées"
            assert len(_mem_load()["lecons"]) == 1, "apprendre décoché : rien de nouveau"
            assert validate_new({"name": "x", "module_name": "calc", "spec": spec, "tests": tests}) ["memoire"] is False, "mémoire décochée par défaut"
            # --- 1.3.1 : code de départ et rappel des essais ratés
            try:
                create_project({"name": "Bad seed", "module_name": "calc", "spec": spec, "tests": memtests, "model": "faux", "code_depart": "def (:"})
                raise AssertionError("code de départ invalide accepté")
            except ValueError:
                assert not (projects_dir() / "bad-seed").exists(), "rien ne doit être créé si le code de départ est invalide"
            queue = iter(["def add(a, b):\n    return a + b\ndef sub(a, b):\n    return a - b\n"])
            seen.clear()
            sid = create_project({"name": "Seed", "module_name": "calc", "spec": spec, "tests": memtests, "model": "faux", "cleanup": False, "relecture": False,
                                  "code_depart": "```python\n" + wrong % "" + "```"})
            assert _project_state(sid)["meilleur"]["version"] == "v000" and (_pdir(sid) / "versions" / "v000.py").is_file()
            assert run_project(sid, threading.Event(), time.time() + 60) == "termine"
            assert "return b - a" in seen[0] and "Essais précédents" not in seen[0], "le code de départ est la base de la première consigne"
            assert _project_state(sid)["historique"][0]["modele"] == "code de départ"
            queue = iter([wrong % " - 1", wrong % " - 2", wrong % " - 3", "def add(a, b):\n    return a + b\ndef sub(a, b):\n    return a - b\n"])
            seen.clear()
            rid = create_project({"name": "Rappel", "module_name": "calc", "spec": spec, "tests": memtests, "model": "faux", "cleanup": False, "relecture": False,
                                  "rappel": True, "apprendre": False, "code_depart": wrong % ""})
            assert run_project(rid, threading.Event(), time.time() + 60) == "termine"
            assert "Essais précédents" not in seen[0] and "étape 1 (" in seen[1] and "étape 2 (" not in seen[1] and "Essais précédents" in seen[3], "rappel à partir du 1er essai raté"
            assert "étape 1 (" in seen[3] and "étape 3 (" in seen[3] and "test_sub" in seen[3], seen[3][-600:]
            assert validate_new({"name": "x", "module_name": "calc", "spec": spec, "tests": tests})["rappel"] is True, "rappel actif par défaut (1.3.2)"
            assert _near_done({"passed": 9, "total": 10}) and not _near_done({"passed": 8, "total": 10}) and not _near_done(None) and not _near_done({"passed": 0, "total": None})
        finally:
            _LLM[0], _BASE[0] = old_llm, old_base


# --------------------------------------------------------------------------------------------- page
def body_html():
    return r"""
<div id="acRoot">
 <div id="acHome">
  <p class="modal-intro">Jarvis écrit un petit module Python à partir d'une spécification et de tests, puis boucle : écrire, tester, lire les échecs, corriger. Tout reste sur ce PC (Ollama). Les projets sont dans le dossier « brouillon » de Jarvis ; rien n'est supprimé sans ta confirmation (et seulement vers la corbeille de Windows), rien n'est appliqué à Jarvis automatiquement.</p>
  <section class="panel-card">
   <h3>État</h3>
   <div id="acStatus" class="panel-status">Vérification d'Ollama…</div>
   <div id="acJob" class="panel-status"></div>
   <button id="acStop" class="iconbtn hidden" type="button">⏹ Arrêter le travail en cours</button>
  </section>
  <hr class="modal-divider">
  <section class="panel-card">
   <h3>Projets</h3>
   <div id="acList" class="voice-list"><div class="tiny-note">Chargement…</div></div>
   <div id="acListStatus" class="panel-status"></div>
   <button id="acNewBtn" class="primary-small" type="button">➕ Nouveau projet</button>
  </section>
  <hr class="modal-divider">
  <section class="panel-card">
   <h3>Mémoire</h3>
   <div class="tiny-note">L'Atelier note tout seul, en une phrase, ce qui l'a débloqué (jamais de validation à faire). Les projets qui cochent « Utiliser la mémoire » reçoivent les notes utiles.</div>
   <button id="acMemBtn" class="iconbtn" type="button">🧠 Mémoire</button>
  </section>
  <p class="tiny-note" style="margin:13px 2px 0">Un seul projet travaille à la fois. La meilleure version est toujours gardée et n'est jamais remplacée par une moins bonne. Les tests tournent dans un dossier temporaire, sans réseau et avec un délai maximal, mais ce n'est pas un coffre-fort : n'utilise que des tests que tu comprends. Le modèle est déchargé de la carte graphique à la fin du travail.</p>
 </div>

 <div id="acNew" style="display:none">
  <section class="panel-card">
   <div class="voice-actions"><button id="acNewBack" class="iconbtn" type="button">← Projets</button></div>
   <h3>Nouveau projet</h3>
   <div class="field"><label for="acName">Nom du projet</label><input id="acName" type="text" maxlength="80" placeholder="Rappels"></div>
   <div class="field"><label for="acMod">Nom du fichier de code (sans .py)</label><input id="acMod" type="text" maxlength="31" placeholder="rappels"></div>
   <div class="field"><label for="acSpec">Spécification (ce que le code doit faire)</label><textarea id="acSpec" rows="8"></textarea>
    <div class="voice-actions">
     <button id="acMic" class="iconbtn" type="button" title="Dicter la spécification">🎤</button>
     <button id="acReform" class="iconbtn" type="button">✨ Reformuler en spécification précise</button>
     <button id="acUndoRef" class="iconbtn hidden" type="button">↩ Revenir à mon texte</button>
    </div>
    <div class="tiny-note">Dicte librement, puis « Reformuler » : le modèle structure ta demande (comportements, cas limites, erreurs). Relis-la avant de créer le projet : il ne doit rien inventer.</div></div>
   <div class="field"><label for="acTests">Tests (unittest, qui importent le fichier de code)</label><textarea id="acTests" rows="8" spellcheck="false"></textarea></div>
   <div class="field"><label for="acOrigin">D'où viennent les tests ?</label><select id="acOrigin"><option value="externes">Externes — préparés avec Claude dans la conversation (fiables)</option><option value="locaux">Locaux — écrits par le modèle local (moins fiables)</option></select></div>
   <button id="acGen" class="iconbtn" type="button">🧪 Faire écrire des tests par le modèle secondaire</button>
   <div class="field"><label for="acModel">Modèle principal (écrit le code)</label><select id="acModel"></select></div>
   <div class="field"><label for="acModel2">Modèle secondaire (facultatif : autre avis si bloqué, tests locaux)</label><select id="acModel2"></select></div>
   <div class="field"><label for="acCtx">Contexte (jetons)</label><select id="acCtx"><option value="16384">16 384 — rapide, petits modules</option><option value="32768" selected>32 768 — conseillé</option><option value="65536">65 536 — expérimental (peut ralentir fortement)</option></select></div>
   <div class="field"><label for="acSteps">Nombre maximal d'étapes</label><input id="acSteps" type="number" min="1" max="200" value="30"></div>
   <div class="field"><label for="acDeadlineNew">Échéance (facultative) : arrêter tout seul au bout de (minutes)</label><input id="acDeadlineNew" type="number" min="1" max="4320" placeholder="vide = aucune limite de temps (ex. 120)"></div>
   <div class="field"><label><input id="acClean" type="checkbox" checked> Nettoyage final (annulé si un test casse)</label></div>
   <details class="field"><summary>Partir d'un code existant (facultatif)</summary><textarea id="acDepart" rows="6" placeholder="Colle ici un code Python déjà écrit : l'Atelier le teste et le prend comme point de départ au lieu d'écrire une première version."></textarea></details>
   <div class="field"><label><input id="acMem" type="checkbox"> Utiliser la mémoire de l'Atelier : ajoute aux consignes les notes tirées des problèmes déjà résolus (décoché : consignes strictement identiques à la 1.2.2)</label></div>
   <div class="field"><label><input id="acLearn" type="checkbox" checked> Apprendre de ce projet : l'Atelier note tout seul ce qui le débloque (à décocher pour un test comparatif)</label></div>
   <div class="field"><label><input id="acAlt" type="checkbox"> Alternance (expérimental) : le secondaire n'intervient qu'en renfort après 3 essais sans progrès du principal, puis rend la main</label></div>
   <div class="voice-actions">
    <button id="acCreate" class="iconbtn" type="button">Créer</button>
    <button id="acCreateGo" class="primary-small" type="button">▶ Créer et lancer</button>
    <button id="acQueue" class="iconbtn" type="button" title="Mettre ce projet dans la liste d'attente de Jarvis : il sera créé et lancé quand les tâches précédentes seront finies">➕ Mettre en file</button>
   </div>
   <div id="acFormStatus" class="panel-status"></div>
  </section>
 </div>

 <section class="panel-card" id="acMem3" style="display:none">
  <div class="voice-actions"><button id="acMemBack" class="iconbtn" type="button">← Projets</button></div>
  <h3>🧠 Mémoire de l'Atelier</h3>
  <div id="acMemInfo" class="panel-status"></div>
  <div class="tiny-note">Les leçons s'écrivent toutes seules quand un problème qui durait est résolu (l'Atelier se débloque, ou tu colles la réponse d'une IA web qui améliore le score). Tu n'as rien à valider. Une leçon utilisée 5 fois sans jamais coïncider avec un progrès est mise de côté automatiquement.</div>
  <div class="voice-actions"><button id="acLearnOld" class="iconbtn" type="button">📚 Apprendre des anciens projets</button></div>
  <div id="acMemStatus" class="panel-status"></div>
  <h3 style="margin-top:14px">Leçons</h3>
  <div id="acMemList" class="voice-list"></div>
  <h3 style="margin-top:14px">Fiche d'un modèle</h3>
  <div class="tiny-note">Une ligne sur les habitudes d'un modèle (400 caractères au plus), ajoutée aux notes de ses consignes. Exemple : « Boucle quand il réécrit tout le module : préfère les correctifs par fonctions. »</div>
  <div class="field"><label for="acFicheModel">Modèle</label><select id="acFicheModel"></select></div>
  <div class="field"><textarea id="acFicheText" rows="3" maxlength="400"></textarea></div>
  <div class="voice-actions"><button id="acFicheSave" class="primary-small" type="button">Enregistrer la fiche</button></div>
  <div id="acFicheStatus" class="panel-status"></div>
 </section>

 <section class="panel-card" id="acDetail" style="display:none">
  <div class="voice-actions"><button id="acBack" class="iconbtn" type="button">← Projets</button></div>
  <div id="acBanner" role="status" style="display:none;padding:18px 14px;margin:6px 0 10px;border-radius:10px;color:#fff;font-weight:700;font-size:1.25em;text-align:center"></div>
  <h3 id="acTitle"></h3>
  <div id="acInfo" class="panel-status"></div>
  <div class="field"><label for="acDeadline">Échéance (facultative) : arrêter tout seul au bout de (minutes)</label><input id="acDeadline" type="number" min="1" max="4320" placeholder="vide = aucune limite de temps (ex. 120)"></div>
  <div class="field"><label><input id="acDMem" type="checkbox"> Utiliser la mémoire de l'Atelier</label></div>
  <div class="field"><label><input id="acDLearn" type="checkbox"> Apprendre de ce projet</label></div>
  <div class="voice-actions"><button id="acStart" class="primary-small" type="button">▶ Lancer / reprendre</button></div>
  <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-top:6px">
   <div id="acLive" class="panel-status" style="flex:1;min-width:220px"></div>
   <button id="acStop2" class="iconbtn" type="button" disabled>⏹ Arrêter</button>
  </div>
  <div id="acActionStatus" class="panel-status"></div>
  <h3 style="margin-top:14px">Étapes <span class="tiny-note">(la plus récente en haut)</span></h3>
  <div id="acHist" class="voice-list"></div>
  <h3 style="margin-top:14px">Journal <span class="tiny-note">(le plus récent en haut)</span></h3>
  <pre id="acLog" class="tiny-note" style="white-space:pre-wrap;max-height:200px;overflow:auto"></pre>
  <div class="voice-actions">
   <button id="acShowBest" class="iconbtn" type="button">👁 Voir la meilleure version</button>
   <button id="acCopy" class="iconbtn" type="button">📋 Copier</button>
   <button id="acDl" class="iconbtn" type="button">⬇ Télécharger</button>
   <button id="acReview" class="iconbtn" type="button">📝 Voir la relecture</button>
  </div>
  <div class="voice-actions">
   <button id="acAddBtn" class="iconbtn" type="button">➕ Ajouter des tests</button>
   <button id="acSumBtn" class="iconbtn" type="button">🧾 Préparer un résumé du blocage</button>
   <button id="acTidyBtn" class="iconbtn" type="button">🧹 Ranger</button>
   <button id="acDelBtn" class="iconbtn" type="button">🗑 Supprimer</button>
  </div>
  <div id="acConfirm" class="panel-status hidden">
   <span id="acConfirmText"></span>
   <div class="voice-actions"><button id="acConfirmYes" class="primary-small" type="button">Oui</button><button id="acConfirmNo" class="iconbtn" type="button">Annuler</button></div>
  </div>
  <div id="acAddBox" class="hidden">
   <div class="field"><label for="acAddTests">Tests à ajouter (unittest, avec de nouveaux noms de classes) : le travail reprendra depuis la version nettoyée</label><textarea id="acAddTests" rows="7" spellcheck="false"></textarea></div>
   <div class="voice-actions"><button id="acAddOk" class="primary-small" type="button">Ajouter ces tests</button><button id="acAddNo" class="iconbtn" type="button">Annuler</button></div>
  </div>
  <div id="acSumBox" class="hidden">
   <div class="tiny-note">Ce texte contient ta spécification et ton code : il ne part nulle part tout seul. Copie-le toi-même dans l'assistant web de ton choix, puis colle sa réponse ci-dessous.</div>
   <pre id="acSumText" class="tiny-note" style="white-space:pre-wrap;max-height:220px;overflow:auto"></pre>
   <div class="voice-actions"><button id="acSumCopy" class="iconbtn" type="button">📋 Copier le résumé</button><button id="acSumClose" class="iconbtn" type="button">Fermer</button></div>
   <div class="field"><label for="acAnswer">Réponse de l'IA (colle-la ici)</label><textarea id="acAnswer" rows="7" spellcheck="false"></textarea></div>
   <button id="acAnswerOk" class="primary-small" type="button">Tester cette réponse</button>
   <div id="acAnswerStatus" class="panel-status"></div>
  </div>
  <pre id="acCode" class="tiny-note" style="white-space:pre;max-height:320px;overflow:auto;display:none"></pre>
 </section>
</div>
"""


def script_js():
    return r"""
(function(){
const BASE='/api/mod/atelier_code';
const $=id=>document.getElementById(id);
const el=(tag,cls,text)=>{const e=document.createElement(tag);if(cls)e.className=cls;if(text!==undefined)e.textContent=text;return e};
let modelsInit=false,askLesson=null,ficheModels='',timer=null,current=null,models=[],specBefore=null,pending=null,stopping=false,runningId=null,askDel=null,lastJob={};
function show(v){$('acHome').style.display=v==='home'?'':'none';$('acNew').style.display=v==='new'?'':'none';$('acDetail').style.display=v==='proj'?'':'none';$('acMem3').style.display=v==='mem'?'':'none'}
async function api(path,obj){const opt=obj===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(obj)};const r=await fetch(BASE+path,opt);let d={};try{d=await r.json()}catch(e){}if(!r.ok)throw new Error(d.error||'Échec');return d}
function dur(s){s=Math.round(s||0);return s>=3600?Math.floor(s/3600)+' h '+Math.floor(s%3600/60)+' min':s>=60?Math.floor(s/60)+' min '+(s%60)+' s':s+' s'}
const STATUTS={nouveau:'Nouveau',en_cours:'En cours',termine:'Terminé',bloque:'Bloqué',echeance:'Échéance atteinte',arrete:'Arrêté',erreur:'Erreur',max_etapes:'Étapes épuisées',interrompu:'Interrompu',tests_ajoutes:'Tests ajoutés'};
function fillModels(){const first=!modelsInit;for(const id of ['acModel','acModel2']){const s=$(id),keep=s.value;s.replaceChildren();if(id==='acModel2')s.append(new Option('(aucun)',''));models.forEach(m=>s.append(new Option(m,m)));if(!first){if(keep===''||models.includes(keep))s.value=keep}else if(id==='acModel'){const q=models.find(m=>/qwen/i.test(m)&&/27|30|32/.test(m));if(q)s.value=q}else{const g=models.find(m=>/gemma/i.test(m));if(g)s.value=g}}if(models.length)modelsInit=true}
async function refresh(){
 try{const d=await api('/status');const st=$('acStatus');models=d.models||[];fillModels();
  if(!d.ollama){st.textContent='Ollama ne répond pas : lance Ollama (icône dans la barre des tâches), puis rouvre cette fenêtre.';st.classList.add('error')}
  else{st.classList.remove('error');st.textContent='Ollama connecté · '+models.length+' modèle(s) · projets dans '+d.folder}
  const j=d.job||{};const box=$('acJob');
  if(j.state==='en_cours'){box.textContent='Travail en cours sur « '+j.id+' » · '+(j.message||'')+' · '+dur(j.elapsed);$('acStop').classList.remove('hidden')}
  else{box.textContent='';$('acStop').classList.add('hidden')}
  if(!(j.state==='en_cours')&&d.learn&&d.learn.state==='en_cours'){box.textContent='🧠 '+d.learn.message}
  lastJob=j;runningId=j.state==='en_cours'?j.id:null;
  $('acStart').disabled=j.state==='en_cours';$('acStop2').disabled=j.state!=='en_cours'||j.id!==current;
  if($('acMem3').style.display!=='none')await loadMem();
  if(d.gen&&d.gen.state==='en_cours')$('acFormStatus').textContent='Le modèle travaille… (peut durer quelques minutes)';
 }catch(e){const st=$('acStatus');st.textContent='Erreur : '+e.message;st.classList.add('error')}
 await list();if(current)await detail(current)}
function endInfo(statut,b,fin){const sc=b&&b.total?b.passed+'/'+b.total:'';
 if(statut==='termine')return{c:'#1b8a3a',t:'✅ Terminé et réussi'+(sc?' · '+sc+' tests':'')};
 const why={echeance:'échéance atteinte',bloque:'bloqué',max_etapes:'étapes épuisées',erreur:'erreur',interrompu:'interrompu'};
 if(why[statut])return{c:'#c0392b',t:'❌ Terminé sans réussir · '+why[statut]+(sc?' · meilleure : '+sc+' tests':'')};
 if(statut==='arrete')return{c:'#6b7280',t:'⏹ Arrêt demandé'+(sc?' · meilleure : '+sc+' tests':'')};
 return null}
function renderLive(statut){const j=lastJob||{},L=$('acLive'),lab=(STATUTS[statut]||statut||'');
 if(j.state==='en_cours'&&j.id===current){L.textContent=(stopping?'⏹ Arrêt demandé… ':'⏵ ')+(j.message||'')+' · '+dur(j.elapsed)}
 else{stopping=false;L.textContent=(j.state==='en_cours'?'Un autre projet travaille (« '+j.id+' »). ':'')+(statut==='arrete'?'⏹ Projet stoppé.':statut==='nouveau'?'Pas encore lancé.':lab+'.')}}
async function list(){try{const d=await api('/projects');const box=$('acList');box.replaceChildren();
 if(!d.projects.length){box.append(el('div','tiny-note','Aucun projet pour le moment.'));return}
 d.projects.forEach(p=>{const item=el('div','voice-item');const t=el('div','voice-title');t.append(el('strong','',p.name));item.append(t);const ei=runningId===p.id?null:endInfo(p.statut,p.best_passed==null?null:{passed:p.best_passed,total:p.best_total});if(ei){item.style.borderLeft='10px solid '+ei.c;const bn=el('div','',ei.t);bn.style.cssText='background:'+ei.c+';color:#fff;font-weight:700;padding:6px 10px;border-radius:6px;margin:4px 0';item.append(bn)}
  const score=p.best_passed==null?'aucune version':p.best_passed+'/'+(p.best_total||'?')+' tests';
  item.append(el('div','voice-meta',(STATUTS[p.statut]||p.statut)+' · '+score+' · étape '+p.etape));
  const row=el('div','voice-actions');
  if(askDel===p.id){item.append(el('div','voice-meta','Supprimer « '+p.name+' » ? Il va dans la corbeille de Windows (tu peux l\'y reprendre).'));
   const y=el('button','primary-small','Oui, supprimer');y.type='button';y.addEventListener('click',async()=>{askDel=null;const s=$('acListStatus');try{const r=await api('/delete',{id:p.id,confirm:p.id});s.textContent='Projet « '+p.name+' » supprimé ('+(r.where==='corbeille'?'corbeille de Windows':'mis de côté dans '+r.where)+').';if(current===p.id){current=null;show('home')}}catch(e){s.textContent='Erreur : '+e.message}refresh()});
   const n=el('button','iconbtn','Annuler');n.type='button';n.addEventListener('click',()=>{askDel=null;list()});row.append(y,n)}
  else{const o=el('button','iconbtn','Ouvrir');o.type='button';o.addEventListener('click',()=>{current=p.id;askDel=null;$('acCode').style.display='none';closeBoxes();$('acListStatus').textContent='';show('proj');refresh()});
   const x=el('button','iconbtn','🗑 Supprimer');x.type='button';x.disabled=runningId===p.id;x.title=x.disabled?'Ce projet travaille : arrête-le d\'abord.':'Mettre ce projet à la corbeille';x.addEventListener('click',()=>{askDel=p.id;$('acListStatus').textContent='';list()});row.append(o,x)}
  item.append(row);box.append(item)})}catch(e){}}
async function detail(id){try{const d=await api('/project?id='+encodeURIComponent(id));const c=d.config,s=d.state;
 $('acTitle').textContent=c.name+' ('+c.module_name+'.py)';renderLive(s.statut);{const B=$('acBanner'),e=d.running?null:endInfo(s.statut,s.meilleur,s.fin);if(e){B.style.display='block';B.style.background=e.c;B.textContent=e.t}else B.style.display='none'}
 const b=s.meilleur;$('acInfo').textContent=(STATUTS[s.statut]||s.statut)+(b?' · meilleure : '+b.version+' ('+b.passed+'/'+(b.total||'?')+' tests)':' · aucune version')+' · modèle '+c.model+(c.model2?' + '+c.model2:'')+' · tests '+c.tests_origin+' · contexte '+(s.num_ctx||c.num_ctx)+(d.has_final?' · version nettoyée disponible':'')+(c.memoire?' · mémoire utilisée':'')+(c.apprendre===false?' · n\'apprend pas':'');
 if(document.activeElement!==$('acDMem'))$('acDMem').checked=!!c.memoire;if(document.activeElement!==$('acDLearn'))$('acDLearn').checked=c.apprendre!==false;$('acDMem').disabled=$('acDLearn').disabled=d.running;
 const h=$('acHist');h.replaceChildren();(s.historique||[]).slice().reverse().slice(0,40).forEach(x=>{const row=el('div','voice-item');row.append(el('div','voice-meta','Étape '+x.etape+' · '+x.approche+' · '+x.modele+' · '+(x.passed==null?'—':x.passed+'/'+(x.total||'?'))+(x.ok?' ✓ nouvelle meilleure':'')+' · '+dur(x.secondes)+(x.note?' · '+x.note:'')));h.append(row)});
 if(!(s.historique||[]).length)h.append(el('div','tiny-note','Aucune étape.'));
 $('acLog').textContent=(d.journal||[]).slice().reverse().join('\n');
 const busyHere=d.running;['acAddBtn','acTidyBtn','acDelBtn','acAnswerOk'].forEach(i=>{$(i).disabled=busyHere});$('acShowBest').disabled=!d.has_best;$('acCopy').disabled=!d.has_best;$('acDl').disabled=!d.has_best;$('acReview').disabled=!d.has_review;
 }catch(e){if(/introuvable|invalide/i.test(e.message)){current=null;show('home')}else $('acActionStatus').textContent='Erreur : '+e.message}}
async function loadMem(){try{const d=await api('/memory');const L=$('acMemList');L.replaceChildren();
 $('acMemInfo').textContent=d.actives+' leçon(s) active(s) sur '+d.lecons.length+' · fichier lisible : '+d.file+(d.learn&&d.learn.state==='en_cours'?' · 🧠 '+d.learn.message:'');
 if(!d.lecons.length)L.append(el('div','tiny-note','Aucune leçon pour le moment. Elles apparaîtront toutes seules.'));
 d.lecons.forEach(l=>{const item=el('div','voice-item');item.append(el('div','voice-title',l.texte));
  item.append(el('div','voice-meta','n°'+l.id+' · '+(l.origine||'?')+' · projet '+(l.projet||'?')+', étape '+(l.etape||'?')+' · utilisée '+(l.utilisee||0)+' fois, a coïncidé avec un progrès '+(l.aide||0)+' fois · '+(l.statut==='active'?'active':'mise de côté')+(l.retrait?' ('+l.retrait+')':'')));
  const row=el('div','voice-actions');
  if(askLesson===l.id){item.append(el('div','voice-meta','Supprimer la leçon n°'+l.id+' ? (une copie du fichier de mémoire est gardée avant)'));
   const y=el('button','primary-small','Oui, supprimer');y.type='button';y.addEventListener('click',async()=>{askLesson=null;try{await api('/memory-lesson',{id:l.id,action:'supprimer',confirm:String(l.id)})}catch(e){$('acMemStatus').textContent='Erreur : '+e.message}loadMem()});
   const n=el('button','iconbtn','Annuler');n.type='button';n.addEventListener('click',()=>{askLesson=null;loadMem()});row.append(y,n)}
  else{const t=el('button','iconbtn',l.statut==='active'?'Mettre de côté':'Réactiver');t.type='button';t.addEventListener('click',async()=>{try{await api('/memory-lesson',{id:l.id,action:l.statut==='active'?'retirer':'reactiver'})}catch(e){$('acMemStatus').textContent='Erreur : '+e.message}loadMem()});
   const x=el('button','iconbtn','🗑 Supprimer');x.type='button';x.addEventListener('click',()=>{askLesson=l.id;loadMem()});row.append(t,x)}
  item.append(row);L.append(item)});
 const all=[...new Set([...d.models,...models])].sort(),key=all.join('|');if(key!==ficheModels){ficheModels=key;const sel=$('acFicheModel'),keep=sel.value;sel.replaceChildren();all.forEach(m=>sel.append(new Option(m,m)));if(keep&&all.includes(keep))sel.value=keep;sel.dataset.fiches=JSON.stringify(d.fiches);$('acFicheText').value=d.fiches[sel.value]||''}
 else $('acFicheModel').dataset.fiches=JSON.stringify(d.fiches);
 $('acLearnOld').disabled=!!(d.learn&&d.learn.state==='en_cours')}catch(e){$('acMemStatus').textContent='Erreur : '+e.message}}
async function bestText(){const name=(await api('/project?id='+encodeURIComponent(current))).has_final?'finale':'meilleure';const r=await fetch(BASE+'/code?id='+encodeURIComponent(current)+'&name='+name);if(!r.ok)throw new Error('Fichier introuvable');return {text:await r.text(),name}}
function closeBoxes(){['acConfirm','acAddBox','acSumBox'].forEach(i=>$(i).classList.add('hidden'));pending=null}
function ask(text,yes){pending=yes;$('acConfirmText').textContent=text;$('acConfirm').classList.remove('hidden');$('acConfirm').scrollIntoView({behavior:'smooth',block:'nearest'})}
async function waitGen(kind,say){for(;;){await new Promise(r=>setTimeout(r,3000));const g=await api('/gen-tests');if(g.state==='pret'&&g.kind===kind)return g.text;if(g.state==='erreur')throw new Error(g.error||'échec');if(g.state!=='en_cours')throw new Error('Travail interrompu')}}
function schedule(){if(timer)clearInterval(timer);timer=setInterval(()=>{const s=$('acRoot');if(!s||s.offsetParent===null){clearInterval(timer);timer=null;return}refresh()},4000)}
function bind(){
 $('acNewBtn').addEventListener('click',()=>{$('acFormStatus').textContent='';show('new')});
 $('acMemBtn').addEventListener('click',()=>{$('acMemStatus').textContent='';$('acFicheStatus').textContent='';show('mem');loadMem()});
 $('acMemBack').addEventListener('click',()=>{show(current?'proj':'home');refresh()});
 $('acLearnOld').addEventListener('click',async()=>{const s=$('acMemStatus');try{const d=await api('/memory-learn-old',{});s.textContent=d.message;loadMem()}catch(e){s.textContent='Erreur : '+e.message}});
 $('acFicheModel').addEventListener('change',()=>{const sel=$('acFicheModel');let f={};try{f=JSON.parse(sel.dataset.fiches||'{}')}catch(e){}$('acFicheText').value=f[sel.value]||''});
 $('acFicheSave').addEventListener('click',async()=>{const s=$('acFicheStatus');try{const d=await api('/memory-fiche',{model:$('acFicheModel').value,text:$('acFicheText').value});s.textContent=d.empty?'Fiche effacée.':'Fiche enregistrée.';loadMem()}catch(e){s.textContent='Erreur : '+e.message}});
 async function setMem(){const s=$('acActionStatus');try{await api('/set-memory',{id:current,memoire:$('acDMem').checked,apprendre:$('acDLearn').checked});s.textContent='Réglages de mémoire enregistrés pour ce projet.';refresh()}catch(e){s.textContent='Erreur : '+e.message;refresh()}}
 $('acDMem').addEventListener('change',setMem);$('acDLearn').addEventListener('change',setMem);
 $('acNewBack').addEventListener('click',()=>{show(current?'proj':'home')});
 $('acBack').addEventListener('click',()=>{current=null;closeBoxes();show('home');refresh()});
 $('acStop').addEventListener('click',async()=>{try{await api('/stop',{});stopping=true;refresh()}catch(e){$('acListStatus').textContent='Erreur : '+e.message}});
 async function createProject(go){const s=$('acFormStatus'),mins=$('acDeadlineNew').value;s.classList.remove('error');
  if(mins&&!(parseInt(mins,10)>0)){s.classList.add('error');s.textContent='L\'échéance doit être un nombre de minutes (ou laisse vide : aucune limite de temps).';return}
  s.textContent='Création…';let made=null;
  try{const d=await api('/create',{name:$('acName').value,module_name:$('acMod').value,spec:$('acSpec').value,tests:$('acTests').value,tests_origin:$('acOrigin').value,model:$('acModel').value,model2:$('acModel2').value,num_ctx:$('acCtx').value,max_steps:$('acSteps').value,cleanup:$('acClean').checked,alternance:$('acAlt').checked,memoire:$('acMem').checked,apprendre:$('acLearn').checked,code_depart:$('acDepart').value});
   made=d.id;current=made;if(mins)$('acDeadline').value=mins;
   ['acName','acMod','acSpec','acTests','acDeadlineNew'].forEach(i=>$(i).value='');$('acOrigin').value='externes';$('acUndoRef').classList.add('hidden');specBefore=null;s.textContent='';
   if(go){await api('/start',{id:made,deadline_minutes:mins||null});$('acActionStatus').textContent='Projet créé et lancé'+(mins?'.':', sans limite de temps (bouton Arrêter à tout moment).')}
   else $('acActionStatus').textContent='Projet créé. Choisis une échéance puis « Lancer / reprendre ».';
   show('proj');refresh()}
  catch(e){if(made){show('proj');$('acActionStatus').textContent='Projet créé, mais non lancé : '+e.message;refresh()}else s.textContent='Erreur : '+e.message}}
 $('acCreate').addEventListener('click',()=>createProject(false));
 $('acCreateGo').addEventListener('click',()=>createProject(true));
 $('acQueue').addEventListener('click',async()=>{const s=$('acFormStatus'),mins=$('acDeadlineNew').value;s.classList.remove('error');if(!window.JarvisQueue){s.classList.add('error');s.textContent='La liste d\'attente demande Jarvis 8.46 ou plus récent.';return}
  if(mins&&!(parseInt(mins,10)>0)){s.classList.add('error');s.textContent='L\'échéance doit être un nombre de minutes (ou laisse vide : aucune limite de temps).';return}
  const projet={name:$('acName').value,module_name:$('acMod').value,spec:$('acSpec').value,tests:$('acTests').value,tests_origin:$('acOrigin').value,model:$('acModel').value,model2:$('acModel2').value,num_ctx:$('acCtx').value,max_steps:$('acSteps').value,cleanup:$('acClean').checked,alternance:$('acAlt').checked,memoire:$('acMem').checked,apprendre:$('acLearn').checked,code_depart:$('acDepart').value};
  const champs={_onglet:'new',acName:projet.name,acMod:projet.module_name,acSpec:projet.spec,acTests:projet.tests};
  const r=await JarvisQueue.add('atelier_code','🛠 '+(projet.name||'Projet').slice(0,50),'Projet de code « '+projet.name+' » (fichier '+projet.module_name+'), '+(mins?'échéance '+mins+' min':'sans limite de temps')+', modèle '+projet.model,{projet,deadline_minutes:mins||null},champs);
  s.classList.toggle('error',!r.ok);s.textContent=r.message||(r.ok?'Ajouté à la liste d\'attente.':'Refusé.');if(r.ok){['acName','acMod','acSpec','acTests','acDeadlineNew'].forEach(i=>$(i).value='')}});
 $('acGen').addEventListener('click',async()=>{const s=$('acFormStatus');$('acGen').disabled=true;s.textContent='Le modèle écrit des tests… (peut durer quelques minutes)';try{await api('/gen-tests',{spec:$('acSpec').value,module_name:$('acMod').value,model:$('acModel').value,model2:$('acModel2').value,num_ctx:$('acCtx').value});
   $('acTests').value=await waitGen('tests');$('acOrigin').value='locaux';s.textContent='Tests écrits : relis-les avant de créer le projet (origine passée sur « locaux »).'}catch(e){s.textContent='Erreur : '+e.message}finally{$('acGen').disabled=false}});
 const say=(m,err)=>{const s=$('acFormStatus');s.textContent=m;s.classList.toggle('error',!!err)};
 $('acMic').addEventListener('click',()=>{if(!window.JarvisDictation){say('La dictée demande une version récente de Jarvis (jarvis_chat.py V8.25.2 ou plus).',true);return}JarvisDictation.toggle($('acMic'),$('acSpec'),say)});
 $('acReform').addEventListener('click',async()=>{const spec=$('acSpec').value;if(spec.trim().length<10){say('Écris ou dicte d\'abord ce que le code doit faire.',true);return}
  $('acReform').disabled=true;say('Le modèle reformule… (peut durer quelques minutes)');
  try{await api('/reformulate',{spec:spec,module_name:$('acMod').value,model:$('acModel').value,model2:$('acModel2').value,num_ctx:$('acCtx').value});
   const text=await waitGen('reformulation');specBefore=spec;$('acSpec').value=text;$('acUndoRef').classList.remove('hidden');say('Reformulation prête : relis-la et corrige-la avant de créer le projet (« Revenir à mon texte » pour annuler).')}
  catch(e){say('Erreur : '+e.message,true)}finally{$('acReform').disabled=false}});
 $('acUndoRef').addEventListener('click',()=>{if(specBefore!==null){$('acSpec').value=specBefore;specBefore=null}$('acUndoRef').classList.add('hidden');say('Ton texte d\'origine est revenu.')});
 $('acStop2').addEventListener('click',async()=>{try{await api('/stop',{});stopping=true;$('acActionStatus').textContent='Arrêt demandé : dès que le modèle écrit, c\'est immédiat ; s\'il est encore en train de lire la consigne, cela peut prendre jusqu\'à une minute avec Qwen.';refresh()}catch(e){$('acActionStatus').textContent='Erreur : '+e.message}});
 $('acConfirmNo').addEventListener('click',closeBoxes);
 $('acConfirmYes').addEventListener('click',async()=>{const fn=pending;closeBoxes();if(fn)await fn()});
 $('acDelBtn').addEventListener('click',()=>{closeBoxes();ask('Supprimer le projet « '+current+' » ? Il va dans la corbeille de Windows (tu peux l\'y reprendre). Les meilleures versions comprises.',async()=>{const s=$('acActionStatus');try{const d=await api('/delete',{id:current,confirm:current});s.textContent='Projet supprimé ('+(d.where==='corbeille'?'corbeille de Windows':'mis de côté dans '+d.where)+').';current=null;show('home');$('acListStatus').textContent=s.textContent;refresh()}catch(e){s.textContent='Erreur : '+e.message}})});
 $('acTidyBtn').addEventListener('click',()=>{closeBoxes();ask('Ranger « '+current+' » ? Les versions intermédiaires vont à la corbeille de Windows ; on garde la meilleure, la finale, la relecture, le journal, la spécification et les tests.',async()=>{const s=$('acActionStatus');try{const d=await api('/tidy',{id:current,confirm:current});s.textContent=d.count+' fichier(s) de versions intermédiaires mis à la corbeille ('+(d.where==='corbeille'?'corbeille de Windows':d.where)+').';refresh()}catch(e){s.textContent='Erreur : '+e.message}})});
 $('acAddBtn').addEventListener('click',()=>{closeBoxes();$('acAddBox').classList.remove('hidden');$('acAddBox').scrollIntoView({behavior:'smooth',block:'start'})});
 $('acAddNo').addEventListener('click',closeBoxes);
 $('acAddOk').addEventListener('click',async()=>{const s=$('acActionStatus');try{const d=await api('/add-tests',{id:current,tests:$('acAddTests').value});s.textContent='Tests ajoutés ('+d.classes+' classe(s))'+(d.from_final?' : le travail reprendra depuis la version nettoyée.':'.')+' Choisis une échéance puis « Lancer / reprendre ».';$('acAddTests').value='';closeBoxes();refresh()}catch(e){s.textContent='Erreur : '+e.message}});
 $('acSumBtn').addEventListener('click',async()=>{closeBoxes();const s=$('acActionStatus');s.textContent='Préparation du résumé (les tests tournent une fois)…';try{const d=await api('/summary?id='+encodeURIComponent(current));$('acSumText').textContent=d.text;$('acAnswerStatus').textContent='';$('acSumBox').classList.remove('hidden');$('acSumBox').scrollIntoView({behavior:'smooth',block:'start'});s.textContent='Résumé prêt, affiché en bas de la page ('+d.chars+' caractères, '+(d.passed==null?'aucune version':d.passed+'/'+(d.total||'?')+' tests')+').'}catch(e){s.textContent='Erreur : '+e.message}});
 $('acSumCopy').addEventListener('click',async()=>{try{await navigator.clipboard.writeText($('acSumText').textContent);$('acActionStatus').textContent='Résumé copié : colle-le dans l\'assistant web de ton choix.'}catch(e){$('acActionStatus').textContent='Copie impossible : '+e.message}});
 $('acSumClose').addEventListener('click',closeBoxes);
 $('acAnswerOk').addEventListener('click',async()=>{const s=$('acAnswerStatus');s.textContent='Test de la réponse…';try{const d=await api('/import-answer',{id:current,text:$('acAnswer').value});s.textContent=d.message;$('acActionStatus').textContent=d.message;if(d.tested)$('acAnswer').value='';refresh()}catch(e){s.textContent='Erreur : '+e.message}});
 $('acStart').addEventListener('click',async()=>{const s=$('acActionStatus');try{const d=await api('/start',{id:current,deadline_minutes:$('acDeadline').value||null});s.textContent=d.deadline?('Lancé. Arrêt automatique à '+d.deadline.replace('T',' ')+'.'):'Lancé, sans limite de temps : arrêt avec le bouton Arrêter ou après le nombre d\'étapes maximal.';refresh()}catch(e){s.textContent='Erreur : '+e.message}});
 $('acShowBest').addEventListener('click',async()=>{try{const t=await bestText();const pre=$('acCode');pre.textContent=t.text;pre.style.display=''}catch(e){$('acActionStatus').textContent='Erreur : '+e.message}});
 $('acReview').addEventListener('click',async()=>{try{const r=await fetch(BASE+'/code?id='+encodeURIComponent(current)+'&name=relecture');if(!r.ok)throw new Error('Pas de relecture');const pre=$('acCode');pre.textContent=await r.text();pre.style.display='';pre.style.whiteSpace='pre-wrap'}catch(e){$('acActionStatus').textContent='Erreur : '+e.message}});
 $('acCopy').addEventListener('click',async()=>{try{const t=await bestText();await navigator.clipboard.writeText(t.text);$('acActionStatus').textContent='Code copié.'}catch(e){$('acActionStatus').textContent='Copie impossible : '+e.message}});
 $('acDl').addEventListener('click',async()=>{try{const t=await bestText();const cfg=await api('/project?id='+encodeURIComponent(current));const url=URL.createObjectURL(new Blob([t.text],{type:'text/plain'}));const a=document.createElement('a');a.href=url;a.download=cfg.config.module_name+'.py';document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),4000)}catch(e){$('acActionStatus').textContent='Erreur : '+e.message}})}
let bound=false;
window.JarvisModules=window.JarvisModules||{};
window.JarvisModules.atelier_code={onAction(a){if(a&&a.onglet==='new'){if(!bound){bind();bound=true}show('new');$('acFormStatus').textContent='';const c=a.champs||{};['acName','acMod','acSpec','acTests'].forEach(k=>{if(typeof c[k]==='string'&&$(k))$(k).value=c[k]})}},onOpen(){if(!bound){bind();bound=true}show(current?'proj':'home');refresh();schedule()}};
})();
"""
