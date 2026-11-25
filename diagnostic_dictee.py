"""Diagnostic de la dictée de Jarvis.

Charge le modèle de dictée exactement comme Jarvis le fait, puis transcrit une seconde de silence, d'abord sur la carte NVIDIA
puis sur le processeur. Chaque étape est affichée avant d'être lancée : si le programme s'arrête net (bibliothèque CUDA défaillante),
la dernière ligne affichée désigne l'étape coupable. Rien n'est modifié, rien n'est envoyé hors de l'ordinateur,
sauf le téléchargement du modèle s'il manque (environ 1,5 Go).

Lancement conseillé : double-clic sur Diagnostic_Dictee.bat.
"""
import os
import re
import sys
import tempfile
import time
import traceback
import wave
from pathlib import Path

ICI = Path(__file__).resolve().parent


def etape(titre):
    print("\n== " + titre, flush=True)


def nom_du_modele():
    try:
        source = (ICI / "jarvis_chat.py").read_text(encoding="utf-8")
        return re.search(r'^WHISPER_MODEL_NAME = "([^"]+)"', source, flags=re.M).group(1)
    except Exception:
        return "medium"


def silence_wav(duree=1.0, frequence=16000):
    chemin = Path(tempfile.gettempdir()) / "jarvis_diagnostic_silence.wav"
    with wave.open(str(chemin), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(frequence)
        w.writeframes(b"\x00\x00" * int(duree * frequence))
    return chemin


def essai(nom, appareil, calcul):
    etape("Essai sur " + ("la carte NVIDIA" if appareil == "cuda" else "le processeur") + " (" + appareil + ", " + calcul + ")")
    from faster_whisper import WhisperModel
    try:
        print("Chargement du modele...", flush=True)
        debut = time.time()
        modele = WhisperModel(nom, device=appareil, compute_type=calcul)
        print("  charge en %.1f s" % (time.time() - debut), flush=True)
        print("Transcription d'une seconde de silence...", flush=True)
        debut = time.time()
        segments, _ = modele.transcribe(str(silence_wav()), language="fr", vad_filter=True)
        texte = " ".join(s.text.strip() for s in segments)
        print("  OK en %.1f s (texte : %r, vide = normal pour du silence)" % (time.time() - debut, texte), flush=True)
        return True
    except Exception:
        print("  ECHEC : la vraie erreur est ci-dessous.", flush=True)
        traceback.print_exc()
        sys.stdout.flush()
        return False


def main():
    try:
        sys.stdout.reconfigure(line_buffering=True)      # les messages et les erreurs restent dans l'ordre
    except Exception:
        pass
    nom = nom_du_modele()
    etape("Environnement")
    print("Python :", sys.version.split()[0], "-", sys.executable)
    for variable in ("HF_HOME", "HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE", "XDG_CACHE_HOME", "HF_HUB_OFFLINE"):
        print("%s = %s" % (variable, os.environ.get(variable, "(non defini)")))
    nvidia = [p for p in os.environ.get("PATH", "").split(os.pathsep) if "nvidia" in p.lower()]
    print("Dossiers NVIDIA dans le PATH :", len(nvidia))
    for p in nvidia:
        print("   ", p)
    try:
        import faster_whisper
        print("faster-whisper :", getattr(faster_whisper, "__version__", "version inconnue"))
        import av
        print("av (lecture audio) :", getattr(av, "__version__", "version inconnue"))
        import ctranslate2
        print("ctranslate2 :", ctranslate2.__version__, "- cartes vues par CTranslate2 :", ctranslate2.get_cuda_device_count())
    except Exception:
        print("Bibliotheques de dictee introuvables ou defaillantes :")
        traceback.print_exc()
        return
    etape("Modele de dictee : " + nom)
    try:
        from faster_whisper.utils import download_model
        print("Deja present sur cet ordinateur :", download_model(nom, local_files_only=True))
    except Exception as exc:
        print("Pas encore present (%s : %s)" % (type(exc).__name__, str(exc)[:200]))
        print("Il va etre telecharge (environ 1,5 Go) : patiente, cela peut prendre plusieurs minutes.", flush=True)
        try:
            from faster_whisper.utils import download_model
            print("Telecharge :", download_model(nom))
        except Exception:
            print("Telechargement impossible :")
            traceback.print_exc()
            return
    carte = essai(nom, "cuda", "float16")
    processeur = essai(nom, "cpu", "int8")
    etape("Resume")
    print("Carte NVIDIA :", "fonctionne" if carte else "ne fonctionne pas")
    print("Processeur   :", "fonctionne" if processeur else "ne fonctionne pas")
    if processeur and not carte:
        print("La dictee marchera sur le processeur (plus lente). Jarvis bascule seul sur le processeur si la carte echoue.")
    elif not processeur:
        print("La dictee ne marche sur aucun appareil : copie tout le texte ci-dessus.")


if __name__ == "__main__":
    main()
