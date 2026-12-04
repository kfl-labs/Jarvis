# Manuel d'exploitation de Jarvis (pour l'assistant qui l'aide à le diagnostiquer)

Ce manuel dit **quoi lire, dans quel ordre, et quoi ne jamais faire** quand l'utilisateur dit « Jarvis ne marche pas » ou « vérifie où on en est ». Version minimale (V8.83) : on **lit et on diagnostique**, on ne pilote pas Jarvis à distance. Aucune action sur la machine sans l'accord explicite de l'utilisateur.

## 1. Règles qui ne changent jamais
1. **Lire avant de corriger.** On ne propose un correctif qu'après avoir lu le journal concerné.
2. **Vérifié ≠ supposé.** Toujours séparer « vérifié ici (tests, simulation) » de « à essayer sur le vrai Windows ».
3. **Rien de personnel.** Ne jamais lire les conversations (`jarvis_chat.sqlite3`, `sauvegardes_conversations/`) sauf demande explicite. Ne jamais recopier un chemin personnel ni un nom d'utilisateur dans un dépôt public.
4. **Pas de réparation silencieuse.** On annonce la cause, la correction proposée, ce que ça touche ; on attend le « go ».
5. **Chaque fichier remplacé est sauvegardé** (`modules/_bon/`, `_bat_bon/`, `jarvis_chat_Vx.y.z_sauvegarde.py`) et **vérifié par `cmp`** après copie.
6. **Une cause absente du catalogue est « inconnue »**, jamais devinée.

## 2. Où lire (dans le dossier de Jarvis), par ordre d'utilité
| Fichier | Ce qu'il dit | Remarque |
|---|---|---|
| `jarvis_rapport_diagnostic.txt` | Bilan complet : installations par module, fin des journaux, Ollama, carte graphique, mémoire, disque, modules chargés, lenteurs, erreurs 24 h | Se génère en disant « rapport de diagnostic » ou « qu'est-ce qui est installé ? » ; **vérifier sa date** (en-tête) |
| `jarvis_erreurs.jsonl` | Échecs enregistrés (une ligne JSON par échec : où, quoi, quand) | Une annulation par Échap n'y figure pas |
| `jarvis_installation.log` | Résultat des installateurs (`.bat`, `install.ps1`) | Texte simple depuis la V8.82 |
| `jarvis_chatterbox_service.log`, `jarvis_tts_service.log` | Services de voix | Lire la fin seulement |
| `journal_pilote.log` (dossier du navigateur de pilotage) | Navigateur piloté | |
| `jarvis_diagnostic.jsonl` | Mesures de durée des réponses et de la dictée | |
| `jarvis_actions.log`, `jarvis_journal.jsonl` | Journal des actions et journal de preuves | Pour savoir ce que Jarvis a vraiment fait |
| `jarvis_chat.log` | Journal du serveur (très gros) | **Ne jamais le charger en entier** ; relire la fin |
| `feuille_de_route.md` | Historique des versions et règles du projet | À lire en début de session |

Le bilan de santé du chat (« bilan de santé ») donne la version et l'état des modules en une phrase.

## 3. Procédure
1. Demander (ou lire) le rapport récent ; si sa date est vieille, demander de redire « rapport de diagnostic ».
2. Lire `jarvis_rapport_diagnostic.txt`, puis `jarvis_erreurs.jsonl`, puis seulement le journal du module concerné.
3. Classer : ✔ rien à faire · ⚠ attention (carte graphique presque pleine, erreur récente) · ✘ problème · ℹ information. Une erreur dans un journal inactif depuis plus de 72 h est classée « ancienne » (info), pas alerte.
4. Écrire à l'utilisateur, en français, court : **ce qui marche, ce qui ne marche pas, la cause probable, la correction proposée**.
5. Après « go » : corriger dans le dépôt public, **porter sur la variante PC**, lancer les **tests ciblés** (les classes du module touché, pas la suite entière ; la suite complète seulement à un jalon), livrer avec sauvegardes, relire depuis le PC et comparer par `cmp`.
6. Dire à l'utilisateur ce qu'il doit essayer sur Windows et quel fichier je relirai ensuite.

## 4. Ce que ce manuel ne couvre pas (volontairement)
- Pas de prise de contrôle de Jarvis (cliquer, taper, lancer un `.bat` à sa place) : cela demandera d'abord une authentification et des confirmations par action.
- Pas de lecture continue : on lit sur demande, un fichier à la fois.

## 5. Phrases utiles côté Jarvis
Le bouton **🗝 Phrases** (à côté de l'ampoule) liste ce qu'on peut dire à Jarvis ; elle se complète dans `phrases_utiles.json`.
