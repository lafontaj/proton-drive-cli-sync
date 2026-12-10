#!/usr/bin/env python3
"""
tray_indicator.py — Icône d'état dans la barre des tâches (zone de
notification) : double flèche circulaire aux couleurs de Proton.

Quatre états, décidés à partir du battement de cœur (status.json) écrit par le
consommateur temps réel à chaque cycle :
  • VIOLET            : démons actifs + session Proton considérée valide ;
  • VIOLET + « ! »    : démons actifs, mais des scripts NAS sont en attente de
                        déploiement (écart poste↔NAS) — ouvrir l'éditeur et lancer
                        Installer/Mettre à jour. Avertissement (la synchro tourne) ;
  • GRIS + X ROUGE    : démons actifs mais session expirée/trousseau verrouillé
                        (constaté par le consommateur en tentant de traiter) ;
  • GRIS              : démons arrêtés (battement absent ou trop vieux).

La synchronisation bidirectionnelle ajoute une cause d'avertissement, lue dans
probe-status.json (écrit par le moteur et par l'éditeur, pas par le consommateur
temps réel, qui ne traite pas les mappings deux sens) : la sonde d'événements
déconnectée, connectée à un autre compte que le CLI, muette ou absente. Elle
prend l'icône VIOLET + « ! » (la synchro tourne, une action est à faire), et
seulement si un fichier de mappings en service contient un mapping deux sens.

Technologie : XApp.StatusIcon (libxapp, projet Linux Mint) — natif sous
Cinnamon, MATE et Xfce, disponible sur toutes les grandes distributions
(paquet Debian/Ubuntu/Mint : gir1.2-xapp-1.0 + python3-gi). AUCUN identifiant
ni appel Proton ici : l'applet ne fait que LIRE un fichier d'état local.

L'applet se termine de lui-même si le réglage « tray_enabled » passe à False
(décoché dans ⚙ Configuration…) — pas besoin de le tuer.

Clic gauche : ouvre l'éditeur de mappings. Clic droit : menu (Ouvrir / Quitter).
"""
__version__ = "1.5.0"   # version propre à CE fichier ; incrémentée quand il change (indépendant de GitHub)

import json
import os
import subprocess
import sys
import time

APP_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, APP_DIR)

import mapping_keys  # noqa: E402  (après le chemin de l'application)

# i18n (import guardé : sans i18n.py, messages en anglais).
try:
    from i18n import _
except ImportError:
    def _(s):
        return s

# Réglages (import tolérant, comme partout dans le projet).
try:
    import config as appconfig
    _HAS_CONFIG = True
except ImportError:
    _HAS_CONFIG = False

STATUS_FILE = (appconfig.STATUS_FILE if _HAS_CONFIG
               else os.path.expanduser("~/.proton-drive-sync/status.json"))
PROBE_STATUS_FILE = os.path.join(
    appconfig.DATA_DIR if _HAS_CONFIG
    else os.path.expanduser("~/.proton-drive-sync"), "probe-status.json")
EDITOR = os.path.join(APP_DIR, "proton_mapping_editor.py")

ICONS = {
    "ok":            os.path.join(APP_DIR, "tray_connected.png"),
    "scripts_stale": os.path.join(APP_DIR, "tray_scripts.png"),
    # Bidirectionnel en pause : la synchro tourne, une action est à faire —
    # même signal que les scripts NAS à déployer, l'infobulle dit lequel.
    "twoway_paused": os.path.join(APP_DIR, "tray_scripts.png"),
    # « degraded » réutilise volontairement l'icône de session expirée : elle
    # attire l'œil, et ajouter un cinquième dessin aurait dilué le signal sans
    # rien apprendre de plus. La distinction se fait dans l'infobulle, qui
    # énumère TOUTES les causes actives (voir build_tooltip) — sinon, avec deux
    # causes possibles derrière la même icône, la chaîne de priorité en cacherait
    # une.
    "degraded":      os.path.join(APP_DIR, "tray_expired.png"),
    "expired":       os.path.join(APP_DIR, "tray_expired.png"),
    "stopped":       os.path.join(APP_DIR, "tray_stopped.png"),
}

REFRESH_SECONDS = 5     # cadence de lecture du battement de cœur

# Marge de fraîcheur : le battement est réécrit chaque cycle (par défaut 30 s) ;
# on tolère 3 cycles manqués (ou 90 s minimum) avant de déclarer « arrêté »,
# pour ne pas clignoter sur un cycle un peu long (gros dossier en traitement).
_MIN_STALE_SECONDS = 90


def _alert_lists(status):
    """Les deux listes d'alerte de status.json, nettoyées.

    Tolérant : clés absentes (battement écrit par une version antérieure) ou
    contenu inattendu -> listes vides. L'indicateur ne doit jamais tomber à
    cause d'un fichier d'observation."""
    if not isinstance(status, dict):
        return [], []
    def _liste(cle):
        v = status.get(cle)
        return [x for x in v if isinstance(x, str)] if isinstance(v, list) else []
    return _liste("unreadable"), _liste("cold_roots")


def probe_problem(doc):
    """Ce qui empêche la synchro deux sens, d'après probe-status.json (dict ou
    None) : une phrase, ou None quand tout va bien ou que rien n'est connu.
    Fonction PURE (testable sans GTK)."""
    if not isinstance(doc, dict):
        return None
    state = doc.get("state")
    if state == "signed-in":
        if doc.get("same_account") is False:
            return _("The events probe is signed in to another Proton account "
                     "than the CLI: open the editor and sign in again.")
        return None
    if state == "signed-out":
        return _("The events probe is not signed in: open the editor and sign "
                 "in to Proton.")
    if state == "no-answer":
        return _("The events probe did not answer at the last check (network "
                 "or Proton).")
    if state == "missing":
        return _("The events probe is not installed.")
    if state == "too-old":
        return _("The events probe is too old: install the current one.")
    if state == "broken":
        return _("The events probe could not run: open the editor for the "
                 "reason.")
    return None


def has_twoway(path):
    """True quand le fichier de mappings `path` contient un mapping deux sens
    que le moteur lancera — la même règle que le moteur et l'éditeur
    (mapping_keys). Tolérant : fichier absent ou illisible -> False."""
    if not isinstance(path, str) or not path:
        return False
    return any(mapping_keys.sync_mode(m) == "twoway" for m in
               mapping_keys.runnable_sync_mappings(
                   mapping_keys.read_sync_mappings(path)))


def read_probe_status():
    try:
        with open(PROBE_STATUS_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def current_probe_problem(status, scheduled_path):
    """La phrase de probe_problem, seulement si un fichier de mappings EN
    SERVICE (celui du temps réel, celui de la planification) contient un
    mapping deux sens : un ancien état ne doit pas alerter quelqu'un qui n'en
    a plus."""
    paths = [scheduled_path]
    if isinstance(status, dict):
        paths.append(status.get("mappings_path"))
    if not any(has_twoway(p) for p in paths):
        return None
    return probe_problem(read_probe_status())


def decide_state(status, now, probe_issue=None):
    """État de l'icône à partir du contenu de status.json (dict ou None), et de
    la phrase de current_probe_problem (None quand la sonde va bien).
    Fonction PURE (testable sans GTK).
    Retourne 'ok' | 'scripts_stale' | 'twoway_paused' | 'degraded' | 'expired'
    | 'stopped'."""
    if not isinstance(status, dict):
        return "stopped"
    ts = status.get("ts")
    if not isinstance(ts, (int, float)):
        return "stopped"
    cycle = status.get("cycle_seconds")
    cycle = cycle if isinstance(cycle, (int, float)) and cycle > 0 else 30
    stale_after = max(3 * cycle, _MIN_STALE_SECONDS)
    if now - ts > stale_after:
        return "stopped"
    # Priorité : stopped > expired > degraded > scripts_stale > ok.
    #
    # « degraded » passe DEVANT « scripts_stale » : un dossier illisible veut
    # dire que de la sauvegarde ne se fait pas — des scripts NAS à déployer, non.
    # Il reste DERRIÈRE « expired », qui empêche toute synchro.
    if not status.get("auth_ok", True):
        return "expired"
    illisibles, racines = _alert_lists(status)
    if illisibles or racines:
        return "degraded"
    # Après « degraded » (des dossiers ne sont pas sauvegardés du tout), avant
    # les scripts NAS : ici, les mappings deux sens ne suivent plus Proton.
    if probe_issue:
        return "twoway_paused"
    if status.get("nas_scripts_stale"):
        return "scripts_stale"
    return "ok"


def read_status():
    try:
        with open(STATUS_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def scheduled_mappings_path():
    """Chemin du fichier de mappings du service PLANIFIÉ, ou None. Sert de repli
    quand aucun battement de cœur n'est disponible : le heartbeat n'est écrit que
    par le consommateur TEMPS RÉEL ; si l'utilisateur n'a installé QUE la
    planification, l'éditeur s'ouvrait vide. Tolérant : le systray ne doit jamais
    tomber à cause de cette recherche."""
    try:
        import schedule_manager
        return schedule_manager.read_service_mappings_path()
    except Exception:
        return None


def build_editor_cmd(status, fallback_path=None):
    """Commande d'ouverture de l'éditeur. Si le battement de cœur indique le
    fichier de mappings ACTIF (celui des démons) et qu'il existe toujours,
    l'éditeur s'ouvre directement DESSUS. Sinon, on retombe sur `fallback_path`
    (typiquement le fichier du service planifié) s'il existe — sinon, ouverture
    simple. Fonction pure (testable sans GTK) : la résolution du repli est faite
    par l'appelant, pas ici."""
    cmd = [sys.executable, EDITOR]
    if isinstance(status, dict):
        mp = status.get("mappings_path")
        if isinstance(mp, str) and mp and os.path.isfile(mp):
            cmd.append(mp)
            return cmd
    if isinstance(fallback_path, str) and fallback_path and os.path.isfile(fallback_path):
        cmd.append(fallback_path)
    return cmd


TOOLTIPS = {
    "ok":            lambda: _("Proton Drive sync — active, session OK"),
    "scripts_stale": lambda: _("Proton Drive sync — NAS scripts out of date: "
                               "open the editor and run Install / Update"),
    "degraded":      lambda: _("Proton Drive sync — some folders are not being "
                               "backed up"),
    "twoway_paused": lambda: _("Proton Drive sync — two-way sync paused"),
    "expired":       lambda: _("Proton Drive sync — session expired or keyring locked"),
    "stopped":       lambda: _("Proton Drive sync — daemons stopped"),
}

# Nombre de chemins détaillés dans l'infobulle avant de résumer. Une infobulle
# n'est pas un journal : au-delà, on dit combien il en reste et on renvoie à
# l'éditeur, qui a la place de tout afficher.
_MAX_PATHS_IN_TOOLTIP = 3


def build_tooltip(status, state, probe_issue=None):
    """Texte de l'infobulle : l'état principal, PUIS toutes les causes actives.

    Fonction PURE (testable sans GTK).

    POURQUOI énumérer au lieu de se contenter de l'état. « degraded » et
    « expired » partagent la même icône, et la chaîne de priorité n'en retient
    qu'un : si la session expire pendant qu'un dossier est illisible, l'icône ne
    changerait pas et le second problème resterait invisible. L'infobulle dit
    donc tout ce qui est vrai en ce moment, pas seulement ce qui a gagné.

    On NOMME les chemins : une alerte qui ne dit pas sur quoi agir ne sert à
    rien. C'est aussi pourquoi rien n'est publié dont on ne sache dire la
    cause."""
    lignes = [TOOLTIPS.get(state, TOOLTIPS["ok"])()]
    if probe_issue:
        lignes.append("")
        lignes.append(probe_issue)
    illisibles, racines = _alert_lists(status)
    if illisibles:
        lignes.append("")
        lignes.append(_("Cannot be read — their contents are NOT backed up:"))
        for p in illisibles[:_MAX_PATHS_IN_TOOLTIP]:
            lignes.append("  • " + p)
        reste = len(illisibles) - _MAX_PATHS_IN_TOOLTIP
        if reste > 0:
            lignes.append(_("  … and {n} more").format(n=reste))
    if racines:
        lignes.append("")
        lignes.append(_("Never fully analysed — real-time does not cover them "
                        "yet; run “Prime the cache”:"))
        for p in racines[:_MAX_PATHS_IN_TOOLTIP]:
            lignes.append("  • " + p)
        reste = len(racines) - _MAX_PATHS_IN_TOOLTIP
        if reste > 0:
            lignes.append(_("  … and {n} more").format(n=reste))
    return "\n".join(lignes)


def main():
    try:
        import gi
        gi.require_version("Gtk", "3.0")
        gi.require_version("XApp", "1.0")
        from gi.repository import Gtk, XApp, GLib
    except (ImportError, ValueError) as e:
        print(_("Tray indicator unavailable: {e}\n"
                "Install the packages: python3-gi gir1.2-xapp-1.0").format(e=e))
        sys.exit(1)

    icon = XApp.StatusIcon()
    icon.set_name("proton-drive-sync")

    shown = {"state": None, "tooltip": None}

    def apply_state(state, tooltip):
        # On compare le COUPLE (état, infobulle), pas l'état seul. Sinon, tant
        # que l'état reste le même — « degraded » avec un dossier illisible de
        # plus, ou « expired » pendant qu'un dossier devient illisible —
        # l'infobulle resterait figée sur son premier texte.
        if state == shown["state"] and tooltip == shown["tooltip"]:
            return
        shown["state"] = state
        shown["tooltip"] = tooltip
        icon.set_icon_name(ICONS[state])
        icon.set_tooltip_text(tooltip)

    def open_editor(*_a):
        subprocess.Popen(build_editor_cmd(read_status(), scheduled_mappings_path()),
                         cwd=APP_DIR, start_new_session=True)

    def quit_app(*_a):
        Gtk.main_quit()

    # Clic gauche -> ouvrir l'éditeur.
    icon.connect("activate", open_editor)

    # Clic droit -> menu.
    menu = Gtk.Menu()
    mi_open = Gtk.MenuItem(label=_("Open the mappings editor"))
    mi_open.connect("activate", open_editor)
    menu.append(mi_open)
    menu.append(Gtk.SeparatorMenuItem())
    mi_quit = Gtk.MenuItem(label=_("Quit the indicator"))
    mi_quit.connect("activate", quit_app)
    menu.append(mi_quit)
    menu.show_all()
    icon.set_secondary_menu(menu)

    def _refresh_once():
        status = read_status()
        issue = current_probe_problem(status, scheduled_mappings_path())
        state = decide_state(status, time.time(), issue)
        apply_state(state, build_tooltip(status, state, issue))

    # Relance après mise à jour du code. Personne ne surveille l'icône : elle
    # se relance elle-même, une fois sortie de la boucle GTK. Import tolérant.
    try:
        import code_update
        code_watch = code_update.CodeWatch(code_update.TRAY)
    except Exception:
        code_watch = None
    restart = []

    def refresh():
        # L'applet s'éteint de lui-même si le réglage est décoché dans le GUI.
        if _HAS_CONFIG and not appconfig.tray_enabled():
            Gtk.main_quit()
            return False
        if code_watch is not None and code_watch.ready():
            restart.append(True)
            Gtk.main_quit()
            return False
        _refresh_once()
        return True   # re-planifier

    _refresh_once()
    GLib.timeout_add_seconds(REFRESH_SECONDS, refresh)
    Gtk.main()
    if restart:
        code_watch.restart()


if __name__ == "__main__":
    main()
