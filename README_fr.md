🇬🇧 [English](README.md) | 🇫🇷 Français

# Synchro Proton Drive via CLI officiel (Linux)

> **Mise à jour vers la version bidirectionnelle : à lire si vous avez adapté l'application.**
> Cette version change la mécanique interne. Si vous utilisez l'application telle quelle, rien n'est à faire : la mise à jour se fait seule, vos mappings gardent leur état, et une fenêtre vous présente les nouveautés au premier lancement.
> Une protection à connaître : le **garde-fou de suppression de masse** refuse un passage qui enverrait à la corbeille au moins 20 éléments et plus de la moitié d'un dossier. Une installation neuve démarre avec lui allumé. Une installation mise à jour depuis une version antérieure le garde tel qu'il était, éteint si vous ne l'aviez pas allumé, jusqu'à ce que vous le changiez dans ⚙ Configuration.
> En revanche, lisez « [Mise à jour depuis une version antérieure](#mise-à-jour-depuis-une-version-antérieure) » avant de mettre à jour si vous avez modifié le code, si un script à vous lit ou écrit le fichier cache (`~/.proton-drive-sync/cache/*.cache`), ou si plusieurs comptes partagent un NAS. Le cache quitte ce fichier pour la base de synchronisation. Un retour à une version antérieure reste possible avec `--export-cache-json`.

**Deux modes, au choix pour chaque mapping.**

- **Envoi** (par défaut) : sauvegarde à sens unique. Le logiciel envoie vos
  dossiers locaux **vers** Proton Drive, et rien d'autre : il ne télécharge rien
  et ne réconcilie pas les deux côtés. Ce qui est changé directement sur Proton
  Drive ne revient pas sur votre machine, et sera écrasé au passage suivant si le
  fichier local a changé.
- **Bidirectionnel** (dossiers seulement, **expérimental**) : synchronisation
  dans les deux sens. Ce qui change d'un côté est reporté de l'autre. Les
  changements faits sur Proton sont repérés par la **sonde des événements**, un
  petit programme à installer en plus du CLI. Sans elle, les mappings
  bidirectionnels restent en pause, et l'envoi fonctionne comme avant.

> **Pour lancer l'application :** `python3 proton_mapping_editor.py`
>
> C'est le **seul** script à exécuter : il ouvre l'éditeur de mappings, d'où tout
> se pilote (synchro, amorçage, planification, temps réel, configuration). Les
> autres fichiers `.py` du dossier sont des modules internes — le moteur, les
> watchers, les gestionnaires de services — appelés par l'application, jamais
> directement par vous.
>
> Au premier lancement, l'**assistant de démarrage** s'ouvre et vous mène, étape par
> étape et en vérifiant chacune, jusqu'au système qui n'attend plus que vos
> mappings : CLI, connexion à Proton, sonde des événements, NAS éventuel (avec les
> deux commandes à lancer sur le NAS), planification et temps réel. Il se rouvre ensuite par le bouton
> « Assistant de démarrage… » de l'éditeur.

Ce document a deux parties. La première dit ce que fait l'application, comment
l'installer et comment s'en servir. La seconde, le [guide technique](#partie-2--guide-technique),
décrit le fonctionnement interne pour qui veut le comprendre, l'adapter ou y
contribuer.

---

# Partie 1 — Présentation

## Captures d'écran

L'éditeur de mappings — la fenêtre principale : dossiers à synchroniser, exclusions par mapping, la zone de sortie partagée, et les commandes de lancement. Un mapping bidirectionnel affiche `Dossier ⇄` dans la colonne *Type*. Les captures sont celles de l'interface en anglais.

![Éditeur de mappings](docs/images/mappings-editor.png)

La colonne *Suivi* dit, pour un mapping d'envoi de type dossier, si la sonde des événements suit son côté Proton : ✅ chaque dossier du mapping a été lu depuis que le flux d'événements est suivi, et un changement fait sur Proton sera donc vu ; ⏳ des dossiers restent à vérifier ; — sans objet (mapping fichier ou bidirectionnel, ou pas de sonde). C'est un état, pas une alerte. Une ligne surlignée a des changements faits sur Proton par autre chose que cette application : *🔎 Changements sur Proton…* les liste.

Le bas de la fenêtre sépare deux types d'action, parce qu'ils n'obéissent pas aux mêmes options :

- **Cache** — *Amorcer le cache* et *Réinitialiser le mapping*. Ce sont **toujours des passages réels**, pilotés par la configuration propre à chaque mapping ; l'option *Test (dry-run)* ne s'y applique **pas**, car le cache ne peut être armé que par une vraie synchronisation. L'encadré a son propre bouton *Arrêter*.
- **Synchronisation manuelle** — *Lancer la synchro*, avec les options qui n'agissent que sur elle : *Test (dry-run)*, *Propager suppressions*, et les options avancées.

La zone de sortie est commune aux deux : c'est pourquoi ses contrôles d'affichage (*Erreurs seules*, *Effacer la sortie*) se trouvent avec la sortie elle-même.

La fenêtre d'un mapping. *Mode de synchro* choisit entre *Envoi* et *Bidirectionnel* (dossiers seulement) ; en *Bidirectionnel*, la propagation des suppressions joue dans les deux sens.

![Fenêtre d'un mapping en mode bidirectionnel](docs/images/edit-mapping-twoway.png)

*🔎 Changements sur Proton…* — pour un mapping d'envoi : ce qui a été ajouté, modifié, renommé ou retiré sur Proton par autre chose que cette application. Le passage suivant remet Proton en accord avec les fichiers d'ici. *Dossiers non vérifiés* compte les dossiers qui n'ont pas été relus depuis que le flux d'événements est suivi ; *🔍 Vérifier ces dossiers* les relit tous une fois, après quoi le mapping affiche ✅ dans *Suivi*.

![Changements sur Proton](docs/images/changes-on-proton.png)

Enregistrer un mapping d'envoi avec suppression dont le dossier Proton contient déjà quelque chose : l'éditeur lit ce dossier une fois et liste ce que le premier passage mettrait à la corbeille de Proton, puis les sous-dossiers présents des deux côtés, dont le contenu n'a pas été vérifié. Trois choix : *Activer quand même*, *Enregistrer sans la suppression*, *Revenir*.

![Contenu déjà sur Proton](docs/images/content-already-on-proton.png)

L'étape *Sonde des événements* de l'assistant de démarrage : installer la sonde, la connecter, et vérifier qu'elle est à la version attendue et connectée au même compte que le CLI.

![Assistant de démarrage, étape de la sonde](docs/images/assistant-probe.png)

La fenêtre Temps réel : état des démons, délais, état du NAS, et le journal d'événements en direct.

![Fenêtre Temps réel](docs/images/real-time.png)

La fenêtre Planification (le timer systemd) :

![Fenêtre Planification](docs/images/schedule.png)

Le dialogue de configuration — le fichier de réglages utilisé, le compte Proton (le CLI et la sonde des événements ont chacun leur propre session), chemin du CLI et réglages d'envoi, le garde-fou de suppression de masse, langue de l'interface, réglages NAS, extensions de fichiers, barre des tâches, et le lanceur d'application (menu d'applications et/ou raccourci sur le bureau, ouvrant l'éditeur vide ou sur le fichier de mappings courant) :

![Dialogue de configuration](docs/images/configuration.png)

---

## Ce que fait l'application

**Le point de départ : le CLI officiel.** Proton publie pour Proton Drive un outil
en ligne de commande officiel (`proton-drive`), disponible sur Linux, macOS et
Windows. Ce n'est **pas** un moteur de synchronisation : c'est un outil d'opérations
unitaires (envoyer, lister, créer un dossier, mettre à la corbeille), fait pour être
appelé depuis des scripts. Proton prépare un client Linux officiel, d'abord sous la
forme d'un démon sans interface ; il n'est pas encore disponible.

**Ce que l'application y ajoute.** Un moteur Python (`proton_sync.py`) décide quoi
envoyer en comparant chaque fichier à sa copie sur Proton, comme le ferait
`robocopy /MIR` : seuls les fichiers nouveaux ou modifiés partent, et un cache
local évite de relire Proton pour les dossiers qui n'ont pas changé. Autour de ce
moteur :

- **Une interface graphique** (`proton_mapping_editor.py`) pour décrire les dossiers à
  synchroniser (les *mappings*), lancer les passages, et régler tout le reste. Chaque
  option a sa case ou son champ, avec une aide en langage courant : rien n'exige
  d'éditer un fichier à la main.
- **Le miroir, au choix par mapping.** Par défaut un mapping est additif : rien n'est
  jamais supprimé sur Proton. Autorisé, il propage les suppressions locales vers la
  corbeille de Proton, derrière plusieurs garde-fous (montage réseau vivant,
  dossiers d'arrivée partagés entre mappings, suppression de masse).
- **Le temps réel.** Des watchers inotify repèrent un changement dès qu'il se produit
  et le moteur ne traite que le dossier concerné, en quelques dizaines de secondes.
- **La planification.** Un timer systemd lance un passage complet, qui sert de filet
  derrière le temps réel.
- **Un NAS optionnel.** Les dossiers peuvent être sur le poste ou sur un NAS monté en
  NFS. Un watcher tourne alors sur le NAS pour voir ce qui y est écrit directement.
  Sans NAS, l'application fonctionne en *mode local seul* ; un NAS injoignable ne
  suspend que ses propres mappings.
- **La sonde des événements**, décrite ci-dessous, et avec elle le **mode
  bidirectionnel**.
- **Une icône dans la barre des tâches**, qui signale ce qui demande votre attention :
  session Proton expirée, dossier illisible, scripts du NAS à mettre à jour.
- **La mise à jour du code sans relance manuelle** : les programmes du poste se
  relancent d'eux-mêmes sur les nouveaux fichiers.
- **Six langues** : anglais, français, allemand, espagnol, italien et portugais.

**La sonde des événements.** Proton tient, pour chaque compte, un flux d'événements :
la liste de ce qui a été créé, modifié, déplacé ou retiré sur le Drive. Le CLI s'en
sert pour tenir son propre cache, mais ne l'expose par aucune commande. La sonde
(`proton-sync-events`) est un petit programme construit à partir des sources
officielles du SDK de Proton Drive, celles-là mêmes du CLI, qui lit ce flux. Elle
est en lecture seule sur le Drive et a sa propre session, distincte de celle du CLI.
Ce dépôt la fabrique et la publie, et l'application l'installe d'un clic. Elle
apporte :

- **le mode bidirectionnel** : savoir ce qui a changé sur Proton sans relire tout le
  Drive à chaque passage, ce qui rendrait la synchronisation dans les deux sens
  beaucoup trop lente ;
- **pour les mappings d'envoi**, le signalement de ce qui a été changé sur Proton par
  autre chose que l'application (l'interface web, un téléphone), que le passage
  suivant remet en accord avec les fichiers d'ici ;
- **la détection d'un dossier Proton disparu, mis à la corbeille ou déplacé**, qui
  arrête le mapping concerné au lieu de tout renvoyer en silence.

Sans la sonde, l'envoi fonctionne comme avant ; seuls le bidirectionnel et ces
signalements manquent.

---

## Installation

### Prérequis

- **Linux** avec une session graphique et un trousseau de secrets
  (`org.freedesktop.secrets` : le trousseau GNOME, actif par défaut sur Linux Mint,
  Ubuntu et la plupart des bureaux). Le CLI et la sonde y gardent leurs sessions.
- **Python 3** avec Tkinter (`python3-tk`).
- **`pyinotify`** (`sudo apt install python3-pyinotify`) sur toute machine qui
  surveille des dossiers, pour le temps réel.
- Pour l'icône de la barre des tâches : `python3-gi` et `gir1.2-xapp-1.0`, déjà
  présents sur Linux Mint.

Téléchargez le dossier de l'application, placez-le où vous voulez, et lancez
`python3 proton_mapping_editor.py`. L'assistant de démarrage s'occupe du reste ;
les sections qui suivent disent ce qu'il fait et comment le faire à la main.

### Le CLI Proton Drive

**Téléchargement officiel** : <https://proton.me/download/drive/cli/index.html>

**Version de CLI testée : 0.9.0.** Le comportement du CLI change d'une version à
l'autre, et seule celle-ci a été validée. L'application vérifie la version installée
au démarrage et avertit si elle diffère (antérieure *ou* postérieure), en proposant
de quitter pour installer la version testée. Le moteur, qui tourne aussi sans
surveillance depuis les timers, se contente d'une ligne d'avertissement et
n'interrompt jamais un passage.

L'application cherche le binaire dans cet ordre :

1. la variable d'environnement `PROTON_DRIVE_CLI`, si elle est définie ;
2. le champ « Chemin du binaire proton-drive » de ⚙ Configuration ;
3. `<dossier de l'application>/proton-drive`, si ce fichier est exécutable ;
4. la commande `proton-drive`, si elle est installée sur le système (`PATH`).

Le plus simple est de déposer le binaire à côté de l'application. Si vous changez
son chemin après avoir installé la planification ou le temps réel, refaites
« 💾 Installer / Mettre à jour » : les unités systemd embarquent le chemin au moment
de leur création.

**Remplacer le binaire du CLI.** Linux refuse d'écraser un exécutable en cours
d'utilisation (`Text file busy`), et le moteur peut très bien être en plein passage.
Renommez l'ancien binaire au lieu de l'écraser — le renommage réussit même pendant
l'utilisation, les processus en cours poursuivent sur l'ancien fichier, et le
prochain lancement prend le nouveau :

```bash
cd <dossier de l'application>
mv proton-drive proton-drive.ancien      # libère le nom sans rien perturber
cp /chemin/vers/le/nouveau/proton-drive proton-drive
chmod +x proton-drive && ./proton-drive --version
```

Conserver l'ancien binaire vous offre au passage un retour arrière immédiat.
L'application mémorise la version détectée avec l'empreinte du binaire : un
remplacement est pris en compte au lancement suivant, sans rien à invalider.

### La sonde des événements

Elle s'installe de trois façons, qui font la même chose : le bouton
*⬇ Installer la sonde des événements* de l'éditeur (affiché sur la ligne de la sonde
quand elle manque ou n'est pas à la version attendue), l'étape *Sonde des
événements* de l'assistant de démarrage, ou depuis un terminal :

```bash
python3 proton_sync.py --install-probe
```

L'installation télécharge la sonde qu'attend cette version du code, vérifie son
empreinte SHA-256 et sa version, et la place à côté des scripts, ou dans
`~/.local/bin` quand ce dossier n'est pas modifiable (elle le dit quand ce dossier
n'est pas sur le `PATH`). L'ancienne sonde est gardée sous le nom
`proton-sync-events.previous` ; rien n'est remplacé quand une vérification échoue.
Un passage dit en une ligne quand la sonde installée n'est pas la version
qu'attend le code. La fabrication de la sonde est décrite dans
`events-probe/README.md`.

Après l'installation, chaque mapping d'envoi de type dossier affiche ⏳ dans
*Suivi* : un passage ordinaire ne relit jamais un dossier qui n'a pas changé en
local. Lancez une fois *🔍 Vérifier ces dossiers* (fenêtre *🔎 Changements sur
Proton…*) pour chaque mapping ; c'est une lecture complète de son côté Proton,
environ 4 s par dossier.

### Se connecter à Proton : le CLI et la sonde

Le CLI et la sonde ont **chacun leur propre session**, rangée dans le trousseau de
l'utilisateur Linux : `ch.proton.drive/drive-sdk-cli` pour le CLI,
`proton-drive-cli-sync/events-probe` pour la sonde. Elles ne sont jamais
partagées : le CLI renouvelle sa session sans verrou entre processus, et efface son
entrée du trousseau sur certains refus ; deux programmes sur la même session
finiraient par se déconnecter l'un l'autre.

La connexion se fait **par navigateur**, pour les deux : aucun identifiant ne
transite par ce logiciel (mot de passe et 2FA restent entre le navigateur et
Proton).

- **Depuis l'éditeur**, *🔑 Se connecter à Proton* connecte le CLI, puis la sonde.
  Un indicateur dit si chaque session est valide ; il se met à jour au démarrage, au
  retour sur la fenêtre, et quand un passage échoue à s'authentifier.
- **L'assistant de démarrage** vérifie en plus que la sonde est connectée **au même
  compte Proton que le CLI**.
- **Depuis un terminal** :

  ```bash
  ./proton-drive auth login
  proton-sync-events auth login
  proton-sync-events auth status
  ```

**Le trousseau doit être déverrouillé.** Il ne s'ouvre qu'avec la session
graphique. Quand il est verrouillé :

- un passage du moteur s'arrête aussitôt avec le **code 2** et un message clair,
  sans rien envoyer ni toucher au cache ; la planification le traite comme un
  succès et réessaie au déclenchement suivant ;
- le consommateur temps réel écrit une ligne « ⏳ Proton injoignable — marqueurs
  conservés, aucun passage lancé. … », garde ses marqueurs et reprend de lui-même
  à la connexion (« 🔓 Session ouverte — lancement du passage. ») ;
- la sonde ne peut pas lire le flux : les mappings bidirectionnels sont mis **en
  pause** pour ce passage, avec une ligne qui dit pourquoi, et retentés au passage
  suivant. Rien n'est perdu : les changements de Proton attendent dans le flux.

Pour des passages sans surveillance (la nuit, au redémarrage), gardez donc une
session graphique ouverte. Un trousseau à mot de passe vide se déverrouille sans
session, mais laisse alors les sessions Proton lisibles au repos : c'est un choix à
faire en connaissance de cause.

**Deux comptes Proton sur une même machine.** Le CLI ne gère qu'un compte à la fois
par utilisateur Linux, puisque ses identifiants sont dans le trousseau de cet
utilisateur. Pour deux comptes Proton, utilisez **deux comptes Linux**, chacun avec
sa session graphique et son trousseau. Le verrou, le cache et les files vivent dans
le dossier personnel de chacun (`~/.proton-drive-sync/`) : les deux peuvent tourner
en même temps sans se gêner.

### Laisser tourner hors session (linger)

Sans *linger*, les services `systemd --user` (planification et temps réel)
s'arrêtent à la déconnexion. La fenêtre Temps réel affiche son état et rappelle la
commande, à lancer une fois par utilisateur avec les droits d'administration :

```bash
sudo loginctl enable-linger <utilisateur>
```

Le linger fait tourner les services, pas le trousseau : sans session ouverte, les
passages s'arrêtent en code 2 comme décrit plus haut.

### Le NAS

Le NAS est optionnel : une nouvelle installation démarre en **mode local seul**.
Cochez « Utiliser un NAS » dans ⚙ Configuration pour l'activer ; l'assistant vous
mène alors au dossier partagé, aux correspondances de chemins, puis à l'installation
du watcher sur le NAS (deux commandes qu'il fournit). Le détail est dans
`INSTALLATION-realtime_fr.md`, section 2.

---

## Utilisation

### Les mappings

Un *mapping* associe un dossier (ou un fichier) local à un dossier parent sur
Proton : le contenu arrive dans `<dossier parent>/<nom de la source>`. Les mappings
d'un utilisateur sont rangés dans un fichier JSON (par exemple `mappings-moi.json`),
que l'éditeur ouvre, modifie et enregistre ; un même utilisateur peut en avoir
plusieurs. Pour chaque mapping, la fenêtre d'édition règle :

- le **type** : un dossier, synchronisé récursivement, ou un fichier unique (utile
  pour une liste blanche de fichiers sensibles, comme des conteneurs chiffrés) ;
- le **mode de synchro** : *Envoi* ou *Bidirectionnel* (dossiers seulement) ;
- la **suppression** : autoriser ou non le mapping à propager les suppressions
  locales vers la corbeille de Proton ;
- la conservation des **anciennes versions** : à la corbeille, ou attachées au
  fichier (historique des versions de Proton) ;
- ses **exclusions** propres, en plus des exclusions globales ;
- le **type de source** (locale ou NFS), détecté et à confirmer : il sert au
  garde-fou de montage.

Les noms à exclure (corbeilles, fichiers temporaires) se gèrent par les boutons
« Exclusions globales » et « Exclusions du mapping ». Un catalogue de motifs
recommandés par logiciel est tenu à part dans `Temporary-files-exclusions_fr.md`.

### Amorcer, puis l'indicateur « Prêt »

Un mapping neuf doit être **amorcé** une fois : *🌱 Amorcer le cache* fait un
passage complet des mappings sélectionnés (tous, sans sélection), pendant lequel le
temps réel et la planification sont mis en pause puis relancés. Tant qu'un mapping
n'est pas amorcé, le temps réel ne le traite pas : il le laisse au passage
planifié.

La colonne *Prêt* dit où en est chaque mapping :

- **✅** : prêt pour le temps réel ;
- **✅✅** : prêt, et son contenu a été vérifié par SHA1 (sélectionner la ligne
  affiche la date dans la barre d'état). Un mapping d'envoi l'obtient après son
  premier passage, puis après chaque passage « Vérif. SHA1 » ; un mapping
  bidirectionnel, dès qu'il est amorcé, puis après chaque vérification complète ;
- **⏳** : à amorcer — jamais analysé ou, pour un mapping d'envoi, ses exclusions ont changé depuis ;
- **♻** : son dossier Proton a disparu, été mis à la corbeille ou déplacé ; la barre
  d'état dit quoi faire, et *♻ Réinitialiser le mapping* le recrée à partir des
  fichiers d'ici ;
- **—** : mapping de type fichier, sans arbre à analyser.

Deux couleurs de ligne signalent ce qui demande votre attention : **jaune**, des
changements faits sur Proton par autre chose que l'application (*🔎 Changements
sur Proton…* les liste) ; **rouge pâle**, un mapping marqué ♻, dont le dossier
Proton a disparu.

Modifier une exclusion fait repasser un mapping d'envoi de ✅ à ⏳ : c'est le rappel
qu'il doit être amorcé de nouveau pour que les nouvelles exclusions s'appliquent.
Revenir aux exclusions d'avant le remet à ✅ sans rien relancer. Un mapping
bidirectionnel, lui, n'est pas à réamorcer (voir ci-dessous).

### Les mappings bidirectionnels

Un mapping bidirectionnel (dossiers seulement, **expérimental**) garde un dossier
local et son dossier Proton identiques : ce qui change d'un côté est reporté de
l'autre. Il demande la sonde des événements ; sans elle, il est mis en pause, sans
rien perdre, et retenté au passage suivant.

- **Le premier passage** rapproche les deux côtés sans rien supprimer : ce qui n'est
  que d'un côté est copié de l'autre. Un fichier présent des deux côtés avec un
  contenu différent est traité comme un conflit.
- **Les conflits.** Quand un fichier a changé des deux côtés, votre fichier est
  gardé et la version de Proton est enregistrée à côté, sous le nom
  « … (proton conflict) ». Gardez la version voulue sous le nom d'origine et
  supprimez la copie : le passage suivant envoie votre choix.
- **Les suppressions** suivent la case du mapping, dans les deux sens. Ce qui est
  supprimé ici part à la corbeille de Proton. Ce qui est supprimé sur Proton est
  supprimé ici, mais seulement si le fichier local n'a pas changé depuis la dernière
  synchronisation ; sa version reste dans la corbeille de Proton. Sans la case, rien
  n'est supprimé : un fichier supprimé ici revient de Proton.
- **Les renommages et déplacements** sont reportés de l'autre côté, sans renvoi ni
  retéléchargement.
- **Les exclusions.** Un nom exclu n'est synchronisé dans aucun sens. Sa copie sur
  Proton, si l'application l'y a envoyée elle-même, part à la corbeille de Proton
  au passage suivant avec suppressions ; la case « Conserver sur Proton les
  fichiers et dossiers déjà envoyés, une fois exclus » la garde, pour les
  exclusions du mapping seulement. Un changement d'exclusions est appliqué au
  passage suivant, qui relit tout le côté Proton ; en temps réel, dans la minute,
  sans réamorçage.

Le détail est dans le [guide technique](#mappings-bidirectionnels-sync_mappings).

### Lancer une synchro à la main

*▶ Lancer la synchro* lance un passage sur les mappings sélectionnés, ou sur tous.
Ses options :

- **Test (dry-run)** : affiche ce qui serait fait, sans rien transférer ;
- **Propager suppressions** : active les suppressions pour les mappings qui les
  autorisent (voir « [Suppressions](#propagation-des-suppressions---delete) ») ;
- **Vérif. SHA1** (sous « Options avancées ▾ ») : compare le contenu de tous les fichiers, sans se fier au dernier
  passage — le seul moyen de repérer une modification qui a gardé la taille et la
  date. Plus lent : à réserver à une vérification occasionnelle, une fois par mois
  par exemple. Sur un mapping bidirectionnel, elle lance la vérification complète,
  que fait déjà l'amorçage ;
- **Détaillé** et **❗ Erreurs seules** : deux filtres de la zone de sortie, qui
  agissent sur les lignes à venir. Le journal sur disque garde toujours tout.

Quand un passage est refusé par le garde-fou de suppression de masse, l'éditeur
liste les dossiers concernés et propose de relancer ce passage une fois, avec le
garde-fou levé pour ces dossiers seulement.

### La planification

La fenêtre « ⏰ Planification… » installe le timer en un clic (« 💾 Installer /
Mettre à jour ») et en règle la fréquence : quotidienne, hebdomadaire (jour et
heure) ou toutes les heures. Avec le temps réel en place, ce passage sert surtout de
filet et se règle volontiers en hebdomadaire.

**Les suppressions dans la planification.** La case « Option B — propager les
suppressions dans la planification (--delete) » décide si le passage planifié
supprime :

- **décochée (Option A, additive)** : le passage planifié envoie mais ne supprime
  jamais. Les suppressions ne partent que quand vous lancez un passage avec
  *Propager suppressions* ;
- **cochée (Option B, miroir)** : ce qui est supprimé localement part à la corbeille
  de Proton au passage suivant, pour chaque mapping qui l'autorise et sous réserve
  des garde-fous.

Commencez par l'Option A et faites quelques passages manuels avec suppression
avant de passer à l'Option B. Cette case ne règle que le passage planifié : en temps
réel, c'est la case de chaque mapping qui décide (voir « Le temps réel »). Elle se
règle séparément pour chaque utilisateur Linux.

Le bouton « 📜 Journal des passages… » montre le dernier passage planifié, ou celui
d'un jour choisi, avec son résultat. Le détail de l'installation, des codes de
sortie et de la procédure manuelle est dans `INSTALLATION-systemd_fr.md`.

### Le temps réel

La fenêtre « ⚡ Temps réel… » installe et pilote les deux démons du poste (le watcher
et le consommateur), règle les délais, pousse les mappings vers le NAS et montre le
journal en direct. Un changement local est traité après un délai d'attente
(60 s par défaut, réarmé à chaque écriture) : un dossier en cours d'édition n'est
envoyé qu'une fois l'activité calmée. L'installation complète, NAS compris, est dans
`INSTALLATION-realtime_fr.md`.

Le temps réel ne bâtit jamais un gros arbre inconnu : un dossier qui n'a pas encore
été analysé est laissé au passage planifié, ce qui est l'une des raisons de garder
une planification active.

**Les suppressions en temps réel.** C'est la case de suppression de chaque mapping
qui décide, et elle seule : la case « Option B » de la Planification ne règle que le
passage planifié. Le journal du temps réel affiche « [avec suppressions] » pour un
mapping qui les autorise.

**La relève.** Toutes les 30 s, le temps réel interroge aussi la sonde des
événements : un mapping bidirectionnel reçoit ce qui a changé sur Proton, et celui
dont les exclusions ont changé est relu. Le journal dit chaque fois qu'un mapping
est relu en entier, et pourquoi.

### La configuration

Le dialogue « ⚙ Configuration… » règle tout ce qui varie d'une installation à
l'autre, chaque réglage avec son bouton « ? » d'aide. La liste complète des clés est
dans le [guide technique](#réglages-settingsjson). Les changements s'appliquent au
prochain lancement de l'interface et au prochain redémarrage des démons.

---
# Partie 2 — Guide technique

Cette partie décrit le fonctionnement interne : formats de fichiers, décisions du
moteur, garde-fous, ligne de commande. Elle n'est pas nécessaire pour se servir de
l'application.

## Architecture

```
mappings-<nom>.json         <- dossiers à synchroniser (un fichier par jeu de mappings)

proton_mapping_editor.py    <- interface Tkinter (édition, lancement, planification, temps réel)
setup_wizard.py             <- assistant de démarrage
proton_sync.py              <- moteur (passages complets, --subpath, ligne de commande)
twoway.py                   <- moteur des mappings bidirectionnels
twoway_events.py            <- lecture du flux d'événements par la sonde, installation de la sonde
syncdb.py                   <- base de synchronisation (SQLite) : bidirectionnel, suivi, cache local
local_cache.py              <- où vit le cache local ; sa lecture par la fenêtre
mount_check.py              <- garde-fou de montage (obligatoire pour les suppressions)
mapping_keys.py             <- clés et chevauchements des mappings (obligatoire pour les suppressions)
config.py, paths.py, i18n.py <- réglages, chemins, traduction
schedule_manager.py         <- unités systemd de la planification
code_update.py              <- relance des programmes après une mise à jour du code
tray_indicator.py           <- icône de la barre des tâches
proton-sync-events          <- la sonde des événements (binaire installé par l'application)

# Couche temps réel
local_watcher.py            <- watcher inotify des sources (poste)
nas_watcher.py              <- watcher inotify des sources NAS (tourne sur le NAS)
realtime_consumer.py        <- consommateur : lit les marqueurs, attend, lance le moteur
realtime_manager.py         <- démons, réglages, envoi au NAS, files
nas_selftest.py, nas_selftest_watcher.py <- test de correspondance des chemins NAS
proton-nas-watch.service    <- service du NAS (fabriqué par l'application, posé sur le NAS)

~/.config/proton-drive-cli-sync/settings.json  <- réglages
~/.proton-drive-sync/       <- dossier de données (créé seul, un par utilisateur)
    proton_sync.lock        <- verrou
    cache/                  <- *.cache.pre-migration seulement : l'ancien fichier cache, gardé 30 jours
    *.sync.sqlite           <- base de synchronisation (par fichier de mappings), cache local compris
    queue/                  <- file de marqueurs temps réel (locale)
    realtime.conf           <- réglages temps réel, écrits par l'interface
    status.json, health.json, last-run.json, failures.log
<partage NAS>/proton-sync/  <- côté NAS via NFS : scripts, config/ (mappings poussés), queue/<compte>/
```

## Format du fichier de mappings

DEUX formats acceptés (rétrocompatibilité) :

**Ancien format** — liste simple (toujours supporté) :

```json
[
  {
    "type": "folder",
    "source": "/media/nas1/Documents/Vers_Proton/Communs",
    "dest_parent": "/my-files"
  },
  {
    "type": "file",
    "source": "/media/nas1/Conteneurs/Veracrypt-e1",
    "dest_parent": "/my-files/Sauvegardes/Conteneurs"
  }
]
```

**Nouveau format** — objet avec exclusions optionnelles :

```json
{
  "exclusions": {
    "names": [".caltrash", "trash", ".Trash-1000"],
    "patterns": ["*.tmp", "~*"]
  },
  "mappings": [
    {
      "type": "folder",
      "source": "/media/nas1/Documents/Vers_Proton/Communs",
      "dest_parent": "/my-files",
      "exclusions": { "names": [".specifique-a-ce-mapping"] },
      "allow_delete": true,
      "delete_mode": "trash",
      "source_kind": "nfs"
    }
  ]
}
```

Les autres clés de premier niveau, écrites par une version plus récente de l'application, sont conservées telles quelles quand l'éditeur enregistre le fichier ; cette version les ignore pour le reste.

- `type: folder` -> tout le contenu du dossier est synchronisé récursivement.
- `type: file` -> un fichier unique (utile pour les conteneurs VeraCrypt — choix délibéré de liste blanche par fichier individuel, pour éviter qu'un nouveau conteneur sensible ajouté plus tard ne se retrouve par erreur sur Proton).

**Champs de suppression (optionnels, par mapping)** — voir la section « Propagation des suppressions » plus bas :

- `allow_delete` : `true`/`false` (absent = false = additif, jamais de suppression). Autorise ce mapping à propager les suppressions locales vers Proton.
- `delete_mode` : `"trash"` (corbeille Proton, récupérable tant qu'elle n'est pas vidée) ou `"permanent"`
- `conflict_mode` : `"replace"` (défaut — la version précédente part à la corbeille) ou `"revision"` (elle reste **attachée au fichier**, consultable par clic droit → « Voir l'historique des versions » dans l'interface web). Les révisions comptent dans le quota, avec une rétention **globale au compte** réglée côté Proton (jusqu'à 10 ans, 200 versions). Sur un gros fichier réécrit en entier à chaque dépôt, elles se cumulent en copies complètes — à réserver aux fichiers petits et souvent modifiés. Exige le CLI **0.8.0** ou plus récent ; en dessous, repli automatique sur `"replace"` avec avertissement, le réglage étant conservé (définitif, irréversible). Le mode du mapping fait foi.

  **Ce réglage dépend aussi de votre compte Proton.** L'historique des versions se règle **globalement**, dans *Paramètres → Proton Drive → Historique des versions* : « Ne pas garder les versions », 7 j, 30 j, 180 j, 365 j ou 10 ans. **S'il est désactivé, un mapping en mode `revision` ne conserve rien** — l'envoi réussit normalement, sans erreur ni avertissement, mais aucune version n'est gardée. L'application ne peut pas détecter ce réglage : elle ne connaît que la version du CLI. Vérifiez donc côté Proton avant de compter sur les révisions. (Un changement de ce réglage met quelques minutes à devenir effectif.)

- `source_kind` : `"nfs"` ou `"local"`. Détecté automatiquement par le GUI, confirmé à l'édition. Sert au garde-fou : une source `nfs` ne supprime que si le montage réseau est vivant.
- `excluded_remote` : absent (le défaut) ou `"prune"` envoie à la corbeille Proton, au prochain passage `--delete`, la copie déjà téléversée d'un nom exclu **sur ce mapping**. `"keep"` est un choix (la case du dialogue de mapping) et ne concerne que les exclusions écrites sur ce mapping. Un nom qui correspond à une exclusion **globale** part quand même à la corbeille. Toute autre valeur vaut `"prune"` avec un avertissement. S'applique aux passages complets, aux réinitialisations et à `--subpath`, ainsi qu'aux mappings bidirectionnels (voir « Exclusions »).

### Mappings bidirectionnels (`sync_mappings`)

Une seconde clé de premier niveau, `sync_mappings`, liste les dossiers synchronisés dans les deux sens. `mappings` reste en envoi seul et ne change pas.

```json
"sync_mappings": [
  {"type": "folder", "source": "/home/me/Shared", "dest_parent": "/my-files", "direction": "twoway"}
]
```

- `direction` : `"twoway"` est pour l'instant la seule valeur. Une entrée avec une autre direction (ou un `type` inconnu) est ignorée avec une ligne de journal ; elle n'est jamais exécutée comme un envoi.
- **Aucun chevauchement.** Un mapping bidirectionnel ne peut chevaucher aucun autre mapping, d'envoi ou bidirectionnel : ni le même dossier local, ni un parent, ni un sous-dossier. Côté Proton, la règle des dossiers d'arrivée ci-dessus s'applique aussi. C'est vérifié à chaque chargement du fichier ; un mapping bidirectionnel en conflit ne s'exécute pas, et le moteur journalise une ligne qui le nomme avec la raison. Les mappings d'envoi gardent leur comportement. Le contrôle est `mapping_keys.sync_mapping_conflicts(sync_mappings, upload_mappings)`.
- **En pause quand la sonde est inutilisable.** Un mapping bidirectionnel utilise toujours la sonde des événements. Quand la sonde manque, échoue, n'est pas connectée, dépasse son délai ou rend une sortie invalide, le mapping est mis en pause pour ce passage avec une ligne qui dit pourquoi, compté dans `twoway_paused`, et retenté au passage suivant ; tout le côté Proton n'est jamais lu de lui-même. `--twoway-full-check` lit tout le côté Proton et exécute les mappings une fois, même quand la sonde échoue.
- **Dossiers.** Un sous-dossier supprimé d'un côté l'est aussi de l'autre : ici ses fichiers sont supprimés (seulement ceux encore à la version synchronisée en dernier : Proton garde cette version dans sa corbeille), sur Proton le dossier part à la corbeille de Proton. Seulement avec `--delete` et `allow_delete` ; un dossier qui a changé de l'autre côté revient au lieu de partir, avec une ligne qui dit pourquoi. Les noms exclus sur Proton ne comptent pas comme un changement : ils partent à la corbeille avec le dossier.
- **Renommages et déplacements.** Un fichier ou un dossier renommé ou déplacé d'un côté est renommé ou déplacé de l'autre, sans être renvoyé ni retéléchargé. Les éléments de Proton sont reconnus par leur identifiant de nœud (gardé du passage précédent), les éléments locaux par leur inode et leur SHA-1. Il n'y faut pas `--delete`, et le garde-fou de suppression de masse ne les compte pas. Si le nouveau nom est déjà pris, si l'élément sort du mapping, ou si la ligne est en conflit, rien n'est déplacé et le passage décide comme avant. Si les deux côtés ont déplacé le même élément sous des noms différents, les deux noms restent et une ligne `ℹ` le dit. Un renommage ou un déplacement qui échoue est journalisé avec `❌` et compté dans `rename_failed` ou `move_failed`.
- **Déclenchement par les événements.** Une fois par passage (et à chaque cycle du temps réel), la sonde des événements (`proton-sync-events`, voir `events-probe`) lit le flux d'événements de Proton pour tous les mappings du fichier, en un seul appel. Le moteur garde les marque-pages et l'image de Proton dans sa base de synchronisation, et fait de chaque événement un changement du mapping bidirectionnel dans lequel il tombe (créé, modifié, révisé, déplacé, retiré) ; les changements y attendent qu'un passage de ce mapping se termine, et un passage interrompu ne perd donc rien. Un passage ordinaire ne regarde ensuite que les dossiers qui comptent : les parents des chemins changés, les dossiers locaux où le disque diffère de la dernière synchronisation (trouvés en parcourant le disque, sans appel à Proton), et les dossiers qui contiennent un élément non réglé. La lecture d'un dossier reste la vérité et tous les garde-fous jouent comme dans un passage complet ; un changement ne supprime jamais rien à lui seul. Un passage sans changement ne fait aucun appel de lecture à Proton. Une ligne `[events]` dit combien de changements il y a eu et combien de dossiers ont été regardés. Tout le côté Proton est lu, avec une ligne `[full-listing]` qui dit pourquoi (reprise aussi dans le journal du temps réel), quand rien n'est encore enregistré pour le mapping, quand l'image de son dossier Proton est incomplète (un dossier pas lu depuis que le flux est suivi : mapping nouveau, Proton qui demande de tout relire, dossier venu d'ailleurs), quand `--twoway-full-check` est donné, quand le dossier suivi a été mis à la corbeille ou le volume perdu, et après une lecture complète qui ne s'est pas terminée. Une suppression qui attend `--delete` est gardée par son dossier Proton : les passages suivants regardent ce dossier de nouveau, sans lecture complète. Un mapping fichier lit toujours. Un montage perdu arrête le passage avant toute lecture ; les changements attendent le passage suivant.
- **Les mappings d'envoi et la sonde.** Avec la sonde, les mappings d'envoi de type dossier sont suivis eux aussi : un changement fait sur Proton par autre chose que cette application est signalé (la ligne est surlignée, *🔎 Changements sur Proton…* le liste) et le passage suivant remet Proton en accord. Un mapping affiche ✅ dans *Suivi* une fois que chacun de ses dossiers a été lu depuis que le flux d'événements est suivi. Un passage ordinaire ne relit jamais un dossier qui n'a pas changé en local : après l'installation de la sonde, lancez donc *🔍 Vérifier ces dossiers* une fois par mapping (une lecture complète de son côté Proton, environ 4 s par dossier).
- **Dans l'éditeur.** Les deux sortes figurent dans une seule liste ; les lignes bidirectionnelles se terminent par ` ⇄`. La fenêtre d'un mapping propose le choix *Mode de synchro* (*Envoi* ou *Bidirectionnel*, dossiers seulement). Enregistrer sans rien changer laisse l'entrée telle qu'elle était. Réinitialiser et Amorcer un mapping bidirectionnel lancent à la place `--twoway-full-check --only-source <source>` (sans suppression), Déplacer vers un autre fichier l'écrit dans les `sync_mappings` du fichier cible après les mêmes contrôles de conflit, et l'Effacement est refusé : son côté Proton peut contenir des fichiers qui n'existent nulle part ailleurs.
- **Les mappings d'envoi qui chevauchent un mapping bidirectionnel** (dans ce fichier ou dans le fichier de l'autre service) s'exécutent avec leurs suppressions retenues, en mémoire seulement, avec une ligne de journal `[twoway-conflict]` ; un effacement distant leur est refusé. Un mapping bidirectionnel qui chevauche un mapping du fichier de l'autre service ne s'exécute pas.
- **La vérification complète.** Une lecture de tout le côté Proton (amorçage, réinitialisation, `--twoway-full-check`, ou *Vérif. SHA1*, qui la déclenche pour un mapping bidirectionnel) examine chaque dossier des deux côtés. Chaque fichier y est comparé par SHA-1 à sa dernière synchronisation : le SHA-1 local est recalculé, celui de Proton est lu dans ses métadonnées. Une modification qui garde la taille et la date est donc trouvée. Une vérification complète terminée sans échec est notée, et le mapping affiche ✅✅ dans *Prêt*. Un passage ordinaire, lui, choisit les dossiers à examiner sans rien lire : la taille, la date et l'inode de chaque fichier, comparés à la dernière synchronisation.

## Exclusions

Deux mécanismes combinés, s'appliquant aux **dossiers ET fichiers**, par **nom** (pas chemin complet) :

- `names` : noms EXACTS, insensible à la casse (ex. `.caltrash`, `trash`, `.Trash-1000`)
- `patterns` : motifs glob façon shell, insensible à la casse (ex. `*.tmp`, `.Trash-*`, `~*`)

Deux niveaux qui se cumulent :

- **Globales** : valent pour tous les mappings
- **Par mapping** : s'ajoutent aux globales, uniquement pour ce mapping (clé `exclusions` dans l'entrée)

Un dossier exclu n'est pas visité du tout (son contenu entier est ignoré). Nuance importante voulue : on n'exclut PAS aveuglément tous les fichiers cachés (commençant par `.`) — un `.config_important` désiré est conservé, tandis qu'un `.caltrash` listé explicitement est exclu.

**Nettoyage automatique avec `--delete`** (le défaut) : un fichier exclu localement mais déjà présent sur Proton (téléversé avant l'ajout de l'exclusion) est vu comme un **orphelin** au prochain passage `--delete` et part à la corbeille Proton (récupérable tant qu'elle n'est pas vidée). C'est le comportement quand `excluded_remote` est absent. Le dialogue de mapping a une case, « Conserver sur Proton les fichiers et dossiers déjà envoyés, une fois exclus », qui écrit `"excluded_remote": "keep"`. Elle n'est disponible que si le mapping est autorisé à supprimer. Cette case ne couvre que les exclusions écrites sur ce mapping. Un nom qui correspond à une exclusion **globale** part quand même à la corbeille, quoi que dise le mapping. Avec `"keep"`, un passage verbeux affiche `kept (excluded)` pour un nom laissé en place. La **signature du cache intègre une empreinte du jeu d'exclusions**, et du mode `keep` : tout changement d'exclusions, ainsi que cocher ou décocher la case, périme `delete_synced` et force la réconciliation au passage `--delete` suivant. Contrepartie : ce premier passage après un changement d'exclusions revérifie tous les dossiers et compare par SHA1 les fichiers de même taille (plus long, une fois), puis les sauts rapides reprennent.

**En bidirectionnel**, la même règle s'applique, avec une précaution : seule la copie d'un nom que la base de synchronisation connaît, c'est-à-dire passé par ce mapping avant d'être exclu, part à la corbeille Proton. Un nom exclu que la base ne connaît pas peut venir d'un autre appareil : il reste sur Proton et n'est jamais téléchargé. La copie locale n'est jamais supprimée. La case « Conserver sur Proton… » vaut aussi pour un mapping bidirectionnel, et toujours pour les seules exclusions du mapping. Sans suppression pour le passage, une ligne `[excluded]` dit que la copie reste sur Proton. Un changement d'exclusions fait relire tout le côté Proton au passage suivant (« ses exclusions ont changé depuis sa dernière lecture complète ») : un passage ordinaire suffit, sans nouvel amorçage. Avec le temps réel, la relève lance ce passage d'elle-même, en moins d'une minute, même si rien n'a bougé ni ici ni sur Proton. Une exclusion modifiée pendant un passage ne vaut qu'à partir du passage suivant ; l'éditeur le dit.

**Garde-fou en temps réel (`sync_subpath`)** : quand le watcher cible directement un sous-chemin, le moteur teste **chaque segment** du chemin relatif à la racine du mapping — la cible elle-même (`__pycache__`, `logs`) **et ses ancêtres** (`.Trash-1000/info` est sauté parce que `.Trash-1000` matche `.Trash-*`). Le moteur émet alors une ligne portant le **tag stable `[subpath-excluded]`** (indépendant de la langue), que le consommateur détecte pour afficher « 🚫 exclu (nom filtré) — rien à synchroniser » au lieu d'un « ✓ ok » ambigu. Ni upload, ni création distante, ni suppression pour ces chemins.

Les exclusions se gèrent dans l'éditeur (boutons « Exclusions globales » et « Exclusions du mapping »). Un catalogue de motifs recommandés par logiciel est tenu à part dans `Temporary-files-exclusions_fr.md`.

---

## Le moteur d'envoi (`proton_sync.py`)

### Logique de détection

Pour chaque fichier local, le moteur fait `filesystem list -j` sur le dossier distant (une seule fois par dossier) et compare le fichier à sa copie sur Proton.

**La taille d'abord.** `claimedSize` est comparé à `os.path.getsize(local)`. Si les tailles diffèrent, upload. Si le champ taille distante est introuvable, **upload par prudence** (préfère uploader trop que de manquer un changement).

**À taille égale, la taille ne prouve rien** : une base de données réécrit dans l'espace qu'elle a déjà réservé, un fichier de réglages remplace une valeur par une autre de même longueur. Le moteur tranche alors dans cet ordre, du moins coûteux au plus sûr :

1. Le fichier a la même taille **et la même date** qu'au dernier passage réussi de ce dossier : inchangé, rien n'est lu. Ces valeurs viennent de l'empreinte déjà au cache.
2. Sinon, le moteur calcule le SHA1 du fichier et le compare à `claimedDigests.sha1` : upload seulement s'ils diffèrent. Un fichier réécrit à l'identique — la date change, pas le contenu — n'est donc pas renvoyé.
3. Si Proton n'a pas de SHA1 pour ce fichier, c'est `claimedModificationTime` qui est comparé à la date locale, à 2 secondes près.
4. Si rien ne permet de trancher, **upload par prudence**.

Le SHA1 ne se calcule donc que pour les fichiers dont la date a changé sans que la taille change, en passage planifié comme en temps réel. La note du dernier passage n'est crue que pour le même dossier distant et les mêmes exclusions : après un changement de destination ou d'exclusions, c'est le contenu qui est comparé.

`--verify-hash` étend la comparaison SHA1 à **tous** les fichiers de même taille, sans se fier au dernier passage — le seul moyen de repérer une modification qui a conservé la taille et la date (un tag musical réécrit, par exemple ; équivalent du `/MIR /IS` mensuel de robocopy). Il lit chaque fichier en entier et ignore le cache : à réserver à une vérification périodique, pas au quotidien. La lecture reste bien plus courte que le listing des dossiers distants (de l'ordre de 100 Mio/s depuis un NAS en gigabit).

### Cache local (optimisation majeure)

**Problème résolu** : sans cache, le moteur fait un appel `filesystem list` par dossier visité, à ~1-2 s chacun. Sur une arborescence de quelques milliers de dossiers, un passage « rien à faire » prendrait des dizaines de minutes à plusieurs heures.

**Solution** : un cache tenu dans la base de synchronisation de chaque fichier de mappings (`~/.proton-drive-sync/<nom>.sync.sqlite`, table `local_folders`). Pour chaque dossier synchronisé avec succès, on stocke une empreinte : mtime du dossier + liste triée des (nom, taille, mtime) de ses fichiers directs. Au passage suivant, si l'empreinte locale est identique -> on **saute complètement l'appel CLI** (« ⚡ cache valide ») et on descend juste dans les sous-dossiers. Résultat : un passage sans changement passe de plusieurs heures à quelques secondes.

**Garde-fous** :

- Le cache n'est JAMAIS une source de vérité, juste un raccourci. *♻ Réinitialiser le mapping* oublie les entrées d'un mapping, ce qui force son re-scan complet.
- Un dossier dont un upload a échoué n'est PAS mis en cache -> automatiquement réessayé au prochain passage.
- Le `--dry-run` ne touche jamais au cache.
- Chaque écriture est une transaction de la base, et seuls les dossiers qui ont changé sont écrits -> jamais de cache corrompu, même en cas de crash. Un changement fait par la fenêtre pendant un passage (un mapping remis à ⏳) est conservé : le moteur n'écrit pas par-dessus les entrées qu'il n'a pas changées.
- `--ignore-cache` force un passage complet (et reconstruit le cache au fil de l'eau, entrée par entrée).

**L'ancien fichier cache.** Jusqu'à cette version, le cache était un fichier JSON, `~/.proton-drive-sync/cache/<nom>.cache`. Le premier vrai passage du moteur le verse dans la base de synchronisation, en une transaction vérifiée entrée par entrée avant que rien ne soit gardé, et écrit `ℹ [cache] Cache versé dans la base de synchro : N dossier(s).` Rien n'est recalculé : les mappings restent ✅, aucun n'est à réamorcer. Le fichier est renommé `<nom>.cache.pre-migration`, n'est plus jamais lu, et il est effacé 30 jours plus tard. Si le versement échoue, rien ne change : le passage utilise le fichier, et le versement est retenté au passage suivant.

**Revenir à une version antérieure.** Avant de l'installer, réécrire le cache dans son fichier :

```bash
python3 proton_sync.py <fichier de mappings> --export-cache-json
```

La version antérieure retrouve alors un cache à jour. Si cette version est réinstallée, son prochain passage reverse le fichier dans la base.

### Checkpoints et persistance progressive

Le cache est sauvegardé sur disque **après chaque entrée du mapping traitée** (pas seulement à la fin). Donc si la machine plante ou reçoit un `kill -9`, on garde tout le travail des mappings déjà traités, et la reprise saute ce qui est déjà en cache. Testé avec `kill -9` en plein passage : reprise propre.

Le cache est écrit **au fil de l'eau** (throttlé), et un gestionnaire de signaux (SIGTERM/SIGINT) le sauve avant de quitter. Une interruption (Ctrl+C, arrêt du service, coupure) ne fait donc **plus repartir de zéro** :

- À l'interruption : « ⏹ Interrompu — progression du cache enregistrée » (affiché seulement si l'écriture a réussi, jamais de fausse promesse).
- Au démarrage sur un cache peuplé : « ↺ Reprise sur un cache existant — le travail déjà enregistré ne sera pas refait » (couvre le cas d'une coupure de courant où le message d'interruption n'a pas pu s'afficher).

### Verrou (anti-exécutions simultanées)

`flock` sur `~/.proton-drive-sync/proton_sync.lock`. Empêche deux instances du moteur de tourner en même temps **sous le même utilisateur** (ex. cron qui se déclenche pendant un passage manuel). Le verrou est libéré automatiquement par l'OS à la fin du processus — propre, kill, Ctrl+C ou crash — donc pas de verrou orphelin. Comme il est dans le dossier personnel, deux utilisateurs Linux ne se bloquent pas mutuellement.

### Création automatique des dossiers

`ensure_remote_path()` crée chaque dossier manquant du chemin distant via `filesystem create-folder`. Aucune création préalable manuelle requise.

Le moteur ne redemande pas à Proton ce qu'il sait déjà, chaque appel au CLI coûtant plusieurs secondes :

- un sous-dossier que le listing de son parent vient de montrer est listé directement ;
- un sous-dossier qui n'y figure pas est créé directement, sans demander d'abord s'il existe ;
- ce qui a été vérifié une fois ne l'est plus pendant le passage ;
- quand le parent n'a pas été listé — passage temps réel, ou parent sauté par le cache — un dossier déjà synchronisé vers cette destination est listé directement lui aussi.

Si ce listing direct échoue, le moteur revient à la vérification niveau par niveau, qui recrée ce qui manque : un dossier supprimé sur Proton est rétabli au premier passage qui le touche. Un passage qui réexamine tout (`--verify-hash`, `--ignore-cache`, premier amorçage) coûte ainsi environ un appel par dossier.

### Complétude d'arbre (`subtree_complete`) — le garde-fou central

Le cache marque, pour chaque dossier, un champ **`subtree_complete`** : vrai seulement si le dossier a été entièrement parcouru sans échec ET que tous ses enfants non exclus sont eux-mêmes complets. La complétude **remonte de bas en haut** : une racine complète implique que tout son arbre l'est.

En temps réel (`--subpath`), le moteur accepte la cible dès que **la cible elle-même OU son parent** est complet :

- Si le **parent** est complet, un **nouveau** dossier créé dedans est traité immédiatement (le cache de référence existe).
- Si la **cible** est complète, elle et tout son sous-arbre ont déjà été parcourus sans échec — une preuve encore plus forte, et rien d'inconnu à bâtir.
- Si ni l'un ni l'autre ne l'est (racine « tiède » héritée, enfants jamais parcourus), le temps réel **diffère au passage planifié** (code 3, message « dossier pas encore analysé — différé »). Il ne lance jamais un long parcours de découverte.

Tester la cible en plus du parent compte, parce que la complétude remonte de bas en haut sur *tous* les enfants non exclus : il suffit d'un enfant en échec pour que le parent devienne incomplet. Ne tester que le parent gèlerait tous les voisins sains d'un dossier cassé ; le gel se limite ainsi au sous-arbre réellement fautif.

Ainsi, un mapping volumineux jamais consolidé ne bloque pas le temps réel : il attend un passage complet (amorçage ou planification).

### Dossiers impossibles à lire

Un dossier que le moteur ne peut pas lister — permissions changées à la source, ACL, montage — ne peut jamais être analysé. Son sous-arbre reste incomplet, la complétude n'atteint jamais la racine du mapping, et le temps réel s'y trouve désactivé pour tout ce qui est au-dessus. Le moteur le détectait et l'écrivait au journal depuis toujours, mais rien ne portait l'information une fois le passage terminé : la fenêtre se ferme, le journal défile, et un sous-arbre cesse d'être sauvegardé sans que personne le sache.

Le moteur **publie donc ce qu'il a constaté**. À la fin de chaque passage *complet*, il écrit `health.json` dans `~/.proton-drive-sync/` : pour chaque mapping, sa complétude et la liste des dossiers illisibles. Le fichier est réécrit à chaque passage complet, **y compris vide** — un problème résolu s'efface donc de lui-même ; un passage restreint (`--only-source`, `--reset-source`) fusionne au lieu de remplacer, puisqu'il n'a aucune vue sur les mappings qu'il n'a pas parcourus. Un passage temps réel ne l'écrit jamais.

Trois consommateurs lisent cette source unique :

- L'**icône de la barre des tâches** passe au motif d'avertissement et son infobulle nomme les dossiers.
- L'**interface** affiche une boîte en fin d'amorçage, qui liste les dossiers et dit clairement que leur contenu n'est pas sauvegardé, alors que tout le reste s'est synchronisé normalement.
- Le **consommateur temps réel** cesse de promettre une reprise impossible : quand un dossier est froid *parce qu'un dossier voisin est illisible*, il le dit et nomme le dossier à corriger, au lieu de « sera repris dès que son dossier parent sera indexé ».

Seuls les dossiers illisibles sont signalés ainsi. Les autres échecs du moteur — listing distant en échec, envoi refusé, orphelin non supprimé — sont transitoires et déjà retentés au passage suivant ; les signaler userait l'avertissement pour rien.

### Amorçage du cache

Le GUI permet d'**amorcer** un ou plusieurs mappings sélectionnés : un passage complet `--delete` (corbeille) restreint aux mappings choisis via le nouvel argument moteur **`--only-source`** (répétable). L'amorçage marque `subtree_complete` et rend ces mappings « prêts pour le temps réel » dès la première passe (la suppression y est opérationnelle immédiatement pour les mappings qui l'autorisent).

L'orchestration est entièrement automatique et annoncée dans la sortie :
1. Vérification de la session Proton (arrêt net si expirée).
2. Arrêt du **consommateur uniquement** — le **watcher reste actif** : les vrais changements locaux sur les mappings déjà prêts continuent d'être captés (marqueurs conservés, traités au retour du consommateur) au lieu d'être manqués.
3. Mise en pause du timer planifié (arrêt non destructif).
4. Amorçage avec **progression visible** : compteur de dossiers analysés (lu du cache) + dossier courant, affichage épuré (un chemin par dossier).
5. Redémarrage du consommateur, **réarmement du timer** (`restart` recalcule le prochain `OnCalendar` — un simple `start` laisserait `Trigger: n/a`).
6. Bilan « X/Y mappings prêts ».

Sans sélection, l'amorçage porte sur tous les mappings. La sélection multiple se fait par Ctrl+A / Ctrl+clic / Maj+clic.

### L'indicateur « Prêt » (✅✅/✅/⏳/♻/—)

Le tableau des mappings affiche une colonne d'état :

- **✅** : mapping dossier prêt pour le temps réel (racine `subtree_complete` ET empreinte d'exclusions courante identique à celle stockée dans le cache) ;
- **✅✅** : prêt, et son contenu a été vérifié par SHA1 (sélectionner la ligne affiche la date dans la barre d'état). Le moteur le note quand un passage complet termine le mapping sans échec après en avoir comparé le contenu à taille égale : un passage « Vérif. SHA1 », un passage `--ignore-cache` (ligne de commande), ou le premier passage d'un mapping que le cache ne connaissait pas encore. C'est un affichage seulement : les décisions du moteur n'en dépendent pas ;
- **⏳** : à amorcer (jamais analysé, OU exclusions changées depuis la consolidation — voir ci-dessous) ;
- **♻** : le dernier passage a trouvé son dossier Proton disparu, à la corbeille ou déplacé (marque `__meta__/dest_missing` du cache ; pour un mapping bidirectionnel, la note du moteur deux sens) ;
- **—** : mapping de type fichier (pas d'arbre à analyser, géré directement en temps réel, aucun amorçage requis).

Pour un mapping bidirectionnel, ✅ veut dire que la base de synchronisation le connaît, et ✅✅ qu'une vérification complète s'est terminée sans échec.

L'indicateur **recalcule l'empreinte d'exclusions effective courante** (globales + propres au mapping, via la classe `Exclusions` du moteur réutilisée) et la compare à celle du cache. Ainsi, **modifier une exclusion fait immédiatement repasser un mapping d'envoi de ✅ à ⏳** : c'est un rappel visuel qu'il doit être ré-amorcé. C'est une comparaison, pas une écriture : revenir aux exclusions d'avant le remet à ✅. Le rafraîchissement se fait sur les événements clés (édition mapping, ajout/retrait d'exclusion globale ou du mapping, ajout/suppression de mapping), **pendant l'amorçage** (les mappings passent à ✅ un par un — indicateur d'avancement mapping par mapping), et par un timer lent (~30 s) pour capter les consolidations survenues hors GUI (planification, temps réel).

### Dédoublonnage des marqueurs à l'écriture

Le watcher ne redépose pas un marqueur strictement identique (même chemin ET même intention de suppression) s'il est déjà en attente. Ajouts et suppressions ne sont jamais fusionnés. Un marqueur reste une **invitation à regarder** un dossier, jamais une garantie de travail : l'état du disque au moment du traitement fait foi.

### Authentification

La sonde `--check-auth` (indépendante du fichier de mappings) peut donner un faux positif quand le CLI garde un jeton en cache. Le moteur émet donc un **tag stable `[auth-failed]`** quand un vrai passage échoue à s'authentifier ; l'interface le détecte et passe l'indicateur à « session expirée », qui fait alors autorité sur la sonde de démarrage. Un trousseau verrouillé fait sortir le moteur avec le code 2, sans rien envoyer ni toucher au cache.

### Gestion des erreurs

- Source locale introuvable -> ignorée, message affiché, suite du traitement.
- Échec d'upload -> message d'erreur, le moteur continue avec les autres fichiers, et le dossier n'est pas mis en cache (réessai au prochain passage).
- **Erreurs 500 de l'API Proton** : hoquets temporaires du serveur. Sans gravité — les fichiers concernés n'étant pas mis en cache, le passage suivant les rattrape.
- Interruption par Ctrl+C -> sans danger : au prochain lancement, les fichiers déjà uploadés sont reconnus comme inchangés et sautés.
- **Noms de fichiers à métacaractères glob (accolades, crochets…)** : le CLI Proton applique une expansion de motif (glob) sur les chemins de fichiers locaux fournis à `filesystem upload`. Un nom comme `{43ed69b5-...}.xpi` (typique des extensions Thunderbird/Firefox) est alors interprété comme un motif, ne correspond à aucun fichier réel, et échoue avec « No paths matched ». **Correctif** : le moteur échappe automatiquement les métacaractères `{ } [ ] * ?` en les enveloppant en classes glob littérales (`{` → `[{]`, etc.) avant de passer le chemin au CLI. C'est un bug du CLI Proton (il ne devrait pas globber des chemins explicitement fournis) — à signaler à Proton ; en attendant, le contournement est transparent.

### Performance

- Le CLI a un coût fixe par invocation (~1-8 s, surtout latence réseau/authentification).
- Le moteur **regroupe les uploads** dans un seul appel par dossier (`upload f1 f2 f3 ... destParent`) pour amortir ce coût fixe.
- Le premier passage complet sur une arborescence vierge prend du temps (uploads + une création et un `list` par dossier). Les passages suivants sont quasi instantanés grâce au cache.

### Robustesse d'upload, vignettes et détection MIME (extensions)

Trois comportements ajoutés après des observations en production. Ils visent un backup dont les **aperçus** sont visibles dans Proton (web/mobile), pas seulement des fichiers récupérables.

**1. Détection MIME sensible à la casse de l'extension — normalisation automatique.** *Corrigé en amont dans le CLI 0.5.0 : le type de média est désormais détecté correctement même avec une extension en majuscules. Au premier lancement avec 0.5.0 ou plus récent, l'application désactive donc cette normalisation **d'office** en vous expliquant pourquoi — renommer vos propres fichiers n'est plus nécessaire. Vous pouvez la réactiver si vous préférez malgré tout normaliser vos extensions, ou pour réparer d'anciens téléversements envoyés en majuscules ; ce choix est alors conservé définitivement. La description ci-dessous vaut pour les versions antérieures du CLI.* Le CLI Proton déduit le type MIME de l'**extension**, mais de façon **sensible à la casse** : un fichier `DOC.PDF` ou `IMG.JPG` (extension majuscule) est mal typé (`application/octet-stream`), ce qui casse d'un coup **vignette, aperçu ET icône** dans les apps Proton — silencieusement, sans erreur. Confirmé côte à côte : `doc.pdf`/`photo.jpg` (minuscule) obtiennent leur type et leur aperçu, `DOC.PDF`/`PHOTO.JPG` (identiques) non. Vaut pour images **et** PDF (et vraisemblablement tout format à aperçu).
Pour régler ça à la racine **et** garder le cache cohérent, le moteur **renomme la SOURCE** : toute extension finale contenant des majuscules est mise en minuscule (`IMG_1949.JPG → IMG_1949.jpg`, base du nom inchangée). Un seul point d'injection (`sync_folder`) → couvre **manuel, amorçage/réinitialisation ET temps réel**. Sûretés : dossiers et fichiers **exclus** jamais touchés ; en cas de **collision** avec une cible existante on n'écrase **jamais** (suffixe `_ProtonEditExt`, puis compteur) ; `--dry-run` annonce sans renommer. **Portée (liste blanche).** Le seul usage restant étant de réparer d'*anciens* téléversements, et seuls les formats prévisualisables ayant jamais eu de vignette, la normalisation se limite aux extensions listées dans `rename_ext_whitelist` (images, vidéo, audio, documents — éditable dans ⚙ Configuration…). Renommer un `.CFG` de routeur ou un `.Backup` de téléphone modifierait un de vos fichiers sans rien réparer — et si un agent externe (application de sauvegarde de téléphone, `rsync`…) recrée le nom d'origine à chaque passe, le garde-fou anti-collision transforme un écrasement idempotent en **accumulation non bornée** : une copie suffixée de plus chaque nuit, sur le disque *et* sur le Drive (constaté en production, 12 copies d'un même fichier de 6 Ko). Liste vide = aucune restriction (comportement historique). Les **suffixes de doublon** ajoutés par les agents externes sont compris : `PHOTO.JPG (1)` est lu comme une photo et réparé en `PHOTO.jpg (1)`, le ` (1)` étant restitué intact — sans quoi `splitext` rend une extension `.JPG (1)` qui ne correspond à aucune liste. Chaque renommage est journalisé dans `~/.proton-drive-sync/renamed-extensions.log`. Désactivable via `--no-rename-ext`. NB : renommer un fichier déjà monté jadis en majuscule laisse un orphelin distant (ancien nom), nettoyé par n'importe quel passage `--delete`.

> **Salve de marqueurs transitoire (temps réel).** La *première* normalisation d'un arbre renomme beaucoup de fichiers d'un coup ; chaque renommage est vu par le watcher comme un couple d'événements (`DEL` de l'ancien nom + `ADD` du nouveau), qui déposent des marqueurs temps réel. C'est **transitoire et auto-résorbant** : au passage suivant les fichiers sont déjà minuscules (plus de renommage, plus de marqueur), et les nouveaux fichiers arrivent presque toujours déjà en minuscule. La **déduplication par dossier** du consommateur borne d'ailleurs la salve — dix fichiers renommés dans un même dossier = **une** synchro de ce dossier, pas dix. Pour éviter la salve, faire la première normalisation via un **amorçage/réinitialisation** (passage `--delete`, consommateur en pause) plutôt que de laisser le temps réel tout découvrir.

**2. Vignettes impossibles pour certains formats (TIFF/HEIC/AVIF) — auto `--skip-thumbnails`.** Même avec une extension minuscule, le CLI **échoue la génération de vignette** pour ces formats sous Linux (`Failed to generate thumbnails … format not supported … require the OS codec`), et cet échec fait échouer **tout** l'upload du lot. Installer les codecs système (`libheif`, `libaom`, `libdav1d`, `libtiff`) **ne change rien** — vérifié : déjà installés, le TIFF échoue quand même ; le CLI (TypeScript/Bun) n'utilise pas les bibliothèques image du système. Réponse du moteur : sur cette signature précise, il **re-téléverse le fichier avec `--skip-thumbnails`** → le fichier est sauvegardé (intact, chiffré ; consultable avec une visionneuse tierce ou après téléchargement), seul l'aperçu **intégré** Proton manque. Pour un aperçu dans Proton, convertir en JPEG/PNG. Les fichiers concernés sont consignés `NO-THUMBNAIL` dans le journal d'échecs, avec la raison exacte. Pour envoyer **tous** les fichiers sans vignette, décochez « Créer les vignettes à l'envoi » dans ⚙ Configuration (`create_thumbnails`) : chaque envoi passe alors `--skip-thumbnails`. Les fichiers restent sauvegardés en entier ; seul l'aperçu manque dans les apps Proton. Les fichiers déjà sur Proton ne sont pas touchés.

**3. Isolation des échecs d'upload + journal dédié.** Sur un échec de lot, le CLI ne rapporte qu'un **compteur** (`N item(s) failed`), pas le fichier fautif — et la vraie raison est sur **stdout** (pas stderr). Le moteur relit alors le distant (saute ce qui est déjà monté), ré-essaie **fichier par fichier** pour nommer le coupable et capturer sa raison exacte, applique l'auto-`--skip-thumbnails` ci-dessus si pertinent, et consigne tout dans `~/.proton-drive-sync/failures.log` (`❌ FAIL` = vrai échec ; `⚠ NO-THUMBNAIL` = monté sans vignette). Le GUI a une case **« ❗ Erreurs seules »** qui re-filtre l'affichage sur les seules lignes d'erreur.

**4. Le CLI peut se figer indéfiniment sur un envoi — disjoncteur côté moteur.** Constaté en production : sur un envoi de 2 Gio, le CLI s'est arrêté **plus de 4 heures** tout à la fin du transfert, verrou du moteur tenu pendant tout ce temps et toute la synchronisation à l'arrêt derrière, jusqu'à un `kill` manuel. Diagnostic : le CLI envoie des blocs de 4 Mio sur un **pool d'une vingtaine de connexions** ; quand l'une d'elles est purgée par un équipement intermédiaire pendant le silence de fin de transfert, la réponse n'arrive jamais, le processus dort dans `epoll_wait` et **aucun temporisateur TCP n'est armé** — rien, au niveau réseau, ne le réveillera. Le moteur surveille donc l'envoi qu'il a lancé (`Popen` + deux fils de drainage des tubes ; sans eux, un tampon plein à 64 Ko bloquerait le CLI, créant le problème qu'on veut résoudre) et l'interrompt après `cli_stall_minutes` d'**inactivité totale**, en retournant un échec pour que les marqueurs soient conservés et le dossier repris. Ce qui est échantillonné, c'est `rchar` dans `/proc/<pid>/io` (octets lus **par appel système**) : `read_bytes` est inutilisable — le cache de pages sert le fichier, si bien qu'il reste **figé plusieurs minutes en plein transfert sain**. Le débit instantané ne discrimine pas davantage (une fin d'envoi saine n'avance plus que de quelques Ko/min, même ordre de grandeur qu'un blocage) : **seule la durée les sépare** — mesurée à 1 min 24 s pour une finalisation saine, contre des heures pour un blocage. `cli_stall_max_kills` borne les tentatives *consécutives* sur une même destination : au-delà de la limite un passage est sauté et le compteur repart — le dossier n'est **jamais** abandonné définitivement, une sauvegarde qui cesserait silencieusement de sauvegarder étant pire que la bande passante qu'elle économiserait.

**5. Un listing distant en échec n'est jamais pris pour un dossier vide.** Un `filesystem list` sans réponse ressemble à un dossier réellement vide ; le confondre ferait renvoyer un dossier entier, ré-essayer un à un des fichiers déjà envoyés, ou annoncer « 0 élément » pour un dossier qui n'a pas pu être compté. Le listing porte donc l'information « la lecture a-t-elle réussi », et chaque appelant en tient compte : le dossier est sauté (rien envoyé, rien supprimé, une ligne au journal, repris au passage suivant), le fichier est sauté, pas de ré-essai de lot à l'aveugle, le comptage annonce « non mesuré », et le navigateur de destination de l'interface **retente une fois** avant d'afficher un message distinct sans mémoriser l'échec. Le sens de l'erreur reste sûr de toute façon : les suppressions se déduisent de ce qui existe **à distance**, donc un listing vide ne fournit aucun candidat ; un marqueur dit seulement *« regarde ce dossier »*, il ne nomme jamais de fichier à supprimer.

**Matrice observée (trois niveaux distincts).** « Pas de vignette » ≠ « pas consultable » : le type MIME, la vignette et le visualiseur intégré sont trois choses séparées. Observé (extension minuscule correcte) :

| Format (ext. minuscule) | Type / icône | Vignette | Visualiseur intégré |
|---|---|---|---|
| jpg / png / webp | oui | oui | oui |
| pdf | oui (icône PDF) | — (pas une image) | oui |
| bmp | oui | **non** | **oui (s'ouvre)** |
| tiff / heic / avif | oui | non (codec) | non (« erreur interne ») |

Règle transversale : **tout dépend d'abord de l'extension minuscule** (sinon mauvais type → ni icône, ni vignette, ni aperçu). Ensuite, qu'un fichier bien typé ait une vignette ou s'ouvre dans le visualiseur dépend du support par format côté Proton. Le BMP est l'exemple parlant : bon type, pas de vignette, mais consultable.

### Sortie en direct

Le moteur force l'écriture immédiate de sa sortie (`line_buffering`), donc avec `| tee fichier.log` le journal se remplit en direct (et pas par gros blocs à la fin).

---

## Propagation des suppressions (`--delete`)

Par défaut, le moteur est **additif** : il envoie les nouveautés et modifications, mais ne supprime jamais rien sur Proton. C'est un filet de sécurité (supprimer un fichier du NAS ne le perd pas sur Proton). Le mode `--delete` transforme ça en **miroir** : ce qui disparaît localement disparaît aussi sur Proton.

**Modèle à deux niveaux (important)** — une suppression ne se produit QUE si les DEUX conditions sont réunies :

1. **`--delete` au lancement** (l'interrupteur maître). Sans ce flag, AUCUNE suppression, peu importe le JSON.
2. **`allow_delete: true` sur le mapping** (dans le JSON, réglé via le GUI). Sans ça, ce mapping reste additif même avec `--delete`.

Ce double niveau est délibéré : le JSON déclare l'intention, la ligne de commande active la mécanique. Ça évite qu'une suppression parte par accident (ex. un passage planifié de routine).

Qui passe `--delete` : un passage manuel avec *Propager suppressions* cochée, le passage planifié quand la case « Option B » est cochée, et chaque passage du temps réel, où la case du mapping décide donc seule.

**Un dossier Proton qui contient déjà quelque chose.** Le premier passage d'un miroir met à la corbeille de Proton tout ce que son dossier Proton contient et qui manque en local. Aussi, quand un mapping d'envoi de type dossier est enregistré avec suppression (mapping nouveau, suppression tout juste cochée, ou source ou destination changée), l'éditeur lit ce dossier Proton une fois, au premier niveau seulement, et le compare au dossier local selon la règle du moteur. Si quelque chose partirait, la boîte *Contenu déjà sur Proton* le liste, un nom par ligne, avec les sous-dossiers présents des deux côtés (leur contenu n'est pas lu : ce qu'ils contiennent sur Proton et qui manque en local part aussi). *Activer quand même* enregistre le mapping en miroir, *Enregistrer sans la suppression* l'enregistre en additif, *Revenir* ramène à la fenêtre. Rien n'est dit quand le dossier n'existe pas encore, est vide, ou ne contient rien qui manque en local ; une lecture qui échoue ne bloque pas l'enregistrement. Pour la liste complète, lancez un passage avec *Test (dry-run)* et *Propager suppressions* cochés.

**Mode de suppression** — défini par mapping via `delete_mode` :

- `"trash"` (défaut) : envoi à la corbeille Proton, récupérable tant qu'elle n'est pas vidée.
- ~~`"permanent"` : suppression définitive~~ — **n'est plus honoré**. Le CLI Proton ne permet plus de supprimer définitivement de façon fiable : il exige de passer par la corbeille, où **seul le nom identifie un élément** — le mauvais fichier pourrait donc être effacé dès qu'un homonyme s'y trouve (plusieurs `__pycache__` ou `README.md` dans une même arborescence). Un mapping réglé ainsi **supprime désormais vers la corbeille** ; son réglage est conservé et redeviendra effectif si le CLI le permet un jour.

> **Ce réglage ne concerne QUE les fichiers supprimés localement.** Un fichier **modifié**, lui, voit toujours son ancienne version partir à la corbeille, quel que soit le `delete_mode` : c'est le CLI Proton qui l'impose (`--file-conflict-strategy replace` = « mettre à la corbeille le fichier distant, puis envoyer la copie locale »), et aucune de ses stratégies ne supprime définitivement.
>
> Conséquence pratique sur un dossier de travail, où les fichiers changent souvent : la corbeille se remplit de versions intermédiaires même en mode définitif, et son **vidage manuel** reste nécessaire (voir « [Vider la corbeille Proton](#vider-la-corbeille-proton) »). Pour éviter cela, `conflict_mode: "revision"` garde l'ancienne version **attachée au fichier** au lieu de l'envoyer à la corbeille.

**Garde-fou de montage (`mount_check.py`)** — la protection clé. Avant toute suppression dans un mapping, le moteur vérifie que la source est « saine » selon son `source_kind` :

- Si `source_kind: "nfs"`, la source DOIT être actuellement portée par un montage réseau vivant (nfs/nfs4). Si le NAS est déconnecté, le chemin retombe sur du local (ext4) et apparaît vide — le moteur détecte l'incohérence et **bloque toute suppression** dans ce mapping (les uploads, eux, continuent). C'est ce qui empêche la catastrophe « NAS tombé → tout semble supprimé → on vide le backup ».
- Si `source_kind: "local"`, on exige juste que la source existe et soit lisible.
- Si le type n'est pas déclaré, ou si `mount_check.py` est absent du dossier : suppression refusée par sécurité.

**`mount_check.py` DOIT être placé à côté de `proton_sync.py`** (même dossier). Sans lui, toutes les suppressions sont refusées (garde-fou).

Le garde-fou de montage s'exécute aussi de nouveau juste avant les suppressions de chaque dossier. Un verdict sain est réutilisé pendant 5 secondes ; un refus ne l'est jamais. Si le contrôle échoue au milieu d'un passage, les suppressions suivantes de ce mapping s'arrêtent, et les envois continuent. Un refus est compté dans `deletions_refused`, que le contrôle échoue au début du passage ou en son milieu : le passage se termine donc avec le code 5.

**Mappings qui partagent un dossier sur Proton.** Chaque mapping dépose son contenu dans `dest_parent/<nom de la source>` sur Proton : son dossier d'arrivée. Quand deux mappings ont le même dossier d'arrivée, ou que l'un arrive dans celui de l'autre, un passage `--delete` mettrait à la corbeille les fichiers de l'autre mapping, puisque tout ce qui, dans le dossier d'un mapping, n'a pas d'équivalent dans *sa* source est un orphelin. Pour ces mappings, le moteur ne propage pas les suppressions, en passage planifié, en réinitialisation comme en temps réel, pour les deux mappings de chaque paire. Leurs fichiers continuent d'être envoyés. Le moteur écrit une ligne par mapping, qui commence par `[arrival-conflict]` et nomme l'autre mapping, et le passage se termine normalement. Une réinitialisation avec vidage distant est refusée elle aussi pour ces mappings. Le réglage du fichier n'est pas modifié : les suppressions reprennent d'elles-mêmes une fois le conflit corrigé. Le premier passage après la correction met alors à la corbeille les copies que le mapping déplacé a laissées dans l'ancien dossier ; elles sont renvoyées dans son nouveau dossier et restent récupérables dans la corbeille. À l'ouverture d'un tel fichier, l'éditeur liste les paires ; il refuse d'ajouter, de modifier ou de déplacer un mapping vers un nouveau conflit. Un mapping déjà en conflit reste modifiable, pour qu'on puisse changer ses autres réglages. Pour corriger, changez la destination d'un mapping de chaque paire, afin que chacun arrive dans un dossier à lui. Les noms sont comparés tels qu'écrits, casse comprise, comme le fait Proton : il garde `Photos` et `photos` comme deux dossiers distincts. `mapping_keys.py` doit être placé à côté de `proton_sync.py` ; sans lui, toutes les suppressions sont refusées (garde-fou).

**Entre le passage planifié et le temps réel.** Quand les deux services tournent sur deux fichiers de mappings différents, le même contrôle s'applique entre eux : un mapping d'un fichier et un mapping de l'autre qui partagent un dossier d'arrivée, ou qui sont imbriqués, voient leurs suppressions retenues, et la ligne du journal nomme l'autre fichier. Seuls les services en service comptent : un service désactivé dans systemd (« ⏸ Désactiver le timer » dans la fenêtre de planification, « 🚫 Désactiver le démarrage auto » dans celle du temps réel) ne compte pas ; un service simplement arrêté, comme pendant un amorçage, compte toujours. Le même mapping présent dans les deux fichiers (même source, même destination, mêmes exclusions effectives, même réglage « conserver » pour les éléments exclus) n'est pas un conflit. Un passage manuel sur un troisième fichier est comparé aux deux fichiers en service. Dans l'éditeur, un fichier en service avertit à l'ouverture et refuse un nouveau conflit ; installer la planification ou le temps réel sur un fichier en conflit avec l'autre service demande confirmation. Si les fichiers des services ne peuvent pas être déterminés, toutes les suppressions sont refusées, et la réinitialisation qui vide le dossier sur Proton aussi.

**Interaction avec le cache (drapeau `delete_synced`)** — pour ne pas perdre la vitesse du cache en mode `--delete`, chaque entrée de cache porte un drapeau indiquant si le distant a déjà été réconcilié (orphelins traités) lors d'un passage `--delete`. Conséquence :

- Le **premier** passage `--delete` vérifie tout le distant (plus lent), puis marque les dossiers réconciliés.
- Les passages `--delete` **suivants** sautent les dossiers inchangés ET déjà réconciliés (rapides, comme un passage normal).
- Une suppression locale change l'empreinte du dossier → il est revérifié au prochain `--delete` → l'orphelin est propagé.
- Un passage SANS `--delete` ne marque pas les dossiers réconciliés → un `--delete` ultérieur rattrapera une suppression faite entre-temps. (Rétrocompatible avec les anciens caches, migrés au vol.)

**Garde-fou de suppression de masse : allumé pour une installation neuve.** Une installation neuve démarre avec lui allumé. Une installation mise à jour depuis une version antérieure garde ce qu'elle avait : le choix enregistré dans ⚙ Configuration, ou éteint si rien n'y a jamais été enregistré, comme avant. Le moteur reconnaît une installation antérieure à son `settings.json` déjà en place ou, sans lui, au cache qu'elle avait avant la base de synchronisation. Éteint dans ⚙ Configuration, toute suppression est prise comme intentionnelle et il n'y a pas de refus. Allumé, dans un dossier distant, un passage qui enverrait à la corbeille au moins `max_delete_min` éléments (défaut 20) **et** plus d'une part de ce que ce dossier contient sur Proton (défaut 50 %, `max_delete_ratio` 0.5) n'envoie **rien** à la corbeille là, affiche `[delete-guard]` et ne marque pas le dossier réconcilié. Un dossier supprimé localement compte pour lui-même plus tout ce qu'il contient sur Proton, des deux côtés du ratio : le garde-fou couvre donc un dossier supprimé comme un dossier vidé. Si un tel dossier ne peut pas être mesuré, il est refusé aussi. Le refus est compté dans `deletions_refused` : le passage se termine donc avec le code 5. Les noms conservés par `excluded_remote: keep` ne comptent pas comme des suppressions. Les deux seuils sont globaux (⚙ Configuration, `settings.json`). Dans ⚙ Configuration, la part se saisit en pourcentage entier de 0 à 100 (« Part d'un même dossier (%) ») ; `settings.json` garde la fraction (50 → `0.5`). Une valeur invalide est refusée à l'enregistrement.

Le refus ne disparaît pas tout seul. Un passage planifié est refusé, se termine avec le code 5, et est refusé de la même façon à chaque passage suivant. Le consommateur temps réel réessaie de plus en plus espacé (de 1 à 30 minutes) et est refusé à chaque fois. Le dossier n'est nettoyé que si vous l'autorisez : « Autoriser ce passage » dans l'éditeur, ou `--delete --allow-mass-delete` en ligne de commande. Si vous allumez le garde-fou, surveillez donc le code 5 et `[delete-guard]` dans le journal : un nettoyage voulu demande toujours cette étape manuelle. Quand un passage lancé depuis l'éditeur est refusé, l'éditeur liste les dossiers refusés (chemin et nombre d'éléments) et propose de relancer ce même passage une fois, avec le garde-fou levé pour ces dossiers seulement (`--allow-mass-delete-in`) ; il reste actif partout ailleurs. `--allow-mass-delete` le coupe pour tout un passage. Le garde-fou de montage ne change pas (panne technique, pas ce choix).

> **La corbeille ne se vide pas toute seule.** Un fichier y reste récupérable **aussi longtemps que vous ne la videz pas** — il n'y a aucune purge automatique après un quelconque délai (les 30 jours souvent cités concernent Proton Mail, pas Drive). Sans vidage manuel, la corbeille accumule indéfiniment tout ce que les passages `--delete` y envoient, et l'espace du forfait se remplit de fichiers périmés. Voir « [Vider la corbeille Proton](#vider-la-corbeille-proton) ».

**Mappings `file`** : un mapping de type fichier unique dont la source disparaît localement voit sa copie distante supprimée aussi (si `--delete` + `allow_delete`). Pour garder un fichier sur Proton tout en le retirant du NAS : retirer son entrée de mapping avant le prochain passage (l'ordre des opérations entre deux passages n'a pas d'importance).

**Test recommandé avant d'activer** : toujours un `--delete --dry-run` d'abord pour voir ce qui serait supprimé, sans rien effacer.

### Vider la corbeille Proton

La corbeille Proton **ne se vide jamais d'elle-même**. Un fichier y reste
récupérable **aussi longtemps que vous ne la videz pas** : il n'existe aucune purge
automatique au bout d'un quelconque délai. Le chiffre de 30 jours qu'on voit souvent
cité concerne la corbeille de **Proton Mail**, pas celle de Drive. Tant qu'on ne la
vide pas, tout ce que les passages `--delete` y envoient continue d'occuper l'espace
du forfait.

Sur un usage de sauvegarde, cela s'accumule vite : chaque fichier modifié part lui
aussi à la corbeille avant d'être remplacé par sa nouvelle version.

**La voie normale — l'interface Proton.** Depuis le web ou l'application, la
corbeille permet de **choisir** ce qu'on supprime définitivement, et de récupérer ce
qu'on veut garder. C'est la méthode recommandée : on voit ce qu'on efface avant de
l'effacer.

> **En ligne de commande, pour un usage automatisé :** le CLI expose
> `proton-drive filesystem empty-trash`.
>
> ⚠ Cette commande ne prend **aucun chemin** : elle vide la corbeille **entière du
> compte**, y compris les fichiers que vous y avez mis vous-même depuis l'interface
> web, sans rapport avec les sauvegardes. Il n'y a pas de retour en arrière. Ne
> l'utilisez que si vous savez que la corbeille ne contient rien d'autre à
> conserver.

Cette application n'automatise volontairement pas ce vidage : elle envoie à la
corbeille, elle ne décide pas de la purger.

---

## Le temps réel

Un passage complet balaie tous les mappings. La **couche temps réel** synchronise **dès qu'un fichier change**, sans attendre le passage planifié, qui devient un **filet**. Principe directeur : **le temps réel synchronise le quotidien (changements ciblés sur des zones déjà connues), la planification réconcilie et bâtit l'arborescence.** Le temps réel ne construit jamais un gros sous-arbre inconnu (voir « Complétude d'arbre »).

### Principe et surveillance distribuée

La surveillance repose sur **inotify**, avec une répartition entre deux watchers dictée par le comportement de l'inotify au-dessus du NFS :

- Le **watcher de la machine locale** (`local_watcher.py`) surveille les sources **locales** (ext4) **et** les sources **NAS montées en NFS** (`/media/nas1…`). Il capte de façon fiable tout ce qui est écrit **depuis la machine locale**, y compris les modifications en place.
- Le **watcher du NAS** (`nas_watcher.py`) surveille le **disque local du NAS**. Il capte ce qui est écrit **directement sur le NAS** (dépôts SFTP d'un téléphone, processus locaux, autres clients) — ce que la machine locale ne voit pas.

Les deux sont **complémentaires**. Subtilité : l'inotify du NAS voit les opérations **structurelles** (création, suppression, renommage) faites par la machine locale via NFS — car `nfsd` les exécute comme de vraies opérations locales — mais **pas** les modifications en place, que seul la machine locale rattrape. Une même opération structurelle peut donc être vue par les deux watchers ; le consommateur **déduplique par dossier**, sans double envoi. Détails dans `INSTALLATION-realtime_fr.md` (« Qui voit quoi : les deux watchers et le NFS »).

### Architecture en couches

```
local_watcher.py     (machine locale)  inotify sur les sources locales ET NAS (NFS) -> marqueurs
nas_watcher.py       (NAS)      inotify sur le disque local du NAS -> dépose des marqueurs
                                 (file partagée, vue en NFS côté machine locale)
realtime_consumer.py (machine locale)  lit les marqueurs, debounce, déduplique,
                                 lance le moteur sur le sous-dossier concerné (--subpath)
realtime_manager.py  (machine locale)  backend GUI : install/contrôle des démons, config,
                                 push NAS, dérive de version, files
```

### File de marqueurs

Un **marqueur** est un petit fichier JSON `{"path": "...", "delete": bool}` déposé par un watcher quand un dossier change. Pour une suppression, le marqueur pointe le **dossier parent** : le moteur constate l'absence au passage, sans avoir besoin d'information sur le fichier disparu.

**Les suppressions en temps réel : la case du mapping décide.** Chaque passage du temps réel, passage local comme relève, porte `--delete` ; le moteur ne l'applique qu'aux mappings dont la case de suppression (« Autoriser ce mapping à supprimer sur Proton ce qui a été supprimé localement » en envoi, « Autoriser ce mapping à propager les suppressions dans les deux sens » en bidirectionnel) est cochée, sous réserve des garde-fous habituels. Ni le type de marqueur ni la case de la Planification n'entrent en jeu. Le journal du temps réel affiche « [avec suppressions] » pour un mapping qui les autorise. Raison : en bidirectionnel, un passage sans suppressions note « à retélécharger » un fichier qui vient d'être supprimé ici, et le passage suivant le ramènerait. Un passage demandé pour un dossier exclu, ou situé dans un dossier exclu (la corbeille du gestionnaire de fichiers, `.Trash-1000`, où va un fichier « supprimé » ici), ne regarde rien : une ligne `[subpath-excluded]`, comme en envoi seul.

- File locale (machine locale) : `~/.proton-drive-sync/queue/`
- File NAS : `/home/nasuser/proton-sync/queue/<compte>/`, vue en NFS sur la machine locale sous `/media/home_nas/proton-sync/queue/<compte>/`

**Identité = réglage `account_name`, ni le login Unix ni le nom du fichier.** Le `<compte>` de la file NAS est l'identité NAS décrite dans « [Réglages](#réglages-settingsjson) » : le watcher NAS écrit dans `queue/<compte>`, le consommateur y lit, l'interface y pousse `config/mappings-<compte>.json`.

### Le consommateur (`realtime_consumer.py`)

Tourne en boucle (cycle ~30 s) :

- relit sa config `~/.proton-drive-sync/realtime.conf` (JSON `debounce_seconds`, `cycle_seconds`) **à chaque cycle** → réglage à chaud, sans redémarrage ;
- regroupe les marqueurs par dossier, applique le **debounce** (laisse retomber les rafales d'écritures avant d'agir), fusionne les conflits avec la règle **`delete=true` l'emporte** ;
- lance le moteur sur le seul sous-dossier mûr via `--subpath <dossier> --mapping-source <source> --delete` — donc pas de balayage complet, juste ce qui a bougé. Le moteur n'applique les suppressions qu'aux mappings qui les autorisent.

Un marqueur n'est effacé qu'**après** un passage réussi ; un échec (typiquement le verrou tenu par un passage manuel) **conserve** le marqueur pour réessai au cycle suivant.

Pour un mapping bidirectionnel, le consommateur lance un passage du mapping dont le côté local se limite au dossier signalé (`--only-source <source> --twoway-local <dossier>`).

**La relève.** Toutes les 30 s (de plus en plus espacée après des échecs), le consommateur lance aussi `proton_sync.py <fichier> --twoway-poll` quand le fichier a un mapping bidirectionnel, ou quand la sonde est installée et qu'il a un mapping d'envoi de type dossier. Elle lit le flux d'événements, synchronise les mappings bidirectionnels depuis Proton, et vérifie que le dossier Proton de chaque mapping d'envoi est toujours en place. Une lecture complète du côté Proton est toujours dite, avec le mapping concerné et la raison. Une relève calme ne laisse aucune trace ; une pause ou un échec est dit une fois, le retour à la normale aussi.

### Copie des mappings vers le NAS (+ dérive de version)

Le watcher NAS doit connaître les mappings pour savoir quels dossiers surveiller. Le GUI **pousse** donc la copie du fichier de mappings actif vers `/home/nasuser/proton-sync/config/mappings-<compte>.json` (le watcher NAS y découvre les comptes par `glob mappings-*.json` et recharge à chaud). Ce push est **automatique à chaque enregistrement** du mapping (et disponible à la demande via un bouton). Un **hash de version** (sha256, dans un sidecar `.version`) permet au GUI d'afficher la **dérive** : ● (vert) à jour / ● (orange) local modifié non poussé / ● (rouge) NAS injoignable.

### Fenêtre de pilotage (« ⚡ Temps réel… »)

Bouton dans la barre d'outils du GUI, à côté de « ⏰ Planification… ». Cinq sections :

1. **Démons de la machine locale** : installer/mettre à jour, démarrer, arrêter, redémarrer, désactiver le démarrage auto.
2. **Délais** : debounce + cycle (appliqués à chaud).
3. **Mappings vers le NAS** : push manuel + indicateur de dérive.
4. **Watcher NAS (observation)** : voyant de joignabilité + dernière activité (lecture seule).
5. **Files de marqueurs** : compte + nettoyage.

Plus une zone **« Événements temps réel »** qui suit en direct le journal des démons (`journalctl --user -f` sur les deux units), et un rappel du **linger**. La fenêtre se rafraîchit automatiquement et s'adapte à la résolution de l'écran.

### Démons et systemd

- **machine locale** : deux services `systemd --user`, `proton-watch.service` (→ `local_watcher.py`) et `proton-consume.service` (→ `realtime_consumer.py`), installés et pilotés **depuis le GUI** (le bouton « Installer / Mettre à jour » les génère, recharge systemd et les active). `Restart=on-failure`, relance à l'ouverture de session.
  - **Watcher local conscient des montages** : il surveille immédiatement les sources déjà montées (les locales dès le démarrage) puis **ré-scanne** les montages — vite au boot pour rattraper les sources NAS dès qu'elles apparaissent (une course au boot ne le laisse plus aveugle au NAS pour toute la session), puis tranquillement pour prendre en compte un montage qui tombe ou remonte en cours de session. Chaque changement est journalisé (`➕` ajout, `➖` retrait, `🔄` ré-scan).
  - **Consommateur et trousseau verrouillé** : si la session n'est pas ouverte (trousseau verrouillé), le consommateur ne lance aucun passage voué à l'échec ; il écrit **une seule** ligne « ⏳ Proton injoignable — marqueurs conservés, aucun passage lancé. … », qui nomme les deux causes possibles (session non ouverte, ou Proton momentanément indisponible), conserve les marqueurs, et **reprend automatiquement** à la connexion (« 🔓 Session ouverte — lancement du passage. »). Il sonde l'authentification via `proton_sync.py --check-auth`, la même détection que le moteur (pas de logique dupliquée).
- **NAS** : un service **système** `proton-nas-watch.service`, sous un compte du NAS, fabriqué par l'application pour ce compte et installé **sur le NAS** par deux commandes qu'elle fournit (démarre au boot, sans session). Qui préfère l'écrire lui-même le peut : voir `INSTALLATION-realtime_fr.md`, section 2. Le GUI ne le pilote pas — pas de SSH, pas d'identifiants à distance — il l'**observe** via la file NFS. Chaque machine garde ainsi ses propres démons vivants.
- **Linger** : nécessaire pour que les démons (et le timer) tournent hors session ouverte. Affiché et rappelé par le GUI ; activation `sudo loginctl enable-linger <user>` (une fois, droits admin).

**Persistance après un redémarrage** : pour que le temps réel reparte au boot, trois maillons doivent tenir — réseau au boot, **NAS monté au boot** (montage NFS en `/etc/fstab` avec `_netdev` ; un montage à l'ouverture de session laisse les démons démarrer sur des points vides), et trousseau (qui ne se déverrouille qu'à l'ouverture de session graphique). Sans session, les marqueurs s'accumulent dans la file (rien perdu) et se traitent à la connexion. Même en cas de **course au boot** (watcher démarré avant que le montage NFS soit prêt), le watcher local **rattrape** les sources NAS dès qu'elles apparaissent grâce à son ré-scan (voir plus haut), donc aucune source n'est perdue pour la session. Détail complet, fstab et commandes de vérification : `INSTALLATION-realtime_fr.md`, section « Persistance après un redémarrage ».

Installation détaillée : `INSTALLATION-realtime_fr.md`.

### Interaction avec le batch et le verrou

Temps réel, batch planifié et lancements manuels partagent le **verrou** `~/.proton-drive-sync/proton_sync.lock` : jamais deux passages en parallèle sous le même utilisateur. Si un passage manuel tient le verrou, le consommateur **conserve** ses marqueurs et réessaie au cycle suivant — comportement sûr, observé en production (aucune perte).

Cas symétrique côté **planifié** : si le consommateur temps réel tient le verrou au moment du déclenchement du timer, le passage planifié sort en échec (code 1). Son service systemd est donc en `Type=exec` avec `Restart=on-failure` + `RestartSec=120` : il se **relance automatiquement ~2 min plus tard**, le temps que le consommateur ait fini et libéré le verrou (borné par `StartLimitBurst` pour éviter toute boucle). Sans ça, une seule collision suffisait à sauter tout le passage nocturne. Un code 2 (trousseau verrouillé) reste traité en succès (`SuccessExitStatus=0 2`) et ne déclenche donc pas de relance inutile.

### Limite connue (exclusions)

Les watchers **n'appliquent pas** les exclusions : ils déposent un marqueur pour tout changement, et c'est le **moteur** qui filtre. Depuis le garde-fou `sync_subpath` (voir « Exclusions » plus haut), un marqueur sur un chemin exclu — la cible ou un de ses ancêtres — est **sauté proprement** par le moteur (tag `[subpath-excluded]`) et le journal affiche « 🚫 exclu » au lieu d'un faux « ✓ ok ». Il reste donc un peu de **bruit de marqueurs** (une ligne `→ synchro` + `🚫 exclu` par rafale d'écritures exclues), mais plus aucun upload ni dossier distant créé. Les watchers ne savent pas encore éviter de créer ces marqueurs.

---

## La planification (systemd)

Le CLI a besoin du trousseau de secrets déverrouillé, ce que **cron ne fournit pas** (environnement minimal, pas de session graphique). La planification est donc un **timer systemd `--user`**, qui tourne dans le contexte de la session de l'utilisateur. La fenêtre « ⏰ Planification… » **génère** `proton-sync.service` et `proton-sync.timer` dans `~/.config/systemd/user/`, recharge systemd et active le timer.

Détails retenus dans les unités générées :

- `OnCalendar` réglé depuis la fenêtre (quotidien, hebdomadaire, horaire) ; `Persistent=true` rejoue au démarrage un passage manqué pendant que la machine était éteinte ; `RandomizedDelaySec=300` décale de quelques minutes deux utilisateurs planifiés à la même heure.
- **`--delete` sur `ExecStart`** quand la case « Option B » est cochée ; c'est le seul interrupteur des suppressions planifiées, quel que soit le contenu du fichier de mappings.
- `Type=exec` avec `Restart=on-failure` et `RestartSec=120` : si le temps réel tient le verrou au déclenchement, le passage sort en code 1 et systemd le relance 2 minutes plus tard (borné par `StartLimitBurst=6` sur une heure).
- `SuccessExitStatus=0 2 4` : un trousseau verrouillé (2) ou un compte Proton changé (4) n'est pas un échec à relancer.
- `RestartPreventExitStatus=5` : un passage allé au bout avec des échecs apparaît en échec, sans être relancé.
- `RuntimeMaxSec=6h` : garde-fou contre un blocage.

**Piège systemd.** Un `systemctl start` sur un timer `OnCalendar` ne recalcule pas son prochain déclenchement (état `Trigger: n/a`) : il faut `restart`. L'application le fait d'elle-même.

Le « 📜 Journal des passages… » lit le journal systemd (borné et purgé par systemd, plusieurs mois d'historique en pratique) : la dernière exécution est isolée par sa ligne de démarrage, ce qui reste fiable après un redémarrage, et son résumé reconnaît les marqueurs de toutes les langues. Codes de sortie, installation manuelle et commandes : `INSTALLATION-systemd_fr.md`.

---

## Réglages (settings.json)

Tout ce qui varie d'une installation à l'autre est dans `settings.json`. Le fichier est `~/.config/proton-drive-cli-sync/settings.json` (`$XDG_CONFIG_HOME/proton-drive-cli-sync/settings.json` si cette variable est définie). Le fichier à côté des scripts n'est plus lu. Si une ancienne installation l'a encore et que le nouveau fichier n'existe pas, le premier lancement le copie une fois (mode 0600) et le laisse en place. Une sauvegarde du dossier des scripts n'inclut plus la configuration : ajoutez aussi `~/.config/proton-drive-cli-sync`, ou `$XDG_CONFIG_HOME/proton-drive-cli-sync` si cette variable est définie. L'éditeur le dit une fois, à la première ouverture après la copie. `PROTON_SYNC_SETTINGS`, si elle est définie, désigne ce fichier à la place et ne lance pas la copie. Le module **`config.py`** est la source de vérité unique, partagée par le moteur, le GUI et les démons (import tolérant : sans lui, chaque fichier retombe sur ses défauts historiques). La fenêtre Configuration affiche le chemin du fichier utilisé.

**Réglages disponibles** (dialogue **« ⚙ Configuration… »**, chacun avec son bouton « ? » d'aide en langage non-programmeur ; ou édition directe du JSON — voir `settings.example.json`) :

| Clé | Défaut | Rôle |
|---|---|---|
| `language` | `"auto"` | Langue de l'interface (⚙ Configuration). `"auto"` suit la langue du système |
| `nas_enabled` | `false` | **Interrupteur du mode NAS.** À `false` (mode **local seul**), l'application ne tente **jamais** de joindre un NAS : pas de poussée de mappings, pas de sonde de file NAS dans le consommateur, sections NAS **masquées** dans la fenêtre Temps réel — coupure nette, pas de « tentative puis échec » |
| `nas_mount_path` | `"/media/home_nas"` | Point de montage NFS où vivent `proton-sync/config` et `proton-sync/queue` du NAS |
| `proton_cli_path` | `null` | Chemin du binaire CLI Proton. `null` = résolution par défaut. Ordre de priorité partagé partout : **variable d'environnement `PROTON_DRIVE_CLI` > ce réglage > `<dossier des scripts>/proton-drive`**. S'il est réglé, les unités systemd générées l'utilisent aussi |
| `rename_ext_enabled` | `true` | Correction automatique des extensions majuscules (voir la section « Robustesse d'upload… ») — activable/désactivable durablement ; `--no-rename-ext` reste la surcharge ponctuelle |
| `rename_ext_auto_disabled` | `false` | Interne : mémorise que la désactivation unique de la normalisation d'extensions (CLI ≥ 0.5.0) a eu lieu, pour ne jamais revenir ensuite sur votre choix |
| `rename_ext_collision_suffix` | `"_ProtonEditExt"` | Suffixe inséré en cas de collision de renommage (jamais d'écrasement). Validé à la saisie : non vide, sans `/ \ " '` |
| `rename_ext_whitelist` | images, vidéo, audio, documents (37 entrées) | Extensions que la normalisation a le droit de toucher. Liste vide = aucune restriction (comportement historique) |
| `cli_stall_minutes` | `5` | Minutes d'inactivité totale au bout desquelles un envoi bloqué est interrompu. `0` désactive le disjoncteur |
| `cli_stall_max_kills` | `0` | Blocages consécutifs tolérés sur une destination avant de sauter un passage. `0` = illimité |
| `mass_delete_guard` | `true` | Garde-fou de masse. Écrit à `true` quand une installation neuve crée le fichier. Absent d'un fichier qui existe déjà, il est lu comme éteint : une installation d'avant ce réglage garde le garde-fou éteint, comme il l'était. Toute suppression est prise comme intentionnelle tant qu'il est éteint |
| `max_delete_min` | `20` | Garde-fou allumé : nombre minimal d'éléments d'un dossier distant qui arme le refus (avec le ratio). Un dossier supprimé compte avec tout ce qu'il contient. Une mauvaise valeur retombe sur 20 |
| `max_delete_ratio` | `0.5` | Garde-fou allumé : part de ce que ce dossier contient sur Proton au-delà de laquelle le passage n'envoie rien à la corbeille. Stockée en fraction (0 à 1) ; ⚙ Configuration l'affiche et la saisit en pourcentage entier (50). Une mauvaise valeur retombe sur 0,5. S'applique à tous les mappings |
| `create_thumbnails` | `true` | Le CLI crée une vignette quand il envoie un fichier qu'il sait prévisualiser (une image, par exemple). `false` = chaque envoi passe `--skip-thumbnails` (⚙ Configuration : « Créer les vignettes à l'envoi »). Les fichiers déjà sur Proton ne sont pas touchés |
| `tray_enabled` | `false` | Icône d'état dans la barre des tâches (voir ci-dessous) |
| `seen_news` | `0` | Interne : le niveau des nouveautés déjà montrées par l'éditeur. La fenêtre « Nouveautés de cette version » s'ouvre une fois quand il est plus ancien que celui du code, sur une installation existante seulement |
| `nas_service_account` | `""` | Compte du NAS sous lequel tourne le watcher NAS. Renseigné, « 💾 Installer / Mettre à jour » fabrique pour lui le fichier `proton-nas-watch.service` et le dépose avec les scripts. Vide = rien n'est fabriqué : un fichier de service écrit à la main n'est pas touché |

Les changements s'appliquent au **prochain lancement** du GUI et au **prochain redémarrage** des démons (comme la langue). Le fichier est écrit de façon atomique et **préserve les clés inconnues**.

**Dossier de données.** La base de synchronisation (cache local compris), la file temps réel et les journaux vivent sous `~/.proton-drive-sync/` (`<nom>.sync.sqlite`, `queue/`, `realtime.conf`, `failures.log`, `renamed-extensions.log`, `proton_sync.lock`). `cache/` ne garde plus que l'ancien fichier cache versé dans la base, 30 jours.

**Hygiène des chemins.** Les emplacements des scripts eux-mêmes (moteur, watchers, logs de passage) ne sont **pas** des réglages : chaque fichier les dérive de son propre emplacement (`__file__`, comme `i18n.py` l'a toujours fait). Installer le dossier complet ailleurs (`/opt/…`, un autre home) fonctionne sans rien configurer.

**Icône d'état dans la barre des tâches** (`tray_indicator.py`). Une double flèche circulaire près de l'horloge : **violette** = démons actifs + session Proton valide ; **violette avec un badge « ! » ambré** = démons actifs mais des scripts NAS attendent d'être poussés (voir « Alerte d'écart de scripts NAS » plus bas) ; **grise avec X rouge** = démons actifs mais, soit la session est expirée/le trousseau verrouillé, soit des dossiers ne sont pas sauvegardés (voir « Dossiers impossibles à lire ») ; **grise** = démons arrêtés. (Priorité : arrêtés > session expirée > dossiers non sauvegardés > scripts en attente > actif.) Les deux derniers partagent volontairement le motif au X rouge — un cinquième dessin aurait dilué le signal sans rien apprendre de plus ; l'**infobulle énumère toutes les conditions vraies en ce moment**, pas seulement celle qui a gagné la chaîne de priorité, et nomme les dossiers concernés. Seules les conditions dont on sait dire la cause sont signalées : un dossier illisible, ou une racine de mapping qu'aucun passage complet n'a jamais analysée (signalée au bout de deux heures, pour qu'un mapping fraîchement ajouté en attente de son passage planifié ne déclenche rien). Clic gauche = ouvrir l'éditeur ; clic droit = menu. Activable par la case « Barre des tâches » de ⚙ Configuration… (démarrage immédiat + autostart de session via `~/.config/autostart/` ; à la désactivation, l'applet s'éteint d'elle-même). Techniquement : XApp.StatusIcon (libxapp — natif Cinnamon/MATE/Xfce ; paquets `python3-gi` + `gir1.2-xapp-1.0`, préinstallés sur Mint). L'applet ne contacte **jamais** Proton : elle lit uniquement le battement de cœur `status.json` que le consommateur réécrit à chaque cycle dans `~/.proton-drive-sync/` — zéro sonde supplémentaire, zéro contention de trousseau. Nuance assumée : la sonde d'auth du consommateur n'a lieu que lorsqu'il y a du travail ; au repos, l'icône reflète le dernier état connu.

**Identité NAS stable (`account_name`).** La copie de configuration et la file de marqueurs sur le NAS portent une identité **découplée à la fois du nom du fichier de mappings et du compte Proton** : le réglage persistant `account_name`. Défaut, semé automatiquement au bon moment : identité des unités existantes lors d'une mise à jour (préservation des installations historiques) ; sinon, sur une installation neuve, un **nom neutre unique `user{n}`** réclamé sur le NAS **au premier usage réel** (première poussée ou installation des services) par `mkdir queue/user{n}` — opération **atomique y compris sur NFS** : deux postes qui s'amorcent au même instant ne peuvent pas gagner le même numéro. Personnalisable dans ⚙ Configuration ; si l'ancien nom existe sur le NAS, l'application propose alors la **migration** (simple renommage de la file et de la copie — marqueurs préservés), puis rappelle de redémarrer les services. Quel que soit le nom du fichier local, la poussée écrit toujours `config/mappings-<identité>.json` et le consommateur lit toujours `queue/<identité>` : **une seule queue temps réel par personne**, stable à vie — renommer le fichier local est un non-événement côté NAS (plus de file fantôme). Les démons ne résolvent jamais l'adresse eux-mêmes (session parfois verrouillée à leur démarrage) : ils lisent le réglage, semé par le GUI.

**Changement de compte Proton (garde-fou).** Chaque cache porte une **estampille de compte** (clé réservée `__meta__` : l'adresse du compte qui l'a bâti). En début de passage, le moteur compare l'estampille au compte réellement connecté : s'ils diffèrent, il **refuse le passage** (code 4, message tagué `[account-changed]`, rien n'est touché) — faire confiance au cache produirait une sauvegarde silencieusement incomplète, et l'ignorer re-téléverserait tout sans prévenir. La voie de sortie : **« Amorcer le cache »** ou **« Réinitialiser »** depuis le GUI (ces actions passent `--accept-account-change` au moteur) — l'ancien cache est écarté, ré-estampillé, et les destinations sont (re)créées sur le nouveau Drive. Le consommateur temps réel reconnaît le refus : une seule ligne d'attente « ⛔ » au journal, marqueurs conservés, icône de barre des tâches grise + X ; reprise automatique dès la résolution. **Anciens caches sans estampille : valides tels quels**, estampillés au fil des sauvegardes — aucun ré-amorçage requis sur une installation existante.

**Changement de fichier actif (garde-fou).** À « Installer/Mettre à jour », si le fichier diffère de celui des unités, **tout changement demande confirmation** (des billets peuvent arriver à tout instant — pas d'exemption « zéro billet ») : le dialogue chiffre les billets en attente, **dont ceux visant des dossiers NON couverts par le nouveau fichier** — ceux-là seront écartés (lignes « ⊘ » au journal) et ne sont rattrapables qu'en rechargeant l'ancien fichier pour un passage manuel ou planifié. Deux issues : *Confirmer le changement* ou *Annuler (garder le fichier en cours)*. La file locale s'auto-nettoie (marqueur sans mapping → ignoré, ligne « ⊘ » visible) ; au démarrage, le watcher NAS signale (sans y toucher) toute file orpheline contenant des marqueurs — résidu historique éventuel.

**Synchro automatique des scripts vers le NAS.** À chaque « Installer/Mettre à jour » du temps réel, le poste pousse vers `proton-sync/` sur le NAS les fichiers dont le watcher NAS dépend (`nas_watcher.py`, `local_watcher.py`, `config.py`, `i18n.py`, `paths.py`, `mount_check.py`, `nas_selftest.py`, `nas_selftest_watcher.py`, `mapping_keys.py` + `locale/`), en copie différentielle (seuls les fichiers modifiés), et y écrit `settings.json` avec la langue de l'interface (le seul réglage que le NAS lit). Cela évite le piège du déploiement partiel — un `config.py` périmé côté NAS met le service en échec silencieux. Quand `nas_service_account` est renseigné, il **fabrique** aussi le fichier `proton-nas-watch.service` pour ce compte et ce dossier (chemin vu du NAS, lu dans le montage NFS) et le dépose à côté des scripts. Il n'est jamais installé à distance (cela demande sudo) : quand son contenu change, le message d'installation donne la commande complète à lancer sur le NAS (copie dans `/etc/systemd/system/`, `daemon-reload`, `enable`, `restart`).

**Alerte d'écart de scripts NAS.** « Installer/Mettre à jour » ne sert pas au quotidien (les démons se rechargent seuls) : sans alerte, le NAS pourrait garder du code périmé sans que rien le dise. Le consommateur compare donc périodiquement (au démarrage puis toutes les ~5 min, uniquement si le NAS est joignable) les scripts et catalogues du poste à leurs copies sur le NAS — par sha256, sur exactement les mêmes fichiers que ceux que le push copierait — et inscrit le verdict dans `status.json`. En cas d'écart : l'**icône de la barre des tâches** passe au motif violet avec un **badge « ! » ambré**, et la **fenêtre temps réel** affiche un avertissement en section 4 (« ⚠ Scripts NAS obsolètes — lancez Installer/Mettre à jour pour les pousser, puis redémarrez le watcher NAS »). Les deux affichages lisent le **même champ** (une seule source de vérité). Un seul clic sur **Installer/Mettre à jour** pousse les fichiers ; le contrôle suivant, les voyant concordants, **efface l'alerte de lui-même** (le push a lieu **avant** le redémarrage des démons, pour que le contrôle au démarrage du consommateur voie déjà le NAS à jour). L'alerte ne s'allume jamais en mode local seul ni quand le NAS est absent — rien à pousser par conception.

**Relance après une mise à jour du code (poste).** Un programme qui reste en marche garde le code chargé à son démarrage, même après le dépôt de nouveaux fichiers dans le dossier de l'application. Le consommateur temps réel, le watcher local et l'icône surveillent donc le code de l'application (date et taille de chaque `.py` et `.mo`) et se relancent d'eux-mêmes sur le nouveau, sur place (même processus, rien à signaler pour systemd), dès que les nouveaux fichiers sont restés inchangés une minute et qu'ils se compilent tous. Le consommateur vérifie entre deux cycles, jamais pendant un passage ; le watcher à son relevé périodique des montages ; l'icône à son rafraîchissement. La fenêtre principale affiche un rappel jaune, « L'application a été mise à jour : fermez et rouvrez cette fenêtre. », et se rouvre d'elle-même dès que rien ne serait perdu : aucun mapping modifié non enregistré, aucune synchro, ni amorçage, ni réinitialisation en cours, aucune autre fenêtre ouverte. À l'ouverture suivante, elle liste une fois ce qui a été relancé et à quelle heure (« Mise à jour appliquée »). Le watcher du NAS n'est pas concerné : il demande toujours `sudo systemctl restart proton-nas-watch.service`, et l'alerte ci-dessus le dit.

**Côté NAS** : `nas_watcher.py` n'a plus de liste de préfixes codée en dur (`/media/nas1`…) — il filtre sur le champ **`source_kind == "nfs"`** déjà présent dans chaque mapping poussé (même information, zéro duplication). Son dossier de base reste paramétrable par `--config-dir`/`--queue-dir`. Sans aucun mapping NAS, il reste en attente au lieu de s'arrêter : il répond aux tests de correspondance, dit dans son journal si rien n'a été poussé ou si tous les mappings sont locaux, et prend en compte le premier mapping NAS poussé en moins de 30 s.

---

## La ligne de commande

```bash
cd <dossier de l'application>
python3 proton_sync.py mappings-moi.json 2>&1 | tee logs/sync-$(date +%Y%m%d-%H%M).log
```

Options :

- `--dry-run` : affiche ce qui serait fait sans rien transférer (et sans toucher au cache)
- `--verify-hash` : compare par SHA1 tous les fichiers de même taille, sans se fier au dernier passage (plus lent, lit chaque fichier ; ignore le cache ; usage occasionnel, mensuel par exemple). Sur un mapping bidirectionnel, lance la vérification complète (`--twoway-full-check`)
- `--ignore-cache` : force la revérification complète côté Proton (reconstruit le cache au fil de l'eau) ; sans la note du dernier passage, les fichiers de même taille sont comparés par SHA1, donc lus en entier
- `--delete` : **interrupteur maître** de la propagation des suppressions. Sans lui, aucune suppression. Avec lui, chaque mapping ayant `allow_delete: true` propage ses suppressions locales vers la corbeille de Proton, sous réserve du garde-fou de montage. Un nom exclu sur ce mapping est aussi retiré de Proton, sauf si le mapping demande de le conserver (`excluded_remote` : `keep`, la case du dialogue de mapping). Les exclusions globales retirent toujours la copie distante. Si le garde-fou de masse est allumé (il est éteint par défaut), un dossier qui perdrait trop d'éléments d'un coup n'est pas touché. Toujours tester avec `--dry-run` d'abord.
- `--allow-mass-delete` : avec `--delete`, coupe le garde-fou de masse pour tout ce passage seulement, même s'il est allumé.
- `--allow-mass-delete-in <dossier distant>` : comme `--allow-mass-delete`, mais pour ce dossier distant seulement (le chemin Proton affiché par `[delete-guard]`). Répétable pour plusieurs dossiers ; les autres restent protégés. L'éditeur le passe après que vous avez accepté l'offre qui suit un refus.
- `--subpath <dossier>` + `--mapping-source <source>` : ne traite qu'**un seul sous-dossier** d'un mapping donné, au lieu de tout balayer. Les suppressions suivent les mêmes règles qu'un passage complet, y compris `excluded_remote`. Utilisé par la couche temps réel (le consommateur lance le moteur ciblé sur le dossier qui vient de changer).
- `--install-probe` : télécharge et installe la sonde des événements qu'attend cette version du code (voir « [La sonde des événements](#la-sonde-des-événements) »), puis sort — code 0 = installée, code 1 = non installée.
- `--twoway-full-check` : lit tout le côté Proton des mappings bidirectionnels et les exécute une fois, même quand la sonde échoue.
- `--check-auth` : sonde **uniquement** l'authentification (le trousseau est-il déverrouillé ?) puis sort — code 0 = OK, code 2 = verrouillé. Ne prend pas le verrou, ne synchronise rien, ne touche pas au cache. Utilisé par le consommateur temps réel pour éviter de lancer des passages voués au code 2 quand la session n'est pas ouverte (réutilise exactement le test du moteur, pas de logique dupliquée).
- `-v` / `--verbose` : affiche aussi les fichiers `inchangé`, les sauts de cache, et le JSON brut du premier élément de chaque dossier
- `--no-rename-ext` : **désactive** la normalisation des extensions (voir ci-dessous ; active par défaut).
- `--only-source <source>` : restreint un passage complet aux mappings dont la source est listée (répétable). C'est ce qu'utilisent l'amorçage et *Lancer la synchro* sur une sélection.
- `--reset-source <source>` : réinitialise ces mappings (répétable) : purge leurs entrées de cache, puis les reconstruit par un passage `--delete` ciblé, comme un amorçage. `--wipe-remote`, avec lui seulement, met d'abord leur dossier Proton à la corbeille.
- `--accept-account-change` : accepte un changement de compte Proton (voir « Changement de compte Proton »). L'amorçage et la réinitialisation le passent d'eux-mêmes.
- `--check-lock` : dit seulement si un autre passage tient le verrou — code 0 = libre, code 1 = tenu.
- `--export-cache-json` : avant de revenir à une version antérieure, réécrit le fichier cache JSON depuis la base et retire la marque de versement (voir « [Cache local](#cache-local-optimisation-majeure) »). Ne synchronise rien.
- `--twoway-reset` : avec `--only-source`, oublie ce dont se souviennent ces mappings bidirectionnels, puis les rapproche comme au premier passage : ce qui n'est qu'ici est envoyé, ce qui n'est que sur Proton est téléchargé, rien n'est supprimé.
- `--twoway-poll` et `--twoway-local <dossier>` : utilisés par le consommateur temps réel (relève, et passage bidirectionnel limité à un dossier local).

**Codes de sortie** : 0 = terminé sans échec ; 1 = verrou tenu, ou le CLI ne démarre pas ; 2 = authentification impossible ; 3 = `--subpath` sur un dossier pas encore analysé ; 4 = compte Proton changé ; 5 = passage terminé avec au moins un échec ou une suppression refusée ; 6 = synchro bidirectionnelle en pause (relève) ; 7 = relève sautée, un autre passage tient le verrou. La dernière ligne d'un passage est un objet JSON `[run-result]` (code, mode, compteurs) ; `~/.proton-drive-sync/last-run.json` garde le dernier passage complet et le dernier passage `--subpath`.

---

## Le CLI Proton : ce qu'il faut en savoir

### Racines disponibles sur Proton Drive

`filesystem list /` retourne les racines du compte :

```
/my-files               <- espace personnel principal (c'est celui qu'on utilise)
/devices                <- fichiers déposés par les clients de synchro officiels
/shared-by-me
/shared-with-me
/trash
/albums
/photos
/photos-shared-by-me
/photos-shared-with-me
/photos-trash
```

**Synchronisez vers `/my-files`, pas `/devices`.** La section `/devices` est réservée aux clients de synchro officiels (chaque sous-dossier a ses propres métadonnées machine). Y écrire via le CLI risquerait des conflits avec le client Linux natif. `/my-files` est l'espace canonique et stable ; un partage avec une autre personne se fait depuis l'interface web.

### Synchroniser vers un dossier « Partagé avec moi »

Un mapping peut aussi viser un dossier qu'une autre personne vous a partagé (`/shared-with-me/...`) — par exemple un espace collaboratif avec un sous-dossier par personne. Ce qui y fonctionne dépend de la version du CLI :

- **CLI 0.5.0 et suivants** : envoi, mise à jour sur place et **suppression** fonctionnent. Un élément supprimé part dans la corbeille **du propriétaire**, pas dans la vôtre.
- **CLI antérieur** : la suppression n'y est pas prise en charge. L'éditeur détecte ces destinations et verrouille le mapping en ajout seul — non par prudence, mais parce que chaque tentative échouerait une à une en descendant dans l'arbre, allongeant inutilement le passage.

> **⚠ La suppression sur un dossier partagé est potentiellement destructrice.** Un mapping écrit dans `<destination>/<nom de votre dossier source>` : c'est donc ce **sous-dossier**, et non le dossier partagé entier, que la suppression concerne. Avec la suppression activée, tout ce qui s'y trouve (et dans ses propres sous-dossiers) et qui est absent localement est supprimé et envoyé dans la **corbeille du propriétaire**, y compris les fichiers déposés par d'autres personnes. Ni le reste du dossier partagé ni le reste du Drive n'est concerné. Ne l'activez que sur un dossier dont vous êtes le seul contributeur, comme une transmission à sens unique vers son propriétaire. Tout autre usage risque d'effacer le travail d'autrui. L'application demande une confirmation explicite lorsque vous activez la suppression sur une telle destination, puis à nouveau si vous demandez à une réinitialisation d'en vider le dossier distant.

Deux choses ne changent pas, quelle que soit la version. Si le propriétaire n'a accordé qu'un accès en lecture, rien ne peut être écrit : plutôt que de tenter chaque fichier et d'échouer sur chacun, le moteur arrête ce mapping immédiatement avec un seul message invitant à demander les droits — le reste du passage se poursuit normalement. Et les emplacements de premier niveau (`/my-files`, `/shared-with-me`, `/photos`, `/devices`) sont des racines virtuelles fixes : elles existent toujours et ne peuvent pas être créées, donc le moteur ne tente jamais de le faire et descend simplement dedans.

### Structure JSON retournée par le CLI

`filesystem list -j` retourne du JSON. Champs clés à extraire (les valeurs imbriquées `{ok: true, value: ...}` doivent être déballées) :

```json
{
  "name": {"ok": true, "value": "nom-du-fichier.pdf"},
  "type": "file",
  "totalStorageSize": 1500256,
  "modificationTime": "2026-05-29T16:44:25.000Z",
  "activeRevision": {
    "ok": true,
    "value": {
      "claimedSize": 1500196,
      "claimedModificationTime": "2016-02-29T21:42:04.000Z",
      "claimedDigests": {
        "sha1": "3910e3b8a6898cd995dd324f1cf1a65581b5c516",
        "sha1Verified": false
      }
    }
  }
}
```

**Pièges importants** (confirmés en pratique) :

- `totalStorageSize` = taille **chiffrée** stockée côté Proton (overhead de chiffrement). Ne correspond **pas** à la taille locale du fichier original. **Ne pas utiliser pour comparer** : tout serait renvoyé.
- `activeRevision.value.claimedSize` = taille du fichier original déclarée par le client à l'upload. **C'est cette valeur qu'il faut comparer** à `os.path.getsize(local)`.
- `claimedDigests.sha1` = hash SHA1 du contenu original. Permet une vérification de contenu sans dépendre de la date de modification (utile pour détecter les changements de tags musicaux qui préservent la date et la taille).
- `activeRevision.value.claimedModificationTime` = date de modification que le fichier avait **sur le disque** au moment de l'upload, tronquée à la milliseconde. À ne pas confondre avec `modificationTime` (premier niveau), qui est l'horloge du serveur à la réception et ne dit rien du fichier.

### Commandes utiles du CLI

```bash
# Authentification (ouvre le navigateur)
./proton-drive auth login

# Lister les racines du compte
./proton-drive filesystem list /

# Création de dossier (parent + nom en deux arguments séparés)
./proton-drive filesystem create-folder /chemin/parent NomDossier

# Liste avec sortie JSON
./proton-drive filesystem list -j /chemin/distant

# Upload avec stratégie de conflit
./proton-drive filesystem upload -f replace -d merge fichier1 fichier2 /chemin/distant
```

Stratégies de conflit disponibles : `merge`, `keep-both`, `replace`, `skip`. `-f` pour fichiers, `-d` pour dossiers, `-c` pour les deux.

`upload --file-conflict-strategy replace` retransfère le fichier sans condition, même identique côté serveur : c'est pourquoi le moteur décide en amont de ce qui doit partir. Le CLI traite les chemins d'un montage NFS comme des chemins locaux.

---

## Internationalisation (i18n)

L'application est traduite en **six langues** (anglais, français, allemand, espagnol, italien, portugais), via **GNU gettext** (module Python standard) :

- **Langue source = anglais** (les chaînes du code, `msgid`) — convention GitHub : les futurs traducteurs partent de l'anglais. Chaque langue a son catalogue `locale/<langue>/LC_MESSAGES/proton-sync.po` (source de traduction, éditable avec Poedit), compilé en `.mo` (binaire livré) ; le modèle est `locale/proton-sync.pot`.
- **Résolution de la langue**, identique partout (GUI, moteur, démons) via `i18n.py` : **1)** préférence explicite dans `settings.json` (`{"language": "fr"}`) → **2)** sinon langue du système (`LANG`) → **3)** sinon anglais. Le choix de langue de ⚙ Configuration écrit `settings.json` ; le changement s'applique au **prochain lancement** du GUI et au **prochain redémarrage** des démons.
- **Cas du NAS (sans GUI)** : le NAS garde ses réglages à côté de ses scripts, dans `/home/nasuser/proton-sync/settings.json` (le passage à `~/.config` ne vaut que pour les postes). « 💾 Installer / Mettre à jour » écrit dans ce fichier la langue de l'interface du compte qui pousse, avec les scripts et `locale/` : le NAS suit la langue choisie dans ⚙ Configuration, sans rien éditer à la main (en « auto », la langue dans laquelle l'interface s'affiche). Redémarrez le watcher NAS pour l'appliquer ; le message d'installation donne la commande. Quand plusieurs comptes partagent le NAS, le dernier qui pousse fixe la langue. Sans ce fichier, le watcher NAS suit la langue du système du NAS. Sans `i18n.py`/`locale/`, rien ne casse : les messages restent en anglais (import guardé, même motif que `mount_check`).
- **Programmes externes** : zenity (calendrier) est lancé avec un environnement de locale ajusté (`i18n.subprocess_env()`) pour suivre la langue choisie et non celle du système. Limite : afficher une langue exige que sa locale soit **générée** sur le système (`locale -a`).
- **Descriptions des unités systemd** : générées **dans la langue courante au moment de « Installer / Mettre à jour »**, puis figées dans les fichiers `.service`/`.timer` (nature de systemd). Les unités de la planification que l'application a générées sont réécrites dans la langue courante à la prochaine ouverture de l'éditeur ; pour celles du temps réel, refaire un Install/Update après un changement de langue.
- **`build_locales.sh`** : outil de **développement** uniquement (recompiler les `.po` après édition ; nécessite le paquet `gettext`). Jamais requis en production.

**Notes pour contributeurs** (pièges vécus) :

- **Jamais `_` comme variable jetable** (`ok, _ = f()`) dans un fichier marqué : cela masque le `_` de gettext dans toute la fonction (`UnboundLocalError`). Utiliser `_err`, `_x`, etc. Audit systématique avant livraison.
- **Détections découplées du texte affiché** : tout ce qui est machine-parsé passe par des **tags stables** hors traduction (`[subpath-excluded]`) ou des **listes de marqueurs multilingues** (`"Terminé."`/`"Done."` dans `_parse_result`) — jamais par la chaîne traduite seule.
- Pas de `_(f"...")` : l'interpolation précéderait la traduction. Utiliser `_("... {x}").format(x=...)`.

---

## Fichiers du projet

- `proton_mapping_editor.py` — l'interface : le seul script à lancer
- `setup_wizard.py` — assistant de démarrage
- `proton_sync.py` — moteur et ligne de commande
- `twoway.py`, `twoway_events.py`, `syncdb.py`, `local_cache.py` — mode bidirectionnel, sonde des événements, base de synchronisation et cache local qu'elle contient
- `mount_check.py`, `mapping_keys.py` — **obligatoires à côté de `proton_sync.py`** : sans eux, toutes les suppressions sont refusées
- `config.py`, `paths.py`, `i18n.py`, `code_update.py` — réglages, chemins, traduction, relance après mise à jour (**requis à côté des autres `.py`**, `config.py`, `paths.py` et `i18n.py` aussi sur le NAS)
- `schedule_manager.py` — unités systemd de la planification
- `local_watcher.py`, `realtime_consumer.py`, `realtime_manager.py` — temps réel sur le poste
- `nas_watcher.py`, `nas_selftest.py`, `nas_selftest_watcher.py` — temps réel et test de correspondance sur le NAS
- `tray_indicator.py` — icône de la barre des tâches
- `locale/` — catalogues de traduction (poste et NAS)
- `build_locales.sh` — outil de développement : recompilation des catalogues
- `build_pdf.py`, `test_glyphes.py` — outils de développement : PDF de la documentation, contrôle d'affichage des pictogrammes
- `tests/`, `scripts/test.sh`, `docs/dev/TESTING.md` — la suite de tests et sa documentation
- `events-probe/` — fabrication et publication de la sonde des événements
- `settings.example.json` — exemple de réglages
- `INSTALLATION-systemd_fr.md`, `INSTALLATION-realtime_fr.md` — guides d'installation de la planification et du temps réel
- `Temporary-files-exclusions_fr.md` — catalogue de motifs d'exclusion par logiciel

---

## Mise à jour depuis une version antérieure

Ces points ne concernent qu'une installation existante, mise à jour depuis une version plus ancienne que celle indiquée.

**Vers la version bidirectionnelle** (la première qui contient les mappings bidirectionnels et la sonde des événements) :

- **Le cache quitte son fichier.** Le premier vrai passage verse `~/.proton-drive-sync/cache/<nom>.cache` dans la base `~/.proton-drive-sync/<nom>.sync.sqlite` (table `local_folders`, une ligne par dossier, l'entrée telle qu'elle était dans le fichier ; l'ancienne clé `__meta__` sous `local:meta` dans la table `meta`). Le fichier est renommé `<nom>.cache.pre-migration`, n'est plus jamais lu ni écrit, et il est effacé 30 jours plus tard. Un script à vous qui lisait le fichier doit lire la base, par exemple avec `local_cache.read_all()`, qui rend le même dictionnaire qu'avant. Un script qui l'écrivait n'aurait plus d'effet. Le détail est dans « [Cache local](#cache-local-optimisation-majeure) ».
- **Le code modifié à la main est remplacé.** La mise à jour touche le moteur, l'éditeur et la plupart des modules, et en ajoute de nouveaux (`local_cache.py`, `twoway.py`, `twoway_events.py`, `syncdb.py`). Reportez vos changements sur les nouveaux fichiers plutôt que l'inverse.
- **Plusieurs comptes sur un même NAS.** « 💾 Installer / Mettre à jour » pousse les scripts du NAS, communs à tous les comptes qui s'en servent. Si un compte reste sur une version antérieure, son éditeur signale des scripts du NAS différents des siens, et les pousser de nouveau remettrait l'ancienne version sur le NAS pour tout le monde. Mettez à jour tous les comptes, puis poussez une fois.
- **La sonde demande sa propre connexion.** Au premier lancement, la fenêtre « Nouveautés de cette version » propose de l'installer et de la connecter : Proton demande vos identifiants une seconde fois. La colonne *Suivi* passe ensuite à ⏳ jusqu'à la vérification de chaque mapping (*🔍 Vérifier ces dossiers*, environ 4 s par dossier).
- **Le garde-fou de suppression de masse reste tel qu'il était.** Les installations neuves démarrent avec lui allumé. La vôtre garde le choix enregistré dans ⚙ Configuration, ou reste éteinte si vous n'en avez jamais enregistré : la mise à jour ne change rien à ce que fait un passage. Allumé, un passage qui enverrait à la corbeille au moins 20 éléments et plus de la moitié d'un dossier Proton est refusé dans ce dossier, de même que, dans un mapping bidirectionnel, la suppression ici d'autant de fichiers retirés de Proton. Pour l'allumer : « Activer le garde-fou de suppression de masse » dans ⚙ Configuration.
- **Revenir en arrière.** Avant de réinstaller une version antérieure, lancez `python3 proton_sync.py <fichier de mappings> --export-cache-json` : la version antérieure retrouve un cache à jour.

**Versions plus anciennes :**

- **Avant la v1.17.0 : lancer une fois une vérification SHA1.** Ces versions s'arrêtaient à la taille : un fichier modifié à taille égale n'était pas envoyé, et son dossier était quand même inscrit au cache comme synchronisé. Ces copies périmées restent sur Proton tant que le fichier ne change pas de nouveau. Lancez une fois un passage avec « Vérif. SHA1 » cochée et « Test (dry-run) » décochée, sur l'ensemble des mappings. Le mapping affiche ensuite ✅✅ dans *Prêt*. Les vérifications faites avant que cette note existe sont reprises une fois dans les journaux de la fenêtre (`logs/`, passages du 3 octobre 2026 ou après, terminés sans échec).
- **Avant la v1.18.0 : relancer à la main une fois.** La relance automatique après une mise à jour du code n'existe pas encore : après avoir installé une version plus récente, faites une fois « 💾 Installer / Mettre à jour » et relancez l'icône de la barre des tâches.
- **Anciens emplacements de données.** Au premier lancement, les anciens dossiers `~/.proton_sync_cache`, `~/.proton_sync` et `~/.proton_sync.lock` sont renommés vers `~/.proton-drive-sync/` : instantané, contenu intact, aucun re-balayage du cache.
- **`settings.json` à côté des scripts.** Il n'est plus lu ; s'il est le seul, le premier lancement le copie une fois dans `~/.config/proton-drive-cli-sync/` (voir « Réglages »). Une sauvegarde du dossier des scripts ne contient plus les réglages.
- **Caches sans estampille de compte** : valides tels quels, estampillés au fil des passages.
- **Ancien format du fichier de mappings** (une simple liste) : toujours lu.

---

## Remerciements

La détection à taille égale doit son origine au fork [MehdiMamas/proton-drive-cli-sync](https://github.com/MehdiMamas/proton-drive-cli-sync) : c'est son analyse qui a relevé qu'un fichier modifié sans changement de taille n'était jamais renvoyé, et l'ordre des vérifications retenu ici est le sien.

