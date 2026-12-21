🇬🇧 [English](INSTALLATION-realtime.md) | 🇫🇷 Français

# Installation — Temps réel

> Les watchers détectent les changements faits **ici** (sur le poste ou sur le NAS).
> Les changements faits **sur Proton** sont relevés par la sonde des événements,
> toutes les 30 s, pour les mappings bidirectionnels (voir « La relève
> bidirectionnelle »).

Complément à `INSTALLATION-systemd_fr.md`. Le temps réel ajoute **trois démons** à la
planification : deux sur le **poste** (pilotés depuis l'éditeur) et un sur le **NAS**
(installé sur le NAS avec deux commandes, que l'application fournit).

## Prérequis

- **`pyinotify`** — indispensable sur **toute machine qui surveille des dossiers**,
  que vous utilisiez un NAS ou non. Sans lui, le watcher temps réel ne démarre pas.

  ```bash
  sudo apt install python3-pyinotify     # Debian / Ubuntu / Mint
  # ou : pip3 install pyinotify
  ```

- **Le binaire du CLI Proton doit être en place avant tout** (les démons
  l'exécutent) : voir « Avant de commencer : où placer le binaire du CLI Proton »
  dans `INSTALLATION-systemd_fr.md`.

- **La sonde des événements**, pour les mappings bidirectionnels et le suivi des
  changements faits sur Proton : voir « La sonde des événements » dans
  `README_fr.md`. Sans elle, les mappings d'envoi fonctionnent normalement en temps
  réel.

---

Principe : **systemd partout, chaque machine garde ses propres démons actifs.**
L'éditeur ne pilote que les démons du poste ; il **observe** le watcher NAS via la
file NFS, sans SSH.

---

## 1. Le poste — watcher local + consommateur (via l'éditeur)

Rien à copier à la main. Dans l'éditeur de mappings :

1. Ouvrez le fichier de mappings (`mappings-moi.json`…).
2. Bouton **« ⚡ Temps réel… »**.
3. **« 💾 Installer / Mettre à jour »** : crée et démarre les deux services
   `--user`, pointés sur le fichier de mappings actif :
   - `proton-watch.service`   → `local_watcher.py`
   - `proton-consume.service` → `realtime_consumer.py`

Ils redémarrent automatiquement à l'ouverture de session (`WantedBy=default.target`,
`Restart=on-failure`).

Équivalent manuel (pour référence), une fois les `.service` écrits dans
`~/.config/systemd/user/` :

```bash
systemctl --user daemon-reload
systemctl --user enable --now proton-watch.service proton-consume.service
# Mise à jour de code : « enable --now » ne redémarre PAS un service déjà lancé.
# L'application le fait d'elle-même ; en manuel, forcez le rechargement :
systemctl --user restart proton-watch.service proton-consume.service
systemctl --user status proton-consume.service
journalctl --user -u proton-consume.service -n 50 --no-pager
```

### Persistance hors session (linger)

Comme pour la planification, sans **linger** les démons `--user` s'arrêtent à la
déconnexion. La fenêtre temps réel affiche l'état du linger et rappelle la
commande (admin, une seule fois) :

```bash
sudo loginctl enable-linger <utilisateur>
```

---

## 2. NAS — watcher NAS (sur le NAS)

> **Uniquement si vous utilisez un NAS.** Par défaut, une installation neuve est en
> mode **local seul** : les dossiers se synchronisent directement vers Proton Drive,
> sans NAS. Dans ce cas, **sautez les sections 2 et 3** — rien de ce qui suit n'est
> requis. Le NAS s'active explicitement dans la Configuration (« Utiliser un NAS »).

Le watcher NAS tourne **sur le NAS**, en service **système** (il doit démarrer au
boot sans session ouverte), sous un compte du NAS qui peut lire les dossiers
sauvegardés et écrire dans le dossier partagé. Le GUI ne le pilote pas : il lui
envoie ses fichiers, puis l'observe à travers le dossier partagé.

> **Pourquoi un service système (pas `--user`) et sans linger ?** Le poste
> utilise des services `--user` avec *linger* car ils vivent dans votre session
> graphique. Le NAS, c'est différent : **on n'y ouvre jamais de session**. Un service
> `--user` n'aurait aucune session à laquelle se rattacher, et le linger n'a aucun
> sens. Un service **système** (`/etc/systemd/system/`, activé avec un simple
> `sudo systemctl enable`) démarre au boot, tourne sous son propre compte, et ne
> nécessite ni session ni linger — exactement ce qu'il faut pour un NAS sans écran.
> N'utilisez **pas** `systemctl --user` ni `enable-linger` sur le NAS.

**Le dossier partagé.** C'est un montage NFS du poste, n'importe quel dossier exporté
par le NAS. L'application y range ses fichiers dans `proton-sync/` : les scripts du
watcher, `locale/`, `settings.json` (la langue de l'interface — le NAS ne lit jamais
`~/.config`), le fichier de service `proton-nas-watch.service`, et les dossiers
`config/` (copies des mappings) et `queue/` (marqueurs). Le watcher trouve `config/`
et `queue/` à côté de lui-même : aucun chemin n'est imposé sur le NAS.

**Avec l'assistant.** Le bouton « Assistant de démarrage… » de l'éditeur (il s'ouvre
seul au premier lancement, et l'application le propose quand vous cochez « Utiliser
un NAS ») mène aux trois pages du NAS : le dossier partagé, les correspondances de
chemins, puis le watcher. À la page du watcher, indiquez le compte du NAS qui fera
tourner le service et cliquez sur « Envoyer au NAS » : les scripts et le fichier de
service, fabriqué pour ce compte, arrivent dans `proton-sync/`. L'assistant affiche
alors les deux commandes à lancer sur le NAS, avec les vrais chemins, puis « Vérifier
le watcher » attend sa réponse et teste chaque correspondance.

**Sans l'assistant.** Renseignez « Compte du NAS qui fait tourner le watcher » dans
« ⚙ Configuration… », puis cliquez sur « 💾 Installer / Mettre à jour » dans la
fenêtre temps réel : le résultat est le même, et le message de fin donne la commande
à lancer. Laissez ce champ vide si vous avez écrit votre fichier de service
vous-même : rien n'est alors fabriqué ni déposé.

Les deux commandes, sur le NAS — ici pour un dossier partagé `/home/nasuser` :

```bash
sudo apt install python3-pyinotify
```

```bash
sudo cp /home/nasuser/proton-sync/proton-nas-watch.service /etc/systemd/system/ \
  && sudo systemctl daemon-reload \
  && sudo systemctl enable proton-nas-watch.service \
  && sudo systemctl restart proton-nas-watch.service
```

La seconde vaut aussi pour une mise à jour du fichier de service. Pour contrôler le
service, sur le NAS :

```bash
systemctl status proton-nas-watch.service
journalctl -u proton-nas-watch.service -n 50 --no-pager
```

**Écrire le fichier soi-même.** Si vous préférez que l'application ne fabrique pas ce
fichier, laissez le champ du compte vide et créez-le directement sur le NAS. Deux
valeurs sont propres à votre NAS : le compte (`User=`) et le dossier `proton-sync`
(`WorkingDirectory=` et `ExecStart=`). L'exemple ci-dessous vaut pour le compte
`nasuser` et le dossier partagé `/home/nasuser`.

Sur le NAS, ouvrez l'éditeur :

```bash
sudo nano /etc/systemd/system/proton-nas-watch.service
```

Collez ce contenu, adaptez les deux valeurs, puis enregistrez :

```ini
[Unit]
Description=NAS real-time watcher (Proton Drive) — writes markers
After=network-online.target local-fs.target
Wants=network-online.target

[Service]
Type=simple
User=nasuser
WorkingDirectory=/home/nasuser/proton-sync
ExecStart=/usr/bin/python3 /home/nasuser/proton-sync/nas_watcher.py
Environment=PYTHONUNBUFFERED=1
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
```

Puis, sur le NAS :

```bash
sudo systemctl daemon-reload \
  && sudo systemctl enable proton-nas-watch.service \
  && sudo systemctl restart proton-nas-watch.service
```

Le watcher lit les copies de mappings dans `proton-sync/config/`
(`mappings-<compte>.json`, une par personne) — c'est ce que **pousse l'éditeur**
via *Temps réel → ⬆ Pousser les mappings vers le NAS*. Il recharge ces copies à
chaud : un nouveau push est pris en compte en moins de 30 s, sans redémarrer le
service. Tant qu'aucun mapping n'a sa source sur le NAS, il reste en attente,
répond aux tests de correspondance, et le dit dans son journal (« Pas encore de
cible NAS »).

> **Scripts vs mappings.** Ce rechargement à chaud concerne les **mappings**. Mettre
> à jour les **scripts** du NAS eux-mêmes (`nas_watcher.py`, `config.py`, catalogues
> `locale/`…) exige, une fois poussés, un redémarrage manuel du service :
> `sudo systemctl restart proton-nas-watch.service`. L'application vous le signale —
> badge « ! » sur l'icône de la barre des tâches et avertissement dans la fenêtre
> temps réel — après un « Installer / Mettre à jour », avec la commande exacte à copier.

---

## 3. Vérifier la chaîne complète

0. **⚙ Configuration… → Test** sur chaque correspondance (ou « Vérifier le watcher »
   dans l'assistant) : ● (vert). Le watcher du NAS répond, et chaque paire désigne
   bien le même dossier des deux côtés.
1. **⚡ Temps réel… → ⬆ Pousser les mappings vers le NAS** : l'indicateur passe
   au ● (vert) « À jour sur le NAS ».
2. **Watcher NAS (observation)** : ● (vert) « NAS joignable ».
3. Modifiez un fichier dans une source surveillée → un marqueur apparaît dans la
   file, le consommateur le traite après le délai de debounce.
4. **Files de marqueurs** : le compteur revient à 0 une fois traité.

---

## Rappel — réglages temps réel

- **Délais** : `~/.proton-drive-sync/realtime.conf` (JSON `debounce_seconds`,
  `cycle_seconds`), écrit par l'éditeur, relu **à chaud** par le consommateur à
  chaque cycle. Pas de redémarrage nécessaire.
- **Files** : marqueurs dans `~/.proton-drive-sync/queue/` (locale) et
  `/media/home_nas/proton-sync/queue/<compte>/` (NAS via NFS). L'éditeur les compte
  et peut les vider.
- **Mode NAS** : le réglage « Utiliser un NAS » (Configuration) s'applique **à chaud** —
  la bascule local ↔ NAS est prise en compte en ~30-60 s sans redémarrer les démons.

---

## Détection immédiate, envoi temporisé

Deux temps distincts, à ne pas confondre :

- **La détection est instantanée.** Les watchers (inotify) sont événementiels :
  dès qu'un fichier bouge, le noyau les notifie et le marqueur est déposé
  **immédiatement**. Il n'y a aucun délai de grâce à ce niveau.
- **La temporisation est en aval, à la consommation.** Le `debounce` et le
  `cycle` (par défaut 60 s / 60 s) agissent sur le **consommateur** : il regroupe
  les marqueurs mûrs et **attend** avant de lancer le moteur vers Proton.

Le debounce est **ancré à la première observation** d'un dossier, mais chaque
nouvelle écriture dans ce dossier **réarme** l'échéance. Autrement dit, tant
qu'un dossier est activement modifié, il n'est pas considéré comme « stable » et
la synchro ne part pas : elle attend ~`debounce_seconds` **après la dernière
modification**. On peut donc éditer un dossier (montage PDF, retouches en série…)
aussi longtemps qu'on veut sans déclencher d'envoi ; la synchro ne part qu'une
fois l'activité calmée.

Conséquence pratique : voir plusieurs dizaines de marqueurs s'accumuler pendant
qu'on travaille est **normal** — c'est la file qui se remplit en attendant la
stabilisation. Ils fusionnent ensuite en une seule synchro du dossier (voir
déduplication ci-dessous). Pour une marge plus large, augmenter `debounce`
(section 2 de la fenêtre Temps réel) ; 60 s couvre déjà une session d'édition normale puisque le
compteur se réarme à chaque écriture.

---

## Qui voit quoi : les deux watchers et le NFS

La surveillance est **distribuée** entre deux watchers, et leur répartition tient
à une subtilité du NFS au niveau du noyau.

- Le **watcher de la machine locale** (`local_watcher.py`) surveille les sources locales
  (ext4) **et** les sources NAS montées en NFS (`/media/nas1…`). Tous ses
  marqueurs vont dans la file **locale** (`~/.proton-drive-sync/queue/`).
- Le **watcher du NAS** (`nas_watcher.py`) surveille le **disque local du NAS** et
  écrit dans la file **NAS** (`/home/nasuser/proton-sync/queue/<user>/`, vue côté
  la machine locale comme `/media/home_nas/proton-sync/queue/<user>/`).

**Ce que le NAS voit des écritures NFS de la machine locale.** Contrairement à une idée
répandue, l'inotify du NAS n'est pas totalement aveugle aux écritures faites par
la machine locale via NFS. Le serveur NFS (`nfsd`) exécute les requêtes des clients
comme de vraies opérations locales sur le disque du NAS :

- **Créations, suppressions, renommages** (opérations *structurelles*,
  synchrones) → **vues** par l'inotify du NAS.
- **Modifications en place** d'un fichier existant → **pas fiablement vues** (le
  client NFS met les écritures de données en cache et les transmet de façon
  asynchrone).

C'est précisément ce dernier trou — les modifications que le NAS rate — qui
justifie la surveillance NFS **côté machine locale** : elle rattrape ce que le NAS ne
voit pas. Règle à retenir : **le NAS voit les créations / suppressions /
renommages NFS de la machine locale, mais pas les modifications en place ; la surveillance
la machine locale reste indispensable pour ces dernières.**

**Double observation, sans double envoi.** Pour une opération structurelle (ex.
l'écriture atomique de PDF Arranger : temporaire créé puis renommé sur la cible),
les **deux** watchers déposent un marqueur — la machine locale via NFS (file locale) et
le NAS en local (file NAS). Ce n'est pas un défaut : le consommateur **fusionne
par dossier et applique le debounce**, si bien que ces marqueurs se résolvent en
**une seule** synchro du dossier concerné. Aucun fichier n'est transféré deux
fois.

---

## La relève bidirectionnelle

Les watchers ne voient que ce qui change ici. Pour ce qui change sur Proton, le
consommateur lance toutes les 30 s une **relève** (`proton_sync.py <fichier>
--twoway-poll`), quand le fichier a un mapping bidirectionnel, ou quand la sonde
est installée et que le fichier a un mapping d'envoi de type dossier :

- la sonde lit le flux d'événements de Proton, en un seul appel pour tous les
  mappings du fichier ;
- les mappings bidirectionnels reçoivent ce qui a changé sur Proton : seuls les
  dossiers concernés sont relus et réconciliés ;
- pour les mappings d'envoi, la relève vérifie que leur dossier Proton est toujours
  en place, et note les changements faits sur Proton par autre chose que
  l'application.

La relève, comme les passages locaux, propage les suppressions des mappings dont
la case de suppression (« Autoriser ce mapping à supprimer sur Proton ce qui a été supprimé localement » en envoi, « Autoriser ce mapping à propager les suppressions dans les deux sens » en bidirectionnel) est cochée ; la case de la
fenêtre « ⏰ Planification… » ne règle que le passage planifié. Une relève calme ne laisse
aucune trace dans le journal. Une lecture complète du côté Proton, longue et rare,
y est toujours dite : la ligne « ▶ » du mapping relu, puis la ligne
`[full-listing]` qui donne la raison ; pour un passage local, la raison suit la
ligne « → synchro ». La relève lance aussi d'elle-même le passage d'un mapping
bidirectionnel dont les exclusions ont changé, sans attendre un changement ici ou
sur Proton : les nouvelles exclusions s'appliquent en moins d'une minute. Une pause (sonde absente, pas connectée, trousseau
verrouillé) ou un échec y est écrit une fois, et le retour à la normale aussi
(« ⇄ Synchro bidirectionnelle depuis Proton reprise. ») ; après des échecs, la
relève s'espace (jusqu'à environ 6 minutes et demie) puis reprend son rythme.

Un changement local dans un mapping bidirectionnel suit le chemin ordinaire : le
watcher dépose un marqueur, puis le consommateur lance un passage du mapping limité
au dossier signalé.

---

## Exclusions en temps réel

Les watchers déposent un marqueur pour **tout** changement (ils n'appliquent pas
les exclusions) ; c'est le **moteur** qui filtre, avec un garde-fou dédié au mode
temps réel (`--subpath`) :

- le moteur teste **chaque segment** du chemin ciblé sous la racine du mapping —
  la cible elle-même (`__pycache__`, `logs`) **et ses ancêtres** (une cible
  `.Trash-1000/info` est sautée parce que `.Trash-1000` matche `.Trash-*`) ;
- un chemin exclu est sauté **proprement** : ni upload, ni création du dossier
  distant, ni suppression ;
- la ligne émise porte le **tag stable `[subpath-excluded]`** (hors traduction),
  que le consommateur détecte pour afficher « 🚫 exclu (nom filtré) — rien à
  synchroniser » au lieu d'un « ✓ ok » ambigu.

Le journal garde donc une trace de chaque tentative filtrée (la paire
`→ synchro` + `🚫 exclu`). Les watchers ne savent pas encore éviter de créer ces
marqueurs.

---

## Langue des démons (i18n)

Les démons lisent la préférence de langue au **démarrage** (cascade :
`settings.json` → langue du système → anglais). Après un changement de langue
dans ⚙ Configuration, redémarrez les démons pour l'appliquer :
`systemctl --user restart proton-watch.service proton-consume.service`.
Le journal conserve l'historique dans la langue d'origine (mélange normal
après une bascule) ; les **descriptions d'unités** affichées par systemd
(« Started … ») sont réécrites dans la langue courante au prochain
« Installer / Mettre à jour ».

---

## Persistance après un redémarrage

Pour que le temps réel reparte après un reboot, **trois conditions** doivent être
réunies, dans cet ordre. Il suffit qu'un seul maillon manque pour que tout
attende (les démons tournent, mais à vide).

1. **Réseau disponible au boot.** Profil de connexion *système* — c'est le cas
   par défaut de l'Ethernet filaire. Un profil « pour cet utilisateur seulement »
   (fréquent en Wi-Fi, clé stockée dans le trousseau) ne monte qu'à l'ouverture
   de session. Vérifier : `nmcli -f connection.permissions connection show "<nom>"`
   → vide (`--`) = système.

2. **NAS monté au boot.** *C'est le piège principal.* Si les montages NAS se font à l'ouverture de session
   (montages GVfs/Nemo), les démons démarrent sur des points de montage **vides**
   et ne voient ni les sources ni la file de marqueurs — donc rien ne se
   synchronise tant que personne n'a ouvert de session graphique.

   **Correctif : monter les NFS dans `/etc/fstab` avec `_netdev`** (montage ferme
   au boot, après le réseau). Important : **ne pas** ajouter
   `x-systemd.automount`, qui ne monterait qu'au *premier accès* — piège pour des
   watchers inotify qui démarrent avant cet accès.

   ```
   192.168.1.10:/media/nas1  /media/nas1      nfs  _netdev,nofail,rw,hard,proto=tcp,nfsvers=3,exec,auto,acl    0 0
   192.168.1.10:/media/nas2  /media/nas2      nfs  _netdev,nofail,rw,hard,proto=tcp,nfsvers=3,exec,auto,acl    0 0
   192.168.1.10:/home/nasuser    /media/home_nas  nfs  _netdev,nofail,rw,hard,proto=tcp,nfsvers=4.2,exec,auto,acl  0 0
   ```

   Les montages **bind** qui en dépendent reçoivent
   `bind,x-systemd.requires-mounts-for=/media/nasX` (garantit l'ordre : le NFS
   monte avant le bind) et `x-gvfs-hide` (évite d'encombrer la barre latérale de
   Nemo, surtout avec deux utilisateurs).

   **Filet supplémentaire — watcher conscient des montages.** Même si une course
   au boot subsiste (le watcher démarre avant que le montage NFS soit prêt), le
   watcher local **surveille immédiatement** ce qui est monté (les sources locales)
   puis **ré-scanne** les montages — vite au démarrage — pour ajouter les sources
   NAS dès qu'elles apparaissent. Il ne reste donc pas aveugle au NAS pour toute
   la session. En console au reboot, on voit soit directement les
   cibles complètes, soit une montée `0 NAS → 🔄 Ré-scan : N cible(s)` en quelques
   secondes. Il retire aussi une cible dont le montage tombe (`➖`) et la reprend
   s'il remonte (`➕`).

3. **Trousseau déverrouillé.** Le CLI et la sonde exigent le trousseau, qui ne
   s'ouvre qu'à l'**ouverture de session graphique** — *pas* un login console/TTY.
   Tant qu'aucune session graphique n'est ouverte, le consommateur sonde
   l'authentification (`proton_sync.py --check-auth`), constate que c'est
   verrouillé, écrit **une seule** ligne « ⏳ Proton injoignable — marqueurs
   conservés, aucun passage lancé. … » et **conserve** ses marqueurs (rien perdu) — sans lancer de passage voué au
   code 2, donc sans rafales d'échecs dans le journal. À la connexion, il
   **reprend automatiquement** (« 🔓 Session ouverte — lancement du passage. ») et
   vide la file. Les mappings bidirectionnels sont en pause pendant ce temps.

**Conséquence pratique :** après un redémarrage, il faut ouvrir **la session
graphique de chaque utilisateur** pour que sa file se vide. Les fichiers
ajoutés entre-temps (ex. via SFTP depuis un téléphone) s'accumulent dans la file
NAS et se synchronisent à l'ouverture de la session concernée. **C'est le filet de
sécurité voulu, pas un défaut** : le trousseau protège les identifiants Proton au
repos. (Si un trousseau a un mot de passe *vide*, son démon peut synchroniser sans
login graphique — plus commode, mais identifiants accessibles au repos. Choix à
assumer explicitement.)

### Vérifier la chaîne après un reboot (console, AVANT login : Ctrl+Alt+F2)

```
# 1. NAS joignable sans session ?
ping -c2 192.168.1.10

# 2. NAS réellement monté au boot ? (le test décisif)
systemctl --type=mount --all | grep -E 'home_nas|nas1|nas2'   # attendu : 3x active/mounted
findmnt /media/home_nas /media/nas1 /media/nas2

# 3. La file est-elle visible ?
ls /media/home_nas/proton-sync/queue/                          # attendu : un dossier par personne
```

Si les trois montages sont `active/mounted` et la file visible **sans session
ouverte**, le montage est bon. Il ne reste alors que le trousseau, qui se
déverrouille à l'ouverture de session graphique — et les files se vident.

> Note de diagnostic : `findmnt` peut paraître vide juste après le boot alors que
> `systemctl --type=mount` montre bien `active/mounted` — c'est `systemctl` qui
> fait foi. Et un `#` collé en début de ligne de commande la transforme en
> commentaire (le shell l'ignore sans rien exécuter).
