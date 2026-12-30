#!/usr/bin/env python3
"""
config.py — Single source of truth for per-installation settings and per-user
runtime data directories, shared by the GUI, the engine and the daemons on the
local-machine side (no parallel logic, no duplicated constants).

Two concerns:

  1. Typed settings on top of the SAME settings.json already used by i18n.py
     for the language preference — one file, one atomic-write mechanism, no
     second config format:
       - nas_enabled                   (bool)
       - nas_mount_path                (str)
       - proton_cli_path               (str or None = built-in resolution)
       - rename_ext_enabled            (bool)
       - rename_ext_collision_suffix   (str)
       - rename_ext_whitelist          (list[str])
       - cli_stall_minutes             (int)
       - cli_stall_max_kills           (int)
       - mass_delete_guard             (bool; on for a new installation,
                                        off for an earlier one that never
                                        wrote it — see mass_delete_guard())
       - max_delete_min                (int)
       - max_delete_ratio              (float)
       - create_thumbnails             (bool, on by default)
       - nas_service_account           (str, "" = no service file built)

  2. DATA_DIR and its subpaths (cache, queue, logs): a single computed
     location per installation (~/.proton-drive-sync), with a ONE-TIME, safe
     migration from the legacy split locations (~/.proton_sync_cache and
     ~/.proton_sync) the first time this module is imported after the update.
     A rename within the same filesystem does not touch file contents: the
     existing cache is preserved as-is — no re-scan needed.

Import pattern (mirrors i18n.py, for resilience if this file is ever missing
from a deployment):

    try:
        import config as appconfig
    except ImportError:
        appconfig = None   # callers fall back to their own built-in defaults
"""
__version__ = "1.14.0"   # version propre à CE fichier ; incrémentée quand il change (indépendant de GitHub)

import json
import re
import os

import paths

try:
    import i18n
    from i18n import _
    _HAS_I18N = True
except ImportError:
    _HAS_I18N = False
    def _(s):
        return s

APP_DIR = os.path.dirname(os.path.abspath(__file__))
# Résolution partagée avec i18n (paths.settings_path) : PROTON_SYNC_SETTINGS,
# sinon ~/.config/proton-drive-cli-sync/settings.json, avec copie unique depuis
# APP_DIR/settings.json s'il existe. _SETTINGS_PATH est l'instantané à
# l'import ; les lectures repassent par paths.
_SETTINGS_PATH = paths.settings_path()

# ─────────────────────────────────────────────────────────────────────────
#  1) Réglages typés (settings.json)
# ─────────────────────────────────────────────────────────────────────────

DEFAULTS = {
    # Défaut False : un nouvel utilisateur démarre en mode LOCAL SEUL (pas de NAS),
    # sans messages « NAS injoignable » parasites. Activer un NAS est un choix
    # explicite (case « Use a NAS » + point de montage + identité + chemins). Ne
    # touche PAS les installs existantes : leur settings.json contient déjà la clé
    # nas_enabled, donc get() lit leur valeur, pas ce défaut.
    "nas_enabled": False,
    "nas_mount_path": "/media/home_nas",
    "proton_cli_path": None,          # None = résolution intégrée (voir resolve_proton_cli)
    "rename_ext_enabled": True,
    # Trace que la désactivation D'OFFICE de la normalisation d'extensions a eu
    # lieu (CLI ≥ 0.5.0 : le type de média est correct même en majuscules).
    # False par défaut = « pas encore faite ». Une fois passée à True, l'interface
    # ne retouche PLUS JAMAIS rename_ext_enabled : le choix de l'utilisateur prime.
    "rename_ext_auto_disabled": False,
    "rename_ext_collision_suffix": "_ProtonEditExt",
    # Extensions dont la normalisation apporte QUELQUE CHOSE. La normalisation
    # n'a plus qu'un seul usage depuis le CLI 0.5.0 : réparer des fichiers
    # téléversés AVANT lui, restés sans vignette faute d'un type de média
    # reconnu. Or seuls les formats que Proton sait prévisualiser ont une
    # vignette : renommer un .CFG de routeur ou un .Backup de téléphone modifie
    # un fichier de l'utilisateur sans rien réparer, et peut entretenir une
    # boucle si un agent externe (FolderSync, rsync…) recrée le nom d'origine à
    # chaque passe. Liste vide = AUCUNE restriction (comportement d'avant, tout
    # est normalisé) — un utilisateur qui vide le champ retrouve l'ancien monde.
    "rename_ext_whitelist": [
        # Images
        "jpg", "jpeg", "png", "gif", "webp", "heic", "heif", "bmp", "tif", "tiff", "svg",
        # Vidéo
        "mp4", "mov", "m4v", "avi", "mkv", "webm", "3gp",
        # Audio
        "mp3", "m4a", "aac", "flac", "wav", "ogg", "opus",
        # Documents
        "pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx",
        "odt", "ods", "odp", "txt", "md",
    ],
    # Disjoncteur d'envoi : minutes d'immobilité TOTALE du CLI au-delà
    # desquelles le moteur le considère bloqué et le tue. Mesuré en prod : un
    # envoi sain a une phase finale calme d'environ 1 min 30 (attente de
    # l'accusé de réception), alors qu'un vrai blocage dure indéfiniment — 5
    # minutes laissent donc plus de trois fois la marge observée. 0 = désactivé.
    "cli_stall_minutes": 5,
    # Nombre de coupures CONSÉCUTIVES tolérées sur un même envoi avant abandon.
    # 0 = illimité (défaut) : le moteur réessaie indéfiniment, ce qui est le
    # comportement sûr tant qu'on n'a pas observé de blocage systématique.
    "cli_stall_max_kills": 0,
    # Garde-fou de suppression de masse, ALLUMÉ pour une installation NEUVE
    # (il protège aussi les fichiers locaux d'un mapping bidirectionnel). Une
    # valeur écrite dans settings.json est toujours respectée. Une installation
    # d'AVANT qui n'a rien d'écrit le garde éteint, comme il l'était : voir
    # mass_delete_guard(). Éteint, une suppression est prise comme
    # intentionnelle, quel qu'en soit le nombre.
    # Allumé, un dossier distant où un passage enverrait à la corbeille au moins
    # `max_delete_min` éléments ET plus de `max_delete_ratio` de ses enfants
    # n'est pas touché. Seuils surchargeables par mapping (mêmes clés).
    # --allow-mass-delete coupe le garde-fou pour un seul passage.
    "mass_delete_guard": True,
    "max_delete_min": 20,
    "max_delete_ratio": 0.5,
    # Vignettes créées par le CLI à l'envoi (images, par exemple). Activées
    # par défaut (comportement du CLI) ; décochées, chaque envoi passe
    # --skip-thumbnails. Ne touche pas aux fichiers déjà sur Proton.
    "create_thumbnails": True,
    "tray_enabled": False,            # icône d'état dans la barre des tâches (tray_indicator.py)
    "account_name": None,             # identité NAS stable (None = auto : amorçage intelligent)
    # Correspondance des chemins de DONNÉES entre cette machine (desktop) et le
    # NAS, pour le cas où le NAS voit les mêmes dossiers sous d'autres chemins
    # (ex. Synology : /volume1/... côté NAS vs /media/nas1/... côté desktop).
    # Liste de paires {"local": "<chemin desktop>", "nas": "<chemin NAS>"}.
    # VIDE = chemins identiques des deux côtés (cas d'un NAS Linux monté à
    # l'identique) -> aucune traduction. Utilisée UNIQUEMENT par le watcher NAS
    # (surveillance + écriture des marqueurs) ; poussée avec la config.
    "nas_path_map": [],
    # Compte du NAS sous lequel tourne le watcher NAS. Sert seulement à
    # FABRIQUER le fichier proton-nas-watch.service poussé avec les scripts
    # (« 💾 Installer / Mettre à jour », assistant de démarrage). Vide = aucun
    # fichier de service fabriqué : une installation existante dont le service
    # a été écrit à la main garde exactement son comportement.
    "nas_service_account": "",
}

# Caractères interdits dans le suffixe de collision : casseraient un nom de
# fichier ou un chemin (séparateurs, guillemets).
_SUFFIX_FORBIDDEN = set("/\\\"'")


def _read_raw():
    """Lecture brute de settings.json. Utilise i18n.py si présent (mécanisme
    déjà testé), sinon un repli minimal (même fichier, même format)."""
    if _HAS_I18N:
        return i18n._read_settings()
    try:
        with open(paths.settings_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_raw(key, value):
    """Écriture atomique d'une clé (préserve les autres). Utilise i18n.py si
    présent, sinon un repli minimal identique à son mécanisme."""
    if _HAS_I18N:
        return i18n.write_setting(key, value)
    data = _read_raw()
    path = paths.settings_path()
    if not os.path.exists(path):
        # Le fichier va naître : voir first_write_settings().
        for name, start in first_write_settings().items():
            data.setdefault(name, start)
    data[key] = value
    tmp = path + ".tmp"
    try:
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, mode=0o700, exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
        os.chmod(path, 0o600)
        return True
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return False


def get(key, default=None):
    """Valeur d'un réglage : settings.json si la clé y est, sinon le défaut
    connu de ce module, sinon `default`."""
    data = _read_raw()
    if key in data:
        return data[key]
    if key in DEFAULTS:
        return DEFAULTS[key]
    return default


def _put(key, value):
    """Persiste un réglage (préserve les autres clés). Retourne True si OK."""
    return _write_raw(key, value)


# ---------- accesseurs typés (un par réglage) ----------

def nas_enabled():
    return bool(get("nas_enabled"))


def set_nas_enabled(value):
    return _put("nas_enabled", bool(value))


def nas_mount_path():
    v = get("nas_mount_path")
    return v if isinstance(v, str) and v.strip() else DEFAULTS["nas_mount_path"]


def set_nas_mount_path(path):
    path = (path or "").strip()
    if not path:
        return False
    return _put("nas_mount_path", path)


def nas_path_map():
    """Liste de paires de correspondance de chemins de données desktop<->NAS.
    Chaque élément : {"local": "<chemin desktop>", "nas": "<chemin NAS>"}. Filtre
    les entrées mal formées ou vides. Liste vide = aucune traduction."""
    raw = get("nas_path_map")
    out = []
    if isinstance(raw, list):
        for it in raw:
            if not isinstance(it, dict):
                continue
            loc = (it.get("local") or "").strip()
            nas = (it.get("nas") or "").strip()
            if loc and nas:
                out.append({"local": loc, "nas": nas})
    return out


def set_nas_path_map(pairs):
    """Persiste la liste de paires (chacune {local, nas}). Ignore les entrées
    incomplètes. Accepte une liste vide (= pas de traduction)."""
    clean = []
    for it in (pairs or []):
        if not isinstance(it, dict):
            continue
        loc = (it.get("local") or "").strip()
        nas = (it.get("nas") or "").strip()
        if loc and nas:
            clean.append({"local": loc, "nas": nas})
    return _put("nas_path_map", clean)


# Nom de compte acceptable dans un fichier systemd : une lettre, puis lettres,
# chiffres, « . », « _ », « - », sans blanc ni retour à la ligne (une valeur libre pourrait
# injecter des lignes dans le fichier de service).
_ACCOUNT_RE = re.compile(r"[A-Za-z][A-Za-z0-9._-]{0,31}")


def valid_account_name(name):
    # fullmatch : « $ » accepterait un saut de ligne final.
    return bool(isinstance(name, str) and _ACCOUNT_RE.fullmatch(name))


def nas_service_account():
    v = get("nas_service_account")
    v = v.strip() if isinstance(v, str) else ""
    return v if valid_account_name(v) else ""


def set_nas_service_account(name):
    """Enregistre le compte du service NAS. Vide = aucun fichier fabriqué.
    Retourne False pour un nom invalide (rien n'est écrit)."""
    name = (name or "").strip()
    if name and not valid_account_name(name):
        return False
    return _put("nas_service_account", name)


def _pair_key(local, nas):
    """Clé stable identifiant une paire de correspondance EXACTE. Le verdict n'est
    valable que pour cette clé : dès que local ou nas change, la clé change et le
    verdict mémorisé ne correspond plus (il faut re-tester)."""
    return f"{(local or '').strip()}|{(nas or '').strip()}"


def selftest_verdict(local, nas):
    """Retourne la couleur mémorisée pour cette paire EXACTE ('green'/'yellow'/
    'red') ou None si jamais testée / invalidée. Le stockage est un dict
    {clé: couleur} sous 'nas_path_selftest'."""
    store = get("nas_path_selftest")
    if not isinstance(store, dict):
        return None
    v = store.get(_pair_key(local, nas))
    return v if v in ("green", "yellow", "red") else None


def set_selftest_verdict(local, nas, color):
    """Mémorise la couleur du dernier test pour cette paire EXACTE. color=None
    efface l'entrée (ex. la paire a été éditée -> verdict caduc)."""
    store = get("nas_path_selftest")
    if not isinstance(store, dict):
        store = {}
    else:
        store = dict(store)
    key = _pair_key(local, nas)
    if color in ("green", "yellow", "red"):
        store[key] = color
    else:
        store.pop(key, None)
    return _put("nas_path_selftest", store)


def pair_covering(path, pairs=None):
    """Retourne la paire {local, nas} dont le préfixe 'local' couvre `path`
    (frontière de segment), ou None. Sert à savoir si un mapping dépend d'une
    correspondance déclarée (et donc s'il faut vérifier son verdict de test)."""
    if pairs is None:
        pairs = nas_path_map()
    if not pairs:
        return None
    norm = os.path.normpath(path)
    for it in pairs:
        src = os.path.normpath(it["local"])
        if norm == src or norm.startswith(src.rstrip("/") + os.sep):
            return it
    return None


def translate_path(path, direction, pairs=None):
    """Traduit un chemin d'un référentiel à l'autre par substitution de préfixe.

    direction = "local_to_nas" : desktop -> NAS (ex. /media/nas1/x -> /volume1/x),
                utilisée par le watcher NAS pour savoir quel dossier RÉEL surveiller.
    direction = "nas_to_local" : NAS -> desktop (ex. /volume1/x -> /media/nas1/x),
                utilisée par le watcher NAS pour écrire le marqueur dans le
                référentiel des mappings (compris par le consommateur).

    Applique la PREMIÈRE paire dont le préfixe source correspond (frontière de
    segment : /media/nas1 correspond à /media/nas1 et /media/nas1/..., pas à
    /media/nas10). Si aucune paire ne correspond (ou liste vide), renvoie le
    chemin inchangé — donc l'installation à chemins identiques n'est pas affectée.
    """
    if pairs is None:
        pairs = nas_path_map()
    if not pairs:
        return path
    norm = os.path.normpath(path)
    for it in pairs:
        src = os.path.normpath(it["local"] if direction == "local_to_nas" else it["nas"])
        dst = os.path.normpath(it["nas"] if direction == "local_to_nas" else it["local"])
        if norm == src:
            return dst
        prefix = src.rstrip("/") + os.sep
        if norm.startswith(prefix):
            return os.path.normpath(dst.rstrip("/") + os.sep + norm[len(prefix):])
    return path


def proton_cli_path():
    """Chemin CONFIGURÉ du binaire CLI Proton, ou None si non réglé (dans ce
    cas resolve_proton_cli() applique la résolution par défaut)."""
    v = get("proton_cli_path")
    return v if isinstance(v, str) and v.strip() else None


def set_proton_cli_path(path):
    path = (path or "").strip() or None
    return _put("proton_cli_path", path)


def rename_ext_enabled():
    return bool(get("rename_ext_enabled"))


def effective_rename_ext(cli_supports_fix):
    """Le moteur doit-il renommer les extensions pour ce passage ?

    Décision en lecture seule (n'écrit pas settings.json). `cli_supports_fix`
    est un appelable sans argument : True si le CLI est ≥ 0.5.0.

    - `rename_ext_enabled` explicitement faux dans le fichier → arrêté.
    - explicitement vrai ET `rename_ext_auto_disabled` vrai → allumé (l'utilisateur
      l'a réactivé après la migration unique du GUI).
    - clé absente, ou vrai sans ce drapeau (souvent l'ancien défaut écrit par le
      GUI) → arrêté si le CLI a le correctif, sinon allumé. Version inconnue
      (l'appelable rend faux, ou lève) → allumé, comme avant.
    """
    data = _read_raw()
    if not isinstance(data, dict):
        data = {}
    if "rename_ext_enabled" in data and not data.get("rename_ext_enabled"):
        return False
    if (data.get("rename_ext_enabled") is True
            and data.get("rename_ext_auto_disabled") is True):
        return True
    try:
        modern = bool(cli_supports_fix())
    except Exception:
        modern = False
    return not modern


def set_rename_ext_enabled(value):
    return _put("rename_ext_enabled", bool(value))


def rename_ext_auto_disabled():
    """True si la désactivation D'OFFICE de la normalisation d'extensions a DÉJÀ
    eu lieu. Le CLI ≥ 0.5.0 détecte correctement le type de média des extensions
    en majuscules : la normalisation n'est donc plus nécessaire, et l'interface la
    décoche UNE SEULE FOIS en avisant l'utilisateur. Ce drapeau garantit qu'on ne
    la redécoche jamais : s'il la réactive (pour normaliser par discipline, ou
    pour réparer d'anciens téléversements mal typés), son choix est définitif."""
    return bool(get("rename_ext_auto_disabled"))


def set_rename_ext_auto_disabled(value=True):
    return _put("rename_ext_auto_disabled", bool(value))


def account_name():
    """Identité NAS STABLE de cette installation (nom de la copie de mappings
    poussée et de la file de marqueurs sur le NAS). None = automatique :
    amorcée par le GUI (identité des unités existantes, sinon adresse Proton
    complète à la première connexion). DÉCOUPLÉE du nom du fichier de mappings
    local — le renommer ne change plus rien côté NAS."""
    v = get("account_name")
    return v.strip() if isinstance(v, str) and v.strip() else None


def set_account_name(value):
    return _put("account_name", (value or "").strip() or None)


def seen_news():
    """Le niveau des nouveautés déjà montrées à ce compte (0 : aucune)."""
    try:
        return int(get("seen_news") or 0)
    except (TypeError, ValueError):
        return 0


def set_seen_news(level):
    return _put("seen_news", int(level))


def tray_enabled():
    return bool(get("tray_enabled"))


def set_tray_enabled(value):
    return _put("tray_enabled", bool(value))


def rename_ext_collision_suffix():
    v = get("rename_ext_collision_suffix")
    if isinstance(v, str) and v.strip() and not (_SUFFIX_FORBIDDEN & set(v)):
        return v
    return DEFAULTS["rename_ext_collision_suffix"]


def validate_collision_suffix(suffix):
    """Valide un suffixe candidat AVANT de le persister. Retourne (ok, raison)
    — raison vide si ok. Pensé pour être affiché tel quel dans le GUI."""
    if not suffix or not suffix.strip():
        return False, _("The suffix cannot be empty.")
    if _SUFFIX_FORBIDDEN & set(suffix):
        return False, _("The suffix cannot contain / \\ \" '.")
    return True, ""


def set_rename_ext_collision_suffix(suffix):
    ok, _reason = validate_collision_suffix(suffix)
    if not ok:
        return False
    return _put("rename_ext_collision_suffix", suffix)


def rename_ext_whitelist():
    """Ensemble des extensions (minuscules, SANS le point) dont la
    normalisation est autorisée. Ensemble VIDE = aucune restriction : c'est le
    comportement historique, et c'est ce que retrouve un utilisateur qui vide
    le champ. Tolérant à l'entrée : accepte « .JPG », « jpg », espaces.
    """
    raw = get("rename_ext_whitelist")
    if raw is None:
        raw = DEFAULTS["rename_ext_whitelist"]
    if isinstance(raw, str):
        raw = parse_ext_list(raw)
    out = set()
    for item in raw or []:
        if not isinstance(item, str):
            continue
        e = item.strip().lstrip(".").lower()
        if e:
            out.add(e)
    return out


def parse_ext_list(text):
    """Convertit une saisie libre (« jpg, .PNG  pdf ; mp4 ») en liste normalisée
    d'extensions minuscules sans point, dédoublonnée, ordre d'apparition
    préservé. Sert au champ de saisie du GUI comme au repli ci-dessus."""
    out = []
    seen = set()
    for chunk in (text or "").replace(";", ",").replace("\n", ",").split(","):
        for token in chunk.split():
            e = token.strip().lstrip(".").lower()
            if e and e not in seen:
                seen.add(e)
                out.append(e)
    return out


def format_ext_list(exts=None):
    """Rend la liste blanche sous la forme éditable affichée par le GUI."""
    if exts is None:
        exts = sorted(rename_ext_whitelist())
    return ", ".join(exts)


def set_rename_ext_whitelist(value):
    """Persiste la liste blanche. Accepte une chaîne saisie par l'utilisateur
    ou une liste déjà découpée. Une liste vide est LÉGITIME (= tout normaliser)
    et doit donc être enregistrée telle quelle, pas retombée sur le défaut."""
    if isinstance(value, str):
        value = parse_ext_list(value)
    clean = []
    seen = set()
    for item in value or []:
        if not isinstance(item, str):
            continue
        e = item.strip().lstrip(".").lower()
        if e and e not in seen:
            seen.add(e)
            clean.append(e)
    return _put("rename_ext_whitelist", clean)


def cli_stall_minutes():
    """Minutes d'immobilité avant coupure d'un envoi. 0 = disjoncteur désactivé.
    Une valeur illisible ou négative retombe sur le défaut : le disjoncteur est
    un filet de sécurité, on ne le désactive jamais par accident de saisie."""
    v = get("cli_stall_minutes")
    try:
        n = int(v)
    except (TypeError, ValueError):
        return DEFAULTS["cli_stall_minutes"]
    return n if n >= 0 else DEFAULTS["cli_stall_minutes"]


def set_cli_stall_minutes(value):
    try:
        n = int(value)
    except (TypeError, ValueError):
        return False
    if n < 0:
        return False
    return _put("cli_stall_minutes", n)


def cli_stall_max_kills():
    """Coupures consécutives tolérées sur un même envoi. 0 = illimité."""
    v = get("cli_stall_max_kills")
    try:
        n = int(v)
    except (TypeError, ValueError):
        return DEFAULTS["cli_stall_max_kills"]
    return n if n >= 0 else DEFAULTS["cli_stall_max_kills"]


def set_cli_stall_max_kills(value):
    try:
        n = int(value)
    except (TypeError, ValueError):
        return False
    if n < 0:
        return False
    return _put("cli_stall_max_kills", n)


def _settings_on_disk():
    """settings.json tel qu'il est sur le disque : son contenu (dict), None
    s'il n'existe pas, False s'il existe mais ne se lit pas comme un objet."""
    path = paths.settings_path()
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return False
    return data if isinstance(data, dict) else False


def earlier_installation():
    """Y a-t-il, HORS settings.json, la trace d'une installation antérieure à
    la base de synchro ? Lecture seule, jamais d'écriture.

    Deux traces, toutes deux laissées par le cache d'avant :
      - son fichier JSON, encore en place (CACHE_DIR/<nom>.cache) ou mis de
        côté après son versement dans la base (<nom>.cache.pre-migration,
        effacé au bout de 30 jours) ;
      - la marque de versement dans une base (meta « local:migrated »), qui
        compte les dossiers versés. Elle reste pour toujours. Une
        installation neuve porte la même marque, mais avec 0 dossier.
    Une base illisible sur le moment ne dit rien : elle est sautée."""
    try:
        for name in os.listdir(CACHE_DIR):
            if name.endswith(".cache") or name.endswith(".cache.pre-migration"):
                return True
    except OSError:
        pass
    try:
        names = [n for n in os.listdir(DATA_DIR) if n.endswith(".sync.sqlite")]
    except OSError:
        return False
    if not names:
        return False
    import sqlite3
    for name in sorted(names):
        path = os.path.join(DATA_DIR, name)
        try:
            db = sqlite3.connect("file:{p}?mode=ro".format(
                p=path.replace("?", "%3f").replace("#", "%23")), uri=True,
                timeout=1.0)
            try:
                row = db.execute("SELECT value FROM meta WHERE key = ?",
                                 ("local:migrated",)).fetchone()
            finally:
                db.close()
            if row and int(json.loads(row[0]).get("entries") or 0) > 0:
                return True
        except Exception:
            continue
    return False


def first_write_settings():
    """Ce qu'un settings.json reçoit en NAISSANT, en plus de la clé écrite.

    Une installation neuve y inscrit le garde-fou allumé. Sans cela, son
    fichier — une fois créé par n'importe quel réglage — ressemblerait à
    celui d'une installation d'avant, et mass_delete_guard() le lirait
    éteint. Une installation d'avant qui n'avait pas encore de fichier n'y
    inscrit rien : son garde-fou reste éteint, comme il l'était."""
    if earlier_installation():
        return {}
    return {"mass_delete_guard": True}


def mass_delete_guard():
    """Garde-fou de suppression de masse.

    1. settings.json le dit : c'est cette valeur. Une valeur illisible vaut
       allumé (on ne désarme pas le garde-fou par accident de saisie).
    2. settings.json existe et n'en dit rien : installation d'AVANT ce
       réglage, où le garde-fou était éteint. Il le reste : une mise à jour
       ne change pas un comportement en silence. Un refus du garde-fou ne se
       lève que par un geste manuel, et un passage sans écran finirait en
       code 5 à chaque fois.
    3. Pas de settings.json, mais la trace d'un cache d'avant
       (earlier_installation) : même cas, éteint.
    4. Rien de tout cela : installation neuve, allumé.
    Un settings.json qui ne se lit pas : allumé (le doute protège)."""
    data = _settings_on_disk()
    if data is False:
        return DEFAULTS["mass_delete_guard"]
    if data is not None and "mass_delete_guard" in data:
        v = data["mass_delete_guard"]
        if isinstance(v, bool):
            return v
        if isinstance(v, str):
            return v.strip().lower() in ("1", "true", "yes", "on")
        if isinstance(v, int):
            return v != 0
        return DEFAULTS["mass_delete_guard"]
    if data is not None or earlier_installation():
        return False
    return DEFAULTS["mass_delete_guard"]


def set_mass_delete_guard(value):
    return _put("mass_delete_guard", bool(value))


def create_thumbnails():
    """Le CLI crée-t-il les vignettes à l'envoi ? Défaut True (son propre
    comportement). Une valeur illisible retombe sur True : on ne retire pas
    les aperçus par accident de saisie."""
    v = get("create_thumbnails")
    if isinstance(v, bool):
        return v
    if isinstance(v, str):
        low = v.strip().lower()
        if low in ("0", "false", "no", "off"):
            return False
        if low in ("1", "true", "yes", "on"):
            return True
    if isinstance(v, int):
        return v != 0
    return DEFAULTS["create_thumbnails"]


def set_create_thumbnails(value):
    return _put("create_thumbnails", bool(value))


def parse_min(value):
    """Nombre entier, 0 ou plus. Retourne l'int, ou None si la valeur est
    illisible ou négative."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        value = value.strip()
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None
    return n if n >= 0 else None


def max_delete_min():
    """Nombre minimal d'éléments (dans un dossier) pour armer le garde-fou.
    Valeur illisible ou négative -> défaut."""
    n = parse_min(get("max_delete_min"))
    return DEFAULTS["max_delete_min"] if n is None else n


def set_max_delete_min(value):
    """False si la valeur est refusée (rien n'est écrit) : l'appelant prévient."""
    n = parse_min(value)
    if n is None:
        return False
    return _put("max_delete_min", n)


def parse_ratio(value):
    """Part de 0 à 1, virgule décimale acceptée (« 0,5 » comme « 0.5 »).
    Retourne le float, ou None si la valeur est illisible ou hors [0, 1]."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        value = value.strip().replace(",", ".")
    try:
        r = float(value)
    except (TypeError, ValueError):
        return None
    return r if 0.0 <= r <= 1.0 else None


def max_delete_ratio():
    """Part (0..1) des enfants distants d'un dossier au-delà de laquelle le
    garde-fou refuse. Valeur illisible ou hors [0, 1] -> défaut."""
    r = parse_ratio(get("max_delete_ratio"))
    return DEFAULTS["max_delete_ratio"] if r is None else r


def set_max_delete_ratio(value):
    """False si la valeur est refusée (rien n'est écrit) : l'appelant prévient."""
    r = parse_ratio(value)
    if r is None:
        return False
    return _put("max_delete_ratio", r)


def parse_percent(value):
    """Pourcentage saisi dans l'interface : nombre ENTIER de 0 à 100.
    Retourne l'entier, ou None si la valeur est illisible ou hors [0, 100].
    settings.json garde la FRACTION (max_delete_ratio) : seule la saisie
    et l'affichage parlent en pourcentage."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        value = value.strip()
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None
    return n if 0 <= n <= 100 else None


def max_delete_percent():
    """Part du garde-fou exprimée en pourcentage entier, pour l'affichage."""
    return int(round(max_delete_ratio() * 100))


def set_max_delete_percent(value):
    """False si la valeur est refusée (rien n'est écrit) : l'appelant prévient.
    Stocke la fraction correspondante (50 -> 0.5)."""
    n = parse_percent(value)
    if n is None:
        return False
    return _put("max_delete_ratio", n / 100)


def resolve_proton_cli():
    """Chemin du binaire CLI. L'ordre est décidé uniquement par paths.resolve_cli :
      1. Variable d'environnement PROTON_DRIVE_CLI ;
      2. Réglage 'proton_cli_path' de settings.json ;
      3. <dossier d'installation>/proton-drive, s'il est un fichier exécutable ;
      4. `proton-drive` trouvé sur PATH ;
      5. <dossier d'installation>/proton-drive quand même, pour que le message
         d'erreur nomme un chemin."""
    return paths.resolve_cli(APP_DIR, proton_cli_path())


def cli_is_usable(path=None):
    """Le binaire du CLI est-il utilisable — un FICHIER, et EXÉCUTABLE ?

    `os.path.exists()` seul ne suffit pas : il rend vrai pour un DOSSIER. Un
    utilisateur qui renseigne le dossier contenant le binaire au lieu du binaire
    lui-même passait donc le contrôle de présence, puis échouait plus loin de
    façon opaque — la version devenait « indéterminable », les capacités liées
    à la version retombaient toutes sur leur repli conservateur, et rien ne
    nommait la vraie cause (constaté en production le 27 août).
    """
    p = path or resolve_proton_cli()
    return bool(p) and os.path.isfile(p) and os.access(p, os.X_OK)


def cli_unusable_reason(path=None):
    """Pourquoi le binaire n'est pas utilisable : 'missing' | 'not_a_file' |
    'not_executable' | None (il l'est). Sert à donner un message PRÉCIS plutôt
    qu'un « introuvable » qui serait faux quand le chemin existe bel et bien."""
    p = path or resolve_proton_cli()
    if not p or not os.path.exists(p):
        return "missing"
    if not os.path.isfile(p):
        return "not_a_file"
    if not os.access(p, os.X_OK):
        return "not_executable"
    return None


def cli_unusable_explanation(path=None):
    """Explication adaptée au VRAI motif. Rend une liste de lignes, comme
    cli_missing_explanation() — le moteur les imprime, le GUI les assemble."""
    p = path or resolve_proton_cli()
    motif = cli_unusable_reason(p)
    if motif == "not_a_file":
        return [
            _("This path is a folder, not the Proton Drive CLI binary:"),
            "",
            "    " + str(p),
            "",
            _("Add the binary's own name at the end of the path (usually "
              "“proton-drive”), or pick the file itself rather than the folder "
              "containing it."),
        ]
    if motif == "not_executable":
        return [
            _("This file exists but is not executable:"),
            "",
            "    " + str(p),
            "",
            _("Give it the execute permission (chmod +x), or point to the "
              "correct binary."),
        ]
    return cli_missing_explanation()


def cli_missing_explanation():
    """Explication à donner quand le binaire `proton-drive` est INTROUVABLE.

    Rend une liste de lignes (pas une chaîne) : le moteur les imprime telles
    quelles sur sa sortie, le GUI les assemble dans un dialogue. Le TEXTE est
    ainsi écrit à un seul endroit — sinon les trois formulations divergent, ce
    qui était précisément le défaut constaté : le moteur ne parlait que de la
    variable d'environnement, le GUI se contentait de « check its path », et
    l'information complète ne vivait que dans un tableau de réglages du README,
    à un endroit où personne ne la cherche en installant.

    L'ordre annoncé est EXACTEMENT celui de paths.resolve_cli() —
    ne jamais décrire ici un ordre qui ne serait pas celui du code.
    """
    return [
        _("The Proton Drive CLI binary was not found."),
        "",
        _("This application does not perform the sync itself: it drives the "
          "official `proton-drive` binary, which you download separately. "
          "It looks for it in this order:"),
        "",
        _("  1. the PROTON_DRIVE_CLI environment variable, if set;"),
        _("  2. the “Proton CLI binary path” field in the Configuration window;"),
        _("  3. {p}, if that file is executable;").format(
            p=os.path.join(APP_DIR, "proton-drive")),
        _("  4. the `proton-drive` command, if it is installed on the system "
          "(PATH)."),
        "",
        _("Simplest fix: place the binary next to the application (step 3), "
          "or install it on the system (PATH). To keep it elsewhere, fill in "
          "the Configuration window field."),
        "",
        _("If you change this path AFTER installing the services, reinstall "
          "them: generated systemd units embed the path when created, and "
          "would otherwise keep pointing at the old one."),
    ]


def cli_env_value(default_template):
    """Valeur à écrire dans Environment=PROTON_DRIVE_CLI= d'une unité systemd
    GÉNÉRÉE (realtime_manager.py, schedule_manager.py) : le chemin CONFIGURÉ
    (settings.json) s'il est explicitement réglé, sinon `default_template`
    (généralement un gabarit %h, résolu par systemd lui-même à l'exécution —
    PAS par Python ici). Centralisé pour que les deux générateurs d'unités
    partagent EXACTEMENT la même règle, jamais dupliquée."""
    configured = proton_cli_path()
    return configured if configured else default_template


# ─────────────────────────────────────────────────────────────────────────
#  2) Dossier de données unifié (cache, file temps réel, logs)
# ─────────────────────────────────────────────────────────────────────────
# Ancien état, éclaté en 2 dossiers à la racine du $HOME : ~/.proton_sync_cache
# et ~/.proton_sync (+ ~/.proton_sync.lock à part). Fusionnés ici sous un seul
# parent plus lisible. La migration ci-dessous est un RENOMMAGE (même système
# de fichiers que $HOME) : instantané, ne touche PAS le contenu -> aucun
# re-balayage du cache existant.
DATA_DIR = os.path.expanduser("~/.proton-drive-sync")
CACHE_DIR = os.path.join(DATA_DIR, "cache")
QUEUE_DIR = os.path.join(DATA_DIR, "queue")
REALTIME_CONF = os.path.join(DATA_DIR, "realtime.conf")
FAILURES_LOG = os.path.join(DATA_DIR, "failures.log")
RENAMED_LOG = os.path.join(DATA_DIR, "renamed-extensions.log")
LOCK_FILE = os.path.join(DATA_DIR, "proton_sync.lock")
# Battement de cœur du consommateur temps réel (lu par tray_indicator.py) :
# horodatage + état de session, réécrit à chaque cycle. Fichier trop vieux ou
# absent = démons arrêtés.
STATUS_FILE = os.path.join(DATA_DIR, "status.json")
# État de santé publié par le MOTEUR en fin de passage COMPLET (planifié, manuel,
# amorçage/réinitialisation) — jamais par un passage temps réel (--subpath), qui
# ne voit qu'un sous-arbre et n'a aucune vue du parc.
#
# Contenu : horodatage du passage, liste des dossiers LOCAUX illisibles
# rencontrés, et complétude par mapping. Lu par l'interface et par l'indicateur
# de la barre des tâches, qui n'ont ainsi plus à deviner ce qui s'est passé
# pendant un passage sans écran.
#
# POURQUOI seulement les dossiers illisibles : c'est la seule famille d'échecs
# qui PERSISTE tant qu'un humain n'agit pas. Les autres (listing distant en
# échec, envoi refusé, orphelin non supprimé) sont transitoires et déjà retentés
# au passage suivant ; les signaler userait l'avertissement pour rien.
#
# RÉÉCRIT À CHAQUE PASSAGE COMPLET, y compris vide quand tout va bien : c'est ce
# qui empêche l'état de rester figé sur une panne résolue depuis.
HEALTH_FILE = os.path.join(DATA_DIR, "health.json")
# Dernier passage réel (complet ou --subpath), écrit par le moteur pour les
# codes 0, 2, 4 et 5. Jamais en dry-run, jamais pour le code 1 (un autre
# passage possède l'état). Les deux clés last_full / last_subpath coexistent.
LAST_RUN_FILE = os.path.join(DATA_DIR, "last-run.json")

_LEGACY_CACHE_DIR = os.path.expanduser("~/.proton_sync_cache")
_LEGACY_BASE_DIR = os.path.expanduser("~/.proton_sync")
_LEGACY_LOCK_FILE = os.path.expanduser("~/.proton_sync.lock")


def _migrate_data_dirs():
    """Migration UNIQUE et SÛRE des anciens emplacements vers DATA_DIR.

    Idempotente : si DATA_DIR existe déjà, ne fait rien (plusieurs processus
    peuvent démarrer en même temps après une mise à jour — GUI, watchers,
    consommateur — sans se marcher dessus).

    Résiliente : si une étape échoue (permissions...), le programme CONTINUE
    avec les anciens chemins pour cette exécution (rien ne casse) ; la
    migration sera retentée au prochain lancement.

    Un renommage à l'intérieur du même système de fichiers ($HOME) ne touche
    aucun octet du contenu — le cache existant (signatures, complétude...)
    arrive intact à son nouvel emplacement."""
    if os.path.isdir(DATA_DIR):
        return
    try:
        if os.path.isdir(_LEGACY_BASE_DIR):
            os.rename(_LEGACY_BASE_DIR, DATA_DIR)
            print(_("[config] Data folder migrated: {old} -> {new}").format(
                old=_LEGACY_BASE_DIR, new=DATA_DIR))
        else:
            os.makedirs(DATA_DIR, exist_ok=True)
    except OSError as e:
        print(_("[config] ⚠ Could not migrate the data folder ({e}) — "
                "using the legacy paths for this run.").format(e=e))
        return
    try:
        if os.path.isdir(_LEGACY_CACHE_DIR) and not os.path.isdir(CACHE_DIR):
            os.rename(_LEGACY_CACHE_DIR, CACHE_DIR)
        else:
            os.makedirs(CACHE_DIR, exist_ok=True)
    except OSError as e:
        print(_("[config] ⚠ Could not migrate the cache folder ({e}).").format(e=e))
    try:
        if os.path.isfile(_LEGACY_LOCK_FILE) and not os.path.exists(LOCK_FILE):
            os.rename(_LEGACY_LOCK_FILE, LOCK_FILE)
    except OSError:
        pass   # sans conséquence : le verrou sera simplement recréé au bon endroit


_migrate_data_dirs()

# touch
