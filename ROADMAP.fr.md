# Feuille de route

> English version: [ROADMAP.md](ROADMAP.md). Ce sont des **directions, pas des promesses** : rien de ce qui suit n'est construit sauf mention contraire,
> et l'ordre peut changer. Ce qui existe aujourd'hui est décrit dans [README.fr.md](README.fr.md), qui liste aussi les limites connues.

## 1. Un Jarvis plus agentique : des modules qui s'écrivent et se maintiennent seuls

La direction la plus importante. Les modèles d'IA changent toutes les quelques semaines ; un assistant local figé dans le temps vieillit vite. L'objectif est que Jarvis
**se tienne lui-même à jour en créant et en améliorant ses propres modules**, l'utilisateur gardant toujours la main.

Ce qui existe déjà et servirait de base :
* chaque capacité est un fichier de `modules/`, avec un contrat documenté et un **autotest** ;
* une nouvelle version de module qui échoue à son autotest est **refusée**, et les dernières versions saines sont conservées (retour automatique à une version saine) ;
* l'**Atelier de code** fait déjà une boucle écrire, tester, corriger avec des modèles locaux ;
* chaque action a un niveau d'autorisation et est journalisée.

Ce qui serait construit par-dessus :
* **Écrire un module à la demande ou face à un besoin qu'il détecte** (« je ne sais pas encore faire ça, voulez-vous que j'écrive un module ? ») : cahier des charges, code, tests, autotest, dans une zone de brouillon qui ne peut pas toucher aux modules en marche.
* **Suivre les nouveaux modèles** : sur demande (ou avec autorisation, à intervalle régulier), regarder ce qui sort pour l'environnement local (nouveaux modèles Ollama, de voix, d'image ou de vision),
  écrire ou adapter le module qui s'en servirait, et **le comparer au modèle actuel sur la propre suite de tests de Jarvis** avant de proposer un changement.
* **L'humain décide, toujours :** Jarvis montre ce qu'il veut ajouter ou modifier (une différence lisible), les tests lancés et leur résultat, puis attend l'accord. Il n'installe, ne télécharge un modèle ni ne remplace un module en silence ;
  la version précédente reste à un clic.
* **Limites honnêtes conservées :** un module est du code Python exécuté avec les droits de l'utilisateur ; un autotest est un contrôle de bon sens, pas une barrière de sécurité. Signature, catalogue de modules de confiance et bac à sable plus strict font partie de ce chantier.

Pistes agentiques liées :
* **Apprendre un logiciel précis** (un outil de CAO, un gestionnaire de photos) en cartographiant ses menus et boutons par leur nom, en lecture seule d'abord, puis le piloter avec plan, confirmation et vérification comme Jarvis le fait déjà pour Windows. Bien pour les programmes Windows classiques, partiel pour les interfaces que le programme dessine lui-même.
* **Une carte de capacités :** « Peux-tu faire ça ? » avec une réponse honnête : oui, pas encore et ce qui manque, ou interdit.
* **Se servir des sessions du navigateur de l'utilisateur** (avec autorisation) en plus du navigateur piloté, et des autorisations de clic site par site dans le Navigateur ; tout ce qui est sensible (banque, paiement, mots de passe) reste bloqué.
* **Modèles en ligne facultatifs :** permettre de brancher sa propre clé d'API pour un modèle en ligne, **désactivé par défaut**, pour que Jarvis reste 100 % local et gratuit sauf décision contraire de l'utilisateur.

## 2. Lire et comprendre ce qu'on donne à Jarvis

**Fait (V8.76 à V8.77), module `documents` :**
* **Glisser-déposer, coller (Ctrl+V) ou bouton 📎** dans le chat, avec une petite pastille (et un aperçu pour les images) au-dessus de la zone de saisie pour retirer un élément.
* **Documents :** texte, Markdown, CSV, JSON, code, Word, Excel, PowerPoint et PDF avec texte (le lecteur de PDF `pypdf` s'installe avec `Installer_lecture_PDF.bat` ou l'installateur) ; réponse à partir du contenu (résumé, points importants, question précise, erreurs). Le texte du fichier n'est donné au modèle que pour ce message et n'est jamais enregistré dans la conversation. Un document trop long est coupé avec un avertissement explicite.
* **Images et captures :** lues par un petit **modèle de vision local** via Ollama (`qwen3-vl:4b` par défaut, environ 3,3 Go ; `2b` et `8b` au choix). Jarvis ne le télécharge **qu'après votre « OK »** (« installe le modèle de vision »), suit le téléchargement dans le panneau des tâches en cours et relit la liste d'Ollama à la fin avant de dire que c'est prêt. La page réduit les grandes photos (1280 px) avant l'envoi. Sans le modèle, Jarvis dit qu'il ne peut pas voir l'image : il ne devine jamais. Un petit modèle peut se tromper : sa description est présentée comme telle.

**Reste à faire :**
* **PDF scannés** : ils demandent une reconnaissance de texte (OCR) et sont refusés avec un message clair pour l'instant.
* **Recherche par contenu** : retrouver et classer des fichiers sur tout le disque d'après ce qu'il y a *dedans* (index du texte, descriptions d'images), pas seulement d'après les noms.
* Mesurer le modèle de vision par rapport à la mémoire des petites cartes et proposer la bonne taille à l'installation.

## 3. Mieux sur les machines modestes

* Choisir le modèle de langage **selon la mémoire de la carte graphique à l'installation** (petite carte : modèle plus petit, dictée plus légère), en expliquant pourquoi.
* Une configuration minimale et une configuration recommandée mesurées sur de vraies machines, écrites dans le README.
* Afficher un **pourcentage d'avancement** approximatif sur chaque tâche en cours quand le moteur peut en fournir un.

## 4. Plus de matériel

* **Utiliser les autres ordinateurs du réseau.** Jarvis resterait installé sur **une seule machine principale**, seule porte d'entrée et seule interlocutrice de l'utilisateur. Il pourrait repérer les autres PC du réseau local et,
  si l'un d'eux a une carte graphique, **lui déléguer les gros travaux** (images, audio, voix, un modèle de langage plus gros). Un petit programme « worker » sur ces machines répondrait uniquement aux appels de la machine principale.
  Toujours sous le contrôle de l'utilisateur principal : il choisit quelles machines peuvent servir, voit ce qui est envoyé où et peut arrêter n'importe quelle tâche ; un plafond de charge par carte pour qu'aucune ne soit saturée ; les tâches réparties sur les cartes disponibles ;
  accès authentifié, limité au réseau local. Idée en option : joindre Jarvis depuis un téléphone en passant par la machine principale, protégé par un code PIN. Rien n'est construit aujourd'hui (Jarvis n'écoute que sur un seul PC, volontairement).
* **Cartes graphiques non NVIDIA :** porter les moteurs GPU (dictée, images SDXL, voix) vers les cartes AMD via DirectML, ROCm ou Vulkan. Rien n'est testé aujourd'hui.
* Prise en charge de la série RTX 50 (versions CUDA 12.8+) une fois testée.

## 5. La carte de l'ordinateur et les fichiers

* Mettre la carte à jour automatiquement (aujourd'hui : sur demande), inclure les disques USB et réseau, lire le contenu des fenêtres de l'Explorateur ouvertes.
* Trouver les doublons **visuellement proches** (la même photo redimensionnée), pas seulement identiques.
* Vérifier la capacité de la Corbeille avant les grosses suppressions.
* Une vue visuelle de la carte.

## 6. Améliorations par module

* **Écran :** attendre qu'une fenêtre ou un élément apparaisse ; piloter plus fiablement la barre des tâches et la recherche Windows.
* **Badge « licence commerciale » dans chaque module (règle fixe pour tout nouveau module).** Chaque module affiche, en gros à côté de son titre, s'il peut servir à un travail commercial. Un module qui n'a qu'un seul cas l'indique (« licence commerciale autorisée » ou « non autorisée ») ; un module qui a plusieurs moteurs ou modèles propose une case à cocher « Licence commerciale » : cochée, seuls les moteurs et modèles qui autorisent l'usage commercial restent disponibles. **Fait en V8.80 pour tous les modules** (badge ou case à côté de chaque titre, appliquée dans les modules Voix, Photo, Retouche, Atelier de code et Documents, déclarée par chaque module dans `MODULE["licence"]`) ; un nouveau module doit déclarer la sienne avant d'être livré.
* **Studio vocal :** essayer une seule phrase avant une longue narration (vérifier voix et prononciation en quelques secondes) ; lire un long texte ou document chapitre par chapitre (un audio par chapitre, on refait seulement un chapitre raté) ; gérer les extraits d'une voix.
* **Studio audio :** traitement par lot ; un modèle de séparation spécialisé pour les chansons difficiles.
* **Studio retouche :** détourage automatique et autres outils pratiques.
* **Studio photo :** sortie en 4K (aujourd'hui trois formats) avec une commande dans le chat, mise en file comme les autres tâches lourdes.
* **Atelier de code :** installable comme module depuis le chat.
* **Interface :** recherche de commandes par Ctrl+K, panneau latéral, option de démarrage avec Windows, options d'apparence.

## 7. Qualité et compréhension

* **Fait (V8.78) : noms mal dictés.** Les noms sont comparés par leur *son* (prononciation française) en plus des lettres : « qubitorent », « cubit torrent » ou « QB torrent » désignent tous qBittorrent. Un son proche est une piste, pas une preuve : Jarvis demande « C'est bien celle-là ? » et n'agit qu'après votre « oui », puis retient le nom. Reste à faire : le même rapprochement par le son pour les fichiers et les dossiers, et pour les noms entendus par le moteur vocal dans d'autres langues.
* **Réalisé (V8.81) : journal des erreurs, rapport de diagnostic et glisser-déposer.** Chaque module et chaque installateur laisse une trace lisible : les échecs d'une génération ou d'un traitement vont dans `jarvis_erreurs.jsonl`, les installateurs écrivent `jarvis_installation.log`, et la question « qu'est-ce qui est installé ? » (ou « rapport de diagnostic ») liste ce qui est vraiment présent — modèles Ollama, FFmpeg, moteurs, besoins propres à chaque module — et écrit `jarvis_rapport_diagnostic.txt` avec le dossier personnel et le nom d'utilisateur masqués, donc collable pour demander de l'aide. Un fichier déposé sur la page va dans le chat, ou dans le champ fichier du module ouvert (types acceptés vérifiés). La journalisation des installateurs et le dépôt depuis le vrai Explorateur Windows ne sont testés qu'en environnement simulé : le premier vrai essai sous Windows fait foi.
* **Réalisé (V8.82) : voix rangées par moteur, carnet dans les Paramètres, phrases utiles.** Dans Studio vocal, chaque voix appartient à un moteur (XTTS, non commercial, ou Chatterbox, commercial) : choisir un moteur ne montre que ses voix, une voix du mauvais moteur n'est jamais lue en silence, et « Copier vers Chatterbox » fait une copie volontaire (usage commercial seulement si les extraits sont ta voix ou libres de droits). Le carnet de mots a quitté Studio vocal pour ⚙ Paramètres (c'est un réglage de Jarvis, pas un outil). Un bouton « 🗝 Phrases » liste les phrases qui débloquent quelque chose ; on peut la compléter dans `phrases_utiles.json`.
* **Réalisé (V8.83) : pilotage minimal.** `MANUEL_OPERATEUR.md` dit à l'assistant quels journaux lire, dans quel ordre, et ce qu'il ne doit jamais faire (lire d'abord, pas de réparation silencieuse, aucune donnée personnelle, sauvegardes et `cmp` à chaque livraison). Le rapport de diagnostic relit maintenant les journaux mal encodés et range une ancienne erreur d'un journal inactif en information, pas en alerte. Pas de prise de contrôle à distance : il faudra d'abord une authentification et une confirmation par action.
* **Réalisé (V8.84) : Studio musique 0.1.0.** Compose une chanson ou un morceau instrumental avec ACE-Step 1.5 (MIT), en local sur la carte NVIDIA. Un menu « Qualité » en mots simples : « Rapide et fiable » (turbo + plan 0.6B), « Équilibré » (turbo + plan 1.7B, à tester sur 12 Go), « Précis » (SFT, installé à part). Le moteur est lancé pour chaque morceau puis arrêté, Qwen est déchargé avant. Morceaux temporaires tant qu'on ne sauvegarde pas. Installateur qui annonce le poids réel, vérifie les modèles et la carte, journal lisible. **Non vérifié sur une vraie carte** : le premier essai se fait sur le PC de l'utilisateur. Stable Audio 3.0 (licence communautaire) reste à venir, affiché comme « condition ».
* **Réalisé (V8.85) : Studio musique 0.2.0.** Deux zones indépendantes : le style (préréglages de genre en mots-clés anglais, « Aider à écrire le style » par Qwen, case Artiste ou groupe) et les paroles (« Aider à écrire les paroles » : Couplet / Refrain / Pont deviennent [Verse] / [Chorus] / [Bridge] sans toucher aux mots). Case « Laisser l'IA du moteur réécrire mon style » (cochée = comme avant). Fiche d'aide et conseil de durée (90 s ou plus pour un refrain). Les modes dont le téléchargement est incomplet sont détectés (fichier de poids présent, taille minimale, pas de reste `.incomplete`) et les installateurs reprennent un téléchargement interrompu. Seuls techno, rap et metal sont donnés comme validés par un vrai essai. **Pas encore vérifié** : le suivi réel de la voix masculine et du refrain avec les nouvelles balises ; la référence audio (Cover) reste à faire.
* **Réalisé (V8.85.1) : Studio musique 0.2.1.** Les morceaux sauvegardés se renomment dans Jarvis : un champ « Nom du morceau » (prérempli avec le style et la date) au moment de sauvegarder, et un bouton ✏ Renommer dans la liste. Noms sûrs pour Windows, jamais d'écrasement, jamais de chemin.
* **Réalisé (V8.86.0) : Studio musique 0.3.0.** (1) 🗑 Supprimer sur les morceaux sauvegardés, avec confirmation Oui/Non dans la page (pas de fenêtre du navigateur) : le fichier est déplacé dans un dossier `corbeille`, jamais détruit. (2) Deux menus « Manière de chanter » (couplets / refrains : rauque, agressive, puissante, hymne, murmurée, parlée, voix de tête, douce) appliqués par le bouton d'aide aux balises sans précision (`[Verse 1 - raspy vocal]`, `[Chorus - aggressive]`) ; les préréglages metal et rap les remplissent et montrent la forme exacte. (3) Chat/voix : « compose-moi une chanson… », « envoie le texte dans le Studio musique » atteignent le module avant Qwen (qui inventait une génération) ; le module remplit seulement les champs, rien ne démarre seul. « Écris-moi une chanson » (les paroles) reste pour Qwen.
* **Réalisé (V8.86.1) : Studio musique 0.4.0.** Le chat tient un court dialogue : après « compose-moi une chanson… » le Studio s'ouvre et se remplit, puis Jarvis pose une à une les questions qui manquent (paroles ou instrumental, voix, durée, qualité ; « comme d'habitude » accepte les valeurs par défaut), fait un récapitulatif et ne lance qu'après un « oui » donné juste après (tout autre message entre-temps l'annule ; 5 minutes au plus). Qwen peut écrire les paroles à la demande. Chaque morceau sauvegardé reçoit une fiche de résultat commune (`<nom>.json` : type, outil, demande, graine, parent) qui suit le morceau quand on le renomme ou le supprime, pour que d'autres outils puissent le reprendre plus tard.
* **Réalisé (V8.86.2) : bouton Copier.** Chaque réponse de Jarvis a un bouton 📋 Copier à côté de « Lire à voix haute » : il copie tout le texte de la réponse (même repliée), sans les marques de gras, mots intacts. Si le navigateur refuse l'accès au presse-papiers, le bouton le dit et ne prétend jamais avoir copié.
* **Réalisé (V8.86.3) : diagnostic du matériel (Assistant Windows 0.9.0).** « Fais un diagnostic du matériel » / « quels disques physiques j'ai ? » liste les disques PHYSIQUES (marque et modèle exacts, SSD NVMe / SSD / disque dur, capacité, santé annoncée par Windows, lettres de lecteur), la carte graphique, le processeur et la mémoire. Lecture seule, sans droits administrateur ; le numéro de série est masqué (4 derniers caractères) ; ce que Windows ne renvoie pas est écrit « non disponible », jamais deviné.
* **Réalisé (V8.86.4) : rapport du matériel lisible (Assistant Windows 0.9.1).** Un titre en gras par composant, seul sur sa ligne, détails dessous : disques physiques (une ligne chacun), carte graphique (modèle, mémoire, pilote et sa date), processeur (cœurs, threads, GHz), mémoire (total, puis une ligne par barrette : fabricant, référence, vitesse, emplacement), carte mère (fabricant, modèle, version et date du BIOS) et Windows (version, build). Le total de mémoire est maintenant juste (32 Go, unités informatiques, et non 34). Le rapport n'est jamais replié dans le chat.
* Un post-filtre qui attrape les affirmations fausses du modèle de langage (« c'est fait », « aucun doublon trouvé ») avant de les afficher.
* Une meilleure couche de compréhension fondée sur un petit modèle local pour ce que les règles ne reconnaissent pas.
* Studio d'images : image vers image et retouche à partir d'une image réelle ou générée (« modifie la tête »).
* Mettre en gras les chiffres importants dans davantage de réponses ; garder l'historique des images générées après un redémarrage.
* Étude de modèles de langage plus gros à mélange d'experts, et d'un moteur CUDA pour la séparation audio.

## 8. Installation et distribution

* Rejouer les installateurs voix, audio, photo et retouche sur une machine vierge.
* D'autres langues pour l'interface et la couche de compréhension (aujourd'hui : le français).
