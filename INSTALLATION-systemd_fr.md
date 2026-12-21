🇬🇧 [English](INSTALLATION-systemd.md) | 🇫🇷 Français

# Planification de la synchro Proton Drive avec systemd (timer --user)

La planification lance un **passage complet** de tous les mappings d'un fichier, à
heure fixe : mappings d'envoi et mappings bidirectionnels. Avec le temps réel en
place, ce passage sert de **filet** : il réconcilie ce que le temps réel n'a pas
traité et bâtit l'arborescence des mappings qui ne sont pas encore prêts.

Le passage a besoin du **trousseau de secrets déverrouillé**, où le CLI et la sonde
des événements gardent leurs sessions, donc d'une session graphique ouverte. C'est
pourquoi la planification est un timer systemd `--user`, qui tourne dans le contexte
de la session de l'utilisateur, et non une tâche cron. Si la session n'est pas
ouverte au déclenchement, le moteur le détecte, sort proprement (code 2) et réessaie
au déclenchement suivant — aucun blocage, aucune corruption.

> **Le plus simple : la fenêtre « ⏰ Planification… » de l'éditeur.** Elle installe et
> règle le timer en un clic — elle **génère** `proton-sync.service` et
> `proton-sync.timer`, recharge systemd et active le timer — et permet de choisir la
> **fréquence** (quotidienne, **hebdomadaire** avec jour et heure, ou horaire) ainsi
> que les suppressions (Option A ou B, voir plus bas). La procédure manuelle
> ci-dessous reste valable comme **repli**, ou pour comprendre ce que l'application
> fait.
>
> Pour la **couche temps réel**, voir `INSTALLATION-realtime_fr.md`.

---

## Avant de commencer : où placer le binaire du CLI Proton

L'application n'exécute pas la synchro elle-même : elle pilote le binaire officiel
`proton-drive`, que vous téléchargez séparément. Elle cherche le binaire dans
cet ordre :

1. la variable d'environnement `PROTON_DRIVE_CLI`, si elle est définie ;
2. le champ **« Chemin du binaire proton-drive »** de la fenêtre **⚙ Configuration** ;
3. `<dossier de l'application>/proton-drive`, si ce fichier est exécutable ;
4. la commande `proton-drive`, si elle est installée sur le système (`PATH`).

**Le plus simple** : déposez le binaire **à côté de l'application** (étape 3),
ou installez-le sur le système (`PATH`). Pour le garder ailleurs, renseignez
le champ de la fenêtre Configuration.

> **Si vous changez ce chemin APRÈS avoir installé les services**, réinstallez-les
> (bouton « 💾 Installer / Mettre à jour », ou en réécrivant les unités à la main) :
> les unités systemd embarquent le chemin **au moment de leur création** et
> continueraient sinon à pointer sur l'ancien emplacement.

La sonde des événements, elle, est cherchée à côté des scripts, puis dans `~/.local/bin`, puis sur le `PATH`. `~/.local/bin` est regardé par son nom, parce qu'un service lancé avant l'ouverture de la session ne l'a pas toujours sur son `PATH`.

---

## Où vivent les réglages

Les réglages sont dans `~/.config/proton-drive-cli-sync/settings.json`
(`$XDG_CONFIG_HOME/proton-drive-cli-sync/settings.json` si cette variable est définie).
Une sauvegarde du dossier de l'application ne les inclut pas : ajoutez aussi
`~/.config/proton-drive-cli-sync`. `PROTON_SYNC_SETTINGS`, si elle est définie,
désigne ce fichier à la place.

---

## Installation manuelle (repli) — pour chaque utilisateur Linux

Les commandes ci-dessous sont à exécuter **dans la session de l'utilisateur
concerné** (connecté en graphique, trousseau déverrouillé). Ne pas utiliser
`sudo` — tout se passe au niveau utilisateur. Dans les exemples, l'application est
dans `~/proton-drive-cli-sync` et le fichier de mappings s'appelle
`mappings-moi.json` : adaptez les deux.

### 1. Écrire le service

```bash
mkdir -p ~/.config/systemd/user
nano ~/.config/systemd/user/proton-sync.service
```

Collez ce contenu, adaptez les chemins de `ExecStart`, puis enregistrez. `%h`
désigne votre dossier personnel.

```ini
[Unit]
Description=Proton Drive sync
After=network-online.target
StartLimitIntervalSec=1h
StartLimitBurst=6

[Service]
Type=exec
ExecStart=/usr/bin/python3 %h/proton-drive-cli-sync/proton_sync.py %h/proton-drive-cli-sync/mappings-moi.json
SuccessExitStatus=0 2 4
RestartPreventExitStatus=5
Restart=on-failure
RestartSec=120
RuntimeMaxSec=6h

[Install]
WantedBy=default.target
```

Si le binaire du CLI n'est ni à côté de l'application ni sur le `PATH`, ajoutez dans
la section `[Service]` une ligne
`Environment=PROTON_DRIVE_CLI=/chemin/vers/proton-drive`.

### 2. Écrire le timer

```bash
nano ~/.config/systemd/user/proton-sync.timer
```

Collez ce contenu, puis enregistrez :

```ini
[Unit]
Description=Triggers the Proton Drive sync

[Timer]
OnCalendar=*-*-* 03:00:00
Persistent=true
RandomizedDelaySec=300

[Install]
WantedBy=timers.target
```

### 3. Recharger systemd et activer le timer

```bash
systemctl --user daemon-reload
systemctl --user enable --now proton-sync.timer
```

### 4. Vérifier que le timer est bien armé

```bash
systemctl --user list-timers proton-sync.timer
```

Vous devriez voir la prochaine échéance (NEXT).

### 5. Tester le service immédiatement

```bash
systemctl --user start proton-sync.service
```

Puis regarder le résultat :

```bash
systemctl --user status proton-sync.service
```

```bash
journalctl --user -u proton-sync.service -n 50 --no-pager
```

---

## Permettre l'exécution même sans session graphique active (linger)

Par défaut, les services `--user` s'arrêtent quand l'utilisateur se déconnecte.
Activer le *linger* les garde en vie hors session, et les relance au démarrage de la
machine. **Cette commande nécessite les droits d'administration (une seule fois, par
utilisateur)** :

```bash
sudo loginctl enable-linger <utilisateur>
```

Le linger fait tourner les services, pas le trousseau : celui-ci reste verrouillé
tant que la session n'est pas ouverte. Avec le linger seul, le moteur tourne donc
mais sort proprement en code 2. C'est voulu : pas de blocage, juste un passage sauté
jusqu'à ce que la session soit rouverte.

Pour vérifier l'état du linger :

```bash
loginctl show-user <utilisateur> | grep Linger
```

---

## Comportement en cas de session non ouverte

Si le timer se déclenche alors que la session de l'utilisateur n'est pas
ouverte (trousseau verrouillé) :

1. Le moteur fait son test d'authentification (`filesystem list /`) au démarrage.
2. Ça échoue (trousseau verrouillé).
3. Le moteur affiche un message clair et sort avec le **code 2**.
4. systemd considère ça comme un succès (grâce à `SuccessExitStatus=0 2 4`), donc
   pas de service en « failed ».
5. Le cache n'est pas touché, le verrou est libéré.
6. Au déclenchement suivant, nouvelle tentative.

La sonde des événements a besoin du même trousseau. Si elle seule ne peut pas lire
le flux, les mappings bidirectionnels sont mis en pause pour ce passage, avec une
ligne qui dit pourquoi, et les mappings d'envoi passent normalement.

---

## Collision avec le temps réel (relance automatique)

Le passage planifié et le **consommateur temps réel** partagent le verrou
`~/.proton-drive-sync/proton_sync.lock` : jamais deux passages en parallèle. Si le
consommateur tient le verrou au moment où le timer se déclenche (par exemple une
sauvegarde de téléphone en pleine nuit a réveillé le temps réel), le moteur planifié
sort en **échec (code 1)**.

Pour que ça ne saute pas tout le passage, le service est en `Type=exec` avec
`Restart=on-failure` et `RestartSec=120` : systemd le **relance automatiquement
environ 2 minutes plus tard**, le temps que le consommateur ait fini et libéré le
verrou. `StartLimitBurst=6` (sur `StartLimitIntervalSec=1h`) borne les tentatives
pour éviter toute boucle si le problème persiste. Le code 2 (trousseau verrouillé)
reste un succès et ne provoque donc **pas** de relance inutile.

Pour observer une relance après une vraie collision :

```bash
journalctl --user -u proton-sync.service --since today --no-pager
```

Vous verrez un échec (`status=1`) suivi, environ 2 minutes plus tard, d'un nouveau
« Starting… » puis « Finished… » qui réussit.

---

## Codes de sortie

Le service planifié lance un passage complet. Voici les codes du moteur qui comptent pour cette unité :

| Code | Signification | systemd |
| --- | --- | --- |
| 0 | Passage terminé, rien n'a échoué | succès |
| 1 | Verrou tenu par un autre passage, ou le CLI ne peut pas démarrer | `Restart=on-failure` (borné) |
| 2 | Authentification échouée (trousseau verrouillé ou panne Proton/réseau) | `SuccessExitStatus`, pas de relance |
| 4 | Compte Proton changé ; rien n'a été synchronisé | `SuccessExitStatus`, pas de relance |
| 5 | Passage terminé, mais au moins un envoi, un listage, un dossier illisible, un refus de permission, un dossier sauté après blocage, une corbeille, une suppression refusée ou une source manquante a échoué | unité **failed**, `RestartPreventExitStatus=5` pour que systemd ne la relance pas. Le timer suivant, ou le cycle temps réel, réessaie |

Le code 3 ne concerne que `--subpath` quand le dossier n'a pas encore été indexé, et le code 6 la relève du temps réel quand la synchro bidirectionnelle est en pause. L'unité planifiée n'utilise ni l'un ni l'autre.

La dernière ligne d'un passage est un objet JSON `[run-result]` (code de sortie, mode, compteurs). `~/.proton-drive-sync/last-run.json` garde le dernier passage complet et le dernier passage `--subpath` séparément.

Des unités écrites par une ancienne version peuvent ne pas avoir `RestartPreventExitStatus=5`, ou porter une description périmée. Ouvrir l'éditeur de mappings les réécrit à partir du fichier de mappings, de l'heure et de `--delete` déjà installés. Le chemin du moteur sur `ExecStart` et `PROTON_DRIVE_CLI` restent tels quels ; seul « 💾 Installer / Mettre à jour » change ces deux chemins. Si vous n'ouvrez jamais l'éditeur, réécrivez-les une fois vous-même, depuis le dossier de l'application :

```bash
python3 schedule_manager.py --refresh-units
```

```bash
systemctl --user cat proton-sync.service | grep RestartPreventExitStatus
```

Vous devez voir `RestartPreventExitStatus=5`.

---

## Journal des passages

Le bouton **« 📜 Journal des passages… »** de la fenêtre Planification donne accès
au journal du service planifié sans commande manuelle :

- **dernière exécution** par défaut — isolée par sa **ligne de démarrage**
  dans le journal (fiable même après un redémarrage, contrairement à l'état de
  systemd, vidé à chaque redémarrage) ;
- **résumé** en tête : date et résultat (« ✅ succès », « ❌ échec (code 1) » =
  collision de verrou, « ⏹ interrompu »), reconnu quelle que soit la langue de
  l'historique ;
- **sélecteur de date** (calendrier) pour un jour précis.

Aucun fichier n'est créé : l'application lit le **journal systemd**, que systemd
borne et purge lui-même — plusieurs mois d'historique en pratique. Équivalents en
ligne de commande :

```bash
journalctl --user -u proton-sync.service -n 200 --no-pager
```

```bash
journalctl --user -u proton-sync.service --since "AAAA-MM-JJ" --until "AAAA-MM-JJ 23:59:59"
```

---

## Changer l'heure ou la fréquence

**Le plus simple est de passer par la fenêtre « ⏰ Planification… »**
(menu Fréquence : Quotidien / Hebdomadaire / Toutes les heures, plus jour et heure),
puis « 💾 Installer / Mettre à jour ». Elle réécrit le `OnCalendar` et réarme le
timer. Méthode manuelle équivalente : modifier la ligne `OnCalendar=` de
`~/.config/systemd/user/proton-sync.timer`, puis :

```bash
systemctl --user daemon-reload
systemctl --user restart proton-sync.timer
```

`restart` et non `start` : un `start` ne recalcule pas la prochaine échéance (état
`Trigger: n/a`).

Exemples de valeurs `OnCalendar` :
- `*-*-* 03:00:00`        -> tous les jours à 3 h 00
- `*-*-* 03,15:00:00`     -> tous les jours à 3 h 00 et 15 h 00
- `Mon *-*-* 03:00:00`    -> tous les lundis à 3 h 00
- `*-*-* *:00:00`         -> toutes les heures pile

---

## Les suppressions dans la planification : Option A ou Option B

**À comprendre absolument** : autoriser la suppression sur un mapping ne suffit pas
pour que la planification supprime. Le moteur ne propage les suppressions **que** si
`--delete` est présent sur la ligne `ExecStart` du service. C'est donc le service qui
décide si la planification est additive ou miroir — quel que soit le contenu du
fichier de mappings.

Dans la fenêtre « ⏰ Planification… », c'est la case **« Option B — propager les
suppressions dans la planification (--delete) »**, suivie de « 💾 Installer / Mettre
à jour ».

### Option A — planification additive (case décochée)

`ExecStart` sans `--delete` :

```
ExecStart=/usr/bin/python3 %h/proton-drive-cli-sync/proton_sync.py %h/proton-drive-cli-sync/mappings-moi.json
```

Le passage planifié envoie mais ne supprime jamais. Les suppressions ne se font que
quand vous lancez un passage avec « Propager suppressions » (ou `--delete` en ligne
de commande). Mode prudent, contrôle total.

### Option B — planification miroir (case cochée)

`ExecStart` avec `--delete` :

```
ExecStart=/usr/bin/python3 %h/proton-drive-cli-sync/proton_sync.py %h/proton-drive-cli-sync/mappings-moi.json --delete
```

Le passage planifié devient un vrai miroir : ce qui est supprimé localement part à
la corbeille de Proton, pour chaque mapping qui autorise la suppression, sous réserve
du garde-fou de montage. Filets : le délai avant le passage pour remarquer une erreur,
et la corbeille Proton, qui conserve les éléments tant que vous ne la videz pas.

Cette case ne règle que le passage planifié. En temps réel, chaque mapping décide par
sa propre case de suppression (« Autoriser ce mapping à supprimer sur Proton ce qui a été supprimé localement » en envoi, « Autoriser ce mapping à propager les suppressions dans les deux sens » en bidirectionnel).

**Avant de passer à l'Option B** :
- faites plusieurs passages manuels avec suppression, sans surprise ;
- vérifiez que `mount_check.py` et `mapping_keys.py` sont à côté de
  `proton_sync.py` (sans eux, toutes les suppressions sont refusées) ;
- décidez pour chaque utilisateur Linux : chacun a son service.

---

## Vérification SHA1 périodique — optionnel

Un passage ordinaire ne relit pas le contenu d'un fichier dont la taille et la date
n'ont pas changé. Pour repérer aussi une modification qui les a conservées, lancez
de temps en temps un passage `--verify-hash` (dans l'éditeur : « Vérif. SHA1 »). Sur
un mapping bidirectionnel, cette option lance la vérification complète.

Pour la planifier, créez un second couple service et timer, `proton-verify.service`
et `proton-verify.timer`, sur le modèle des étapes 1 et 2. Dans le service, la ligne
`ExecStart` porte `--verify-hash` :

```
ExecStart=/usr/bin/python3 %h/proton-drive-cli-sync/proton_sync.py %h/proton-drive-cli-sync/mappings-moi.json --verify-hash
```

Dans le timer, la ligne `OnCalendar` donne la fréquence, par exemple le 1er de chaque
mois à 2 h 00 :

```
OnCalendar=*-*-01 02:00:00
```

Puis `systemctl --user daemon-reload` et
`systemctl --user enable --now proton-verify.timer`.

---

## Langue des unités

Les fichiers `.service` et `.timer` sont générés avec leurs `Description=` dans la
**langue courante au moment de « 💾 Installer / Mettre à jour »**, puis figés
(nature de systemd). Après un changement de langue dans ⚙ Configuration, les unités
de la planification que l'application a générées sont réécrites dans la nouvelle
langue à la prochaine ouverture de l'éditeur ; pour celles du temps réel, refaites
« 💾 Installer / Mettre à jour » dans la fenêtre Temps réel. Les lignes
« Started … » du journal utiliseront alors la nouvelle langue (l'historique, lui,
ne change pas). Des unités écrites à la main gardent leurs propres descriptions.

---

## Désactiver la planification

Dans la fenêtre « ⏰ Planification… » : « ⏸ Désactiver le timer ». En ligne de
commande :

```bash
systemctl --user disable --now proton-sync.timer
```
