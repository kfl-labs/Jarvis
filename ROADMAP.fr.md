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

* **Glisser-déposer / coller dans le chat** (fichiers, captures, texte), avec une petite pastille sous la zone de saisie pour retirer un élément.
* **Documents :** texte, Markdown, CSV, JSON, code, Word, Excel et PDF avec texte ; réponse à partir du contenu (résumé, points importants, question précise, erreurs). Un document trop long est coupé avec un avertissement explicite ; les PDF scannés demandent de la reconnaissance de texte et sont refusés avec un message clair pour l'instant.
* **Images et captures :** demande un modèle de vision local (à choisir et à mesurer), ajouté à l'installateur et vérifié par rapport à la mémoire de la carte.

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
* **Studio vocal :** essayer une seule phrase avant une longue narration (vérifier voix et prononciation en quelques secondes) ; lire un long texte ou document chapitre par chapitre (un audio par chapitre, on refait seulement un chapitre raté) ; gérer les extraits d'une voix.
* **Studio audio :** traitement par lot ; un modèle de séparation spécialisé pour les chansons difficiles.
* **Studio retouche :** détourage automatique et autres outils pratiques.
* **Studio photo :** sortie en 4K (aujourd'hui trois formats) avec une commande dans le chat, mise en file comme les autres tâches lourdes.
* **Atelier de code :** installable comme module depuis le chat.
* **Interface :** recherche de commandes par Ctrl+K, panneau latéral, option de démarrage avec Windows, options d'apparence.

## 7. Qualité et compréhension

* Un post-filtre qui attrape les affirmations fausses du modèle de langage (« c'est fait », « aucun doublon trouvé ») avant de les afficher.
* Une meilleure couche de compréhension fondée sur un petit modèle local pour ce que les règles ne reconnaissent pas.
* Studio d'images : image vers image et retouche à partir d'une image réelle ou générée (« modifie la tête »).
* Mettre en gras les chiffres importants dans davantage de réponses ; garder l'historique des images générées après un redémarrage.
* Étude de modèles de langage plus gros à mélange d'experts, et d'un moteur CUDA pour la séparation audio.

## 8. Installation et distribution

* Rejouer les installateurs voix, audio, photo et retouche sur une machine vierge.
* D'autres langues pour l'interface et la couche de compréhension (aujourd'hui : le français).
