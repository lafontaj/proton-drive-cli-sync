#!/usr/bin/env python3
"""
Moteur de synchro Proton Drive (NAS -> Proton, à sens unique). Les entrées
de la clé "sync_mappings" (direction "twoway") se synchronisent dans les deux
sens (twoway.py).

Lit un fichier JSON de mappings (voir proton_mapping_editor.py) et, pour
chaque entrée, n'envoie que les fichiers nouveaux ou modifiés plutôt que
de tout réenvoyer comme le ferait `upload --conflict-strategy replace`
seul. Une taille différente suffit à décider l'envoi. À taille ÉGALE, le
moteur ne conclut pas : si la taille et la date du fichier sont celles du
dernier passage réussi, il est inchangé ; sinon son SHA1 est comparé à
celui de Drive ; faute de SHA1 distant, ce sont les dates qui tranchent ;
et faute de toute preuve, le fichier est renvoyé.

Cache local : pour éviter un appel `filesystem list` côté Proton sur
chaque sous-dossier à chaque passage (très coûteux sur une arborescence
profonde), un cache JSON local stocke une empreinte de chaque dossier
synchronisé avec succès. Au passage suivant, si l'empreinte locale n'a
pas changé, on saute l'appel CLI. Le cache vit dans
~/.proton-drive-sync/cache/<nom_du_mapping>.cache et n'est qu'un raccourci :
le supprimer force un passage complet (équivalent à --ignore-cache).

Usage :
    python3 proton_sync.py mappings-user1.json --dry-run -v   # test, rien n'est envoyé
    python3 proton_sync.py mappings-user1.json                # exécution réelle
    python3 proton_sync.py mappings-user1.json --ignore-cache # ignore le cache pour ce passage
    python3 proton_sync.py mappings-user1.json --verify-hash  # vérif SHA1, ignore le cache

Variable d'environnement :
    PROTON_DRIVE_CLI   chemin vers le binaire proton-drive
                        (sinon : réglage, binaire à côté des scripts, puis PATH)
"""
__version__ = "1.39.2"   # version propre à CE fichier ; incrémentée quand il change (indépendant de GitHub)

import argparse
import atexit
import datetime
import fcntl
import fnmatch
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import time

# i18n (import guardé : sans i18n.py, messages en anglais — langue source).
try:
    from i18n import _
except ImportError:
    def _(s):
        return s

# Détection du type de source (nfs/local) pour le garde-fou de suppression.
# Le moteur cherche mount_check.py (et config.py) dans son propre dossier.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    import paths as _apppaths
except ImportError:
    _apppaths = None
try:
    import mount_check
    _HAS_MOUNT_CHECK = True
except ImportError:
    _HAS_MOUNT_CHECK = False

# Dossiers d'arrivée en conflit (mapping_keys.py) : sans ce module, on ne sait
# pas dire quels mappings se marchent dessus sur Proton — TOUTES les
# suppressions sont alors refusées, comme sans mount_check (garde-fou).
try:
    import mapping_keys
    _HAS_MAPPING_KEYS = True
except ImportError:
    _HAS_MAPPING_KEYS = False

# Réglages d'installation (chemins, présence NAS, extensions...) : une SEULE
# source de vérité partagée par le moteur, le GUI et les démons. Repli sûr si
# config.py est absent (déploiement minimal) : mêmes valeurs qu'avant son
# introduction, rien ne change pour qui ne l'a pas encore.
try:
    import config as appconfig
    _HAS_CONFIG = True
except ImportError:
    _HAS_CONFIG = False

if _HAS_CONFIG:
    LOCK_FILE = appconfig.LOCK_FILE
    CACHE_DIR = appconfig.CACHE_DIR
    FAILURES_LOG = appconfig.FAILURES_LOG
    RENAMED_LOG = appconfig.RENAMED_LOG
    HEALTH_FILE = appconfig.HEALTH_FILE
    LAST_RUN_FILE = appconfig.LAST_RUN_FILE
else:
    # Même arborescence que config.DATA_DIR, sans importer config.
    _DATA_DIR = os.path.expanduser("~/.proton-drive-sync")
    # Verrou pour empêcher deux exécutions simultanées sous le même compte
    # Linux. Placé sous le home plutôt que /tmp/ pour que chaque utilisateur
    # (un par utilisateur) ait son propre verrou.
    LOCK_FILE = os.path.join(_DATA_DIR, "proton_sync.lock")
    # Répertoire des fichiers de cache. Un cache par fichier de mappings,
    # indexé par le nom du JSON (chaque utilisateur a le sien).
    CACHE_DIR = os.path.join(_DATA_DIR, "cache")
    # Journal DÉDIÉ des échecs d'upload (option #2) : chaque fichier qui
    # refuse de monter (même après ré-essai individuel) y est consigné, une
    # ligne par échec, horodatage + chemin + raison. But : relire SEULEMENT
    # les échecs sans dérouler tout le journal.
    FAILURES_LOG = os.path.join(_DATA_DIR, "failures.log")
    # Journal DÉDIÉ des renommages d'extension (majuscule -> minuscule).
    RENAMED_LOG = os.path.join(_DATA_DIR, "renamed-extensions.log")
    # État de santé publié en fin de passage complet (cf. config.py).
    HEALTH_FILE = os.path.join(_DATA_DIR, "health.json")
    LAST_RUN_FILE = os.path.join(_DATA_DIR, "last-run.json")


# Compteurs du passage en cours. Même durée de vie que _UNREADABLE : un
# processus neuf à chaque lancement. main() rappelle reset() au début, au cas
# où le module serait importé et relancé. files_uploaded ne compte que les
# envois réellement partis ; le dry-run alimente files_would_upload.
class RunStats:
    COUNTERS = (
        "files_uploaded",
        "files_would_upload",
        "files_failed",
        "files_vanished",
        "folders_listing_failed",
        "folders_unreadable",
        "folders_permission_denied",
        "folders_stall_skipped",
        "items_trashed",
        "trash_failed",
        "rename_failed",
        "move_failed",
        "deletions_refused",
        "sources_missing",
        "destinations_missing",
        "mappings_total",
        "mappings_complete",
        "twoway_paused",
    )
    # Un de ces compteurs > 0 => le passage est allé au bout, mais incomplet.
    _FAILURES = (
        "files_failed",
        "folders_listing_failed",
        "folders_unreadable",
        "folders_permission_denied",
        "folders_stall_skipped",
        "trash_failed",
        "rename_failed",
        "move_failed",
        "deletions_refused",
        "sources_missing",
        "destinations_missing",
    )

    def __init__(self):
        self.reset()

    def reset(self):
        for name in self.COUNTERS:
            setattr(self, name, 0)
        self.started_at = None

    def add(self, name, n=1):
        setattr(self, name, getattr(self, name) + int(n))

    def to_dict(self):
        return {name: int(getattr(self, name)) for name in self.COUNTERS}

    def has_failures(self):
        return any(getattr(self, name) > 0 for name in self._FAILURES)


_RUN = RunStats()


def log_rename(src_path, dst_path):
    """Consigne un renommage d'extension (best-effort, n'interrompt jamais la
    synchro)."""
    try:
        os.makedirs(os.path.dirname(RENAMED_LOG), exist_ok=True)
        ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with open(RENAMED_LOG, "a", encoding="utf-8") as f:
            f.write(f"[{ts}] {src_path}  ->  {dst_path}\n")
    except OSError:
        pass


def log_failure(local_path, remote_parent, reason, kind="FAIL"):
    """Consigne au journal dédié (best-effort) un événement notable d'upload. Une
    ligne par fichier, avec la RAISON exacte renvoyée par le CLI. `kind` :
      - "FAIL"     -> échec réel (fichier PAS sur Proton) ;
      - "NO-THUMB" -> fichier bien téléversé mais SANS vignette (codec image
                      manquant : TIFF/HEIC/AVIF…). Gardé au journal pour garder la
                      trace de la raison et savoir quels fichiers n'ont pas d'aperçu
                      Proton."""
    try:
        os.makedirs(os.path.dirname(FAILURES_LOG), exist_ok=True)
        ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        line = (reason or "").strip().replace("\n", " ⏎ ")
        tag = "⚠ NO-THUMBNAIL" if kind == "NO-THUMB" else "❌ FAIL"
        with open(FAILURES_LOG, "a", encoding="utf-8") as f:
            f.write(f"[{ts}] {tag}  {local_path}  =>  {remote_parent}  :  {line}\n")
    except OSError:
        pass


def _is_thumbnail_error(reason):
    """True si l'échec vient de la génération de VIGNETTE / d'un codec image
    manquant (TIFF/HEIC/AVIF, etc.). Dans ce cas, l'upload SANS vignette réussit
    (le fichier est parfaitement sauvegardable ; seul l'aperçu Proton coince).
    On matche les termes stables du CLI, indépendants de la langue."""
    low = (reason or "").lower()
    return ("thumbnail" in low) or ("format not supported" in low)


def _is_vanished_error(reason):
    """True si l'échec vient de la DISPARITION du fichier entre le listing et
    l'upload (supprimé/déplacé pendant le traitement) : ENOENT / « no such file ».
    Ce n'est PAS un vrai échec — le fichier n'existe simplement plus. À distinguer
    d'un fichier présent mais illisible/corrompu (lui, reste un échec à consigner)."""
    low = (reason or "").lower()
    return ("enoent" in low or "no such file" in low)


# Valeur intégrée par défaut si config.py est absent ou le réglage vide/invalide.
_EXT_COLLISION_SUFFIX_DEFAULT = "_ProtonEditExt"

# Suffixe de DOUBLON ajouté par certains agents externes (Android/FolderSync,
# navigateurs, gestionnaires de fichiers) : « PHOTO.JPG (1) ». Sans cette
# reconnaissance, os.path.splitext() rend une extension « .JPG (1) » qui ne
# ressemble à aucune extension connue : le fichier échappe alors à la liste
# blanche et n'est jamais réparé, alors que c'est bel et bien une photo.
_DUP_SUFFIX_RE = re.compile(r"^(?P<stem>.*?)(?P<dup>\s*\(\d+\))$")


def split_ext_with_dup(name):
    """Découpe un nom de fichier en (base, extension, suffixe_de_doublon).

    « PHOTO.JPG »       -> ("PHOTO", ".JPG", "")
    « PHOTO.JPG (1) »   -> ("PHOTO", ".JPG", " (1)")
    « archive (2) »     -> ("archive (2)", "", "")   (pas d'extension : intact)

    Le suffixe de doublon est TOUJOURS restitué tel quel en fin de nom : on
    normalise l'extension, jamais la façon dont l'agent externe numérote ses
    doublons.
    """
    base, ext = os.path.splitext(name)
    if ext:
        m = _DUP_SUFFIX_RE.match(ext)
        if m and m.group("stem"):
            # « .JPG (1) » -> extension « .JPG », doublon « (1) »
            return base, m.group("stem"), m.group("dup")
        return base, ext, ""
    # Pas d'extension apparente : le nom se termine peut-être par « (1) »,
    # auquel cas la vraie extension est avant (« PHOTO.JPG (1) » est traité
    # ci-dessus, mais « PHOTO (1) » n'a réellement pas d'extension).
    return base, ext, ""


def ext_is_normalizable(ext, whitelist):
    """True si `ext` (avec son point, casse quelconque) fait partie des
    extensions dont la normalisation apporte quelque chose.

    `whitelist` vide = AUCUNE restriction (comportement historique). C'est un
    choix légitime de l'utilisateur qui vide le champ, pas un cas d'erreur.
    """
    if not whitelist:
        return True
    return ext.lstrip(".").lower() in whitelist


def _load_ext_whitelist():
    """Liste blanche effective, lue au plus près de l'usage. Repli sur « aucune
    restriction » si config.py est absent : le moteur ne doit jamais s'arrêter
    pour un réglage manquant, et l'ancien comportement reste le plus sûr des
    replis (il ne fait que trop de travail, jamais du travail faux)."""
    if not _HAS_CONFIG:
        return set()
    try:
        return appconfig.rename_ext_whitelist()
    except Exception:
        return set()


def _normalize_uppercase_ext(local_dir, entries, exclusions, dry_run=False, verbose=False,
                             collision_suffix=_EXT_COLLISION_SUFFIX_DEFAULT,
                             whitelist=None):
    """Renomme les fichiers (enfants DIRECTS de local_dir) dont l'extension finale
    contient des majuscules -> extension en minuscule, base du nom inchangée
    (IMG_1949.JPG -> IMG_1949.jpg, DOC.PDF -> DOC.pdf).

    Pourquoi : le CLI Proton détecte le type MIME à partir de l'extension de façon
    SENSIBLE À LA CASSE ; une extension majuscule est mal typée (octet-stream), ce
    qui casse la vignette (images), l'aperçu et l'icône (PDF, etc.). Normaliser la
    SOURCE règle le problème à la racine ET garde le cache cohérent (le distant
    portera le même nom minuscule que le local — pas de divergence, pas de ré-upload
    en boucle, pas d'orphelin).

    PORTÉE (liste blanche) : depuis le CLI 0.5.0 le type de média est correct
    même en majuscules ; la normalisation ne sert donc plus qu'à RÉPARER des
    fichiers téléversés avant lui, restés sans vignette. Or seuls les formats
    que Proton sait prévisualiser en ont une. On ne renomme donc que les
    extensions de `whitelist` : un .CFG de routeur ou un .Backup de téléphone
    serait modifié sans rien réparer — et, si un agent externe recrée le nom
    d'origine à chaque passe, chaque nuit ajouterait un fichier suffixé de plus,
    sur le disque comme sur le Drive (constaté en production).

    Sûreté :
      - dossiers et fichiers EXCLUS : jamais touchés (on ne modifie pas ce qu'on ne
        sauvegarde pas) ;
      - COLLISION : si la cible minuscule existe déjà (fichier distinct sur un FS
        sensible à la casse), on n'écrase JAMAIS — on insère `collision_suffix`
        (configurable, cf. config.py) avant l'extension, puis un compteur si
        nécessaire ;
      - SUFFIXE DE DOUBLON : « PHOTO.JPG (1) » est reconnu comme une photo et
        réparé en « PHOTO.jpg (1) » — le suffixe est restitué intact ;
      - dry-run : n'écrit rien, se contente d'annoncer les renommages.

    Retourne le nombre de renommages RÉELLEMENT effectués (0 en dry-run)."""
    if whitelist is None:
        whitelist = _load_ext_whitelist()
    renamed = 0
    for entry in entries:
        try:
            if entry.is_dir(follow_symlinks=False):
                continue
        except OSError:
            continue
        name = entry.name
        if _name_excluded(exclusions, name):
            continue
        base, ext, dup = split_ext_with_dup(name)
        if not ext or ext == ext.lower():
            continue   # pas d'extension, ou déjà minuscule
        if not ext_is_normalizable(ext, whitelist):
            continue   # hors liste blanche : renommer ne réparerait rien
        low_ext = ext.lower()
        target = base + low_ext + dup
        # Garde-fou anti-collision : ne jamais écraser une cible existante.
        if os.path.exists(os.path.join(local_dir, target)):
            n = 0
            while True:
                suffix = collision_suffix + ("" if n == 0 else f"_{n}")
                target = base + suffix + low_ext + dup
                if not os.path.exists(os.path.join(local_dir, target)):
                    break
                n += 1
        dst_path = os.path.join(local_dir, target)
        if dry_run:
            print(_("    ✎ [DRY-RUN] would fix uppercase extension: {a} -> {b}").format(
                a=entry.path, b=target))
            continue
        try:
            os.rename(entry.path, dst_path)
            renamed += 1
            # On affiche le chemin COMPLET de la source (et non le seul nom) : ça
            # permet au GUI d'extraire le dossier local et de le faire défiler en
            # mode épuré (voir que ça travaille), sans citer de chemin distant.
            print(_("    ✎ fixed uppercase extension: {a} -> {b}").format(
                a=entry.path, b=target))
            log_rename(entry.path, dst_path)
        except OSError as e:
            print(_("    ⚠  Could not rename {a}: {e}").format(a=name, e=e))
    return renamed


def _cache_file(config_path):
    """Le fichier cache JSON d'un fichier de mappings (indexé par son nom sans
    son chemin : déplacer le JSON ne casse pas le cache)."""
    return os.path.join(CACHE_DIR, os.path.basename(config_path).replace(
        ".json", "") + ".cache")


def _cache_db(config_path):
    """La base de synchro où le cache vit désormais (voir local_cache.py)."""
    import local_cache
    return local_cache.db_path(config_path, CACHE_DIR)


class Cache:
    """Cache des empreintes de dossiers déjà synchronisés avec succès.

    Pour chaque dossier local visité, on stocke une entrée :
      {
        "sig": { dir_mtime, files, remote_folder },   # l'empreinte locale
        "delete_synced": bool                          # le distant a-t-il été
                                                       # réconcilié (orphelins
                                                       # supprimés) lors d'un
                                                       # passage --delete ?
      }

    L'empreinte `sig` détecte tout changement local (ajout/suppression/
    renommage d'un enfant via dir_mtime ; modification de contenu via le mtime
    des fichiers). Le drapeau `delete_synced` mémorise si la propagation des
    suppressions a déjà été faite pour cet état.

    Pourquoi le drapeau : une suppression locale change TOUJOURS l'empreinte.
    Donc si l'empreinte est inchangée ET que le distant a déjà été réconcilié
    (delete_synced=True), on peut sauter l'appel CLI même en mode --delete : il
    ne peut pas y avoir de nouvel orphelin. Mais si un dossier a été mis en cache
    par un passage SANS --delete (delete_synced=False), une suppression locale
    survenue avant ce passage n'a peut-être jamais été propagée — il faut donc
    vérifier le distant au prochain --delete, même si l'empreinte est "fraîche".

    RÉTROCOMPATIBILITÉ : les anciens caches stockaient directement la signature
    comme valeur (sans enveloppe). _entry() gère les deux formats.

    ESTAMPILLE DE COMPTE : la clé réservée "__meta__" (jamais un chemin — les
    chemins locaux commencent tous par « / ») mémorise l'adresse du compte
    Proton pour lequel ce cache a été bâti. Un cache SANS estampille (anciens
    caches) est valide tel quel et se fait estampiller à la prochaine
    sauvegarde — aucun ré-amorçage requis. Voir le garde-fou de changement de
    compte dans main().

    Le cache n'est JAMAIS une source de vérité — juste un raccourci.

    OÙ IL VIT : dans la base de synchro du fichier de mappings (table
    `local_folders`, voir local_cache.py), depuis que le moteur y a versé
    l'ancien fichier JSON. Avec `db_path`, le constructeur verse le fichier
    dans la base au premier passage (`migrate=True`, sous le verrou du moteur
    seulement) puis lit la base. Le travail se fait en mémoire, comme avant ;
    save() n'écrit que les entrées qui ont changé depuis la dernière lecture
    ou écriture, dans une transaction. Sans `db_path`, le fichier JSON seul
    (outils et tests qui lisent un fichier donné).
    """

    def __init__(self, path, db_path=None, migrate=False):
        self.path = path
        self.db_path = db_path
        self.data = {}
        self.dirty = False
        self._last_save = 0.0   # horodatage de la dernière écriture disque
        self._stored = {}       # {clé: texte} tel que la base le contient
        self._backend = "json"
        self._save_failed = False   # une écriture dans la base a échoué (dit une fois)
        if db_path is None:
            self._load()
        else:
            self._open_database(migrate)

    def _load(self):
        if not os.path.exists(self.path):
            return
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                self.data = json.load(f)
        except (json.JSONDecodeError, OSError) as e:
            print(_("⚠  Cache corrupted or unreadable ({e}) — starting fresh.").format(e=e))
            self.data = {}

    # ── La base ──────────────────────────────────────────────────────────

    def _open_database(self, migrate):
        import local_cache
        import syncdb
        try:
            with syncdb.SyncDB(self.db_path) as db:
                mark = db.local_migrated()
                if mark is None and migrate:
                    self._migrate(db)
                    mark = db.local_migrated()
                if mark is None:
                    self._load()            # pas encore versé : le fichier
                    return
                self._backend = "db"
                self._stored = dict(db.local_entries())
                meta = db.local_meta()
                if meta is not None:
                    self._stored[self.META_KEY] = meta
                self.data = {}
                for key, text in self._stored.items():
                    try:
                        self.data[key] = json.loads(text)
                    except ValueError:
                        continue
                if migrate:
                    self._tidy_files(mark, local_cache)
        except Exception as e:
            # La base est inutilisable. Le fichier, s'il est encore là, n'a
            # pas été versé : on s'en sert. Sinon, un cache vide en mémoire,
            # jamais écrit : le passage revérifie tout, il n'écrase rien.
            self._backend = "json" if os.path.exists(self.path) else "none"
            print("⚠ [cache] " + _("The sync database cannot be used for the "
                  "cache ({e}): this pass goes on without it.").format(e=e))
            if self._backend == "json":
                self._load()
            else:
                self.data = {}

    def _migrate(self, db):
        """Verse le fichier JSON dans la base, en une transaction vérifiée.
        Sans fichier : un cache vide dans la base. Un échec n'arrête rien :
        rien n'est gardé, et le passage continue avec le fichier."""
        import local_cache
        if not os.path.exists(self.path):
            db.local_replace_all({}, None, json.dumps(
                {"at": time.time(), "entries": 0}))
            return
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise ValueError(_("the file does not hold a cache"))
            entries = {k: local_cache.dumps(v) for k, v in data.items()
                       if k != self.META_KEY}
            meta = data.get(self.META_KEY)
            meta = None if meta is None else local_cache.dumps(meta)
            # Relecture complète AVANT de garder quoi que ce soit : chaque
            # entrée relue doit redonner exactement celle du fichier.
            for key, text in entries.items():
                if json.loads(text) != data[key]:
                    raise ValueError(key)
            db.local_replace_all(entries, meta, json.dumps(
                {"at": time.time(), "entries": len(entries)}))
        except Exception as e:
            print("⚠ [cache] " + _("The cache file could not be moved into the "
                  "sync database ({e}): nothing changed, this pass uses the "
                  "file; it will be tried again.").format(e=e))
            return
        print("ℹ [cache] " + _("Cache moved into the sync database: {n} "
              "folder(s).").format(n=len(entries)))

    def _tidy_files(self, mark, local_cache):
        """Après le versement : le fichier JSON est mis de côté (jamais relu),
        puis effacé BACKUP_DAYS jours après le versement."""
        backup = self.path + local_cache.BACKUP_SUFFIX
        try:
            if os.path.exists(self.path):
                os.replace(self.path, backup)
        except OSError:
            pass
        try:
            when = float(json.loads(mark).get("at"))
        except (ValueError, TypeError, AttributeError):
            return
        if (os.path.exists(backup)
                and time.time() - when > local_cache.BACKUP_DAYS * 86400):
            try:
                os.remove(backup)
                print("ℹ [cache] " + _("The cache file kept since its move into "
                      "the sync database was deleted ({d} days).").format(
                          d=local_cache.BACKUP_DAYS))
            except OSError:
                pass

    def save(self):
        """Écrit le cache. Renvoie False quand l'écriture dans la base a
        échoué (voir _save_database_guarded), True sinon — y compris quand il
        n'y avait rien à écrire."""
        if not self.dirty:
            return True
        if self._backend == "none":
            self.dirty = False
            return True
        if self._backend == "db":
            return self._save_database_guarded()
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, self.path)
        self.dirty = False
        self._last_save = time.monotonic()
        return True

    def _save_database_guarded(self):
        """L'écriture dans la base, sans jamais arrêter le passage.

        La base est partagée avec l'éditeur et la relève : si un autre
        programme la tient en écriture au-delà du délai d'attente, SQLite lève
        « database is locked ». Ce n'est pas une raison d'arrêter une
        sauvegarde en cours : rien n'est perdu, tout est encore en mémoire. On
        le dit une fois, le cache reste « à écrire », et la prochaine écriture
        (maybe_save au fil du passage, save après chaque mapping) réessaie. Le
        retour à la normale est dit une fois aussi. Si la dernière écriture du
        passage échoue encore, le prochain passage revérifie ce qui n'a pas
        été noté : il ne manque que le raccourci, jamais un fichier."""
        try:
            self._save_database()
        except Exception as e:
            # Pas de nouvel essai avant le délai habituel de maybe_save.
            self._last_save = time.monotonic()
            if not self._save_failed:
                self._save_failed = True
                print("⚠ [cache] " + _("The cache could not be written to the "
                      "sync database ({e}): the pass goes on, and the cache "
                      "will be written at the next save.").format(e=e),
                      flush=True)
            return False
        if self._save_failed:
            self._save_failed = False
            print("ℹ [cache] " + _("The cache was written to the sync "
                  "database."), flush=True)
        return True

    def _save_database(self):
        """N'écrit que ce qui a changé depuis la dernière lecture ou écriture :
        une entrée que l'éditeur a changée entre-temps, et que ce passage n'a
        pas touchée, garde la valeur de l'éditeur."""
        import local_cache
        import syncdb
        texts = {k: local_cache.dumps(v) for k, v in self.data.items()}
        upserts = {k: t for k, t in texts.items()
                   if k != self.META_KEY and self._stored.get(k) != t}
        deletes = [k for k in self._stored
                   if k != self.META_KEY and k not in texts]
        meta = texts.get(self.META_KEY)
        meta_changed = meta != self._stored.get(self.META_KEY)
        if upserts or deletes or meta_changed:
            with syncdb.SyncDB(self.db_path) as db:
                db.local_apply(upserts, deletes,
                               meta=meta if meta_changed else None,
                               drop_meta=meta_changed and meta is None)
        self._stored = texts
        self.dirty = False
        self._last_save = time.monotonic()

    def export_json(self):
        """Retour arrière : réécrit le fichier JSON depuis la base et retire la
        marque de versement. Une version antérieure retrouve ainsi un cache à
        jour ; celle-ci reversera le fichier à son prochain passage. Renvoie
        le nombre d'entrées écrites."""
        import syncdb
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, self.path)
        with syncdb.SyncDB(self.db_path) as db:
            db.local_replace_all({}, None, None)
        return sum(1 for k in self.data if k != self.META_KEY)

    def maybe_save(self, min_interval=10.0):
        """Écrit le cache sur disque SI au moins `min_interval` secondes se sont
        écoulées depuis la dernière écriture (et si le cache a changé). Appelée au
        fil d'un long parcours pour que la progression survive à une interruption
        (SIGTERM d'un `systemctl stop`, reboot, collision de verrou) : sans elle,
        les entrées delete_synced écrites par sous-dossier restent en MÉMOIRE et
        sont perdues si le processus est tué avant la fin du mapping. Le coût d'une
        interruption passe ainsi de « tout le mapping » à « ~min_interval s »."""
        if self.dirty and (time.monotonic() - self._last_save) >= min_interval:
            self.save()

    @staticmethod
    def _entry(raw):
        """Normalise une valeur de cache (ancien ou nouveau format) en
        (signature, delete_synced). Ancien format = la signature directement."""
        if isinstance(raw, dict) and "sig" in raw:
            return raw.get("sig"), bool(raw.get("delete_synced", False))
        # Ancien format : la valeur EST la signature ; jamais réconcilié pour delete.
        return raw, False

    def file_baseline(self, local_dir, remote_folder, excl_fp):
        """Ce qu'on savait de chaque fichier direct de ce dossier au DERNIER
        PASSAGE RÉUSSI : {nom: (taille, date)}. None si l'on n'en sait rien de
        fiable.

        C'est la preuve la moins chère qu'un fichier n'a pas bougé : s'il a
        encore la taille ET la date qu'il avait quand le dossier a été
        synchronisé sans échec, il est sur Drive tel quel et il n'y a rien à
        lire. Ces valeurs sont déjà dans l'empreinte du dossier — le format du
        cache ne change pas.

        La note n'est crue que si elle décrit LA MÊME situation qu'aujourd'hui :

          - même dossier distant. Si la destination du mapping a changé, la
            note parle d'un autre endroit de Drive : elle ne dit rien des
            fichiers qui se trouvent à la nouvelle destination.

          - mêmes exclusions. L'empreinte recense TOUS les fichiers directs, y
            compris ceux qui étaient exclus à ce moment-là. Un fichier modifié
            pendant son exclusion porterait donc, dans la note, sa nouvelle
            date — alors qu'il n'a jamais été envoyé. Le jour où l'exclusion
            est retirée, il paraîtrait inchangé. Quand les exclusions ont
            changé, on ne se fie pas à la note : le contenu tranchera.

        Une entrée à l'ancien format (la signature sans enveloppe) est traitée
        comme sans note : elle date d'avant ces garanties. Elle sera réécrite
        au format courant dès que le dossier aura été synchronisé."""
        raw = self.data.get(local_dir)
        if not isinstance(raw, dict) or not isinstance(raw.get("sig"), dict):
            return None
        sig = raw["sig"]
        if sig.get("remote_folder") != remote_folder or sig.get("excl") != excl_fp:
            return None
        files = sig.get("files")
        if not isinstance(files, list):
            return None
        baseline = {}
        for item in files:
            try:
                name, size, mtime = item[0], int(item[1]), float(item[2])
            except (TypeError, ValueError, IndexError):
                continue        # ligne illisible : ce fichier-là n'a pas de note
            if isinstance(name, str) and name:
                baseline[name] = (size, mtime)
        return baseline

    def synced_to(self, local_dir, remote_folder):
        """True si ce dossier a déjà été synchronisé avec succès VERS CE dossier
        distant. Une entrée de cache n'est écrite qu'après un passage où le
        dossier distant a été listé : il existait donc à ce moment-là. C'est une
        présomption, pas une preuve — on peut l'avoir supprimé depuis sur Drive —
        et l'appelant doit garder un filet (cf. sync_folder)."""
        sig, _ds = self._entry(self.data.get(local_dir))
        return isinstance(sig, dict) and sig.get("remote_folder") == remote_folder

    def is_fresh(self, local_dir, current_signature):
        """True si l'empreinte locale correspond à celle en cache (côté upload)."""
        cached_sig, _ds = self._entry(self.data.get(local_dir))
        return cached_sig == current_signature

    def is_delete_synced(self, local_dir, current_signature):
        """True si l'empreinte correspond ET que le distant a déjà été réconcilié
        (orphelins supprimés) pour cet état. Permet de sauter le dossier en mode
        --delete sans risquer de manquer un orphelin."""
        cached_sig, dsync = self._entry(self.data.get(local_dir))
        return cached_sig == current_signature and dsync

    def cached_excl(self, local_dir):
        """Empreinte d'exclusions actuellement stockée pour ce dossier (ou None).
        Sert au mode TEMPS RÉEL (Option A) : en réutilisant cette empreinte au lieu
        de l'empreinte courante, un simple changement d'exclusions ne périme PAS
        delete_synced sur le chemin temps réel (qui doit rester instantané). La
        réconciliation des orphelins nouvellement exclus reste portée par les
        passages COMPLETS planifiés, qui utilisent l'empreinte courante et voient
        donc la différence."""
        cached_sig, _ds = self._entry(self.data.get(local_dir))
        if isinstance(cached_sig, dict):
            return cached_sig.get("excl")
        return None

    def subtree_complete(self, local_dir):
        """True si ce dossier ET TOUTE SA DESCENDANCE ont été analysés jusqu'au
        bout par un passage complet (planifié/manuel), sans interruption. C'est le
        signal « prêt pour le temps réel » : un dossier marqué complet est
        entièrement fiable, on peut y synchroniser un changement ciblé sans risquer
        de déclencher l'analyse d'un gros sous-arbre encore inconnu.

        Distinct de « a une entrée de cache » : un dossier peut avoir une empreinte
        (vu au moins une fois) tout en ayant des sous-dossiers jamais analysés
        (consolidation partielle héritée, ou interrompue) — auquel cas il n'est PAS
        complet. C'est cette distinction qui empêche le temps réel de repartir dans
        un long parcours sur une racine « tiède ».

        Rétrocompatible : une entrée sans le champ (ancien format, ou dossier
        jamais consolidé) est lue comme NON complète -> le temps réel diffère à la
        planification tant qu'un passage complet n'a pas marqué l'arbre. C'est le
        comportement voulu (le cache hérité est traité comme non fiable jusqu'à une
        reconsolidation complète)."""
        raw = self.data.get(local_dir)
        return bool(isinstance(raw, dict) and raw.get("subtree_complete", False))

    def purge_subtree(self, local_dir):
        """Retire du cache TOUTES les entrées dont le chemin est `local_dir` ou
        situé dessous (récursif). Utilisé par la réinitialisation d'un mapping :
        le sous-arbre redevient « inconnu » -> l'État repasse en ⏳ et TOUT type de
        passage (normal, planifié, temps réel) le retraite entièrement — l'état est
        donc cohérent par construction et auto-cicatrisant (aucune entrée « complète »
        périmée ne subsiste pour égarer un passage). Écriture IMMÉDIATE (pas de
        maybe_save throttlé) : l'état ⏳ doit être persistant dès le départ, même si
        le passage suivant est interrompu très tôt. Retourne le nombre d'entrées
        retirées."""
        base = os.path.normpath(local_dir)
        prefix = base.rstrip("/") + "/"
        removed = 0
        for k in list(self.data.keys()):
            nk = os.path.normpath(k)
            if nk == base or (nk + "/").startswith(prefix):
                del self.data[k]
                removed += 1
        if self.clear_sha1_verified(base):
            self.dirty = True
        if self.clear_dest_missing(base):
            self.dirty = True
        if removed or self.dirty:
            self.dirty = True
            self.save()
        return removed

    META_KEY = "__meta__"

    def account(self):
        """Adresse du compte pour lequel ce cache a été bâti (None si
        cache jamais estampillé — anciens caches, ou compte inconnu)."""
        m = self.data.get(self.META_KEY)
        return m.get("account") if isinstance(m, dict) else None

    # ── Vérification SHA1 par mapping ────────────────────────────────────
    # Rangée dans __meta__, pas dans l'entrée du dossier : update() reconstruit
    # l'entrée d'un dossier avec ses seuls champs, une donnée de plus y serait
    # perdue au premier passage. __meta__ n'est jamais touchée par update() ;
    # elle est vidée au changement de compte (cache jeté), et purge_subtree()
    # retire la date du mapping réinitialisé.
    #
    # Sens : « le contenu de ce mapping a été comparé par SHA1 avec un moteur
    # corrigé (taille égale) ». Ne sert qu'à l'affichage (✅✅) — aucune
    # décision d'envoi n'en dépend.

    def _meta(self, create=False):
        m = self.data.get(self.META_KEY)
        if not isinstance(m, dict):
            if not create:
                return {}
            m = {}
            self.data[self.META_KEY] = m
        return m

    def sha1_verified(self):
        """{source normalisée: horodatage} des mappings vérifiés."""
        v = self._meta().get("sha1_verified")
        return dict(v) if isinstance(v, dict) else {}

    def mark_sha1_verified(self, source, when):
        m = self._meta(create=True)
        v = m.get("sha1_verified")
        if not isinstance(v, dict):
            v = {}
            m["sha1_verified"] = v
        key = os.path.normpath(source)
        if v.get(key) != when:
            v[key] = when
            self.dirty = True

    def clear_sha1_verified(self, source):
        """Retire la date d'un mapping. True si quelque chose a changé."""
        v = self._meta().get("sha1_verified")
        key = os.path.normpath(source)
        if isinstance(v, dict) and key in v:
            del v[key]
            return True
        return False

    # ── Destination disparue (♻) d'un mapping à sens unique ──────────────
    # Rangée dans __meta__ comme la vérification SHA1. La marque retient le
    # dossier Proton concerné et ne vaut que pour lui : changer la destination
    # du mapping la rend caduque d'elle-même, et purge_subtree() (♻
    # Réinitialiser) l'efface. Le moteur seul l'écrit ; l'éditeur la lit.

    def dest_missing(self, source, remote_folder):
        """La marque du mapping (dict : remote, missing, now_at) si elle vise
        `remote_folder`, sinon None."""
        v = self._meta().get("dest_missing")
        entry = v.get(os.path.normpath(source)) if isinstance(v, dict) else None
        if isinstance(entry, dict) and entry.get("remote") == remote_folder:
            return dict(entry)
        return None

    def set_dest_missing(self, source, remote_folder, missing, now_at=None):
        m = self._meta(create=True)
        v = m.get("dest_missing")
        if not isinstance(v, dict):
            v = {}
            m["dest_missing"] = v
        entry = {"remote": remote_folder, "missing": missing}
        if now_at:
            entry["now_at"] = now_at
        key = os.path.normpath(source)
        if v.get(key) != entry:
            v[key] = entry
            self.dirty = True

    def clear_dest_missing(self, source):
        """Retire la marque d'un mapping. True si quelque chose a changé."""
        v = self._meta().get("dest_missing")
        key = os.path.normpath(source)
        if isinstance(v, dict) and key in v:
            del v[key]
            return True
        return False

    def knew_destination(self, source, remote_folder):
        """True si la racine du mapping est au cache pour CE dossier Proton :
        un passage l'y a déjà synchronisée, il existait donc."""
        for key in (source, os.path.normpath(source)):
            sig, _dsync = self._entry(self.data.get(key))
            if isinstance(sig, dict) and sig.get("remote_folder") == remote_folder:
                return True
        return False

    def has_entries_under(self, local_dir):
        """True si le cache connaît `local_dir` ou un dossier situé dessous."""
        base = os.path.normpath(local_dir)
        prefix = base.rstrip("/") + "/"
        for k in self.data:
            if k == self.META_KEY:
                continue
            nk = os.path.normpath(k)
            if nk == base or (nk + "/").startswith(prefix):
                return True
        return False

    # Valeur du drapeau « journaux lus ». Un ENTIER, pas un booléen : un essai
    # en production a écrit True avec une lecture limitée aux mappings du
    # passage (défaut corrigé) ; la valeur 2 fait relire une fois ces caches-là.
    SHA1_LOGS_READ = 2

    def sha1_logs_read(self):
        return self._meta().get("sha1_logs_read") == self.SHA1_LOGS_READ

    def set_sha1_logs_read(self):
        m = self._meta(create=True)
        if m.get("sha1_logs_read") != self.SHA1_LOGS_READ:
            m["sha1_logs_read"] = self.SHA1_LOGS_READ
            self.dirty = True

    def set_account(self, email):
        """Estampille le cache avec l'adresse du compte connecté."""
        if not email:
            return
        m = self.data.get(self.META_KEY)
        if not isinstance(m, dict):
            m = {}
            self.data[self.META_KEY] = m
        if m.get("account") != email:
            m["account"] = email
            self.dirty = True

    def update(self, local_dir, signature, delete_synced=None, subtree_complete=None):
        """Met à jour l'entrée. Si delete_synced est None, on conserve la valeur
        existante (utile pour un passage sans --delete qui ne doit pas prétendre
        avoir réconcilié les suppressions). Si True/False, on l'impose.
        subtree_complete suit la même logique (None = conserver l'existant si
        l'empreinte n'a pas changé, sinon repartir de False)."""
        cached_sig, existing_dsync = self._entry(self.data.get(local_dir))
        raw = self.data.get(local_dir)
        existing_complete = bool(isinstance(raw, dict)
                                 and raw.get("subtree_complete", False))
        if delete_synced is None:
            # Conserver l'état de réconciliation seulement si l'empreinte est la
            # même ; si l'empreinte a changé, on repart de False (non réconcilié).
            new_dsync = existing_dsync if cached_sig == signature else False
        else:
            new_dsync = delete_synced
        if subtree_complete is None:
            new_complete = existing_complete if cached_sig == signature else False
        else:
            new_complete = subtree_complete
        new_val = {"sig": signature, "delete_synced": new_dsync,
                   "subtree_complete": new_complete}
        if self.data.get(local_dir) != new_val:
            self.data[local_dir] = new_val
            self.dirty = True

    def invalidate(self, local_dir):
        if local_dir in self.data:
            del self.data[local_dir]
            self.dirty = True

    def ask_listing(self, local_dir):
        """Faire relire ce dossier sur Proton au prochain passage, SANS retirer
        sa marque de complétude.

        Sert quand le flux d'événements a vu ce dossier changer sur Proton par
        autre chose que le moteur. Il faut alors que le passage le liste au
        lieu de le sauter, et qu'il compare le contenu des fichiers au lieu de
        se fier à la note du dernier passage (un fichier modifié là-bas a
        gardé ici sa taille et sa date). L'empreinte est donc réduite à ce
        qui ne dépend pas du contenu : elle ne peut plus égaler celle du
        dossier, et ne porte plus de note par fichier ; `delete_synced` tombe,
        pour que les suppressions soient réconciliées.

        `invalidate` ne convenait PAS : en effaçant toute l'entrée, elle
        retirait aussi `subtree_complete`. Quand le dossier changé était la
        RACINE du mapping, le passage du temps réel se refusait ensuite
        lui-même (« ce mapping n'a jamais été entièrement analysé ») et le
        mapping restait figé jusqu'à un passage complet (constaté en
        production : un fichier déposé par le site à la racine). La complétude
        dit que l'arbre LOCAL a été parcouru en entier ; un changement fait
        sur Proton n'y change rien."""
        raw = self.data.get(local_dir)
        if not isinstance(raw, dict) or "sig" not in raw:
            # Aucune entrée, ou ancien format sans marque de complétude :
            # l'effacer suffit, le dossier sera listé.
            self.invalidate(local_dir)
            return
        sig = raw.get("sig")
        kept = {"relist": True}
        if isinstance(sig, dict):
            for key in ("remote_folder", "excl"):
                if key in sig:
                    kept[key] = sig[key]
        if sig != kept or raw.get("delete_synced"):
            raw["sig"] = kept
            raw["delete_synced"] = False
            self.dirty = True

    def mark_incomplete(self, local_dir):
        """Retire la SEULE marque de complétude, sans toucher au reste.

        Sert quand un dossier n'a pas pu être lu : on ne peut plus affirmer que
        son sous-arbre a été vérifié, mais on n'a rien appris contre son
        empreinte ni contre sa réconciliation de suppressions — les écraser
        provoquerait une réconciliation distante complète au passage suivant,
        pour un simple échec de lecture.

        Passer par `update(..., signature=None)` ne convenait PAS : cette
        méthode ÉCRIT la signature reçue et, la voyant changer, remet aussi
        `delete_synced` à False. D'où cette méthode dédiée, qui ne modifie
        qu'un champ. Sans entrée existante, il n'y a rien à retirer : l'absence
        vaut déjà « non complet »."""
        raw = self.data.get(local_dir)
        if isinstance(raw, dict) and raw.get("subtree_complete"):
            raw["subtree_complete"] = False
            self.dirty = True


class Exclusions:
    """Décide si un fichier ou dossier doit être exclu de la synchro.

    Deux mécanismes combinés :
      - names  : liste de noms EXACTS (ex. ".caltrash", "trash", ".Trash-1000").
                 Comparaison insensible à la casse.
      - patterns : liste de motifs glob façon shell (ex. "*trash*", "*.tmp",
                 ".Trash-*"). Comparaison insensible à la casse via fnmatch.

    L'exclusion s'applique au NOM de l'entrée (pas au chemin complet), donc
    "trash" exclut tout dossier/fichier nommé exactement "trash", où qu'il soit.
    Un dossier exclu n'est pas visité du tout (son contenu est ignoré).

    Les exclusions globales (valant pour tous les mappings) et les exclusions
    propres à un mapping sont fusionnées : une entrée est exclue si elle
    correspond à l'une OU l'autre.
    """

    def __init__(self, names=None, patterns=None):
        # On normalise en minuscules pour une comparaison insensible à la casse.
        self.names = set(n.lower() for n in (names or []))
        self.patterns = [p.lower() for p in (patterns or [])]

    def merged_with(self, other):
        """Retourne une nouvelle Exclusions combinant self (global) + other (mapping)."""
        if other is None:
            return self
        combined_names = self.names | other.names
        combined_patterns = self.patterns + other.patterns
        e = Exclusions()
        e.names = combined_names
        e.patterns = combined_patterns
        return e

    def is_excluded(self, name):
        """True si 'name' (nom d'un fichier ou dossier) doit être exclu."""
        low = name.lower()
        if low.startswith(BUILTIN_EXCLUDED_PREFIX):
            return True
        if low in self.names:
            return True
        for pat in self.patterns:
            if fnmatch.fnmatch(low, pat):
                return True
        return False

    def fingerprint(self):
        """Empreinte stable et compacte du jeu d'exclusions effectif (noms +
        motifs). Injectée dans la signature de cache pour qu'un CHANGEMENT
        d'exclusions périme la réconciliation : un fichier nouvellement exclu mais
        déjà présent sur Proton sera alors re-détecté comme orphelin au prochain
        passage --delete (sinon le dossier parent, inchangé localement, resterait
        sauté par le cache et l'orphelin ne serait jamais nettoyé)."""
        payload = "\n".join(sorted(self.names)) + "\u0000" + "\n".join(sorted(self.patterns))
        return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:12]

    def __bool__(self):
        return bool(self.names or self.patterns)


BUILTIN_EXCLUDED_PREFIX = ".proton-sync-"


def _name_excluded(exclusions, name):
    """is_excluded, but the built-in rule also holds when there is no Exclusions
    object or it is empty (an empty Exclusions is falsy)."""
    if exclusions is None:
        return name.lower().startswith(BUILTIN_EXCLUDED_PREFIX)
    return exclusions.is_excluded(name)


def load_config(path):
    """Charge le fichier de config et retourne (mappings, global_exclusions).

    Accepte DEUX formats, pour rétrocompatibilité :

    1. Ancien format — une simple liste de mappings :
       [ {type, source, dest_parent}, ... ]

    2. Nouveau format — un objet avec exclusions globales optionnelles :
       {
         "exclusions": { "names": [...], "patterns": [...] },
         "mappings": [ {type, source, dest_parent, exclusions: {...}}, ... ]
       }

    Dans le nouveau format, chaque mapping peut avoir sa propre clé "exclusions"
    (noms + motifs) qui s'ajoute aux exclusions globales pour ce mapping.
    """
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)

    if isinstance(data, list):
        # Ancien format : liste simple, aucune exclusion globale.
        return data, Exclusions()

    if isinstance(data, dict):
        mappings = data.get("mappings", [])
        ex = data.get("exclusions", {}) or {}
        global_ex = Exclusions(ex.get("names"), ex.get("patterns"))
        return mappings, global_ex

    raise ValueError("Format de config non reconnu (ni liste, ni objet).")


def load_sync_mappings(path):
    """Mappings deux sens : la clé "sync_mappings" du fichier de mappings.

    "mappings" reste à sens unique, inchangé. Ancien format (liste), clé
    absente ou valeur qui n'est pas une liste : aucun mapping deux sens."""
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, dict):
        found = data.get("sync_mappings", [])
        if isinstance(found, list):
            return found
    return []


def mapping_exclusions(mapping, global_ex):
    """Retourne les exclusions effectives pour un mapping : global + propres au mapping."""
    ex = mapping.get("exclusions") or {}
    local_ex = Exclusions(ex.get("names"), ex.get("patterns"))
    return global_ex.merged_with(local_ex)



def _local_signature(local_dir, remote_folder, excl_fp=None):
    """Empreinte rapide d'un dossier local : mtime du dossier + (nom,taille,mtime)
    de chaque fichier direct (non-récursif). Les sous-dossiers ont chacun leur
    propre entrée de cache, donc on ne les inclut pas ici.

    `excl_fp` = empreinte du jeu d'exclusions effectif (Exclusions.fingerprint()).
    L'inclure dans la signature fait qu'un changement d'exclusions périme le cache
    de ce dossier → il sera re-listé et re-réconcilié (côté suppressions) au
    prochain passage, ce qui permet de nettoyer les orphelins nouvellement exclus
    déjà présents sur Proton."""
    try:
        dir_mtime = os.path.getmtime(local_dir)
    except OSError:
        return None
    files = []
    try:
        for entry in os.scandir(local_dir):
            # Fichiers RÉGULIERS seulement, exactement comme la boucle d'envoi de
            # sync_folder : un lien symbolique n'y est jamais envoyé (le CLI
            # refuse tout ce qui n'est ni fichier ni dossier, sans suivre les
            # liens), il n'a donc rien à faire dans l'empreinte. Un tube, un
            # socket, un lien cassé ou vers un dossier sont écartés de même. Les
            # deux vues du dossier restent alignées : c'est ce qui garantit
            # qu'un changement vu par l'une l'est aussi par l'autre.
            if entry.is_file() and not entry.is_symlink():
                try:
                    st = entry.stat()
                    files.append([entry.name, st.st_size, st.st_mtime])
                except OSError:
                    return None  # erreur de lecture -> empreinte invalide
    except OSError:
        return None
    files.sort()
    return {
        "dir_mtime": dir_mtime,
        "files": files,
        "remote_folder": remote_folder,
        "excl": excl_fp,
    }

# --- Noms de champs réels confirmés sur la vraie sortie 'filesystem list -j' ---
# totalStorageSize = taille CHIFFRÉE stockée (overhead de chiffrement, ne correspond
# jamais exactement à la taille locale) -> ne pas utiliser pour comparer.
# activeRevision.value.claimedSize = vraie taille du fichier original -> à utiliser.
# activeRevision.value.claimedDigests.sha1 = hash du contenu original -> comparé
#   au SHA1 local quand la taille ne suffit pas à conclure (cf. upload_decision).
# activeRevision.value.claimedModificationTime = date de modification que le
#   fichier avait SUR LE DISQUE au moment de l'envoi, tronquée à la milliseconde.
#   Mesuré en production : 18:49:50,850506 en local, « …T22:49:50.850Z » sur
#   Drive. C'est une chaîne ISO-8601 en temps universel.
# modificationTime (premier niveau) = horloge du SERVEUR à la réception. Elle ne
#   dit rien du fichier : ne jamais s'en servir pour décider d'un envoi.
REMOTE_NAME_KEYS = ("name",)

# Écart toléré entre la date locale et la date déclarée sur Drive (secondes).
# L'écart réel mesuré est d'un millième de seconde (troncature). Deux secondes
# couvrent un client qui aurait arrondi à la seconde, ou un système de fichiers
# à granularité grossière, sans ouvrir la porte à une vraie modification.
_MTIME_TOLERANCE_SECONDS = 2.0


def _remote_mtime_seconds(value):
    """Convertit la date déclarée sur Drive en secondes POSIX, ou None si elle
    est absente ou illisible. None veut dire « pas de date à comparer » — jamais
    « date égale »."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        # Le CLI n'émet pas de nombre ici ; accepté par prudence. Au-delà de
        # 1e11, ce sont des millisecondes (1e11 s nous mènerait en l'an 5138).
        number = float(value)
        if number != number or number in (float("inf"), float("-inf")):
            return None
        return number / 1000.0 if abs(number) >= 1e11 else number
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text[-1] in "Zz":
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.timezone.utc)
    return parsed.timestamp()


def _extract_remote_meta(item):
    """Extrait (size, mtime, sha1) du fichier ORIGINAL, tels que le client les a
    déclarés à l'envoi. `mtime` est en secondes POSIX, ou None.

    La taille se rabat sur le champ de premier niveau si activeRevision est
    absent (ancienne version du CLI, structure différente). La date, elle, ne
    se rabat sur rien : le seul autre champ disponible est l'horloge du
    serveur, qui n'a aucun rapport avec le fichier."""
    size = item.get("totalStorageSize")
    mtime = None
    sha1 = None
    active_rev = _unwrap(item.get("activeRevision"))
    if isinstance(active_rev, dict):
        if active_rev.get("claimedSize") is not None:
            size = active_rev.get("claimedSize")
        mtime = _remote_mtime_seconds(active_rev.get("claimedModificationTime"))
        digests = active_rev.get("claimedDigests")
        if isinstance(digests, dict):
            sha1 = digests.get("sha1") or None
    return size, mtime, sha1


def cli_path():
    """Chemin du binaire CLI Proton, résolu À CHAQUE USAGE — jamais mémorisé.

    1.9.2 — ce chemin était une constante de module, calculée à l'import. Pour le
    moteur lancé en PROGRAMME c'était sans conséquence : un processus neuf à
    chaque passage relit tout. Mais le GUI importe ce fichier comme une
    BIBLIOTHÈQUE et l'appelle dans son propre processus — la valeur y restait
    donc celle du démarrage du GUI. Changer le chemin dans la fenêtre
    Configuration n'était alors pris en compte qu'au redémarrage du GUI, et ce
    dans les DEUX SENS : ni la panne ni la réparation n'étaient vues.

    Constaté le 2 octobre 2026 : chemin rendu invalide -> témoin resté vert ;
    chemin corrigé -> témoin resté rouge ; les deux fois juste après un
    redémarrage. C'est aussi ce qui faisait annoncer « révisions non
    disponibles » sur la foi d'une version lue à l'ancien chemin.

    Résoudre à l'usage coûte une lecture de settings.json par appel —
    négligeable devant l'aller-retour réseau que fait chaque commande du CLI.
    Mettre ce résultat en cache recréerait exactement le défaut corrigé ici.
    """
    if _HAS_CONFIG:
        return appconfig.resolve_proton_cli()
    if _apppaths is not None:
        return _apppaths.resolve_cli(os.path.dirname(os.path.abspath(__file__)), None)
    return os.environ.get(
        "PROTON_DRIVE_CLI",
        os.path.expanduser("~/Logiciels/Proton-drive/proton-drive"),
    )


def run_cli(args, json_output=False, cwd=None):
    cmd = [cli_path()] + list(args)
    if json_output:
        cmd.append("-j")
    return subprocess.run(cmd, capture_output=True, text=True, cwd=cwd)


# ─────────────────────────────────────────────────────────────────────────
#  Disjoncteur d'envoi
# ─────────────────────────────────────────────────────────────────────────
# Observé en production : le CLI peut rester bloqué INDÉFINIMENT en fin
# d'envoi. Il téléverse par blocs de 4 Mio sur un pool de connexions ; si l'une
# d'elles est purgée par un équipement intermédiaire pendant le silence de fin
# de transfert, la réponse n'arrive jamais, le CLI dort dans epoll_wait et
# AUCUN temporisateur TCP n'est armé — rien ne le réveillera. Constaté : plus
# de 4 h d'attente, verrou du moteur tenu pendant tout ce temps, toute la
# synchronisation à l'arrêt derrière, et intervention manuelle obligatoire.
#
# Ce qu'on surveille : `rchar` dans /proc/<pid>/io, c'est-à-dire les octets lus
# par APPEL SYSTÈME. Deux compteurs ont été écartés après mesure :
#   - `read_bytes` (lectures disque réelles) : le noyau sert le fichier depuis
#     le cache de pages, si bien qu'il reste FIGÉ plusieurs minutes en plein
#     transfert sain. Un disjoncteur basé dessus tuerait des envois valides.
#   - la sortie du CLI : il supprime toute progression dès que sa sortie n'est
#     pas un terminal (obstacle déjà établi, cf. CONTEXTE.md) — rien à lire.
#
# Ce qui NE distingue PAS les deux états : le débit instantané. En phase finale
# saine, `rchar` avance encore de quelques kilo-octets par minute — soit le même
# ordre de grandeur que pendant le blocage. Seule la DURÉE tranche : 1 min 30
# mesurée en fin d'envoi sain, contre plusieurs heures en blocage.
_STALL_POLL_SECONDS = 30          # rythme d'échantillonnage de /proc/<pid>/io
_STALL_MIN_PROGRESS = 1024 * 1024  # progression minimale (octets) sur la fenêtre


def _stall_state_path():
    return os.path.join(os.path.dirname(FAILURES_LOG), "upload-stalls.json")


def _stall_read():
    try:
        with open(_stall_state_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _stall_write(data):
    """Best-effort : ce compteur ne doit JAMAIS interrompre une sauvegarde."""
    try:
        path = _stall_state_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, path)
    except OSError:
        pass


def _stall_record(remote_parent):
    """Mémorise une coupure de plus sur cette destination. Le moteur étant un
    processus NEUF à chaque passage, ce compteur ne peut vivre que sur disque."""
    data = _stall_read()
    data[remote_parent] = int(data.get(remote_parent, 0)) + 1
    _stall_write(data)


def _stall_reset(remote_parent):
    data = _stall_read()
    if data.pop(remote_parent, None) is not None:
        _stall_write(data)


def _stall_giving_up(remote_parent, max_kills):
    """True s'il faut sauter cette destination pour CE passage.

    Sémantique retenue : `max_kills` borne les tentatives CONSÉCUTIVES, il
    n'abandonne jamais définitivement. Au-delà de la limite on saute un passage
    et on remet le compteur à zéro — la destination repart donc au passage
    suivant. C'est volontaire : un abandon définitif signifierait qu'un dossier
    cesse silencieusement d'être sauvegardé, ce qui est pire que le gaspillage
    qu'on cherche à borner. 0 = illimité (défaut) : jamais de saut.
    """
    if not max_kills:
        return False
    return int(_stall_read().get(remote_parent, 0)) >= max_kills


def _proc_rchar(pid):
    """Octets lus par appel système depuis le démarrage du processus, ou None si
    l'information n'est pas lisible (processus disparu, /proc indisponible)."""
    try:
        with open(f"/proc/{pid}/io", "r") as f:
            for line in f:
                if line.startswith("rchar:"):
                    return int(line.split(":", 1)[1].strip())
    except (OSError, ValueError):
        return None
    return None


def _stall_settings():
    """(minutes_avant_coupure, coupures_max) depuis les réglages, avec repli sur
    les valeurs intégrées si config.py est absent. Le moteur ne s'interrompt
    JAMAIS pour un réglage manquant."""
    minutes, max_kills = 5, 0
    if _HAS_CONFIG:
        try:
            minutes = appconfig.cli_stall_minutes()
            max_kills = appconfig.cli_stall_max_kills()
        except Exception:
            pass
    return minutes, max_kills


def _skip_thumbnails_setting():
    """True si l'utilisateur a décoché « Créer les vignettes » : chaque envoi
    passe alors --skip-thumbnails. Repli sur False (vignettes créées, comme le
    CLI le fait de lui-même) si config.py est absent ou illisible."""
    if _HAS_CONFIG:
        try:
            return not appconfig.create_thumbnails()
        except Exception:
            pass
    return False


def run_cli_watched(args, stall_minutes=None, cwd=None):
    """Comme run_cli, mais coupe le CLI s'il cesse toute activité.

    Retourne un objet compatible avec subprocess.CompletedProcess (returncode,
    stdout, stderr) augmenté de `.stalled` (True si la coupure a eu lieu).

    Réservé aux ENVOIS : les autres commandes (info, list, create-folder)
    durent quelques secondes et n'ont rien à gagner à cette machinerie.

    Détail d'implémentation important : les tuyaux de sortie sont VIDÉS EN
    CONTINU par deux fils. Sans ça, un tampon plein bloquerait le CLI —
    on créerait exactement le problème qu'on veut résoudre.
    """
    if stall_minutes is None:
        stall_minutes, _max = _stall_settings()
    cmd = [cli_path()] + list(args)
    if not stall_minutes:
        res = subprocess.run(cmd, capture_output=True, text=True, cwd=cwd)
        res.stalled = False
        return res

    import threading

    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, cwd=cwd)
    chunks = {"out": [], "err": []}

    def drain(stream, key):
        try:
            for line in stream:
                chunks[key].append(line)
        except Exception:
            pass
        finally:
            try:
                stream.close()
            except Exception:
                pass

    threads = [threading.Thread(target=drain, args=(proc.stdout, "out"), daemon=True),
               threading.Thread(target=drain, args=(proc.stderr, "err"), daemon=True)]
    for t in threads:
        t.start()

    window = max(1, int(stall_minutes * 60 / _STALL_POLL_SECONDS))
    samples = []                      # fenêtre glissante des relevés de rchar
    stalled = False
    while True:
        try:
            proc.wait(timeout=_STALL_POLL_SECONDS)
            break                     # terminé de lui-même : cas normal
        except subprocess.TimeoutExpired:
            pass
        r = _proc_rchar(proc.pid)
        if r is None:
            continue                  # illisible : on ne coupe JAMAIS sur un doute
        samples.append(r)
        if len(samples) > window + 1:
            samples.pop(0)
        if len(samples) >= window + 1 and (samples[-1] - samples[0]) < _STALL_MIN_PROGRESS:
            stalled = True
            print(_("    ⏱  Upload frozen for {m} min (no activity) — "
                    "stopping the Proton CLI; this folder will be retried.").format(
                        m=stall_minutes))
            try:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=10)
            except Exception:
                pass
            break

    for t in threads:
        t.join(timeout=5)
    res = subprocess.CompletedProcess(
        cmd, proc.returncode if proc.returncode is not None else -1,
        "".join(chunks["out"]), "".join(chunks["err"]))
    res.stalled = stalled
    return res




# Version du CLI Proton Drive sur laquelle CE projet a réellement été testé.
# Les comportements du CLI changent d'une version à l'autre (à partir de 0.5.0 :
# type de média correct pour les extensions en majuscules, et mise à la corbeille
# possible dans « Partagé avec moi »). On avertit donc dès que la version
# installée diffère — antérieure comme postérieure — car aucune autre n'a été
# validée. Mettre à jour cette constante APRÈS avoir testé une nouvelle version.
CLI_TESTED_VERSION = "0.9.0"

# 1.9.3 — CLÉ = L'EMPREINTE DU BINAIRE, comme le cache disque.
#
# C'était une simple liste : une fois remplie, elle répondait la même version
# pour toujours, quel que soit le binaire. Sans conséquence pour le moteur lancé
# en programme (un processus neuf par passage), mais le GUI vit des heures : il
# continuait d'annoncer la version du démarrage après un changement de chemin
# dans Configuration, ou après un remplacement du binaire en place — le cas
# NORMAL de la procédure de déploiement (renommer l'ancien, copier le nouveau).
#
# Le cache DISQUE, lui, était déjà correct : il porte (chemin, date, taille) et
# se réinvalide seul. Le cache mémoire court-circuitait avant de l'atteindre.
#
# ET ON NE MÉMORISE QUE LES SUCCÈS : une sonde qui échoue n'est jamais figée
# (règle du projet), la consultation suivante resonde.
_cli_version_cache = {}          # empreinte -> version ; absent = pas encore su

# Cache PERSISTANT de la version du CLI. Sonder coûte cher : `proton-drive
# --version` démarre un binaire Bun qui initialise tout le SDK avant de répondre
# (plusieurs secondes). Le moteur étant un processus NEUF à chaque passage (et à
# chaque cycle du temps réel), un cache en mémoire seule ferait payer ce prix
# indéfiniment. On mémorise donc le résultat sur disque, avec l'empreinte du
# binaire (chemin + date + taille) : remplacer le CLI change l'empreinte et
# relance la sonde automatiquement, sans invalidation manuelle.
#
# Il vit dans le dossier de données unifié, comme le reste. Il était resté dans
# l'ancien emplacement, qu'il faisait renaître après la migration : un fichier
# d'état hors du dossier que la documentation donne pour unique.
_LEGACY_CLI_VERSION_CACHE = os.path.expanduser("~/.proton_sync/cli-version.json")
if _HAS_CONFIG:
    CLI_VERSION_CACHE = os.path.join(appconfig.DATA_DIR, "cli-version.json")
else:
    CLI_VERSION_CACHE = _LEGACY_CLI_VERSION_CACHE


def _drop_legacy_cli_version_cache():
    """Retire l'ancien fichier, et l'ancien dossier s'il ne contient plus rien.
    Au mieux : un échec ici n'a aucune conséquence, le fichier est juste inutile."""
    if CLI_VERSION_CACHE == _LEGACY_CLI_VERSION_CACHE:
        return
    try:
        os.remove(_LEGACY_CLI_VERSION_CACHE)
    except OSError:
        return                  # déjà absent, ou non supprimable : rien à faire
    try:
        os.rmdir(os.path.dirname(_LEGACY_CLI_VERSION_CACHE))   # échoue s'il n'est pas vide
    except OSError:
        pass


def _cli_fingerprint():
    """(chemin, date de modification, taille) du binaire, ou None si absent."""
    try:
        chemin = cli_path()
        st = os.stat(chemin)
        return [chemin, int(st.st_mtime), int(st.st_size)]
    except OSError:
        return None


def _cli_version_from_disk(fingerprint):
    """Version mémorisée si elle correspond au binaire ACTUEL, sinon None."""
    try:
        with open(CLI_VERSION_CACHE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if data.get("fingerprint") == fingerprint:
            return data.get("version")
    except (OSError, ValueError, AttributeError):
        pass
    return None


def _cli_version_to_disk(fingerprint, version):
    """Mémorise une détection RÉUSSIE. On n'enregistre jamais un échec : sinon un
    binaire momentanément absent figerait « inconnue » jusqu'au prochain
    remplacement."""
    if not version or not fingerprint:
        return
    try:
        os.makedirs(os.path.dirname(CLI_VERSION_CACHE), exist_ok=True)
        with open(CLI_VERSION_CACHE, "w", encoding="utf-8") as f:
            json.dump({"fingerprint": fingerprint, "version": version}, f)
    except OSError:
        return
    _drop_legacy_cli_version_cache()


def cli_version():
    """Version du CLI installé (« 0.5.0 »), ou None si indéterminable.

    Sortie analysée (le suffixe de compilation est ignoré) :
        Proton Drive CLI cli-drive@0.5.0+73e40d90
        Proton Drive SDK js@0.19.1+73e40d90

    Deux niveaux de cache : mémoire (par processus) puis disque (par binaire).
    Ne lève JAMAIS — binaire absent, muet ou format changé donnent None."""
    fingerprint = _cli_fingerprint()
    if fingerprint is None:
        # Binaire absent : rien à sonder, et rien à mémoriser — dès qu'il
        # apparaîtra, l'empreinte existera et la sonde partira d'elle-même.
        return None
    cle = tuple(fingerprint)
    if cle in _cli_version_cache:
        return _cli_version_cache[cle]
    version = _cli_version_from_disk(fingerprint)
    if version is None:
        try:
            res = run_cli(["--version"])
            text = (res.stdout or "") + "\n" + (res.stderr or "")
            m = re.search(r"cli-drive@(\d+\.\d+\.\d+)", text)
            if m:
                version = m.group(1)
                _cli_version_to_disk(fingerprint, version)
        except Exception:
            version = None
    if version is not None:
        _cli_version_cache[cle] = version
    return version


def cli_version_status():
    """Compare la version installée à celle testée. Retourne (statut, version) :
      • « ok »       : identique à CLI_TESTED_VERSION ;
      • « older »    : antérieure  -> comportements attendus absents ;
      • « newer »    : postérieure -> non validée par nos tests ;
      • « unknown »  : indéterminable (on n'empêche rien, on le signale).
    Comparaison numérique par composant (0.10.0 > 0.9.0)."""
    version = cli_version()
    if not version:
        return "unknown", None
    if version == CLI_TESTED_VERSION:
        return "ok", version
    def parts(v):
        try:
            return tuple(int(x) for x in v.split("."))
        except ValueError:
            return ()
    a, b = parts(version), parts(CLI_TESTED_VERSION)
    if not a or not b:
        return "unknown", version
    return ("older" if a < b else "newer"), version


def cli_supports_shared_delete():
    """True si le CLI installé sait mettre à la corbeille dans « Partagé avec
    moi » (capacité apparue en 0.5.0). En dessous, l'éditeur maintient le verrou
    « ajout seul » : non par prudence morale, mais parce que les tentatives
    échouent une à une en descendant dans l'arbre, ce qui allonge inutilement la
    synchro. Version indéterminable -> on suppose l'ANCIEN comportement (verrou
    maintenu), le choix conservateur."""
    version = cli_version()
    if not version:
        return False
    try:
        return tuple(int(x) for x in version.split(".")) >= (0, 5, 0)
    except ValueError:
        return False


REVISION_MIN_VERSION = (0, 8, 0)


def cli_supports_revisions():
    """Le CLI sait-il créer une révision plutôt que remplacer (>= 0.8.0) ?

    `-f create-new-revision` est apparu en 0.8.0. Avant, la seule stratégie
    de conflit sur les fichiers était `replace`, qui envoie l'ancienne version
    à la CORBEILLE avant de téléverser la nouvelle.

    Version indéterminable -> False, le choix conservateur : on retombe sur le
    comportement historique, qui fonctionne partout.
    """
    version = cli_version()
    if not version:
        return False
    try:
        return tuple(int(x) for x in version.split(".")) >= REVISION_MIN_VERSION
    except ValueError:
        return False


def file_conflict_flag(conflict_mode):
    """Valeur de `-f` à passer au CLI pour ce mode de mapping.

    `"revision"` demande une nouvelle révision du fichier existant : l'ancienne
    version reste ATTACHÉE au fichier, consultable depuis l'interface web, au
    lieu de partir à la corbeille. Elle compte alors dans le quota, selon la
    rétention GLOBALE du compte (réglable côté Proton, jusqu'à 10 ans).

    REPLI : si le CLI est trop ancien, on rend `replace` — le comportement
    historique. Rien n'est perdu : les révisions DÉJÀ créées restent chez
    Proton (ce logiciel ne sait pas en supprimer), seul l'enrichissement
    s'interrompt. L'avertissement est émis UNE FOIS par passage, au démarrage,
    et non ici : cette fonction est appelée à chaque dossier.
    """
    if conflict_mode == "revision" and cli_supports_revisions():
        return "create-new-revision"
    return "replace"


def check_auth():
    """Vérifie que le CLI peut s'authentifier (trousseau déverrouillé, session
    ouverte). Retourne (True, None) si OK, (False, message) sinon.

    Cas typique d'échec : la tâche planifiée se déclenche alors que la session
    graphique de l'utilisateur n'est pas ouverte, donc le trousseau GNOME est
    verrouillé et le CLI ne peut pas lire ses identifiants. On veut alors sortir
    proprement et vite, sans rien tenter d'autre.

    On utilise `filesystem list /` comme test inoffensif : ça ne touche à rien,
    c'est rapide, et ça force le CLI à accéder au trousseau pour s'authentifier.
    """
    res = run_cli(["filesystem", "list", "/"])
    if res.returncode == 0:
        return True, None
    err = (res.stderr or res.stdout or "").strip()
    return False, err


def check_auth_settled():
    """check_auth TOLÉRANT au faux négatif transitoire : un premier « non » est
    revérifié après 2,5 s — même principe que la sonde fiabilisée du GUI
    (_check_auth_settled). Un VRAI échec (trousseau verrouillé, session
    expirée), lui, persiste sur les deux essais.

    Utilisée UNIQUEMENT pour la vérification de DÉBUT DE PASSAGE : elle ferme
    la fenêtre où un passage lancé par un démon subit un faux négatif s'il
    démarre à l'instant exact où une sonde du GUI tient le trousseau (les
    sondes du GUI sont sérialisées ENTRE ELLES, mais le moteur est un autre
    processus). La sonde --check-auth, elle, reste volontairement INSTANTANÉE
    (check_auth simple) : le consommateur s'en sert comme lecture rapide de
    l'état du trousseau à chaque cycle."""
    ok, err = check_auth()
    if ok:
        return True, None
    time.sleep(2.5)
    return check_auth()


# Adresse du compte du CLI pour CE passage, posée par main() avant les mappings
# deux sens : la sonde d'événements (twoway_events.session_gate) doit être
# connectée au même compte. None tant qu'elle n'est pas connue.
CURRENT_ACCOUNT = None

# Code de sortie de la relève du temps réel (--twoway-poll) quand un autre
# passage tient le verrou : elle n'a rien fait et repassera. Dans les autres
# modes, le verrou tenu reste le code 1.
POLL_LOCKED = 7


def get_account_email():
    """Adresse du COMPTE Proton réellement connecté, déduite des métadonnées
    d'auteur (keyAuthor/nameAuthor) que 'filesystem list -j' attache à chaque
    élément — observées en production, ce sont les champs qui portent l'adresse
    du compte pour les éléments qu'il a créés. On liste /my-files (contenu créé
    par le compte) et on prend l'adresse MAJORITAIRE parmi les auteurs — robuste
    même si quelques éléments proviennent d'un partage. Retourne None si
    indéterminable (ex. Drive vide) — l'appelant affiche alors l'état sans nom.
    Sert au témoin de connexion du GUI : le VRAI compte, pas un nom dérivé du
    fichier de mappings."""
    counts = {}
    for root in ("/my-files", "/"):
        data, _err = cli_json(["filesystem", "list", root])
        for item in data or []:
            for key in ("keyAuthor", "nameAuthor"):
                v = _unwrap(item.get(key))
                if isinstance(v, str) and "@" in v:
                    counts[v] = counts.get(v, 0) + 1
        if counts:
            return max(counts, key=counts.get)
    return None


def cli_json(args):
    result = run_cli(args, json_output=True)
    if result.returncode != 0:
        return None, result.stderr.strip()
    try:
        return json.loads(result.stdout), None
    except json.JSONDecodeError as e:
        return None, f"JSON invalide ({e}). Sortie brute : {result.stdout[:300]!r}"


def _unwrap(value):
    """Le CLI enveloppe certains champs en {'ok': True, 'value': ...} — on déballe si besoin."""
    if isinstance(value, dict) and "value" in value:
        return value.get("value")
    return value


def _first(d, keys, default=None):
    for k in keys:
        if k in d and d[k] is not None:
            return _unwrap(d[k])
    return default


def remote_exists(path):
    data, _err = cli_json(["filesystem", "info", path])
    return data is not None


def _missing_node_error(stderr):
    """True si le CLI dit que le chemin n'existe pas.

    Même idée que _already_exists_error : on matche les formulations connues,
    pas une seule chaîne. « not found » couvre le harnais et « Node not found »."""
    s = (stderr or "").lower()
    return any(h in s for h in (
        "not found",
        "introuvable",
        "n'existe pas",
        "does not exist",
    ))


def _dry_run_folder_is_absent(remote_items, remote_hint, remote_folder):
    """Un dossier qui n'est pas encore sur Drive n'est pas un échec de dry-run.

    Rien n'est créé en dry-run, donc lister un dossier neuf échoue. Ce n'est
    pas un listage raté : on le traite comme vide pour que les fichiers qui
    seraient envoyés soient quand même annoncés.

    remote_hint False : le listing du parent vient de dire que le nom est
    absent, sans appel de plus. Sinon on ne conclut « absent » que si l'erreur
    est un chemin manquant ET que filesystem info le confirme. Une autre
    erreur, ou un dossier qui existe, reste un échec de listage."""
    if remote_hint is False:
        return True
    if not _missing_node_error(getattr(remote_items, "error", "")):
        return False
    return not remote_exists(remote_folder)


def _already_exists_error(stderr):
    """True si l'erreur du CLI signale que la cible existe déjà — quelle que soit
    la langue. Un `create-folder` sur un dossier déjà présent n'est PAS une vraie
    erreur, juste une redondance à ignorer silencieusement. On matche les
    formulations connues (anglais + français, avec et sans accent) plutôt que la
    seule chaîne anglaise, qui laissait passer l'avertissement sur un CLI en
    français (« … existe déjà. »)."""
    s = (stderr or "").lower()
    return any(h in s for h in (
        "already exists",   # CLI en anglais
        "existe déjà",      # CLI en français (tel que renvoyé)
        "existe deja",      # français sans accent (robustesse d'encodage)
    ))


def _is_permission_error(stderr):
    """True si l'erreur du CLI signale un DÉFAUT DE PERMISSION (destination non
    inscriptible — ex. un dossier « Partagé avec moi » sans droit d'écriture
    accordé par le propriétaire). Le CLI renvoie ce message en FRANÇAIS et ne se
    localise pas via LANG (« Vous n'avez pas l'autorisation d'effectuer cette
    action. Demandez au propriétaire les droits d'accès nécessaires. ») ; on
    matche aussi des mots-clés anglais par prudence."""
    s = (stderr or "").lower()
    return any(h in s for h in (
        "autorisation",     # FR : « Vous n'avez pas l'autorisation… »
        "permission",       # EN générique
        "not authorized",   # EN
        "unauthorized",     # EN
    ))


# Dossiers distants dont l'existence est ÉTABLIE pendant CE passage : vérifiés,
# créés, ou vus dans un listing. Durée de vie : le processus, donc le passage.
#
# Pourquoi. Chaque appel au CLI coûte plusieurs secondes (le binaire initialise
# tout le SDK avant de répondre). Or ensure_remote_path interrogeait Proton une
# fois PAR NIVEAU du chemin, pour CHAQUE dossier, sans rien retenir : un dossier
# à cinq niveaux sous la racine coûtait six appels au lieu d'un — les cinq
# mêmes ancêtres revérifiés à chaque dossier voisin. Mesuré en production sur un
# passage qui réexamine tout : 21 s par dossier, soit près de 23 heures pour
# 3 943 dossiers, là où un appel par dossier en demande environ quatre.
#
# Rien n'est mémorisé d'un passage à l'autre : ce qui était vrai hier sur Drive
# ne l'est pas forcément aujourd'hui. Seule la présomption tirée du cache
# franchit les passages, et elle a son filet (cf. sync_folder).
_REMOTE_KNOWN = set()


def _remember_remote(path):
    """Note qu'un dossier distant existe — lui ET tous ses ancêtres : on ne peut
    pas avoir listé un dossier dont un parent n'existerait pas."""
    current = ""
    for part in (p for p in path.strip("/").split("/") if p):
        current = f"{current}/{part}"
        _REMOTE_KNOWN.add(current)


def ensure_remote_path(path, known_absent=False):
    """Crée récursivement chaque segment manquant du chemin distant `path`.
    Renvoie True si le chemin est prêt (créé ou déjà présent), False si une
    création a été REFUSÉE POUR PERMISSION (destination non inscriptible). Dans
    le modèle de partage Proton, un enfant ne peut pas être plus permissif que
    son parent : un refus à ce niveau signifie que TOUT le sous-arbre est non
    inscriptible — inutile d'insister, l'appelant saute proprement.

    Les segments déjà connus (_REMOTE_KNOWN) ne sont pas revérifiés.

    `known_absent` : l'appelant SAIT que le dernier segment n'existe pas — il
    vient de lister le parent et ne l'y a pas vu. On le crée alors directement,
    sans demander d'abord s'il existe. Si la création répond « existe déjà »
    (course avec un autre client), c'est traité comme un succès, comme avant."""
    parts = [p for p in path.strip("/").split("/") if p]
    current = ""
    for index, part in enumerate(parts):
        parent = current if current else "/"
        current = f"{current}/{part}" if current else f"/{part}"
        # Emplacements de PREMIER NIVEAU de Proton Drive (« My files »,
        # « Shared with me », « Photos », « Devices ») : racines VIRTUELLES fixes,
        # NON créables (le CLI renvoie « Path "/" is not supported ») et toujours
        # présentes. On ne tente donc pas de les créer — on descend simplement
        # dedans. Corrige l'avertissement parasite sur une destination
        # « /shared-with-me/… » (ex. un dossier de travail collaboratif, un par
        # personne, sur un partage commun).
        if parent == "/":
            continue
        if current in _REMOTE_KNOWN:
            continue
        absent = (known_absent and index == len(parts) - 1) or not remote_exists(current)
        if absent:
            # « -- » : un nom de dossier qui commence par « - » serait lu comme
            # une option (même défaut que pour l'envoi, cf. upload_batch).
            # « -j » : le CLI renvoie le dossier créé, avec son identifiant.
            res = run_cli(["filesystem", "create-folder", "-j", "--", parent, part])
            if res.returncode == 0:
                # Un dossier créé après les listings : le mapping n'est pas
                # marqué complet par ce passage. Le dossier lui-même est
                # inscrit tout de suite, pour que la sonde le reconnaisse.
                _NODES["created"] = True
                _nodes_record_created(current, res.stdout)
            if res.returncode != 0 and not _already_exists_error(res.stderr):
                # Permission refusée : destination non inscriptible. On s'arrête
                # ICI (un seul message) — inutile de tenter les uploads ni de
                # descendre : le sous-arbre entier est non inscriptible.
                if _is_permission_error(res.stderr):
                    # Un refus ici abandonne tout le sous-arbre : c'est un échec
                    # du passage, pas un dossier vide.
                    _RUN.add("folders_permission_denied")
                    print(_("    ⛔ No write permission on {p} — ask the owner "
                            "for access; skipping. ({e})").format(
                                p=current, e=res.stderr.strip()))
                    return False
                # « existe déjà » = succès silencieux (filtré) ; sinon vraie
                # erreur (quota, nom invalide…) -> avertissement non bloquant.
                print(_("    ⚠  Could not create {p}: {e}").format(p=current, e=res.stderr.strip()))
                continue        # création en échec : ne PAS tenir ce segment pour connu
        _REMOTE_KNOWN.add(current)
    return True


# ── Mémoire des identifiants Proton (table proton_nodes de la base SQLite) ──
#
# Chaque listing Proton RÉUSSI est inscrit dans la base du fichier de mappings
# (syncdb.SyncDB.record_listing) : l'identifiant de chaque élément, avec ce que
# Proton en déclare. Tous les mappings, envoi seul comme bidirectionnel. Aucun
# appel de plus à Proton : on garde ce qu'on lisait déjà, puis jetait.
#
# Rien dans le moteur ne lit encore cette table : elle prépare le rattachement
# des événements de la sonde à un mapping (lot 2). Elle ne doit donc JAMAIS
# arrêter un passage : à la moindre erreur, une ligne, et le passage continue
# sans elle. Rien n'est écrit en essai à blanc, ni hors d'un passage du moteur
# (l'éditeur liste aussi Proton, mais n'appelle pas nodes_begin).
_NODES = {"config": None, "db": None, "off": True, "created": False}


def nodes_begin(config_path, dry_run=False):
    """Active l'inscription pour ce passage (fichier de mappings ``config_path``)."""
    _NODES.update(config=config_path, db=None, off=bool(dry_run) or not config_path)


def nodes_end():
    db, _NODES["db"] = _NODES.get("db"), None
    _NODES["off"] = True
    if db is not None:
        try:
            db.close()
        except Exception:
            pass


atexit.register(nodes_end)


def _nodes_db():
    if _NODES["off"]:
        return None
    if _NODES["db"] is None:
        try:
            import syncdb
            _NODES["db"] = syncdb.SyncDB(syncdb.database_path(_NODES["config"]))
        except Exception as exc:
            _nodes_failed(exc)
            return None
    return _NODES["db"]


def _nodes_failed(exc):
    """Une erreur de la base : on le dit une fois, et on continue sans elle."""
    print(_("   ⚠  Proton ids are no longer recorded for this pass ({e}); "
            "the pass goes on.").format(e=exc))
    _NODES["off"] = True
    db, _NODES["db"] = _NODES.get("db"), None
    if db is not None:
        try:
            db.close()
        except Exception:
            pass


def _nodes_call(method, *args):
    db = _nodes_db()
    if db is None:
        return
    try:
        getattr(db, method)(*args)
    except Exception as exc:
        _nodes_failed(exc)


def _nodes_record_created(remote_path, output):
    """Inscrire le dossier que le moteur vient de créer à ``remote_path``,
    d'après la réponse JSON de « create-folder -j ».

    Sans cela, la sonde voyait arriver un dossier inconnu de la base. Si
    l'utilisateur l'avait renommé ici entre-temps (« Nouveau dossier »,
    renommé aussitôt), elle le signalait « Ajouté sur Proton » par autre
    chose que l'application, et le passage suivant le mettait à la corbeille
    (constaté en production). Une réponse illisible n'inscrit rien : la
    prochaine lecture du dossier parent le fera."""
    try:
        data = json.loads(output or "")
    except ValueError:
        return
    if isinstance(data, dict) and "value" in data and "uid" not in data:
        data = data.get("value")
    if not isinstance(data, dict):
        return
    uid = _unwrap(data.get("uid"))
    if not isinstance(uid, str) or not uid:
        return
    _nodes_call("record_node", remote_path, {"uid": uid, "type": "folder"},
                time.time())


def _nodes_record(remote_path, listing, folder_uid=None):
    children = [{
        "name": name,
        "uid": meta.get("node_id"),
        "type": meta.get("type"),
        "claimed_size": meta.get("claimed_size"),
        "claimed_mtime": meta.get("mtime"),
        "sha1": meta.get("sha1"),
        "revision_uid": meta.get("revision_uid"),
    } for name, meta in listing.items()]
    _nodes_call("record_listing", remote_path, children, time.time(),
                folder_uid)


def _nodes_forget(remote_path):
    _nodes_call("forget_nodes", remote_path)


def _nodes_sending(remote_parent):
    """Noter, AVANT un envoi, que le moteur envoie dans ce dossier Proton.

    En mode « Remplacer », le CLI met l'ancien fichier à la corbeille et en
    crée un nouveau sous un autre identifiant ; la base n'apprend le nouveau
    qu'à la relecture du dossier, après l'envoi. Un passage arrêté entre les
    deux (service redémarré, session fermée) laissait les anciens identifiants
    dans la base, et la relève signalait « Retiré de Proton » chaque fichier
    que le moteur était en train de remplacer (constaté en production). La
    marque tombe d'elle-même à la relecture complète du dossier
    (syncdb.record_listing) ; tant qu'elle tient, la relève ne lève pas
    d'alerte de retrait dans ce dossier et le fait relire."""
    _nodes_call("mark_sending", remote_parent, time.time())


def _nodes_move(old_path, new_path):
    _nodes_call("move_nodes", old_path, new_path)


# Vérification reprenable (--verify-pending), pour le mapping en cours :
# "since" = le moment depuis lequel son flux d'événements est suivi (None :
# il ne l'est pas, tout dossier est à relire) ; inactive hors de cette option.
_VERIFY_OFF = object()
_VERIFY = {"since": _VERIFY_OFF, "relisted": 0, "skipped": 0}


def _verify_start(remote_root):
    """Ouvre la vérification reprenable d'un mapping (compteurs à zéro)."""
    db = _nodes_db()
    since = None
    if db is not None:
        try:
            since = db.verified_since(remote_root)
        except Exception as exc:
            _nodes_failed(exc)
    _VERIFY.update(since=since, relisted=0, skipped=0)


def _nothing_unverified(remote_root, exclusions):
    """True quand la base ne tient plus aucun dossier du mapping pour non
    vérifié (les noms exclus ne sont jamais relus : ils ne comptent pas)."""
    db = _nodes_db()
    if db is None:
        return False
    try:
        pending, since = db.unverified_folders(
            remote_root, lambda name: _name_excluded(exclusions, name))
    except Exception as exc:
        _nodes_failed(exc)
        return False
    return since is not None and not pending


def _verify_stop():
    _VERIFY["since"] = _VERIFY_OFF


def _verify_forces(remote_folder):
    """En vérification reprenable : True si ce dossier n'est pas tenu pour
    vérifié (jamais relu, ou relu avant que le flux soit suivi) — il est
    alors relu, cache ignoré. La base est interrogée au moment où le passage
    arrive au dossier : un sous-dossier découvert en route est jugé pareil, et
    ce qu'une vérification arrêtée avait relu n'est pas relu de nouveau."""
    since = _VERIFY["since"]
    if since is _VERIFY_OFF:
        return False
    listed = None
    db = _nodes_db()
    if since is not None and db is not None:
        try:
            listed = db.listed_at(remote_folder)
        except Exception as exc:
            _nodes_failed(exc)
    if since is None or listed is None or listed < since:
        _VERIFY["relisted"] += 1
        return True
    _VERIFY["skipped"] += 1
    return False


def _nodes_mark_complete(remote_root):
    _nodes_call("nodes_mark_complete", remote_root, time.time())


def _relist_take(mapping, cache, under=None):
    """Les dossiers Proton du mapping que le flux d'événements a vus changer
    ailleurs que par le moteur (twoway_events) : leur entrée de cache est
    réduite (Cache.ask_listing), pour que ce passage les liste au lieu de les
    sauter, et que les règles du mapping les remettent d'aplomb. ``under`` : un dossier local
    (passage du temps réel), seuls ceux qui sont dessous. Renvoie les chemins
    Proton à effacer de la demande une fois le passage réussi."""
    db = _nodes_db()
    if db is None or cache is None:
        return []
    source = mapping.get("source") or ""
    root = (mapping.get("dest_parent") or "").rstrip("/") + "/" + \
        os.path.basename(os.path.normpath(source))
    try:
        paths = db.relist_under(root)
    except Exception as exc:
        _nodes_failed(exc)
        return []
    taken = []
    for path in paths:
        local = (source if path == root else
                 os.path.join(source, *path[len(root) + 1:].split("/")))
        local = os.path.normpath(local)
        if under and not (local == os.path.normpath(under) or local.startswith(
                os.path.normpath(under) + os.sep)):
            continue
        cache.ask_listing(local)
        taken.append(path)
    return taken


def _relist_done(paths):
    if paths:
        _nodes_call("clear_relist", paths)


class RemoteListing(dict):
    """Listing d'un dossier distant, AVEC l'information « la lecture a-t-elle
    réussi ? ».

    Un simple dict ne permet pas de distinguer « ce dossier est vide » de « je
    n'ai pas réussi à le lire » : les deux valent {}. Or les conséquences sont
    opposées — dans le premier cas il faut tout envoyer, dans le second il faut
    PASSER SON TOUR. Constaté en production : un listing qui échoue fait croire
    au moteur qu'un dossier distant est vide, et il renvoie tout son contenu.

    On sous-classe dict plutôt que de renvoyer un tuple : les appelants qui ne
    se soucient pas de l'échec (parcours, .get(), .items()) continuent de
    fonctionner sans modification, et ceux qui doivent décider consultent `.ok`.
    """
    def __init__(self, items=None, ok=True, error=""):
        super().__init__(items or {})
        self.ok = ok
        self.error = error


def get_remote_listing(remote_path, verbose=False):
    """Retourne {nom: {"size", "mtime", "sha1", "type"}} pour un dossier distant.

    `mtime` est claimedModificationTime en secondes POSIX, ou None.
    Le champ "type" ("file"/"folder") permet de choisir la bonne opération de
    suppression (trash/delete) et de descendre dans les dossiers orphelins.

    Le résultat porte `.ok` : False signifie que la lecture a ÉCHOUÉ (et non que
    le dossier est vide). Voir RemoteListing."""
    data, err = cli_json(["filesystem", "list", remote_path])
    if data is None:
        if verbose:
            print(_("    (nothing found at {p}: {e})").format(p=remote_path, e=err))
        return RemoteListing(ok=False, error=(err or ""))
    # Dump JSON du premier élément : outil de mise au point (format de réponse du
    # CLI). Inutile en usage normal -> conditionné à PROTON_SYNC_DEBUG pour ne PLUS
    # polluer le mode Détaillé, tout en restant récupérable si Proton change le
    # format de 'filesystem list -j'.
    if verbose and data and os.environ.get("PROTON_SYNC_DEBUG"):
        print(_("    [debug] first raw element received from 'filesystem list -j':"))
        print("   ", json.dumps(data[0], indent=2, default=str)[:600].replace("\n", "\n    "))
    listing = {}
    # L'identifiant du dossier lu lui-même : chaque élément porte celui de son
    # parent (`parentUid`). La mémoire des nœuds l'inscrit, pour que la sonde
    # retrouve le dossier d'un élément qui y change ; sans lui, elle le croyait
    # sorti de tout dossier connu (constaté en production : fausse alerte
    # « Retiré de Proton » sur un fichier que le moteur venait d'envoyer).
    parent_uids = set()
    for item in data:
        name = _first(item, REMOTE_NAME_KEYS)
        if not name:
            continue
        parent_uid = _unwrap(item.get("parentUid"))
        parent_uids.add(parent_uid if isinstance(parent_uid, str) and parent_uid
                        else None)
        size, mtime, sha1 = _extract_remote_meta(item)
        # Le type peut être enveloppé {ok, value} comme les autres champs.
        rtype = _unwrap(item.get("type"))
        # claimed_size reste None si le CLI n'a pas envoyé claimedSize.
        # `size` peut alors être totalStorageSize (taille chiffrée) : la
        # décision de téléchargement ne doit pas s'en servir. L'envoi, lui,
        # continue de lire `size` comme avant.
        claimed_size = None
        active_rev = _unwrap(item.get("activeRevision"))
        if isinstance(active_rev, dict):
            raw_claimed = active_rev.get("claimedSize")
            if raw_claimed is not None and not isinstance(raw_claimed, bool):
                try:
                    claimed_size = int(raw_claimed)
                except (TypeError, ValueError):
                    claimed_size = None
        node_id = _unwrap(item.get("uid"))
        if not isinstance(node_id, str) or not node_id:
            node_id = None
        # Identifiant de la révision active, si le CLI le donne : il distingue
        # une modification d'un simple changement de nom. Inscrit seulement.
        revision_uid = None
        if isinstance(active_rev, dict):
            revision_uid = _unwrap(active_rev.get("uid"))
            if not isinstance(revision_uid, str) or not revision_uid:
                revision_uid = None
        listing[name] = {
            "size": size,
            "mtime": mtime,
            "sha1": sha1,
            "type": rtype,
            "claimed_size": claimed_size,
            "node_id": node_id,
            "revision_uid": revision_uid,
        }
        if rtype == "folder":
            _remember_remote(remote_path.rstrip("/") + "/" + name)
    _remember_remote(remote_path)
    # Un seul identifiant, porté par tous : sinon, rien n'est appris.
    folder_uid = next(iter(parent_uids)) if len(parent_uids) == 1 else None
    _nodes_record(remote_path, listing, folder_uid)
    return RemoteListing(listing, ok=True)


def _local_sha1(path, chunk_size=1024 * 1024):
    import hashlib
    h = hashlib.sha1()
    with open(path, "rb") as f:
        while chunk := f.read(chunk_size):
            h.update(chunk)
    return h.hexdigest()


def upload_decision(local_path, remote_info, baseline=None, verify_hash=False):
    """Faut-il envoyer ce fichier ? Retourne (envoyer, motif).

    Une taille différente suffit à décider. À TAILLE ÉGALE, la taille ne prouve
    rien : une base de données réécrit dans l'espace qu'elle a déjà réservé, un
    fichier de réglages remplace une valeur par une autre de même longueur.
    S'arrêter là laissait sur Drive une copie périmée, et le dossier — traité
    sans échec — était inscrit au cache comme synchronisé : l'oubli devenait
    définitif. Mesuré en production : cinq fichiers sur 704, dont une base
    périmée de huit jours, dans un dossier pourtant traité la veille.

    D'où cet ordre, du moins coûteux au plus sûr :

      1. `baseline` — la note du dernier passage réussi (Cache.file_baseline).
         Même taille ET même date qu'alors : inchangé, RIEN n'est lu. C'est ce
         qui garde les passages rapides : dans un dossier où un seul fichier a
         bougé, les autres ne coûtent rien.

      2. Le SHA1. La date a changé, ou l'on n'a pas de note : on lit le fichier
         et on compare son empreinte à celle de Drive. Elle seule distingue une
         vraie modification d'un fichier réécrit à l'identique (constaté aussi :
         la date change, le contenu non — l'envoyer serait du gaspillage).
         Mesuré : 110 Mio/s depuis le NAS, soit bien moins que l'envoi qu'on
         évite ou qu'on décide.

      3. La date déclarée, quand Drive n'a pas de SHA1 pour ce fichier. Égale à
         la date locale : inchangé.

      4. Rien pour trancher : on envoie. Renvoyer un fichier intact coûte un
         transfert ; ne pas renvoyer un fichier modifié coûte une sauvegarde.

    `verify_hash` (--verify-hash) saute l'étape 1 : la note n'est pas crue, le
    contenu est comparé pour TOUS les fichiers de même taille. C'est le seul
    moyen d'attraper une modification qui aurait conservé la taille ET la date.

    `baseline` vaut None quand il n'y a pas de note fiable : --ignore-cache,
    premier passage, mapping d'un fichier unique, reprise après un lot en échec.

    Le motif est un code interne, jamais affiché tel quel (cf. _report_decision).
    """
    if remote_info is None:
        return True, "absent"
    try:
        st = os.stat(local_path)
    except OSError:
        return True, "local-unreadable"   # l'envoi rapportera la vraie erreur
    remote_size = remote_info.get("size")
    try:
        remote_size = int(remote_size)
    except (TypeError, ValueError):
        # Champ taille introuvable ou inexploitable -> comparaison impossible,
        # on choisit de réenvoyer plutôt que de risquer de manquer un changement.
        return True, "remote-size-unknown"
    if remote_size != st.st_size:
        return True, "size-differs"

    # ── À partir d'ici : même taille des deux côtés ──────────────────────────
    remote_sha1 = remote_info.get("sha1")
    if not (isinstance(remote_sha1, str) and remote_sha1):
        remote_sha1 = None

    if not verify_hash and isinstance(baseline, dict):
        known = baseline.get(os.path.basename(local_path))
        if known is not None and known == (st.st_size, st.st_mtime):
            return False, "unchanged-since-last-pass"

    if remote_sha1:
        try:
            local_sha1 = _local_sha1(local_path)
        except OSError:
            return True, "local-unreadable"
        if local_sha1.lower() != remote_sha1.lower():
            return True, "content-differs"
        return False, "content-identical"

    remote_mtime = _remote_mtime_seconds(remote_info.get("mtime"))
    if (remote_mtime is not None
            and abs(remote_mtime - st.st_mtime) <= _MTIME_TOLERANCE_SECONDS):
        return False, "date-identical"
    return True, "unverifiable"


def _report_decision(local_path, reason, verbose):
    """Dit, en mode détaillé, pourquoi un fichier de même taille part ou reste.

    Les décisions banales (absent de Drive, taille différente, inchangé depuis
    le dernier passage) n'ont pas de ligne à elles : l'envoi ou le « inchangé »
    qui suit les dit déjà. On ne parle que quand un contenu a été LU, ou quand
    on envoie par prudence — ce sont les deux cas qu'on voudra retrouver dans
    un journal pour comprendre une durée ou un envoi inattendu."""
    if not verbose:
        return
    name = os.path.basename(local_path)
    if reason == "remote-size-unknown":
        print(_("    (remote size unknown for {f}, re-sending to be safe)").format(f=name))
    elif reason == "content-differs":
        print(_("    (same size but different content: {f})").format(f=name))
    elif reason == "content-identical":
        print(_("    (same size, content checked by SHA1 — identical: {f})").format(f=name))
    elif reason == "unverifiable":
        print(_("    (same size and nothing to compare the content with, "
                "re-sending to be safe: {f})").format(f=name))


def needs_upload(local_path, remote_info, verbose=False, verify_hash=False):
    """Décision SANS note du dernier passage : à taille égale, c'est le contenu
    (ou, faute de SHA1 distant, la date) qui tranche.

    Sert aux appelants qui n'ont pas de note fiable : le mapping d'un fichier
    unique, et la reprise après un lot en échec — où l'on se demande justement
    si le fichier qu'on voit sur Drive est bien celui qu'on vient d'envoyer, et
    non l'ancien de même taille. sync_folder, lui, passe par upload_decision
    avec la note du cache."""
    send, reason = upload_decision(local_path, remote_info, baseline=None,
                                   verify_hash=verify_hash)
    _report_decision(local_path, reason, verbose)
    return send


def _optional_sha1(value):
    if isinstance(value, str) and value:
        return value
    return None


def _claimed_size_of(remote_info):
    """Taille claimedSize uniquement. Ignore `size` (peut être chiffrée)."""
    if not isinstance(remote_info, dict):
        return None
    raw = remote_info.get("claimed_size")
    if raw is None or isinstance(raw, bool):
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _local_differs_from_row(local_path, sync_row):
    """True si le fichier local n'est plus celui de la ligne synchronisée.

    None si on ne peut pas le savoir. Le SHA-1 tranche. Sans SHA-1 : taille
    claimed et mtime local exact (même règle que le baseline d'envoi).
    L'inode n'est pas un signal de contenu.
    """
    row_sha = _optional_sha1(sync_row.get("sha1"))
    if row_sha:
        try:
            return _local_sha1(local_path) != row_sha
        except OSError:
            return None
    raw_size = sync_row.get("claimed_size")
    raw_mtime = sync_row.get("local_mtime")
    if raw_size is None or isinstance(raw_size, bool) or raw_mtime is None:
        return None
    try:
        row_size = int(raw_size)
        row_mtime = float(raw_mtime)
        st = os.stat(local_path)
    except (TypeError, ValueError, OSError):
        return None
    if row_mtime != row_mtime:
        return None
    if st.st_size != row_size:
        return True
    return float(st.st_mtime) != row_mtime


def _remote_differs_from_row(claimed_size, remote_sha, remote_mtime, sync_row):
    """True si le distant n'est plus la ligne. None si métadonnées insuffisantes.

    SHA-1 claimed s'il est des deux côtés. Sinon claimedSize et
    claimedModificationTime (tolérance _MTIME_TOLERANCE_SECONDS). Jamais la
    taille chiffrée.
    """
    row_sha = _optional_sha1(sync_row.get("sha1"))
    if row_sha and remote_sha:
        return remote_sha != row_sha
    raw_size = sync_row.get("claimed_size")
    raw_mtime = sync_row.get("claimed_mtime")
    if raw_size is None or isinstance(raw_size, bool) or claimed_size is None:
        return None
    try:
        row_size = int(raw_size)
    except (TypeError, ValueError):
        return None
    if claimed_size != row_size:
        return True
    if remote_mtime is None or raw_mtime is None or isinstance(raw_mtime, bool):
        return None
    try:
        row_mtime = float(raw_mtime)
    except (TypeError, ValueError):
        return None
    if row_mtime != row_mtime:
        return None
    return abs(remote_mtime - row_mtime) > _MTIME_TOLERANCE_SECONDS


def download_decision(local_path, remote_info, sync_row=None):
    """Décide si un fichier distant doit être téléchargé.

    Retourne (action, raison). action est ``download``, ``skip`` ou
    ``conflict``. La comparaison utilise claimedSize, claimedDigests.sha1
    et claimedModificationTime. Elle ne lit pas ``size`` : ce champ peut
    être la taille chiffrée (totalStorageSize) quand claimedSize manque.

    Sans ligne de synchro, un fichier local déjà présent n'est pas écrasé :
    contenus identiques → skip, sinon conflict. Un fichier local absent
    est téléchargé.
    """
    if remote_info is not None and not isinstance(remote_info, dict):
        return "conflict", "remote-unverifiable"
    if sync_row is not None and not isinstance(sync_row, dict):
        sync_row = None
    if remote_info is None:
        return "skip", "remote-missing"

    rtype = remote_info.get("type")
    if rtype not in (None, "file"):
        return "skip", "not-a-file"

    claimed_size = _claimed_size_of(remote_info)
    remote_sha = _optional_sha1(remote_info.get("sha1"))
    remote_mtime = _remote_mtime_seconds(remote_info.get("mtime"))

    if not os.path.lexists(local_path):
        if claimed_size is None and not remote_sha:
            return "conflict", "remote-unverifiable"
        return "download", "local-missing"
    if not os.path.isfile(local_path):
        return "conflict", "local-not-file"

    if sync_row is None:
        if not remote_sha:
            return "conflict", "no-baseline"
        try:
            same = _local_sha1(local_path) == remote_sha
        except OSError:
            return "conflict", "local-unreadable"
        if same:
            return "skip", "hash-equal"
        return "conflict", "no-baseline"

    local_changed = _local_differs_from_row(local_path, sync_row)
    remote_changed = _remote_differs_from_row(
        claimed_size, remote_sha, remote_mtime, sync_row)
    if local_changed is None or remote_changed is None:
        return "conflict", "unverifiable"
    if not local_changed and not remote_changed:
        return "skip", "unchanged"
    if local_changed and not remote_changed:
        return "skip", "local-only"
    if remote_changed and not local_changed:
        return "download", "remote-only"
    if remote_sha:
        try:
            if _local_sha1(local_path) == remote_sha:
                return "skip", "hash-equal"
        except OSError:
            return "conflict", "local-unreadable"
    return "conflict", "both-changed"



def _glob_escape_local_path(path):
    """Échappe les métacaractères glob dans un chemin local destiné au CLI Proton.

    Le CLI `proton-drive filesystem upload` applique une expansion de motif (glob)
    sur ses arguments de fichiers locaux. Un nom contenant { } [ ] * ? est alors
    interprété comme un motif et, ne correspondant à aucun fichier réel, échoue
    avec « No paths matched » (cas typique : les extensions Thunderbird nommées
    avec un UUID entre accolades, ex. {43ed69b5-...}.xpi).

    Solution : envelopper chaque métacaractère dans une classe glob [c], qui
    désigne le caractère LITTÉRAL. Confirmé en pratique : le CLI accepte
    « [{]43ed...[}].xpi » et uploade correctement le fichier « {43ed...}.xpi ».

    On n'échappe QUE le chemin transmis au CLI ; l'affichage et la logique
    interne (cache, comparaisons) continuent d'utiliser le vrai nom.
    """
    specials = "*?[]{}"
    out = []
    for ch in path:
        if ch in specials:
            out.append(f"[{ch}]")
        else:
            out.append(ch)
    return "".join(out)


def _upload_one(local_path, remote_parent, skip_thumbnails=False,
                conflict_mode="replace"):
    """Téléverse UN seul fichier. Retourne (ok: bool, message: str). Sert à
    l'isolation des échecs (ré-essai fichier par fichier) et n'est appelé qu'après
    l'échec d'un lot — jamais en régime normal.

    Le message capture la VRAIE raison : le détail par fichier (ex.
    « - X.tiff: ValidationError: Failed to generate thumbnails … ») est renvoyé par
    le CLI dans STDOUT, tandis que STDERR ne donne qu'un compteur générique
    (« 1 item(s) failed to upload »). On garde les DEUX, stdout d'abord."""
    cwd, names = _cli_local_args([local_path])
    cmd = ["filesystem", "upload",
           "-f", file_conflict_flag(conflict_mode), "-d", "merge"]
    if skip_thumbnails or _skip_thumbnails_setting():
        cmd.append("--skip-thumbnails")
    # « -- » = fin des options : voir upload_batch.
    cmd += ["--"] + names + [remote_parent]
    _nodes_sending(remote_parent)
    res = run_cli_watched(cmd, cwd=cwd)
    parts = [p for p in ((res.stdout or "").strip(), (res.stderr or "").strip()) if p]
    if getattr(res, "stalled", False):
        parts.append(_("upload frozen, stopped by the engine"))
    return res.returncode == 0, " | ".join(parts)


# Lignes de bilan du CLI, qui ne disent jamais POURQUOI un envoi a échoué.
_REASON_NOISE = re.compile(
    r"^(Transfer summary:|Uploaded: \d+ items?\b.*|Failed: \d+ items?|"
    r"\d+ item\(s\) failed to upload|=+)$")


def _failure_reason(text):
    """La cause d'un échec d'envoi, sur UNE ligne, tirée de la réponse du CLI.

    La réponse commence par un bilan (« Transfer summary: », « Uploaded: 0
    items… ») ; la cause vient après : soit une ligne par fichier (« - nom:
    Erreur… »), soit un message d'erreur seul (« Not a regular file or
    directory: … »). Affiché tel quel, le texte multiligne ne laissait voir que
    « Transfer summary: » à l'écran : sa première ligne. On écarte le bilan, on
    préfère la ligne par fichier, sinon la première ligne qui reste. Le journal
    des échecs, lui, garde la réponse entière."""
    if not text:
        return ""
    lines = []
    for chunk in str(text).split(" | "):
        for raw in chunk.splitlines():
            line = raw.strip()
            if line and not _REASON_NOISE.match(line):
                lines.append(line)
    if not lines:
        return str(text).strip().splitlines()[0].strip()
    for line in lines:
        if line.startswith("- ") and ":" in line:
            return line[2:].strip()
    return lines[0]


def _emit_progress(**fields):
    """Émet une ligne de progression machine-lisible sur stdout, préfixée
    @@PROGRESS, que le GUI intercepte pour alimenter sa barre de progression
    (et retire du journal). Non traduite (protocole interne, pas destiné à
    l'utilisateur directement). Robuste : n'échoue jamais.

    Champs utilisés au Temps 1 :
      state=start|done   — début / fin d'un envoi de lot
      files=<n>          — nombre de fichiers du lot (si state=start)
      bytes=<n>          — taille totale du lot en octets (si state=start)
    """
    try:
        parts = " ".join(f"{k}={v}" for k, v in fields.items())
        print("@@PROGRESS " + parts, flush=True)
    except Exception:
        pass


def _sum_sizes(paths):
    """Somme des tailles (octets) des chemins existants. Ignore les erreurs
    (fichier disparu entre-temps) — la somme reste indicative."""
    total = 0
    for p in paths:
        try:
            total += os.path.getsize(p)
        except OSError:
            pass
    return total


def _cli_local_args(local_paths):
    """Prépare les arguments de chemin local pour le CLI : (cwd, [noms]).

    POURQUOI un répertoire de travail plutôt qu'un chemin absolu.
    Le CLI applique une expansion de motif (glob) sur ses arguments locaux dès
    qu'ils contiennent { } [ ] * ? — et sa bibliothèque glob **écarte par
    principe tout composant commençant par un point**. Un chemin comme
    `…/[.]app/data/.backup/X` échoue donc en « No paths matched »
    alors que le fichier existe : les crochets font basculer le chemin en mode
    motif, et `.backup` cesse d'y correspondre. Aucun échappement ne corrige
    cela (vérifié : échapper le point n'y change rien), et `filesystem upload`
    n'offre aucune option pour désactiver l'expansion.

    Solution validée en production : lancer le CLI DEPUIS le dossier parent et
    ne lui passer que les NOMS. Le chemin transmis ne contient alors plus aucun
    séparateur, donc plus aucun composant caché à faire correspondre. Le nom
    lui-même reste échappé — un nom à métacaractères passe très bien tant
    qu'aucun composant caché ne le suit (vérifié : « a[]]b.txt » et
    « c[[]d.txt » sont acceptés).

    Le répertoire de travail est passé via `subprocess(cwd=…)` : il n'affecte
    QUE le processus lancé, jamais le répertoire courant du moteur. Un
    `os.chdir` serait un état global partagé — écarté délibérément.

    Appliqué SYSTÉMATIQUEMENT, pas seulement en présence d'un métacaractère :
    une branche conditionnelle serait rarement empruntée, donc rarement testée.

    Tous les chemins d'un même appel proviennent du même dossier (upload_batch
    n'est appelé qu'avec le contenu d'un seul dossier). Par prudence, si ce
    n'était pas le cas, on retombe sur les chemins absolus échappés.
    """
    dirs = {os.path.dirname(p) for p in local_paths}
    if len(dirs) != 1:
        return None, [_glob_escape_local_path(p) for p in local_paths]
    parent = dirs.pop()
    return parent, [_glob_escape_local_path(os.path.basename(p)) for p in local_paths]


def _relist_after_upload(remote_parent):
    """Relire le dossier Proton qui vient de recevoir un envoi, pour que la
    mémoire des nœuds (syncdb) tienne les identifiants qu'il porte MAINTENANT.

    En mode « Remplacer », le CLI met l'ancien fichier à la corbeille et en crée
    un nouveau, sous un autre identifiant. Sans relecture, la base gardait
    l'ancien : la sonde voyait ensuite cet ancien fichier partir à la corbeille,
    le croyait encore à sa place, et signalait « Retiré de Proton » un fichier
    que le moteur venait lui-même de remplacer (constaté en production).

    Une relecture ratée n'est pas un échec de l'envoi : les fichiers sont
    montés ; seule la mémoire des nœuds attend la prochaine lecture du dossier.
    Renvoie la relecture (un RemoteListing), ou None si elle a levé."""
    try:
        return get_remote_listing(remote_parent, verbose=False)
    except Exception:
        return None


def upload_batch(local_paths, remote_parent, dry_run=False, verbose=False,
                 conflict_mode="replace", relist=True):
    """Retourne True si tout s'est bien passé (y compris si la liste est vide ou en
    dry-run), False en cas d'échec d'upload.

    Sur échec du LOT : le CLI ne rapporte qu'un compteur (« N item(s) failed »)
    sans nommer le fautif. On ISOLE donc (option #1) : on relit le distant pour
    savoir ce qui est bien monté, puis on ré-essaie individuellement CE qui manque
    encore. Les fichiers déjà montés par le lot sont sautés (pas de renvoi inutile).
    Chaque échec résiduel est nommé précisément (chemin + raison du CLI), affiché
    ET consigné dans le journal dédié (option #2). Un fichier qui repasse au
    ré-essai individuel est réellement monté (pas juste diagnostiqué).

    ``relist`` : après un envoi réel, le dossier Proton est relu pour que la
    mémoire des nœuds suive (voir _relist_after_upload). L'appelant qui envoie
    un fichier à la fois dans un même dossier passe False et relit le dossier
    une seule fois, à la fin."""
    if not local_paths:
        return True
    if dry_run:
        for p in local_paths:
            print(_("    [DRY-RUN] would upload: {p}").format(p=p))
        # Pas un envoi : files_uploaded reste réservé aux transferts réels.
        _RUN.add("files_would_upload", len(local_paths))
        return True
    # Chemins locaux : NOMS seuls + répertoire de travail (cf. _cli_local_args).
    # Les métacaractères du nom restent échappés ; c'est le fait de ne plus
    # transmettre de séparateur qui neutralise le problème des composants cachés.
    cwd, names = _cli_local_args(local_paths)
    # « -- » = fin des options. Les noms sont passés SEULS (cf. _cli_local_args) :
    # un nom qui commence par « - » (« -1_-7.xwmc ») était lu comme une option et
    # le CLI refusait l'envoi (« Unknown option »), à chaque passage. Après « -- »,
    # tout est pris pour un chemin. Vérifié sur le CLI 0.8.0, qui recommande
    # lui-même cette forme dans son message d'erreur.
    cmd = ["filesystem", "upload",
           "-f", file_conflict_flag(conflict_mode), "-d", "merge"]
    # Vignettes désactivées dans la Configuration : l'option va AVANT « -- »,
    # sinon le CLI la prendrait pour un nom de fichier.
    if _skip_thumbnails_setting():
        cmd.append("--skip-thumbnails")
    cmd += ["--"] + names + [remote_parent]
    # Progression (Temps 1) : signaler le lot en cours (nb de fichiers + taille
    # totale) AVANT l'envoi groupé, puis la fin APRÈS. Le GUI affiche un indicateur
    # discret « Envoi en cours — N fichiers, X Go » pendant ce temps.
    #
    # NOTE : le suivi PAR FICHIER (pourcentage intra-fichier) a été évalué puis
    # écarté. Le CLI n'émet son pourcentage que vers un vrai terminal (TTY) ; dès
    # que sa sortie est lue via un pipe (ce que fait forcément le moteur), il
    # supprime la progression. La capter exigerait un pseudo-terminal (pty) au
    # parsing fragile — disproportionné tant que le CLI n'offre pas d'option de
    # progression machine-lisible. Voir CONTEXTE.md.
    stall_minutes, max_kills = _stall_settings()
    if _stall_giving_up(remote_parent, max_kills):
        print(_("    ⏭  {p} skipped this pass: the last {n} attempt(s) froze. "
                "It will be tried again next pass.").format(
                    p=remote_parent, n=max_kills))
        _stall_reset(remote_parent)
        _RUN.add("folders_stall_skipped")
        return False
    _emit_progress(state="start", files=len(local_paths), bytes=_sum_sizes(local_paths))
    _nodes_sending(remote_parent)
    try:
        res = run_cli_watched(cmd, stall_minutes=stall_minutes, cwd=cwd)
    finally:
        _emit_progress(state="done")
    if getattr(res, "stalled", False):
        _stall_record(remote_parent)
        # Le lot a été coupé : on ne sait pas ce qui est monté. On compte les
        # fichiers comme non aboutis pour que le passage ne sorte pas en 0.
        _RUN.add("files_failed", len(local_paths))
        return False
    if res.returncode == 0:
        _stall_reset(remote_parent)
        _RUN.add("files_uploaded", len(local_paths))
        print(_("    ✅ {n} file(s) sent to {p}").format(n=len(local_paths), p=remote_parent))
        if verbose and res.stdout.strip():
            print("      " + res.stdout.strip().replace("\n", "\n      "))
        if relist:
            _relist_after_upload(remote_parent)
        return True

    # ── Le lot a échoué : isolation par fichier (option #1) ────────────────
    print(_("    ⚠  Batch upload to {p} reported a failure — isolating the "
            "culprit file(s)…").format(p=remote_parent))
    if verbose and res.stdout.strip():
        print("      " + res.stdout.strip().replace("\n", "\n      "))

    # Relire le distant : ce qui y est déjà, AVEC LE BON CONTENU, a réussi dans
    # le lot -> inutile de le renvoyer. On ne ré-essaie QUE ce qui manque encore.
    # La taille seule ne le prouve pas : l'ancien fichier de même taille serait
    # pris pour le remplacement réussi, et le dossier mis au cache sur cette foi.
    # needs_upload compare donc le SHA1 (ou la date, faute de SHA1 distant).
    remote_after = get_remote_listing(remote_parent, verbose=False)
    if not remote_after.ok:
        # Sans relecture fiable, tout paraîtrait manquant et on renverrait un par
        # un des fichiers déjà montés par le lot. On préfère échouer proprement :
        # en temps réel le marqueur est conservé et le dossier repassera au cycle
        # suivant ; en planifié, au prochain passage.
        print(_("    ⚠  Could not re-read {p} after the batch — nothing re-sent, "
                "this folder will be retried later.").format(p=remote_parent))
        _RUN.add("folders_listing_failed")
        return False
    failures = []
    recovered = 0
    no_thumb = 0
    vanished = 0
    for p in local_paths:
        # Fichier disparu AVANT même de tenter l'upload (supprimé/déplacé entre le
        # listing et maintenant) : bénin, on l'ignore silencieusement (pas un échec,
        # rien au journal, le dossier pourra se mettre en cache).
        if not os.path.exists(p):
            vanished += 1
            _RUN.add("files_vanished")
            if verbose:
                print(_("      – vanished before upload (deleted meanwhile), skipped: {p}").format(p=p))
            continue
        info = remote_after.get(os.path.basename(p))
        if not needs_upload(p, info, verbose=False):
            _RUN.add("files_uploaded")
            continue   # déjà monté correctement par le lot
        ok, why = _upload_one(p, remote_parent, conflict_mode=conflict_mode)
        if not ok and _is_vanished_error(why):
            # Disparu PENDANT l'upload (course avec une suppression concurrente) :
            # bénin aussi. À NE PAS confondre avec un fichier présent mais corrompu.
            vanished += 1
            _RUN.add("files_vanished")
            if verbose:
                print(_("      – vanished during upload (deleted meanwhile), skipped: {p}").format(p=p))
            continue
        if not ok and _is_thumbnail_error(why):
            # Auto-récupération ciblée (option #1) : l'échec vient de la VIGNETTE
            # (codec image manquant), pas de l'upload. On re-téléverse SANS vignette
            # -> le fichier est sauvegardé (sans aperçu Proton). Ne se déclenche
            # QUE sur cette signature ; les vrais échecs restent des échecs.
            print(_("      ⚠ thumbnail/codec issue — retrying without thumbnail: {p}").format(p=p))
            ok2, why2 = _upload_one(p, remote_parent, skip_thumbnails=True,
                                    conflict_mode=conflict_mode)
            if ok2:
                no_thumb += 1
                _RUN.add("files_uploaded")
                print(_("      ✓ uploaded WITHOUT thumbnail (no Proton preview): {p}").format(p=p))
                # Trace persistante de la raison (le journal doit la garder).
                log_failure(p, remote_parent, why, kind="NO-THUMB")
                continue
            why = why2   # échec réel même sans vignette -> on tombe dans le cas échec
            ok = False
        if ok:
            recovered += 1
            _RUN.add("files_uploaded")
            if verbose:
                print(_("      ✓ recovered on individual retry: {p}").format(p=p))
        else:
            failures.append(p)
            _RUN.add("files_failed")
            print(_("    ❌ upload failed: {p}").format(p=p))
            print(_("    ❌   reason: {e}").format(
                e=_failure_reason(why) or _("(no message from the CLI)")))
            log_failure(p, remote_parent, why)   # le journal garde TOUT le texte

    # La relecture faite avant les ré-essais tient déjà ce que le lot a monté ;
    # ce que les ré-essais ont monté ensuite demande une nouvelle lecture.
    if relist and (recovered or no_thumb):
        _relist_after_upload(remote_parent)
    if recovered:
        print(_("    ✅ {n} file(s) recovered on individual retry.").format(n=recovered))
    if no_thumb:
        print(_("    ⚠  {n} file(s) uploaded WITHOUT thumbnail (image format needs an "
                "OS codec — saved anyway, logged in {log}).").format(n=no_thumb, log=FAILURES_LOG))
    if vanished:
        print(_("    – {n} file(s) vanished (deleted meanwhile) — skipped, not a failure.").format(n=vanished))
    if failures:
        # Tag STABLE, hors traduction : le GUI le détecte pendant le passage.
        # Le code de sortie 5 dit la même chose à la fin du processus ; le tag
        # reste, pour qu'un amorçage encore à l'écran nomme les fichiers.
        print("[upload-failed] " + _(
            "    ❌ {n} file(s) still failing (see the failures log: {log}).").format(
            n=len(failures), log=FAILURES_LOG))
        return False
    # Tout a fini par passer (le lot échouait mais chaque fichier monte seul, ou a
    # légitimement disparu). Les fichiers disparus ne bloquent pas la complétude.
    return True


def remote_trash(remote_path, permanent=False, dry_run=False):
    """Envoie un élément distant à la CORBEILLE Proton. Retourne True si OK.

    `permanent` est CONSERVÉ mais N'EST PLUS HONORÉ — la suppression définitive
    n'est plus réalisable de façon fiable avec le CLI (voir ci-dessous). Le
    paramètre reste pour que les mappings réglés en "permanent" continuent de
    fonctionner (ils suppriment, vers la corbeille) plutôt que d'échouer : une
    sauvegarde ne s'interrompt pas sur un réglage devenu indisponible.

    POURQUOI (diagnostiqué le 20 septembre, CLI 0.8.0) :
      `filesystem delete <chemin d'origine>` est désormais REFUSÉ — « You can
      permanently delete items only from trash. Trash your files first. » Le
      CLI exige de passer par la section `/trash`, où l'élément n'est plus
      désigné que par son NOM : `/trash/<nom>`. Or ce nom n'est PAS unique —
      une arborescence en contient des dizaines d'identiques (__pycache__,
      README.md…). Testé : deux fichiers homonymes mis à la corbeille, puis
      deux `delete /trash/doublon.txt` successifs ont réussi l'un après
      l'autre, SANS qu'on puisse savoir lequel partait en premier.
      `filesystem trash -j` rend bien l'uid du nœud, mais `delete` ne l'accepte
      ni seul ni sous `/trash/<uid>`.

      Supprimer par nom reviendrait donc à risquer d'effacer DÉFINITIVEMENT un
      élément que l'utilisateur avait lui-même mis à la corbeille en comptant
      le restaurer. Inacceptable sur un logiciel de sauvegarde : on met à la
      corbeille, qui reste réversible.
    """
    if dry_run:
        print(f"    [DRY-RUN] " + _("would move to trash") + f" : {remote_path}")
        return True
    res = run_cli(["filesystem", "trash", remote_path])
    if res.returncode != 0:
        print(_("    ❌ trash of {p} failed: {e}").format(p=remote_path, e=res.stderr.strip()))
        _RUN.add("trash_failed")
        return False
    print(f"    🗑  " + _("sent to trash") + f" : {remote_path}")
    _RUN.add("items_trashed")
    _nodes_forget(remote_path)
    return True


def _cli_failure_reason(res):
    """Reason of a failed CLI call: stderr, else the last stdout line."""
    for stream in (res.stderr, res.stdout):
        lines = [line.strip() for line in (stream or "").splitlines() if line.strip()]
        if lines:
            return lines[-1]
    return ""


def remote_rename(remote_path, new_name, dry_run=False):
    """Rename a Proton item in place. Returns True if it worked.

    The real CLI (0.9.0) refuses an existing name with exit 1 and replaces
    nothing. The name goes after `--`, so one that starts with `-` is not read
    as an option."""
    if dry_run:
        print("    [DRY-RUN] " + _("would rename on Proton: {p} -> {n}").format(
            p=remote_path, n=new_name))
        return True
    res = run_cli(["filesystem", "rename", "--", remote_path, new_name])
    if res.returncode != 0:
        print(_("    ❌ rename of {p} to {n} failed: {e}").format(
            p=remote_path, n=new_name, e=_cli_failure_reason(res)))
        _RUN.add("rename_failed")
        return False
    _nodes_move(remote_path, remote_path.rstrip("/").rsplit("/", 1)[0]
                + "/" + new_name)
    return True


def remote_move(remote_paths, target_parent, dry_run=False):
    """Move Proton items into an existing folder. Returns True if all moved.

    The real CLI (0.9.0) answers exit 0 for an item whose name already exists
    in the target and prints a line starting with a cross mark instead; that
    item is not moved and nothing is replaced. Such a line counts as a failure."""
    if dry_run:
        for path in remote_paths:
            print("    [DRY-RUN] " + _("would move on Proton: {p} -> {t}").format(
                p=path, t=target_parent))
        return True
    res = run_cli(["filesystem", "move", "--", *remote_paths, target_parent])
    refused = [line.strip() for line in (res.stdout or "").splitlines()
               if line.strip().startswith("\u274c")]
    if res.returncode != 0 or refused:
        reason = refused[-1] if refused else _cli_failure_reason(res)
        print(_("    ❌ move into {t} failed: {e}").format(t=target_parent, e=reason))
        _RUN.add("move_failed")
        # Ce qui a bougé ou non n'est pas sûr : on oublie les éléments
        # concernés ; le prochain listing de chaque dossier les réinscrira.
        for path in remote_paths:
            _nodes_forget(path)
        return False
    for path in remote_paths:
        _nodes_move(path, target_parent.rstrip("/") + "/"
                    + path.rstrip("/").rsplit("/", 1)[-1])
    return True


def _count_remote_recursive(remote_path, limit=None):
    """Compte récursivement le nombre d'éléments (fichiers + dossiers) sous un
    dossier distant. Sert à journaliser l'ampleur d'une suppression de dossier
    orphelin, et au garde-fou de masse. `limit` : on s'arrête dès que le total
    l'atteint (le garde-fou n'a pas besoin du compte exact au-delà) ; le
    résultat vaut alors au moins `limit`."""
    listing = get_remote_listing(remote_path)
    if not listing.ok:
        # Lecture impossible : on NE PEUT PAS annoncer « 0 élément » — ce serait
        # minimiser une action destructrice, exactement ce qu'un avertissement ne
        # doit jamais faire. On renvoie None = « non mesuré », et l'appelant le
        # dit tel quel. La suppression, elle, reste légitime : la cible a été vue
        # dans le listing du PARENT, qui a réussi (sinon aucun orphelin n'aurait
        # été identifié et on ne serait pas ici).
        return None
    total = 0
    for name, info in listing.items():
        total += 1
        if info.get("type") == "folder":
            sub = _count_remote_recursive(
                remote_path.rstrip("/") + "/" + name,
                None if limit is None else limit - total)
            if sub is None:
                return None      # une branche non mesurée rend le total faux
            total += sub
        if limit is not None and total >= limit:
            break
    return total


def _mass_delete_refusal(remote_folder, remote_items, orphans, max_min, max_ratio):
    """Garde-fou de masse pour UN dossier distant. Retourne None si les
    suppressions passent, sinon (n, t) : n éléments partiraient à la corbeille
    sur t présents sous ce dossier sur Proton (t None : non mesuré).

    Un dossier orphelin pèse lui-même PLUS tout ce qu'il contient sur Proton,
    des deux côtés du ratio : sinon un dossier supprimé localement (200 photos)
    ne comptait que pour 1 et passait, alors qu'un dossier vidé était arrêté.
    Un dossier orphelin qu'on ne peut pas mesurer est refusé : on ne sait pas
    ce qu'il emporterait. Les dossiers conservés ne sont comptés que tant que
    le total peut encore changer le verdict."""
    def weight(name, info, limit=None):
        if info.get("type") != "folder":
            return 1
        sub = _count_remote_recursive(remote_folder.rstrip("/") + "/" + name, limit)
        return None if sub is None else 1 + sub

    n = 0
    for name, info in orphans:
        w = weight(name, info)
        if w is None:
            return n + 1, None
        n += w
    if n == 0 or n < max_min:
        return None
    # Refus tant que n / t > ratio, soit t < n / ratio : au-delà, inutile de
    # compter davantage (un gros dossier voisin n'est pas listé en entier).
    stop = None if max_ratio <= 0 else int(n / max_ratio) + 1
    t = n
    orphan_names = {name for name, _info in orphans}
    for name, info in remote_items.items():
        if name in orphan_names:
            continue
        w = weight(name, info, None if stop is None else max(stop - t, 1))
        t += 1 if w is None else w      # non mesuré : compte pour lui seul (prudent)
        if stop is not None and t >= stop:
            return None
    return (n, t) if n / t > max_ratio else None


def delete_orphans(local_dir, remote_folder, remote_items, local_names,
                   delete_mode="trash", dry_run=False, verbose=False,
                   delete_opts=None):
    """Supprime sur Proton les éléments présents dans `remote_items` mais absents
    localement (`local_names`). Les dossiers orphelins sont supprimés en entier
    (Proton gère la récursion via trash/delete sur le dossier).

    `delete_mode` : "trash" (corbeille) ou "permanent" (définitif).
    Retourne (n_supprimés, n_échecs) — n_supprimés compte aussi les éléments qui
    SERAIENT supprimés en dry-run. n_échecs > 0 signifie qu'au moins un orphelin
    est TOUJOURS présent sur Proton : l'appelant ne doit alors PAS marquer le
    dossier comme réconcilié (delete_synced), sinon l'orphelin ne serait plus
    jamais re-détecté tant que le contenu local ne change pas.
    """
    permanent = (delete_mode == "permanent")
    n_deleted = 0
    n_failed = 0
    opts = delete_opts or {}
    # Un nom exclu sur CE mapping reste sur Drive seulement sous "keep" :
    # voir _keep_excluded_remote.

    orphans = []
    for name, info in remote_items.items():
        if name in local_names:
            continue  # existe encore localement -> on garde
        if _keep_excluded_remote(name, opts):
            if verbose:
                print(_("    kept (excluded): {p}").format(
                    p=remote_folder.rstrip("/") + "/" + name))
            continue
        orphans.append((name, info))

    # Garde-fou de masse ÉTEINT (défaut, ou --allow-mass-delete) : aucun refus.
    # Allumé : trop d'orphelins d'un coup dans CE dossier -> on n'envoie rien à
    # la corbeille ici. Compté dans deletions_refused (code 5), et n_échecs > 0
    # empêche delete_synced : le passage suivant regarde de nouveau.
    # Un dossier autorisé par --allow-mass-delete-in (relance proposée par
    # l'éditeur après un refus) n'est pas vérifié ; les autres le restent.
    if (opts.get("mass_delete_guard") and orphans
            and remote_folder.rstrip("/") not in opts.get("mass_delete_allowed_in", ())):
        max_min = opts.get("max_delete_min", 20)
        max_ratio = opts.get("max_delete_ratio", 0.5)
        refused = _mass_delete_refusal(remote_folder, remote_items, orphans,
                                       max_min, max_ratio)
        if refused is not None:
            n, t = refused
            if t is None:
                print("  ⚠  [delete-guard] " + _(
                    "refusing to trash in {p}: the size of an orphan folder could "
                    "not be measured; nothing deleted there. To empty it on "
                    "purpose: “▶ Run sync” with “Propagate deletions”, then "
                    "“Allow this run”.").format(
                        p=remote_folder))
            else:
                print("  ⚠  [delete-guard] " + _(
                    "refusing to trash {n} of {t} remote item(s) in {p} "
                    "(limit: at least {m} and more than {r:.0%}); nothing deleted there. "
                    "To empty it on purpose: “▶ Run sync” with “Propagate "
                    "deletions”, then “Allow this run”.").format(
                        n=n, t=t, p=remote_folder, m=max_min, r=max_ratio))
            # Ligne machine (non traduite, comme @@PROGRESS) : l'éditeur y lit
            # le dossier refusé pour proposer une relance limitée à ce dossier.
            print(f"@@DELETE-GUARD\t{n}\t{'' if t is None else t}\t"
                  f"{remote_folder.rstrip('/')}", flush=True)
            _RUN.add("deletions_refused")
            return 0, len(orphans)

    for name, info in orphans:
        remote_path = remote_folder.rstrip("/") + "/" + name
        rtype = info.get("type")
        if rtype == "folder":
            # Dossier entier disparu localement : on le supprime en entier.
            if verbose:
                n_sub = _count_remote_recursive(remote_path)
                if n_sub is None:
                    # ⚠ : seul repère du filtre « Erreurs seules » qui tienne
                    # dans toutes les langues (le mot « failed » n'est ni
                    # traduit pareil, ni cherché après le « : »).
                    print(_("    ⚠  (orphan folder: {n} — size not measured, "
                            "listing failed)").format(n=name))
                else:
                    print(_("    (orphan folder: {n} — ~{c} remote element(s))").format(
                        n=name, c=n_sub))
            if remote_trash(remote_path, permanent=permanent, dry_run=dry_run):
                n_deleted += 1
            else:
                n_failed += 1
        else:
            if remote_trash(remote_path, permanent=permanent, dry_run=dry_run):
                n_deleted += 1
            else:
                n_failed += 1
    return n_deleted, n_failed


def _delete_guard_ok(source_path, source_kind, verbose=False):
    """Vérifie via mount_check qu'une suppression est sûre pour cette source.
    Retourne (ok, raison). Si mount_check est absent, refuse par prudence."""
    if not _HAS_MOUNT_CHECK:
        return False, _("module mount_check.py missing (place it next to "
                        "proton_sync.py)")
    return mount_check.source_is_safe_for_delete(source_path, source_kind, verbose=verbose)


# Durée (s) pendant laquelle un verdict « montage sain » est réutilisé entre deux
# dossiers : detect_source_kind relit /proc/mounts, trop lourd à chaque dossier.
_MOUNT_RECHECK_TTL = 5.0


def build_delete_opts(mapping, guard_path, global_ex=None, allow_mass_delete=False,
                      verbose=False):
    """Options de suppression d'UN mapping pour sync_folder et delete_orphans.

    Re-contrôle du montage (`delete_guard`, avec verrou `mount_lost` valable
    pour tout le passage du mapping). Seul un verdict positif est mémorisé.

    excluded_remote : la clé absente vaut "prune" : la copie distante d'un nom
    exclu part à la corbeille (le nettoyage d'aujourd'hui). "keep" est un choix
    explicite et ne concerne que les exclusions écrites sur CE mapping. Les
    exclusions globales sont transmises à part : un nom qu'elles couvrent est
    toujours envoyé à la corbeille. Une valeur inconnue vaut "prune" et prévient.

    Garde-fou de masse (`mass_delete_guard`) : allumé par défaut. Seuils
    globaux seulement (Configuration). `allow_mass_delete` : True le coupe pour
    tout le passage (--allow-mass-delete) ; un ensemble de dossiers distants le
    coupe pour ces dossiers seulement (--allow-mass-delete-in).
    """
    source_kind = mapping.get("source_kind")
    cache_state = {"ok_until": 0.0}

    def delete_guard():
        # Seul un verdict POSITIF est mémorisé ; un refus est toujours revérifié.
        if time.monotonic() < cache_state["ok_until"]:
            return True, ""
        ok, raison = _delete_guard_ok(guard_path, source_kind, verbose=verbose)
        if ok:
            cache_state["ok_until"] = time.monotonic() + _MOUNT_RECHECK_TTL
        return ok, raison

    mode = mapping.get("excluded_remote", "prune")
    if mode not in ("keep", "prune"):
        print(_("  ⚠  Unknown excluded_remote value {v!r} — using \"prune\".").format(v=mode))
        mode = "prune"
    ex = mapping.get("exclusions") or {}
    opts = {
        "delete_guard": delete_guard,
        "mount_lost": False,
        "excluded_remote": mode,
        "mapping_exclusions": Exclusions(ex.get("names"), ex.get("patterns")),
        "global_exclusions": global_ex if global_ex is not None else Exclusions(),
        "mass_delete_guard": False,
    }
    if allow_mass_delete is True or not _HAS_CONFIG or not appconfig.mass_delete_guard():
        return opts
    opts.update({
        "mass_delete_guard": True,
        "max_delete_min": appconfig.max_delete_min(),
        "max_delete_ratio": appconfig.max_delete_ratio(),
        "mass_delete_allowed_in": frozenset(
            p.rstrip("/") for p in (allow_mass_delete or ())),
    })
    return opts


def _hold_arrival_conflicts(mappings):
    """Retient les suppressions des mappings dont le dossier d'arrivée sur
    Proton est le même que celui d'un autre mapping, en contient un, ou se
    trouve dans celui d'un autre (les deux mappings de chaque paire).

    Avec les suppressions propagées, le moteur met à la corbeille tout ce qui,
    sur Proton, n'a pas d'équivalent dans la source du mapping : il jetterait
    donc le contenu de l'autre mapping (démontré sur le faux Drive). Les
    fichiers continuent d'être envoyés ; seul ce geste est retenu, pour tout
    le passage. Le réglage du fichier n'est pas modifié : la retenue ne vaut
    qu'en mémoire, et cesse d'elle-même quand le conflit est corrigé.

    Calculé sur la liste COMPLÈTE du fichier, avant toute restriction
    (--only-source, --reset-source, --subpath) : un mapping traité seul reste
    en conflit avec ceux qu'on ne traite pas.

    Retourne {id(mapping): (source de l'autre, dossier d'arrivée, allow_delete
    d'origine, même dossier ?, None)} pour chaque mapping retenu ; la 5e place
    porte l'autre fichier quand le conflit vient d'un autre fichier en service
    (_hold_cross_file_conflicts)."""
    held = {}
    if not _HAS_MAPPING_KEYS:
        for m in mappings:
            if isinstance(m, dict) and m.get("allow_delete"):
                m["allow_delete"] = False
        return held
    for i, j in mapping_keys.deletion_holds(mappings).items():
        m, other = mappings[i], mappings[j]
        mine = mapping_keys.arrival_folder(m)
        same = mapping_keys.conflict_kind(mine, mapping_keys.arrival_folder(other)) == "same"
        held[id(m)] = (other.get("source", "?"), mine,
                       bool(m.get("allow_delete")), same, None)
        m["allow_delete"] = False
    return held


def _hold_sync_conflicts(mappings, sync_mappings, held):
    """Retient les suppressions des mappings à sens unique qui chevauchent un
    mapping deux sens du même fichier (les six relations de
    mapping_keys.sync_mapping_conflicts), même règle que _hold_arrival_conflicts :
    en mémoire seulement, pour tout le passage, le vidage distant est refusé
    pour eux. Le mapping deux sens, lui, est écarté par twoway.plan.

    Complète `held` (6e place : True, conflit avec un mapping deux sens)."""
    if not _HAS_MAPPING_KEYS or not sync_mappings:
        return
    for i, (twoway_m, _reason, _detail) in mapping_keys.upload_sync_holds(
            mappings, sync_mappings).items():
        m = mappings[i]
        if id(m) in held:
            continue
        held[id(m)] = (twoway_m.get("source", "?"), mapping_keys.arrival_folder(m),
                       bool(m.get("allow_delete")), False, None, True)
        m["allow_delete"] = False


def _running_mappings_files():
    """Fichiers de mappings des services en service : celui de la planification
    et celui du temps réel (None quand le service est absent ou désactivé). Lus
    par le gestionnaire du temps réel, jamais réimplémentés ici. Lève ImportError
    si un gestionnaire manque (toute autre erreur remonte aussi)."""
    import realtime_manager
    return realtime_manager.services_mappings_files()


def _hold_cross_file_conflicts(config_path, mappings, held, sync_mappings=(),
                               blocked=None):
    """Même retenue que _hold_arrival_conflicts, mais contre les mappings des
    AUTRES fichiers en service (planification, temps réel) : un mapping d'un
    fichier et un mapping de l'autre qui arrivent dans le même dossier du
    Drive, ou l'un dans l'autre, se mettraient à la corbeille l'un l'autre.

    Seuls les fichiers réellement en service comptent, et seulement s'ils
    diffèrent du fichier traité : avec un seul fichier pour les deux services,
    rien n'est lu. Le même mapping présent dans les deux fichiers (même source,
    même destination, mêmes exclusions effectives) n'est pas un conflit. Un
    autre fichier absent ou illisible ne peut rien exécuter : il est ignoré.
    Si les fichiers en service ne peuvent pas être connus (gestionnaire absent,
    erreur en le chargeant), on ne peut pas savoir : toutes les suppressions
    sont refusées, comme sans mount_check.

    Les entrées "sync_mappings" de l'autre fichier comptent aussi : un mapping
    à sens unique de ce fichier qui en chevauche un voit ses suppressions
    retenues (6e place de `held` : True), et un mapping deux sens de ce
    fichier qui chevauche un mapping quelconque de l'autre fichier n'est pas
    lancé : il est consigné dans `blocked` ({id(mapping deux sens): (raison,
    autre mapping, détail, autre fichier)}), que twoway.run_pass applique.

    Complète `held` (mêmes entrées, l'autre fichier en 5e position) et
    retourne False seulement si le contrôle n'a pas pu se faire."""
    try:
        running = _running_mappings_files()
    except Exception:  # module absent, ou erreur inattendue en le chargeant
        for m in mappings:
            if isinstance(m, dict) and m.get("allow_delete"):
                m["allow_delete"] = False
        return False
    if not _HAS_MAPPING_KEYS:
        return False
    others = mapping_keys.other_running_files(config_path, running)
    if not others:
        return True
    mine = mapping_keys.read_mappings_document(config_path)
    if mine is None:
        return True
    _maps, global_mine = mine
    for other_path in others:
        doc = mapping_keys.read_mappings_document(other_path)
        if doc is None:
            continue
        theirs, global_theirs = doc
        theirs_sync = mapping_keys.read_sync_mappings(other_path)
        if theirs_sync:
            for i, (twoway_m, _r, _d) in mapping_keys.upload_sync_holds(
                    mappings, theirs_sync).items():
                m = mappings[i]
                if id(m) in held:
                    continue
                held[id(m)] = (twoway_m.get("source", "?"),
                               mapping_keys.arrival_folder(m),
                               bool(m.get("allow_delete")), False, other_path, True)
                m["allow_delete"] = False
        if blocked is not None:
            pool = list(theirs) + mapping_keys.runnable_sync_mappings(theirs_sync)
            for t in mapping_keys.runnable_sync_mappings(sync_mappings):
                if id(t) in blocked:
                    continue
                for o in pool:
                    hit = mapping_keys.sync_overlap(t, o)
                    if hit:
                        blocked[id(t)] = (hit[0], o, hit[1], other_path)
                        break
        for i, j, kind, folder, _f in mapping_keys.cross_conflicts(
                mappings, global_mine, theirs, global_theirs):
            m = mappings[i]
            if id(m) in held:
                continue
            held[id(m)] = (theirs[j].get("source", "?"), folder,
                           bool(m.get("allow_delete")), kind == "same", other_path)
            m["allow_delete"] = False
    return True


def _check_destinations(mappings, cache, config_path, dry_run=False,
                        verbose=False, use_probe=True):
    """Vérifie, avant d'envoyer quoi que ce soit, que le dossier Proton de
    chaque mapping DOSSIER à sens unique est toujours en place : présent, hors
    de la corbeille, à son chemin. Le cache saute les dossiers inchangés sans
    appeler le CLI : sans cette vérification, une destination supprimée ou
    déplacée sur Proton passait inaperçue, et le premier dossier hors cache
    l'aurait recréée en silence à l'ancien endroit.

    C'est la sonde d'événements qui vérifie (``events stream`` : un appel pour
    tous, sans rien lire du contenu ; le même appel lit le flux d'événements de
    leurs volumes et tient à jour, dans la base, l'image de Proton — sauf en
    essai à blanc). Sans sonde utilisable, les mappings
    passent comme avant, non vérifiés — sauf ceux déjà marqués ♻, qui restent
    refusés tant que la marque tient. ``use_probe`` False : la marque seule
    (passage du temps réel sur un sous-dossier : c'est la relève de 30 s,
    --twoway-poll, qui interroge la sonde et tient la marque à jour).

    Renvoie {source normalisée: ligne à afficher} pour les mappings refusés ;
    la ligne s'affiche sous l'en-tête du mapping."""
    folders = [m for m in mappings
               if isinstance(m, dict) and m.get("type") == "folder"
               and m.get("source") and m.get("dest_parent")]
    if not folders:
        return {}
    try:
        import twoway_events
    except Exception:       # module absent : comme avant, sans vérification
        return {}
    results, reason = {}, None
    if use_probe:
        results, reason = twoway_events.check_destinations(
            folders, config_path, dry_run=dry_run)
        if reason == twoway_events.NOT_INSTALLED:
            if verbose:
                print("   ℹ " + _("Destination check inactive: the events probe "
                                  "is not installed."))
        elif reason:
            print("   ⚠  " + _("Destination check inactive for this pass: {r}. "
                               "The one-way mappings run unchecked.").format(
                                   r=reason))
    return _apply_destination_checks(folders, results, cache, dry_run=dry_run)


def _apply_destination_checks(folders, results, cache, dry_run=False,
                              quiet=False):
    """Tire les conséquences de la vérification de la sonde pour les mappings
    dossier ``folders`` : marque ♻ posée, levée, destination remplacée.
    Renvoie {source normalisée: ligne} des mappings refusés.

    ``quiet`` (relève du temps réel, toutes les 30 s) : une ligne n'est
    affichée que lorsque quelque chose change — marque nouvelle ou différente,
    dossier revenu, dossier remplacé — pour qu'une relève calme ne laisse
    aucune trace et qu'un même constat ne se répète pas."""
    import twoway_events
    refused = {}
    for m in folders:
        src = m["source"]
        key = os.path.normpath(src)
        remote = (m["dest_parent"].rstrip("/") + "/"
                  + os.path.basename(src.rstrip("/")))
        marked = cache.dest_missing(src, remote)
        res = results.get(key)
        if res is not None and res.ok:
            # Toute marque de ce mapping tombe, même celle d'une ancienne
            # destination (caduque depuis que la destination a changé).
            if not dry_run and cache.clear_dest_missing(src):
                cache.dirty = True
            if marked and not dry_run:
                print("  ℹ  [destination-back] " + _(
                    "{s}: its Proton folder {r} is in place again.").format(
                        s=src, r=remote))
            if res.replaced and not dry_run and cache.has_entries_under(src):
                cache.purge_subtree(src)
                if quiet:
                    # La relève ne fait pas de passage : le mapping repasse
                    # en ⏳ et attend une comparaison complète.
                    print("  ℹ  [destination-replaced] " + _(
                        "{s}: the original Proton folder {r} is gone and was "
                        "replaced by a new folder with the same name; this "
                        "mapping is compared again in full on the next "
                        "scheduled or manual pass, or with “Prime the "
                        "cache”.").format(s=src, r=remote))
                else:
                    print("  ℹ  [destination-replaced] " + _(
                        "{s}: the original Proton folder {r} is gone and was "
                        "replaced by a new folder with the same name; "
                        "everything is compared again on this pass, and what "
                        "is missing there is sent.").format(s=src, r=remote))
            continue
        if res is not None and res.missing:
            if (res.missing == "gone" and not marked
                    and not cache.knew_destination(src, remote)):
                continue    # mapping neuf : ce passage crée son dossier
            missing, now_at = res.missing, res.now_at
        elif marked:
            missing, now_at = marked.get("missing"), marked.get("now_at")
        else:
            continue
        refused[key] = "  ⚠  [destination-missing] " + twoway_events.describe_missing(
            src, remote, missing, now_at,
            _("Nothing was sent and nothing was recreated."))
        if quiet:
            if not marked or (marked.get("missing"), marked.get("now_at")) != (
                    missing, now_at):
                print(refused[key])
        if not dry_run:
            cache.set_dest_missing(src, remote, missing, now_at)
    if not dry_run:
        cache.save()
    return refused


def _print_arrival_holds(scope, held, delete):
    """Une ligne par mapping de la portée du passage dont les suppressions
    auraient été propagées et sont retenues."""
    if not delete:
        return
    for m in scope:
        info = held.get(id(m))
        if info and info[2] and len(info) > 5 and info[5]:
            if info[4]:
                text = _("deletions held for {s}: it overlaps the two-way mapping "
                         "{o}, in the mappings file {f}; files are still sent.")
            else:
                text = _("deletions held for {s}: it overlaps the two-way mapping "
                         "{o}; files are still sent.")
            print("  ⚠  [twoway-conflict] " + text.format(
                s=m.get("source", "?"), o=info[0], f=info[4]))
        elif info and info[2] and info[4]:
            if info[3]:
                text = _("deletions held for {s}: {o}, in the mappings file {f}, "
                         "puts its content in the same Proton folder, {r}; files "
                         "are still sent.")
            else:
                text = _("deletions held for {s}: its Proton folder {r} and the one "
                         "of {o}, in the mappings file {f}, are nested, one inside "
                         "the other; files are still sent.")
            print("  ⚠  [arrival-conflict] " + text.format(
                s=m.get("source", "?"), r=info[1], o=info[0], f=info[4]))
        elif info and info[2]:
            if info[3]:
                text = _("deletions held for {s}: {o} puts its content in the same "
                         "Proton folder, {r}; files are still sent.")
            else:
                text = _("deletions held for {s}: its Proton folder {r} and the one "
                         "of {o} are nested, one inside the other; files are still "
                         "sent.")
            print("  ⚠  [arrival-conflict] " + text.format(
                s=m.get("source", "?"), r=info[1], o=info[0]))



def _keep_excluded_remote(name, opts):
    """True : ce nom reste sur Drive bien qu'il n'existe plus localement.

    Clé absente, "prune", ou toute autre valeur : non. "keep" ne conserve un
    nom QUE s'il est exclu sur CE mapping et PAS par les exclusions globales
    (celles-ci nettoient toujours). Même règle pour delete_orphans et pour le
    passage deux sens (twoway.py)."""
    if opts.get("excluded_remote", "prune") != "keep":
        return False
    mapping_ex = opts.get("mapping_exclusions")
    global_ex = opts.get("global_exclusions")
    if name.lower().startswith(BUILTIN_EXCLUDED_PREFIX):
        return False
    return bool(mapping_ex and mapping_ex.is_excluded(name)
                and not (global_ex and global_ex.is_excluded(name)))



def _wipe_mapping_remote(mapping, dry_run=False, verbose=False):
    """Envoie à la CORBEILLE (jamais définitif, quel que soit delete_mode) le
    dossier distant d'un mapping, en préalable à une reconstruction (option de la
    réinitialisation). Retourne True si le distant est propre à l'issue (vidé ou
    déjà absent), False si le vidage a été refusé ou a échoué.

    Sécurité : conditionné par le MÊME garde-fou de montage que les suppressions.
    Le vidage précède le re-téléversement ; si la source locale n'est pas saine
    (non montée), on REFUSE — sinon on effacerait le distant sans pouvoir le
    reconstruire. Idempotent : si le dossier distant n'existe pas (déjà vidé, ou
    mapping jamais téléversé), c'est un no-op silencieux (pas une erreur)."""
    source = mapping["source"]
    ok, raison = _delete_guard_ok(source, mapping.get("source_kind"), verbose=verbose)
    if not ok:
        print(_("  ⛔ Remote wipe REFUSED (mount guard): {r}").format(r=raison))
        print(_("     Nothing deleted remotely — this mapping was NOT reset."))
        return False
    remote_folder = (mapping["dest_parent"].rstrip("/") + "/"
                     + os.path.basename(source.rstrip("/")))
    if not remote_exists(remote_folder):
        print(_("  ♻ No remote folder to wipe (already absent): {p}").format(p=remote_folder))
        return True
    print(_("  🗑  Wiping remote folder to TRASH: {p}").format(p=remote_folder))
    # Toujours corbeille (permanent=False) : état transitoire, filet si le
    # re-téléversement échoue. L'utilisateur purgera la corbeille lui-même après
    # avoir vérifié le succès.
    return remote_trash(remote_folder, permanent=False, dry_run=dry_run)


# ─────────────────────────────────────────────────────────────────────────────
#  Dossiers LOCAUX illisibles rencontrés pendant CE passage
# ─────────────────────────────────────────────────────────────────────────────
# Un dossier que le moteur n'arrive pas à lister (permissions changées à la
# source, ACL, montage) ne peut pas être analysé : son sous-arbre reste
# incomplet, la complétude ne remonte plus jusqu'à la racine du mapping, et le
# temps réel s'y trouve désactivé. Le moteur le DÉTECTAIT déjà et l'écrivait au
# journal — mais rien ne portait l'information après la fin du passage. Une
# fenêtre se ferme, un journal défile, et personne ne sait que la sauvegarde
# d'un sous-arbre ne se fait plus (constaté en production : 14 h avant qu'on
# s'en aperçoive).
#
# On collecte donc ces chemins pour les publier en fin de passage (health.json),
# à destination de l'interface et de l'indicateur de la barre des tâches.
#
# POURQUOI une liste de module et pas une valeur de retour : l'information naît
# au fond d'une récursion qui ne remonte qu'un booléen de complétude, et
# l'élargir se propagerait à toute la chaîne d'appel pour un besoin purement
# d'observation. Le moteur étant un processus NEUF à chaque passage, la liste
# n'a aucune durée de vie au-delà de lui.
_UNREADABLE = []


def _note_unreadable(local_dir, err):
    """Journalise ET mémorise un dossier local impossible à lister.

    L'étiquette `[unreadable]` est STABLE (hors traduction), comme
    `[upload-failed]` ou `[auth-failed]` : l'interface la repère dans le flux
    pendant un amorçage, et le consommateur temps réel dans la sortie du moteur.
    C'est le mécanisme déjà en place dans ce projet pour qu'un lecteur machine
    ne dépende jamais d'un texte traduit.

    DEUX lignes, volontairement : la première ne contient QUE l'étiquette et le
    chemin, donc un lecteur machine prend tout ce qui suit l'étiquette sans
    avoir à deviner où le chemin s'arrête dans une phrase traduite (le chemin
    peut contenir des espaces, des deux-points, n'importe quoi). La seconde
    porte la raison, pour l'humain, et peut être traduite librement."""
    print("  ❌ [unreadable] " + local_dir)
    print("     " + _("Could not read this folder: {e}").format(e=err))
    if local_dir not in _UNREADABLE:
        _UNREADABLE.append(local_dir)
        _RUN.add("folders_unreadable")


def _forget_completeness(cache, local_dir, dry_run):
    """Retire la marque « complet » d'un dossier qu'on n'a PAS pu lire.

    POURQUOI. Quand `os.scandir` échoue, le moteur ressort avant d'écrire quoi
    que ce soit : l'ancienne valeur `subtree_complete: True`, écrite au dernier
    passage réussi, survit telle quelle. Elle affirme alors « ce dossier et tout
    ce qu'il contient ont été vérifiés » à propos d'un dossier qu'on vient
    justement de ne pas pouvoir ouvrir.

    Ça n'avait pas de conséquence tant que le garde-fou temps réel ne consultait
    que le PARENT. Depuis qu'il consulte aussi la cible, un dossier illisible
    serait admis sur la foi de cette marque périmée — et si son contenu a
    beaucoup grossi pendant qu'il était illisible, le temps réel partirait dans
    le gros parcours que le garde-fou existe précisément pour éviter.

    Le prix : sur un échec PASSAGER (hoquet réseau sur un montage NFS), on
    efface une marque légitime et le prochain passage complet reparcourt ce
    sous-arbre. Coût en temps sur un passage, aucun risque pour les données —
    alors que l'inverse, faire confiance à une marque qu'on ne peut plus
    vérifier, en fait courir un.

    On ne touche ni à la signature ni à `delete_synced` : seule la complétude
    est remise en cause, parce que c'est la seule chose que cet échec
    contredit."""
    if cache is None or dry_run:
        return
    try:
        cache.mark_incomplete(local_dir)
    except Exception:
        pass   # observation seulement : ne doit jamais faire échouer un passage


def _take_unreadable():
    """Vide et retourne la liste des dossiers illisibles accumulés jusqu'ici.

    Appelée entre deux mappings dans la boucle principale : ce qui a été
    collecté depuis le dernier appel appartient au mapping qu'on vient de
    traiter."""
    found = list(_UNREADABLE)
    del _UNREADABLE[:]
    return found


def publish_health(per_mapping, full_pass):
    """Écrit l'état de santé du parc (HEALTH_FILE), à destination de l'interface
    et de l'indicateur de la barre des tâches.

    per_mapping : liste de (source, complete_ou_None, [dossiers illisibles]).
                  complete vaut None pour un mapping de type 'file', qui n'a pas
                  de notion de complétude de sous-arbre.
    full_pass   : True si CE passage a couvert TOUS les mappings du fichier.

    POURQUOI la distinction. Un passage restreint (--reset-source sur une
    sélection) n'a aucune vue sur les mappings qu'il n'a pas parcourus :
    réécrire le fichier entier effacerait ce qu'on sait d'eux. On FUSIONNE donc,
    en ne remplaçant que les entrées réellement observées. Un passage complet,
    lui, remplace tout — ce qui élague au passage les mappings supprimés depuis.

    Chaque entrée porte SON horodatage, pas un horodatage global : après un
    passage restreint, l'interface peut dire de quand date chaque constat.

    Jamais appelée en temps réel (--subpath) ni en dry-run : le premier ne voit
    qu'un sous-arbre, le second ne doit rien changer sur le disque.

    Best-effort : une panne d'écriture ici ne doit jamais faire échouer une
    sauvegarde. On journalise et on poursuit."""
    now = time.time()
    data = {"version": 1, "mappings": {}}
    if not full_pass:
        try:
            with open(HEALTH_FILE, "r", encoding="utf-8") as f:
                previous = json.load(f)
            if isinstance(previous, dict) and isinstance(previous.get("mappings"), dict):
                data["mappings"] = previous["mappings"]
        except (OSError, ValueError):
            pass   # fichier absent ou illisible : on repart de zéro, sans bruit
    for source, complete, unreadable in per_mapping:
        data["mappings"][source] = {"ts": now,
                                    "complete": complete,
                                    "unreadable": unreadable}
    try:
        os.makedirs(os.path.dirname(HEALTH_FILE), exist_ok=True)
        tmp = HEALTH_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, HEALTH_FILE)   # atomique : jamais de fichier à moitié écrit
    except OSError as e:
        print(_("  ⚠  Could not write the health file: {e}").format(e=e))


# Liens symboliques laissés de côté pendant le mapping en cours (chemins). Vidé
# par _report_links, qui en fait le bilan à la fin de chaque mapping.
_LINKS_SKIPPED = []


def _link_target(path):
    """La cible d'un lien, pour l'affichage ; « ? » si elle est illisible."""
    try:
        return os.readlink(path)
    except OSError:
        return "?"


def _report_links():
    """Bilan des liens symboliques non envoyés pendant le mapping qui s'achève :
    une ligne, seulement s'il y en a. Le détail lien par lien est en mode
    détaillé. Ce n'est pas un échec : le mapping peut être complet."""
    n = len(_LINKS_SKIPPED)
    _LINKS_SKIPPED.clear()
    if n:
        print(_("  ℹ  {n} symbolic link(s) not sent: the Proton CLI does not "
                "upload links (details in verbose mode).").format(n=n))


def sync_folder(local_dir, remote_parent, dry_run=False, verbose=False, verify_hash=False,
                conflict_mode="replace",
                cache=None, ignore_cache=False, exclusions=None,
                delete=False, delete_mode="trash", realtime=False, rename_ext=True,
                collision_suffix=_EXT_COLLISION_SUFFIX_DEFAULT, remote_hint=None,
                delete_opts=None):
    # `delete_opts` : options de suppression du mapping (voir build_delete_opts).
    # None = pas de re-contrôle du montage en cours de passage (le garde-fou
    # initial de sync_folder_guarded reste alors le seul) et "prune" (la copie
    # distante d'un nom exclu part à la corbeille).
    # `remote_hint` : ce que le listing du PARENT dit de ce dossier sur Drive —
    # True (il y figure), False (il n'y figure pas), None (le parent n'a pas été
    # listé : sauté par le cache, ou passage temps réel visant ce dossier).
    #
    # Retourne True si CE dossier ET toute sa descendance ont été analysés
    # jusqu'au bout sans échec (subtree_complete) ; False sinon. Cette valeur
    # « remonte » de bas en haut : un parent n'est complet que si tous ses enfants
    # non exclus le sont. Elle est stockée dans le cache (champ subtree_complete)
    # et sert de feu vert au temps réel (voir sync_subpath).
    folder_name = os.path.basename(local_dir.rstrip("/"))
    remote_folder = remote_parent.rstrip("/") + "/" + folder_name

    # Ligne de PROGRESSION : le dossier local en cours de balayage, une par dossier,
    # dans l'ordre exact où le moteur descend l'arbre (tous les dossiers, y compris
    # ceux sautés par cache). C'est la SEULE chose que l'épuré affiche par dossier —
    # le GUI n'a plus rien à deviner. Pas de _() : uniquement un emoji + un chemin,
    # rien à traduire.
    print("📂 " + local_dir)

    # Liste des entrées locales (faite une fois pour les deux branches cache hit/miss).
    try:
        entries = list(os.scandir(local_dir))
    except OSError as e:
        _note_unreadable(local_dir, e)
        _forget_completeness(cache, local_dir, dry_run)
        return False   # illisible -> sous-arbre non complet

    # Normalisation des extensions MAJUSCULES -> minuscules sur les fichiers directs
    # (avant tout : la signature de cache et l'upload doivent voir les noms finaux).
    # Un seul point d'injection ici -> couvre manuel, amorçage/réinitialisation ET
    # temps réel (sync_subpath passe par sync_folder). Activable/désactivable via
    # config.py (réglage persistant) ou --no-rename-ext (surcharge ponctuelle).
    if rename_ext:
        n_ren = _normalize_uppercase_ext(local_dir, entries, exclusions,
                                         dry_run=dry_run, verbose=verbose,
                                         collision_suffix=collision_suffix)
        if n_ren:
            # Des fichiers ont été renommés -> re-scanner pour repartir des noms finaux.
            try:
                entries = list(os.scandir(local_dir))
            except OSError as e:
                _note_unreadable(local_dir, e)
                _forget_completeness(cache, local_dir, dry_run)
                return False

    # Ensemble des noms locaux NON exclus (sert à détecter les orphelins distants).
    local_names = set()
    for entry in entries:
        if _name_excluded(exclusions, entry.name):
            continue
        local_names.add(entry.name)

    # Tentative de saut via le cache.
    #
    # Mode normal (sans --delete) : on saute si l'empreinte locale est inchangée
    # (is_fresh). Le cache évite l'appel `filesystem list`, coûteux.
    #
    # Mode --delete : on ne peut sauter QUE si, en plus de l'empreinte inchangée,
    # le dossier a déjà été réconcilié côté distant lors d'un passage --delete
    # précédent (delete_synced). Raison : une suppression locale change toujours
    # l'empreinte ; donc empreinte inchangée + déjà réconcilié => aucun orphelin
    # possible, saut sûr. En revanche, un dossier mis en cache par un passage
    # SANS --delete n'est pas "delete_synced" : il faut vérifier le distant au
    # moins une fois en mode --delete pour propager d'éventuelles suppressions
    # antérieures. Résultat : le 1er passage --delete vérifie tout (plus lent),
    # les suivants sautent les dossiers inchangés (rapides).
    # Empreinte d'exclusions injectée dans la signature.
    #   - Passage COMPLET (planifié/manuel) : empreinte COURANTE -> un changement
    #     d'exclusions périme delete_synced et force un listage de réconciliation.
    #     Les copies déjà sur Drive dont le nom est exclu partent à la corbeille
    #     (clé absente = "prune"). "keep" ne conserve que les noms exclus sur
    #     CE mapping, pas ceux couverts par une exclusion globale.
    #     C'est le rôle des passages complets.
    #   - Passage TEMPS RÉEL (--subpath, realtime=True) : empreinte DÉJÀ EN CACHE
    #     pour ce dossier (Option A). Ainsi un changement d'exclusions ne périme
    #     pas delete_synced ici -> pas de réconciliation lourde en plein temps
    #     réel (qui bloquait le verrou et provoquait des collisions). Le filtrage
    #     des NOUVEAUX uploads, lui, reste immédiat (il ne dépend pas du cache mais
    #     de is_excluded, évalué à chaque passage). Une vraie suppression locale
    #     change le CONTENU de l'empreinte et reste donc propagée normalement.
    #   Le mode "keep" entre dans l'empreinte : décocher la case doit périmer
    #   delete_synced comme un changement d'exclusions, sinon la copie gardée
    #   n'est nettoyée qu'au prochain changement local du dossier. "prune"
    #   (clé absente) laisse l'empreinte inchangée : pas de re-listage à la mise
    #   à jour.
    current_fp = exclusions.fingerprint() if exclusions else None
    if (delete_opts or {}).get("excluded_remote") == "keep":
        current_fp = (current_fp or "") + ":keep"
    if realtime and cache is not None:
        excl_fp = cache.cached_excl(local_dir)
    else:
        excl_fp = current_fp
    signature = (_local_signature(local_dir, remote_folder, excl_fp)
                 if cache is not None else None)
    # Vérification reprenable : un dossier pas encore vérifié est relu comme
    # avec --ignore-cache ; les autres suivent le cache.
    verify_now = _verify_forces(remote_folder)
    if delete:
        can_skip = (
            cache is not None
            and not ignore_cache
            and not verify_now
            and not verify_hash
            and signature is not None
            and cache.is_delete_synced(local_dir, signature)
        )
    else:
        can_skip = (
            cache is not None
            and not ignore_cache
            and not verify_now
            and not verify_hash
            and signature is not None
            and cache.is_fresh(local_dir, signature)
        )

    if can_skip:
        if verbose:
            tag = "cache valide + delete réconcilié" if delete else "cache valide"
            print(_("  ⚡ {t}, skipping the CLI call for {p}").format(t=tag, p=local_dir))
        all_children_complete = True
        for entry in entries:
            if entry.is_symlink():
                # Compté ici AUSSI : sans quoi un dossier sauté par le cache ne
                # signalait plus ses liens, et le bilan n'apparaissait qu'au
                # passage qui relisait le dossier. Le bilan vaut pour CHAQUE
                # passage. is_symlink() lit le type de l'entrée déjà listée :
                # aucun appel de plus au disque.
                if not (exclusions and exclusions.is_excluded(entry.name)):
                    _LINKS_SKIPPED.append(entry.path)
                    if verbose:
                        print(_("    ⏭  symbolic link not sent: {p} → {t}").format(
                            p=entry.path, t=_link_target(entry.path)))
                continue
            if entry.is_dir(follow_symlinks=False):
                if _name_excluded(exclusions, entry.name):
                    if verbose:
                        print(_("  🚫 excluded (folder): {p}").format(p=entry.path))
                    continue
                child_complete = sync_folder(
                    entry.path, remote_folder, dry_run=dry_run, verbose=verbose,
                    verify_hash=verify_hash, conflict_mode=conflict_mode,
                    cache=cache, ignore_cache=ignore_cache,
                    exclusions=exclusions, delete=delete, delete_mode=delete_mode,
                    realtime=realtime, rename_ext=rename_ext,
                    collision_suffix=collision_suffix, delete_opts=delete_opts)
                if not child_complete:
                    all_children_complete = False
        # Le dossier lui-même est valide (cache frais) ; sa complétude de sous-arbre
        # = tous ses enfants complets. On met à jour le champ (permet de « promouvoir »
        # à complet un dossier hérité/interrompu dont les enfants viennent de finir).
        # Hors dry-run : le dry-run ne touche jamais au cache.
        if cache is not None and not dry_run and signature is not None:
            cache.update(local_dir, signature,
                         subtree_complete=all_children_complete)
            cache.maybe_save()
        return all_children_complete

    # Chemin normal : il faut que le dossier distant existe, puis on le liste.
    #
    # On ne redemande pas à Proton ce qu'on sait déjà. Le dossier est tenu pour
    # existant, et listé DIRECTEMENT, dans trois cas :
    #   - le listing du parent vient de le montrer (remote_hint True) ;
    #   - ce passage l'a déjà vérifié, créé ou vu (_REMOTE_KNOWN) ;
    #   - le parent n'a pas été listé, mais le cache dit que ce dossier a déjà
    #     été synchronisé vers cette destination. C'est le cas du temps réel, et
    #     d'un dossier modifié sous un parent sauté par le cache.
    #
    # LE FILET : si ce listing direct échoue, on ne conclut rien — le dossier a
    # pu être supprimé sur Drive, ou la présomption du cache être périmée. On
    # refait alors la vérification complète (qui recrée ce qui manque), puis on
    # liste de nouveau. Le comportement d'avant reste donc celui du pire cas.
    remote_items = None
    if not dry_run:
        acquis = (remote_hint is True
                  or remote_folder in _REMOTE_KNOWN
                  or (remote_hint is None and cache is not None
                      and cache.synced_to(local_dir, remote_folder)))
        if acquis:
            remote_items = get_remote_listing(remote_folder, verbose=verbose)
            if not remote_items.ok:
                _REMOTE_KNOWN.discard(remote_folder)
                remote_items = None
        if remote_items is None:
            if not ensure_remote_path(remote_folder,
                                      known_absent=(remote_hint is False)):
                # Permission refusée sur ce dossier : destination non inscriptible.
                # On saute CE dossier ET tout son sous-arbre (un enfant ne peut pas
                # être plus permissif que son parent) — AUCUN upload tenté, aucune
                # descente. Évite la cascade de « Node not found ». Non complet.
                return False

    if remote_items is None:
        remote_items = get_remote_listing(remote_folder, verbose=verbose)
    if not remote_items.ok and dry_run and _dry_run_folder_is_absent(
            remote_items, remote_hint, remote_folder):
        # Pas encore sur Drive : le dry-run ne crée rien, le listage échoue
        # forcément. Ce n'est pas un échec. Un listing vide laisse le parcours
        # annoncer ce qui serait envoyé.
        remote_items = RemoteListing(ok=True)
    if not remote_items.ok:
        # Listing en échec : le dossier n'est PAS vide, on ne sait simplement pas
        # ce qu'il contient. Envoyer reviendrait à renvoyer tout le dossier ;
        # supprimer serait pire. On passe notre tour, on le dit, et on rend
        # « non complet » pour que le cache ne fige pas cet état. Le moteur ne
        # s'arrête jamais : il journalise et poursuit avec les autres dossiers.
        print(_("    ⚠  Could not list {p} — folder skipped this pass "
                "(nothing sent, nothing deleted).").format(p=remote_folder))
        _RUN.add("folders_listing_failed")
        return False

    to_upload = []
    had_failure = False
    all_children_complete = True
    # La note du dernier passage réussi, pour ne pas relire les fichiers qui
    # n'ont pas bougé. --ignore-cache veut dire « ne te fie à rien de ce que tu
    # as noté » : pas de note, c'est le contenu qui tranchera.
    #
    # Les exclusions comparées ici sont celles d'AUJOURD'HUI, même en temps réel
    # — alors que `excl_fp`, plus haut, y reprend volontairement l'empreinte déjà
    # en cache pour ne pas déclencher de réconciliation des suppressions. Les
    # deux besoins diffèrent : là-bas on veut éviter un travail lourd, ici on
    # refuse de croire une note prise sous d'autres exclusions. Tant qu'un
    # passage complet n'a pas réinscrit le dossier sous les exclusions
    # courantes, le temps réel compare donc le contenu au lieu de se fier à la
    # note : plus lent pour ce dossier, jamais faux.
    baseline = None
    if cache is not None and not ignore_cache and not verify_now:
        baseline = cache.file_baseline(local_dir, remote_folder, current_fp)
    for entry in entries:
        if _name_excluded(exclusions, entry.name):
            if verbose:
                kind = "dossier" if entry.is_dir(follow_symlinks=False) else "fichier"
                print(_("    🚫 excluded ({k}): {p}").format(k=kind, p=entry.path))
            continue
        if entry.is_dir(follow_symlinks=False):
            # Ce que le listing qu'on vient de faire dit de ce sous-dossier. Un
            # FICHIER distant du même nom ne dit rien d'utile : on laisse alors
            # la vérification complète trancher, comme avant.
            child_info = remote_items.get(entry.name)
            if child_info is None:
                child_hint = False
            elif child_info.get("type") == "folder":
                child_hint = True
            else:
                child_hint = None
            child_complete = sync_folder(
                entry.path, remote_folder, dry_run=dry_run, verbose=verbose,
                verify_hash=verify_hash, conflict_mode=conflict_mode,
                cache=cache, ignore_cache=ignore_cache,
                exclusions=exclusions, delete=delete, delete_mode=delete_mode,
                realtime=realtime, rename_ext=rename_ext,
                collision_suffix=collision_suffix, remote_hint=child_hint,
                delete_opts=delete_opts)
            if not child_complete:
                all_children_complete = False
        elif entry.is_symlink():
            # Lien symbolique (vers un fichier, un dossier, ou cassé) : le CLI
            # l'examine SANS le suivre et refuse tout ce qui n'est ni fichier ni
            # dossier (« Not a regular file or directory ») — vérifié dans ses
            # sources, sans option pour le suivre ; Proton Drive n'a pas de type
            # « lien ». L'envoyer échouait donc à CHAQUE passage, et le mapping
            # n'était jamais complet. Il est désormais laissé de côté, et compté
            # pour le bilan du mapping (_report_links) : un lien qui pointe HORS
            # de tout mapping n'est sauvegardé nulle part, cela doit se voir.
            #
            # Son nom reste dans local_names : ce qui porte ce nom sur Proton
            # (une copie envoyée par une ancienne version, par exemple) n'est
            # donc jamais pris pour un orphelin — il y reste, comme un nom exclu.
            _LINKS_SKIPPED.append(entry.path)
            if verbose:
                print(_("    ⏭  symbolic link not sent: {p} → {t}").format(
                    p=entry.path, t=_link_target(entry.path)))
        elif entry.is_file():
            info = remote_items.get(entry.name)
            send, reason = upload_decision(entry.path, info, baseline=baseline,
                                           verify_hash=verify_hash)
            _report_decision(entry.path, reason, verbose)
            if send:
                to_upload.append(entry.path)
            elif verbose:
                print(_("    ⏭  unchanged: {p}").format(p=entry.path))
        else:
            # Ni dossier, ni fichier RÉGULIER : tube nommé, socket, périphérique.
            # Ces entrées n'ont pas de contenu téléversable — le CLI répond
            # « Not a regular file or directory » et échoue. L'échec se répétant
            # à chaque passage, la complétude ne remonte jamais jusqu'à la racine
            # du mapping, qui reste indéfiniment « non prêt » pour le temps réel
            # (constaté en production sur le canal de commande d'un lecteur audio).
            #
            # Le filtrage était déjà correct pour la SIGNATURE de cache (scandir +
            # is_file), mais pas ici : les deux vues du même dossier divergeaient
            # donc, l'entrée étant invisible au cache et présente à l'envoi.
            if verbose:
                print(_("    ⏭  ignored (not a regular file): {p}").format(p=entry.path))

    upload_ok = upload_batch(to_upload, remote_folder, dry_run=dry_run, verbose=verbose,
                             conflict_mode=conflict_mode)
    if not upload_ok:
        had_failure = True

    # --- Propagation des suppressions (si activée pour ce mapping) ---
    if delete:
        opts = delete_opts or {}
        guard = opts.get("delete_guard")
        has_candidates = any(n not in local_names for n in remote_items)
        deletions_blocked = False
        if guard is not None and has_candidates:
            # Re-contrôle du montage juste avant les suppressions de CE dossier.
            # Un NAS tombé en cours de passage rend des dossiers entiers
            # « orphelins » : au premier refus on verrouille (latch) toutes les
            # suppressions des dossiers suivants de ce mapping. Les envois,
            # déjà faits plus haut, continuent dans les dossiers suivants.
            if opts.get("mount_lost"):
                deletions_blocked = True
            else:
                ok_mount, raison_mount = guard()
                if not ok_mount:
                    opts["mount_lost"] = True
                    deletions_blocked = True
                    print(_("  ⚠  [delete-guard] Deletions disabled for the rest of "
                            "this mapping, the mount check failed during the pass: "
                            "{r}").format(r=raison_mount))
                    _RUN.add("deletions_refused")
        if deletions_blocked:
            n_del_failed = 1
        else:
            _n_del, n_del_failed = delete_orphans(
                local_dir, remote_folder, remote_items, local_names,
                delete_mode=delete_mode, dry_run=dry_run, verbose=verbose,
                delete_opts=delete_opts)
        if n_del_failed:
            # Au moins un orphelin distant n'a PAS pu être supprimé (erreur CLI
            # transitoire, réseau…). Sans ce garde, le dossier serait quand même
            # marqué delete_synced=True et sauté par le cache à tous les passages
            # --delete suivants : l'orphelin resterait sur Proton tant que le
            # contenu local ne change pas. On traite donc l'échec de suppression
            # comme un échec du dossier : pas de mise en cache, le dossier sera
            # entièrement revérifié (et la suppression retentée) au prochain
            # passage. remote_trash a déjà journalisé chaque échec précisément.
            had_failure = True

    # --- Mise à jour du cache ---
    # Hors dry-run et si pas d'échec (upload OU suppression d'orphelin) :
    #   - en mode --delete, ce dossier vient d'être réconcilié côté distant
    #     (orphelins traités) -> on le marque delete_synced=True. Au prochain
    #     passage --delete, s'il n'a pas changé, il sera sauté (rapide).
    #   - hors --delete, on met à jour l'empreinte mais SANS prétendre avoir
    #     réconcilié les suppressions (delete_synced laissé tel quel / False),
    #     pour qu'un futur --delete vérifie quand même le distant.
    #   - subtree_complete : ce dossier est complet SSI il a été traité sans échec
    #     ET tous ses enfants non exclus sont complets. C'est le signal « prêt pour
    #     le temps réel ». En cas d'échec (had_failure), on ne l'écrit pas (le
    #     dossier n'est pas mis en cache du tout dans ce cas -> non complet).
    subtree_ok = (not had_failure) and all_children_complete
    if cache is not None and not dry_run and not had_failure and signature is not None:
        if delete:
            cache.update(local_dir, signature, delete_synced=True,
                         subtree_complete=subtree_ok)
        else:
            cache.update(local_dir, signature, delete_synced=None,
                         subtree_complete=subtree_ok)
        # Persistance périodique : écrit la progression sur disque au fil de l'eau
        # (throttlée) pour qu'une interruption ne perde que ~quelques secondes de
        # travail, au lieu de tout le mapping. Sans dry-run (le dry-run ne touche
        # jamais au cache).
        cache.maybe_save()
    return subtree_ok


def sync_folder_guarded(mapping, local_dir, remote_parent, dry_run=False, verbose=False,
                        verify_hash=False, cache=None, ignore_cache=False, exclusions=None,
                        delete=False, rename_ext=True,
                        collision_suffix=_EXT_COLLISION_SUFFIX_DEFAULT,
                        global_ex=None, allow_mass_delete=False):
    """Enveloppe sync_folder en appliquant le GARDE-FOU de suppression.

    Si --delete est demandé ET que ce mapping autorise la suppression
    (allow_delete), on vérifie d'abord que la source est saine (montage NFS
    vivant pour une source 'nfs', etc.). Si le garde-fou refuse, on désactive la
    suppression pour ce mapping (les uploads continuent) et on journalise.

    Retourne la complétude du sous-arbre (valeur de sync_folder). Elle était
    JETÉE : la boucle principale n'avait donc aucun moyen de savoir quels
    mappings étaient réellement prêts pour le temps réel, alors que le moteur
    venait de le calculer. C'est ce qu'il faut pour publier health.json.
    """
    mapping_delete = delete and bool(mapping.get("allow_delete"))
    mode = mapping.get("delete_mode", "trash")

    if mapping_delete:
        source_kind = mapping.get("source_kind")
        ok, raison = _delete_guard_ok(local_dir, source_kind, verbose=verbose)
        if not ok:
            print(_("  ⚠  Deletions disabled for this mapping: {r}").format(r=raison))
            print(_("      (uploads continue normally)"))
            mapping_delete = False
            _RUN.add("deletions_refused")
        else:
            label = _("permanent") if mode == "permanent" else _("to trash")
            print(_("  🗑  Deletion propagation ACTIVE ({l}) for this mapping").format(l=label))

    return sync_folder(local_dir, remote_parent, dry_run=dry_run, verbose=verbose,
                       verify_hash=verify_hash,
                       conflict_mode=mapping.get("conflict_mode", "replace"),
                       cache=cache, ignore_cache=ignore_cache,
                       exclusions=exclusions, delete=mapping_delete, delete_mode=mode,
                       rename_ext=rename_ext, collision_suffix=collision_suffix,
                       delete_opts=build_delete_opts(
                           mapping, local_dir, global_ex, allow_mass_delete, verbose))


def sync_file(local_file, remote_parent, dry_run=False, verbose=False, verify_hash=False,
              conflict_mode="replace",
              cache=None, ignore_cache=False, exclusions=None):
    # Pour un fichier unique, le coût de l'appel `list` du dossier parent est
    # déjà minime (un seul list pour un seul fichier à vérifier). On garde la
    # logique simple sans cache.
    if _name_excluded(exclusions, os.path.basename(local_file)):
        if verbose:
            print(_("    🚫 excluded (file): {p}").format(p=local_file))
        return True
    if os.path.islink(local_file):
        # Même règle que dans un dossier : le CLI n'envoie pas un lien.
        _LINKS_SKIPPED.append(local_file)
        if verbose:
            print(_("    ⏭  symbolic link not sent: {p} → {t}").format(
                p=local_file, t=_link_target(local_file)))
        return True
    # Listing d'abord : le dossier de destination existe presque toujours, et
    # le vérifier niveau par niveau à chaque passage coûtait un appel par niveau.
    # S'il manque, le listing échoue, et c'est alors seulement qu'on le crée.
    remote_items = get_remote_listing(remote_parent, verbose=verbose)
    if not remote_items.ok and not dry_run:
        if not ensure_remote_path(remote_parent):
            return False   # destination non inscriptible : rien envoyé (message déjà émis)
        remote_items = get_remote_listing(remote_parent, verbose=verbose)
    if not remote_items.ok and dry_run and _dry_run_folder_is_absent(
            remote_items, None, remote_parent):
        remote_items = RemoteListing(ok=True)
    if not remote_items.ok:
        # Sans listing fiable, le fichier paraîtrait absent et serait renvoyé à
        # chaque passage. On passe notre tour ; le prochain passage tranchera.
        _RUN.add("folders_listing_failed")
        print(_("    ⚠  Could not list {p} — file skipped this pass.").format(p=remote_parent))
        return False
    info = remote_items.get(os.path.basename(local_file))
    if needs_upload(local_file, info, verbose=verbose, verify_hash=verify_hash):
        return upload_batch([local_file], remote_parent, dry_run=dry_run, verbose=verbose,
                            conflict_mode=conflict_mode)
    if verbose:
        print(_("    ⏭  unchanged: {p}").format(p=local_file))
    return True


def _remote_parent_for_subpath(mapping, subpath):
    """Calcule le parent distant correspondant à un sous-dossier local.

    Le mapping synchronise `source` vers `dest_parent/basename(source)` (c'est
    ce que fait sync_folder : il ajoute le nom du dossier au parent). Pour un
    sous-dossier `source/a/b/c`, le dossier `c` doit donc être placé sous
    `dest_parent/basename(source)/a/b`. On renvoie ce parent distant ; sync_folder
    y ajoutera lui-même le segment final `c`.

    Retourne (remote_parent, None) en cas de succès, ou (None, raison) si le
    sous-chemin n'est pas valide (hors du mapping, etc.).
    """
    source = os.path.normpath(mapping["source"])
    sub = os.path.normpath(subpath)

    # Sécurité : le sous-chemin DOIT être à l'intérieur de la source du mapping.
    # On compare segment par segment pour éviter qu'un préfixe trompeur passe
    # (ex. /media/nas1/Doc vs /media/nas1/Documents).
    if sub != source:
        prefix = source.rstrip("/") + "/"
        if not (sub + "/").startswith(prefix):
            return None, f"sous-chemin hors du mapping : {sub} n'est pas sous {source}"

    # Portion relative entre la source et le sous-chemin (ex. "a/b/c", ou "" si
    # le sous-chemin EST la racine du mapping).
    rel = os.path.relpath(sub, source)
    if rel == ".":
        rel = ""

    # Racine distante du mapping = dest_parent/basename(source).
    source_base = os.path.basename(source.rstrip("/"))
    remote_root = mapping["dest_parent"].rstrip("/") + "/" + source_base

    if not rel:
        # Le sous-chemin est la racine du mapping : parent distant = dest_parent
        # (sync_folder ajoutera basename(source) -> remote_root). On reproduit
        # exactement le comportement d'un mapping entier.
        return mapping["dest_parent"], None

    # Sinon, le parent distant du sous-dossier = remote_root + (rel sans son
    # dernier segment). sync_folder ajoutera le dernier segment lui-même.
    rel_parent = os.path.dirname(rel)  # "" si rel n'a qu'un segment
    if rel_parent:
        remote_parent = remote_root + "/" + rel_parent
    else:
        remote_parent = remote_root
    return remote_parent, None


def _first_excluded_segment(mapping, subpath, exclusions):
    """Retourne le premier segment EXCLU du sous-chemin (relatif à la racine du
    mapping), ou None. On teste chaque niveau SOUS la racine — pas seulement le
    dernier — pour attraper un ANCÊTRE exclu.

    Exemple : cible `.../Photographies/.Trash-1000/info`, racine du mapping
    `.../Photographies`. Le dernier segment est `info` (anodin), mais l'ancêtre
    `.Trash-1000` matche le motif `.Trash-*` → on doit sauter. Ne tester que le
    basename (ancienne version) laissait passer ce cas : on entrait SOUS la
    corbeille sans qu'aucun segment testé ne matche.

    On ne teste pas les segments de la racine elle-même (pour ne pas exclure par
    accident un dossier parent légitime du mapping)."""
    try:
        source = os.path.normpath(mapping["source"])
    except (KeyError, TypeError):
        return None
    sub = os.path.normpath(subpath)
    rel = os.path.relpath(sub, source)
    if rel in (".", ""):
        # Le sous-chemin EST la racine du mapping : on teste juste son nom.
        base = os.path.basename(sub)
        return base if _name_excluded(exclusions, base) else None
    if rel.startswith(".."):
        # Hors du mapping (ne devrait pas arriver) : on ne juge rien ici.
        return None
    for seg in rel.split(os.sep):
        if seg and _name_excluded(exclusions, seg):
            return seg
    return None


def sync_subpath(mapping, subpath, dry_run=False, verbose=False, verify_hash=False,
                 cache=None, ignore_cache=False, exclusions=None, delete=False,
                 rename_ext=True, collision_suffix=_EXT_COLLISION_SUFFIX_DEFAULT,
                 global_ex=None, allow_mass_delete=False):
    """Synchronise UN sous-dossier précis d'un mapping (mode temps réel).

    sync_folder étant récursive, le sous-dossier ET son sous-arbre sont traités.

    delete : interrupteur MAÎTRE de la propagation des suppressions pour ce
    passage (passé par le consommateur temps réel quand l'événement source était
    une suppression). La suppression ne se produit QUE si delete=True ET que le
    mapping a allow_delete=True ET que le garde-fou de montage valide la source
    (mêmes règles que sync_folder_guarded). Le mode (corbeille/définitif) est
    celui du mapping ('delete_mode'). Si le garde-fou refuse, on désactive la
    suppression pour ce passage mais on continue les uploads.
    """
    if not os.path.isdir(subpath):
        print(_("  ❌ Subpath not found or not a folder: {p}").format(p=subpath))
        return None

    # Garde-fou d'exclusion sur le SOUS-CHEMIN. sync_folder ne teste les
    # exclusions que sur les ENFANTS d'un dossier parcouru ; un sous-chemin ciblé
    # DIRECTEMENT par le watcher (ex. __pycache__, ou .Trash-1000/info) passerait
    # donc au travers. On teste ici CHAQUE segment du sous-chemin sous la racine
    # du mapping : si l'un d'eux est exclu (nom exact OU motif) — la cible ou un
    # de ses ancêtres — on saute proprement (ni upload, ni création distante, ni
    # suppression). C'est ce qui aligne le temps réel sur le parcours batch, qui
    # saute déjà ces dossiers en descendant.
    seg = _first_excluded_segment(mapping, subpath, exclusions)
    if seg is not None:
        print("  🚫 [subpath-excluded] " + _("subpath excluded (“{s}” filtered), skipped: {p}").format(s=seg, p=subpath))
        return None

    # Garde-fou temps réel : le temps réel synchronise le QUOTIDIEN (changements
    # ciblés) mais ne BÂTIT jamais l'index d'un gros sous-arbre encore inconnu —
    # ce travail exhaustif revient à la planification. On autorise le traitement
    # SEULEMENT si l'endroit visé est déjà entièrement analysé :
    #   - si le sous-chemin visé EST la racine du mapping (cas typique d'un marqueur
    #     de rattrapage) -> on exige que cette racine soit `subtree_complete` ;
    #   - sinon -> on accepte SOIT que la CIBLE elle-même soit complète, SOIT que
    #     son PARENT le soit. Les deux couvrent des cas complémentaires :
    #       · parent complet -> un dossier NOUVELLEMENT créé (jamais analysé) dans
    #         un mapping déjà complet est traité en temps réel ;
    #       · cible complète -> la cible et toute sa descendance ont été parcourues
    #         sans échec par un passage complet. C'est une preuve PLUS FORTE que
    #         celle exigée du parent : il n'y a rien d'inconnu à bâtir.
    #
    #     POURQUOI il a fallu ajouter le test de la cible. La complétude remonte
    #     de bas en haut sur TOUS les enfants non exclus : il suffit qu'UN SEUL
    #     frère de la cible échoue pour que le parent devienne incomplet. On
    #     refusait alors un dossier parfaitement sain et déjà indexé, parce que
    #     son voisin était cassé. En production (septembre) un unique dossier
    #     devenu illisible après une mise à jour logicielle a ainsi gelé le temps
    #     réel de TOUT son mapping, voisins sains compris, pendant 14 heures.
    #     Le gel se limite désormais au sous-arbre réellement fautif.
    #
    #     Quand la cible EST la racine, `ref` vaut la cible : l'expression se
    #     réduit au test d'origine — aucun changement de comportement à la racine.
    # Si l'endroit de référence n'est pas complet, on DÉLÈGUE à la planification :
    # sortie en code 3 (« pas encore analysé — différé »), le consommateur CONSERVE
    # le marqueur et réessaiera ; dès qu'un passage complet aura analysé l'arbre, il
    # deviendra traitable. `--ignore-cache` court-circuite ce garde-fou.
    if cache is not None and not ignore_cache:
        source = os.path.normpath(mapping.get("source", ""))
        target = os.path.normpath(subpath)
        ref = target if target == source else os.path.dirname(target)
        if not (cache.subtree_complete(target) or cache.subtree_complete(ref)):
            # DEUX situations très différentes, que le consommateur doit pouvoir
            # distinguer — d'où deux tags STABLES (hors traduction) :
            #
            #   [subpath-cold-root] la cible EST la racine du mapping. Rien
            #     au-dessus d'elle ne sera jamais parcouru : AUCUN passage parent
            #     ne viendra la débloquer. Seul un passage complet (amorçage ou
            #     planification) le peut. Dire « en attente du parent » ici
            #     promettrait une reprise qui n'arrivera jamais.
            #
            #   [subpath-cold] un sous-dossier dont le parent n'est pas encore
            #     indexé. Là, un parcours parent réussi le débloque au cycle
            #     suivant (cf. clear_cold sur la descendance).
            if target == source:
                print("  ⏳ [subpath-cold-root] " + _(
                      "this mapping has never been fully analysed, deferred: {p}")
                      .format(p=subpath))
            else:
                print("  ⏳ [subpath-cold] " + _("folder not fully indexed yet "
                      "(cache not built by a full pass), deferred to scheduling: {p}")
                      .format(p=subpath))
            return "cold"

    remote_parent, raison = _remote_parent_for_subpath(mapping, subpath)
    if remote_parent is None:
        # Le sous-chemin ne se traduit pas en destination : rien n'a été tenté,
        # mais ce n'est pas un « introuvable » bénin. On le compte comme un
        # dossier qu'on n'a pas pu lire, pour que le passage sorte en code 5.
        print(f"  ❌ {raison}")
        _RUN.add("folders_listing_failed")
        return "failed"

    # Double interrupteur : delete (du passage) ET allow_delete (du mapping).
    mapping_delete = delete and bool(mapping.get("allow_delete"))
    mode = mapping.get("delete_mode", "trash")

    if mapping_delete:
        # Garde-fou de montage STRICT avant toute suppression (même logique que
        # sync_folder_guarded) : si la source n'est pas saine (NAS tombé, montage
        # effondré), on désactive la suppression mais on laisse les uploads.
        source_kind = mapping.get("source_kind")
        ok, raison_gf = _delete_guard_ok(subpath, source_kind, verbose=verbose)
        if not ok:
            print(_("  ⚠  Deletions disabled for this subpath: {r}").format(r=raison_gf))
            print(_("      (uploads continue normally)"))
            mapping_delete = False
            _RUN.add("deletions_refused")
        else:
            label = _("permanent") if mode == "permanent" else _("to trash")
            print(_("  🗑  Deletion propagation ACTIVE ({l}) for this subpath").format(l=label))

    print(_("  ↪ subpath: {s}  =>  {d}").format(s=subpath, d=remote_parent))
    complete = sync_folder(subpath, remote_parent, dry_run=dry_run, verbose=verbose,
                           verify_hash=verify_hash,
                           conflict_mode=mapping.get("conflict_mode", "replace"),
                           cache=cache, ignore_cache=ignore_cache,
                           exclusions=exclusions, delete=mapping_delete, delete_mode=mode,
                           realtime=True, rename_ext=rename_ext,
                           collision_suffix=collision_suffix,
                           delete_opts=build_delete_opts(
                               mapping, subpath, global_ex, allow_mass_delete, verbose))
    _report_links()
    return "ok" if complete else "failed"


def _iso_offset_now():
    """Horodatage ISO 8601 avec décalage (ex. 2026-10-03T05:01:00-05:00)."""
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def _pass_mode(args):
    """Libellé stable du type de passage, pour [run-result] et last-run.json."""
    if getattr(args, "subpath", None):
        return "subpath"
    if getattr(args, "twoway_poll", False):
        return "twoway-poll"
    if getattr(args, "twoway_local", None):
        return "twoway-local"
    if getattr(args, "reset_source", None):
        return "reset"
    if getattr(args, "only_source", None):
        return "only-source"
    return "full"


def _summary_line():
    """Une ligne traduite, juste avant le JSON machine [run-result]."""
    line = _("Summary: uploaded {files_uploaded}, would upload {files_would_upload}, "
             "failed {files_failed}, vanished {files_vanished}, "
             "listing failed {folders_listing_failed}, unreadable {folders_unreadable}, "
             "permission denied {folders_permission_denied}, "
             "stall-skipped {folders_stall_skipped}, trashed {items_trashed}, "
             "trash failed {trash_failed}, deletions refused {deletions_refused}, "
             "sources missing {sources_missing}, "
             "mappings {mappings_complete}/{mappings_total}.").format(**_RUN.to_dict())
    gone = _RUN.to_dict().get("destinations_missing", 0)
    if gone:
        line += " " + _("Proton folder missing: {n} mapping(s) refused (the "
                        "reason is above).").format(n=gone)
    paused = _RUN.to_dict().get("twoway_paused", 0)
    if paused:
        # The reason is on the pause line of each mapping: the probe may have
        # failed, or simply left a new folder for a later pass.
        line += " " + _("Two-way sync paused: {n} mapping(s) (the reason is "
                        "above).").format(n=paused)
    return line


# ── Reprise des vérifications SHA1 déjà faites, d'après les journaux ─────────
# Une seule fois par cache. Avant la v1.19, une vérification SHA1 ne laissait
# aucune trace dans le cache : la preuve n'existe que dans les journaux que
# l'interface écrit (APP_DIR/logs/sync-AAAAMMJJ-HHMM.log). Un passage compte si :
#   - il date du jour où le moteur corrigé (taille égale) a tourné pour la
#     première fois, ou après — un passage plus ancien a été fait avec un
#     moteur qui concluait « inchangé » à taille égale ;
#   - sa première ligne porte [verify-hash ou ignore-cache (les deux comparent
#     le contenu à taille égale) ;
#   - il parle de CE cache (ligne « Cache : …/<nom>.cache ») ;
#   - il est allé au bout (« Done. » dans l'une des six langues), sans ligne ❌,
#     et sa ligne [run-result], quand elle existe, dit exit 0.
# Chaque mapping qui y a sa ligne « ▶ … i/n : <source>  =>  … » est noté
# vérifié à la date du journal.
SHA1_LOG_MIN_DATE = "20261003"
_DONE_WORDS = {"Done.", "Terminé.", "Fertig.", "Hecho.", "Fatto.", "Concluído."}
_LOG_NAME_RE = re.compile(r"^sync-(\d{8})-(\d{4})\.log$")
_MAPPING_LINE_RE = re.compile(r"^▶ \S+ \d+/\d+ : (.+?)  =>  ")


def _sha1_log_verdict(path, cache_basename):
    """Sources vérifiées par ce journal (set), ou None s'il ne compte pas."""
    try:
        fh = open(path, "r", encoding="utf-8", errors="replace")
    except OSError:
        return None
    sources, done, first, cache_ok, n = set(), False, None, False, 0
    run_exit = None
    with fh:
        for raw in fh:
            line = raw.rstrip("\n")
            n += 1
            stripped = line.strip()
            if first is None and stripped:
                first = stripped
                # « DRY-RUN » n'est traduit dans aucune langue : un essai à
                # blanc ne vérifie rien sur Proton.
                if "DRY-RUN" in first or not ("[verify-hash" in first
                                              or "ignore-cache" in first):
                    return None
                continue
            if n <= 12 and cache_basename and stripped.endswith(")") \
                    and ("/" + cache_basename + " (") in stripped:
                cache_ok = True
            if "❌" in line:
                return None
            m = _MAPPING_LINE_RE.match(stripped)
            if m:
                sources.add(os.path.normpath(m.group(1)))
                continue
            if stripped in _DONE_WORDS:
                done = True
            elif stripped.startswith("[run-result] "):
                try:
                    run_exit = json.loads(stripped[len("[run-result] "):]).get("exit")
                except (ValueError, AttributeError):
                    run_exit = -1
    if not (first and cache_ok and done and sources):
        return None
    if run_exit is not None and run_exit != 0:
        return None
    return sources


def import_sha1_from_logs(cache, cache_basename, mappings, log_dir):
    """Note dans le cache les mappings déjà vérifiés d'après les journaux,
    puis retient que la lecture est faite. Retourne le nombre de mappings
    notés. Ne lève jamais : un journal illisible est simplement ignoré."""
    folders = {os.path.normpath(m.get("source", "")) for m in mappings
               if m.get("type") == "folder"}
    marked = set()
    try:
        names = sorted(os.listdir(log_dir))
    except OSError:
        names = []
    for name in names:
        mt = _LOG_NAME_RE.match(name)
        if not mt or mt.group(1) < SHA1_LOG_MIN_DATE:
            continue
        sources = _sha1_log_verdict(os.path.join(log_dir, name), cache_basename)
        if not sources:
            continue
        try:
            when = time.mktime(time.strptime(mt.group(1) + mt.group(2), "%Y%m%d%H%M"))
        except (ValueError, OverflowError):
            continue
        for src in sources & folders:
            # Journaux triés par nom, donc par date : le plus récent l'emporte.
            cache.mark_sha1_verified(src, when)
            marked.add(src)
    cache.set_sha1_logs_read()
    return len(marked)


def _emit_run_result(exit_code, mode):
    """Dernière ligne du passage. Non traduite : le consommateur la parse."""
    payload = {"exit": exit_code, "mode": mode}
    payload.update(_RUN.to_dict())
    print("[run-result] " + json.dumps(payload, ensure_ascii=False))


def _write_last_run(exit_code, mode):
    """Écrit last-run.json sans effacer l'autre clé (last_full / last_subpath).

    Pas appelé pour le code 1 (un autre passage possède l'état) ni en dry-run.
    Best-effort : un échec d'écriture ne change pas le code de sortie."""
    record = {
        "started_at": _RUN.started_at,
        "finished_at": _iso_offset_now(),
        "exit": exit_code,
        "mode": mode,
        "counters": _RUN.to_dict(),
        "engine_version": __version__,
        "cli_version": cli_version(),
    }
    # Le temps réel (sous-chemin, relève et dossiers locaux du deux sens) ne
    # prend pas la place du dernier passage complet.
    key = ("last_subpath" if mode in ("subpath", "twoway-poll", "twoway-local")
           else "last_full")
    data = {}
    try:
        with open(LAST_RUN_FILE, "r", encoding="utf-8") as f:
            previous = json.load(f)
        if isinstance(previous, dict):
            data = previous
    except (OSError, ValueError):
        data = {}
    data[key] = record
    try:
        os.makedirs(os.path.dirname(LAST_RUN_FILE), exist_ok=True)
        tmp = LAST_RUN_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp, LAST_RUN_FILE)
    except OSError as e:
        print(_("  ⚠  Could not write the last-run file: {e}").format(e=e))


def _finish_pass(exit_code, mode, dry_run, completed):
    """Termine un vrai passage.

    « Done. » seulement si la boucle est allée au bout (codes 0 et 5) : le
    parseur de journal de schedule_manager.py s'appuie sur ce mot.
    last-run.json pour 0, 2, 4 et 5, jamais en dry-run. L'écriture a lieu
    AVANT les lignes de fin : un échec d'écriture ne doit pas passer après
    [run-result], qui reste toujours la dernière ligne."""
    if not dry_run and exit_code in (0, 2, 4, 5):
        _write_last_run(exit_code, mode)
    if completed and exit_code in (0, 5):
        print("\n" + _("Done."))
    print(_summary_line())
    _emit_run_result(exit_code, mode)
    sys.exit(exit_code)


def main():
    # Forcer l'écriture immédiate des messages (pas de mise en mémoire tampon).
    # Ainsi, quand la sortie est redirigée vers un fichier journal via `tee`,
    # les messages y apparaissent en temps réel plutôt que par gros blocs.
    try:
        sys.stdout.reconfigure(line_buffering=True)
        sys.stderr.reconfigure(line_buffering=True)
    except (AttributeError, ValueError):
        pass  # vieux Python ou flux non reconfigurable : sans gravité

    parser = argparse.ArgumentParser(description="Moteur de synchro Proton Drive (NAS -> Proton, sens unique)")
    parser.add_argument("config", nargs="?", default=None,
                        help="Fichier JSON de mappings (optionnel pour les sondes "
                             "--check-auth / --check-lock qui ne lisent pas les mappings)")
    parser.add_argument("--dry-run", action="store_true", help="Affiche ce qui serait fait, sans rien transférer")
    parser.add_argument(
        "--verify-hash", action="store_true",
        help="Compare par SHA1 le contenu de TOUS les fichiers de même taille, sans se "
             "fier au dernier passage réussi (lit chaque fichier en entier, ignore le "
             "cache local). Sans cette option, seuls les fichiers dont la date a changé "
             "sont comparés par SHA1. À lancer une fois après une mise à jour depuis une "
             "version antérieure à la 1.10.0 du moteur, puis occasionnellement : c'est le "
             "seul moyen de voir une modification qui conserve la taille ET la date. "
             "Sur un mapping bidirectionnel, lance la vérification complète "
             "(--twoway-full-check), qui relit tout le côté Proton et compare par SHA1 "
             "chaque fichier à sa dernière synchro.",
    )
    parser.add_argument(
        "--verify-pending", action="store_true",
        help="Vérification reprenable (« 🔍 Vérifier ces dossiers ») : relit, en "
             "ignorant le cache, les seuls dossiers que la base ne tient pas pour "
             "vérifiés (pas relus depuis que le flux d'événements est suivi) ; les "
             "autres suivent le cache. Interrompue, elle reprend où elle en était.",
    )
    parser.add_argument(
        "--ignore-cache", action="store_true",
        help="Ignore le cache local pour ce passage (force la revérification complète "
             "côté Proton). Sans la note du dernier passage, les fichiers de même taille "
             "sont comparés par SHA1, donc lus en entier. Le cache reste à jour à la fin "
             "si le passage réussit.",
    )
    parser.add_argument("-v", "--verbose", action="store_true")
    parser.add_argument(
        "--delete", action="store_true",
        help="Interrupteur MAÎTRE de la propagation des suppressions. Sans ce flag, "
             "AUCUNE suppression n'est faite (comportement additif, défaut sûr). Avec "
             "ce flag, chaque mapping qui a 'allow_delete: true' propage vers Proton "
             "les suppressions locales (ce qui est sur Proton mais absent localement "
             "est supprimé). Le mode de suppression (corbeille ou définitif) est celui "
             "défini dans chaque mapping ('delete_mode'). Un garde-fou vérifie d'abord "
             "que la source est saine (montage NFS vivant) ; sinon les suppressions "
             "sont désactivées pour ce mapping. Un nom exclu sur CE mapping part "
             "aussi à la corbeille, sauf si le mapping demande 'excluded_remote': "
             "'keep'. Les exclusions globales nettoient toujours. Si le garde-fou "
             "de masse est allumé (éteint par défaut), un dossier trop vidé d'un "
             "coup n'est pas touché (voir --allow-mass-delete).",
    )
    parser.add_argument(
        "--twoway-full-check", action="store_true",
        help="Lance les mappings deux sens (clé sync_mappings) par un parcours "
             "complet du côté Proton. Sans sonde d'événements (le seul cas "
             "aujourd'hui), ils sont en pause à chaque passage : ce parcours "
             "n'a lieu que sur demande explicite.",
    )
    parser.add_argument(
        "--twoway-reset", action="store_true",
        help="Oublie ce dont se souviennent les mappings deux sens visés "
             "(--only-source), puis les rapproche comme au premier passage : "
             "ce qui n'est qu'ici est envoyé, ce qui n'est que sur Proton est "
             "téléchargé, rien n'est supprimé. Sortie prévue quand le dossier "
             "Proton d'un mapping a disparu.",
    )
    parser.add_argument(
        "--allow-mass-delete", action="store_true",
        help="Coupe, pour CE passage seulement, le garde-fou de suppression de "
             "masse ([delete-guard]), même s'il est allumé dans les réglages. "
             "Sans effet si le garde-fou est éteint, et sans effet sans --delete.",
    )
    parser.add_argument(
        "--allow-mass-delete-in", action="append", metavar="DOSSIER_DISTANT",
        help="Comme --allow-mass-delete, mais pour CE dossier distant seulement "
             "(chemin Proton, tel qu'affiché par [delete-guard]) ; répétable. "
             "Les autres dossiers restent sous le garde-fou. C'est ce que passe "
             "l'éditeur quand vous autorisez la relance après un refus.",
    )
    parser.add_argument(
        "--subpath", metavar="CHEMIN",
        help="Mode TEMPS RÉEL : synchronise uniquement ce sous-dossier (et son "
             "sous-arbre) au lieu de tous les mappings. Nécessite --mapping-source "
             "pour identifier le mapping auquel ce sous-chemin appartient. Avec "
             "--delete, propage les suppressions si le mapping les autorise "
             "(allow_delete) et que le garde-fou de montage valide la source ; "
             "sans --delete, n'envoie que des ajouts. 'excluded_remote' s'applique "
             "comme sur un passage complet. Utilisé par le "
             "déclencheur inotify ; sans cette option, le moteur traite tous les "
             "mappings normalement.",
    )
    parser.add_argument(
        "--mapping-source", metavar="CHEMIN",
        help="Avec --subpath : le champ 'source' du mapping concerné (sert à "
             "retrouver le mapping et à calculer la destination distante).",
    )
    parser.add_argument(
        "--check-auth", action="store_true",
        help="Sonde UNIQUEMENT l'authentification (le trousseau est-il "
             "déverrouillé ?) puis sort : code 0 = OK, code 2 = verrouillé. Ne "
             "prend pas le verrou, ne synchronise rien, ne touche pas au cache. "
             "Utilisé par le consommateur temps réel pour éviter de lancer des "
             "passages voués au code 2 quand la session n'est pas ouverte.",
    )
    parser.add_argument(
        "--only-source", action="append", default=None, metavar="CHEMIN",
        help="Restreint le passage COMPLET aux mappings dont la 'source' est "
             "listée (répétable). Sert à l'amorçage ciblé du cache depuis le GUI : "
             "on consolide seulement les mappings choisis, en gardant la sémantique "
             "passage complet (marque subtree_complete). Sans cette option : tous "
             "les mappings sont traités.",
    )
    parser.add_argument(
        "--twoway-poll", action="store_true",
        help="Relève du temps réel pour les mappings deux sens (lancée par le "
             "consommateur toutes les 30 s) : une lecture de la sonde pour tous ; "
             "rien de nouveau -> sortie 0 sans rien écrire ni afficher ; sinon un "
             "passage deux sens, sans parcours du côté local. Code 6 : synchro "
             "deux sens en pause (la raison est affichée). Code 1 : verrou tenu.",
    )
    parser.add_argument(
        "--twoway-local", action="append", default=None, metavar="CHEMIN",
        help="Avec --only-source, pour un mapping deux sens : le côté local se "
             "limite à ces dossiers (ceux que les veilleurs du temps réel ont "
             "signalés) au lieu d'un parcours de tout l'arbre. Répétable. Code 6 : "
             "synchro deux sens en pause.",
    )
    parser.add_argument(
        "--reset-source", action="append", default=None, metavar="CHEMIN",
        help="RÉINITIALISE le(s) mapping(s) dont la 'source' est listée (répétable) : "
             "purge d'abord les entrées de cache du sous-arbre (le mapping retombe "
             "en attente / non complété), PUIS reconstruit via un passage --delete "
             "ciblé — identique à l'amorçage, donc le cache ressort armé "
             "(subtree_complete + delete_synced). Idempotent : rejouable autant de "
             "fois que voulu. Sert à repartir propre après un effacement du contenu "
             "distant (ex. fichiers au mauvais type MIME téléversés hors CLI). "
             "Implique --delete et restreint le passage à ces mappings (pas besoin "
             "de --only-source).",
    )
    parser.add_argument(
        "--wipe-remote", action="store_true",
        help="Avec --reset-source UNIQUEMENT : avant de reconstruire, envoie à la "
             "CORBEILLE (jamais définitif, quel que soit delete_mode) le dossier "
             "distant de chaque mapping réinitialisé. Sous garde-fou de montage "
             "(refusé si la source locale n'est pas saine). Idempotent : sans effet "
             "si le dossier distant est déjà absent. La corbeille Proton sert "
             "de filet ; purge-la toi-même après avoir vérifié le re-téléversement "
             "(elle ne se vide jamais d'elle-même).",
    )
    parser.add_argument(
        "--accept-account-change", action="store_true",
        help="Accepte explicitement un CHANGEMENT de compte Proton : si le cache "
             "a été bâti pour un autre compte que celui connecté, il est écarté "
             "et reconstruit pour le nouveau compte au fil du passage (les "
             "destinations seront (re)créées sur le nouveau Drive). Sans ce "
             "drapeau, le moteur REFUSE le passage (code 4) pour éviter un "
             "re-téléversement massif involontaire. Passé automatiquement par "
             "les actions « Amorcer le cache » et « Réinitialiser » du GUI.")
    parser.add_argument(
        "--no-rename-ext", action="store_true",
        help="DÉSACTIVE la normalisation des extensions pour CE passage, quel que "
             "soit le réglage persistant (config.py / GUI). Sans ce drapeau, "
             "effective_rename_ext décide : un faux explicite reste arrêté, un vrai "
             "explicite après la migration du GUI reste allumé, sinon le "
             "contournement ne reste actif que pour un CLI antérieur à 0.5.0 "
             "(IMG.JPG -> IMG.jpg). En cas de collision avec une cible existante, "
             "on n'écrase jamais (suffixe configurable, voir "
             "rename_ext_collision_suffix dans settings.json). Ne touche pas aux "
             "dossiers ni aux fichiers exclus. Chaque renommage est journalisé "
             "(renamed-extensions.log).",
    )
    parser.add_argument(
        "--check-lock", action="store_true",
        help="Sonde UNIQUEMENT le verrou : un autre passage tourne-t-il déjà ? "
             "Sort code 0 = verrou libre, code 1 = verrou tenu. Ne synchronise "
             "rien, ne touche pas au cache, relâche immédiatement le verrou. "
             "Utilisé par le consommateur temps réel pour éviter de lancer des "
             "passages voués à l'échec code 1 quand un lancement manuel/planifié "
             "tient le verrou.",
    )
    parser.add_argument(
        "--install-probe", action="store_true",
        help="Télécharge la sonde d'événements (proton-sync-events) attendue "
             "par cette version, depuis la release du projet sur GitHub, en "
             "vérifie l'empreinte SHA-256 et la version, puis la place à côté "
             "des scripts (ou dans ~/.local/bin si ce dossier n'est pas "
             "accessible en écriture). Ne synchronise rien. Ensuite : "
             "proton-sync-events auth login.",
    )
    parser.add_argument(
        "--export-cache-json", action="store_true",
        help="Retour arrière avant de réinstaller une version antérieure : "
             "réécrit le fichier cache JSON de ce fichier de mappings depuis "
             "la base de synchro, où le cache vit désormais, et retire la "
             "marque de versement. Ne synchronise rien. Une version antérieure "
             "retrouve un cache à jour ; celle-ci le reversera dans la base à "
             "son prochain passage.",
    )
    args = parser.parse_args()
    # True : garde-fou coupé partout ; sinon les dossiers distants autorisés.
    allow_mass = (True if args.allow_mass_delete
                  else frozenset(args.allow_mass_delete_in or ()))

    # --wipe-remote n'a de sens qu'avec --reset-source (il vide le distant AVANT la
    # reconstruction). Le refuser seul évite un effacement distant hors du cadre
    # sécurisé de la réinitialisation.
    if args.wipe_remote and not args.reset_source:
        print(_("❌ --wipe-remote requires --reset-source."))
        sys.exit(2)

    # Sonde d'authentification pure (--check-auth) : réutilise EXACTEMENT le même
    # test que le passage normal (check_auth ci-dessus), mais sans prendre le
    # verrou (c'est une simple lecture) et sans rien synchroniser. Placée AVANT
    # l'acquisition du verrou, exprès : sinon la sonde échouerait dès qu'un vrai
    # passage tourne, ce qui n'a rien à voir avec l'état du trousseau.
    if args.check_auth:
        _cli = cli_path()
        if not (appconfig.cli_is_usable(_cli) if _HAS_CONFIG else os.path.isfile(_cli)):
            print(_("❌ proton-drive binary not found at {p}").format(p=_cli))
            sys.exit(2)
        ok, _err = check_auth()
        sys.exit(0 if ok else 2)

    # Sonde de verrou pure (--check-lock) : teste EXACTEMENT le même flock, sur le
    # même LOCK_FILE, que l'acquisition réelle ci-dessous — mais le relâche aussitôt
    # et ne synchronise rien. code 0 = libre, code 1 = tenu par un autre passage.
    if args.check_lock:
        probe_fp = open(LOCK_FILE, "w")
        try:
            fcntl.flock(probe_fp, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            sys.exit(1)          # verrou tenu par un autre passage
        else:
            fcntl.flock(probe_fp, fcntl.LOCK_UN)   # libre : on relâche tout de suite
            probe_fp.close()
            sys.exit(0)

    # Installation de la sonde (--install-probe) : le même geste que le bouton
    # de l'éditeur et l'étape de l'assistant, pour qui n'ouvre jamais
    # l'interface. Le seul téléchargement du moteur, et seulement sur demande.
    if args.install_probe:
        import twoway_events
        shown = {"tens": 0}

        def progress(done, total):
            # Une ligne à chaque dizaine franchie : 10 %, 20 % … 100 %.
            if total:
                tens = int(done * 100 / total) // 10
                if tens > shown["tens"]:
                    shown["tens"] = tens
                    print("   " + _("{p} % downloaded").format(p=tens * 10),
                          flush=True)
        print(_("Downloading the events probe {v} from {u}").format(
            v=twoway_events.PROBE_VERSION, u=twoway_events.probe_download_url()),
            flush=True)
        ok, message, path = twoway_events.install_probe(progress=progress)
        print(("✓ " if ok else "❌ ") + message)
        if ok:
            # Sa session est dans le trousseau, pas dans le fichier : une sonde
            # remplacée reste souvent connectée. Le compte n'est pas comparé à
            # celui du CLI (il faudrait interroger le CLI) : le passage suivant
            # le fait, et met le deux sens en pause s'il diffère.
            auth = twoway_events.probe_auth_status()
            if auth.state == twoway_events.SIGNED_IN:
                print(_("It is already signed in to {u}.").format(
                    u=auth.primary or ""))
                print(_("To check:"))
                print("   " + path + " auth status")
            else:
                print(_("Next step, to connect it to your Proton account (a "
                        "browser window opens):"))
                print("   " + path + " auth login")
                print(_("Then, to check:"))
                print("   " + path + " auth status")
        sys.exit(0 if ok else 1)

    # Normalisation des extensions : réglage PERSISTANT (config.py / GUI), avec
    # --no-rename-ext comme surcharge ponctuelle qui force TOUJOURS l'arrêt pour
    # ce passage. Calculé APRÈS --check-auth et --check-lock : ces sondes ne
    # renomment rien, et la décision interroge la version du CLI (un processus
    # Bun de plusieurs secondes la première fois). Le moteur ne réécrit pas
    # rename_ext_enabled ni rename_ext_auto_disabled.
    if _HAS_CONFIG:
        effective_rename_ext = (
            appconfig.effective_rename_ext(cli_supports_shared_delete)
            and not args.no_rename_ext
        )
        effective_collision_suffix = appconfig.rename_ext_collision_suffix()
    else:
        effective_rename_ext = not args.no_rename_ext
        effective_collision_suffix = _EXT_COLLISION_SUFFIX_DEFAULT

    # À partir d'ici, on fait un VRAI passage : le fichier de mappings est requis
    # (les sondes --check-auth / --check-lock ci-dessus sont déjà sorties sans lui).
    if not args.config:
        print(_("❌ A mappings file is required (config).") )
        sys.exit(2)

    # Verrou : empêche qu'une seconde instance démarre alors qu'une première
    # tourne encore (ex. cron qui se déclenche pendant un passage manuel, ou
    # deux planifications qui se chevauchent). flock est libéré automatiquement
    # par l'OS à la fin du processus, propre ou brutale (kill, Ctrl+C, crash) —
    # pas de risque de verrou orphelin.
    lock_fp = open(LOCK_FILE, "w")
    try:
        fcntl.flock(lock_fp, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        if args.twoway_poll:
            # La relève du temps réel (toutes les 30 s) : un passage tourne,
            # elle repassera. Code réservé à ce cas, sans rien afficher : le
            # code 1 est aussi celui de toute erreur Python non rattrapée, et
            # le consommateur ne pouvait pas distinguer « occupé » de
            # « planté » — une relève qui plantait restait muette.
            sys.exit(POLL_LOCKED)
        print(_("❌ Another instance of proton_sync.py is already running."))
        print(_("   Lock: {p}").format(p=LOCK_FILE))
        print(_("   (If you are sure no other instance is running, delete this file.)"))
        sys.exit(1)

    if args.export_cache_json:
        _exported = Cache(_cache_file(args.config), db_path=_cache_db(args.config))
        _n = _exported.export_json()
        print(_("Cache written to {p}: {n} folder(s). It will be moved into the "
                "sync database again at the next pass of this version.").format(
                    p=_exported.path, n=_n))
        sys.exit(0)
    nodes_begin(args.config, args.dry_run)

    # Horloge du passage : sert à last-run.json, y compris si l'auth échoue
    # juste après. Pas avant le verrou : un code 1 ne publie rien.
    _RUN.reset()
    _RUN.started_at = _iso_offset_now()

    # Relève du temps réel (--twoway-poll) : une lecture de la sonde pour tous
    # les mappings deux sens, AVANT tout appel au CLI. Rien de nouveau : on sort
    # sans rien afficher ni écrire (un tick calme ne laisse aucune trace). Sinon
    # le passage continue, limité aux mappings deux sens, avec la lecture déjà
    # faite et sans parcours du côté local (les veilleurs s'en chargent).
    if args.twoway_poll:
        import twoway_events
        _poll_uploads, _poll_global_ex = load_config(args.config)
        _poll_sources, _poll_pause, _poll_checks = twoway_events.poll(
            args.config, load_sync_mappings(args.config), _poll_uploads,
            global_ex=_poll_global_ex)
        if _poll_checks:
            # Les dossiers Proton des mappings à sens unique, vérifiés dans la
            # même lecture : la marque ♻ suit, et les passages du temps réel
            # (--subpath) la respectent. Sous le verrou du moteur, comme tout
            # passage : le cache n'a qu'un écrivain à la fois.
            _pc = Cache(_cache_file(args.config), db_path=_cache_db(args.config),
                        migrate=not args.dry_run)
            _apply_destination_checks(
                [m for m in _poll_uploads if isinstance(m, dict)
                 and m.get("type") == "folder" and m.get("source")
                 and m.get("dest_parent")],
                _poll_checks, _pc, dry_run=args.dry_run, quiet=True)
        if _poll_pause:
            print("  \u23f8 " + _("Two-way sync paused: {r}").format(r=_poll_pause))
            sys.exit(6)
        if not _poll_sources:
            sys.exit(0)
        args.only_source = _poll_sources

    _cli = cli_path()
    if not (appconfig.cli_is_usable(_cli) if _HAS_CONFIG else os.path.isfile(_cli)):
        # Explication PARTAGÉE avec le GUI (config.cli_unusable_explanation) :
        # l'ancien texte ne parlait que de PROTON_DRIVE_CLI, alors qu'un
        # utilisateur du GUI n'a pas besoin de cette variable — le champ de la
        # fenêtre Configuration lui suffit. Trois messages divergents pour un
        # même problème, c'était le défaut.
        print(_("❌ Proton CLI binary unusable: {p}").format(p=_cli))
        if _HAS_CONFIG:
            for line in appconfig.cli_unusable_explanation(_cli)[1:]:
                print(("   " + line) if line else "")
        sys.exit(1)

    # Vérification d'authentification AVANT tout traitement. Si le trousseau
    # n'est pas déverrouillé (session non ouverte au moment d'un déclenchement
    # automatique), on sort proprement avec un code distinct (2) et un message
    # clair, sans rien tenter d'uploader, sans toucher au cache. Le verrou est
    # libéré automatiquement à la sortie, et la tâche planifiée réessaiera plus
    # tard (ou dès que la session sera rouverte). Sonde TOLÉRANTE (reprise
    # 2,5 s) : un faux négatif transitoire — ex. une sonde du GUI qui tient le
    # trousseau à l'instant précis du démarrage — ne fait plus échouer le
    # passage ; un vrai verrouillage, lui, persiste sur les deux essais.
    ok, auth_err = check_auth_settled()
    if not ok:
        # DEUX hypothèses, jamais une seule affirmée : la sonde check_auth()
        # exécute `filesystem list /`, un VRAI appel réseau à Proton. Elle
        # échoue donc aussi bien sur un trousseau verrouillé que sur une panne
        # de service ou une coupure réseau. Le message n'affirmait que la
        # première cause ; en production, le 30 juillet, une panne Proton a
        # produit ce message entre deux dossiers synchronisés avec succès —
        # il envoyait rouvrir une session déjà ouverte. La ligne « CLI detail »
        # ci-dessous est la seule qui départage : elle doit rester visible.
        print("⚠ [auth-failed] " + _("Proton Drive authentication impossible — pass skipped."))
        print(_("   Two possible causes:"))
        print(_("   1. the graphical session is not open, so the secrets"))
        print(_("      keyring is locked and the CLI cannot read its credentials;"))
        print(_("   2. Proton is unreachable (service outage or network), since"))
        print(_("      this check performs a real request to Proton Drive."))
        if auth_err:
            print(_("   CLI detail: {e}").format(e=auth_err))
        print(_("   (This is not a serious error: the next run will retry."))
        print(_("    If the session is already open, look at the CLI detail"))
        print(_("    above before reconnecting: a temporary outage resolves"))
        print(_("    itself.)"))
        _finish_pass(2, _pass_mode(args), args.dry_run, completed=False)

    mappings, global_ex = load_config(args.config)
    sync_mappings = load_sync_mappings(args.config)
    # Liste COMPLÈTE, avant toute restriction (--only-source, --reset-source) :
    # la reprise des vérifications d'après les journaux porte sur tous les
    # mappings du fichier, pas seulement sur ceux de ce passage.
    all_mappings = list(mappings)
    # Conflits de dossiers d'arrivée : suppressions retenues en mémoire pour
    # tout le passage, AVANT toute restriction de portée.
    arrival_held = _hold_arrival_conflicts(mappings)
    _hold_sync_conflicts(mappings, sync_mappings, arrival_held)
    twoway_blocked = {}
    cross_checked = _hold_cross_file_conflicts(args.config, mappings, arrival_held,
                                               sync_mappings, twoway_blocked)

    # Le cache est indexé par le nom du fichier de mappings (sans son chemin).
    # Comme ça, déplacer le JSON ne casse pas le cache.
    cache_path = _cache_file(args.config)
    # Le versement dans la base attend un vrai passage : un essai à blanc ne
    # déplace rien.
    cache = Cache(cache_path, db_path=_cache_db(args.config),
                  migrate=not args.dry_run)
    # Sauvegarder le cache à la sortie (normale, Ctrl+C, exception non gérée).
    # En cas de kill -9 on perd les màj de ce passage, mais le cache du passage
    # précédent reste intact (écriture atomique via tmp+rename).
    atexit.register(cache.save)

    # ── GARDE-FOU changement de COMPTE Proton ──────────────────────────────
    # Le cache décrit le Drive du compte qui l'a bâti (estampille __meta__).
    # Si le compte connecté a CHANGÉ, faire confiance au cache produirait une
    # sauvegarde silencieusement incomplète (« déjà à jour » pour des dossiers
    # absents du nouveau Drive) — et l'ignorer re-téléverserait TOUT sans
    # prévenir (heures de transfert déclenchées par un timer). Par défaut, le
    # moteur REFUSE donc le passage (code 4, rien touché) ; l'acceptation
    # explicite (--accept-account-change, passée par Amorcer/Réinitialiser du
    # GUI) écarte l'ancien cache et repart proprement sur le nouveau compte.
    # Cache jamais estampillé (anciens caches) : estampillé avec le compte
    # courant, sans ré-amorçage — installations existantes intactes.
    current_account = get_account_email()
    global CURRENT_ACCOUNT
    CURRENT_ACCOUNT = current_account
    stamped_account = cache.account()
    if stamped_account and current_account and stamped_account != current_account:
        if args.accept_account_change:
            print("⚠ [account-changed] " + _("Account change accepted "
                  "({a} → {b}) — the previous cache is discarded and will be "
                  "rebuilt for the new account.").format(
                  a=stamped_account, b=current_account))
            # Les journaux de vérification parlent de l'ANCIEN compte : on ne
            # les relira pas pour ce cache-ci (sha1_logs_read).
            cache.data = {Cache.META_KEY: {"account": current_account,
                                           "sha1_logs_read": Cache.SHA1_LOGS_READ}}
            cache.dirty = True
            # Same for the two-way mappings: what their database remembers
            # describes the old account's Drive. Forgotten, they are
            # reconciled as on a first pass, which deletes nothing.
            if sync_mappings and not args.dry_run:
                import twoway
                for m in sync_mappings:
                    if isinstance(m, dict) and m.get("source"):
                        twoway.forget_mapping(args.config, m["source"])
        else:
            print("⚠ [account-changed] " + _("The connected Proton account has "
                  "changed: this cache was built for {a}, but the session is "
                  "now {b}.").format(a=stamped_account, b=current_account))
            print(_("   Nothing was synced or modified — the cache describes "
                    "the OLD account's Drive."))
            print(_("   To proceed on the NEW account: run “Prime the cache” "
                    "(or reset the mappings). The destinations will be "
                    "(re)created on the new Drive."))
            _finish_pass(4, _pass_mode(args), args.dry_run, completed=False)
    elif current_account and not stamped_account:
        cache.set_account(current_account)

    # Sauvegarde sur SIGTERM/SIGINT. `atexit` ne s'exécute PAS sur un SIGTERM par
    # défaut (le processus est tué sans lever d'exception) — or SIGTERM est
    # justement ce qu'envoient `systemctl stop`, un reboot, ou l'arrêt du service
    # consommateur. Sans ce handler, la progression écrite en mémoire pendant un
    # long parcours (delete_synced par sous-dossier) serait perdue. On écrit le
    # cache puis on quitte proprement (systemd laisse ~90 s avant le SIGKILL, très
    # largement le temps d'un os.replace atomique).
    def _save_and_exit(signum, frame):
        # Sauver la progression, et ne confirmer QUE si l'écriture a réussi (ne
        # jamais promettre à tort). En cas d'échec d'écriture, on quitte sans
        # message trompeur.
        saved = False
        try:
            saved = cache.save() is not False
        except Exception:
            saved = False
        if saved:
            try:
                print("\n" + _("⏹ Interrupted — cache progress saved: resuming will "
                      "skip what is already done (no restart from zero)."), flush=True)
            except Exception:
                pass
        # 128 + n : convention shell pour « terminé par le signal n ».
        os._exit(128 + signum)
    signal.signal(signal.SIGTERM, _save_and_exit)
    signal.signal(signal.SIGINT, _save_and_exit)

    mode = _("DRY-RUN (nothing will be transferred)") if args.dry_run else _("real")
    extras = []
    if args.verify_hash:
        extras.append("verify-hash")
    if args.ignore_cache:
        extras.append("ignore-cache")
    if args.delete:
        extras.append("delete")
    extras_str = f" [{', '.join(extras)}]" if extras else ""
    # Mappings deux sens que ce passage lancera (avant --only-source) : ils
    # comptent dans l'en-tête et sont numérotés à la suite des mappings à sens
    # unique (« ▶ Two-way mapping 4/4 »), pour que l'en-tête annonce le nombre
    # réel. Ceux qu'un chevauchement ou une entrée invalide écarte gardent leur
    # ligne « ⏭ » et ne sont pas comptés, comme ils ne sont pas lancés.
    twoway_runnable = []
    if sync_mappings and not args.reset_source:
        try:
            import twoway
            twoway_runnable, _tw_skipped = twoway.scope(
                sync_mappings, mappings, twoway_blocked)
        except Exception:
            twoway_runnable = []    # le passage deux sens dira lui-même pourquoi
    if args.twoway_poll or args.twoway_local:
        mappings = []       # le temps réel du deux sens ne lance que lui
    print(_("== Proton Drive sync — {n} entry(ies) — {m}{x} ==").format(
        n=len(mappings) + len(twoway_runnable), m=mode, x=extras_str))
    # Contrôle de version du CLI : le moteur tourne SANS ÉCRAN (timers systemd,
    # consommateur temps réel). Il ne doit JAMAIS s'interrompre pour un écart de
    # version — un logiciel de sauvegarde qui s'arrête en silence serait pire que
    # le problème évité. On signale, une ligne, et le passage continue. C'est
    # l'INTERFACE qui, elle, propose de quitter pour corriger la situation.
    _ver_status, _ver = cli_version_status()
    if _ver_status == "older":
        print(_("   ⚠  Proton CLI {v} is older than the tested {t} — some behaviours "
                "differ; consider updating.").format(v=_ver, t=CLI_TESTED_VERSION))
    elif _ver_status == "newer":
        print(_("   ⚠  Proton CLI {v} is newer than the tested {t} — not validated "
                "by this project's tests.").format(v=_ver, t=CLI_TESTED_VERSION))
    elif _ver_status == "unknown":
        print(_("   ⚠  Could not determine the Proton CLI version (tested: {t})."
                ).format(t=CLI_TESTED_VERSION))
    # La sonde d'événements, même règle : une ligne si une autre version que
    # celle attendue est installée, et le passage continue. Absente ou
    # illisible : rien ici (la ligne de la sonde le dit, quand elle sert).
    try:
        import twoway_events as _twe
        _pstate, _pver = _twe.probe_install_state()
        if _pstate == _twe.PROBE_OTHER:
            print(_("   ⚠  Events probe {v} installed, this version expects {e}: "
                    "install it with --install-probe (or from the editor)."
                    ).format(v=_pver, e=_twe.PROBE_VERSION))
    except Exception:
        pass
    # Mappings demandant les révisions alors que le CLI ne sait pas les créer.
    # UNE SEULE ligne pour tout le passage : la cause est unique (la version du
    # CLI), pas le mapping — la répéter à chaque dossier noierait le journal.
    # Posée ici, juste après l'avertissement de version, car les deux se
    # répondent. Rien n'est perdu par ce repli : les révisions DÉJÀ créées
    # restent chez Proton, seul leur enrichissement s'interrompt.
    if not cli_supports_revisions():
        _n_rev = sum(1 for m in mappings if m.get("conflict_mode") == "revision")
        if _n_rev:
            _vmin = ".".join(str(x) for x in REVISION_MIN_VERSION)
            if cli_version():
                print(_("   ⚠  {n} mapping(s) ask for file revisions, which needs "
                        "Proton CLI {v} or newer — falling back to replace "
                        "(previous versions go to the trash instead of being kept "
                        "with the file). Already created revisions are untouched."
                        ).format(n=_n_rev, v=_vmin))
            else:
                # Version INDÉTERMINABLE : ne pas affirmer « trop ancien », ce
                # qu'on ne sait pas. Le repli est le même (choix conservateur),
                # mais la cause annoncée doit être la vraie.
                print(_("   ⚠  {n} mapping(s) ask for file revisions, but the Proton "
                        "CLI version could not be determined ({v} or newer is "
                        "required) — falling back to replace. Already created "
                        "revisions are untouched."
                        ).format(n=_n_rev, v=_vmin))

    n_known = sum(1 for k in cache.data if k != Cache.META_KEY)
    # Où le cache vit réellement : la base une fois le fichier versé. (La
    # reprise des vérifications SHA1 d'après les journaux ne lit que des
    # journaux antérieurs, qui nomment encore le fichier.)
    print(_("   Cache: {p} ({n} known folder(s))").format(
        p=cache.db_path if cache._backend == "db" else cache_path, n=n_known))
    if args.verify_hash and not args.dry_run:
        # En vérification SHA1, aucun dossier n'est sauté : annoncer un passage
        # long plutôt que la « reprise » rassurante d'un passage ordinaire.
        print(_("   🔍 SHA1 check: every folder is examined again and every "
                "file of the same size is read in full — a long pass."))
    elif n_known > 0 and not args.ignore_cache and not args.dry_run and not args.reset_source:
        # Cache déjà peuplé : rassurer que le travail enregistré ne sera pas refait
        # (le moteur SAUTE les dossiers connus/inchangés — il ne reprend pas à un
        # curseur). Couvre notamment le cas d'une coupure de courant, où le message
        # d'interruption n'a pas pu s'afficher. (Pas pour une réinitialisation, qui
        # va justement purger le cache des mappings visés.)
        print(_("   ↺ Resuming on an existing cache — work already recorded won't "
                "be redone (unchanged folders are skipped)."))
    if global_ex:
        n_names = len(global_ex.names)
        n_pat = len(global_ex.patterns)
        print(_("   Global exclusions: {n} name(s), {p} pattern(s)").format(n=n_names, p=n_pat))
    # ── Restriction éventuelle à certains mappings (--only-source) ──────────
    # Amorçage ciblé du cache : on ne garde que les mappings choisis, tout en
    # gardant la sémantique passage complet (marque subtree_complete). Sans
    # l'option, on traite tous les mappings.
    # IMPORTANT : appliquée AVANT le message « mode SUPPRESSION » ci-dessous, pour
    # que le comptage allow_delete porte sur la PORTÉE RÉELLE du passage. Sinon,
    # amorcer un seul mapping additif afficherait quand même l'avertissement en
    # comptant les mappings miroir du reste du fichier (bug constaté).
    if args.only_source:
        wanted = {os.path.normpath(s) for s in args.only_source}
        kept = [m for m in mappings if os.path.normpath(m.get("source", "")) in wanted]
        n_all = len(mappings) + len(twoway_runnable)
        mappings = kept
        twoway_runnable = twoway.restrict(twoway_runnable, args.only_source) \
            if twoway_runnable else []
        print(_("   ⟳ Restricted to {n} selected mapping(s)"
                " (of {t}).").format(n=len(mappings) + len(twoway_runnable),
                                     t=n_all))

    if args.delete:
        n_del = sum(1 for m in mappings if m.get("allow_delete"))
        n_perm = sum(1 for m in mappings
                     if m.get("allow_delete") and m.get("delete_mode") == "permanent")
        # N'avertir QUE si au moins un mapping de la PORTÉE (après --only-source)
        # est réellement en miroir. --delete peut être passé globalement
        # (amorçage/reset) alors que tous les mappings visés sont additifs : dans
        # ce cas rien ne sera supprimé, et afficher « mode ELIMINATION actif »
        # serait trompeur et inutilement alarmant.
        if n_del > 0:
            print(_("   ⚠  DELETION mode active — {n} mapping(s) with allow_delete").format(n=n_del))
            # Mappings encore réglés sur "permanent" : le réglage n'est PLUS
            # honoré (voir remote_trash). UNE ligne par passage — la cause est
            # unique (le CLI), pas le mapping. On ne migre pas la valeur : elle
            # reste telle que l'utilisateur l'a écrite, et redeviendra effective
            # si le CLI le permet un jour.
            if n_perm:
                print(_("   ⚠  {n} mapping(s) are set to PERMANENT deletion, which the "
                        "Proton CLI no longer allows reliably — they will delete to the "
                        "TRASH instead. Set them to trash mode to silence this."
                        ).format(n=n_perm))
            if not _HAS_MOUNT_CHECK:
                print(_("   ⚠  mount_check.py missing: ALL deletions will be "
                  "refused (safety guard)."))
        if not _HAS_MAPPING_KEYS:
            print(_("   ⚠  mapping_keys.py missing: ALL deletions will be "
                    "refused (safety guard)."))
        elif not cross_checked:
            print(_("   ⚠  the mappings files of the installed services could not "
                    "be read: ALL deletions will be refused (safety guard)."))

    # ── Mode TEMPS RÉEL (--subpath) ────────────────────────────────────────
    # Si --subpath est fourni, on synchronise UNIQUEMENT ce sous-dossier dans le
    # mapping identifié par --mapping-source, puis on sort. Tout le reste de la
    # logique (boucle sur tous les mappings) est inchangé et ne s'exécute pas
    # dans ce mode. C'est purement additif : sans --subpath, comportement normal.
    if args.subpath:
        if not args.mapping_source:
            print(_("❌ --subpath requires --mapping-source to identify the mapping."))
            sys.exit(1)
        target_source = os.path.normpath(args.mapping_source)
        target = None
        for m in mappings:
            if os.path.normpath(m["source"]) == target_source:
                target = m
                break
        if target is None:
            for m in sync_mappings:
                if isinstance(m, dict) and os.path.normpath(m.get("source", "")) == target_source:
                    # Pas de sous-arbre en temps réel pour le deux sens : il
                    # est traité par un passage complet.
                    print(_("  ⏭ Two-way mapping skipped (not handled by a "
                            "single-subtree pass): {s}").format(s=m["source"]))
                    _finish_pass(0, "subpath", args.dry_run, completed=True)
        if target is None:
            print(_("❌ No mapping with source = {s}").format(s=args.mapping_source))
            sys.exit(1)
        if target["type"] != "folder":
            print(_("❌ --subpath only applies to 'folder' mappings "
                  "(this one is '{t}').").format(t=target["type"]))
            sys.exit(1)

        print(_("== REAL-TIME sync — subpath of a mapping — {m} ==").format(m=mode))
        print(_("   Mapping: {s}  =>  {d}").format(s=target["source"], d=target["dest_parent"]))
        # Destination marquée ♻ : rien n'est envoyé (sinon l'envoi recréerait
        # le dossier à l'ancien endroit). La marque seule : la sonde n'est pas
        # lancée pour chaque dossier mûr ; les passages complets la consultent.
        _gone = _check_destinations([target], cache, args.config,
                                    dry_run=args.dry_run, verbose=args.verbose,
                                    use_probe=False)
        if _gone:
            for _line in _gone.values():
                print(_line)
            _RUN.add("destinations_missing", len(_gone))
            _RUN.mappings_total = 1
            _finish_pass(5, "subpath", args.dry_run, completed=True)
        if args.delete:
            print(_("   ⚠  Deletion propagation requested (--delete)"))
        _print_arrival_holds([target], arrival_held, args.delete)
        eff_ex = mapping_exclusions(target, global_ex)
        _RUN.mappings_total = 1
        _relisted = ([] if args.dry_run
                     else _relist_take(target, cache, under=args.subpath))
        result = sync_subpath(target, args.subpath, dry_run=args.dry_run,
                     verbose=args.verbose, verify_hash=args.verify_hash,
                     cache=cache, ignore_cache=args.ignore_cache, exclusions=eff_ex,
                     delete=args.delete, rename_ext=effective_rename_ext,
                     collision_suffix=effective_collision_suffix,
                     global_ex=global_ex, allow_mass_delete=allow_mass)
        cache.save()
        if result == "cold":
            # Sous-dossier froid : rien n'a été traité, la planification prendra
            # le relais. Code 3 = signal dédié pour le consommateur (conserver le
            # marqueur, journaliser, ne pas compter comme un échec). Il gagne
            # sur le code 5 : rien n'a été tenté.
            _finish_pass(3, "subpath", args.dry_run, completed=False)
        if result == "ok" and not _RUN.has_failures():
            _RUN.mappings_complete = 1
            _relist_done(_relisted)
        # « failed » sort en 5 même si aucun compteur n'a bougé. Introuvable
        # et exclu renvoient None : ce n'est pas un échec.
        exit_code = 5 if (result == "failed" or _RUN.has_failures()) else 0
        _finish_pass(exit_code, "subpath", args.dry_run, completed=True)
    # ── Fin du mode temps réel ─────────────────────────────────────────────

    # ── Réinitialisation ciblée (--reset-source [+ --wipe-remote]) ──────────
    # 1) restreint le passage aux mappings choisis ; 2) purge leur cache (retour en
    # ⏳) ; 3) vide optionnellement leur dossier distant (corbeille, sous garde-fou) ;
    # 4) force --delete pour que la reconstruction ressorte un cache ARMÉ
    # (subtree_complete + delete_synced), exactement comme l'amorçage. Idempotent.
    # Un passage restreint ne voit qu'une partie du parc : health.json sera
    # FUSIONNÉ plutôt que remplacé (cf. publish_health). DEUX options restreignent
    # la portée — --only-source (amorçage ciblé) et --reset-source — et l'interface
    # se sert de la première même quand elle amorce TOUT le parc. Les oublier
    # ferait effacer, à chaque amorçage d'un seul mapping, ce qu'on sait des autres.
    full_pass = not (args.reset_source or args.only_source)
    if args.reset_source:
        wanted = {os.path.normpath(s) for s in args.reset_source}
        kept = [m for m in mappings if os.path.normpath(m.get("source", "")) in wanted]
        skipped = len(mappings) - len(kept)
        mappings = kept
        print(_("   ♻ RESET restricted to {n} selected mapping(s)"
                " (of {t}).").format(n=len(mappings), t=len(mappings) + skipped))
        # La reconstruction active --delete globalement, MAIS le moteur le filtre
        # par mapping (`mapping_delete = delete and allow_delete`) : un mapping
        # additif ne supprime rien et n'arme pas delete_synced (inutile), un
        # mapping miroir réconcilie son distant selon SON delete_mode et ressort
        # armé. Chaque mapping est donc reconstruit selon sa propre vocation.
        args.delete = True
        for m in mappings:
            src = m.get("source", "")
            # (a) Purge du cache du sous-arbre -> le mapping repasse en ⏳ tout de
            #     suite (écriture immédiate), donc plus aucune entrée « complète »
            #     périmée ne peut égarer un passage concurrent.
            n_purged = cache.purge_subtree(src)
            print(_("   ♻ {n} cache entry(ies) purged: {s}").format(
                  n=n_purged, s=os.path.basename(src.rstrip("/"))))
            # (b) Vidage distant optionnel (corbeille), avant reconstruction. Ne
            #     s'applique qu'aux mappings de type dossier ; un mapping fichier
            #     n'a pas de « dossier distant » propre à vider.
            if args.wipe_remote and m.get("type") == "folder":
                if not cross_checked or not _HAS_MAPPING_KEYS:
                    # Sans savoir quels mappings se marchent dessus, vider le
                    # dossier distant pourrait jeter ce qu'un autre y a déposé.
                    print(_("  ⛔ Remote wipe REFUSED: the mappings that share "
                            "Proton folders could not be determined (safety guard)."))
                    print(_("     Nothing deleted remotely — this mapping was NOT reset."))
                elif id(m) in arrival_held:
                    # Vider ce dossier jetterait aussi ce qu'un autre mapping y
                    # a déposé : même règle que les suppressions.
                    info = arrival_held[id(m)]
                    if len(info) > 5 and info[5]:
                        print(_("  ⛔ Remote wipe REFUSED: this mapping overlaps the "
                                "two-way mapping {o}.").format(o=info[0]))
                    elif info[4]:
                        print(_("  ⛔ Remote wipe REFUSED: this mapping's Proton "
                                "folder is the same as the one of {o}, in the "
                                "mappings file {f}, or nested with it.").format(
                                    o=info[0], f=info[4]))
                    else:
                        print(_("  ⛔ Remote wipe REFUSED: this mapping's Proton folder "
                                "is the same as the one of {o}, or nested with it.").format(
                                    o=info[0]))
                    print(_("     Nothing deleted remotely — this mapping was NOT reset."))
                else:
                    _wipe_mapping_remote(m, dry_run=args.dry_run, verbose=args.verbose)

    # État de santé accumulé au fil de la boucle : une entrée par mapping
    # réellement traité, publiée en une seule écriture à la fin.
    _print_arrival_holds(mappings, arrival_held, args.delete)
    health = []
    _take_unreadable()   # repart d'une ardoise propre pour le 1er mapping
    _RUN.mappings_total = len(mappings)

    # Destinations des mappings à sens unique : en place ? Une seule question à
    # la sonde pour tous, avant le premier envoi. Pas pour une réinitialisation,
    # qui recrée justement la destination des mappings visés.
    _gone = {}
    if not args.reset_source:
        _gone = _check_destinations(mappings, cache, args.config,
                                    dry_run=args.dry_run, verbose=args.verbose)

    # Reprise, une seule fois par cache, des vérifications SHA1 attestées par
    # les journaux de l'interface (voir import_sha1_from_logs). Seulement dans
    # un vrai passage complet : jamais en essai à blanc, ni en temps réel
    # (--subpath, traité plus haut).
    if not args.dry_run and not cache.sha1_logs_read():
        _n_logs = import_sha1_from_logs(
            cache, os.path.basename(cache_path), all_mappings,
            os.path.join(appconfig.APP_DIR if _HAS_CONFIG
                         else os.path.dirname(os.path.abspath(__file__)), "logs"))
        if _n_logs:
            print(_("   🔍 {n} mapping(s) already checked by SHA1, according to "
                    "earlier logs.").format(n=_n_logs))
        cache.save()

    for i, m in enumerate(mappings, 1):
        # En-tête par mapping : indique l'entrée en cours (source => destination).
        # Rétabli ici — la boucle normale ne l'affichait plus, contrairement au
        # mode --subpath (qui imprime « Mapping : ... »). Le compteur i/n aide à
        # suivre la progression sur un long passage.
        # En vérification SHA1, la mention est AJOUTÉE après la ligne d'origine,
        # sans la changer : la lecture des journaux s'appuie sur sa forme.
        _head = _("\n▶ Mapping {i}/{n} : {s}  =>  {d}").format(
            i=i, n=len(mappings) + len(twoway_runnable), s=m["source"],
            d=m["dest_parent"])
        if args.verify_hash:
            _head += _("  — SHA1 check of all content")
        print(_head)
        # Mapping neuf ou réinitialisé : aucune note dans le cache, donc le
        # premier passage compare déjà par SHA1 à taille égale.
        _fresh = (m.get("type") == "folder" and not args.dry_run
                  and not cache.has_entries_under(m["source"]))
        if not os.path.exists(m["source"]):
            print(_("  ❌ Source not found, skipped: {s}").format(s=m["source"]))
            _RUN.add("sources_missing")
            continue
        if os.path.normpath(m["source"]) in _gone:
            print(_gone[os.path.normpath(m["source"])])
            _RUN.add("destinations_missing")
            health.append((m["source"], False, []))
            continue
        # Exclusions effectives pour ce mapping = globales + propres au mapping.
        eff_ex = mapping_exclusions(m, global_ex)
        if m["type"] == "folder":
            _nodes_sent_before = _RUN.files_uploaded
            _NODES["created"] = False
            _relisted = [] if args.dry_run else _relist_take(m, cache)
            _root = (m["dest_parent"].rstrip("/") + "/"
                     + os.path.basename(os.path.normpath(m["source"])))
            if args.verify_pending:
                _verify_start(_root)
            # sync_folder_guarded applique le garde-fou de montage avant toute
            # suppression. Le mode de suppression (corbeille/définitif) est celui
            # déclaré dans le mapping ('delete_mode') — il fait foi.
            complete = sync_folder_guarded(m, m["source"], m["dest_parent"],
                                dry_run=args.dry_run, verbose=args.verbose,
                                verify_hash=args.verify_hash, cache=cache,
                                ignore_cache=args.ignore_cache, exclusions=eff_ex,
                                delete=args.delete, rename_ext=effective_rename_ext,
                                collision_suffix=effective_collision_suffix,
                                global_ex=global_ex,
                                allow_mass_delete=allow_mass)
            _verified = None
            if args.verify_pending:
                _verified = (_VERIFY["relisted"], _VERIFY["skipped"])
                _verify_stop()
                print(_("  🔍 {r} folder(s) read again, {s} already verified")
                      .format(r=_verified[0], s=_verified[1]))
            if complete:
                _RUN.add("mappings_complete")
                _relist_done(_relisted)
                # Une vérification reprenable qui n'a rien sauté a tout relu.
                _read_all = (args.verify_hash or args.ignore_cache or _fresh
                             or (_verified is not None and _verified[1] == 0))
                _unchanged = (_RUN.files_uploaded == _nodes_sent_before
                              and not _NODES["created"])
                if not args.dry_run and _read_all:
                    cache.mark_sha1_verified(m["source"], time.time())
                    # Même condition : chaque dossier du mapping a été listé
                    # sans échec. La base connaît alors tout son arbre Proton,
                    # sauf ce que ce passage a envoyé ou créé APRÈS ses
                    # listings : dans ce cas, pas de marque ; un passage qui
                    # relit tout sans rien changer la posera.
                    if _unchanged:
                        _nodes_mark_complete(_root)
                elif (not args.dry_run and _verified is not None and _unchanged
                        and _nothing_unverified(_root, eff_ex)):
                    # Vérification reprise : la marque ✅✅ (tout comparé dans
                    # un même passage) reste telle qu'elle était ; la base, elle,
                    # est complète dès qu'aucun dossier ne reste à vérifier.
                    _nodes_mark_complete(_root)
            health.append((m["source"], bool(complete), _take_unreadable()))
            _report_links()
        else:
            file_ok = sync_file(m["source"], m["dest_parent"], dry_run=args.dry_run, verbose=args.verbose,
                      verify_hash=args.verify_hash,
                      conflict_mode=m.get("conflict_mode", "replace"),
                      cache=cache, ignore_cache=args.ignore_cache,
                      exclusions=eff_ex)
            if file_ok:
                _RUN.add("mappings_complete")
            _report_links()
        # Checkpoint après chaque entrée du mapping : si la machine plante ou
        # qu'on reçoit un kill -9 plus tard, on garde au moins le travail des
        # mappings déjà entièrement traités. L'écriture atomique (tmp+rename)
        # garantit qu'on ne se retrouve jamais avec un cache corrompu.
        cache.save()

    # Mappings deux sens (clé "sync_mappings") : jamais lancés comme envois.
    # Les conflits de chevauchement et les directions inconnues sont écartés
    # avec une ligne de journal ; le reste passe par twoway.run_pass.
    if sync_mappings and not args.reset_source:
        import twoway
        for src, complete, unreadable in twoway.run_pass(
                sync_mappings, all_mappings, args.config, cache, global_ex,
                only_source=args.only_source, dry_run=args.dry_run,
                verbose=args.verbose,
                allow_mass_delete=allow_mass, delete=args.delete,
                full_check=args.twoway_full_check or args.verify_hash,
                blocked=twoway_blocked,
                first=len(mappings) + 1,
                total=len(mappings) + len(twoway_runnable),
                local_dirs=([] if args.twoway_poll else args.twoway_local),
                reset=args.twoway_reset):
            health.append((src, complete, unreadable))

    # Publication de l'état de santé : ce que ce passage a constaté, réécrit
    # même quand tout va bien (une liste vide EST l'information « plus rien
    # d'illisible »). Jamais en dry-run, qui ne doit rien changer sur le disque.
    if not args.dry_run:
        publish_health(health, full_pass)
        illisibles = sum(len(u) for _s, _c, u in health)
        if illisibles:
            # Récapitulatif en fin de passage. Le détail a défilé des milliers de
            # lignes plus haut ; c'est ici qu'un humain le lira. On borne la
            # portée : seuls ces dossiers sont concernés, le reste est synchronisé.
            print("\n" + _("⚠  {n} folder(s) could not be read — their contents are "
                           "NOT backed up and real-time is disabled for them. "
                           "The rest of the mappings synced normally.")
                  .format(n=illisibles))
            for _s, _c, unreadable in health:
                for chemin in unreadable:
                    print("   • " + chemin)

    if args.reset_source and not args.dry_run and mappings:
        # Le dossier Proton d'un mapping réinitialisé vient d'être recréé :
        # la sonde retient son nouvel identifiant tout de suite. Sinon, au
        # passage suivant, elle le prendrait pour « un autre dossier qu'avant »
        # et ferait tout comparer de nouveau pour rien. Rien n'est affiché.
        try:
            import twoway_events
            twoway_events.check_destinations(mappings, args.config)
        except Exception:
            pass

    exit_code = 5 if _RUN.has_failures() else 0
    if (exit_code == 0 and (args.twoway_poll or args.twoway_local)
            and _RUN.to_dict().get("twoway_paused", 0)):
        # Le temps réel garde alors ses marqueurs et espace ses relances.
        exit_code = 6
    _finish_pass(exit_code, _pass_mode(args), args.dry_run, completed=True)


if __name__ == "__main__":
    main()
