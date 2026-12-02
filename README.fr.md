# Jarvis — assistant vocal et chat 100 % local et modulaire pour Windows 11

> English version: [README.md](README.md) · La suite : [ROADMAP.fr.md](ROADMAP.fr.md) · Conception : [docs/ARCHITECTURE.fr.md](docs/ARCHITECTURE.fr.md)

Jarvis est un assistant IA qui tourne **entièrement sur votre propre PC** : pas d'API en ligne, pas de compte, pas de clé, pas d'abonnement.
Vous lui parlez (à la voix ou au clavier) dans une page web locale ; il peut répondre, chercher, ouvrir et ranger des choses sur votre ordinateur,
écrire et tester du code, générer et retoucher des images, travailler le son, lire vos mails et piloter un navigateur, toujours avec des limites
vérifiables et une confirmation avant tout geste risqué.

## Ce que vous obtenez

* **Chat et voix.** Interface web locale sur `127.0.0.1:8765`, modèle de langage servi par [Ollama](https://ollama.com) (`qwen3:8b` par défaut),
  dictée avec faster-whisper, réponses lues à voix haute. Une couche de compréhension du français dicté (homophones, conjugaisons, plusieurs ordres dans une phrase)
  est couverte par environ 1 700 tests automatiques.
* **Modules**, chacun étant un seul fichier de `modules/`, tous commandables depuis le chat :
  * **Assistant Windows** et **Écran** : trouver des fichiers dans les dossiers autorisés, ranger, lire et piloter des fenêtres (côte à côte, volume, panneaux de configuration). Un nom mal dicté (« cubit torrent ») qui *se dit comme* une fenêtre ouverte ou une application installée est proposé en retour (« C'est bien qBittorrent ? ») et jamais exécuté sans votre « oui » ; le « oui » retient aussi le nom.
  * **Fichiers** : ranger un dossier par type (avec annulation), chercher des fichiers par nom.
  * **Carte** : cartographie vos disques fixes (en lecture seule, le contenu des fichiers n'est jamais lu), retrouve un dossier à partir d'un nom approximatif (« mon dossier images »),
    repère les doublons identiques et supprime les copies en trop après un plan et votre confirmation (vers la Corbeille, avec comparaison octet par octet avant).
  * **Atelier de code** : boucle écrire, tester, corriger avec des modèles locaux.
  * **Studio photo** et **Studio retouche** : images Stable Diffusion XL et retouche locale ; la carte graphique est libérée après chaque tâche.
  * **Studio audio** et **Atelier de coupe** : séparation voix / instrumental, transcription de chansons, coupe et normalisation de son ou de vidéo.
  * **Studio vocal** : profils de voix et voix clonée, avec **deux moteurs au choix** sur la ligne du haut de la page : XTTS-v2 (licence non commerciale) ou Chatterbox multilingue (licence MIT, usage commercial possible, avec un panneau d'émotion pour les voix expressives, par exemple de dessin animé). Un seul tourne à la fois. Tout se demande aussi dans le chat (« passe la voix sur Chatterbox », « mets la voix en dessin animé », « plus d'émotion », « expressivité à 1,2 », « langue de la voix en anglais »).
  * **Navigateur** : explore un site et vous guide vers une page, avec autorisations (Playwright / Chromium).
  * **Mails** : lire, résumer, trier, archiver, rédiger et envoyer (après votre vérification) avec les comptes Google et Microsoft que vous connectez vous-même.
  * **Documents** : glissez, collez (Ctrl+V) ou joignez (📎) dans le chat des fichiers texte, Markdown, CSV, JSON, code, Word, Excel, PowerPoint, PDF et des images ; Jarvis répond d'après leur contenu, jamais enregistré dans la conversation.
    Les images sont lues par un petit modèle de vision local (`qwen3-vl:4b` via Ollama) que Jarvis ne télécharge qu'après votre « OK » ; sans lui, Jarvis dit qu'il ne peut pas voir l'image au lieu de deviner.
* **Panneau « Tâches en cours ».** Tout ce qui travaille en arrière-plan (images, audio, carte, code…) apparaît dans un seul panneau, avec un bouton Arrêter.
* **Badge « licence commerciale » dans chaque module.** À côté de chaque titre, Jarvis dit en gros si le module peut servir à un travail commercial (« Accepte les licences commerciales » / « Ne peut pas être utilisé sous licence commerciale »). Un module qui a plusieurs moteurs ou modèles (Voix, Photo, Retouche, Atelier de code, Documents) propose une **case « Licence commerciale »** : cochée, seuls les moteurs et modèles dont la licence autorise l'usage commercial servent. Un moteur refusé n'est jamais remplacé en silence, et un modèle dont Jarvis ne connaît pas la licence est mis de côté tant que vous ne l'avez pas déclarée vous-même (dans la liste du Studio photo, ou dans le chat : « déclare le modèle X commercial »). Tout peut aussi se demander dans le chat (« coche la licence commerciale du studio vocal »). Votre choix reste sur votre PC (`jarvis_licences.json`).
* **Sécurité dès la conception.** Paiements et banque bloqués sans exception, mots de passe jamais lus ni tapés, captchas jamais résolus
  (Jarvis s'arrête et c'est vous qui le faites), suppressions vers la Corbeille après confirmation, rien de sensible en silence,
  et la carte graphique n'est jamais gardée occupée au repos.
* **Honnête par règle.** Quand Jarvis ne sait pas, il le dit au lieu de deviner.

## Configuration nécessaire

* Windows 11, prévoir au moins 15 Go d'espace disque libre pour la base (plusieurs Go de plus par studio optionnel), une connexion internet pour l'installation. Les téléchargements, les modèles et les fichiers temporaires restent sur le disque qui contient le dossier Jarvis (ou celui donné par `-DataRoot`), et l'installateur vérifie l'espace libre avant chaque studio. Seule exception : le modèle de langage, qu'Ollama range dans votre profil Windows (environ 5 Go).
* Une **carte graphique NVIDIA est recommandée**. Développé sur une RTX 3080 Ti (12 Go). Avec une petite carte (2 Go), tout s'installe et fonctionne,
  mais lentement : `qwen3:8b` (environ 5 Go) n'y tient pas et tourne surtout sur le processeur. Sur une machine modeste, choisissez un modèle plus petit (voir « Choisir un modèle »).
* Rien d'autre à préparer : l'installateur apporte Python 3.12 (via `winget`, intégré à Windows 11), Ollama et les modèles.

## Installation (environ 15 minutes avec la connexion de l'auteur, surtout des téléchargements)

1. Copiez le dossier du projet sur votre PC (un chemin court sans caractères spéciaux est préférable, par exemple `C:\Jarvis`).
2. **Double-cliquez sur `Installer_Jarvis.bat`.** Il pose d'abord quelques questions oui/non sur les studios optionnels (voix, audio, photo, retouche ; par défaut : non, appuyez simplement sur Entrée), puis tourne tout seul : attendez qu'il indique la fin. Windows peut ouvrir des fenêtres d'installation (Python, Ollama) : laissez-les finir.
   Il installe, en 6 étapes : Python et les bibliothèques de base, le modèle de dictée, votre dossier de données et vos réglages, Ollama et le modèle de langage,
   le navigateur piloté, puis le raccourci **Jarvis** sur le Bureau. Si une carte NVIDIA est détectée, les bibliothèques CUDA sont ajoutées.
3. **Double-cliquez sur le raccourci « Jarvis ».** Une petite fenêtre indique que Jarvis démarre (la première fois, jusqu'à une minute) et votre navigateur s'ouvre sur
   `http://127.0.0.1:8765`. Ne fermez pas cette petite fenêtre avant l'ouverture de la page.

Les studios optionnels (voix, audio, photo, retouche) sont lourds : l'installateur les propose au début, et vous pouvez les ajouter plus tard. Dans PowerShell, depuis le dossier du projet :

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Voix        # studio vocal (XTTS-v2, licence non commerciale à accepter)
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Chatterbox # studio vocal, second moteur (MIT, usage commercial possible ; environ 12 Go)
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Audio       # studio audio
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Photo       # génération d'images
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Retouche    # retouche
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Verifier    # ne change rien : indique ce qui est prêt
```

Autres options : `-Tout` (tout), `-VoixGpu` / `-AudioGpu` (moteurs pour carte graphique), `-DataRoot "D:\Jarvis_data"` (où vivent moteurs et données ;
par défaut : le dossier `data` du projet), `-Raccourci`, `-Navigateur`, `-Cuda`, `-SansModele`, `-SansDictee`. Relancer le script ne risque rien.

## Premiers pas

Au premier lancement, Jarvis commence par vous poser trois questions de réglage (prénom, Internet, ville) : répondez-y, ou dites « passer ». Puis essayez, à la voix ou au clavier : « Quelle est la météo de Nantes ? », « Ouvre la calculatrice », « Liste-moi tous mes disques », « Génère-moi l'image d'un phare au coucher du soleil »,
« Explore le site wikipedia.org ». En mode réflexion (dites « Réfléchissons à une idée »), demandez si quelque chose est faisable : Jarvis distingue
ce qu'il sait faire maintenant, ce qui demanderait quelque chose en plus, et ce qui est interdit.

## Réglages (aucune donnée personnelle dans le code)

Au tout premier lancement, Jarvis vous pose lui-même trois questions dans le chat : votre prénom, s'il peut chercher sur Internet de lui-même, et votre ville (pour la météo).
« passer » saute une question, « plus tard » arrête tout ; elles ne sont posées qu'une fois. Ensuite, chaque réglage se change en le disant : « appelle-moi <votre prénom> »,
« je ne m'appelle pas X, je m'appelle Y », « ma ville est Nantes », « coupe Internet » / « rallume Internet » ; « configuration de départ » repose les questions.
Ces réglages sont dans `jarvis_config.json` (jamais publié ; `config.example.json` montre sa forme). Autres réglages : `data_root` (dossier des données et moteurs), `model_dirs` (dossiers de modèles d'images existants, lus sur place)
et `search_roots` (dossiers que l'assistant Windows peut parcourir ; par défaut : votre dossier utilisateur). La météo fonctionne pour n'importe quelle ville ; si Jarvis ne sait pas où vous êtes, il le demande.

## Choisir un modèle

Le modèle de langage se règle dans les paramètres de Jarvis et est servi par Ollama. `qwen3:8b` est le modèle testé par défaut ; il demande une carte de 8 Go ou plus pour être confortable.
Sur une carte plus petite ou un portable, un modèle Qwen3 plus petit (par exemple `qwen3:4b` ou `qwen3:1.7b`, installé avec `ollama pull`) répond bien plus vite, avec des réponses moins fines.

## Désinstallation

Supprimer le dossier Jarvis ne suffit pas : quelques éléments vivent en dehors (les raccourcis « Jarvis », les modèles de dictée et de voix dans votre profil utilisateur, le modèle de langage et Ollama,
et Python 3.12 / FFmpeg si l'installateur les a ajoutés). **Double-cliquez sur `Desinstaller_Jarvis.bat`** : il commence par lister ce qu'il trouve avec les tailles, sans rien supprimer, puis demande oui/non pour chaque élément
(les éléments propres à Jarvis : oui par défaut ; les logiciels partagés comme Ollama, Python et FFmpeg : non par défaut, d'autres programmes peuvent s'en servir), vous demande de taper `SUPPRIMER` pour confirmer, et supprime enfin le dossier Jarvis lui-même quand vous fermez la fenêtre.
Les suppressions sont définitives (pas de Corbeille). `Desinstaller_Jarvis.bat -Simulation` affiche seulement la liste ; `Desinstaller_Jarvis.bat -Tout` répond oui à tout pour un retour à zéro complet.

## L'évaluer en cinq minutes

1. Installez-le (voir « Installation »), puis lancez `install.ps1 -Verifier` pour voir ce qui est prêt.
2. Démarrez Jarvis, ouvrez `http://127.0.0.1:8765` et essayez les exemples de « Premiers pas ».
3. Facultatif, pour les développeurs : `python -m unittest test_comprehension` (environ 17 minutes ; les tests du navigateur demandent Playwright + Chromium, installés par l'installateur),
   et `python test_installation_propre.py` (démarre Jarvis dans un dossier vide et vérifie son comportement).

## Limites connues

* **Matériel :** développé sur une seule RTX 3080 Ti (12 Go). Les autres cartes ne sont pas testées (la série RTX 50 demande des versions CUDA 12.8+). Les moteurs GPU (dictée, images SDXL, voix)
  sont spécifiques à CUDA aujourd'hui ; le studio audio a aussi un moteur DirectML indépendant du fabricant. Sans carte NVIDIA, la dictée et la voix passent sur le processeur et les studios d'images sont inutilisables.
  Un essai sur un portable de 2018 (GTX 960M, 2 Go) a installé correctement mais était très lent. Le portage vers AMD et d'autres cartes reste à faire (voir [ROADMAP.fr.md](ROADMAP.fr.md)).
* **Installation :** l'installation de base et du navigateur a été rejouée sur un portable vierge ; les installateurs des studios voix, audio, photo et retouche n'ont **pas encore** été rejoués sur une machine vierge. **Chatterbox** (V8.79) est couvert par les tests automatiques du projet avec un moteur simulé ; son installation réelle (PyTorch 2.6.0 + téléchargement du modèle) n'avait **pas** été exécutée sur un vrai Windows par l'auteur à la publication de cette version. L'installateur ne marque le moteur comme installé qu'après le chargement réel du modèle, sinon Jarvis continue avec XTTS. Les cartes RTX série 50 ne sont pas gérées par PyTorch 2.6.0 : l'installateur prend alors un PyTorch récent, non testé.
* **Navigateur piloté :** une requête lancée par la page précédente à la milliseconde exacte d'un changement de site peut échapper au filtre (environ 1 fois sur 12 lors d'un test de charge). Documenté, journalisé, couvert par un second signal, non éliminé.
* **Carte et doublons :** Jarvis ne supprime jamais un fichier de plus de 4 Gio (à faire à la main) ; la suppression va à la Corbeille et se restaure depuis celle-ci. Le comportement réel de Windows pour le placement des fenêtres côte à côte et pour l'appel à la Corbeille a été testé par des appels simulés sous Linux puis utilisé sur un vrai PC : signalez toute anomalie.
* **Services en ligne** (recherche de ville, estimation par adresse IP) et service de localisation de Windows : couverts par des tests simulés, pas exercés contre les vrais services dans la suite automatique.
* **Langue :** la couche de compréhension vise des commandes dictées en français ; l'interface et les réponses sont en français.
* **Un module est du code Python exécuté avec vos droits :** n'ajoutez que des modules en qui vous avez confiance (voir [docs/ARCHITECTURE.fr.md](docs/ARCHITECTURE.fr.md)).
* **Les modèles gardent leur propre licence :** XTTS-v2 est non commercial (vous l'acceptez pendant l'installation de la voix) ; Chatterbox est sous licence MIT (usage commercial permis ; ses audios portent un filigrane inaudible PerTh que Jarvis ne retire pas). La licence d'une *voix clonée* est un autre sujet : il faut avoir le droit d'utiliser la voix de départ. Vérifiez chaque modèle avant tout usage commercial.
* **L'information « licence commerciale » est une aide, pas un avis juridique :** la licence de chaque moteur intégré a été relevée dans son texte (Qwen3 Apache 2.0, Whisper MIT, Chatterbox MIT, XTTS-v2 non commercial, Stable Diffusion XL CreativeML Open RAIL++-M avec restrictions d'usage ; la licence du modèle de séparation vocale vient de sources secondaires et s'affiche avec une condition). Vos propres modèles sont « inconnus » tant que vous ne les avez pas déclarés, et votre déclaration est la vôtre : Jarvis ne la vérifie pas. Un morceau, une voix ou une image de départ demandent leurs propres droits. La règle a été testée avec des moteurs simulés et dans un vrai Chromium sans fenêtre ; elle n'avait **pas** été essayée sur le PC Windows de l'auteur à la publication de cette version.

## Licence

Jarvis est publié sous **GNU GPL v3** (voir [LICENSE](LICENSE)) : vous pouvez l'utiliser, le modifier et le redistribuer, à condition que les versions modifiées que vous distribuez restent sous la même licence, avec leur code source.
Les modèles et moteurs installés séparément (Ollama, Whisper, SDXL, XTTS-v2…) gardent leurs propres licences ; XTTS-v2 est non commercial, Chatterbox est sous licence MIT.
