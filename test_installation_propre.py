# -*- coding: utf-8 -*-
"""Test d'installation sur un DOSSIER VIDE (étape 3 du planning).

Copie ce que reçoit un nouvel utilisateur (jarvis_chat.py, modules, réglages d'exemple, scripts) dans un dossier neuf, lance Jarvis depuis ce dossier
avec un port libre et SANS Ollama, puis vérifie : démarrage, page, jeton, modules chargés, réponses locales, rien d'écrit hors du dossier,
aucun chemin personnel, arrêt propre. Aucune connexion Internet n'est nécessaire.

    python test_installation_propre.py            (depuis le dossier de Jarvis ; affiche un rapport et renvoie 0 si tout est bon)

Limites (dites honnêtement) : ce test n'installe pas les dépendances lourdes (faster-whisper, XTTS, diffusers) et ne remplace pas l'essai sur un
autre ordinateur ; il prouve que le programme lui-même démarre et se comporte proprement dans un dossier vierge.
"""
import http.client
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SOURCE = Path(__file__).resolve().parent
# ce qui est distribué : jamais les données, bases, journaux, sauvegardes (_bon) ni les tests
DIST_FILES = ["jarvis_chat.py", "jarvis_config.py", "jarvis_windows.py", "jarvis_sphere.py", "diagnostic_dictee.py", "config.example.json", "requirements.txt",
              "install.ps1", "uninstall.ps1", "start_jarvis.ps1", "README.md", "README.fr.md", "LICENSE", "jarvis.ico"]
DIST_DIRS = ["modules", "engines", "docs"]
PERSONAL = re.compile(r"[A-Za-z]:\\\\?Users\\\\?(?!<utilisateur>|Alex\b|Public\b|Default\b)[A-Za-z0-9_.\-]+|J:\\\\|/home/(?!alex\b)[a-z0-9_]+/", re.I)


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _copy_distribution(dst):
    for name in DIST_FILES:
        src = SOURCE / name
        if src.is_file():
            shutil.copy2(src, dst / name)
    for name in DIST_DIRS:
        src = SOURCE / name
        if src.is_dir():
            shutil.copytree(src, dst / name, ignore=shutil.ignore_patterns("__pycache__", "_bon", "*.pyc", "*.sqlite3*", "*.jsonl", "*.log"))
    for p in SOURCE.glob("*.bat"):
        shutil.copy2(p, dst / p.name)


def _get(port, path, token=None, method="GET", body=None, timeout=20):
    headers = {"Host": "127.0.0.1:%d" % port}
    if token:
        headers["X-Jarvis-Token"] = token
    if body is not None:
        headers["Content-Type"] = "application/json"
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    c.request(method, path, body=json.dumps(body) if body is not None else None, headers=headers)
    r = c.getresponse()
    data = r.read()
    c.close()
    return r.status, data


def run(keep=False, startup_timeout=90):
    """Renvoie (liste de (contrôle, ok, détail), dossier). Le dossier est supprimé sauf keep=True."""
    results = []

    def check(name, ok, detail=""):
        results.append((name, bool(ok), str(detail)))
        return ok

    root = Path(tempfile.mkdtemp(prefix="jarvis_installation_propre_"))
    inst = root / "Jarvis"
    inst.mkdir()
    data_root = root / "donnees"
    proc = None
    try:
        check("le dossier d'essai est vide au départ", not any(inst.iterdir()))
        _copy_distribution(inst)
        check("jarvis_chat.py copié", (inst / "jarvis_chat.py").is_file())
        port = _free_port()
        src = (inst / "jarvis_chat.py").read_text(encoding="utf-8")
        patched, n = re.subn(r"^PORT = 8765\b", "PORT = %d" % port, src, count=1, flags=re.M)
        check("port d'essai appliqué (la copie n'écoute pas sur 8765)", n == 1)
        (inst / "jarvis_chat.py").write_text(patched, encoding="utf-8")
        before = {p.relative_to(inst).as_posix() for p in inst.rglob("*")}

        env = dict(os.environ, JARVIS_DATA_ROOT=str(data_root), PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1", JARVIS_DIAGNOSTIC="0")
        env.pop("JARVIS_CONFIG", None)
        log_path = root / "sortie.txt"
        with open(log_path, "wb") as log:
            proc = subprocess.Popen([sys.executable, "-I", "jarvis_chat.py"] if os.name != "nt" else [sys.executable, "jarvis_chat.py"], cwd=str(inst), env=env,
                                    stdout=log, stderr=subprocess.STDOUT)
            token, page, t0 = None, b"", time.time()
            while time.time() - t0 < startup_timeout and proc.poll() is None:
                try:
                    st, page = _get(port, "/")
                    if st == 200:
                        m = re.search(rb'const JARVIS_TOKEN = "([^"]+)"', page)
                        token = m.group(1).decode() if m else None
                        break
                except OSError:
                    time.sleep(0.4)
        check("Jarvis démarre dans un dossier vide et répond", token is not None, "après %.1f s" % (time.time() - t0) if token else (log_path.read_text(encoding="utf-8", errors="replace")[-600:]))
        if token is None:
            return results, root

        check("la page d'accueil est complète", b"Jarvis" in page and b"conversationList" in page and len(page) > 50000, "%d octets" % len(page))
        st, body = _get(port, "/api/modules", token)
        mods = json.loads(body).get("modules", []) if st == 200 else []
        bad = [m.get("id") for m in mods if m.get("state") not in ("ok",)]
        check("tous les modules se chargent", st == 200 and len(mods) >= 8 and not bad, "%d modules ; en défaut : %s" % (len(mods), bad or "aucun"))
        st, body = _get(port, "/api/status", token)
        check("l'état d'Ollama est annoncé honnêtement quand il est absent", st == 200 and json.loads(body).get("ok") is False)
        st, _ = _get(port, "/api/status")
        check("sans jeton, les routes de données sont refusées", st == 403)
        st, body = _get(port, "/api/conversations/new", token, "POST", {})
        cid = json.loads(body)["conversation"]["id"] if st in (200, 201) else 0
        check("une conversation se crée (base de données neuve)", cid > 0)
        for phrase, needle in (("Quelle heure est-il ?", " h "), ("Quel jour sommes-nous ?", "Nous sommes le"), ("Où en est la carte graphique ?", "arte")):
            st, body = _get(port, "/api/chat", token, "POST", {"message": phrase, "conversation_id": cid}, timeout=60)
            reply = json.loads(body).get("reply", "") if st == 200 else ""
            check("réponse locale sans Ollama : « %s »" % phrase, st == 200 and needle in reply, reply[:80])
        st, body = _get(port, "/api/busy", token)
        check("rien n'est resté « en cours » après les réponses", st == 200 and json.loads(body).get("busy") == [])

        after = {p.relative_to(inst).as_posix() for p in inst.rglob("*")}
        created = sorted(after - before)
        outside = [c for c in created if not re.match(r"^(jarvis_chat\.sqlite3.*|jarvis_[a-z_]+\.(jsonl|log|json)|jarvis_chat\.log|modules/__pycache__.*|modules/_bon(/.*)?|__pycache__.*|data(/.*)?)$", c)]
        check("rien d'inattendu n'est écrit dans le dossier du programme", not outside, ", ".join(outside[:8]) or "seulement la base, les journaux et les copies de sécurité des modules (modules/_bon)")
        proc.terminate()
        try:
            proc.wait(timeout=15)
            clean = True
        except subprocess.TimeoutExpired:
            proc.kill()
            clean = False
        check("arrêt propre", clean)
        out = log_path.read_text(encoding="utf-8", errors="replace")
        sp = (SOURCE / "start_jarvis.ps1").read_text(encoding="utf-8-sig")
        sonde = re.search(r"function Jarvis-Repond \{(.*?)\n\}", sp, re.S)
        # le lanceur doit sonder une route SANS jeton (la page d'accueil) : /api/... répond 403 sans jeton
        check("le lanceur sonde une route sans jeton", bool(sonde) and "/api/" not in sonde.group(1) and 'Uri "$Url/"' in sonde.group(1))
        check("aucune erreur Python dans la sortie", "Traceback" not in out, re.findall(r"Traceback[^\n]*\n(?:.*\n){0,3}", out)[:1])
        check("aucun module « INDISPONIBLE » à l'affichage du démarrage", "INDISPONIBLE" not in out)
        # chemins personnels dans ce qui est distribué (code et modules)
        leaks = []
        for p in list(inst.glob("*.py")) + list((inst / "modules").glob("*.py")):
            for i, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                if PERSONAL.search(line) and "re.sub" not in line and "sample" not in line:
                    leaks.append("%s:%d" % (p.name, i))
        check("aucun chemin personnel dans le code distribué", not leaks, ", ".join(leaks[:6]))
        return results, root
    finally:
        if proc is not None and proc.poll() is None:
            proc.kill()
        if not keep:
            shutil.rmtree(root, ignore_errors=True)


def main():
    results, root = run()
    width = max(len(n) for n, _, _ in results)
    bad = 0
    for name, ok, detail in results:
        print(("  OK  " if ok else " ÉCHEC") + "  " + name.ljust(width) + ("   " + detail if detail and (not ok or len(detail) < 60) else ""))
        bad += 0 if ok else 1
    print("\n%d contrôle(s), %d échec(s)." % (len(results), bad))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
